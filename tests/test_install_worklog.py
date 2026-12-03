"""Fixtures for the detection and sequencing of the top-level installer."""

from argparse import Namespace
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


spec = spec_from_file_location("install_worklog", Path(__file__).resolve().parents[1] / "scripts/install-worklog.py")
installer = module_from_spec(spec)
spec.loader.exec_module(installer)


class UnifiedInstallerTests(unittest.TestCase):
    def test_shared_skill_recovery_precedes_rebuilding_the_default_package(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            installer.ensure_skill(home, None, False)
            skill = home / ".agents/skills/worklog"
            previous = skill.parent / ".worklog-install-previous"
            skill.rename(previous)
            skill.mkdir()
            (skill / "interrupted").touch()

            def build_after_recovery(*_, **_options):
                self.assertTrue((skill / "SKILL.md").is_file())
                self.assertFalse((skill / "interrupted").exists())
                self.assertFalse(previous.exists())
                raise OSError("synthetic build failure")

            with patch.object(installer, "build_package", side_effect=build_after_recovery):
                with self.assertRaisesRegex(OSError, "synthetic build failure"):
                    installer.ensure_skill(home, None, True)
            self.assertTrue((skill / "SKILL.md").is_file())

    def test_dsh_running_detection_uses_the_same_profile(self):
        process_output = {
            "10": "/Applications/DeepSeek Harness HOME=/Users/test user PATH=/usr/bin",
            "20": "/Applications/DeepSeek Harness HOME=/Users/test user DSH_HOME=/private/tmp/test profile PATH=/usr/bin",
        }

        def command(args, **_):
            return "10\n20" if args[0] == "/usr/bin/osascript" else process_output[args[3]]

        with patch.object(installer, "command", side_effect=command):
            self.assertTrue(installer.dsh_desktop_running(Path("/Users/test user/.dsh")))
            self.assertTrue(installer.dsh_desktop_running(Path("/private/tmp/test profile")))
            self.assertFalse(installer.dsh_desktop_running(Path("/private/tmp/another profile")))

    def test_dsh_waits_for_desktop_exit_before_changing_the_profile(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            profile = home / ".dsh/profiles/desktop/package.json"
            profile.parent.mkdir(parents=True)
            profile.write_text('{"dependencies": {}}', encoding="utf-8")
            options = Namespace(dsh_spec="worklog-dsh@0.1.156", dsh_registry=None, migrate=False)
            with patch.dict(installer.os.environ, {"DSH_HOME": str(home / ".dsh")}), patch.object(
                installer, "dsh_desktop_running", return_value=True,
            ), patch.object(installer, "command") as host:
                result = installer.dsh_install("/dsh", options, home)
            host.assert_not_called()
            self.assertEqual(result["state"], "waiting")
            self.assertEqual(json.loads(profile.read_text(encoding="utf-8")), {"dependencies": {}})

    def test_scan_with_no_hosts_does_not_register_a_schedule(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            options = Namespace(scan=False, skill_zip=None, migrate=False)
            with patch.object(installer, "app_candidates", return_value=()), patch.object(
                installer.shutil, "which", return_value=None,
            ), patch.object(installer, "register_schedule") as register:
                result = installer.execute(options, home)
        self.assertEqual(result["skill"]["state"], "installed")
        self.assertEqual({host["detected"] for host in result["hosts"].values()}, {"missing"})
        self.assertEqual({host["state"] for host in result["hosts"].values()}, {"skipped"})
        self.assertNotIn("schedule", result)
        register.assert_not_called()

    def test_dsh_migrates_to_explicit_tarball_and_reuses_same_version(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            profile = home / ".dsh/profiles/desktop/package.json"
            manifest = profile.parent / "node_modules/worklog-dsh/package.json"
            manifest.parent.mkdir(parents=True)
            profile.write_text('{"dependencies": {"worklog-dsh": "0.1.0"}}', encoding="utf-8")
            manifest.write_text('{"version": "0.1.0"}', encoding="utf-8")
            url = "https://github.com/floohubAI/worklog/releases/download/dsh-v0.2.0/worklog-dsh-0.2.0.tgz"
            options = Namespace(dsh_spec=url, dsh_registry=None, migrate=False)

            def add_tarball(args):
                self.assertEqual(args, ["/dsh", "plugin", "--profile", "desktop", "add", url, "--ignore-scripts"])
                profile.write_text(json.dumps({"dependencies": {"worklog-dsh": url}}), encoding="utf-8")
                manifest.write_text('{"version": "0.2.0"}', encoding="utf-8")

            with patch.dict(installer.os.environ, {"DSH_HOME": str(home / ".dsh")}), patch.object(
                installer, "load_panel_assets",
            ), patch.object(installer, "dsh_desktop_running", return_value=False), patch.object(
                installer, "command", side_effect=add_tarball,
            ) as host:
                self.assertEqual(installer.dsh_install("/dsh", options, home)["state"], "waiting")
                host.assert_not_called()
                options.migrate = True
                self.assertEqual(installer.dsh_install("/dsh", options, home)["version"], "0.2.0")
                self.assertEqual(installer.dsh_install("/dsh", options, home)["state"], "reused")
                host.assert_called_once()

    def test_opencode_version_uses_only_cache_entries_for_the_registered_source(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            cache = home / ".cache/opencode/npm/git-candidate"
            selector = "github:floohubAI/worklog#main::path:gui/opencode"

            def add_cache(name, source, revision, version):
                folder = cache / name
                folder.mkdir(parents=True)
                lock = folder / "package-lock.json"
                lock.write_text(json.dumps({"packages": {
                    "": {"dependencies": {"worklog-opencode-gui": source}},
                    "node_modules/worklog-opencode-gui": {
                        "resolved": f"git+https://github.com/floohubAI/worklog.git#{revision}::path:gui/opencode",
                        "version": version,
                    },
                }}), encoding="utf-8")

            add_cache("old-selector", selector.replace("#main", "#0.1.0"), "a" * 40, "0.1.0")
            add_cache("current", selector, "b" * 40, "0.1.155")
            with patch.dict(installer.os.environ, {"XDG_CACHE_HOME": str(home / ".cache")}), patch.object(
                installer, "command", return_value="worklog-opencode-gui   ccccccc",
            ) as native:
                result = installer.opencode_version("/opencode", home, selector)
                self.assertEqual(result, {"version": "0.1.155", "revision": "b" * 40})
                native.assert_not_called()
                add_cache("next", selector, "c" * 40, "0.1.156")
                result = installer.opencode_version("/opencode", home, selector)
                self.assertEqual(result, {"version": "0.1.156", "revision": "c" * 40})
                native.assert_called_once_with(["/opencode", "plugin", "list"], timeout=25)

    def test_scan_detects_embedded_command_absent_from_path(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            apps = home / "Applications"
            for client, version in (("dsh", "0.2.2-rc.5"), ("opencode", "2.0.0")):
                identity, names, executables, _, _ = installer.HOSTS[client]
                app = apps / names[0]
                found = app / executables[0]
                found.parent.mkdir(parents=True)
                found.touch(mode=0o755)
                with (app / "Contents/Info.plist").open("wb") as file:
                    plistlib.dump({"CFBundleIdentifier": identity, "CFBundleShortVersionString": version}, file)
            with patch.object(installer, "app_candidates", side_effect=lambda roots, _, names: (
                directory / name for name in names for directory in roots
            )), patch.object(installer.shutil, "which", side_effect=lambda name: "/some/bin/codex" if name == "codex" else None):
                result = installer.scan(home, apps=[apps], platform="darwin")
        self.assertEqual(result["codex"]["detected"], "cli_only")
        self.assertEqual(result["dsh"]["detected"], "desktop")
        self.assertEqual(result["opencode"]["detected"], "incompatible")

    def test_reports_failure_continues_and_registers_after_success(self):
        home = Path("/isolated")
        order = []
        sequence = {
            "codex": {"detected": "desktop", "cli": "/bin/codex"},
            "dsh": {"detected": "desktop", "cli": "/bin/dsh"},
            "opencode": {"detected": "desktop", "cli": "/bin/opencode"},
        }

        def install_codex(*args):
            order.append("codex")
            raise installer.InstallError("fixture")

        def install_dsh(*args):
            order.append("dsh")
            return {"state": "waiting"}

        def install_opencode(*args):
            order.append("opencode")
            return {"state": "installed", "profile": home / "opencode.json"}

        with patch.object(installer, "scan", side_effect=lambda _: order.append("scan") or sequence), patch.object(
            installer, "ensure_skill", side_effect=lambda *_: order.append("skill") or {"state": "reused"}
        ), patch.object(installer, "codex_install", side_effect=install_codex), patch.object(
            installer, "dsh_install", side_effect=install_dsh
        ), patch.object(installer, "opencode_install", side_effect=install_opencode), patch.object(
            installer, "register_schedule", side_effect=lambda *_a, **_k: order.append("register") or {"state": "registered"}
        ) as register:
            result = installer.execute(Namespace(scan=False, skill_zip=None, migrate=False), home)
            register.assert_called_once_with("opencode", home / "opencode.json", home=home)
        self.assertEqual(order, ["scan", "skill", "codex", "dsh", "opencode", "register"])
        self.assertEqual(result["hosts"]["codex"]["state"], "failed")
        self.assertEqual(result["schedule"]["state"], "registered")

    def test_cli_only_installs_and_reuses_one_skill_without_schedule(self):
        with TemporaryDirectory() as location:
            home = Path(location)
            def detected(_):
                return {"codex": {"detected": "cli_only"}, "dsh": {"detected": "missing"},
                        "opencode": {"detected": "missing"}}
            options = Namespace(scan=False, skill_zip=None, migrate=False)
            with patch.object(installer, "scan", side_effect=detected), patch.object(installer, "register_schedule") as register:
                first = installer.execute(options, home)
                second = installer.execute(options, home)
                register.assert_not_called()
            package = home / ".agents/skills/worklog"
            self.assertEqual(first["skill"]["state"], "installed")
            self.assertEqual(second["skill"]["state"], "reused")
            self.assertTrue((package / "references/after-install.md").is_file())
            self.assertTrue((package / "scripts/worklog_schedule.py").is_file())


if __name__ == "__main__":
    unittest.main()
