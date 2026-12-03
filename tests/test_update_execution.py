from base64 import b64encode
from hashlib import sha256, sha512
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gui.codex.build_local import build_full_package, build_marketplace
from plugins.dsh.build import build_bundle
from scripts.package_skill import build_package
from tests.test_update_sources import release
import worklog_update as updates
import worklog_update_execution as execution
import worklog_update_sources as sources
from worklog_weekly import save_json


ROOT = Path(__file__).resolve().parents[1]
SELECTOR = "git+https://github.com/floohubai/worklog.git#main::path:gui/opencode"


class UpdateExecutionTests(unittest.TestCase):
    def use(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        temporary = TemporaryDirectory(prefix="worklog-s08-update-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.directory = updates.update_directory(self.home)
        self.environment = execution.environment_for(self.home, self.directory, explicit_home=True)
        self.running = self.use(patch.object(execution, "running", return_value=False))
        self.assets = {}
        self.releases = []
        self.use(patch.object(sources, "github_releases", side_effect=lambda: self.releases))
        self.use(patch.object(sources, "_read_url", side_effect=lambda url: self.assets[url]))

    def target(self, component):
        first_check = updates.check("manual", home=self.home)
        [row] = [row for row in first_check["installations"] if row["component"] == component]
        self.assertEqual(row["status"], "update_available", row)
        return updates.confirmed_target(row)

    def published(self, tag, file):
        data = file.read_bytes()
        row = release(tag, file.name, digest=sha256(data).hexdigest())
        self.releases.append(row)
        url = row["assets"][0]["browser_download_url"]
        self.assets[url] = data
        return url

    def skill(self):
        old = build_package(self.root / "old-skill", candidate_version="v8.1.0")
        new = build_package(self.root / "new-skill", candidate_version="v8.2.0")
        execution.install_skill_archive(self.home, old, False)
        self.published("v8.1.0", old)
        return self.published("v8.2.0", new)

    def worklog(self, project, action, payload=None, *, arguments=()):
        cli = self.home / ".agents/skills/worklog/scripts/worklog.py"
        result = subprocess.run([sys.executable, "-B", str(cli), "--project", str(project), action, *arguments],
                                input=None if payload is None else json.dumps(payload), env=self.environment,
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_skill_executes_only_one_confirmed_installation_and_preserves_project(self):
        url = self.skill()
        old_updater = (self.home / ".agents/skills/worklog/native/workLog Updates.app"
                       / "Contents/MacOS/worklog-updates")
        old_updater.parent.mkdir(parents=True)
        old_updater.write_bytes(b"#!/bin/sh\nexit 0\n")
        old_updater.chmod(0o755)
        project = self.root / "project"
        project.mkdir()
        self.worklog(project, "init", {"name": "隔离软件更新"})
        identity = self.worklog(project, "identity")
        created = self.worklog(project, "task-create", {
            "project_id": identity["project_id"], "data_generation": identity["data_generation"],
            "operation_id": "isolated-s08-task", "title": "请在更新后回读",
        })
        task_id = created["result"]["task"]["task_id"]
        original_task = self.worklog(project, "task-get", arguments=(task_id,))
        original_database = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
        confirmation = self.target("cli")
        for changed in ({**confirmation, "target": {**confirmation["target"], "asset_url": "file:///tmp/poison"}},
                        {**confirmation, "config_paths": []},
                        {**confirmation, "fingerprint": "stale"},
                        {**confirmation, "installation_id": "codex:no-such-registration"},
                        {**confirmation, "second_installation": "anything"}):
            with self.subTest(changed=changed), patch.object(execution, "install_skill_archive") as install:
                self.assertEqual(updates.execute_confirmed_target(changed, home=self.home)["state"], "target_changed")
                install.assert_not_called()
        original_payload = self.assets[url]
        self.assets[url] = b"asset changed beneath the same version"
        with patch.object(execution, "install_skill_archive") as install:
            invalid = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(invalid["state"], "failed", invalid)
            self.assertIn("校验值", invalid["message"])
            install.assert_not_called()
        self.assets[url] = original_payload
        release_metadata = self.releases[-1]["assets"][0]
        digest = release_metadata["digest"]
        release_metadata["digest"] = "sha256:" + "a" * 64
        with patch.object(execution, "install_skill_archive") as install:
            stale = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(stale["state"], "target_changed", stale)
            install.assert_not_called()
        release_metadata["digest"] = digest
        success = updates.execute_confirmed_target(confirmation, home=self.home)
        self.assertEqual(success["state"], "installed", success)
        self.assertEqual(success["before"]["installed_version"], "v8.1.0")
        self.assertEqual(success["after"]["installed_version"], "v8.2.0")
        self.assertIsNone(success["host_reload"])
        self.assertEqual(old_updater.read_bytes(), b"#!/bin/sh\nexit 0\n")
        self.assertTrue(os.access(old_updater, os.X_OK))
        self.assertEqual(updates.execute_confirmed_target(confirmation, home=self.home)["state"], "target_changed")
        self.assertEqual(original_task, self.worklog(project, "task-get", arguments=(task_id,)))
        self.assertEqual(original_database, {path: path.read_bytes() for path in original_database})
        self.assertEqual([row["component"] for row in updates.status(home=self.home)["installations"]], ["cli"])

    def test_checksumless_release_and_lock_failure_produce_no_executable_target(self):
        self.skill()
        self.releases[-1]["assets"][0].pop("digest")
        [row] = updates.check("manual", home=self.home)["installations"]
        self.assertEqual(row["status"], "update_available")
        self.assertIsNone(updates.confirmed_target(row))
        with patch.object(execution, "check_lock", side_effect=OSError("synthetic lock failure")):
            result = updates.execute_confirmed_target({"installation_id": row["installation_id"]}, home=self.home)
        self.assertEqual(result["state"], "failed")
        self.assertIn("synthetic lock failure", result["message"])

    def codex(self, location=".codex"):
        try:
            executable = execution.native_cli("codex", self.environment)
        except execution.Unsupported as error:
            self.skipTest(str(error))
        profile = self.home / location
        profile.mkdir()
        if location != ".codex":
            save_json(self.directory / "schedule.json", {"profiles": {"codex": [str(profile / "config.toml")]}})
        return executable, profile, {**self.environment, "CODEX_HOME": str(profile)}

    def native(self, args, cwd, environment=None):
        return execution.run([str(arg) for arg in args], cwd, environment or self.environment, timeout=30)

    def test_real_codex_zip_uses_only_selected_existing_registration_and_recovers(self):
        executable, profile, environment = self.codex("selected-nondefault-codex")
        self.skill()
        old = build_full_package(self.root / "old-codex", candidate_version="8.1.0", candidate_cli_version="v8.1.0")
        new = build_full_package(self.root / "new-codex", candidate_version="8.2.0", candidate_cli_version="v8.2.0")
        old_bundle = self.root / "seed-codex"
        old_bundle.mkdir()
        with execution.ZipFile(old) as archive:
            archive.extractall(old_bundle)
        [unpacked] = list(old_bundle.iterdir())
        self.native([sys.executable, "-B", unpacked / "install.py", "--codex", executable], profile, environment)
        self.published("gui-codex-v8.1.0", old)
        self.published("gui-codex-v8.2.0", new)
        confirmation = self.target("codex")
        self.running.return_value = True
        with patch.object(execution, "install_plugin") as install:
            waiting = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(waiting["state"], "waiting_for_exit", waiting)
            install.assert_not_called()
        self.running.return_value = False
        self.running.side_effect = [False, False, True]
        with patch.object(execution, "verify_runtime") as verify:
            waiting = updates.execute_confirmed_target(confirmation, home=self.home)
            verify.assert_not_called()
        self.assertEqual(waiting["state"], "waiting_for_exit", waiting)
        self.assertEqual(waiting["after"]["installed_version"], "gui-codex-v8.1.0")
        self.running.side_effect = None

        module = sys.modules[execution.install_plugin.__module__]
        real_run = module.checked_run
        for damaged in (".mcp.json", "server.py", None):
            damaged_caches = []

            def tamper(command, cwd, environment=None, **options):
                response = real_run(command, cwd, environment, **options)
                if command[1:] == ["plugin", "add", "worklog-codex@worklog-codex-local", "--json"]:
                    native_report = json.loads(response)
                    if native_report.get("version") == "8.2.0":
                        cache = Path(native_report["installedPath"])
                        if damaged is None:
                            return "[]"
                        (cache / damaged).write_text("tampered", encoding="utf-8")
                        damaged_caches.append(cache)
                return response

            with self.subTest(damaged=damaged), patch.object(module, "checked_run", side_effect=tamper), patch.object(
                execution, "verify_runtime",
            ) as verify:
                corrupt = updates.execute_confirmed_target(confirmation, home=self.home)
                verify.assert_not_called()
                self.assertEqual(corrupt["state"], "failed", corrupt)
                self.assertIn("缓存文件或 MCP" if damaged is not None else "插件版本", corrupt["message"])
                self.assertEqual(corrupt["after"]["installed_version"], "gui-codex-v8.1.0")
            for cache in damaged_caches:
                if cache.exists():
                    shutil.rmtree(cache)

        with patch.object(execution, "verify_runtime", side_effect=execution.InstallError("synthetic resource error")):
            failure = updates.execute_confirmed_target(confirmation, home=self.home)
        self.assertEqual(failure["state"], "failed", failure)
        self.assertIn("synthetic resource error", failure["message"])
        self.assertEqual(failure["after"]["installed_version"], "gui-codex-v8.1.0", failure)
        success = updates.execute_confirmed_target(confirmation, home=self.home)
        self.assertEqual(success["state"], "installed", success)
        self.assertEqual(success["host_reload"], "required")
        self.assertEqual(success["after"]["installed_version"], "gui-codex-v8.2.0")
        self.assertEqual(success["after"]["channel"]["kind"], "release")
        [skill] = [row for row in updates.status(home=self.home)["installations"] if row["component"] == "cli"]
        self.assertEqual(skill["installed_version"], "v8.1.0")

    def git(self, repository, *args):
        return self.native(["git", "-c", "user.name=workLog", "-c", "user.email=worklog@example.invalid", *args],
                           repository)

    def commit(self, repository, subject):
        self.git(repository, "add", ".")
        self.git(repository, "commit", "-qm", subject)
        return self.git(repository, "rev-parse", "HEAD")

    def test_real_codex_marketplace_uses_checked_revision_and_reports_residual_failure(self):
        executable, profile, environment = self.codex()
        self.skill()
        branch = sources.CODEX_BRANCH
        old = build_marketplace(self.root / "old-market", candidate_version="8.1.0", candidate_cli_version="v8.1.0")
        new = build_marketplace(self.root / "new-market", candidate_version="8.2.0", candidate_cli_version="v8.1.0")
        self.git(old, "init", "-qb", branch)
        self.commit(old, "old")
        pinned = execution.pinned_git_environment(environment, old)
        self.native([executable, "plugin", "marketplace", "add", sources.GITHUB, "--ref", branch], profile, pinned)
        self.native([executable, "plugin", "add", "worklog-codex@worklog-codex", "--json"], profile, pinned)
        shutil.copytree(new, old, dirs_exist_ok=True)
        expected = self.commit(old, "selected")

        def fixture(destination, source, ref):
            self.assertEqual((source, ref), (sources.GITHUB, branch))
            self.git(destination, "-c", "protocol.file.allow=always", "clone", "--depth=1",
                     "--bare", "--branch", branch, old.as_uri(), ".")

        with patch.object(sources, "fetch_git_ref", side_effect=fixture):
            confirmation = self.target("codex")
            self.assertEqual(confirmation["target"]["revision"], expected)
            catalog = old / sources.CODEX_CATALOG
            previous = catalog.read_bytes()
            catalog.write_bytes(previous + b"\n")
            self.commit(old, "branch moved after check")
            with patch.object(execution, "install_codex") as install:
                self.assertEqual(updates.execute_confirmed_target(confirmation, home=self.home)["state"], "target_changed")
                install.assert_not_called()
            self.git(old, "reset", "--hard", expected)
            confirmation = self.target("codex")
            with patch.object(execution, "verify_runtime", side_effect=execution.InstallError("synthetic MCP failure")) as verify:
                result = updates.execute_confirmed_target(confirmation, home=self.home)
            latest = build_marketplace(self.root / "third-market", candidate_version="8.3.0", candidate_cli_version="v8.1.0")
            shutil.copytree(latest, old, dirs_exist_ok=True)
            latest_revision = self.commit(old, "another selected release")
            latest_confirmation = self.target("codex")
            success = updates.execute_confirmed_target(latest_confirmation, home=self.home)
        self.assertEqual(result["state"], "failed", result)
        verify.assert_called_once()
        self.assertIn("synthetic MCP failure", result["message"])
        self.assertEqual(result["after"]["installed_version"], "gui-codex-v8.2.0", result)
        self.assertIsNone(result["host_reload"])
        self.assertEqual(success["state"], "installed", success)
        self.assertEqual(success["after"]["installed_version"], "gui-codex-v8.3.0", success)
        self.assertEqual(success["after"]["installed_revision"], latest_revision)
        self.assertEqual(success["host_reload"], "required")

    def dsh(self):
        if shutil.which("npm") is None:
            self.skipTest("npm is needed to build the synthetic DSH tarballs")
        try:
            executable = execution.native_cli("dsh", self.environment)
        except execution.Unsupported as error:
            self.skipTest(str(error))
        config = self.home / "custom-dsh/profiles/desktop/package.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"name": "desktop", "private": True, "dependencies": {}}), encoding="utf-8")
        save_json(self.directory / "schedule.json", {"profiles": {"dsh": [str(config)]}})
        return executable, config, {**self.environment, "DSH_HOME": str(config.parents[2])}

    def test_real_dsh_adds_verified_release_to_one_existing_profile(self):
        executable, config, environment = self.dsh()
        old = build_bundle(self.root / "dsh", candidate_plugin_version="8.1.0")
        new = build_bundle(self.root / "dsh", candidate_plugin_version="8.2.0")
        self.published("dsh-v8.1.0", old)
        self.published("dsh-v8.2.0", new)
        store = self.root / "existing pnpm store"
        self.native([executable, "plugin", "--profile", "desktop", "add", old, "--ignore-scripts", "--store-dir", store],
                    config.parent, environment)
        modules = config.parent / "node_modules/.modules.yaml"
        recorded_store = json.loads(modules.read_text())["storeDir"]
        self.assertEqual(Path(recorded_store).parent, store)
        alias = self.home / "aliased-dsh"
        alias.symlink_to(config.parents[2], target_is_directory=True)
        save_json(self.directory / "schedule.json",
                  {"profiles": {"dsh": [str(config), str(alias / "profiles/desktop/package.json")]}})
        confirmation = self.target("dsh")
        result = updates.execute_confirmed_target(confirmation, home=self.home)
        self.assertEqual(result["state"], "installed", result)
        self.assertEqual(result["host_reload"], "required")
        after = result["after"]
        self.assertEqual(after["installed_version"], "8.2.0")
        self.assertEqual(after["channel"]["kind"], "release")
        self.assertEqual(Path(after["channel"]["archive_path"]).read_bytes(), new.read_bytes())
        self.assertEqual(json.loads(modules.read_text())["storeDir"], recorded_store)
        self.assertEqual(len(after["evidence"]["config_paths"]), 2)
        self.assertFalse((self.home / ".dsh").exists())

    def test_dsh_failure_message_keeps_pnpm_error_and_native_log_path(self):
        output = ("Progress: resolved 2\n" * 80 + "[ERR_PNPM_UNEXPECTED_STORE] Unexpected store location\n"
                  + "Long pnpm details\n" * 100)
        wrapper = "Command failed with exit code 1; diagnostics: /tmp/pnpm.log"
        for stream, stdout, stderr in (("stdout", output, wrapper), ("stderr", "", output + wrapper)):
            with self.subTest(stream=stream):
                command = subprocess.CompletedProcess([], 1, stdout, stderr)
                with patch.object(subprocess, "run", return_value=command):
                    with self.assertRaises(execution.InstallError) as failed:
                        execution.run(["dsh"], self.home, self.environment, include_stdout=True)
                self.assertIn("[ERR_PNPM_UNEXPECTED_STORE] Unexpected store location", str(failed.exception))
                self.assertTrue(str(failed.exception).endswith("diagnostics: /tmp/pnpm.log"))
        timeout = subprocess.TimeoutExpired(["dsh"], 2, output=output.encode(), stderr=wrapper.encode())
        with patch.object(subprocess, "run", side_effect=timeout):
            with self.assertRaises(execution.InstallError) as failed:
                execution.run(["dsh"], self.home, self.environment, timeout=2, include_stdout=True)
        self.assertIn("超过 2 秒", str(failed.exception))
        self.assertIn("[ERR_PNPM_UNEXPECTED_STORE]", str(failed.exception))
        self.assertTrue(str(failed.exception).endswith("diagnostics: /tmp/pnpm.log"))

    def test_dsh_release_reads_legacy_pnpm_store_metadata(self):
        modules = self.home / "node_modules/.modules.yaml"
        modules.parent.mkdir()
        modules.write_text("storeDir: '/private/tmp/original pnpm''s store/v10'\nvirtualStoreDir: .pnpm\n")
        self.assertEqual(execution.dsh_release_store(self.home), "/private/tmp/original pnpm's store/v10")

    def test_dsh_registry_rejects_wrong_sha512_and_preserves_original_installation(self):
        if shutil.which("npm") is None:
            self.skipTest("npm is needed to build the synthetic DSH tarball")
        config = self.home / ".dsh/profiles/desktop/package.json"
        package = config.parent / "node_modules" / sources.DSH_PACKAGE
        package.mkdir(parents=True)
        selector = "^8.1.0"
        config.write_text(json.dumps({"dependencies": {sources.DSH_PACKAGE: selector}}), encoding="utf-8")
        archive = build_bundle(self.root / "registry-assets", candidate_plugin_version="8.2.0")
        data = archive.read_bytes()
        integrity = "sha512-" + b64encode(sha512(data).digest()).decode("ascii")
        url = sources._npm_tarball("8.2.0")
        metadata = {"name": sources.DSH_PACKAGE, "versions": {"8.2.0": {
            "name": sources.DSH_PACKAGE, "version": "8.2.0", "dist": {"tarball": url, "integrity": integrity},
        }}}
        self.assets[url] = data

        def install_fixture(version):
            (package / "package.json").write_text(json.dumps({"name": sources.DSH_PACKAGE, "version": version}),
                                                  encoding="utf-8")
            (config.parent / "package-lock.json").write_text(json.dumps({"packages": {
                "": {"dependencies": {sources.DSH_PACKAGE: selector}},
                f"node_modules/{sources.DSH_PACKAGE}": {"version": version, "resolved": sources._npm_tarball(version)},
            }}), encoding="utf-8")

        install_fixture("8.1.0")
        with patch.object(sources, "_read_registry", return_value=metadata), patch.object(execution, "run") as command, patch.object(execution, "native_cli", return_value="synthetic-dsh"):
            confirmation = self.target("dsh")
            self.assertEqual(confirmation["target"]["integrity"], integrity)
            original_config = config.read_bytes()
            self.assets[url] = b"different bytes"
            mismatch = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(mismatch["state"], "failed", mismatch)
            self.assertIn("校验值", mismatch["message"])
            self.assets[url] = data
            result = updates.execute_confirmed_target(confirmation, home=self.home)
        command.assert_not_called()
        self.assertEqual(result["state"], "unsupported", result)
        self.assertIn("没有额外依赖或定制 pnpm 设置的单插件配置", result["message"])
        self.assertEqual(result["after"]["installed_version"], "8.1.0")
        self.assertEqual(result["after"]["channel"]["selector"], selector)
        self.assertEqual(config.read_bytes(), original_config)

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("WORKLOG_TEST_NATIVE_DSH_NPM_S08") == "1",
                         "set WORKLOG_TEST_NATIVE_DSH_NPM_S08=1 where a temporary loopback service is permitted")
    def test_real_dsh_registry_keeps_registration_and_restores_before_retry(self):
        executable, config, environment = self.dsh()
        command = [executable, "plugin", "--profile", "desktop"]
        old = build_bundle(self.root / "npm-old", candidate_plugin_version="8.1.0")
        new = build_bundle(self.root / "npm-new", candidate_plugin_version="8.2.0")

        def registered(archive, version):
            data = archive.read_bytes()
            integrity = "sha512-" + b64encode(sha512(data).digest()).decode("ascii")
            url = sources._npm_tarball(version)
            self.assets[url] = data
            target = {"version": version, "asset_url": url, "integrity": integrity}
            manifest = {"name": "worklog-dsh", "version": version, "dist": {"tarball": url, "integrity": integrity}}
            return target, manifest

        old_target, old_manifest = registered(old, "8.1.0")
        new_target, new_manifest = registered(new, "8.2.0")
        document = {"name": "worklog-dsh", "dist-tags": {"latest": "8.1.0"},
                    "versions": {"8.1.0": old_manifest}, "time": {"8.1.0": "2020-01-01T00:00:00.000Z"}}
        profile = config.parent
        config.write_text('{"name":"desktop","private":true,"dependencies":{"worklog-dsh":"^8.1.0"}}\n')
        with execution.dsh_registry_replay(document, old_target, old.read_bytes()) as registry:
            self.native([*command, "install", "--ignore-scripts", "--registry", registry], profile, environment)
        document["versions"]["8.2.0"] = new_manifest
        document["time"]["8.2.0"] = "2020-01-02T00:00:00.000Z"
        document["dist-tags"]["latest"] = "8.2.0"
        untouched = profile / "unrelated-note.txt"
        untouched.write_bytes(b"generated test fixture")
        other_profile = profile.parent / "isolated"
        other_profile.mkdir()
        other_config = other_profile / "package.json"
        other_config.write_text('{"name":"other"}\n')
        same_files = (config, profile / "node_modules/.modules.yaml", untouched, other_config)
        unchanged = [(item.stat().st_ino, item.read_bytes()) for item in same_files]
        original = [profile.stat().st_ino, os.readlink(profile / execution.DSH_LINK),
                    *((profile / lock).read_bytes() for lock in execution.DSH_LOCKS)]
        native_lock = config.with_suffix(".json.lock")
        live_verify = execution.verify_dsh_registry_package

        def fail_live_verify(path, *args):
            if path == profile:
                self.assertNotEqual(profile.stat().st_ino, original[0])
                self.assertEqual(native_lock.read_text(), f"{os.getpid()}\n")
                raise execution.InstallError("synthetic final verification failure")
            return live_verify(path, *args)

        with patch.object(sources, "_read_registry", return_value=document):
            confirmation = self.target("dsh")
            self.assertEqual(confirmation["target"], new_target)
            replay = execution.dsh_registry_replay

            def corrupt_replay(metadata, target, data):
                return replay(metadata, target, data[:-1] + bytes([data[-1] ^ 1]))

            with patch.object(execution, "dsh_registry_replay", side_effect=corrupt_replay):
                incorrect = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(incorrect["state"], "failed", incorrect)
            self.assertEqual(incorrect["after"]["installed_version"], "8.1.0")
            self.assertEqual(profile.stat().st_ino, original[0])

            raw_config = config.read_bytes()
            registration = json.loads(raw_config)
            registration["dependencies"]["unrelated-plugin"] = "^1.0.0"
            config.write_text(json.dumps(registration))
            try:
                skipped = updates.execute_confirmed_target(confirmation, home=self.home)
                self.assertEqual(skipped["state"], "unsupported", skipped)
                self.assertIn("单插件配置", skipped["message"])
                self.assertEqual(json.loads(config.read_bytes()), registration)
            finally:
                config.write_bytes(raw_config)

            native_lock.write_text(f"{os.getpid()}\n")
            busy = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(busy["state"], "failed", busy)
            self.assertEqual(native_lock.read_text(), f"{os.getpid()}\n")
            native_lock.unlink()
            with patch.object(execution, "verify_dsh_registry_package", side_effect=fail_live_verify):
                failed = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(failed["state"], "failed", failed)
            self.assertIn("synthetic final verification failure", failed["message"])
            self.assertEqual(failed["after"]["installed_version"], "8.1.0")
            self.assertEqual(
                [profile.stat().st_ino, os.readlink(profile / execution.DSH_LINK),
                 *((profile / lock).read_bytes() for lock in execution.DSH_LOCKS)], original)
            self.assertEqual(unchanged, [(item.stat().st_ino, item.read_bytes()) for item in same_files])

            # A previous updater or native process may have exited without unlocking.
            native_lock.write_text("2147483647\n")
            result = updates.execute_confirmed_target(confirmation, home=self.home)

        self.assertEqual(result["state"], "installed", result)
        self.assertEqual(result["host_reload"], "required")
        self.assertEqual(result["after"]["channel"], result["before"]["channel"])
        self.assertEqual(result["after"]["installed_version"], "8.2.0")
        self.assertEqual(unchanged, [(item.stat().st_ino, item.read_bytes()) for item in same_files])
        self.assertFalse(native_lock.exists())
        self.assertFalse(list(profile.parent.glob(".worklog-dsh-backup-*")))
        for relative in execution.DSH_LOCKS:
            lock = (profile / relative).read_text()
            self.assertIn(new_target["integrity"], lock)
            self.assertNotIn("127.0.0.1", lock)
        [listing] = json.loads(self.native([*command, "list", "--json"], profile, environment))
        self.assertEqual(listing["dependencies"][sources.DSH_PACKAGE]["resolved"], new_target["asset_url"])
        self.assertTrue(sources._match_dsh_archive((profile / execution.DSH_LINK).resolve(), new,
                                                   sha256(new.read_bytes()).hexdigest(), exact=True))

    def test_opencode_keeps_registration_and_checks_exact_cached_commit(self):
        repo = self.root / "open-git"
        source = repo / "gui/opencode"
        source.mkdir(parents=True)
        self.git(repo, "init", "-qb", "main")
        shutil.copy(ROOT / "gui/opencode/gui-experimental.cjs", source)
        package = source / "package.json"
        for version in ("8.1.0", "8.2.0"):
            package.write_text(json.dumps({"name": sources.OPENCODE_PACKAGE, "version": version}), encoding="utf-8")
            if version == "8.1.0":
                previous_revision = self.commit(repo, version)
        target_revision = self.commit(repo, "8.2.0")
        target_version = "8.2.0"
        config = self.home / ".custom-opencode/config.jsonc"
        config.parent.mkdir()
        config.write_text(f'{{"plugins": ["{SELECTOR}"], /* keep this comment */}}', encoding="utf-8")
        cache = self.home / ".custom-cache"
        save_json(self.directory / "schedule.json", {"profiles": {"opencode": [str(config)]},
                                                     "opencodeCacheHome": str(cache)})

        def add_cache(revision, version, cache_home=cache):
            path = cache_home / f"opencode/npm/git-candidate/{version}"
            package_root = path / "node_modules" / sources.OPENCODE_PACKAGE
            package_root.mkdir(parents=True)
            (path / "package-lock.json").write_text(json.dumps({"packages": {
                "": {"dependencies": {sources.OPENCODE_PACKAGE: SELECTOR}},
                f"node_modules/{sources.OPENCODE_PACKAGE}": {
                    "version": version, "resolved": f"git+{sources.GITHUB}#{revision}::path:gui/opencode",
                },
            }}), encoding="utf-8")
            (package_root / "package.json").write_text(self.git(repo, "show", f"{revision}:gui/opencode/package.json"),
                                                       encoding="utf-8")
            # A package cache uses the exact source file, including its final newline.
            shutil.copy(source / "gui-experimental.cjs", package_root)

        add_cache(previous_revision, "8.1.0")

        def fixture(destination, source_url, ref):
            self.assertEqual((source_url, ref), (sources.GITHUB, "main"))
            self.git(destination, "clone", "--bare", str(repo), ".")

        def native(executable, selector, previous, cwd, env, *, cached_target=None):
            self.assertEqual((executable, selector, previous), ("/isolated-opencode", SELECTOR, previous_revision))
            self.assertIn("https://github.com/floohubai/worklog.git",
                          [value for key, value in env.items() if key.startswith("GIT_CONFIG_VALUE_")])
            staged = Path(env["XDG_CACHE_HOME"])
            self.assertNotEqual(staged, cache)
            if cached_target is not None:
                self.assertEqual(cached_target, target_revision)
                return "reused"
            add_cache(target_revision, target_version, staged)
            return "updated"

        with patch.object(sources, "fetch_git_ref", side_effect=fixture), patch.object(
            execution, "opencode_update", side_effect=native,
        ) as command, patch.object(execution, "native_cli", return_value="/isolated-opencode"):
            confirmation = self.target("opencode")
            before_config = config.read_bytes()
            result = updates.execute_confirmed_target(confirmation, home=self.home)
            self.assertEqual(result["state"], "installed", result)
            self.assertEqual(result["after"]["installed_revision"], target_revision)
            for version, pre_cached in (("8.3.0", False), ("8.4.0", True)):
                previous_revision, target_version = target_revision, version
                package.write_text(json.dumps({"name": sources.OPENCODE_PACKAGE, "version": version}), encoding="utf-8")
                target_revision = self.commit(repo, version)
                if pre_cached:
                    add_cache(target_revision, version)
                with patch.object(sources, "_opencode_inventory",
                                  return_value=f"{sources.OPENCODE_PACKAGE} {previous_revision} {SELECTOR}"):
                    confirmation = self.target("opencode")
                result = updates.execute_confirmed_target(confirmation, home=self.home)
                self.assertEqual(result["state"], "installed", result)
                self.assertEqual(result["after"]["installed_revision"], target_revision)
                self.assertEqual(result["after"]["installed_version"], version)
        self.assertEqual(command.call_count, 3)
        self.assertEqual(result["host_reload"], "required")
        self.assertEqual(config.read_bytes(), before_config)

    @unittest.skipUnless(os.environ.get("WORKLOG_TEST_NATIVE_OPENCODE_S08") == "1",
                         "set WORKLOG_TEST_NATIVE_OPENCODE_S08=1 where a temporary loopback service is permitted")
    def test_real_opencode_updates_one_local_git_registration_in_its_custom_cache(self):
        try:
            executable = execution.native_cli("opencode", self.environment)
        except execution.Unsupported as error:
            self.skipTest(str(error))
        source = self.root / "local-git"
        package = source / "gui/opencode"
        package.mkdir(parents=True)
        self.git(source, "init", "-qb", "main")
        shutil.copy(ROOT / "gui/opencode/gui-experimental.cjs", package)
        manifest = package / "package.json"
        data = json.loads((ROOT / "gui/opencode/package.json").read_text(encoding="utf-8"))
        manifest.write_text(json.dumps({**data, "version": "8.1.0"}), encoding="utf-8")
        previous = self.commit(source, "first OpenCode package")
        config_home = self.home / "config"
        config = config_home / "opencode/opencode.json"
        config.parent.mkdir(parents=True)
        config.write_text("{}\n", encoding="utf-8")
        cache = self.home / "separate-cache"
        environment = {**self.environment, "XDG_CACHE_HOME": str(cache), "XDG_CONFIG_HOME": str(config_home),
                       "OPENCODE_CONFIG": str(config)}
        selector = f"git+{source.as_uri()}#main::path:gui/opencode"
        self.native([executable, "plugin", "add", selector], self.root, environment)
        baseline = config.read_bytes()
        row = sources._installation("opencode", f"{source}#main", "8.1.0",
                                    {"kind": "git", "source": str(source), "ref": "main"},
                                    {"config_paths": [str(config)]}, revision=previous)
        expected = {previous}
        for version in ("8.2.0", "8.3.0"):
            manifest.write_text(json.dumps({**data, "version": version}), encoding="utf-8")
            target = self.commit(source, f"OpenCode package {version}")
            expected.add(target)
            scratch = self.root / f"private-service-{version}"
            scratch.mkdir()
            row = execution.install_opencode(row, {"version": version, "revision": target},
                                              scratch, environment, source, self.home, lambda: None)
            self.assertEqual(row["installed_revision"], target)
            self.assertEqual(row["installed_version"], version)
        self.assertEqual(config.read_bytes(), baseline)
        self.assertEqual({item[1] for item in sources._opencode_locks(self.home, environment)}, expected)


if __name__ == "__main__":
    unittest.main()
