"""日报自然日、补算和报表设置的后端回归。"""

from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from test_context import write_historical_relay

import worklog_daily as daily
import worklog_schedule as schedule
import worklog_weekly as weekly
from worklog_store import WorklogError, connect, initialize, project_db, write_request


def at(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup((temp := TemporaryDirectory()).cleanup)
        self.home = Path(temp.name).resolve()
        self.directory, _ = schedule.paths(self.home)
        self.config = self.directory / "config.json"
        self.state = self.directory / "schedule.json"
        self.registry = self.directory / "projects.json"
        self.root = self.home / "project"
        self.root.mkdir()
        self.project = initialize(project_db(self.root), {"name": "日报项目"})[0]
        self.registration = {"startsAfter": "2026-01-01T00:00:00+00:00", "wasEnabled": False}
        weekly.save_json(self.state, self.registration)
        weekly.save_json(self.registry, {"projects": [
            {"path": str(self.root), "project_id": self.project["project_id"]},
            {"path": str(self.home / "missing"), "project_id": "missing"},
        ]})

    def configure(self, zone, hour=0, minute=0):
        return weekly.save_report_settings(
            "dailySnapshot", {"hour": hour, "minute": minute, "timezone": zone}, self.directory,
        )

    def run_daily(self, now):
        return schedule.run_daily_scheduled(home=self.home, now=now)

    def view(self, now):
        return daily.dashboard_daily(now, self.directory)

    def stored_days(self):
        return sorted(path.stem for path in (self.directory / "daily").glob("*.json"))

    def test_first_backfill_waits_for_readable_project_and_resumes_after_interruption(self):
        now = at("2026-12-03T01:00:00+08:00")
        weekly.save_json(self.config, {"weeklySnapshot": {"enabled": False}, "other": [1]})
        registry = weekly.read_json(self.registry, {})
        weekly.save_json(self.registry, {"projects": registry["projects"][1:]})
        self.assertEqual(self.run_daily(now), {"state": "waiting", "saved": 0})
        self.assertEqual(self.stored_days(), [])
        self.assertNotIn("dailyBackfillCompleted", weekly.read_json(self.state, {}))
        self.assertEqual(weekly.read_json(self.config, {}), {
            "weeklySnapshot": {"enabled": False}, "other": [1], "dailySnapshot": weekly.DAILY_DEFAULTS,
        })

        weekly.save_json(self.registry, registry)
        self.configure("Asia/Singapore", 8, 30)
        saved = daily.save_json

        def interrupted(path, snapshot):
            if snapshot["date"] == "2026-11-28":
                raise OSError("受控中断")
            return saved(path, snapshot)

        with patch.object(daily, "save_json", side_effect=interrupted), self.assertRaises(OSError):
            self.run_daily(now)
        self.assertEqual(self.stored_days(), ["2026-11-26", "2026-11-27"])
        self.assertNotIn("dailyBackfillCompleted", weekly.read_json(self.state, {}))
        original = daily.snapshot_path(self.directory, date(2026, 11, 26)).read_bytes()
        self.assertEqual(self.run_daily(now + timedelta(minutes=1)), {"state": "saved", "saved": 5})
        self.assertEqual(self.stored_days(), ["2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29",
                                              "2026-11-30", "2026-12-01", "2026-12-02"])
        self.assertIn("dailyBackfillCompleted", weekly.read_json(self.state, {}))
        self.assertEqual(self.run_daily(now + timedelta(hours=1))["saved"], 0)
        self.assertEqual(daily.snapshot_path(self.directory, date(2026, 11, 26)).read_bytes(), original)
        view = self.view(now)
        self.assertEqual(view["latest"], view["days"][-1]["snapshot"])
        self.assertEqual(view["days"][-1]["start"], "2026-12-02T00:00:00+08:00")
        self.assertEqual(view["days"][-1]["end"], "2026-12-03T00:00:00+08:00")
        self.assertEqual(view["latest"]["projects"][0]["records"], 0)
        self.assertEqual(view["latest"]["missingProjects"][0]["id"], "missing")

    def test_same_aggregation_and_half_open_midnight_boundaries(self):
        self.configure("Asia/Singapore")
        start = at("2026-12-02T00:00:00+08:00")
        end = start + timedelta(days=1)
        identity = {key: self.project[key] for key in ("project_id", "data_generation")}

        def write(when, command, operation, **fields):
            with patch("worklog_store.timestamp", return_value=when.isoformat()), closing(
                    connect(project_db(self.root), "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                request = {**identity, "operation_id": operation, **fields}
                if command in ("claim", "checkpoint", "handoff"):
                    return write_historical_relay(db, self.project, command, request, when.isoformat())
                return write_request(db, self.project, command, request)

        write(start - timedelta(seconds=1), "task-create", "previous", title="昨天")
        task = write(start, "task-create", "add", title="今天", priority="p1")["task"]
        fields = {"task_id": task["task_id"], "expected_revision": task["revision"]}
        claim = write(start, "claim", "claim", **fields, client="codex", session_id="run")["task"]
        fields.update(run_id=claim["active_run"]["run_id"], expected_revision=claim["revision"],
                      summary="推进", body_md="推进原文", next_step="继续")
        first = write(start, "checkpoint", "progress1", **fields)
        fields["expected_revision"] = first["task"]["revision"]
        write(end - timedelta(seconds=1), "checkpoint", "progress2", **fields)
        write(end, "task-create", "tomorrow", title="明天", priority="p1")
        self.run_daily(end)
        snapshot = self.view(end)["latest"]
        self.assertEqual(snapshot["totals"]["created"]["p1"], 1)
        self.assertEqual(snapshot["totals"]["created"]["unset"], 0)
        self.assertEqual(snapshot["totals"]["advanced"]["p1"], 1)
        self.assertEqual(snapshot["totals"]["records"], 2)
        self.assertEqual(snapshot["totals"], weekly.collect_projects(self.registry, start, end)[2])

    def test_historical_read_limits_project_rows_and_totals_to_the_requested_scope(self):
        self.configure("Etc/UTC")
        other = self.home / "另一个日报项目"
        other.mkdir()
        other_database = project_db(other)
        other_project = initialize(other_database, {"name": "另一个日报项目"})[0]
        registry = weekly.read_json(self.registry, {})
        registry["projects"].append({"path": str(other), "project_id": other_project["project_id"]})
        weekly.save_json(self.registry, registry)
        day = date(2026, 12, 2)
        end = at("2026-12-03T01:00:00+00:00")
        with patch("worklog_store.timestamp", return_value="2026-12-02T01:00:00.000000+00:00"), closing(
                connect(other_database, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            write_request(db, other_project, "task-create", {
                **{key: other_project[key] for key in ("project_id", "data_generation")},
                "operation_id": "another", "title": "其他项目的任务",
            })
        self.run_daily(end)
        path = daily.snapshot_path(self.directory, day)
        original = path.read_bytes()
        all_projects = weekly.get_report("daily", day.isoformat(), directory=self.directory)
        self.assertEqual(all_projects["snapshot"]["totals"]["created"]["unset"], 1)
        one_project = weekly.get_report("daily", day.isoformat(), directory=self.directory,
                                       project_ids=[self.project["project_id"]])
        self.assertEqual(one_project["state"], "saved")
        self.assertEqual([item["id"] for item in one_project["snapshot"]["projects"]], [self.project["project_id"]])
        self.assertEqual(one_project["snapshot"]["totals"], weekly.empty_totals())
        self.assertEqual(one_project["snapshot"]["missingProjects"], [])
        self.assertEqual(weekly.get_report("daily", "2026-10-01", directory=self.directory)["state"], "no_snapshot")
        self.assertEqual(path.read_bytes(), original)

    def test_regular_recovery_before_and_after_deadline_prunes_only_past_daily_files(self):
        self.configure("Etc/UTC", 8, 30)
        previous = at("2026-11-24T10:00:00+00:00")
        self.run_daily(previous)
        weekly.make_snapshot(self.directory, previous, ZoneInfo("Etc/UTC"), previous)
        weekly_path = weekly.snapshot_path(self.directory, previous)
        prior_week = weekly_path.read_bytes()
        now = at("2026-12-03T08:00:00+00:00")
        self.assertEqual(self.run_daily(now)["saved"], 6)
        self.assertEqual(self.stored_days(), ["2026-11-26", "2026-11-27", "2026-11-28",
                                              "2026-11-29", "2026-11-30", "2026-12-01"])
        self.assertEqual(self.view(now)["latest"]["date"], "2026-12-01")
        self.assertIsNone(self.view(now)["days"][-1]["snapshot"])
        self.assertEqual(self.run_daily(now + timedelta(minutes=30))["saved"], 1)
        self.assertEqual(self.run_daily(now + timedelta(minutes=30))["saved"], 0)
        self.assertEqual(self.view(now)["latest"]["date"], "2026-12-02")
        self.assertEqual(weekly_path.read_bytes(), prior_week)
        self.assertTrue(project_db(self.root).is_file())

    def test_timezones_preserve_original_and_future_date_snapshots(self):
        now = at("2026-12-03T00:10:00+08:00")
        self.configure("Asia/Singapore")
        self.run_daily(now)
        future = daily.snapshot_path(self.directory, date(2026, 12, 2))
        original = future.read_bytes()

        for zone in ("Pacific/Honolulu", "system"):
            self.configure(zone)
            with patch.object(weekly, "resolve_timezone", return_value=ZoneInfo("Pacific/Honolulu")):
                self.assertEqual(self.run_daily(now)["saved"], 1 if zone == "Pacific/Honolulu" else 0)
                view = self.view(now)
                self.assertEqual(view["days"][0]["timezone"], "Pacific/Honolulu")
                self.assertEqual(view["latest"]["timezone"], "Asia/Singapore")
                self.assertEqual(view["latest"]["date"], "2026-12-01")
                self.assertEqual(future.read_bytes(), original)
        with patch.object(weekly, "resolve_timezone", return_value=ZoneInfo("Asia/Singapore")):
            self.assertEqual(self.view(now)["latest"]["date"], "2026-12-02")
            self.run_daily(now)
        self.assertEqual(future.read_bytes(), original)

    def test_dst_gap_repeat_and_calendar_day_length(self):
        self.configure("America/New_York", 2, 30)
        weekly.save_json(self.state, {**self.registration, "dailyBackfillCompleted": "2026-01-01"})
        before_gap = at("2026-03-08T06:59:59+00:00")
        after_gap = at("2026-03-08T07:05:00+00:00")
        self.assertEqual(self.run_daily(before_gap)["saved"], 6)
        self.assertIsNone(self.view(before_gap)["days"][-1]["snapshot"])
        self.assertEqual(self.run_daily(after_gap)["saved"], 1)
        spring, fall = date(2026, 3, 8), date(2026, 11, 1)
        zone = ZoneInfo("America/New_York")
        for day, hours in ((spring, 23), (fall, 25)):
            start, end = daily.day_interval(day, zone)
            self.assertEqual(end.astimezone(timezone.utc) - start.astimezone(timezone.utc), timedelta(hours=hours))
        self.assertEqual(daily.local_instant(spring, time(2, 30), zone).isoformat(), "2026-03-08T03:00:00-04:00")

        self.configure("America/New_York", 1, 30)
        first = at("2026-11-01T05:30:00+00:00")
        self.assertEqual(self.run_daily(first - timedelta(seconds=1))["saved"], 6)
        self.assertEqual(self.run_daily(first)["saved"], 1)
        self.assertEqual(self.run_daily(first + timedelta(hours=1))["saved"], 0)

    def test_scheduled_results_stay_independent(self):
        now = at("2026-12-03T12:00:00+00:00")
        old_weekly = {"enabled": False, "timezone": "Etc/UTC"}
        # A loop in a registered path raises RuntimeError from Path.resolve on Python 3.9.
        (self.home / "missing").symlink_to("missing")
        weekly.save_json(self.config, {"weeklySnapshot": old_weekly})
        with patch.object(schedule, "installed_states", return_value=[True]), patch(
            "worklog_update.check", return_value={"state": "disabled"},
        ) as update_check:
            background = schedule.run_background(home=self.home, now=now)
            self.assertEqual(background, {
                "state": "disabled", "daily": {"state": "saved", "saved": 7}, "updates": {"state": "disabled"},
            })
            self.assertEqual(self.view(now)["latest"]["missingProjects"][0]["id"], "missing")
            weekly.save_json(self.config, {"weeklySnapshot": {"enabled": "invalid"}})
            background = schedule.run_background(home=self.home, now=now + timedelta(days=1))
            self.assertEqual(background["state"], "unavailable")
            self.assertEqual(background["daily"]["saved"], 1)

            weekly.save_json(self.config, {
                "weeklySnapshot": {**old_weekly, "enabled": True}, "dailySnapshot": {"timezone": []},
            })
            background = schedule.run_background(home=self.home, now=now + timedelta(days=2))
            self.assertEqual(background["state"], "waiting")
            self.assertEqual(background["daily"]["state"], "unavailable")
            self.assertEqual(background["updates"]["state"], "disabled")
        self.assertEqual(update_check.call_count, 3)

    def test_unreadable_snapshot_and_linked_report_config_can_recover(self):
        target = self.home / "shared-report-settings.json"
        weekly.save_json(target, {"weeklySnapshot": {"enabled": False}, "other": {"keep": 1}})
        self.config.symlink_to(target)
        now = at("2026-12-03T12:00:00+00:00")
        self.run_daily(now)
        self.configure("Etc/UTC")
        broken_weekly = weekly.snapshot_path(self.directory, now)
        weekly.save_json(broken_weekly, {"start": 1, "end": 2, "projects": [], "totals": {}})
        self.assertIsNone(weekly.dashboard_weekly(now, self.directory)["latest"])
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(weekly.read_json(target, {}), {
            "weeklySnapshot": {"enabled": False}, "other": {"keep": 1},
            "dailySnapshot": {"hour": 0, "minute": 0, "timezone": "Etc/UTC"},
        })

        snapshot_path = daily.snapshot_path(self.directory, date(2026, 12, 2))
        depth = sys.getrecursionlimit() + 1
        snapshot_path.write_text("[" * depth + "]" * depth, encoding="utf-8")
        self.assertIsNone(self.view(now)["days"][-1]["snapshot"])
        self.assertEqual(self.run_daily(now)["saved"], 1)
        self.assertEqual(self.view(now)["latest"]["date"], "2026-12-02")

    def test_config_validation_and_two_processes_preserve_the_other_group(self):
        old = {"weeklySnapshot": {"hour": 14, "comment": "保留"}, "unrelated": {"value": True}}
        weekly.save_json(self.config, old)
        self.assertEqual(weekly.read_settings(self.directory)[0]["hour"], 14)
        self.assertEqual(weekly.read_report_settings("dailySnapshot", self.directory)[0], weekly.DAILY_DEFAULTS)
        for invalid in ({"hour": True}, {"minute": 60}, {"timezone": "Invalid/Zone"}):
            with self.assertRaises(WorklogError):
                weekly.save_report_settings("dailySnapshot", {**weekly.DAILY_DEFAULTS, **invalid}, self.directory)
        self.assertEqual(weekly.read_json(self.config, {}), old)

        script = """
import sys
from pathlib import Path
from worklog_weekly import REPORT_DEFAULTS, save_report_settings
from unittest.mock import patch
from worklog_weekly import read_config
from time import sleep

group = sys.argv[1]
sys.stdin.readline()
def delayed(path):
    data = read_config(path)
    sleep(0.05)
    return data
with patch("worklog_weekly.read_config", delayed):
    save_report_settings(group, {**REPORT_DEFAULTS[group], "hour": int(sys.argv[2])}, Path(sys.argv[3]))
"""
        with subprocess.Popen([sys.executable, "-B", "-c", script, "weeklySnapshot", "22", str(self.directory)],
                              stdin=subprocess.PIPE) as weekly_child, subprocess.Popen(
            [sys.executable, "-B", "-c", script, "dailySnapshot", "3", str(self.directory)], stdin=subprocess.PIPE,
        ) as daily_child:
            for child in (weekly_child, daily_child):
                child.stdin.write(b"start\n")
                child.stdin.flush()
            self.assertEqual(weekly_child.wait(10), 0)
            self.assertEqual(daily_child.wait(10), 0)
        result = weekly.read_json(self.config, {})
        self.assertEqual(result["weeklySnapshot"]["hour"], 22)
        self.assertEqual(result["weeklySnapshot"]["comment"], "保留")
        self.assertEqual(result["dailySnapshot"]["hour"], 3)
        self.assertEqual(result["unrelated"], old["unrelated"])
