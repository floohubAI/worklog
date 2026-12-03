"""Offline checks for the fixed update app and automatic notifications."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import plistlib
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from gui.codex.build_local import build_full_package
from gui.codex.install import extract_skill
from scripts.package_skill import NATIVE_EXECUTABLE, build_package
import worklog_schedule as schedule
import worklog_update as updates
import worklog_update_native as native
from tests.test_update_schedule import START, result as check_result, row as inventory_row
from worklog_update_sources import _release_asset_url
from worklog_weekly import save_json

ROOT = Path(__file__).resolve().parents[1]
APP_ENV = "WORKLOG_TEST_MACOS_UPDATE_APP"


def row(identity, version="1.1.0", state="update_available"):
    return {"installation_id": identity, "status": state, "target": {"version": version}}


def snapshot(*installations, enabled=True):
    return {"state": "checked", "auto_enabled": enabled, "installations": installations}


class NativeUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="worklog-update-native-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.app = native.app_path(self.home)
        self.executable = self.app.parent / native.APP_EXECUTABLE
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b"synthetic executable")
        self.executable.chmod(0o755)
        self.ledger = self.home / ".local/share/worklog/update-notifications/submitted.json"
        darwin = patch.object(native.sys, "platform", "darwin")
        darwin.start()
        self.addCleanup(darwin.stop)

    def test_open_uses_one_fixed_local_bundle_and_can_fail_safely(self):
        with patch.object(native.subprocess, "run") as run:
            self.assertEqual(native.open_detail(home=self.home), {"state": "opened"})
            run.assert_called_once_with(
                ["/usr/bin/open", "-a", str(self.app), "--args", "--detail-home", str(self.home)],
                check=True, capture_output=True, timeout=8,
            )
            run.side_effect = subprocess.CalledProcessError(1, ["open"])
            self.assertEqual(native.open_detail(home=self.home)["code"], "update_detail_unavailable")
            run.reset_mock()
            self.executable.chmod(0o644)
            self.assertEqual(native.open_detail(home=self.home)["code"], "update_detail_unavailable")
            run.assert_not_called()

    def test_failed_and_denied_receipts_are_retried_and_only_live_targets_are_recorded(self):
        current = snapshot(row("codex:a"), row("codex:b"), row("locked", state="locked"),
                           row("stale", state="failed"))
        with patch.object(native.time, "time", return_value=1000) as clock, patch.object(native, "submit", side_effect=[
            subprocess.TimeoutExpired("open", 8), "permission_required", "unavailable", "submitted", "submitted"
        ]) as submit:
            for state in ("unavailable", "permission_required", "unavailable"):
                self.assertEqual(native.notify(current, home=self.home)["state"], state)
                self.assertFalse(self.ledger.exists())
                clock.return_value += native.RETRY_DELAY_SECONDS
            self.assertEqual(native.notify(current, home=self.home)["state"], "submitted")
            self.assertEqual(json.loads(self.ledger.read_text()), {"codex:a": ["1.1.0"], "codex:b": ["1.1.0"]})
            self.assertEqual(native.notify(current, home=self.home)["state"], "idle")
            self.assertEqual(submit.call_count, 4)
            self.assertEqual(native.notify(snapshot(row("codex:a", "1.2.0")), home=self.home)["state"], "submitted")
            self.assertEqual(submit.call_args.args[2], [("codex:a", "1.2.0")])
            self.assertEqual(native.notify(current, home=self.home)["state"], "idle")
            self.assertEqual(native.notify(snapshot(row("codex:a", "1.3.0"), enabled=False),
                                           home=self.home)["state"], "idle")
            self.assertEqual(submit.call_count, 5)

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
            return "submitted"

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
                patch.object(native, "notify", return_value={"state": "permission_required"}) as notify:
            result = schedule.run_background(home=self.home)
        self.assertEqual(result["state"], "disabled")
        self.assertEqual(result["updates"], current)
        self.assertEqual(result["update_notification"], {"state": "permission_required"})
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
                patch.object(native, "submit", side_effect=["permission_required", "submitted"]) as submit:
            def background():
                result = schedule.run_background(home=self.home, now=START)
                return result["updates"]["state"], result["update_notification"]["state"]

            self.assertEqual(background(), ("checked", "permission_required"))
            for elapsed in (60, native.RETRY_DELAY_SECONDS - 1):
                clock.return_value = 1000 + elapsed
                self.assertEqual(background(), ("waiting", "permission_required"))
                submit.assert_called_once()
            self.assertFalse(self.ledger.exists())
            clock.return_value = 1000 + native.RETRY_DELAY_SECONDS
            self.assertEqual(background(), ("waiting", "submitted"))
            self.assertEqual(background(), ("waiting", "idle"))
            query.assert_called_once()
            self.assertEqual(submit.call_count, 2)

    def test_receipt_comes_from_fixed_background_open_and_temporary_file_is_removed(self):
        self.ledger.parent.mkdir(parents=True)
        pairs = [("a", "1"), ("b", "1")]
        launches = []

        def launcher(argv, **options):
            self.assertEqual(argv[:7], ["/usr/bin/open", "-g", "-n", "-a", str(self.app), "--args", "--notify"])
            self.assertEqual(argv[8:], ["2", native.notification_id(pairs), str(self.home)])
            self.assertEqual(options, {"check": True, "capture_output": True, "timeout": 8})
            launches.append(argv[7:10])
            (self.ledger.parent / argv[7] / "receipt").write_text("submitted", encoding="ascii")

        with patch.object(native.subprocess, "run", side_effect=launcher):
            self.assertEqual(native.submit(self.app, self.ledger.parent, pairs, home=self.home), "submitted")
            self.assertEqual(native.submit(self.app, self.ledger.parent, list(reversed(pairs)), home=self.home),
                             "submitted")
        self.assertNotEqual(launches[0][0], launches[1][0])
        self.assertEqual(launches[0][2], launches[1][2])
        self.assertEqual(list(self.ledger.parent.iterdir()), [])

    def test_optional_skill_package_installs_only_the_fixed_executable_as_executable(self):
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundlePackageType": "APPL", "CFBundleExecutable": "worklog-updates",
        }))
        with patch("scripts.package_skill.verify_macos_app") as verify:
            package = build_package(self.home / "package", macos_update_app=self.app)
        verify.assert_called_once_with(self.app)
        with ZipFile(package) as archive:
            self.assertEqual(archive.getinfo(NATIVE_EXECUTABLE).external_attr >> 16 & 0o777, 0o755)
        target = self.home / "isolated-skill"
        extract_skill(package, target)
        relative = Path(NATIVE_EXECUTABLE).relative_to("worklog")
        self.assertTrue(os.access(target / relative, os.X_OK))
        self.assertFalse(os.access(target / "scripts/worklog_update.py", os.X_OK))
        bare = build_package(self.home / "no-native")
        with ZipFile(bare) as archive:
            self.assertNotIn(NATIVE_EXECUTABLE, archive.namelist())
            self.assertIn("worklog/scripts/worklog_update_native.py", archive.namelist())

    def test_invalid_explicit_native_candidate_and_conflicting_build_modes_are_rejected(self):
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundlePackageType": "APPL", "CFBundleExecutable": "worklog-updates",
        }))
        if Path("/usr/bin/codesign").is_file():
            with self.assertRaisesRegex(ValueError, "签名无法验证"):
                build_package(self.home / "unsigned", macos_update_app=self.app)
        command = subprocess.run(
            [sys.executable, "-B", str(ROOT / "gui/codex/build_local.py"), "--release-assets", "--marketplace",
             "--output-dir", str(self.home / "conflict")], capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(command.returncode, 2)
        self.assertIn("--release-assets 和 --marketplace 不能同时使用", command.stderr)
        self.assertFalse((self.home / "conflict").exists())

    @unittest.skipUnless(os.getenv(APP_ENV), f"set {APP_ENV} to the precompiled signed bundle")
    def test_precompiled_app_resolves_its_own_home_and_formats_all_rows_without_appkit(self):
        compiled = Path(os.environ[APP_ENV])
        bundle = build_full_package(self.home / "package", candidate_version="0.7.21",
                                    candidate_cli_version="v0.7.21", macos_update_app=compiled)
        package = self.home / "worklog-skill-v0.7.21.zip"
        with ZipFile(bundle) as full:
            package.write_bytes(full.read("worklog-codex-gui-v0.7.21/worklog-skill-v0.7.21.zip"))
        with patch.object(sys, "path", sys.path.copy()):
            ensure_skill = runpy.run_path(str(ROOT / "scripts/install-worklog.py"))["ensure_skill"]
        app_home = self.home / "isolated-home"
        pure = build_package(self.home / "pure", candidate_version="v0.7.21")
        self.assertEqual(ensure_skill(app_home, pure, False)["state"], "installed")
        self.assertEqual(ensure_skill(app_home, package, True)["state"], "installed")
        installed = ensure_skill(app_home, package, False)
        self.assertEqual(installed["state"], "reused")
        skill = Path(installed["path"])
        binary = skill / Path(NATIVE_EXECUTABLE).relative_to("worklog")
        plist = binary.parents[1] / "Info.plist"
        original = plist.read_bytes()
        plist.write_bytes(original + b"\n")
        self.assertEqual(ensure_skill(app_home, package, True)["state"], "installed")
        self.assertEqual(plist.read_bytes(), original)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(binary.parents[2])], check=True)
        config = app_home / ".local/share/worklog/update-config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"enabled":false}', encoding="ascii")
        profile = self.home / "custom-profile/package.json"
        save_json(profile, {"dependencies": {"worklog-dsh": "1.2.3"}})
        save_json(profile.parent / "node_modules/worklog-dsh/package.json",
                  {"name": "worklog-dsh", "version": "1.2.3"})
        registration = config.with_name("schedule.json")
        save_json(registration, {"profiles": {"dsh": [str(profile)]}})
        backing = self.home / "shared-skill"
        skill.rename(backing)
        skill.symlink_to(backing, target_is_directory=True)
        display = subprocess.check_output([str(binary), "--read-status", str(app_home)], text=True, timeout=10)
        for label in ("CLI／Skill", "已安装版本", "v0.7.21", "尚未检查", str(profile), "1.2.3", "DeepSeek Harness"):
            self.assertIn(label, display)
        receipt = subprocess.check_output(
            [str(binary), "--read-transaction", str(app_home)], text=True, timeout=10,
        )
        self.assertIn("当前没有更新操作。", receipt)
        rejected = subprocess.run([str(binary), "--read-status", str(self.home)],
                                  capture_output=True, text=True, timeout=10)
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ""))
        rejected_transaction = subprocess.run([str(binary), "--read-transaction", str(self.home)],
                                              capture_output=True, text=True, timeout=10)
        self.assertEqual((rejected_transaction.returncode, rejected_transaction.stdout), (1, ""))
        self.assertEqual(config.read_text(), '{"enabled":false}')
        self.assertCountEqual(config.parent.iterdir(), [config, registration])

        pairs = [("dsh:two", "1.1.0"), ("cli:one", "1.2.0")]
        receipt_directory = config.parent / "update-notifications"
        receipt_directory.mkdir()
        run = subprocess.run

        def validate_helper(argv, **_):
            simulated = run([str(binary), "--validate-notify", *argv[6:]], capture_output=True, text=True, timeout=10)
            self.assertEqual((simulated.returncode, simulated.stdout.strip()), (0, native.notification_id(pairs)))
            invalid = run([str(binary), "--validate-notify", *argv[6:9], "request-from-receipt", argv[10]],
                          capture_output=True, text=True, timeout=10)
            self.assertEqual(invalid.returncode, 1)
            (receipt_directory / argv[7] / "receipt").write_text("submitted", encoding="ascii")

        with patch.object(native.subprocess, "run", side_effect=validate_helper):
            self.assertEqual(native.submit(binary.parents[2], receipt_directory, pairs, home=app_home), "submitted")

        known = {"component": "dsh", "installation_id": "dsh:one", "installed_version": "1.0.0",
                 "target": {"version": "1.1.0"}, "channel": {"kind": "registry", "selector": "^1.0.0"},
                 "status": "update_available",
                 "evidence": {"config_paths": ["/synthetic/first"], "installed_path": "/same/install"}}
        failed = {**known, "installation_id": "dsh:two", "installed_version": "1.0.2", "status": "failed",
                  "channel": {"kind": "release", "source": "Github Releases"},
                  "evidence": {"config_paths": ["/synthetic/second"], "installed_path": "/same/install"},
                  "message": "受控查询失败",
                  "last_success": {"status": "update_available", "at": "2026-12-02T00:00:00Z"}}
        locked = {**known, "target": None, "status": "locked", "message": "固定在合成版本",
                  "channel": {"kind": "fixed", "selector": "1.0.0"}}
        unknown = {**known, "target": None, "status": "manual", "channel": {"kind": "unknown"}}
        output = subprocess.run(
            [str(binary), "--describe-status"], input=json.dumps(
                {"state": "ready", "installations": [known, failed, locked, unknown]}
            ), text=True, capture_output=True, check=True, timeout=10,
        ).stdout
        for label in ("/synthetic/first", "软件包注册表 · ^1.0.0", "/synthetic/second", "正式发布 · Github Releases",
                      "最近一次检查失败", "受控查询失败", "上次成功检查", "上次确认的目标版本　1.1.0",
                      "已锁定", "固定在合成版本", "未知", "需手动处理"):
            self.assertIn(label, output)
        self.assertIn("安装位置　/same/install\n配置　/synthetic/first", output)
        self.assertIn("安装位置　/same/install\n配置　/synthetic/second", output)

        stalled_python = self.home / "bin/python3"
        stalled_python.parent.mkdir()
        stalled_python.write_text("#!/bin/sh\nexec /bin/sleep 30\n", encoding="ascii")
        stalled_python.chmod(0o755)
        stalled = run([str(binary), "--read-status", str(app_home)], capture_output=True, text=True, timeout=12,
                      env={**os.environ, "PATH": str(stalled_python.parent)})
        self.assertEqual((stalled.returncode, stalled.stdout), (1, ""))

        # The real installed service previews only the saved eligible target.
        skill.unlink()
        backing.rename(skill)
        version = "v0.7.22"
        target = {"version": version, "asset_url": _release_asset_url(version, f"worklog-skill-{version}.zip"),
                  "sha256": "a" * 64}

        def checked(items):
            return [check_result(item, target=target) if item["component"] == "cli" else
                    check_result(item, "locked") for item in items]

        with patch.object(updates, "query_updates", side_effect=checked):
            updates.check("manual", home=app_home, clock=lambda: START)
        service = skill / "scripts/worklog_update_transaction.py"
        command = [sys.executable, "-E", "-s", "-B", str(service)]
        preview = json.loads(subprocess.check_output([*command, "preview", "--home", str(app_home)],
                                                     text=True, timeout=12))
        self.assertEqual(preview["state"], "ready", preview)
        self.assertRegex(preview["plan_id"], r"^[a-f0-9]{32}$")
        [selected] = [entry for entry in preview["items"] if entry["state"] == "planned"]
        self.assertEqual((selected["component"], selected["installed_version"], selected["target_version"]),
                         ("cli", "v0.7.21", version))
        [locked] = [entry for entry in preview["items"] if entry["state"] == "manual"]
        self.assertEqual((locked["component"], locked["installed_version"], locked["channel"]["kind"]),
                         ("dsh", "1.2.3", "fixed"))
        unchanged = subprocess.check_output([str(binary), "--read-status", str(app_home)],
                                            text=True, timeout=10)
        self.assertIn("已安装版本　v0.7.21", unchanged)
        self.assertIn("已安装版本　1.2.3", unchanged)

    @unittest.skipUnless(os.getenv(APP_ENV), f"set {APP_ENV} to the precompiled signed bundle")
    def test_precompiled_app_formats_exact_confirmation_and_retry_scope(self):
        binary = Path(os.environ[APP_ENV]) / "Contents/MacOS/worklog-updates"
        cli = {"component": "cli", "installation_id": "cli:shared", "installed_version": "v0.7.21",
               "target_version": "v0.7.22", "channel": {"kind": "release"}, "state": "planned",
               "retryable": False}
        codex = {**cli, "component": "codex", "installation_id": "codex:custom",
                 "installation_path": "/synthetic/custom/codex/config.toml", "installed_version": "0.4.1",
                 "target_version": "0.4.2", "channel": {"kind": "git", "ref": "main"}}
        manual = {**cli, "component": "dsh", "installation_id": "dsh:rolling",
                  "channel": {"kind": "registry", "selector": "^0.2.0"}, "state": "manual",
                  "message": "当前原生命令无法保留原选择器。"}
        installed = {**manual, "installation_id": "dsh:release", "state": "installed", "message": None,
                     "channel": {"kind": "release"}, "host_reload": "dsh"}

        def describe(state, items, **fields):
            return subprocess.run([str(binary), "--describe-transaction"], text=True, capture_output=True,
                                  input=json.dumps({"state": state, "items": items, **fields}),
                                  check=True, timeout=10).stdout

        preflight = {**codex, "message": "请先完全退出 Codex。"}
        plan = "a" * 32
        display = describe("ready", [cli, preflight, manual], plan_id=plan)
        preview, explanation = display.split("\n\n需手动处理\n\n", 1)
        for label in ("本次确认的更新", "CLI／Skill", "v0.7.21", "v0.7.22",
                      "/synthetic/custom/codex/config.toml", "Git · main", "0.4.1", "0.4.2"):
            self.assertIn(label, preview)
        self.assertNotIn("DeepSeek Harness", preview)
        self.assertIn(preflight["message"], preview)
        self.assertNotIn("OpenCode", display)
        self.assertIn("软件包注册表 · ^0.2.0", explanation)
        self.assertIn(manual["message"], explanation)
        self.assertNotIn("本次确认的更新", describe("ready", [cli], plan_id="invalid"))

        waiting = {**codex, "state": "waiting", "message": "请先完全退出 Codex。",
                   "retryable": True, "retry_installation_ids": ["codex:custom", "cli:shared"]}
        approved_items = [waiting, {**cli, "state": "waiting"}, installed]
        display = describe("waiting", approved_items, plan_id=plan)
        self.assertIn("等待退出", display)
        self.assertIn(waiting["message"], display)
        self.assertIn("已写入新版", display)
        self.assertIn("请重新打开 DeepSeek Harness 以加载新版", display)
        scope = display.split("将处理以下已确认的安装\n", 1)[1]
        self.assertIn("Codex GUI", scope)
        self.assertIn("CLI／Skill", scope)
        self.assertNotIn("DeepSeek Harness", scope)
        self.assertNotIn("将处理以下已确认", describe("working", approved_items, plan_id=plan))
        self.assertNotIn("将处理以下已确认", describe("waiting", [waiting], plan_id=plan))
        self.assertNotIn("将处理以下已确认", describe("waiting", approved_items))
        self.assertNotIn("将处理以下已确认", describe("waiting", approved_items, plan_id="invalid"))
        self.assertNotIn("将处理以下已确认", describe("waiting", approved_items, plan_id=f"{plan}\n"))
        self.assertIn("请重新预览并确认", describe("confirmation_required", []))
        self.assertIn("将先恢复以下安装", describe("partial", [
            {**waiting, "state": "recovery_required", "retry_installation_ids": ["codex:custom"]},
        ], plan_id=plan))


if __name__ == "__main__":
    unittest.main()
