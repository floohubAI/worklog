from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tarfile import TarInfo, open as open_tar
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError
from zipfile import ZipFile

import worklog_update_sources
from worklog_release import RELEASES_PAGE
from worklog_update_sources import GITHUB, NPM, discover_installations, query_updates, read_git_ref

SELECTOR = "github:floohubAI/worklog#main::path:gui/opencode"
ALIAS = "git+https://github.com/floohubAI/worklog.git#main::path:gui/opencode"
OPENCODE = "worklog-opencode-gui"
DSH = "worklog-dsh"
CODEX = "worklog-codex@worklog-codex"
CODEX_LOCAL = "worklog-codex@worklog-codex-local"
OLD_COMMIT = "1" * 40


def release(tag, name, *, digest=None, **changes):
    url = f"{RELEASES_PAGE}/download/{tag}/{name}"
    asset = {"name": name, "browser_download_url": url}
    if digest:
        asset["digest"] = f"sha256:{digest}"
    return {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset], **changes}


def zip_bytes(files):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


class UpdateSourcesTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="worklog-update-sources-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.codex = self.home / ".codex/config.toml"
        self.opencode = self.home / ".config/opencode/opencode.json"
        self.dsh = self.home / ".dsh/profiles/desktop/package.json"
        self.skill = self.home / ".agents/skills/worklog"

    def test_managed_product_update_uses_full_release_and_separate_component_version(self):
        self.write(self.skill / "SKILL.md", "# Test skill")
        self.write(self.skill / "scripts/worklog.py", "# Synthetic CLI")
        metadata = {"version": "v7.0.0", "productVersion": "v8.0.0", "deliveryProfile": "release"}
        manifest = self.skill / "scripts/release-version.json"
        self.write(manifest, json.dumps(metadata))
        rows = discover_installations(home=self.home)
        self.assertEqual([(row["component"], row["installed_version"]) for row in rows],
                         [("product", "v8.0.0"), ("cli", "v7.0.0")])
        old_skill = release("v9.1.0", "worklog-skill-v9.1.0.zip")
        target = release("v8.2.0", "delivery.json")
        target["assets"].extend(release("v8.2.0", "install-worklog.pyz")["assets"])
        updates = query_updates(rows, releases=lambda: [old_skill, target])
        self.assertEqual([(row["component"], row["status"]) for row in updates],
                         [("product", "update_available"), ("cli", "managed_component")])
        self.assertEqual(updates[0]["target"]["version"], "v8.2.0")

        self.write(manifest, json.dumps({**metadata, "deliveryProfile": "local-test"}))
        rows = discover_installations(home=self.home)
        with patch("worklog_update_sources.github_releases") as releases:
            updates = query_updates(rows)
        self.assertEqual([row["status"] for row in updates], ["locked", "managed_component"])
        releases.assert_not_called()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def json(self, path, data):
        self.write(path, json.dumps(data))

    def discover(self, **options):
        rows = discover_installations(self.home, **options)
        self.assertEqual(json.loads(json.dumps(rows)), rows)
        return rows

    def opencode_lock(self, selector=SELECTOR, commit=OLD_COMMIT, version="0.2.1", *,
                      cache=None, origin=None, installed=True):
        cache = cache or self.home / ".cache"
        origin = origin or "git+ssh://git@github.com/floohubAI/worklog.git"
        path = cache / f"opencode/npm/git-{commit[:7]}-x/{version}/package-lock.json"
        self.json(path, {"packages": {
            "": {"dependencies": {OPENCODE: selector}},
            f"node_modules/{OPENCODE}": {"version": version, "resolved": f"{origin}#{commit}::path:gui/opencode"},
        }})
        if installed:
            self.json(path.parent / f"node_modules/{OPENCODE}/package.json", {"name": OPENCODE, "version": version})
        return path

    def dsh_profile(self, selector, version, *, profile=None, resolved=None, root_selector=None):
        profile = profile or self.dsh
        self.json(profile, {"dependencies": {DSH: selector}})
        self.json(profile.parent / "node_modules/worklog-dsh/package.json", {"name": DSH, "version": version})
        if resolved:
            self.json(profile.parent / "package-lock.json", {"packages": {
                "": {"dependencies": {DSH: root_selector or selector}},
                "node_modules/worklog-dsh": {"name": DSH, "version": version, "resolved": resolved},
            }})
        return profile

    def codex_plugin(self, version="0.4.1", *, ref="codex-marketplace"):
        self.write(self.codex, f'[marketplaces.worklog-codex]\nref = "{ref}"\n')
        return {"pluginId": CODEX, "version": version, "enabled": False,
                "source": {"path": str(self.home / ".codex/repos/worklog/worklog-panel")},
                "marketplaceSource": {"sourceType": "git", "source": GITHUB}}

    def install_skill(self, version="v0.7.1"):
        files = {"SKILL.md": "# workLog", "scripts/worklog.py": "# CLI",
                 "scripts/release-version.json": json.dumps({"version": version})}
        for name, content in files.items():
            self.write(self.skill / name, content)
        return zip_bytes({f"worklog/{name}": content for name, content in files.items()})

    def test_each_component_uses_its_own_channel(self):
        codex = self.codex_plugin()
        version = "0.2.1"
        self.dsh_profile("^0.2.0", version, resolved=f"{NPM}/{DSH}/-/{DSH}-{version}.tgz")
        self.write(self.opencode.with_suffix(".jsonc"), f'{{"plugins": [["{SELECTOR}", {{}}],], /* kept */}}')
        extra = self.root / "extra.json"
        self.json(extra, {"plugin": [{"package": ALIAS}, SELECTOR]})
        lock = self.opencode_lock()
        self.opencode_lock("github:floohubAI/worklog#ignored::path:gui/opencode", "9" * 40)
        skill_archive = self.install_skill()
        alias = self.home / ".codex/skills/worklog"
        alias.parent.mkdir()
        alias.symlink_to(self.skill, target_is_directory=True)
        rows = self.discover(config_paths={"opencode": [extra]}, codex_inventory=lambda _: [codex])
        self.assertEqual([row["component"] for row in rows], ["codex", "dsh", "opencode", "cli"])
        self.assertFalse(rows[0]["evidence"]["enabled"])
        self.assertEqual(rows[2]["evidence"]["config_paths"], sorted(map(str, [extra, self.opencode.with_suffix(".jsonc")])))
        self.assertEqual(rows[2]["evidence"]["lock_paths"], [str(lock)])
        self.assertEqual(rows[2]["installed_revision"], OLD_COMMIT)
        self.assertEqual(set(rows[3]["evidence"]["config_paths"]), {str(alias), str(self.skill)})

        git_calls = []

        def git(source, branch, paths):
            git_calls.append((source, branch))
            return self.branch_snapshot(branch, paths)

        repo = self.root / "git"
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")
        self.json(repo / "gui/opencode/package.json", {"name": OPENCODE, "version": version})
        self.commit(repo)
        self.git(repo, "checkout", "-qb", "codex-marketplace")
        self.json(repo / ".agents/plugins/marketplace.json",
                  {"name": "worklog-codex", "plugins": [
                      {"name": "worklog-codex", "source": {"source": "local", "path": "./worklog-panel"}},
                  ]})
        self.json(repo / "worklog-panel/.codex-plugin/plugin.json", {"name": "worklog-codex", "version": "0.4.2"})
        codex_commit = self.commit(repo)
        self.json(repo / "worklog-panel/.codex-plugin/plugin.json", {"name": "worklog-codex", "version": "9.0.0"})

        def registry():
            versions = ("0.2.3", "0.3.0", "0.2.4", "0.2.5-rc.1")
            return {"name": DSH, "dist-tags": {"latest": "0.3.0"}, "versions": {
                item: {"name": DSH if item != "0.2.4" else "unrelated",
                       "version": item, "dist": {"tarball": f"{NPM}/{DSH}/-/{DSH}-{item}.tgz"}}
                for item in versions
            }}

        releases = [
            release("gui-codex-v9.9.9", "worklog-codex-gui-v9.9.9-full.zip"),
            release("dsh-v9.9.9", "worklog-dsh-9.9.9.tgz"),
            release("v0.7.1", "worklog-skill-v0.7.1.zip"),
            release("v0.8.0", "worklog-skill-v0.8.0.zip"),
            release("v0.9.0", "worklog-skill-v0.9.0.zip", prerelease=True),
            release("v1.0.0", "worklog-skill-v1.0.0.zip", draft=True),
            release("v2.0.0", "unrelated.zip"),
            release("v3.0.0", "worklog-skill-v3.0.0.zip", assets=[
                {"name": "worklog-skill-v3.0.0.zip", "browser_download_url": "https://example.test/archive"},
            ]),
        ]
        results = query_updates(rows, git_reader=git, registry=registry, releases=lambda: iter(releases),
                                asset_reader=lambda _: skill_archive)
        self.assertEqual([result["status"] for result in results],
                         ["update_available", "update_available", "up_to_date", "update_available"])
        self.assertEqual(results[0]["target"], {"version": "gui-codex-v0.4.2", "revision": codex_commit,
                                                 "ref": "codex-marketplace"})
        self.assertEqual(results[1]["target"]["version"], "0.2.3")
        self.assertIsNone(results[2]["target"])
        self.assertEqual(results[3]["target"]["version"], "v0.8.0")
        self.assertEqual(git_calls, [(GITHUB, "codex-marketplace"), (GITHUB, "main")])
        self.assertEqual(json.loads(json.dumps(results)), results)
        self.git(repo, "checkout", "-qf", "main")
        self.json(repo / "gui/opencode/package.json", {"name": OPENCODE, "version": "0.2.2"})
        revision = self.commit(repo)
        updated, = query_updates([rows[2]], git_reader=git)
        self.assertEqual(updated["target"], {"version": "0.2.2", "revision": revision, "ref": "main"})

    def git(self, repository, *args):
        return subprocess.run(["git", "-C", str(repository), "-c", "user.name=workLog",
                               "-c", "user.email=worklog@example.invalid", *args], check=True,
                              capture_output=True, text=True, timeout=10).stdout.strip()

    def commit(self, repository):
        self.git(repository, "add", ".")
        self.git(repository, "commit", "-qm", "workLog fixture")
        return self.git(repository, "rev-parse", "HEAD")

    def branch_snapshot(self, branch, paths):
        return read_git_ref(self.root / "git", branch, paths)

    def test_git_reads_ignore_inherited_repository_and_config_overrides(self):
        manifest = "gui/opencode/package.json"
        good, wrong = self.root / "git", self.root / "other"
        for repo, value in ((good, "requested"), (wrong, "unrelated")):
            repo.mkdir()
            self.git(repo, "init", "-q", "-b", "main")
            self.json(repo / manifest, {"source": value})
            revision = self.commit(repo)
            if repo == good:
                expected = revision

        original_command = worklog_update_sources._git_command
        attempts = self.root / "fetch-attempts"

        def transport(repository, *args):
            command, env = original_command(repository, *args)
            self.assertNotIn("GIT_DIR", env)
            self.assertNotIn("GIT_CONFIG_COUNT", env)
            if "fetch" in command:
                self.assertEqual(command[-2:], [GITHUB, "refs/heads/main"])
                command = [*command[:5], "-c", "protocol.file.allow=always", *command[5:-2],
                           good.as_uri(), command[-1]]
                command = [sys.executable, "-c", """
import os
from pathlib import Path
import sys
from time import sleep

attempts = Path(sys.argv[1])
first = not attempts.exists()
with attempts.open('a') as log:
    log.write(os.getcwd() + '\\n')
if first:
    Path('shallow.lock').touch()
    sleep(10)
assert not Path('shallow.lock').exists()
os.execvp(sys.argv[2], sys.argv[2:])
""", str(attempts), *command]
            return command, env

        overrides = {"GIT_DIR": str(wrong / ".git"), "GIT_WORK_TREE": str(wrong),
                     "GIT_COMMON_DIR": str(wrong / ".git"), "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": "protocol.https.allow", "GIT_CONFIG_VALUE_0": "never"}
        with patch.dict(os.environ, overrides), patch.object(worklog_update_sources, "_git_command", transport), \
                patch.object(worklog_update_sources, "GIT_FETCH_TIMEOUT", 1):
            for source in (good, GITHUB):
                self.assertEqual(read_git_ref(source, "main", (manifest,)),
                                 (expected, {manifest: {"source": "requested"}}))
        directories = attempts.read_text().splitlines()
        self.assertEqual(len(directories), 2)
        self.assertNotEqual(*directories)
        self.assertFalse(any(Path(directory).exists() for directory in directories))
        self.assertFalse((wrong / ".git/FETCH_HEAD").exists())

    def test_git_download_failure_is_reported_once_per_branch(self):
        row = {"component": "codex", "installed_version": "gui-codex-v0.4.1",
               "channel": {"kind": "git", "source": GITHUB, "ref": "codex-marketplace"}}
        error = worklog_update_sources.GitFetchError("无法下载 Git 分支，已尝试 2 次。")
        with patch.object(worklog_update_sources, "read_git_ref", side_effect=error) as reader:
            results = query_updates([{**row, "installation_id": name} for name in ("first", "second", "third")])
        self.assertEqual([(result["status"], result["message"]) for result in results], [("failed", str(error))] * 3)
        reader.assert_called_once()

    def test_codex_native_cli_scope_and_registered_cache_fallback(self):
        plugin = self.codex_plugin()
        self.write(self.codex, self.codex.read_text() + f'[plugins."{CODEX}"]\nenabled = true\n')
        cache = self.home / ".codex/plugins/cache/worklog-codex/worklog-codex/0.4.1/.codex-plugin/plugin.json"
        self.json(cache, {"name": "worklog-codex", "version": "0.4.1"})
        cli = self.root / "bin/codex"
        self.json(self.codex.parent / "native-list.json", {"installed": [plugin]})
        self.write(cli, """#!/bin/sh
test "$*" = 'plugin list --json' && test "$PWD" = "$CODEX_HOME" || exit 8
test "$CODEX_HOME" = "$HOME/.codex" || exit 9
/bin/cat "$CODEX_HOME/native-list.json"
""")
        cli.chmod(0o755)
        env = {"PATH": str(cli.parent)}
        row, = self.discover(environ=env)
        self.assertEqual(row["channel"]["kind"], "git")
        self.json(self.codex.parent / "native-list.json", {"installed": []})
        self.assertEqual(self.discover(environ=env), [])
        (self.codex.parent / "native-list.json").unlink()
        fallback, = self.discover(environ=env)
        self.assertEqual(fallback["installation_id"], row["installation_id"])
        self.assertEqual(fallback["installed_version"], "gui-codex-v0.4.1")
        self.assertEqual(query_updates([fallback])[0]["status"], "manual")

    def test_discovery_requires_registrations_and_matching_installed_evidence(self):
        self.codex_plugin()
        self.json(self.home / ".codex/plugins/cache/worklog-codex/worklog-codex/0.4.1/.codex-plugin/plugin.json",
                  {"name": "worklog-codex", "version": "0.4.1"})
        self.json(self.dsh.parent / "node_modules/worklog-dsh/package.json", {"name": DSH, "version": "0.2.1"})
        self.opencode_lock()
        self.assertEqual(self.discover(codex_inventory=lambda _: []), [])
        self.json(self.dsh, {"dependencies": {DSH: "latest"}})
        self.write(self.dsh.parent / "node_modules/worklog-dsh/package.json", "{}")
        self.assertEqual(self.discover(codex_inventory=lambda _: []), [])

    def test_locked_local_and_unproven_registrations(self):
        codex = self.codex_plugin(ref="gui-codex-v0.4.1")
        self.dsh_profile("0.2.1", "0.2.1", resolved="https://proxy.example.test/artifact")
        tag = SELECTOR.replace("#main", "#gui-opencode-v0.2.1")
        sha = SELECTOR.replace("#main", f"#{OLD_COMMIT}")
        local = self.root / "unpacked"
        self.json(local / "package.json", {"name": OPENCODE, "version": "0.1.0"})
        self.json(self.opencode, {"plugin": [tag, [sha], {"package": str(local)}]})
        self.opencode_lock(tag)
        self.opencode_lock(sha, version="0.2.2")
        legacy_skill = self.home / ".codex/skills/worklog"
        self.write(legacy_skill / "scripts/worklog.py", "# Legacy CLI")
        self.json(legacy_skill / "scripts/release-version.json", {"version": "v0.7.1"})
        rows = self.discover(codex_inventory=lambda _: [codex])
        results = query_updates(rows, releases=lambda: self.fail("unexpected release query"),
                                git_reader=lambda *_: self.fail("unexpected Git query"),
                                registry=lambda: self.fail("unexpected registry query"))
        self.assertEqual([(row["component"], row["status"]) for row in results], [
            ("codex", "locked"), ("dsh", "locked"), ("opencode", "manual"),
            ("opencode", "locked"), ("opencode", "locked"), ("cli", "manual"),
        ])
        self.assertIsNone(results[2]["target"])
        self.assertEqual(results[2]["installed_version"], "0.1.0")

    def test_native_selector_disambiguates_multiple_opencode_locks(self):
        cache = self.root / "cache"
        self.json(self.opencode, {"plugins": [SELECTOR]})
        self.opencode_lock(cache=cache)
        selected = self.opencode_lock(commit="2" * 40, version="0.2.2", cache=cache)
        self.opencode_lock(commit="3" * 40, version="0.2.3", cache=cache, origin="git+https://evil.example/worklog")
        ambiguous, = self.discover(environ={"XDG_CACHE_HOME": str(cache)}, opencode_inventory=lambda _: "")
        wrong_selector, = self.discover(environ={"XDG_CACHE_HOME": str(cache)},
                                        opencode_inventory=lambda _: f"{OPENCODE} 2222222 {ALIAS}")
        row, = self.discover(environ={"XDG_CACHE_HOME": str(cache)},
                             opencode_inventory=lambda _: f"ID VERSION SOURCE\n{OPENCODE} 2222222 {SELECTOR}")
        self.assertIsNone(ambiguous["installed_version"])
        self.assertIsNone(wrong_selector["installed_version"])
        self.assertEqual(row["installed_version"], "0.2.2")
        self.assertEqual(row["installed_revision"], "2" * 40)
        self.assertEqual(row["evidence"]["lock_paths"], [str(selected)])
        self.assertEqual(row["installation_id"], ambiguous["installation_id"])
        self.assertNotEqual(row["fingerprint"], ambiguous["fingerprint"])
        result, = query_updates([ambiguous], git_reader=lambda *_: self.fail("unverified current package"))
        self.assertEqual(result["status"], "manual")

    def test_known_git_refs_are_canonical_and_both_plugin_keys_are_checked(self):
        codex = self.codex_plugin(ref="refs/heads/codex-marketplace")
        alias = ALIAS.replace("#main", "#refs/heads/main")
        self.json(self.opencode, {"plugins": [SELECTOR, alias],
                                  "plugin": [SELECTOR.replace("#main", "#refs/tags/fixed")]})
        self.opencode_lock(alias)
        codex_row, fixed_row, open_row = self.discover(codex_inventory=lambda _: [codex])
        self.assertEqual(codex_row["channel"]["ref"], "codex-marketplace")
        self.assertEqual(fixed_row["channel"]["ref"], "refs/tags/fixed")
        self.assertIsNone(fixed_row["installed_revision"])
        self.assertEqual(open_row["channel"]["ref"], "main")
        self.assertEqual(open_row["installed_revision"], OLD_COMMIT)
        self.codex_plugin(ref="refs/heads/unsupported")
        self.json(self.opencode, {"plugins": [SELECTOR.replace("#main", "#unsupported")]})
        rows = self.discover(codex_inventory=lambda _: [codex])
        self.assertEqual([row["status"] for row in query_updates(rows)], ["manual", "manual"])

    def test_opencode_real_cache_and_scoped_revisions_with_ssh_alias(self):
        ssh = SELECTOR.replace("github:floohubAI/worklog", "git+ssh://git@github.com/floohubAI/worklog.git")
        alternate = self.root / "alternate.json"
        self.json(self.opencode, {"plugins": [SELECTOR]})
        self.json(alternate, {"plugins": [ssh]})
        removed = self.opencode_lock(installed=False)
        row, = self.discover()
        self.assertFalse(row["evidence"]["installed"])
        self.assertIsNone(row["installed_version"])
        self.assertNotIn(str(removed), row["evidence"]["lock_paths"])
        self.opencode_lock()
        self.opencode_lock(ssh, commit="2" * 40, version="0.2.2")
        cli = self.root / "bin/opencode"
        self.write(cli, f"""#!/bin/sh
test "$*" = 'plugin list' || exit 1
case "$OPENCODE_CONFIG" in
  */alternate.json) /bin/echo '{OPENCODE} 2222222 {ssh}' ;;
  *) /bin/echo '{OPENCODE} 1111111 {SELECTOR}' ;;
esac
""")
        cli.chmod(0o755)
        with patch.object(worklog_update_sources, "OPENCODE_CLI", str(cli)):
            rows = self.discover(config_paths={"opencode": [alternate]})
        self.assertEqual(len({item["installation_id"] for item in rows}), 2)
        self.assertEqual({item["installed_revision"] for item in rows}, {OLD_COMMIT, "2" * 40})
        self.assertEqual({tuple(item["evidence"]["config_paths"]) for item in rows},
                         {(str(self.opencode),), (str(alternate),)})
        self.assertTrue(all(item["evidence"]["installed"] for item in rows))

    def test_opencode_explicit_local_git_pins_and_prerelease_tags_are_locked(self):
        repo = self.root / "checkout"
        self.json(repo / "gui/opencode/package.json", {"name": OPENCODE, "version": "0.2.1"})
        local = f"git+{repo.as_uri()}"
        sha = f"{local}#{OLD_COMMIT}::path:gui/opencode"
        tag = f"{local}#refs/tags/stable-point::path:gui/opencode"
        public = SELECTOR.replace("#main", "#gui-opencode-v0.2.1-rc.1")
        self.json(self.opencode, {"plugins": [sha, tag, public]})
        self.opencode_lock(sha, origin=local)
        self.opencode_lock(tag, commit="2" * 40, origin=local)
        results = query_updates(self.discover())
        self.assertEqual([row["status"] for row in results], ["locked"] * 3)
        self.assertEqual([row["evidence"]["installed"] for row in results], [True, True, False])

    def test_official_dsh_releases_require_current_attachment_and_share_release_loading(self):
        installed = release("dsh-v0.2.1", "worklog-dsh-0.2.1.tgz")
        url = installed["assets"][0]["browser_download_url"]
        self.dsh_profile(url, "0.2.1", resolved=url)
        self.dsh_profile("https://mirror.example/worklog-dsh-0.2.1.tgz", "0.2.1",
                         profile=self.root / "unknown/package.json")
        local = self.root / "local/package.json"
        self.dsh_profile("./worklog-dsh-0.2.1.tgz", "0.2.1", profile=local)
        package = local.parent / "node_modules/worklog-dsh"
        self.write(package / "host.mjs", "// Installed plugin")
        stream = BytesIO()
        with open_tar(fileobj=stream, mode="w:gz") as archive:
            for name in ("package.json", "host.mjs"):
                data = (package / name).read_bytes()
                member = TarInfo(f"package/{name}")
                member.size = len(data)
                archive.addfile(member, BytesIO(data))
        payload = stream.getvalue()
        (local.parent / "worklog-dsh-0.2.1.tgz").write_bytes(payload)
        self.install_skill()
        rows = self.discover(config_paths={"dsh": [self.root / "unknown/package.json", local]})
        calls = []
        upcoming = release("dsh-v0.2.2", "worklog-dsh-0.2.2.tgz")
        incomplete = release("dsh-v0.9.0", "SHA256SUMS")

        def releases():
            calls.append(True)
            return [installed, upcoming, incomplete]

        results = query_updates(rows, releases=releases, registry=lambda: self.fail("unexpected npm query"))
        self.assertEqual(len(calls), 1)
        self.assertEqual([row["status"] for row in results], ["update_available", "manual", "manual", "manual"])
        self.assertEqual(results[0]["target"]["version"], "0.2.2")
        checksum = release("dsh-v0.2.1", "SHA256SUMS")["assets"][0]
        installed["assets"].append(checksum)

        def checksums(url):
            self.assertEqual(url, checksum["browser_download_url"])
            return f"{sha256(payload).hexdigest()}  worklog-dsh-0.2.1.tgz\n".encode()

        results = query_updates(rows, releases=releases, asset_reader=checksums)
        self.assertEqual(results[2]["status"], "update_available")
        installed["assets"][0]["digest"] = f"sha256:{sha256(payload).hexdigest()}"
        results = query_updates(rows, releases=releases)
        self.assertEqual(results[2]["status"], "update_available")
        self.write(package / "host.mjs", "// Replaced plugin")
        changed = self.discover(config_paths={"dsh": [local]})[1]
        self.assertNotEqual(changed["fingerprint"], rows[2]["fingerprint"])
        result, = query_updates([changed], releases=releases)
        self.assertEqual(result["status"], "manual")
        self.assertEqual(result["channel"], {"kind": "unknown"})
        self.assertEqual(result["fingerprint"], changed["fingerprint"])
        results = query_updates(rows, releases=lambda: [upcoming])
        self.assertEqual(results[0]["status"], "manual")

    def test_legacy_codex_requires_matching_official_archive_id(self):
        version = "gui-codex-v0.4.1"
        catalog_root = self.home / ".codex/worklog/codex"
        files = {".codex-plugin/plugin.json": '{"name":"worklog-codex","version":"0.4.1"}',
                 "server.py": "# Official server"}
        index = json.dumps({f"worklog-panel/{name}": sha256(data.encode()).hexdigest()
                            for name, data in files.items()}).encode()
        archive_id = sha256(index).hexdigest()[:16]
        self.write(self.codex, "[marketplaces.worklog-codex-local]\n")
        installed = catalog_root / f"releases/{version}-{archive_id}-01234567/worklog-panel"
        cache = self.home / ".codex/plugins/cache/worklog-codex-local/worklog-codex/0.4.1"
        for directory in (installed, cache):
            for name, content in files.items():
                self.write(directory / name, content)
            self.write(directory / ".mcp.json", '{"generated": true}')
        legacy = {"pluginId": CODEX_LOCAL, "version": "0.4.1",
                  "source": {"path": str(installed)},
                  "marketplaceSource": {"sourceType": "local", "source": str(catalog_root)}}
        old = release(version, "worklog-codex-gui-v0.4.1-full.zip")
        new = release("gui-codex-v0.4.2", "worklog-codex-gui-v0.4.2-full.zip")
        row, = self.discover(codex_inventory=lambda _: [legacy])
        result, = query_updates([row], releases=lambda: [old, new],
                                asset_reader=lambda _: zip_bytes({"worklog-codex-gui-v0.4.1/sha256.json": index}))
        self.assertEqual(result["target"]["version"], "gui-codex-v0.4.2")
        self.write(cache / "server.py", "# Replaced server")
        changed, = self.discover(codex_inventory=lambda _: [legacy])
        self.assertNotEqual(row["fingerprint"], changed["fingerprint"])
        result, = query_updates([changed], releases=lambda: [old, new],
                                asset_reader=lambda _: zip_bytes({"worklog-codex-gui-v0.4.1/sha256.json": index}))
        self.assertEqual(result["channel"], {"kind": "unknown"})
        result, = query_updates([row], releases=lambda: [old, new],
                                asset_reader=lambda _: zip_bytes({"worklog-codex-gui-v0.4.1/sha256.json": b"other"}))
        self.assertEqual(result["status"], "manual")
        legacy["marketplaceSource"]["source"] = str(self.root / "handmade")
        row, = self.discover(codex_inventory=lambda _: [legacy])
        result, = query_updates([row], releases=lambda: self.fail("unexpected GitHub query"))
        self.assertEqual(result["status"], "manual")

    def test_same_version_modified_skill_and_channel_changes_invalidate_fingerprint(self):
        codex = self.codex_plugin()
        archive = self.install_skill()
        previous, before = self.discover(codex_inventory=lambda _: [codex])
        self.write(self.skill / "scripts/worklog.py", "# Different build")
        self.codex_plugin(ref="gui-codex-v0.4.1")
        pinned, after = self.discover(codex_inventory=lambda _: [codex])
        self.assertEqual(pinned["installation_id"], previous["installation_id"])
        self.assertNotEqual(pinned["fingerprint"], previous["fingerprint"])
        self.assertEqual(after["installation_id"], before["installation_id"])
        self.assertNotEqual(after["fingerprint"], before["fingerprint"])
        results = query_updates([before, after], releases=lambda: [
            release("v0.7.1", "worklog-skill-v0.7.1.zip"),
            release("v0.8.0", "worklog-skill-v0.8.0.zip"),
        ], asset_reader=lambda _: archive)
        self.assertEqual([result["status"] for result in results], ["manual", "manual"])

    def test_skill_detects_extra_runtime_and_archive_decode_errors_per_row(self):
        skill_archive = self.install_skill()
        self.write(self.skill / "scripts/__pycache__/ignored.pyc", "generated bytecode")
        row, = self.discover()
        releases = lambda: [release("v0.7.1", "worklog-skill-v0.7.1.zip"),
                            release("v0.8.0", "worklog-skill-v0.8.0.zip")]
        self.assertEqual(query_updates([row], releases=releases, asset_reader=lambda _: skill_archive)[0]["status"],
                         "update_available")
        for offset, value in ((8, 99), (6, 1)):
            damaged = bytearray(skill_archive)
            directory = damaged.index(b"PK\x01\x02")
            damaged[offset] = value
            damaged[directory + offset + 2] = value
            result, = query_updates([row], releases=releases, asset_reader=lambda _: bytes(damaged))
            self.assertEqual(result["status"], "failed")
        self.write(self.skill / "scripts/shadow.py", "# Extra runtime")
        changed, = self.discover()
        result, = query_updates([changed], releases=releases, asset_reader=lambda _: skill_archive)
        self.assertEqual(result["status"], "manual")
        self.assertEqual(result["channel"], {"kind": "unknown"})
        self.assertNotEqual(changed["fingerprint"], row["fingerprint"])

    def test_transport_and_git_parse_failures_do_not_hide_other_channels(self):
        codex = self.codex_plugin()
        installed = release("dsh-v0.2.1", "worklog-dsh-0.2.1.tgz")
        url = installed["assets"][0]["browser_download_url"]
        self.dsh_profile(url, "0.2.1", resolved=url)
        self.install_skill()
        local = self.root / "registry/package.json"
        self.dsh_profile("latest", "0.2.1", profile=local)
        rows = self.discover(codex_inventory=lambda _: [codex], config_paths={"dsh": [local]},
                             dsh_inventory=lambda path: {
                                 "version": "0.2.1", "resolved": url if path == self.dsh else f"{NPM}/{DSH}/-/{DSH}-0.2.1.tgz",
                             })
        attempts = []

        def unavailable():
            attempts.append(True)
            raise URLError("unavailable")

        results = query_updates(rows, git_reader=lambda *_: (OLD_COMMIT, {}), releases=unavailable,
                                registry=lambda: {"name": DSH, "versions": {}, "dist-tags": {}})
        self.assertEqual([row["status"] for row in results], ["failed", "failed", "up_to_date", "failed"])
        self.assertEqual(len(attempts), 1)
        self.assertTrue(all(result["target"] is None for result in results))

    def test_private_registry_and_stale_npm_lock_stay_manual(self):
        private = self.dsh_profile("latest", "0.2.1", resolved="https://private.example/worklog-dsh/-/worklog-dsh-0.2.1.tgz")
        stale = self.dsh_profile("latest", "0.2.1", profile=self.root / "stale/package.json",
                                 resolved=f"{NPM}/{DSH}/-/{DSH}-0.2.1.tgz", root_selector="old")
        rows = self.discover(config_paths={"dsh": [private, stale]}, dsh_inventory=lambda _: {})
        results = query_updates(rows, registry=lambda: self.fail("unexpected npm query"))
        self.assertEqual([row["status"] for row in results], ["manual", "manual"])

    def test_dsh_release_requires_installed_resolution_and_pnpm_takes_precedence(self):
        version = "0.2.1"
        release_url = f"{RELEASES_PAGE}/download/dsh-v{version}/{DSH}-{version}.tgz"
        mirror = f"https://mirror.example/{DSH}-{version}.tgz"
        self.dsh_profile(release_url, version)
        self.assertEqual(self.discover()[0]["channel"], {"kind": "unknown"})
        self.dsh_profile(release_url, version, resolved=mirror)
        self.assertEqual(self.discover()[0]["channel"], {"kind": "unknown"})
        self.dsh_profile(release_url, version, resolved=release_url)
        self.assertEqual(self.discover()[0]["channel"]["kind"], "release")
        hidden_pnpm = self.dsh.parent / "node_modules/.pnpm/lock.yaml"
        pm_lock = """importers:
  .:
    dependencies:
      worklog-dsh:
        specifier: {}
        version: {}
"""
        self.write(hidden_pnpm, pm_lock.format(release_url, mirror))
        self.write(self.dsh.parent / "pnpm-lock.yaml", pm_lock.format(release_url, release_url))
        self.write(self.home / ".npmrc", "//registry.npmjs.org/:_authToken=fake-test-value\n")
        cli = self.root / "bin/dsh"
        self.write(cli, f"""#!/bin/sh
test "$*" = 'plugin --profile desktop list --json' || exit 1
test ! -f "$HOME/.npmrc" || exit 2
cd "$HOME/profiles/desktop" || exit 3
profile=$(/bin/pwd -P)
if /usr/bin/grep -q mirror.example ./pnpm-lock.yaml; then
    resolved='{mirror}'
else
    resolved='{release_url}'
fi
/usr/bin/printf '[{{"path":"%s","dependencies":{{"{DSH}":{{"version":"{version}","resolved":"%s"}}}}}}]\n' "$profile" "$resolved"
""")
        cli.chmod(0o755)
        with patch.object(worklog_update_sources, "DSH_CLI", str(cli)):
            self.assertEqual(self.discover()[0]["channel"], {"kind": "unknown"})
            self.write(hidden_pnpm, pm_lock.format(release_url, release_url))
            self.assertEqual(self.discover()[0]["channel"]["kind"], "release")
            self.write(hidden_pnpm, pm_lock.format("latest", release_url))
            self.assertEqual(self.discover()[0]["channel"], {"kind": "unknown"})

    def test_dsh_requires_effective_json_lock_and_honors_public_latest_tag(self):
        version = "0.2.1"
        resolved = f"{NPM}/{DSH}/-/{DSH}-{version}.tgz"
        self.dsh_profile("latest", version)
        record = {"name": DSH, "version": version, "resolved": resolved}
        self.json(self.dsh.parent / "package-lock.json", {"lockfileVersion": 1, "dependencies": {DSH: record}})
        self.json(self.dsh.parent / "node_modules/.package-lock.json", {"packages": {f"node_modules/{DSH}": record}})
        self.assertEqual(self.discover()[0]["channel"], {"kind": "unknown"})
        self.dsh_profile("latest", version, resolved=resolved)
        row, = self.discover()
        metadata = {"name": DSH, "dist-tags": {"latest": "0.2.2"}, "versions": {
            value: {"name": DSH, "version": value, "dist": {"tarball": f"{NPM}/{DSH}/-/{DSH}-{value}.tgz"}}
            for value in ("0.2.2", "9.0.0")
        }}
        result, = query_updates([row], registry=lambda: metadata)
        self.assertEqual(result["target"]["version"], "0.2.2")
        self.dsh_profile("^" + "9" * 5000, version, resolved=resolved)
        self.assertEqual(self.discover()[0]["channel"], {"kind": "unknown"})

    def test_codex_marketplace_ref_on_python_39_fallback(self):
        codex = self.codex_plugin()
        self.write(self.codex, """[marketplaces."worklog-codex"] # native table
ref = 'codex-marketplace' # active ref
[marketplaces.other]
ref = "main"
""")
        with patch.dict("sys.modules", {"tomllib": None}):
            row, = self.discover(codex_inventory=lambda _: [codex])
        self.assertEqual(row["channel"], {"kind": "git", "source": GITHUB, "ref": "codex-marketplace"})

    def test_explicit_home_ignores_inherited_profile_overrides(self):
        codex = self.codex_plugin()
        with patch.dict("os.environ", {"CODEX_HOME": str(self.root / "foreign")}):
            row, = self.discover(codex_inventory=lambda _: [codex])
        self.assertEqual(row["evidence"]["config_paths"], [str(self.codex)])


if __name__ == "__main__":
    unittest.main()
