"""Offline checks for workLog background update reminders."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import worklog_schedule as schedule
import worklog_update_native as native
from tests.test_update_schedule import START, result as check_result, row as inventory_row
from worklog_weekly import save_json



def row(identity, version="1.1.0", state="update_available"):
    return {"installation_id": identity, "status": state, "target": {"version": version}}


def snapshot(*installations, enabled=True):
    return {"state": "checked", "auto_enabled": enabled, "installations": installations}


class NativeUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="worklog-update-native-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.ledger = self.home / ".local/share/worklog/update-notifications/submitted.json"
        darwin = patch.object(native.sys, "platform", "darwin")
        darwin.start()
        self.addCleanup(darwin.stop)

    def test_os_notification_uses_fixed_program_and_no_install_action(self):
        with patch.object(native.subprocess, "run") as run:
            native.submit(2)
        run.assert_called_once_with(
            ["/usr/bin/osascript", "-e",
             'display notification "workLog 有可用更新（2 项）。请在工作台或项目侧栏查看版本并发起升级请求。" with title "workLog 更新"'],
            check=True, capture_output=True, timeout=8,
        )

    def test_failed_notification_does_not_consume_the_reminder(self):
        current = snapshot(row("codex:a"), row("codex:b"), row("locked", state="locked"),
                           row("stale", state="failed"))
        with patch.object(native.time, "time", return_value=1000) as clock, patch.object(
                native, "submit", side_effect=[subprocess.TimeoutExpired("osascript", 8), None, None]) as submit:
            self.assertEqual(native.notify(current, home=self.home)["state"], "unavailable")
            self.assertFalse(self.ledger.exists())
            self.assertEqual(native.notify(current, home=self.home)["state"], "unavailable")
            submit.assert_called_once_with(2)
            clock.return_value += native.RETRY_DELAY_SECONDS
            self.assertEqual(native.notify(current, home=self.home)["state"], "submitted")
            self.assertEqual(json.loads(self.ledger.read_text()), {"codex:a": ["1.1.0"], "codex:b": ["1.1.0"]})
            self.assertEqual(native.notify(current, home=self.home)["state"], "idle")
            self.assertEqual(native.notify(snapshot(row("codex:a", "1.2.0")), home=self.home)["state"], "submitted")
            submit.assert_called_with(1)
            self.assertEqual(native.notify(snapshot(row("codex:a", "1.3.0"), enabled=False),
                                           home=self.home)["state"], "idle")
            self.assertEqual(submit.call_count, 3)

    def test_overlapping_launch_agent_runs_submit_once(self):
        entered, waiting, release = Event(), Event(), Event()
        lock = native.delivery_lock

        @contextmanager
        def announce_lock(directory):
            if entered.is_set():
                waiting.set()
            with lock(directory):
                yield

        def receipt(*_, **__):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Timed out waiting for second notification launcher")

        with patch.object(native, "submit", side_effect=receipt) as submit, \
                patch.object(native, "delivery_lock", announce_lock), ThreadPoolExecutor(2) as pool:
            first = pool.submit(native.notify, snapshot(row("cli:a")), home=self.home)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(native.notify, snapshot(row("cli:a")), home=self.home)
                self.assertTrue(waiting.wait(5))
            finally:
                release.set()
            self.assertEqual([first.result(5), second.result(5)], [{"state": "submitted"}, {"state": "idle"}])
            submit.assert_called_once()

    def test_background_result_stays_separate_from_channel_query_and_weekly_report(self):
        current = snapshot(row("cli:a"))
        with patch.object(schedule, "run_scheduled", return_value="disabled"), \
                patch("worklog_update.check", return_value=current), \
                patch.object(native, "notify", return_value={"state": "unavailable"}) as notify:
            result = schedule.run_background(home=self.home)
        self.assertEqual(result["state"], "disabled")
        self.assertEqual(result["updates"], current)
        self.assertEqual(result["update_notification"], {"state": "unavailable"})
        notify.assert_called_once_with(current, home=self.home)

    def test_does_not_submit_after_saved_check_or_settings_have_changed(self):
        available = {**row("cli:a"), "last_attempt": {"id": "earlier-check"}}
        directory = self.ledger.parent.parent
        save_json(directory / "update-status.json", {"cli:a": {"last_attempt": {"id": "new-check"}}})
        with patch.object(native, "submit") as submit:
            self.assertEqual(native.notify(snapshot(available), home=self.home), {"state": "idle"})
            save_json(directory / "update-status.json", {"cli:a": {"last_attempt": {"id": "earlier-check"}}})
            save_json(directory / "update-config.json", {"enabled": False})
            self.assertEqual(native.notify(snapshot(available), home=self.home), {"state": "idle"})
            submit.assert_not_called()

    def test_background_retries_cached_waiting_target_after_cooldown_and_deduplicates(self):
        installed = inventory_row("dsh")
        with patch.object(schedule, "run_scheduled", return_value="disabled"), \
                patch("worklog_update.discover_installations", return_value=[installed]), \
                patch("worklog_update.query_updates", return_value=[check_result(installed)]) as query, \
                patch.object(native.time, "time", return_value=1000) as clock, \
                patch.object(native, "submit", side_effect=[OSError("Notification submission failed"), None]) as submit:
            def background():
                result = schedule.run_background(home=self.home, now=START)
                return result["updates"]["state"], result["update_notification"]["state"]

            self.assertEqual(background(), ("checked", "unavailable"))
            for elapsed in (60, native.RETRY_DELAY_SECONDS - 1):
                clock.return_value = 1000 + elapsed
                self.assertEqual(background(), ("waiting", "unavailable"))
                submit.assert_called_once()
            self.assertFalse(self.ledger.exists())
            clock.return_value = 1000 + native.RETRY_DELAY_SECONDS
            self.assertEqual(background(), ("waiting", "submitted"))
            self.assertEqual(background(), ("waiting", "idle"))
            query.assert_called_once()
            self.assertEqual(submit.call_count, 2)


if __name__ == "__main__":
    unittest.main()
