"""Regressions for the standalone, manifest-driven installer."""

from contextlib import redirect_stdout
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch
from zipfile import ZipFile

from worklog_install_manifest import archive_files
from worklog_update_guard import change_gate, directory, installation


spec = spec_from_file_location("install_worklog", Path(__file__).resolve().parents[1] / "scripts/install-worklog.py")
installer = module_from_spec(spec)
spec.loader.exec_module(installer)


class UnifiedInstallerTests(unittest.TestCase):
    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.home = Path(sandbox.name).resolve()
        self.manifest = self.home / "delivery.json"

    def run_installer(self, *args):
        with redirect_stdout(StringIO()) as output:
            status = installer.main(["--manifest", str(self.manifest), *args])
        return status, json.loads(output.getvalue())

    def test_dsh_detects_desktop_without_version_limits_on_new_delivery(self):
        app = self.home / "DeepSeek Harness.app/Contents"
        executable = app / "Resources/runtime/cli/bin/dsh"
        executable.parent.mkdir(parents=True)
        executable.touch(0o700)
        components = {
            "dsh": {"compatibility": {"versions": ["0.2.2-rc.5", "0.3.0-rc.3"]}},
            "codex": {"compatibility": {"minimum": "26.1120.50957"}},
            "opencode": {"compatibility": {"minimum": "2.4.2"}},
        }
        for version, legacy in (("0.2.2-rc.5", "desktop"), ("0.3.0-rc.3", "desktop"), ("0.3.0-rc.4", "incompatible"),
                                ("0.3.0", "incompatible"), ("0.1.0", "incompatible"), ("9.0.0", "incompatible"), ("", "incompatible")):
            with self.subTest(version=version):
                (app / "Info.plist").write_bytes(plistlib.dumps(
                    {"CFBundleIdentifier": "com.deepseek.dsh", "CFBundleShortVersionString": version},
                ))
                old = installer.scan(self.home, components, app_roots=[self.home])["dsh"]
                self.assertEqual(old["detected"], legacy)
                new_components = {**components, "dsh": {"compatibility": {}}}
                new = installer.scan(self.home, new_components, app_roots=[self.home])["dsh"]
                self.assertEqual((new["detected"], new["hostVersion"]), ("desktop", version))
        executable.unlink()
        self.assertEqual(installer.scan(self.home, new_components, app_roots=[self.home])["dsh"]["detected"],
                         "incompatible")

    def test_denied_or_partial_upgrade_never_opens_manifest_or_changes_profile(self):
        for scope in ([], ["--confirm", "--host", "opencode"], ["--confirm", "--host", "dsh"],
                      ["--confirmed-scan", str(self.home / "scan.json")]):
            with self.subTest(scope=scope), patch.object(installer, "read_manifest") as reader:
                self.assertEqual(installer.main(["--manifest", str(self.manifest), "--mode", "upgrade", *scope]), 1)
                reader.assert_not_called()
        self.assertEqual(list(self.home.iterdir()), [])

    def test_upgrade_rechecks_the_confirmed_scope_in_the_installation_gate(self):
        self.manifest.touch()
        checked = self.home / "scan.json"
        manifest = {"profile": "release", "productVersion": "v1.1.2",
                    "components": {"opencode": {"source": "source"}, "skill": {}}}
        host = {"detected": "desktop", "app": "/Applications/OpenCode.app", "cli": "/usr/local/bin/opencode"}
        hosts = {"codex": {"detected": "missing"}, "dsh": {"detected": "missing"}, "opencode": host}
        original = (self.home / "opencode.json", "plugin", "source", "source")
        changed_path = (self.home / "opencode.jsonc", *original[1:])

        def held_gate(*_):
            with self.assertRaises(BlockingIOError), installation(self.home):
                self.fail("another installation entered the gate")
            raise installer.InstallError("宿主仍在运行")

        with (patch.object(installer.Path, "home", return_value=self.home),
              patch.object(installer, "read_manifest", return_value=manifest) as delivery,
              patch.object(installer, "scan", return_value=hosts),
              patch.object(installer, "dsh_inventory", return_value=(None, None)),
              patch.object(installer, "opencode_inventory", return_value=original) as inventory,
              patch.object(installer, "require_closed", side_effect=held_gate) as closed,
              patch.object(installer, "stage_payload") as staging):
            status, scan = self.run_installer("--scan")
            self.assertEqual(status, 0, scan)
            self.assertEqual(scan["upgradeScope"]["hosts"]["opencode"]["profile"], str(original[0]))
            self.assertGreaterEqual(scan["timings"]["totalSeconds"], 0)
            self.assertFalse(installer.directory(self.home).exists())
            checked.write_text(json.dumps(scan))
            args = ("--mode", "upgrade", "--confirm", "--confirmed-scan", str(checked))

            for recorded, target in ((changed_path, manifest), (None, manifest),
                                     (original, {**manifest, "productVersion": "v1.1.3"})):
                with self.subTest(recorded=recorded, target=target):
                    inventory.return_value = recorded
                    delivery.return_value = target
                    status, rejected = self.run_installer(*args)
                    self.assertEqual(status, 1)
                    self.assertIn("重新扫描并确认", rejected["delivery"]["message"])
                    self.assertEqual(rejected["timings"]["phases"][-1]["phase"], "核对已安装组件")
                    closed.assert_not_called()

            inventory.return_value, delivery.return_value = original, manifest
            for confirmation in (args, args[:3]):
                status, rejected = self.run_installer(*confirmation)
                self.assertEqual(status, 1)
                self.assertEqual(rejected["delivery"]["message"], "宿主仍在运行")
                self.assertEqual("--confirmed-scan" in rejected["delivery"]["reinstall"], "--confirmed-scan" in confirmation)
            self.assertEqual(closed.call_count, 2)
            staging.assert_not_called()
            closed.side_effect = None
            installed = {"state": "installed", "version": "v1.1.2"}
            with (patch.object(installer.Installer, "install_skill", return_value=installed),
                  patch.object(installer.Installer, "install_opencode", side_effect=installer.InstallError("原生安装失败"))):
                status, rejected = self.run_installer(*args)
            self.assertEqual(status, 1)
            self.assertEqual(rejected.get("skill"), installed, rejected)
            self.assertEqual(rejected["delivery"]["phase"], "安装并核验 opencode")
            self.assertEqual(rejected["hosts"]["opencode"]["state"], "failed")
        self.assertFalse((self.home / ".agents/skills/worklog").exists())

    def test_codex_limits_local_inventory_to_the_local_catalogue_when_supported(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        config.touch()
        with patch.object(installer, "scan", return_value={}):
            setup = installer.Installer(self.home, self.manifest, {"components": {}}, {})
        base = ("codex", "plugin", "list", "--json")
        local = (*base, "--disable", "remote_plugin")
        marketplace = ("codex", "plugin", "marketplace", "list", "--json")
        unavailable = installer.InstallError("error: unexpected argument '--disable' found")
        for prior, expected in (([], [call(*local), call(*marketplace)]),
                                ([unavailable], [call(*local), call(*base), call(*marketplace)])):
            with patch.object(setup, "native", side_effect=[*prior, '{"installed":[]}', '{"marketplaces":[]}']) as native:
                self.assertEqual(setup.codex_inventory(), (None, None, None))
                self.assertEqual(native.call_args_list, expected)
        with (patch.object(setup, "native", side_effect=installer.InstallError("native registry unreadable")) as native,
              self.assertRaisesRegex(installer.InstallError, "registry unreadable")):
            setup.codex_inventory()
        native.assert_called_once_with(*local)

    def test_agy_damaged_manifest_requires_same_batch_receipt_and_native_registration(self):
        profile = self.home / ".gemini"
        plugin = profile / "config/plugins/worklog"
        plugin.mkdir(parents=True)
        installed = {"plugin.json": b'{"name":"worklog","version":"0.90.46"}',
                     "release-version.json": b'{"version":"0.90.46"}'}
        for name, payload in installed.items():
            (plugin / name).write_bytes(payload)
        files = {name: sha256(body).hexdigest() for name, body in installed.items()}
        manifest = {"deliveryBatch": "t041-test", "components": {"agy": {
            "source": "agy.zip", "version": "0.90.46", "files": files,
        }}}
        with patch.object(installer, "scan", return_value={"agy": {"cli": "test-agy"}}):
            setup = installer.Installer(self.home, self.manifest, manifest, {})
        receipt = {"unifiedIdentity": setup.agy_identity, "version": "0.90.46", "pluginFiles": files}
        setup.agy_state.mkdir(parents=True)
        native = {"name": "worklog", "path": str(plugin), "enabled": False, "source": "antigravity"}
        (plugin / "plugin.json").write_text("{broken")
        setup.agy_receipt.write_text(json.dumps(receipt))
        with patch.object(installer.agy_install, "run_agy", return_value=json.dumps([native])):
            self.assertEqual(setup.agy_inventory()[0], native)
            setup.agy_receipt.write_text(json.dumps({**receipt, "unifiedIdentity": {}}))
            with self.assertRaisesRegex(ValueError, "版本"):
                setup.agy_inventory()
        setup.agy_receipt.write_text(json.dumps(receipt))
        for row in ({**native, "source": "other"}, {**native, "path": str(profile / "elsewhere")}):
            with (patch.object(installer.agy_install, "run_agy", return_value=json.dumps([row])),
                  self.assertRaisesRegex(ValueError, "其他来源")):
                setup.agy_inventory()
        (plugin / "plugin.json").unlink()
        with (patch.object(installer.agy_install, "run_agy", return_value="[]"),
              self.assertRaisesRegex(ValueError, "无法核实原生登记")):
            setup.agy_inventory()

    def test_archive_source_requires_frozen_bytes(self):
        package = self.home / "asset.zip"
        package.write_bytes(b"damaged bytes")
        entry = {"channel": "skill-zip", "source": package.name, "sha256": sha256(b"expected").hexdigest()}
        with self.assertRaisesRegex(installer.InstallError, "SHA-256"):
            installer.archive_source(self.home, entry, self.home, {}, ())
        self.assertEqual(package.read_bytes(), b"damaged bytes")

    def test_archive_path_traversal_is_refused(self):
        archive = self.home / "bad.zip"
        with ZipFile(archive, "w") as package:
            package.writestr("worklog/../config.json", b"overwrite")
        with self.assertRaises(ValueError):
            archive_files(archive, prefix="worklog/")
        self.assertFalse((self.home / "config.json").exists())

    def test_dsh_virtual_store_link_is_scoped_to_the_native_profile(self):
        profile = self.home / ".dsh/profiles/desktop/package.json"
        modules = profile.parent / "node_modules"
        native = modules / ".pnpm/worklog-dsh@file+frozen/node_modules/worklog-dsh"
        native.mkdir(parents=True)
        registration = modules / "worklog-dsh"
        registration.symlink_to(native.relative_to(modules))
        self.assertEqual(installer.dsh_package_root(profile), native)
        outside = self.home / "worklog-dsh"
        outside.mkdir()
        registration.unlink()
        registration.symlink_to(outside)
        with self.assertRaisesRegex(installer.InstallError, "受管目录之外"):
            installer.dsh_package_root(profile)

    def test_opencode_checks_both_keys_and_override_location(self):
        config = self.home / ".config/opencode"
        config.mkdir(parents=True)
        path = config / "opencode.jsonc"
        path.write_text('{"plugin": ["worklog-opencode-gui"], "plugins": ["worklog-opencode-gui"]}')
        with self.assertRaisesRegex(installer.InstallError, "多个"):
            installer.opencode_inventory(self.home, {})
        path.write_text('{"plugin": ["worklog-opencode-gui"]}')
        override = self.home / "other.json"
        override.write_text('{"plugins": [["worklog-opencode-gui","settings"]]}')
        with self.assertRaisesRegex(installer.InstallError, "多个"):
            installer.opencode_inventory(self.home, {"OPENCODE_CONFIG": str(override)})

    def test_opencode_finds_fixed_npm_registration_without_old_cache(self):
        config = self.home / ".config/opencode/opencode.jsonc"
        config.parent.mkdir(parents=True)
        selector = "worklog-opencode-gui@0.5.2"
        for key, raw in (("plugin", selector), ("plugins", [selector, {"keep": True}]),
                         ("plugin", {"package": selector, "keep": True})):
            with self.subTest(key=key, raw=raw):
                original = json.dumps({key: [raw]})
                config.write_text(original)
                self.assertEqual(installer.opencode_inventory(self.home, {}), (config, key, raw, selector))
                self.assertEqual(config.read_text(), original)
        for floating in ("worklog-opencode-gui", "worklog-opencode-gui@latest", "worklog-opencode-gui@^0.5.2"):
            config.write_text(json.dumps({"plugin": [floating]}))
            with self.subTest(floating=floating), self.assertRaises(installer.InstallError):
                installer.opencode_inventory(self.home, {})

    def test_opencode_preserves_jsonc_and_options_when_switching_selector(self):
        config = self.home / "opencode.jsonc"
        original = b'{\n // "worklog-opencode-gui@0.5.2"\n "plugins":[["worklog-opencode-gui@0.5.2", {"keep":true}]],\n}\n'
        config.write_bytes(original)
        installer.replace_opencode_selector(config, "worklog-opencode-gui@0.5.2", "replacement")
        self.assertEqual(config.read_bytes(),
                         original.replace(b'["worklog-opencode-gui@0.5.2",', b'["replacement",'))

    def test_opencode_matches_known_cache_spellings_only_for_the_exact_target(self):
        revision = "a" * 40
        ref = f"#{revision}::path:gui/opencode"
        target = f"git+https://github.com/floohubAI/worklog.git{ref}"
        dependency = f"github:floohubAI/worklog{ref}"
        resolved = f"git+ssh://git@github.com/floohubAI/worklog.git{ref}"
        expected = {"version": "1.1.2", "revision": revision}
        package = installer.OPENCODE_PACKAGE

        def cached(index, root, source, version):
            cache = self.home / f".cache/opencode/npm/git-{index}/key"
            installed = cache / "node_modules" / package
            installed.mkdir(parents=True, exist_ok=True)
            (cache / "package-lock.json").write_text(json.dumps({"packages": {
                "": {"dependencies": {package: root}},
                f"node_modules/{package}": {"resolved": source, "version": version},
            }}))
            return installed

        for index, (root, source, version) in enumerate((
                (None, resolved, "1.1.2"),
                (dependency.replace("github:floohubAI", "github:another"), resolved, "1.1.2"),
                (dependency.replace(revision, "b" * 40), resolved, "1.1.2"),
                (dependency, resolved.replace("worklog.git", "worklog-other.git"), "1.1.2"),
                (dependency, resolved.replace(revision, "b" * 40), "1.1.2"),
                (dependency, resolved.replace("gui/opencode", "other"), "1.1.2"),
                (dependency, resolved, "1.1.1"),
        )):
            cached(index, root, source, version)
        self.assertIsNone(installer.opencode_package(self.home, {}, target, expected))
        with self.assertRaisesRegex(installer.InstallError, "安装来源"):
            installer.git_selector(resolved)
        target_dir = cached(8, dependency, resolved, "1.1.2")
        self.assertEqual(installer.opencode_package(self.home, {}, target, expected), target_dir)

        config = self.home / ".config/opencode/opencode.jsonc"
        config.parent.mkdir(parents=True)
        old = target.replace(revision, "b" * 40)
        original = json.dumps({"plugin": [[old, {"keep": True}]]})
        config.write_text(original)
        previous = installer.opencode_inventory(self.home, {})
        files = {"package.json": b'{"name":"worklog-opencode-gui","version":"1.1.2"}'}
        entry = {**expected, "files": installer.digests(files)}
        with patch.object(installer, "scan", return_value={}):
            setup = installer.Installer(self.home, self.manifest, {"components": {"opencode": entry}}, {})
        with TemporaryDirectory(dir=self.home) as scratch, patch.object(setup, "native"):
            with self.assertRaisesRegex(ValueError, "文件清单或摘要"):
                setup.install_opencode((None, files, target), previous, Path(scratch))
        self.assertEqual(config.read_text(), original)
        (target_dir / "package.json").write_bytes(files["package.json"])
        with TemporaryDirectory(dir=self.home) as scratch, patch.object(setup, "native") as native:
            self.assertEqual(setup.install_opencode((None, files, target), previous, Path(scratch))["state"], "installed")
            native.assert_called_once()
        self.assertEqual(config.read_text(), original.replace(old, target))

        cached(9, resolved, dependency, "1.1.2")
        with self.assertRaisesRegex(installer.InstallError, "无法唯一"):
            installer.opencode_package(self.home, {}, target, expected)

    def test_public_software_swap_refuses_nested_project(self):
        skill = self.home / "skills/worklog"
        database = skill / "subproject/.worklog/worklog.sqlite3"
        database.parent.mkdir(parents=True)
        database.write_bytes(b"user database")
        with self.assertRaisesRegex(installer.InstallError, "项目数据"):
            installer.replace_tree({"SKILL.md": b"new version"}, skill)
        self.assertEqual(database.read_bytes(), b"user database")

    def test_interrupted_software_swap_can_be_repaired_without_a_journal(self):
        skill = self.home / "skills/worklog"
        skill.mkdir(parents=True)
        damaged = skill / "SKILL.md"
        damaged.write_bytes(b"incomplete")
        config = self.home / "config.json"
        config.write_bytes(b"settings")
        installer.replace_tree({"SKILL.md": b"working"}, skill)
        self.assertEqual(damaged.read_bytes(), b"working")
        self.assertEqual(config.read_bytes(), b"settings")
        self.assertEqual(list(skill.parent.iterdir()), [skill])

    def test_native_mutations_hold_legacy_compatible_software_and_business_gates(self):
        with installation(self.home), change_gate(directory(self.home)):
            with self.assertRaises(BlockingIOError), installation(self.home):
                self.fail("a second installation entered the gate")
            self.assertTrue(installer.directory(self.home).is_dir())
        with installation(self.home):
            pass

    def test_unsafe_hard_destination_and_link_are_rejected(self):
        intended = self.home / "skill"
        secret = self.home / "existing"
        secret.mkdir()
        intended.symlink_to(secret)
        with self.assertRaisesRegex(installer.InstallError, "符号链接"):
            installer.replace_tree({"SKILL.md": b"new"}, intended)
        self.assertEqual(list(secret.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
