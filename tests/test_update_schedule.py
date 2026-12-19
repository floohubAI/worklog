"""Offline verification of the shared update state and LaunchAgent entry point."""

from contextlib import contextmanager
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
import json
import multiprocessing
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import worklog_schedule as schedule
import worklog_update as update
from tests.test_update_sources import OLD_COMMIT, OPENCODE, SELECTOR, release, zip_bytes
from worklog_host_config import opencode_registrations
from worklog_update_guard import change_gate
from worklog_update_sources import OPENCODE_MANIFEST, discover_installations, query_updates
from worklog_weekly import load_snapshots, read_json, save_json, timestamp

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
def row(component, *, fingerprint="original", version="1.0.0", channel="registry"):
    return {"installation_id": component, "component": component, "fingerprint": fingerprint,
            "installed_version": version, "installed_revision": None,
            "channel": {"kind": channel}, "evidence": {}}


def result(installation, status="update_available", *, target=None):
    if status == "update_available" and target is None:
        target = {"version": "1.1.0"}
    return {**installation, "status": status, "target": target,
            "message": "受控渠道故障" if status == "failed" else None}


def process_check(home, trigger, installations, now, entered, release, waiting, output):
    calls = []
    lock = update.check_lock

    @contextmanager
    def announce_lock(directory):
        if waiting is not None:
            waiting.set()
        with lock(directory):
            yield

    def query(rows):
        calls.extend(item["installation_id"] for item in rows)
        if entered is not None:
            entered.set()
            if not release.wait(15):
                raise RuntimeError("Timed out waiting for the other checker")
        return [result(item, "failed" if item["component"] == "dsh" else "update_available") for item in rows]

    with patch.object(update, "discover_installations", return_value=installations), patch.object(
            update, "query_updates", side_effect=query), patch.object(update, "check_lock", announce_lock):
        receipt = update.check(trigger, home=home, clock=lambda: now)
        output.put(("first" if entered is not None else "second", calls, receipt))


class UpdateScheduleTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="worklog-update-schedule-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.directory, self.plist = schedule.paths(self.home)
        self.installations = [row("codex"), row("dsh")]
        discover = patch.object(update, "discover_installations", side_effect=lambda *args, **kwargs: self.installations)
        query = patch.object(update, "query_updates", side_effect=lambda rows: [result(item) for item in rows])
        self.discover = discover.start()
        self.query = query.start()
        self.addCleanup(discover.stop)
        self.addCleanup(query.stop)

    def check(self, now=START, trigger="auto", home=None):
        return update.check(trigger, home=self.home if home is None else home, clock=lambda: now)

    def status(self, now=START, home=None):
        return update.status(home=self.home if home is None else home, now=now)

    def launcher_profile(self):
        profile = self.home.resolve() / "custom-dsh-profile/package.json"
        save_json(profile, {"dependencies": {"worklog-dsh": "1.2.3"}})
        save_json(profile.parent / "node_modules/worklog-dsh/package.json",
                  {"name": "worklog-dsh", "version": "1.2.3"})
        config = {"timezone": "Etc/UTC", "enabled": True}
        save_json(self.directory / "config.json", {"weeklySnapshot": config})
        save_json(self.directory / "schedule.json", {
            "startsAfter": "2026-08-01T00:00:00+00:00", "wasEnabled": True,
            "profiles": {"dsh": [str(profile)]},
            "schedule": schedule.schedule_key({**schedule.DEFAULTS, **config}, ZoneInfo("Etc/UTC")),
        })
        return profile

    def install_opencode(self, selector=SELECTOR, *, cache=None, profile=None):
        cache = self.home / ".cache" if cache is None else cache
        profile = self.home / ".config/opencode/opencode.json" if profile is None else profile
        save_json(profile, {"plugins": [selector]})
        root = cache / f"opencode/npm/git-{OLD_COMMIT[:7]}-x/0.2.1"
        save_json(root / "package-lock.json", {"packages": {
            "": {"dependencies": {OPENCODE: selector}},
            f"node_modules/{OPENCODE}": {
                "version": "0.2.1",
                "resolved": f"git+ssh://git@github.com/floohubAI/worklog.git#{OLD_COMMIT}::path:gui/opencode",
            },
        }})
        save_json(root / f"node_modules/{OPENCODE}/package.json", {"name": OPENCODE, "version": "0.2.1"})
        return profile

    def install_skill(self, version="v1.0.0"):
        skill = self.home / ".agents/skills/worklog"
        files = {"SKILL.md": "# workLog\n", "scripts/worklog.py": "# original CLI\n",
                 "scripts/release-version.json": json.dumps({"version": version})}
        for member, content in files.items():
            path = skill / member
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return zip_bytes({f"worklog/{member}": content for member, content in files.items()})

    def test_first_automatic_check_background_and_panel_first_share_results(self):
        profile = self.launcher_profile()
        pending = self.status()
        self.assertTrue(pending["auto_enabled"])
        self.assertEqual([item["status"] for item in pending["installations"]], ["pending", "pending"])
        self.assertEqual(pending["installations"][0]["installed_version"], "1.0.0")
        self.assertFalse((self.directory / "update-status.json").exists())
        self.query.assert_not_called()

        background = schedule.run_background(home=self.home, now=START)
        self.assertEqual(background["state"], "saved")
        self.assertEqual(background["updates"]["checked_installation_ids"], ["codex", "dsh"])
        self.discover.assert_called_with(self.home, config_paths={"dsh": [str(profile)]}, environ=None)
        self.assertEqual(self.status()["installations"], background["updates"]["installations"])
        self.assertEqual(self.check()["state"], "waiting")

        with TemporaryDirectory(prefix="worklog-update-panel-first-") as other:
            self.assertEqual(self.status(home=other)["installations"][0]["status"], "pending")
            first = self.check(home=other)
            self.assertEqual(first["checked_installation_ids"], ["codex", "dsh"])
            self.assertEqual(self.check(home=other)["state"], "waiting")
            self.assertEqual(self.status(home=other)["installations"], first["installations"])
        self.assertEqual(self.query.call_count, 2)

    def test_per_installation_24_hours_and_missed_checks(self):
        self.check()
        self.installations[1] = row("dsh", fingerprint="new-installation", version="1.0.1")
        first_dsh = self.check(START + timedelta(hours=1))
        self.assertEqual(first_dsh["checked_installation_ids"], ["dsh"])
        boundary = START + timedelta(hours=24)
        self.assertEqual(self.check(boundary - timedelta(seconds=1))["state"], "waiting")
        self.assertEqual(self.check(boundary)["checked_installation_ids"], ["codex"])
        self.assertEqual(self.check(boundary + timedelta(hours=1))["checked_installation_ids"], ["dsh"])
        resumed = START + timedelta(days=7)
        self.assertEqual(self.check(resumed)["checked_installation_ids"], ["codex", "dsh"])
        self.assertEqual(self.check(resumed)["state"], "waiting")
        self.assertEqual(self.query.call_count, 5)

    def test_partial_failure_keeps_success_and_has_its_own_retry(self):
        initial = self.check()
        due = START + timedelta(hours=24)
        completed = due + timedelta(seconds=13)
        self.query.side_effect = lambda rows: [
            result(item, "failed" if item["component"] == "dsh" else "update_available", target={"version": "1.2.0"}
                   if item["component"] == "codex" else None) for item in rows
        ]
        clock = iter([due, completed])
        updated = update.check("auto", home=self.home, clock=clock.__next__)
        codex, dsh = updated["installations"]
        self.assertEqual(codex["last_success"]["at"], completed.isoformat(timespec="microseconds"))
        self.assertEqual(codex["target"], {"version": "1.2.0"})
        self.assertEqual(dsh["status"], "failed")
        self.assertEqual(dsh["last_success"], initial["installations"][1]["last_success"])
        self.assertEqual(dsh["target"], {"version": "1.1.0"})
        self.assertEqual(dsh["last_failure"], dsh["last_attempt"])
        self.assertEqual(dsh["last_failure"]["message"], "受控渠道故障")
        self.assertEqual(self.status(completed)["installations"], updated["installations"])
        retry = completed + timedelta(minutes=30)
        self.assertEqual(dsh["next_auto_check_at"], retry.isoformat(timespec="microseconds"))
        self.assertEqual(self.check(retry - timedelta(seconds=1))["state"], "waiting")

        self.query.side_effect = lambda rows: [result(item, target={"version": "1.2.3"}) for item in rows]
        retried = self.check(retry)
        self.assertEqual(retried["checked_installation_ids"], ["dsh"])
        self.assertEqual(retried["installations"][1]["target"], {"version": "1.2.3"})
        self.assertEqual(retried["installations"][1]["last_failure"], dsh["last_failure"])
        self.assertEqual(retried["installations"][1]["next_auto_check_at"],
                         (retry + timedelta(hours=24)).isoformat(timespec="microseconds"))

    def test_manual_checks_immediately_while_disabled_fresh_or_before_retry(self):
        self.check()
        modified = START + timedelta(seconds=1)
        before = self.status()["installations"]
        self.assertFalse(update.set_auto(False, home=self.home)["auto_enabled"])
        self.assertEqual(self.check(START + timedelta(days=2))["state"], "disabled")
        disabled = self.status()["installations"]
        self.assertEqual([item["last_attempt"] for item in disabled], [item["last_attempt"] for item in before])
        self.assertTrue(all(item["next_auto_check_at"] is None for item in disabled))
        self.query.side_effect = lambda rows: [result(item, "failed") for item in rows]
        failed = self.check(modified, "manual")
        self.assertEqual(failed["checked_installation_ids"], ["codex", "dsh"])
        self.assertTrue(all(item["status"] == "failed" for item in failed["installations"]))
        update.set_auto(True, home=self.home)
        self.assertEqual(self.check(modified)["state"], "waiting")
        self.assertEqual(self.check(modified, "manual")["checked_installation_ids"], ["codex", "dsh"])
        self.assertEqual(self.query.call_count, 3)

    def test_check_receipt_uses_setting_saved_during_the_query(self):
        for trigger, initial, final in (("auto", True, False), ("manual", False, True)):
            with self.subTest(trigger=trigger):
                update.set_auto(initial, home=self.home)

                def query(rows):
                    update.set_auto(final, home=self.home)
                    return [result(item) for item in rows]

                self.query.side_effect = query
                receipt = self.check(now=START + timedelta(days=1), trigger=trigger)
                self.assertEqual(receipt["state"], "checked")
                self.assertIs(receipt["auto_enabled"], final)
                for item in receipt["installations"]:
                    self.assertEqual(item["next_auto_check_at"], timestamp(START + timedelta(days=2)) if final else None)

    def test_changed_installation_hides_stale_targets_and_exposes_channel_state(self):
        self.check()
        for label, first, second in (
            ("content", row("codex", fingerprint="edited"), row("dsh", fingerprint="dsh-edit")),
            ("version & channel", row("codex", fingerprint="new-codex", version="1.1.0", channel="fixed"),
             row("dsh", fingerprint="new-dsh", channel="unknown")),
        ):
            with self.subTest(change=label):
                self.installations = [first, second]
                pending = self.status()["installations"]
                self.assertTrue(all(item["status"] == "pending" and item["target"] is None and item["last_success"] is None
                                    for item in pending))
                self.assertEqual([item["installed_version"] for item in pending],
                                 [first["installed_version"], second["installed_version"]])
                self.query.side_effect = lambda rows: [result(item, status) for item, status in zip(rows, ["locked", "manual"])]
                self.assertEqual([item["status"] for item in self.check()["installations"]], ["locked", "manual"])

    def test_same_version_skill_edit_invalidates_the_real_inventory_fingerprint(self):
        self.install_skill()
        cli = self.home / ".agents/skills/worklog/scripts/worklog.py"
        self.discover.side_effect = discover_installations
        before, = self.check()["installations"]
        self.assertEqual(before["status"], "update_available")
        cli.write_text("# edited CLI\n", encoding="utf-8")
        after, = self.status()["installations"]
        self.assertEqual(after["installation_id"], before["installation_id"])
        self.assertEqual(after["installed_version"], before["installed_version"])
        self.assertNotEqual(after["fingerprint"], before["fingerprint"])
        self.assertEqual((after["status"], after["target"]), ("pending", None))
        self.query.assert_called_once()

    def test_install_that_advances_during_query_has_no_obsolete_target(self):
        self.install_skill()
        self.discover.side_effect = discover_installations
        before, = self.status()["installations"]

        def query(rows):
            self.install_skill("v1.2.0")
            return [result(item, target={"version": "v1.1.0"}) for item in rows]

        self.query.side_effect = query
        response = self.check()
        after, = response["installations"]
        self.assertEqual(response["checked_installation_ids"], [before["installation_id"]])
        self.assertEqual((after["installed_version"], after["status"], after["target"]), ("v1.2.0", "pending", None))
        self.assertNotEqual(after["fingerprint"], before["fingerprint"])
        self.assertIsNone(after["last_attempt"])
        self.assertEqual(after, self.status()["installations"][0])
        self.assertEqual(read_json(self.directory / "update-status.json", None), {})

    def test_confirmed_channel_is_visible_when_release_inventory_cannot_be_proven(self):
        self.install_skill()
        self.discover.side_effect = discover_installations
        self.query.side_effect = lambda rows: query_updates(rows, releases=lambda: [])
        before, = self.status()["installations"]
        self.assertEqual(before["channel"]["kind"], "release")
        after, = self.check()["installations"]
        self.assertEqual((after["channel"], after["status"]), ({"kind": "unknown"}, "manual"))
        self.assertEqual(after["last_success"]["channel"], after["channel"])
        self.assertEqual(after["fingerprint"], before["fingerprint"])
        self.assertEqual(after, self.status()["installations"][0])

    def test_real_git_and_release_results_persist_and_are_queried_again_at_24_hours(self):
        current_archive = self.install_skill()
        self.install_opencode()
        self.discover.side_effect = discover_installations
        listings = [release(tag, f"worklog-skill-{tag}.zip") for tag in ("v1.0.0", "v1.1.0")]
        calls = []

        def git(source, ref, paths):
            calls.append(("git", ref, paths))
            return "2" * 40, {OPENCODE_MANIFEST: {"name": OPENCODE, "version": "0.2.2"}}

        def releases():
            calls.append(("releases",))
            return listings

        def asset(url):
            self.assertTrue(url.endswith("/worklog-skill-v1.0.0.zip"))
            return current_archive

        self.query.side_effect = lambda rows: query_updates(rows, git_reader=git, releases=releases, asset_reader=asset)
        first = self.check()
        after = {item["component"]: item for item in first["installations"]}
        self.assertEqual(after["opencode"]["target"]["version"], "0.2.2")
        self.assertEqual(after["opencode"]["installed_revision"], OLD_COMMIT)
        self.assertEqual(after["cli"]["target"]["version"], "v1.1.0")
        self.assertTrue((self.directory / "update-status.json").exists())
        self.assertEqual(self.status()["installations"], first["installations"])
        self.assertCountEqual(calls, [("git", "main", (OPENCODE_MANIFEST,)), ("releases",)])
        due = START + timedelta(hours=24)
        self.assertEqual(self.check(due - timedelta(seconds=1))["state"], "waiting")
        self.assertEqual(len(calls), 2)
        second = self.check(due)
        self.assertEqual(len(calls), 4)
        self.assertEqual(second["checked_installation_ids"], first["checked_installation_ids"])
        self.assertTrue(all(item["last_attempt"]["at"] == due.isoformat(timespec="microseconds")
                            for item in second["installations"]))

    def test_weekly_and_update_switches_and_reported_errors_are_independent(self):
        profile = self.launcher_profile()
        config_path = self.directory / "config.json"
        enabled = read_json(config_path, {})
        save_json(config_path, {"weeklySnapshot": {"enabled": False}})
        background = schedule.run_background(home=self.home, now=START)
        self.assertEqual((background["state"], background["updates"]["state"]), ("disabled", "checked"))

        update.set_auto(False, home=self.home)
        save_json(config_path, enabled)
        self.discover.reset_mock()
        background = schedule.run_background(home=self.home, now=START)
        self.assertEqual((background["state"], background["updates"]["state"]), ("waiting", "disabled"))
        week = START + timedelta(days=7)
        background = schedule.run_background(home=self.home, now=week)
        self.assertEqual((background["state"], background["updates"]["state"]), ("saved", "disabled"))
        self.discover.assert_not_called()

        update.set_auto(True, home=self.home)
        save_json(config_path, {"weeklySnapshot": {"enabled": "invalid"}})
        background = schedule.run_background(home=self.home, now=week)
        self.assertEqual((background["state"], background["updates"]["state"]), ("unavailable", "checked"))
        self.assertIn("周快照配置", background["message"])

        save_json(config_path, enabled)
        self.query.side_effect = OSError("受控后台故障")
        background = schedule.run_background(home=self.home, now=week + timedelta(days=7))
        self.assertEqual((background["state"], background["updates"]["state"]), ("saved", "unavailable"))
        self.assertEqual(background["updates"]["message"], "受控后台故障")
        save_json(self.directory / "update-config.json", [])
        background = schedule.run_background(home=self.home, now=week + timedelta(days=7))
        self.assertEqual((background["state"], background["updates"]["state"]), ("exists", "unavailable"))
        self.assertIn("布尔值", background["updates"]["message"])
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(schedule.main(["run", "--home", str(self.home)]), 0)
        self.assertEqual(json.loads(output.getvalue())["updates"]["state"], "unavailable")
        profile.unlink()
        with patch.object(schedule, "launchctl") as launchctl:
            background = schedule.run_background(home=self.home, now=week)
        self.assertEqual(background, {
            "state": "unregistered", "daily": {"state": "unregistered"}, "updates": {"state": "unregistered"},
        })
        launchctl.assert_called_once_with("bootout", f"{schedule.target()}/{schedule.job_label(self.home)}")
        self.assertFalse((self.directory / "schedule.json").exists())
        self.assertTrue((self.directory / "update-status.json").exists())
        self.assertEqual(self.query.call_count, 3)

    def test_unreadable_weekly_registration_uses_default_update_inventory(self):
        self.launcher_profile()
        path = self.directory / "schedule.json"
        for index, corrupted in enumerate(("[]", '{"profiles":null}', "{broken")):
            with self.subTest(corrupted=corrupted):
                path.write_text(corrupted, encoding="utf-8")
                background = schedule.run_background(home=self.home, now=START + timedelta(days=index))
                self.assertEqual((background["state"], background["updates"]["state"]), ("unavailable", "checked"))
                self.discover.assert_called_with(self.home, config_paths={}, environ=None)

    def test_explicit_home_ignores_unregistered_inherited_cache(self):
        cache = self.home / "unregistered-cache"
        self.install_opencode(cache=cache)
        self.discover.side_effect = discover_installations
        with patch.dict(os.environ, {"HOME": str(self.home), "XDG_CACHE_HOME": str(cache),
                                     "XDG_CONFIG_HOME": str(self.home / ".config")}):
            isolated, = self.status()["installations"]
            foreground, = update.status(now=START)["installations"]
        self.assertIsNone(isolated["installed_version"])
        self.assertEqual(foreground["installed_version"], "0.2.1")

    def test_invalid_update_history_is_a_structured_command_error(self):
        self.directory.mkdir(parents=True)
        path = self.directory / "update-status.json"
        commands = [["status"], ["check", "--trigger", "manual"]]
        for value in ([], {"codex": []}, {"codex": {"last_attempt": []}}, {"codex": {"last_success": {"at": 12}}}):
            save_json(path, value)
            for command in commands:
                with self.subTest(value=value, command=command), redirect_stdout(StringIO()) as output:
                    self.assertEqual(update.main([*command, "--home", str(self.home)]), 1)
                    self.assertEqual(json.loads(output.getvalue())["state"], "unavailable")

    def test_opencode_inventory_checks_both_registration_keys(self):
        path = self.home / "opencode.jsonc"
        path.write_text('{"plugin":["other", "worklog-opencode-gui@0.2.1"], // old\n'
                        '"plugins":[["worklog-opencode-gui@0.2.2", {}],],}', encoding="utf-8")
        self.assertEqual([row[::2] for row in opencode_registrations(path)],
                         [("plugin", "worklog-opencode-gui@0.2.1"), ("plugins", "worklog-opencode-gui@0.2.2")])
        path.write_text('{"plugin": [], "plugins": null}', encoding="utf-8")
        self.assertIsNone(schedule.installed("opencode", path))
        path.write_text('{"plugin": [], "plugin": ["worklog-opencode-gui"]}', encoding="utf-8")
        with self.assertRaises(ValueError):
            opencode_registrations(path)

    def test_refresh_preserves_loaded_job_and_settings_and_runs_new_files(self):
        self.home = self.home.resolve()
        self.directory, self.plist = schedule.paths(self.home)
        self.launcher_profile()
        registration = self.directory / "schedule.json"
        original_state = read_json(registration, {})
        config = (self.directory / "config.json").read_bytes()
        inventory = Path(schedule.__file__).parent
        self.install_skill("v1.2.3")
        skill = self.home / ".agents/skills/worklog"
        scripts = skill / "scripts"
        for name in schedule.RUNTIME_FILES:
            (scripts / name).write_bytes((inventory / name).read_bytes())
        checked = {f"scripts/{file.name}": sha256(file.read_bytes()).hexdigest() for file in scripts.iterdir()}

        managed = self.directory / "weekly-runtime/old-install"
        managed.mkdir(parents=True)
        (managed / "worklog_schedule.py").write_text("raise RuntimeError('old runtime')\n", encoding="utf-8")
        schedule.write_agent(self.plist, managed, self.home)
        plist = self.plist.read_bytes()
        args = plistlib.loads(plist)["ProgramArguments"]
        launchd_arguments = "arguments = {\n" + "\n".join(f"    {argument}" for argument in args) + "\n}"
        launchd_result = subprocess.CompletedProcess([], 0, stdout=launchd_arguments, stderr="")
        reference = f"{schedule.target()}/{schedule.job_label(self.home)}"
        with patch.object(schedule.sys, "platform", "darwin"), patch.object(schedule, "launchctl") as launchctl:
            launchctl.return_value = launchd_result
            with change_gate(self.directory):
                result = schedule.refresh_installed_schedule(self.home, skill, checked)
            self.assertEqual(result["state"], "refreshed", result)
            self.assertEqual(result["entry"], args[2])
            self.assertEqual(result["version"], [1, 2, 3])
            self.assertEqual([call.args for call in launchctl.call_args_list], [("print", reference)] * 2)
        self.assertEqual(self.plist.read_bytes(), plist)
        self.assertEqual((self.directory / "config.json").read_bytes(), config)
        current = read_json(registration, {})
        self.assertEqual(current.pop("runtime")["digest"], result["digest"])
        self.assertEqual(current, original_state)
        env = {"HOME": str(self.home), "PATH": os.defpath}
        background = json.loads(subprocess.check_output(args, env=env, cwd=self.home, timeout=15))
        self.assertIn("daily", background)
        with patch.object(schedule.sys, "platform", "darwin"), patch.object(schedule, "launchctl") as launchctl:
            launchctl.return_value = launchd_result
            (scripts / "worklog_schedule.py").write_text("# corrupted", encoding="utf-8")
            before = registration.read_bytes(), (managed / "worklog_schedule.py").read_bytes()
            invalid = schedule.refresh_installed_schedule(self.home, skill, checked)
            self.assertEqual(invalid["state"], "unavailable", invalid)
            self.assertEqual((registration.read_bytes(), (managed / "worklog_schedule.py").read_bytes()), before)

    def test_installing_another_host_preserves_an_unloaded_job(self):
        self.launcher_profile()
        state_path = self.directory / "schedule.json"
        baseline = read_json(state_path, {})
        baseline["dailyBackfillCompleted"] = "2026-08-02T00:00:00+00:00"
        save_json(state_path, baseline)
        config_path = self.directory / "config.json"
        old_runtime = self.directory / "weekly-runtime/original"
        schedule.write_agent(self.plist, old_runtime, self.home)
        profile = self.install_opencode()
        before = self.plist.read_bytes(), config_path.read_bytes()
        with patch.object(schedule.sys, "platform", "darwin"), patch.object(schedule, "launchctl") as launchctl:
            launchctl.return_value = subprocess.CompletedProcess([], 113, stdout="", stderr="Could not find service")
            result = schedule.register_schedule("opencode", profile, home=self.home, preserve_unloaded=True)
            self.assertEqual(result, {"state": "not_loaded"})
            launchctl.assert_called_once_with("print", f"{schedule.target()}/{schedule.job_label(self.home)}")
        saved = read_json(state_path, {})
        self.assertEqual(saved["profiles"].pop("opencode"), [str(profile.resolve())])
        self.assertEqual(saved, baseline)
        self.assertEqual((self.plist.read_bytes(), config_path.read_bytes()), before)
        self.assertFalse(old_runtime.exists())

    def test_refresh_keeps_unloaded_job_unloaded(self):
        self.launcher_profile()
        schedule.write_agent(self.plist, self.directory / "weekly-runtime/old-install", self.home)
        before = self.plist.read_bytes(), (self.directory / "schedule.json").read_bytes()
        with patch.object(schedule.sys, "platform", "darwin"), patch.object(schedule, "launchctl") as launchctl:
            launchctl.return_value = subprocess.CompletedProcess([], 113, stdout="", stderr="Could not find service")
            self.assertEqual(schedule.refresh_installed_schedule(self.home, self.home / "unused", {}),
                             {"state": "not_loaded"})
            launchctl.assert_called_once_with("print", f"{schedule.target()}/{schedule.job_label(self.home)}")
        self.assertEqual((self.plist.read_bytes(), (self.directory / "schedule.json").read_bytes()), before)

    def test_existing_launch_agent_upgrades_and_its_actual_command_persists_status(self):
        profile = self.launcher_profile()
        state_path = self.directory / "schedule.json"
        state = read_json(state_path, {})
        state["startsAfter"] = (datetime.now(timezone.utc) - timedelta(weeks=2)).isoformat()
        _, version, _ = schedule.runtime_payload()
        state["runtime"] = {"version": version, "digest": "old", "updateCheck": True, "updateNotifications": True}
        save_json(state_path, state)
        schedule.write_agent(self.plist, self.directory / "weekly-runtime/old", self.home)
        old_label = plistlib.loads(self.plist.read_bytes())["Label"]
        cache = self.home.resolve() / "custom-opencode-cache"
        opencode_profile = self.install_opencode(
            selector=SELECTOR.replace("#main", "#v0.2.1"), cache=cache,
            profile=self.home.resolve() / "custom-opencode-profile/opencode.json",
        )
        with patch.object(schedule.sys, "platform", "darwin"), patch.object(schedule, "launchctl") as launchctl:
            launchctl.return_value.returncode = 0
            self.assertEqual(schedule.register_schedule("dsh", profile, home=self.home)["state"], "registered")
            self.assertEqual([call.args[0] for call in launchctl.call_args_list], ["print", "bootout", "bootstrap"])
            launchctl.reset_mock()
            self.assertEqual(schedule.register_schedule("dsh", profile, home=self.home)["state"], "registered")
            self.assertEqual([call.args[0] for call in launchctl.call_args_list], ["print"])
            with patch.dict(os.environ, {"HOME": str(self.home), "XDG_CACHE_HOME": str(cache)}):
                self.assertEqual(schedule.register_schedule("opencode", opencode_profile, home=self.home)["state"],
                                 "registered")
        self.assertEqual(read_json(state_path, {})["opencodeCacheHome"], str(cache))
        self.assertTrue(read_json(state_path, {})["runtime"]["dailySnapshots"])
        self.assertTrue(read_json(state_path, {})["runtime"]["updateNotifications"])
        launch_agent = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(launch_agent["Label"], old_label)
        self.assertTrue(launch_agent["RunAtLoad"])
        self.assertEqual(launch_agent["StartInterval"], 60)
        args = launch_agent["ProgramArguments"]
        self.assertEqual(args[3:], ["run", "--home", str(self.home)])
        runtime = Path(args[2]).parent
        self.assertEqual({path.name for path in runtime.iterdir()}, set(schedule.RUNTIME_FILES))

        env = {"HOME": str(self.home), "PATH": os.defpath, "XDG_CACHE_HOME": str(self.home / "unrelated-cache")}
        background = json.loads(subprocess.check_output(args, env=env, cwd=self.home, timeout=15))
        self.assertEqual((background["state"], background["updates"]["state"]), ("saved", "checked"))
        self.assertEqual(background["update_notification"], {"state": "idle"})
        self.assertEqual(len(load_snapshots(self.directory)), 1)
        saved = json.loads(subprocess.check_output(
            [sys.executable, "-B", str(runtime / "worklog_update.py"), "status", "--home", str(self.home)],
            env=env, cwd=self.home, timeout=15,
        ))
        self.assertEqual(saved["installations"], background["updates"]["installations"])
        dsh, opencode = saved["installations"]
        self.assertEqual((dsh["installed_version"], dsh["status"]), ("1.2.3", "locked"))
        self.assertEqual(dsh["evidence"]["config_paths"], [str(profile)])
        self.assertEqual((opencode["installed_version"], opencode["status"]), ("0.2.1", "locked"))
        self.assertEqual(opencode["installed_revision"], OLD_COMMIT)
        self.assertEqual(opencode["evidence"]["config_paths"], [str(opencode_profile)])
        env.pop("XDG_CACHE_HOME")
        other_host = json.loads(subprocess.check_output(
            [sys.executable, "-B", str(runtime / "worklog_update.py"), "status"],
            env=env, cwd=self.home, timeout=15,
        ))
        self.assertEqual(other_host["installations"], saved["installations"])
        self.assertEqual(json.loads(subprocess.check_output(
            args, env=env, cwd=self.home, timeout=15,
        ))["updates"]["state"], "waiting")

    def overlapping_checks(self, trigger, now):
        ctx = multiprocessing.get_context("spawn")
        entered, release, waiting = ctx.Event(), ctx.Event(), ctx.Event()
        output = ctx.Queue()
        self.addCleanup(output.close)
        first = ctx.Process(target=process_check,
                            args=(self.home, trigger, self.installations, now, entered, release, None, output))
        second = ctx.Process(target=process_check,
                             args=(self.home, "manual", self.installations, now, None, None, waiting, output))
        started = []
        try:
            first.start()
            started.append(first)
            self.assertTrue(entered.wait(10))
            second.start()
            started.append(second)
            self.assertTrue(waiting.wait(10))
            # The read API is usable while the first process is still querying.
            self.assertEqual(self.status(now)["installations"][1]["status"], "update_available")
            release.set()
            received = {trigger: (calls, receipt) for trigger, calls, receipt in
                        [output.get(timeout=10), output.get(timeout=10)]}
        finally:
            release.set()
            for process in started:
                process.join(10)
                if process.is_alive():
                    process.terminate()
                    process.join(5)
        self.assertEqual([process.exitcode for process in started], [0, 0])
        return received["first"], received["second"]

    def test_cross_process_overlaps_share_failure_and_only_query_remaining_rows(self):
        self.check()
        now = START + timedelta(hours=24)
        self.installations[0] = row("codex", fingerprint="codex-reinstalled")
        self.check(now - timedelta(seconds=1))
        (calls, auto_receipt), (manual_calls, manual_receipt) = self.overlapping_checks("auto", now)
        self.assertEqual(calls, ["dsh"])
        self.assertEqual(manual_calls, ["codex"])
        self.assertEqual(manual_receipt["reused_installation_ids"], ["dsh"])
        self.assertEqual(manual_receipt["installations"][1], auto_receipt["installations"][1])
        self.assertEqual(manual_receipt["installations"][1]["status"], "failed")
        self.assertEqual(self.status(now)["installations"], manual_receipt["installations"])

    def test_cross_process_manual_checks_share_every_result_with_auto_disabled(self):
        self.check()
        update.set_auto(False, home=self.home)
        (first_calls, first), (second_calls, second) = self.overlapping_checks("manual", START)
        self.assertEqual(first_calls, ["codex", "dsh"])
        self.assertEqual(second_calls, [])
        self.assertEqual(second["state"], "reused")
        self.assertEqual(second["reused_installation_ids"], first["checked_installation_ids"])
        self.assertEqual(second["installations"], first["installations"])


if __name__ == "__main__":
    unittest.main()
