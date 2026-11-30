import json
from hashlib import sha256
import os
from pathlib import Path
from select import select
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from uuid import uuid4
from zipfile import ZipFile

from build_local import build_full_package, build_marketplace, build_package
from install import InstallError, find_codex
from marketplace import LEGACY, PLUGIN, SOURCE, SOURCE_REF


class NativeMarketplaceTests(unittest.TestCase):
    def setUp(self):
        try:
            self.codex = find_codex(None)
        except InstallError:
            self.skipTest("本机未找到 Codex CLI。")
        temporary = TemporaryDirectory(prefix="worklog-native-marketplace-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.profile = self.root / "codex"
        self.profile.mkdir()
        self.skill = self.root / ".agents/skills/worklog"
        self.env = {**os.environ, "HOME": str(self.root), "CODEX_HOME": str(self.profile)}
        self.installer = Path(__file__).with_name("marketplace.py")
        if sys.platform == "darwin":
            suffix = sha256(os.fsencode(self.root)).hexdigest()[:16]
            self.addCleanup(subprocess.run, ["/bin/launchctl", "bootout",
                            f"gui/{os.getuid()}/ai.floohub.worklog.weekly.isolated.{suffix}"],
                            capture_output=True, timeout=10)

    def run_checked(self, args, *, cwd=None, payload=None):
        result = subprocess.run(args, cwd=cwd or self.root, env=self.env, input=payload,
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def native(self, *args):
        return self.run_checked([self.codex, "plugin", *args])

    def install(self, action, *args):
        return json.loads(self.run_checked([sys.executable, "-B", str(self.installer),
                                            action, "--codex", self.codex, *args]))

    def stage(self, directory, plugin_version, cli_version="v0.6.1"):
        return build_marketplace(self.root / directory, candidate_version=plugin_version,
                                 candidate_cli_version=cli_version)

    def git(self, repository, *args):
        return self.run_checked(["git", "-c", "user.name=workLog",
                                 "-c", "user.email=worklog@example.invalid", *args], cwd=repository)

    def task(self, project):
        project.mkdir()
        command = [sys.executable, "-B", str(self.skill / "scripts/worklog.py"), "--project", str(project)]
        json.loads(self.run_checked([*command, "init"], payload=json.dumps({"name": "隔离仓库渠道项目"})))
        identity = json.loads(self.run_checked([*command, "identity"]))
        request = {key: identity[key] for key in ("project_id", "data_generation")}
        request.update(operation_id="local-marketplace-task", title="从 Marketplace 读回")
        self.run_checked([*command, "task-create"], payload=json.dumps(request))

    def local_mcp(self, plugin, project, *requests):
        mcp = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))
        launch = mcp["mcpServers"]["worklog-codex-panel"]
        self.assertNotIn("cwd", launch)
        payload = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **request}) + "\n"
                          for i, request in enumerate(requests, 1))
        output = self.run_checked([launch["command"], *launch["args"]], cwd=project, payload=payload)
        return [json.loads(line) for line in output.splitlines()]

    def host_read_and_write(self, project, version):
        """Use the real host for both MCP entries, Skill discovery, and a scoped write."""
        with subprocess.Popen([self.codex, "app-server", "--listen", "stdio://"],
                              cwd=project, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
            pending = b""

            def request(method, params, identifier=None):
                nonlocal pending
                message = {"method": method, "params": params}
                if identifier is not None:
                    message["id"] = identifier
                server.stdin.write(json.dumps(message).encode() + b"\n")
                server.stdin.flush()
                if identifier is None:
                    return
                deadline = monotonic() + 12
                while monotonic() < deadline:
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        response = json.loads(line)
                        if response.get("id") == identifier:
                            self.assertIn("result", response, response)
                            return response["result"]
                    if not select([server.stdout], [], [], max(0, deadline - monotonic()))[0]:
                        break
                    chunk = os.read(server.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    pending += chunk
                self.fail(f"等待 Codex App Server {method} 超时。")

            try:
                request("initialize", {"clientInfo": {"name": "worklog-marketplace-test", "version": "1"}}, 1)
                request("initialized", {})
                thread = request("thread/start", {"cwd": str(project), "sandbox": "read-only"}, 2)["thread"]["id"]
                skills = request("skills/list", {"cwds": [str(project)], "forceReload": True}, 5)["data"]
                worklog = [item for group in skills for item in group["skills"] if item["name"] == "worklog"]
                self.assertEqual([item["path"] for item in worklog if item["enabled"]],
                                 [str(self.skill / "SKILL.md")])
                inventory = request("mcpServerStatus/list", {"threadId": thread}, 3)["data"]
                mcp = next(item for item in inventory if item.get("pluginId") == PLUGIN)
                self.assertIn("open_worklog_dashboard", mcp["tools"], mcp)
                self.assertEqual(mcp["serverInfo"]["version"], version)

                def call(tool, identifier, arguments=None):
                    return request("mcpServer/tool/call", {"threadId": thread, "server": mcp["name"],
                                   "tool": tool, "arguments": arguments or {}}, identifier)["structuredContent"]

                sidebar = call("open_worklog_codex_panel", 4)
                dashboard = call("open_worklog_dashboard", 6)
                group, = dashboard["projects"]
                task, = sidebar["tasks"]
                self.assertEqual(group["tasks"][0]["id"], task["id"])
                arguments = {"command": "task-set-priority", "request": {
                    "operation_id": str(uuid4()), "project_id": group["id"], "data_generation": group["generation"],
                    "task_id": task["id"], "expected_revision": task["revision"], "priority": "p1",
                }}
                saved = call("mutate_worklog_task", 7, arguments)
                self.assertEqual(saved["task"]["revision"], task["revision"] + 1)
                refreshed = call("open_worklog_dashboard", 8)
                self.assertEqual(refreshed["projects"][0]["tasks"][0]["priority"], "p1")
                return sidebar
            finally:
                server.stdin.close()
                try:
                    server.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    server.kill()

    def test_git_marketplace_bootstraps_fresh_skill_and_preserves_newer_skill_on_upgrade(self):
        repository = self.stage("first", "0.3.155", "v0.6.3")
        self.git(repository, "init", "-q", "-b", SOURCE_REF)
        self.git(repository, "add", "--all")
        self.git(repository, "commit", "-qm", "First isolated candidate")
        git_config = self.root / "gitconfig"
        git_config.write_text(f'[url "{repository.as_uri()}"]\n\tinsteadOf = {SOURCE}\n', encoding="utf-8")
        self.env.update(GIT_CONFIG_GLOBAL=str(git_config), GIT_ALLOW_PROTOCOL="file")
        self.native("marketplace", "add", SOURCE, "--ref", SOURCE_REF)
        first = json.loads(self.native("add", PLUGIN, "--json"))
        self.assertEqual(first["version"], "0.3.155")
        self.assertFalse(self.skill.exists())
        direct = Path(first["installedPath"])
        [resource] = self.local_mcp(direct, self.root, {
            "method": "resources/read", "params": {"uri": "ui://worklog-codex-panel/panel"},
        })
        self.assertIn('data-surface="project"', resource["result"]["contents"][0]["text"])
        manifest = self.skill / "scripts/release-version.json"
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["version"], "v0.6.3")
        updated_skill = build_package(self.root, candidate_version="v0.6.4")
        with ZipFile(updated_skill) as bundle:
            bundle.extractall(self.skill.parent)
        project = self.root / "project"
        self.task(project)

        second = self.stage("second", "0.3.156", "v0.6.3")
        shutil.copytree(second, repository, dirs_exist_ok=True)
        self.git(repository, "add", "--all")
        self.git(repository, "commit", "-qm", "Second isolated candidate")
        upgraded = self.install("upgrade")
        self.assertEqual((upgraded["state"], upgraded["version"], upgraded["skillVersion"]),
                         ("upgraded", "0.3.156", "v0.6.4"))
        self.assertEqual(upgraded["profile"], str(self.profile))
        self.assertFalse(direct.exists())
        plugin = Path(upgraded["installedPath"])
        [sidebar, dashboard, resource] = self.local_mcp(
            plugin, project,
            {"method": "tools/call", "params": {"name": "open_worklog_codex_panel",
                                               "_meta": {"threadId": "isolated-thread"}, "arguments": {}}},
            {"method": "tools/call", "params": {"name": "open_worklog_dashboard", "arguments": {}}},
            {"method": "resources/read", "params": {"uri": "ui://worklog-codex-panel/dashboard"}},
        )
        self.assertEqual(sidebar["result"]["structuredContent"]["tasks"][0]["title"], "从 Marketplace 读回")
        groups = dashboard["result"]["structuredContent"]["projects"]
        self.assertEqual(groups[0]["tasks"][0]["title"], "从 Marketplace 读回")
        self.assertIn('data-surface="dashboard"', resource["result"]["contents"][0]["text"])
        self.assertEqual(self.host_read_and_write(project, "0.3.156")["tasks"][0]["title"], "从 Marketplace 读回")
        command = [sys.executable, "-B", str(self.skill / "scripts/worklog.py"), "--project", str(project)]
        context = json.loads(self.run_checked([*command, "context", "--task", "T001"]))
        self.assertEqual(context["result"]["task"]["priority"], "p1")
        self.assertEqual(self.install("install")["state"], "reused")
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["version"], "v0.6.4")
        self.native("remove", PLUGIN)
        self.assertTrue((project / ".worklog/worklog.sqlite3").is_file())
        self.assertTrue(manifest.is_file())

    def test_migration_keeps_public_skill_and_only_one_installed_plugin(self):
        archive = build_full_package(self.root, candidate_version="0.3.89", candidate_cli_version="v0.6.2")
        with ZipFile(archive) as bundle:
            bundle.extractall(self.root)
        old = self.root / archive.name.removesuffix("-full.zip")
        self.run_checked([sys.executable, "-B", str(old / "install.py"), "--codex", self.codex])
        legacy = self.profile / "skills/worklog"
        shutil.copytree(self.skill, legacy)
        catalog = self.stage("new", "0.3.90")
        requested = self.install("install", "--source", str(catalog), "--migrate")
        self.assertEqual(requested["skillVersion"], "v0.6.2")
        self.assertFalse(legacy.exists())
        self.assertTrue((Path(requested["legacySkillBackup"]) / "SKILL.md").is_file())
        plugins = {item["pluginId"] for item in json.loads(self.native("list", "--json"))["installed"]}
        self.assertIn(PLUGIN, plugins)
        self.assertNotIn(LEGACY, plugins)


if __name__ == "__main__":
    unittest.main()
