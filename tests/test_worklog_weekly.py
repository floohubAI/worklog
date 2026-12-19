"""Regression tests for immutable weekly statistics and desktop job lifecycle."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from test_context import write_historical_relay

import worklog_daily as daily
import worklog_schedule as schedule
import worklog_weekly as weekly
from worklog_context import record
from worklog_store import connect, initialize, project_db, write_request


def at(value):
    return datetime.fromisoformat(value + "+00:00")


class WeeklyTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup((temp := TemporaryDirectory()).cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "project"
        self.root.mkdir()
        self.directory, self.plist = schedule.paths(self.home)
        self.db_path = project_db(self.root)
        self.project, _ = initialize(self.db_path, {"name": "合成项目"})
        self.common = {key: self.project[key] for key in ("project_id", "data_generation")}
        weekly.save_json(self.directory / "projects.json", {"projects": [
            {"path": str(self.root), "project_id": self.project["project_id"]},
            {"path": str(self.home / "missing"), "project_id": "missing-project"},
        ]})
        self.settings = {"enabled": True, "timezone": "Etc/UTC"}
        self.write_settings()

    def test_only_resume_to_in_progress_counts_in_daily_and_weekly_snapshots(self):
        before = at("2026-11-01T10:00:00")
        inside = at("2026-11-27T10:00:00")
        end = at("2026-11-28T00:00:00")
        zone = ZoneInfo("Etc/UTC")
        for name, priority in (("todo", "p0"), ("working", "p1")):
            task = self.write(before, "task-create", name, title=name, priority=priority)["task"]
            if name == "working":
                task = self.change(before, "task-start", "start", task)
            task = self.change(before, "task-pause", f"pause-{name}", task)
            self.change(inside, "task-resume", f"resume-{name}", task)
        weekly.make_snapshot(self.directory, end, zone, end)
        daily.update_snapshots(self.directory, end, {"hour": 0, "minute": 0}, zone, backfill=True)
        week = weekly.read_json(weekly.snapshot_path(self.directory, end), {})
        day = daily.read_snapshot(self.directory, inside.date())
        for report in (day, week):
            self.assertEqual(report["totals"]["advanced"], {"p0": 0, "p1": 1, "p2": 0, "p3": 0, "unset": 0})

    def write_settings(self):
        weekly.save_json(self.directory / "config.json", {"weeklySnapshot": self.settings})

    def write(self, date, kind, operation, **fields):
        function = record if kind == "record" else write_request
        args = () if kind == "record" else (kind,)
        with patch("worklog_store.timestamp", return_value=date.isoformat()), patch(
                "worklog_context.timestamp", return_value=date.isoformat()):
            with closing(connect(self.db_path, "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                request = {**self.common, "operation_id": operation, **fields}
                if kind in ("claim", "checkpoint", "handoff"):
                    return write_historical_relay(db, self.project, kind, request, date.isoformat())
                result = function(db, self.project, *args, request)
        return result

    def change(self, date, command, operation, task, **fields):
        return self.write(date, command, operation, task_id=task["task_id"],
                          expected_revision=task["revision"], **fields)["task"]

    def context_record(self, date, operation, task, kind, details, *, position=0, source=None, **fields):
        return self.write(
            date, "record", operation, scope="TASK", task_id=task["task_id"],
            expected_revision=task["revision"], expected_context_position=position, **(source or {}),
            records=[{"kind": kind, "summary": operation, "body_md": operation, "details": details, **fields}],
        )

    def test_half_open_period_distinct_advancement_and_immutable_partial_snapshot(self):
        start, end = at("2026-11-21T01:00:00"), at("2026-11-28T01:00:00")
        task = self.write(start, "task-create", "add", title="Boundary", priority="p1")["task"]
        identity = {"task_id": task["task_id"], "expected_revision": task["revision"]}
        claim = self.write(start, "claim", "claim", **identity, client="codex", session_id="sample")["task"]
        revision = claim["revision"]
        first = self.write(start, "checkpoint", "save", task_id=task["task_id"], expected_revision=revision,
                           run_id=claim["active_run"]["run_id"], summary="Progress", body_md="Notes", next_step="Continue")
        self.write(start, "checkpoint", "second", task_id=task["task_id"],
                   expected_revision=first["task"]["revision"], run_id=claim["active_run"]["run_id"],
                   summary="Second progress", body_md="Notes", next_step="Continue")
        self.write(end, "task-create", "next", title="Next week")
        zone = weekly.read_settings(self.directory)[1]
        self.assertTrue(weekly.make_snapshot(self.directory, end, zone, end))
        initial = weekly.snapshot_path(self.directory, end).read_bytes()
        snapshot = json.loads(initial)
        self.assertEqual(snapshot["totals"]["created"]["p1"], 1)
        self.assertEqual(snapshot["totals"]["created"]["unset"], 0)
        self.assertEqual(snapshot["totals"]["advanced"]["p1"], 1)
        self.assertEqual(snapshot["totals"]["records"], 2)
        self.assertEqual(snapshot["missingProjects"][0]["id"], "missing-project")
        self.write(end, "task-set-priority", "change", task_id=task["task_id"],
                   expected_revision=first["task"]["revision"] + 1, priority="p0")
        self.assertFalse(weekly.make_snapshot(self.directory, end, zone, end))
        self.assertEqual(weekly.snapshot_path(self.directory, end).read_bytes(), initial)
        dashboard = weekly.dashboard_weekly(end, self.directory)
        self.assertEqual(len(dashboard["weeks"]), 6)
        self.assertEqual(dashboard["latest"], snapshot)
        self.assertTrue(all(item["snapshot"] is None for item in dashboard["weeks"][:-1]))

    def test_dashboard_preserves_missing_weeks_and_partial_results_after_project_recovers(self):
        zero = self.home / "zero"
        zero.mkdir()
        empty, _ = initialize(project_db(zero), {"name": "Measured zero"})
        moved = self.home / "moved"
        moved.mkdir()
        recovering, _ = initialize(project_db(moved), {"name": "Recovering project"})
        recovered = self.home / "recovered"
        projects = self.directory / "projects.json"
        registry = weekly.read_json(projects, {})
        registry["projects"][1:] = [{"path": str(root), "project_id": project["project_id"]}
                                    for root, project in ((zero, empty), (recovered, recovering))]
        weekly.save_json(projects, registry)
        zone = ZoneInfo("Etc/UTC")
        now = at("2026-11-28T01:00:00")
        self.write(at("2026-11-27T00:00:00"), "task-create", "sample", title="Included result")
        for day in (7, 21, 28):
            end = at(f"2026-11-{day:02d}T01:00:00")
            self.assertTrue(weekly.make_snapshot(self.directory, end, zone, end))
        report = weekly.dashboard_weekly(now, self.directory)
        self.assertEqual([week["snapshot"] is not None for week in report["weeks"]],
                         [False, False, True, False, True, True])
        snapshot = report["latest"]
        self.assertEqual(snapshot["totals"]["created"]["unset"], 1)
        self.assertEqual([p["id"] for p in snapshot["missingProjects"]], [recovering["project_id"]])
        measured = next(p for p in snapshot["projects"] if p["id"] == empty["project_id"])
        self.assertEqual({key: measured[key] for key in weekly.empty_totals()}, weekly.empty_totals())
        saved = weekly.snapshot_path(self.directory, now)
        original = saved.read_bytes()

        moved.rename(recovered)
        self.assertFalse(weekly.make_snapshot(self.directory, now, zone, now))
        self.assertEqual(saved.read_bytes(), original)
        next_end = at("2026-12-05T01:00:00")
        self.assertTrue(weekly.make_snapshot(self.directory, next_end, zone, next_end))
        self.assertEqual(weekly.dashboard_weekly(next_end, self.directory)["latest"]["missingProjects"], [])

    def test_progress_completion_and_priority_follow_each_period(self):
        before = at("2026-11-20T00:59:00")
        in_week = at("2026-11-27T00:59:00")
        end = at("2026-11-28T01:00:00")
        progress = {"processed_scope": ["fixture"], "impacts": []}
        moving = self.write(before, "task-create", "moving", title="Moving", priority="p1")["task"]
        moving = self.change(in_week, "task-start", "start-moving", moving)
        proof = self.context_record(in_week, "moving-proof", moving, "PROGRESS", progress)
        moving = self.change(in_week, "task-complete", "finish-moving", moving, completed_scope="Done",
                             evidence=[{"type": "RECORD", "target_record_id": proof["records"][0]["record_id"]}])
        self.change(end, "task-set-priority", "change-level", moving, priority="p3")
        finish_only = self.write(before, "task-create", "finish-only", title="Only finished", priority="p2")["task"]
        proof = self.context_record(before, "finish-proof", finish_only, "PROGRESS", progress)
        finish_only = self.change(in_week, "task-complete", "finish", finish_only, completed_scope="Done",
                                  evidence=[{"type": "RECORD", "target_record_id": proof["records"][0]["record_id"]}])
        reopened = self.change(in_week, "task-reopen", "reopen", finish_only, reason="Follow-up",
                               evidence=[{"type": "USER_CONFIRMATION", "note": "Synthetic evidence"}])
        self.change(end, "task-start", "start-reopened", reopened)
        paused = self.write(before, "task-create", "paused", title="Paused", priority="p0")["task"]
        paused = self.change(before, "task-start", "start-paused", paused)
        paused = self.change(before, "task-pause", "pause", paused)
        self.change(in_week, "task-resume", "resume", paused)
        blocked = self.write(before, "task-create", "blocked", title="Blocked", priority="p1")["task"]
        unblock = {"blocked_work": "Waiting", "unblock_condition": "Ready"}
        opened = self.context_record(before, "block", blocked, "BLOCKER", {"status": "OPEN", **unblock})
        self.context_record(in_week, "unblock", blocked, "BLOCKER",
                            {"status": "RESOLVED", "outcome_md": "Ready", **unblock},
                            position=opened["context_position"], replaces_id=opened["records"][0]["record_id"],
                            refs=[{"type": "USER_CONFIRMATION", "note": "Synthetic evidence"}])

        zone = ZoneInfo("Etc/UTC")
        for date in (at("2026-11-21T01:00:00"), end, at("2026-12-05T01:00:00")):
            self.assertTrue(weekly.make_snapshot(self.directory, date, zone, date))
        first, second, third = [snapshot["totals"] for snapshot in weekly.load_snapshots(self.directory)]
        self.assertEqual(sum(first["created"].values()), 4)
        self.assertEqual(second["created"], weekly.empty_totals()["created"])
        self.assertEqual(second["advanced"], {"p0": 1, "p1": 1, "p2": 0, "p3": 1, "unset": 0})
        self.assertEqual(second["completed"], {"p0": 0, "p1": 0, "p2": 1, "p3": 1, "unset": 0})
        self.assertEqual(third["advanced"], {"p0": 0, "p1": 0, "p2": 1, "p3": 0, "unset": 0})

    def test_session_history_counts_four_saved_types_and_excludes_sessionless_and_state_changes(self):
        before = at("2026-11-28T00:59:00")
        end = at("2026-11-28T01:00:00")
        after = at("2026-11-28T01:03:00")
        next_end = at("2026-12-05T01:00:00")
        zone = ZoneInfo("Etc/UTC")
        task = self.write(before, "task-create", "task", title="Session sample")["task"]
        session = {"client": "codex", "session_id": "sample"}
        task = self.change(before, "claim", "claim", task, **session)
        run_id = task["active_run"]["run_id"]
        task = self.change(before, "task-pause", "pause", task)
        task = self.change(after, "task-resume", "resume", task)
        self.assertTrue(weekly.make_snapshot(self.directory, end, zone, end))
        original = weekly.snapshot_path(self.directory, end).read_bytes()
        self.assertEqual(json.loads(original)["totals"]["records"], 0)
        progress = {"processed_scope": ["fixture"], "impacts": []}
        saved = self.context_record(after, "progress", task, "PROGRESS", progress, source=session)
        saved = self.context_record(after, "decision", task, "DECISION", {}, position=saved["context_position"],
                                    source=session,
                                    refs=[{"type": "USER_CONFIRMATION", "note": "Synthetic evidence"}])
        saved = self.context_record(after, "blocker", task, "BLOCKER",
                                    {"status": "OPEN", "blocked_work": "Waiting", "unblock_condition": "Ready"},
                                    position=saved["context_position"], source=session)
        saved = self.context_record(after, "discussion", task, "QUESTION", {"status": "OPEN"},
                                    position=saved["context_position"], source=session)
        task = self.change(after, "handoff", "handoff", task, run_id=run_id, summary="Hand off",
                           body_md="Evidence", next_step="Continue")
        saved = self.context_record(after, "without-session", task, "PROGRESS", progress,
                                    position=saved["context_position"])
        self.context_record(after, "dashboard-without-chat", task, "PROGRESS", progress,
                            position=saved["context_position"], source={"client": "codex-dashboard", "session_id": "global"})
        self.assertTrue(weekly.make_snapshot(self.directory, next_end, zone, next_end))
        self.assertEqual(weekly.load_snapshots(self.directory)[-1]["totals"]["records"], 4)
        self.assertFalse(weekly.make_snapshot(self.directory, end, zone, after))
        self.assertEqual(weekly.snapshot_path(self.directory, end).read_bytes(), original)

    def test_cutoff_waits_for_write_already_in_progress(self):
        start = at("2026-11-28T00:59:59")
        end = at("2026-11-28T01:00:00")
        zone = ZoneInfo("Etc/UTC")
        reader_started = Event()

        def observe_reader(path, mode):
            if mode == "rw":
                reader_started.set()
            return connect(path, mode)

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(weekly, "connect", observe_reader):
            with closing(connect(self.db_path, "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                with patch("worklog_store.timestamp", return_value=start.isoformat()):
                    write_request(db, self.project, "task-create", {
                        **self.common, "operation_id": "cross-cutoff", "title": "Before cutoff", "priority": "p1",
                    })
                saved = pool.submit(weekly.make_snapshot, self.directory, end, zone, end)
                self.assertTrue(reader_started.wait(4))
                self.assertFalse(saved.done())
            self.assertTrue(saved.result(timeout=5))
        snapshot = weekly.load_snapshots(self.directory)[0]
        self.assertEqual(snapshot["totals"]["created"]["p1"], 1)
        self.assertFalse(weekly.make_snapshot(self.directory, end, zone, end))

    def test_config_timezone_validation(self):
        self.settings["timezone"] = "Asia/Singapore"
        self.write_settings()
        settings, zone = weekly.read_settings(self.directory)
        end = weekly.last_cutoff(at("2026-11-28T00:00:00"), settings, zone)
        self.assertEqual(end.isoformat(), "2026-11-28T01:00:00+08:00")
        self.settings["weekday"] = True
        self.write_settings()
        self.assertEqual(weekly.dashboard_weekly(directory=self.directory)["warning"],
                         "无法读取周快照配置。请核对 config.json。")

    def test_python39_codex_keeps_unreadable_registration_until_native_absence_is_confirmed(self):
        codex = self.home / ".codex/config.toml"
        codex.parent.mkdir()
        native = "/fixture/bin/codex"
        missing = subprocess.CompletedProcess([native], 0, '{"installed":[]}', "")
        unreadable = subprocess.CompletedProcess([native], 1, "", "invalid TOML")
        with patch.dict(sys.modules, {"tomllib": None}), patch.object(schedule.shutil, "which", return_value=native):
            with patch.object(schedule.subprocess, "run", side_effect=[unreadable, missing]) as probe:
                codex.write_text('[plugins."worklog-codex@worklog-codex"]\nenabled = false\n')
                self.assertIs(schedule.installed("codex", codex), True)
                probe.assert_not_called()
                codex.write_text("[broken")
                self.assertIsNone(schedule.installed("codex", codex))
                codex.write_text("[features]\nplugins = true\n")
                self.assertIs(schedule.installed("codex", codex), False)
                self.assertEqual(probe.call_count, 2)
                for call in probe.call_args_list:
                    self.assertEqual(call.args[0], [native, "plugin", "list", "--json"])
                    self.assertEqual(call.kwargs["env"]["CODEX_HOME"], str(codex.parent))

    def test_single_registration_catch_up_disable_and_uninstall(self):
        codex = self.home / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('[plugins."worklog-codex@worklog-codex"]\nenabled = false\n')
        opencode = self.home / ".config/opencode/opencode.jsonc"
        opencode.parent.mkdir(parents=True)
        opencode.write_text('{"plugins": [{"package":"github:floohubAI/worklog#main::path:gui/opencode","options":{}},], // keep\n}')
        launched = set()
        actions = []

        def launchctl(*args):
            op = args[0]
            if op == "bootstrap":
                launched.add(schedule.LABEL)
                actions.append(op)
            if op == "bootout":
                launched.remove(schedule.LABEL)
                actions.append(op)
            status = int(op == "print" and not launched)
            return subprocess.CompletedProcess(args, status)

        with patch.object(schedule.sys, "platform", "darwin"), patch.object(schedule, "launchctl", launchctl):
            self.assertEqual(schedule.register_schedule("codex", codex, home=self.home)["state"], "registered")
            self.assertEqual(schedule.register_schedule("opencode", opencode, home=self.home)["state"], "registered")
            self.assertEqual(actions, ["bootstrap"])
            state_path = self.directory / "schedule.json"
            state = weekly.read_json(state_path, {})
            state["startsAfter"] = at("2026-10-01T12:00:00").isoformat()
            weekly.save_json(state_path, state)
            now = at("2026-11-28T01:03:00")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "saved")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "exists")
            self.assertEqual(len(weekly.load_snapshots(self.directory)), 1)
            codex.unlink()
            opencode.write_text("malformed")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "exists")
            self.assertTrue(self.plist.exists())
            self.settings["enabled"] = False
            self.write_settings()
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "disabled")
            self.settings["enabled"] = True
            self.write_settings()
            self.assertEqual(schedule.run_scheduled(home=self.home, now=at("2026-12-05T01:03:00")), "waiting")
            opencode.write_text('{"plugins":[]}')
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "unregistered")
            self.assertEqual(actions, ["bootstrap", "bootout"])
            self.assertFalse(self.plist.exists())
            self.assertTrue((self.directory / "config.json").exists())
            self.assertTrue((self.directory / "projects.json").exists())
            self.assertEqual(len(weekly.load_snapshots(self.directory)), 1)

    def test_next_system_zone_cutoff_catches_up_without_duplicate_local_week(self):
        codex = self.home / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('[plugins."worklog-codex@worklog-codex"]\nenabled = true\n')
        self.settings["timezone"] = "system"
        self.write_settings()
        utc = ZoneInfo("Etc/UTC")
        old_end = at("2026-11-21T01:00:00")
        state_path = self.directory / "schedule.json"
        weekly.save_json(state_path, {
            "startsAfter": at("2026-11-20T02:00:00").isoformat(), "wasEnabled": True, "profiles": {},
            "schedule": schedule.schedule_key(weekly.read_settings(self.directory)[0], utc),
        })
        self.assertTrue(weekly.make_snapshot(self.directory, old_end, utc, old_end))
        original = weekly.snapshot_path(self.directory, old_end).read_bytes()

        with patch.object(weekly, "resolve_timezone", return_value=ZoneInfo("America/Los_Angeles")):
            # The same local week's later cutoff must not create a second historical result.
            now = at("2026-11-21T09:03:00")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "waiting")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "waiting")
        self.assertEqual(len(weekly.load_snapshots(self.directory)), 1)

        # The process resumes after the next local cutoff in a different system timezone.
        with patch.object(weekly, "resolve_timezone", return_value=ZoneInfo("Asia/Singapore")):
            now = at("2026-11-27T17:03:00")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "saved")
            self.assertEqual(schedule.run_scheduled(home=self.home, now=now), "exists")
        first, second = weekly.load_snapshots(self.directory)
        self.assertEqual(first["end"], "2026-11-21T01:00:00+00:00")
        self.assertEqual(second["start"], "2026-11-21T01:00:00+08:00")
        self.assertEqual(second["end"], "2026-11-28T01:00:00+08:00")
        self.assertEqual(weekly.snapshot_path(self.directory, old_end).read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
