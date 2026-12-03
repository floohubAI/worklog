from base64 import b64encode
from hashlib import sha256, sha512
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from tests import test_update_execution as fixtures
import worklog_update as updates
import worklog_update_execution as execution
import worklog_update_sources as sources
import worklog_update_transaction as transaction
from worklog_weekly import read_json, save_json


class Interrupted(BaseException):
    pass


class UpdateTransactionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.UpdateExecutionTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.home = self.fixture.home
        self.directory = self.fixture.directory
        self.skill_path = self.home / ".agents/skills/worklog"

    def check(self):
        return updates.check("manual", home=self.home)["installations"]

    def status(self):
        return transaction.status(self.home, self.directory)

    def preview(self):
        with transaction.transaction_lock(self.directory):
            return transaction.preview(self.home, self.directory)

    def apply(self, plan):
        with transaction.transaction_lock(self.directory) as fd:
            return transaction.apply(plan["plan_id"], self.home, self.directory, fd)

    def retry(self, item, plan_id=None):
        if plan_id is None:
            plan_id = self.status()["plan_id"]
        with transaction.transaction_lock(self.directory) as fd:
            return transaction.retry(plan_id, item["installation_id"], self.home, self.directory, fd)

    def by_component(self, receipt):
        return {row["component"]: row for row in receipt["items"]}

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def codex_release(self):
        executable, profile, environment = self.fixture.codex()
        old = fixtures.build_full_package(self.fixture.root / "old-codex",
                                          candidate_version="8.1.0", candidate_cli_version="v8.1.0")
        new = fixtures.build_full_package(self.fixture.root / "new-codex",
                                          candidate_version="8.2.0", candidate_cli_version="v8.2.0")
        seed = self.fixture.root / "seed-codex"
        with execution.ZipFile(old) as archive:
            archive.extractall(seed)
        [package] = list(seed.iterdir())
        self.fixture.native([sys.executable, "-B", package / "install.py", "--codex", executable], profile, environment)
        self.fixture.published("gui-codex-v8.1.0", old)
        self.fixture.published("gui-codex-v8.2.0", new)
        return executable, profile, environment

    def dsh_release(self):
        executable, config, environment = self.fixture.dsh()
        old = fixtures.build_bundle(self.fixture.root / "dsh", candidate_plugin_version="8.1.0")
        new = fixtures.build_bundle(self.fixture.root / "dsh", candidate_plugin_version="8.2.0")
        self.fixture.published("dsh-v8.1.0", old)
        self.fixture.published("dsh-v8.2.0", new)
        store = self.fixture.root / "existing pnpm store"
        self.fixture.native([executable, "plugin", "--profile", "desktop", "add", old, "--ignore-scripts",
                             "--store-dir", store], config.parent, environment)
        alias = self.home / "dsh-alias"
        alias.symlink_to(config.parents[2], target_is_directory=True)
        save_json(self.directory / "schedule.json",
                  {"profiles": {"dsh": [str(config), str(alias / "profiles/desktop/package.json")]}})
        return config

    def npm_package(self, version, data):
        target = {"version": version, "asset_url": sources._npm_tarball(version),
                  "integrity": "sha512-" + b64encode(sha512(data).digest()).decode("ascii")}
        self.fixture.assets[target["asset_url"]] = data
        manifest = {"name": sources.DSH_PACKAGE, "version": version,
                    "dist": {"tarball": target["asset_url"], "integrity": target["integrity"]}}
        return target, manifest

    def dsh_registry_fixture(self):
        executable, config, environment = self.fixture.dsh()
        command = [executable, "plugin", "--profile", "desktop"]
        profile = config.parent
        new = fixtures.build_bundle(self.fixture.root / "npm-new", candidate_plugin_version="8.2.0")
        old = fixtures.build_bundle(self.fixture.root / "npm-old", candidate_plugin_version="8.1.0")
        old_target, old_manifest = self.npm_package("8.1.0", old.read_bytes())
        new_target, new_manifest = self.npm_package("8.2.0", new.read_bytes())
        metadata = {
            "name": sources.DSH_PACKAGE, "dist-tags": {"latest": "8.1.0"},
            "versions": {"8.1.0": old_manifest},
            "time": {"8.1.0": "2020-01-01T00:00:00.000Z"},
        }
        config.write_text(
            '{"name":"desktop","private":true,"dependencies":{"worklog-dsh":"^8.1.0"}}\n',
            encoding="utf-8",
        )
        with execution.dsh_registry_replay(metadata, old_target, old.read_bytes()) as registry:
            self.fixture.native([*command, "install", "--ignore-scripts", "--registry", registry],
                                profile, environment)
        metadata["versions"]["8.2.0"] = new_manifest
        metadata["time"]["8.2.0"] = "2020-01-02T00:00:00.000Z"
        metadata["dist-tags"]["latest"] = "8.2.0"
        self.fixture.use(patch.object(sources, "_read_registry", return_value=metadata))
        return config, new, new_target, command, environment

    def codex_marketplace(self):
        executable, profile, environment = self.fixture.codex()
        branch = sources.CODEX_BRANCH
        old = fixtures.build_marketplace(self.fixture.root / "old-market", candidate_version="8.1.0",
                                         candidate_cli_version="v8.1.0")
        new = fixtures.build_marketplace(self.fixture.root / "new-market", candidate_version="8.2.0",
                                         candidate_cli_version="v8.2.0")
        self.fixture.git(old, "init", "-qb", branch)
        self.fixture.commit(old, "original market")
        pinned = execution.pinned_git_environment(environment, old)
        self.fixture.native([executable, "plugin", "marketplace", "add", sources.GITHUB, "--ref", branch], profile, pinned)
        self.fixture.native([executable, "plugin", "add", "worklog-codex@worklog-codex"], profile, pinned)
        shutil.copytree(new, old, dirs_exist_ok=True)
        self.fixture.commit(old, "updated market")

        original_command = sources._git_command

        def command(destination, *args):
            git, env = original_command(destination, *args)
            if args[0] == "fetch":
                self.assertEqual(args[-2:], (sources.GITHUB, f"refs/heads/{branch}"))
                git = [*git[:5], "-c", "protocol.file.allow=always", *git[5:-2], old.as_uri(), git[-1]]
            return git, env

        self.fixture.use(patch.object(sources, "_git_command", side_effect=command))
        return profile

    def opencode(self, *, target_contract=2, staged_link=False):
        repo = self.fixture.root / "opencode-git"
        plugin = repo / "gui/opencode"
        plugin.mkdir(parents=True)
        gui = plugin / "gui-experimental.cjs"
        original_gui = (fixtures.ROOT / "gui/opencode/gui-experimental.cjs").read_text()
        gui.write_text(original_gui)
        self.fixture.git(repo, "init", "-qb", "main")
        self.write(plugin / "package.json", {"name": sources.OPENCODE_PACKAGE, "version": "8.1.0"})
        previous = self.fixture.commit(repo, "old OpenCode plugin")
        gui.write_text(original_gui.replace("const guiResourceVersion = 2;",
                                            f"const guiResourceVersion = {target_contract};"))
        self.write(plugin / "package.json", {"name": sources.OPENCODE_PACKAGE, "version": "8.2.0"})
        target = self.fixture.commit(repo, "new OpenCode plugin")
        config = self.write(self.home / ".config/opencode/opencode.json", {"plugin": [fixtures.SELECTOR]})
        cache = self.home / ".cache"

        def add_cache(cache_home, revision, version):
            folder = cache_home / "opencode/npm/git-test" / version
            installed = folder / "node_modules" / sources.OPENCODE_PACKAGE
            installed.mkdir(parents=True)
            self.write(folder / "package-lock.json", {"packages": {
                "": {"dependencies": {sources.OPENCODE_PACKAGE: fixtures.SELECTOR}},
                f"node_modules/{sources.OPENCODE_PACKAGE}": {
                    "resolved": f"git+{sources.GITHUB}#{revision}::path:gui/opencode", "version": version,
                },
            }})
            for file in ("package.json", "gui-experimental.cjs"):
                output = subprocess.check_output(["git", "show", f"{revision}:gui/opencode/{file}"], cwd=repo)
                (installed / file).write_bytes(output)
            return folder

        old = add_cache(cache, previous, "8.1.0")
        unrelated = cache / "opencode/npm/git-other/untouched.txt"
        unrelated.parent.mkdir()
        unrelated.write_bytes(b"unrelated selector and cache")

        def fetch(destination, source, ref):
            self.assertEqual((source, ref), (sources.GITHUB, "main"))
            self.fixture.git(destination, "clone", "--bare", str(repo), ".")

        def native(_executable, selector, version, _scratch, environment, *, cached_target=None):
            self.assertEqual((selector, version, cached_target), (fixtures.SELECTOR, previous, None))
            staged = Path(environment["XDG_CACHE_HOME"])
            self.assertNotEqual(staged, cache)
            folder = add_cache(staged, target, "8.2.0")
            if staged_link:
                (folder / "extra-link").symlink_to(self.fixture.root / "outside-cache")
            return "updated"

        self.fixture.use(patch.object(sources, "fetch_git_ref", side_effect=fetch))
        self.fixture.use(patch.object(execution, "opencode_update", side_effect=native))
        self.fixture.use(patch.object(sources, "_opencode_inventory",
                                      return_value=f"{sources.OPENCODE_PACKAGE} {previous} {fixtures.SELECTOR}"))
        return config, old, unrelated

    def project(self):
        project = self.fixture.root / "original-project"
        project.mkdir()
        self.fixture.worklog(project, "init", {"name": "S09 original project"})
        identity = self.fixture.worklog(project, "identity")
        response = self.fixture.worklog(project, "task-create", {
            "project_id": identity["project_id"], "data_generation": identity["data_generation"],
            "operation_id": "s09-original-task", "title": "Read this task after recovery",
        })
        task = response["result"]["task"]["number"]
        self.assertEqual(task, "T001")
        original = self.fixture.worklog(project, "task-get", arguments=(task,))
        return project, task, original

    def test_preview_cancel_and_one_confirmation_only_change_executable_installation(self):
        self.fixture.skill()
        dsh = self.home / ".dsh/profiles/desktop"
        self.write(dsh / "package.json", {"dependencies": {sources.DSH_PACKAGE: "8.1.0"}})
        self.write(dsh / "node_modules/worklog-dsh/package.json", {"name": sources.DSH_PACKAGE, "version": "8.1.0"})
        local = self.home / "unknown-worklog-plugin"
        self.write(local / "package.json", {"name": sources.OPENCODE_PACKAGE, "version": "8.1.0"})
        shutil.copy(fixtures.ROOT / "gui/opencode/gui-experimental.cjs", local)
        config = self.home / ".config/opencode/opencode.json"
        self.write(config, {"plugin": [local.as_uri()]})
        project, task, original = self.project()
        first = transaction.stamp(self.skill_path, self.home)
        self.check()
        previous = self.preview()
        self.assertEqual(self.status()["state"], "idle")
        self.assertEqual(transaction.stamp(self.skill_path, self.home), first)
        self.assertFalse((self.directory / transaction.RECEIPT).exists())
        confirmed = self.preview()
        self.assertEqual(confirmed["state"], "ready")
        items = self.by_component(confirmed)
        self.assertEqual({key: row["state"] for key, row in items.items()},
                         {"cli": "planned", "dsh": "manual", "opencode": "manual"})
        self.assertEqual(self.apply(previous)["state"], "confirmation_required")
        actual_execute = execution.execute
        with patch.object(execution, "execute", wraps=actual_execute) as run:
            receipt = self.apply(confirmed)
            self.assertEqual(receipt["state"], "complete", receipt)
            self.assertEqual(self.apply(confirmed)["state"], "confirmation_required")
        run.assert_called_once()
        self.assertEqual(receipt, self.status())
        self.assertEqual(self.fixture.worklog(project, "task-get", arguments=(task,)), original)
        self.assertIn("8.1.0", (dsh / "package.json").read_text())
        self.assertIn(str(local), config.read_text())
        self.assertFalse((self.home / ".codex").exists())

    @unittest.skipUnless(sys.platform == "darwin", "DSH registry updates require macOS profile exchange")
    def test_dsh_registry_plans_only_a_supported_single_plugin_profile(self):
        profile = self.home / ".dsh/profiles/desktop"
        config = profile / "package.json"
        registration = {"name": "desktop", "private": True,
                        "dependencies": {sources.DSH_PACKAGE: "^8.1.0"}}
        self.write(config, registration)
        old, _ = self.npm_package("8.1.0", b"old archive")
        newest, manifest = self.npm_package("8.2.0", b"new archive")
        installed = profile / "node_modules" / execution.dsh_registry_link("8.1.0")
        self.write(installed / "package.json", {"name": sources.DSH_PACKAGE, "version": "8.1.0"})
        link = profile / execution.DSH_LINK
        link.symlink_to(installed.relative_to(link.parent))
        lock = (
            "lockfileVersion: '9.0'\n\npackages:\n\n  worklog-dsh@8.1.0:\n"
            f"    resolution: {{integrity: {old['integrity']}}}\n"
            "\nsnapshots:\n\n  worklog-dsh@8.1.0: {}\n"
        )
        for relative in execution.DSH_LOCKS:
            (profile / relative).write_text(lock, encoding="utf-8")
        self.write(profile / "node_modules/.modules.yaml", {"virtualStoreDir": ".pnpm"})
        metadata = {"name": sources.DSH_PACKAGE, "versions": {"8.2.0": manifest}}
        current = {"version": "8.1.0", "resolved": old["asset_url"]}
        with patch.object(sources, "_dsh_inventory", return_value=current), patch.object(
            sources, "_read_registry", return_value=metadata,
        ):
            [row] = self.check()
            self.assertEqual(row["target"], newest)
            npmrc = profile / ".npmrc"
            for extra_dependency, custom_pnpm in ((True, False), (False, True)):
                with self.subTest(extra_dependency=extra_dependency, custom_pnpm=custom_pnpm):
                    self.write(config, registration)
                    ready = self.preview()
                    self.assertEqual(ready["state"], "ready", ready)
                    [item] = ready["items"]
                    self.assertEqual((item["state"], item["target_version"]), ("planned", "8.2.0"))
                    dependencies = registration["dependencies"].copy()
                    if extra_dependency:
                        dependencies["other-plugin"] = "^1.0.0"
                    self.write(config, {**registration, "dependencies": dependencies})
                    if custom_pnpm:
                        npmrc.write_text("store-dir=.custom-store\n", encoding="utf-8")
                    before = transaction.stamp(profile / "package.json", self.home)
                    self.check()
                    with patch.object(execution, "execute", wraps=execution.execute) as execute:
                        refused = self.apply(ready)
                        preview = self.preview()
                        execute.assert_not_called()
                    self.assertEqual(refused["state"], "confirmation_required", refused)
                    self.assertEqual(preview["state"], "no_updates", preview)
                    [displayed] = preview["items"]
                    self.assertEqual((displayed["state"], displayed["target_version"]), ("manual", "8.2.0"))
                    self.assertIn("单插件配置", displayed["message"])
                    self.assertNotIn("plan_id", preview)
                    self.assertEqual(transaction.stamp(config, self.home), before)
                    self.assertEqual(link.resolve(), installed)
                    self.assertEqual((profile / execution.DSH_ACTIVE_LOCK).read_text(), lock)
                    if custom_pnpm:
                        self.assertEqual(npmrc.read_text(), "store-dir=.custom-store\n")

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("WORKLOG_TEST_NATIVE_DSH_NPM_S08") == "1",
                         "set WORKLOG_TEST_NATIVE_DSH_NPM_S08=1 where a temporary loopback service is permitted")
    def test_real_dsh_registry_confirmation_restores_and_retries_the_same_verified_tarball(self):
        self.fixture.skill()
        config, archive, target, command, environment = self.dsh_registry_fixture()
        profile = config.parent
        link = profile / execution.DSH_LINK
        frozen = (config, *(profile / relative for relative in execution.DSH_LOCKS),
                  profile / "node_modules/.modules.yaml")
        before = [path.read_bytes() for path in frozen]
        previous_target = os.readlink(link)
        unrelated = profile / "unrelated.txt"
        unrelated.write_bytes(b"preserve unrelated profile files")
        self.check()
        cancelled = self.preview()
        self.assertEqual(self.status()["state"], "idle")
        self.assertEqual([path.read_bytes() for path in frozen], before)
        self.assertEqual(os.readlink(link), previous_target)
        confirmed = self.preview()
        self.assertEqual(self.apply(cancelled)["state"], "confirmation_required")
        self.assertEqual(confirmed["state"], "ready", confirmed)
        planned = self.by_component(confirmed)
        self.assertEqual({name: item["state"] for name, item in planned.items()},
                         {"cli": "planned", "dsh": "planned"})
        self.assertEqual(planned["dsh"]["channel"]["selector"], "^8.1.0")
        self.fixture.running.side_effect = lambda component, home: component == "dsh"
        waiting = self.by_component(self.apply(confirmed))
        self.assertEqual({name: item["state"] for name, item in waiting.items()},
                         {"cli": "installed", "dsh": "waiting"})
        self.assertEqual([path.read_bytes() for path in frozen], before)
        self.assertEqual(os.readlink(link), previous_target)
        self.fixture.running.side_effect = None
        new_data = archive.read_bytes()
        verify = execution.verify_dsh_registry_package

        def fail_live_verify(directory, *args, **kwargs):
            verify(directory, *args, **kwargs)
            if directory == profile:
                self.assertEqual((profile / "package.json").read_bytes(), before[0])
                self.assertNotEqual(os.readlink(link), previous_target)
                self.assertTrue(sources._match_dsh_archive(link.resolve(), archive, sha256(new_data).hexdigest(),
                                                           exact=True))
                receipt = transaction.read_record(self.directory / transaction.RECEIPT)
                self.assertEqual(receipt["active"]["group"], [planned["dsh"]["installation_id"]])
                self.assertTrue(receipt["active"]["written"] or receipt["active"]["inflight"])
                raise execution.InstallError("synthetic post-write registry verification failure")

        with patch.object(execution, "verify_dsh_registry_package", side_effect=fail_live_verify):
            failed = self.retry(waiting["dsh"], confirmed["plan_id"])
        self.assertEqual(failed["state"], "partial", failed)
        failed_items = self.by_component(failed)
        self.assertEqual(failed_items["cli"], waiting["cli"])
        self.assertEqual(failed_items["dsh"]["state"], "failed", failed)
        self.assertIn("synthetic post-write registry verification failure", failed_items["dsh"]["message"])
        self.assertEqual([path.read_bytes() for path in frozen], before)
        self.assertEqual(os.readlink(link), previous_target)
        self.assertEqual(unrelated.read_bytes(), b"preserve unrelated profile files")
        self.assertEqual(self.status(), failed)
        swap = execution.swap_dsh_profile
        destination = link.parent / execution.dsh_registry_link(target["version"]).parents[1]

        def interrupt_after_swap(live, replacement):
            receipt = transaction.read_record(self.directory / transaction.RECEIPT)
            inflight = receipt["active"]["inflight"]
            expected_paths = {link, destination, *(profile / item for item in execution.DSH_LOCKS)}
            self.assertEqual({Path(name) for name in inflight["expected_after"]}, expected_paths)
            self.assertEqual(os.readlink(link), previous_target)
            self.assertFalse(destination.exists())
            swap(live, replacement)
            self.assertEqual(
                {str(path): transaction.stamp(path, self.home, link=path == link) for path in expected_paths},
                inflight["expected_after"],
            )
            raise Interrupted

        with patch.object(execution, "swap_dsh_profile", side_effect=interrupt_after_swap), self.assertRaises(Interrupted):
            self.retry(failed_items["dsh"], confirmed["plan_id"])
        interrupted = self.by_component(self.status())
        self.assertEqual(interrupted["dsh"]["state"], "recovery_required")
        self.assertEqual(interrupted["cli"], waiting["cli"])
        self.assertTrue(destination.exists())
        updated_link = os.readlink(link)
        updated_locks = [(profile / relative).read_bytes() for relative in execution.DSH_LOCKS]
        external = json.loads(before[0])
        external["dependencies"][sources.DSH_PACKAGE] = "~8.2.0"
        self.write(config, external)
        conflicted = self.by_component(self.retry(interrupted["dsh"], confirmed["plan_id"]))
        self.assertEqual(conflicted["dsh"]["state"], "recovery_required")
        self.assertIn("另外修改", conflicted["dsh"]["message"])
        self.assertEqual(json.loads(config.read_bytes()), external)
        self.assertEqual(os.readlink(link), updated_link)
        self.assertEqual([(profile / relative).read_bytes() for relative in execution.DSH_LOCKS], updated_locks)
        self.assertTrue(destination.exists())
        config.write_bytes(before[0])

        def require_original_before_retry(live, replacement):
            self.assertEqual([path.read_bytes() for path in frozen], before)
            self.assertEqual(os.readlink(link), previous_target)
            self.assertFalse(destination.exists())
            swap(live, replacement)

        with patch.object(execution, "swap_dsh_profile", side_effect=require_original_before_retry) as swap_for_retry:
            finished = self.retry(interrupted["dsh"], confirmed["plan_id"])
            swap_for_retry.assert_called_once()
        self.assertEqual(finished["state"], "complete", finished)
        final_items = self.by_component(finished)
        self.assertEqual(final_items["cli"], waiting["cli"])
        self.assertEqual(final_items["dsh"]["host_reload"], "dsh")
        self.assertEqual(config.read_bytes(), before[0])
        for relative in execution.DSH_LOCKS:
            lock = (profile / relative).read_text()
            self.assertIn(target["integrity"], lock)
            self.assertNotIn("127.0.0.1", lock)
        [listing] = json.loads(self.fixture.native([*command, "list", "--json"], profile, environment))
        self.assertEqual(listing["dependencies"][sources.DSH_PACKAGE]["resolved"], target["asset_url"])
        self.assertTrue(sources._match_dsh_archive(link.resolve(), archive, sha256(new_data).hexdigest(), exact=True))
        self.assertEqual(execution.dsh_saved_archive(self.directory, target).read_bytes(), new_data)
        self.assertEqual(self.status(), finished)

    def test_retry_requires_the_plan_shown_with_the_stable_installation_id(self):
        self.fixture.skill()
        self.check()
        first = self.preview()
        failed = {"state": "failed", "message": "unavailable", "host_reload": None}
        with patch.object(execution, "execute", return_value=failed):
            [old_item] = self.apply(first)["items"]
            later = fixtures.build_package(self.fixture.root / "later", candidate_version="v8.3.0")
            self.fixture.published("v8.3.0", later)
            self.check()
            second = self.preview()
            [item] = self.apply(second)["items"]
        self.assertEqual(item["installation_id"], old_item["installation_id"])
        self.assertEqual((old_item["target_version"], item["target_version"]), ("v8.2.0", "v8.3.0"))
        with patch.object(execution, "execute", wraps=execution.execute) as execute:
            refusal = self.retry(old_item, first["plan_id"])
            self.assertEqual(refusal["state"], "confirmation_required")
            execute.assert_not_called()
            self.assertEqual(self.retry(item, second["plan_id"])["state"], "complete")
            self.assertEqual(execute.call_args[0][0]["target"]["version"], "v8.3.0")

    def test_real_wait_failure_rollback_and_retry_keep_dsh_and_original_project(self):
        self.fixture.skill()
        _, profile, _ = self.codex_release()
        config = self.dsh_release()
        project, task, original = self.project()
        first = transaction.stamp(self.skill_path, self.home)
        self.check()
        plan = self.preview()
        rows = self.by_component(plan)
        self.assertEqual(set(rows), {"cli", "codex", "dsh"}, plan)
        self.assertTrue(all(item["state"] == "planned" for item in rows.values()), plan)
        cache = profile / "plugins/cache/worklog-codex-local/worklog-codex"
        old_cache = transaction.stamp(cache, self.home)
        codex_config = (profile / "config.toml").read_bytes()
        local_root = profile / "worklog/codex"
        original_release = transaction.stamp(local_root, self.home)
        self.fixture.running.side_effect = lambda component, home: component == "codex"
        wait = self.apply(plan)
        self.assertEqual(wait["state"], "partial", wait)
        outcomes = self.by_component(wait)
        self.assertEqual({name: row["state"] for name, row in outcomes.items()},
                         {"cli": "waiting", "codex": "waiting", "dsh": "installed"})
        self.assertEqual(outcomes["codex"]["retry_installation_ids"],
                         [rows[name]["installation_id"] for name in ("cli", "codex")])
        self.assertEqual(transaction.stamp(self.skill_path, self.home), first)
        installed_dsh = (config.parent / "node_modules/worklog-dsh/package.json").read_text()
        self.assertIn("8.2.0", installed_dsh)
        self.fixture.running.side_effect = None
        with patch.object(execution, "verify_runtime", side_effect=execution.InstallError("synthetic native failure")):
            failed = self.retry(outcomes["codex"])
        self.assertEqual(failed["state"], "partial", failed)
        outcomes = self.by_component(failed)
        self.assertEqual({name: row["state"] for name, row in outcomes.items()},
                         {"cli": "rolled_back", "codex": "failed", "dsh": "installed"}, failed)
        self.assertIn("synthetic native failure", outcomes["codex"]["message"])
        self.assertEqual(transaction.stamp(self.skill_path, self.home), first)
        self.assertEqual(transaction.stamp(cache, self.home), old_cache)
        self.assertEqual(transaction.stamp(local_root, self.home), original_release)
        self.assertEqual((profile / "config.toml").read_bytes(), codex_config)
        self.assertEqual(self.fixture.worklog(project, "task-get", arguments=(task,)), original)
        accepted = self.retry(outcomes["cli"])
        self.assertEqual(accepted["state"], "complete", accepted)
        finished = self.by_component(accepted)
        self.assertEqual(finished["codex"]["host_reload"], "codex")
        self.assertEqual(finished["dsh"]["host_reload"], "dsh")
        self.assertIsNone(finished["cli"]["host_reload"])
        self.assertEqual((config.parent / "node_modules/worklog-dsh/package.json").read_text(), installed_dsh)
        self.assertEqual(self.status(), accepted)
        self.assertEqual(self.fixture.worklog(project, "task-get", arguments=(task,)), original)

    def real_dsh_failure_applies_original_package_type(self, *, direct):
        config = self.dsh_release()
        node_modules = config.parent / "node_modules"
        before = {path: path.read_bytes() for path in (config, config.parent / "pnpm-lock.yaml",
                                                       node_modules / ".pnpm/lock.yaml", node_modules / ".modules.yaml")}
        store = execution.dsh_release_store(config.parent)
        package = node_modules / sources.DSH_PACKAGE
        if direct:
            copy = self.fixture.root / "dsh-direct"
            shutil.copytree(package, copy)
            package.unlink()
            copy.rename(package)
            unrelated_ignored = node_modules / ".ignored/unrelated"
            unrelated_ignored.parent.mkdir(exist_ok=True)
            unrelated_ignored.write_bytes(b"another package")
        old_package = transaction.stamp(package, self.home, link=True)
        self.assertEqual(package.is_symlink(), not direct)
        old_versions = list(transaction.dsh_versions(node_modules / ".pnpm"))
        self.check()
        plan = self.preview()
        new_unrelated = node_modules / ".pnpm/worklog-dsh@unrelated-profile-cache"

        def fail_after_write(*_args):
            self.assertTrue(package.is_symlink())
            if direct:
                self.assertEqual(transaction.stamp(node_modules / ".ignored/worklog-dsh", self.home), old_package)
            new_unrelated.mkdir()
            (new_unrelated / "owner.txt").write_bytes(b"another process")
            raise execution.InstallError("synthetic DSH failure")

        with patch.object(execution, "load_panel_assets", side_effect=fail_after_write):
            receipt = self.apply(plan)
        self.assertEqual(receipt["state"], "partial", receipt)
        [failed] = receipt["items"]
        self.assertEqual(failed["state"], "failed", receipt)
        self.assertTrue(failed["retryable"])
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual(transaction.stamp(package, self.home, link=True), old_package)
        self.assertEqual(package.is_symlink(), not direct)
        self.assertEqual(transaction.dsh_versions(node_modules / ".pnpm"), sorted([*old_versions, new_unrelated]))
        self.assertEqual((new_unrelated / "owner.txt").read_bytes(), b"another process")
        if direct:
            self.assertFalse((node_modules / ".ignored/worklog-dsh").exists())
            self.assertEqual(unrelated_ignored.read_bytes(), b"another package")
        self.assertFalse(any((self.directory / "update-assets").rglob("*.tgz")))
        shutil.rmtree(new_unrelated)
        self.assertEqual(self.retry(failed)["state"], "complete")
        self.assertEqual(execution.dsh_release_store(config.parent), store)

    def test_real_dsh_failure_restores_registration_link_and_its_own_virtual_version(self):
        self.real_dsh_failure_applies_original_package_type(direct=False)

    def test_real_dsh_failure_restores_original_direct_directory(self):
        self.real_dsh_failure_applies_original_package_type(direct=True)

    def test_dsh_rechecks_original_after_staging_without_overwriting_later_config(self):
        config = self.dsh_release()
        self.check()
        plan = self.preview()
        initial = json.loads(config.read_text())
        written = {**initial, "description": "a concurrent, unrelated user edit"}
        actual_write = execution.write_atomic

        def edit_after_asset(path, data):
            actual_write(path, data)
            self.write(config, written)

        with patch.object(execution, "write_atomic", side_effect=edit_after_asset), patch.object(
            execution, "run", wraps=execution.run,
        ) as command:
            response = self.apply(plan)
        self.assertEqual(response["state"], "confirmation_required", response)
        self.assertFalse(any("add" in call.args[0] for call in command.call_args_list))
        self.assertEqual(json.loads(config.read_text()), written)
        self.assertFalse(any((self.directory / "update-assets").rglob("*.tgz")))

    def test_real_marketplace_failure_restores_old_checkout_cache_skill_and_project(self):
        self.fixture.skill()
        profile = self.codex_marketplace()
        project, task, original = self.project()
        paths = [self.skill_path, profile / "config.toml", profile / ".tmp/marketplaces/worklog-codex",
                 profile / "plugins/cache/worklog-codex/worklog-codex"]
        before = [transaction.stamp(path, self.home) for path in paths]
        self.check()
        plan = self.preview()
        self.assertEqual(plan["state"], "ready", plan)
        original_command = sources._git_command

        def time_out_download(destination, *args):
            command, environment = original_command(destination, *args)
            if args[0] == "fetch":
                return [sys.executable, "-c", "import time; time.sleep(10)"], environment
            return command, environment

        with patch.object(sources, "_git_command", side_effect=time_out_download), \
                patch.object(sources, "GIT_FETCH_TIMEOUT", 0.2):
            timeout = self.by_component(self.apply(plan))
        self.assertEqual(timeout["codex"]["state"], "failed", timeout)
        self.assertIn("已尝试 2 次", timeout["codex"]["message"])
        self.assertIn("单次下载超过 0.2 秒", timeout["codex"]["message"])
        self.assertEqual(timeout["cli"]["state"], "rolled_back")
        self.assertEqual([transaction.stamp(path, self.home) for path in paths], before)
        genuine_verify = execution.verify_runtime

        def fail_after_native(plugin, codex_home, environment):
            genuine_verify(plugin, codex_home, environment)
            self.assertEqual(plugin.name, "8.2.0")
            self.assertIn("v8.2.0", (self.skill_path / "scripts/release-version.json").read_text())
            raise execution.InstallError("validated Marketplace target, then interrupted the pair")

        with patch.object(execution, "verify_runtime", side_effect=fail_after_native):
            receipt = self.retry(timeout["codex"], plan["plan_id"])
        outcomes = self.by_component(receipt)
        self.assertEqual({key: value["state"] for key, value in outcomes.items()},
                         {"cli": "rolled_back", "codex": "failed"}, receipt)
        self.assertIn("validated Marketplace target", outcomes["codex"]["message"])
        self.assertEqual([transaction.stamp(path, self.home) for path in paths], before)
        completed = self.retry(outcomes["codex"], plan["plan_id"])
        self.assertEqual(completed["state"], "complete", completed)
        self.assertEqual(self.fixture.worklog(project, "task-get", arguments=(task,)), original)

    def test_opencode_requires_active_new_skill_contract_before_live_cache_write(self):
        self.fixture.skill()
        config, old, unrelated = self.opencode(target_contract=3)
        original = config.read_bytes()
        initial_skill = transaction.stamp(self.skill_path, self.home)
        old_cache = transaction.stamp(old, self.home)
        self.check()
        plan = self.preview()
        self.assertEqual({item["component"] for item in plan["items"]}, {"cli", "opencode"}, plan)
        receipt = self.apply(plan)
        items = self.by_component(receipt)
        self.assertEqual({key: value["state"] for key, value in items.items()},
                         {"cli": "rolled_back", "opencode": "failed"}, receipt)
        self.assertIn("面板资源版本不兼容", items["opencode"]["message"])
        self.assertEqual(transaction.stamp(self.skill_path, self.home), initial_skill)
        self.assertEqual(transaction.stamp(old, self.home), old_cache)
        self.assertFalse((old.parent / "8.2.0").exists())
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(unrelated.read_bytes(), b"unrelated selector and cache")

    def test_opencode_recovery_removes_only_the_new_selector_version(self):
        self.fixture.skill()
        config, old, unrelated = self.opencode()
        initial_skill = transaction.stamp(self.skill_path, self.home)
        original = config.read_bytes()
        old_cache = transaction.stamp(old, self.home)
        self.check()
        plan = self.preview()
        genuine = execution.install_opencode

        def fail_after_copy(*args, **kwargs):
            installed = genuine(*args, **kwargs)
            self.assertEqual(installed["installed_version"], "8.2.0")
            self.assertTrue((old.parent / "8.2.0").is_dir())
            raise execution.InstallError("synthetic failure after copying the target cache")

        with patch.object(execution, "install_opencode", side_effect=fail_after_copy):
            receipt = self.apply(plan)
        items = self.by_component(receipt)
        self.assertEqual({key: value["state"] for key, value in items.items()},
                         {"cli": "rolled_back", "opencode": "failed"}, receipt)
        self.assertEqual(transaction.stamp(self.skill_path, self.home), initial_skill)
        self.assertEqual(transaction.stamp(old, self.home), old_cache)
        self.assertFalse((old.parent / "8.2.0").exists())
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(unrelated.read_bytes(), b"unrelated selector and cache")
        accepted = self.retry(items["opencode"])
        self.assertEqual(accepted["state"], "complete", accepted)
        self.assertEqual(self.by_component(accepted)["opencode"]["host_reload"], "opencode")
        self.assertTrue((old.parent / "8.2.0").is_dir())

    def test_opencode_rejects_unsupported_nested_link_before_publishing(self):
        self.fixture.skill()
        config, old, unrelated = self.opencode(staged_link=True)
        before = config.read_bytes()
        self.check()
        receipt = self.apply(self.preview())
        item = self.by_component(receipt)["opencode"]
        self.assertEqual(item["state"], "failed", receipt)
        self.assertIn("无法验证的链接", item["message"])
        self.assertFalse((old.parent / "8.2.0").exists())
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(unrelated.read_bytes(), b"unrelated selector and cache")

    def test_hosts_are_independent_when_common_skill_has_no_update(self):
        self.codex_release()
        config, old, _ = self.opencode()
        original = config.read_bytes()
        self.check()
        plan = self.preview()
        self.assertEqual({item["component"] for item in plan["items"] if item["state"] == "planned"},
                         {"codex", "opencode"}, plan)
        self.fixture.running.side_effect = lambda component, home: component == "codex"
        receipt = self.apply(plan)
        items = self.by_component(receipt)
        self.assertEqual((items["codex"]["state"], items["opencode"]["state"]),
                         ("waiting", "installed"), receipt)
        self.assertEqual(items["codex"]["retry_installation_ids"], [items["codex"]["installation_id"]])
        self.assertEqual(items["opencode"]["host_reload"], "opencode")
        self.assertTrue((old.parent / "8.2.0").is_dir())
        self.assertEqual(config.read_bytes(), original)
        self.fixture.running.side_effect = None
        with patch.object(execution, "execute", wraps=execution.execute) as execute:
            complete = self.retry(items["codex"])
        self.assertEqual(complete["state"], "complete", complete)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(execute.call_args[0][0]["installation_id"], items["codex"]["installation_id"])

    def test_unselected_plugins_are_checked_when_only_the_common_skill_updates(self):
        self.fixture.skill()
        local = self.home / "retained-opencode"
        self.write(local / "package.json", {"name": sources.OPENCODE_PACKAGE, "version": "8.1.0"})
        code = local / "gui-experimental.cjs"
        code.write_text("const guiResourceVersion = 3;\n")
        config = self.write(self.home / ".config/opencode/opencode.json", {"plugin": [local.as_uri()]})
        first = transaction.stamp(self.skill_path, self.home)
        self.check()
        install_module = sys.modules[execution.install_skill_archive.__module__]
        with patch.object(install_module, "exchange_paths", wraps=execution.exchange_paths) as exchange:
            receipt = self.apply(self.preview())
        exchange.assert_not_called()
        items = self.by_component(receipt)
        self.assertEqual(items["opencode"]["state"], "manual")
        self.assertEqual(items["cli"]["state"], "failed", receipt)
        self.assertIn("面板资源版本不兼容", items["cli"]["message"])
        self.assertEqual(transaction.stamp(self.skill_path, self.home), first)
        self.assertEqual(json.loads(config.read_text()), {"plugin": [local.as_uri()]})

    def test_old_plan_is_rejected_when_target_metadata_config_or_installed_scope_changes(self):
        self.fixture.skill()
        _, profile, _ = self.codex_release()
        self.check()
        old = self.preview()
        config = profile / "config.toml"
        initial = config.read_bytes()
        config.write_bytes(initial + b"\n# was edited after confirmation\n")
        with patch.object(execution, "execute") as execute:
            self.assertEqual(self.apply(old)["state"], "confirmation_required")
            execute.assert_not_called()
        config.write_bytes(initial)
        self.assertEqual(self.apply(old)["state"], "confirmation_required")

        too_small = self.preview()
        self.opencode()
        self.check()
        with patch.object(execution, "execute") as execute:
            self.assertEqual(self.apply(too_small)["state"], "confirmation_required")
            execute.assert_not_called()
        plan = self.preview()
        self.fixture.running.side_effect = lambda component, home: component == "codex"
        waiting = self.apply(plan)
        self.assertEqual(waiting["state"], "waiting")
        self.fixture.running.side_effect = None
        digest = self.fixture.releases[-1]["assets"][0]
        digest["digest"] = "sha256:" + "1" * 64
        self.check()
        with patch.object(execution, "execute") as execute:
            stale = self.retry(self.by_component(waiting)["codex"])
            self.assertEqual(stale["state"], "confirmation_required")
            execute.assert_not_called()

    def test_recovery_waits_when_a_group_host_reopens_after_first_write(self):
        self.fixture.skill()
        self.codex_release()
        first = transaction.stamp(self.skill_path, self.home)
        self.check()
        plan = self.preview()
        call = execution.execute

        def reopen_after_cli(confirmation, **kwargs):
            receipt = call(confirmation, **kwargs)
            if confirmation["installation_id"].startswith("cli:"):
                self.assertEqual(receipt["state"], "installed", receipt)
                self.fixture.running.side_effect = lambda component, home: component == "codex"
            return receipt

        with patch.object(execution, "execute", side_effect=reopen_after_cli):
            waiting = self.apply(plan)
        self.assertEqual(waiting["state"], "waiting", waiting)
        self.assertEqual(self.by_component(waiting)["codex"]["state"], "pending")
        item = self.by_component(waiting)["cli"]
        self.assertEqual(item["state"], "recovery_required")
        self.assertEqual(self.retry(item), waiting)
        self.assertIn("v8.2.0", (self.skill_path / "scripts/release-version.json").read_text())
        self.fixture.running.side_effect = None

        def refuse_update(*args, **kwargs):
            self.assertEqual(transaction.stamp(self.skill_path, self.home), first)
            return {"state": "failed", "message": "stop after verifying rollback", "host_reload": None}

        with patch.object(execution, "execute", side_effect=refuse_update):
            failed = self.retry(item)
        self.assertEqual(failed["state"], "partial", failed)
        self.assertEqual(transaction.stamp(self.skill_path, self.home), first)

    def test_real_codex_zip_defers_rollback_when_host_reopens_during_verification(self):
        self.fixture.skill()
        _, profile, _ = self.codex_release()
        cache = profile / "plugins/cache/worklog-codex-local/worklog-codex"
        original = transaction.stamp(cache, self.home)
        self.check()
        plan = self.preview()

        def reopen_after_native(*_args):
            self.assertTrue((cache / "8.2.0").is_dir())
            self.fixture.running.side_effect = lambda component, home: component == "codex"
            raise execution.InstallError("the host reopened after the new files were written")

        with patch.object(execution, "verify_runtime", side_effect=reopen_after_native):
            waiting = self.apply(plan)
        self.assertEqual(waiting["state"], "waiting", waiting)
        item = self.by_component(waiting)["codex"]
        self.assertEqual(item["state"], "recovery_required")
        self.assertTrue((cache / "8.2.0").is_dir())
        self.fixture.running.side_effect = None

        def stop_after_recovery(*_args, **_kwargs):
            self.assertEqual(transaction.stamp(cache, self.home), original)
            return {"state": "failed", "message": "verified the previously installed files", "host_reload": None}

        with patch.object(execution, "execute", side_effect=stop_after_recovery):
            restored = self.retry(item)
        self.assertEqual(restored["state"], "partial", restored)
        self.assertEqual(transaction.stamp(cache, self.home), original)

    def test_new_edit_to_a_written_cache_blocks_recovery_without_overwriting(self):
        self.fixture.skill()
        _, profile, _ = self.codex_release()
        cache = profile / "plugins/cache/worklog-codex-local/worklog-codex"
        self.check()

        def edit_after_native(installed, *_args):
            (installed / "external-edit.txt").write_bytes(b"a separate writer")
            raise execution.InstallError("verify failed after the cache changed")

        with patch.object(execution, "verify_runtime", side_effect=edit_after_native):
            receipt = self.apply(self.preview())
        self.assertEqual(receipt["state"], "partial", receipt)
        item = self.by_component(receipt)["codex"]
        self.assertEqual(item["state"], "recovery_required")
        self.assertIn("另外修改", item["message"])
        self.assertEqual((cache / "8.2.0/external-edit.txt").read_bytes(), b"a separate writer")
        self.assertIn("v8.2.0", (self.skill_path / "scripts/release-version.json").read_text())
        active = read_json(self.directory / transaction.RECEIPT, {})["active"]
        self.assertTrue(transaction.backup_path(self.directory, active).is_dir())

    def test_reconfirmation_keeps_recovered_and_unattempted_items_distinct(self):
        self.fixture.skill()
        self.codex_release()
        self.opencode()
        self.check()
        genuine = execution.execute

        def change_target(confirmation, **kwargs):
            if confirmation["installation_id"].startswith("codex:"):
                return {"state": "target_changed", "message": "the approved target changed", "host_reload": None}
            self.assertTrue(confirmation["installation_id"].startswith("cli:"))
            return genuine(confirmation, **kwargs)

        with patch.object(execution, "execute", side_effect=change_target):
            receipt = self.apply(self.preview())
        self.assertEqual(receipt["state"], "confirmation_required")
        items = self.by_component(receipt)
        self.assertEqual({key: item["state"] for key, item in items.items()},
                         {"cli": "rolled_back", "codex": "confirmation_required", "opencode": "pending"})
        self.assertTrue(all(not item["retryable"] for item in items.values()))

    def test_tree_stamp_separates_file_content_from_the_next_entry(self):
        one, two = self.home / "combined", self.home / "split"
        one.mkdir()
        two.mkdir()
        (two / "a").write_bytes(b"first")
        (two / "b").write_bytes(b"second")
        old_boundary = f"b\0{(two / 'b').stat().st_mode}\0".encode()
        (one / "a").write_bytes(b"first" + old_boundary + b"second")
        self.assertNotEqual(transaction.stamp(one, self.home), transaction.stamp(two, self.home))

    def test_interruption_recovery_requires_explicit_retry_and_preserves_corrupt_backup(self):
        self.fixture.skill()
        project, task, original = self.project()
        self.check()
        plan = self.preview()
        call = execution.execute

        def interrupt(*args, **kwargs):
            self.assertEqual(call(*args, **kwargs)["state"], "installed")
            raise Interrupted

        with patch.object(execution, "execute", side_effect=interrupt), self.assertRaises(Interrupted):
            self.apply(plan)
        record_path = self.directory / transaction.RECEIPT
        raw = record_path.read_bytes()
        interrupted = self.status()
        self.assertEqual(record_path.read_bytes(), raw)
        [item] = interrupted["items"]
        self.assertEqual(item["state"], "recovery_required")
        self.assertEqual(self.preview(), interrupted)
        journal = read_json(record_path, {})["active"]
        backup = transaction.backup_path(self.directory, journal)
        name = journal["entries"][str(self.skill_path)]["copy"]
        version = backup / name / "scripts/release-version.json"
        bytes_before_corruption = version.read_bytes()
        version.write_bytes(b"synthetic destructive corruption")
        blocked = self.retry(item)
        self.assertEqual(blocked["state"], "partial", blocked)
        self.assertIn("恢复失败", blocked["items"][0]["message"])
        self.assertTrue(backup.is_dir())
        self.assertIn("v8.2.0", (self.skill_path / "scripts/release-version.json").read_text())
        version.write_bytes(bytes_before_corruption)
        with patch.object(execution, "execute", side_effect=lambda *args, **kwargs: {
            "state": "failed", "message": "retry unavailable for this test", "host_reload": None,
        }):
            retried = self.retry(item)
        self.assertEqual(retried["items"][0]["state"], "failed", retried)
        self.assertFalse(backup.exists())
        self.assertIn("v8.1.0", (self.skill_path / "scripts/release-version.json").read_text())
        self.assertEqual(self.fixture.worklog(project, "task-get", arguments=(task,)), original)

    def test_real_dsh_callback_retains_lock_through_native_command_after_updater_exits(self):
        config = self.dsh_release()
        self.check()
        plan = self.preview()
        ready, release = self.fixture.root / "ready", self.fixture.root / "release"
        command_path = self.fixture.root / "paused-dsh"
        command_path.write_text(f"""#!{sys.executable}
from pathlib import Path
from time import monotonic, sleep
import json

config = Path({str(config)!r})
current = json.loads(config.read_text())
current['description'] = 'native command was interrupted'
config.write_text(json.dumps(current))
Path({str(ready)!r}).touch()
deadline = monotonic() + 15
while not Path({str(release)!r}).exists() and monotonic() < deadline:
    sleep(0.02)
""")
        command_path.chmod(0o755)
        script = Path(transaction.__file__)

        def command(name):
            raw = subprocess.check_output([sys.executable, "-E", "-s", "-B", str(script),
                                           name, "--home", str(self.home)], text=True, timeout=20)
            return json.loads(raw)["state"]

        updater = os.fork()
        if updater == 0:
            try:
                with patch.object(execution, "native_cli", return_value=str(command_path)):
                    self.apply(plan)
            finally:
                os._exit(0)
        try:
            deadline = monotonic() + 10
            while not ready.exists() and monotonic() < deadline:
                sleep(0.02)
            self.assertTrue(ready.exists(), "native DSH command did not start")
            os.kill(updater, signal.SIGKILL)
            os.waitpid(updater, 0)
            updater = None
            self.assertEqual(command("status"), "working")
            self.assertEqual(command("preview"), "busy")
        finally:
            release.touch()
            if updater is not None:
                os.kill(updater, signal.SIGKILL)
                os.waitpid(updater, 0)
        deadline = monotonic() + 10
        while command("status") == "working" and monotonic() < deadline:
            sleep(0.02)
        [item] = self.status()["items"]
        recovery = self.retry(item)
        self.assertEqual(recovery["state"], "partial", recovery)
        self.assertIn("无法确认该改动归属", recovery["items"][0]["message"])
        self.assertIn("native command was interrupted", config.read_text())
        self.assertTrue(any((self.directory / "update-assets").rglob("*.tgz")))


if __name__ == "__main__":
    unittest.main()
