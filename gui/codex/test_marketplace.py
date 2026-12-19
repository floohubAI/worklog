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
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "OPENCODE_SESSION_ID", "DSH_SESSION_ID",
                                   "CODEX_API_KEY", "OPENAI_API_KEY", "CHATGPT_ACCESS_TOKEN", "OPENAI_ACCESS_TOKEN")}
        self.env.update(HOME=str(self.root), CODEX_HOME=str(self.profile))
        self.installer = Path(__file__).with_name("marketplace.py")
        if sys.platform == "darwin":
            suffix = sha256(os.fsencode(self.root)).hexdigest()[:16]
            self.addCleanup(subprocess.run, ["/bin/launchctl", "bootout",
                            f"gui/{os.getuid()}/ai.floohub.worklog.weekly.isolated.{suffix}"],
                            capture_output=True, timeout=10)

    def run_checked(self, args, *, cwd=None, payload=None):
        result = subprocess.run(args, cwd=cwd or self.root, env=self.env, input=payload,
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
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
        guards = {key: identity[key] for key in ("project_id", "data_generation")}
        request = {**guards, "operation_id": "local-marketplace-task", "title": "从 Marketplace 读回"}
        task = json.loads(self.run_checked([*command, "task-create"], payload=json.dumps(request)))["result"]["task"]
        missing = project / "已移动 原始资料.txt"
        self.run_checked([*command, "record"], payload=json.dumps({
            **guards, "operation_id": "local-marketplace-material", "scope": "TASK", "task_id": task["task_id"],
            "expected_revision": task["revision"], "expected_context_position": 0, "client": "fixture",
            "session_id": "codex-marketplace", "records": [{"kind": "PROGRESS", "summary": "合成资料",
                "body_md": f"🧪 `{missing}`", "details": {"processed_scope": ["fixture"], "impacts": []}}],
        }))
        # Seed a real structured current definition before any host calls.
        self.run_checked([sys.executable, "-B", "-c", """
from contextlib import closing
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from worklog_context import add_record
from worklog_store import connect, project_db, task_row, timestamp

database = project_db(Path.cwd())
with closing(connect(database, "rw")) as db, db:
    db.execute("BEGIN IMMEDIATE")
    task = task_row(db, sys.argv[2])
    add_record(db, "TASK", task, (None, None, None), {"kind": "GOAL",
        "details": {"objective": "现行侧栏定义", "scope": ["读取当前原文"]}}, [], timestamp(), structured_goal=True)
""", str(self.skill / "scripts"), task["task_id"]], cwd=project)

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
                hook_groups = request("hooks/list", {"threadId": thread}, 49)["data"]
                worklog_hooks = [hook for item in hook_groups for hook in item["hooks"] if hook.get("pluginId") == PLUGIN]
                self.assertEqual(worklog_hooks, [], hook_groups)
                skills = request("skills/list", {"cwds": [str(project)], "forceReload": True}, 5)["data"]
                worklog = [item for group in skills for item in group["skills"] if item["name"] == "worklog"]
                self.assertEqual([item["path"] for item in worklog if item["enabled"]],
                                 [str(self.skill / "SKILL.md")])
                inventory = request("mcpServerStatus/list", {"threadId": thread}, 3)["data"]
                mcp = next(item for item in inventory if item.get("pluginId") == PLUGIN)
                self.assertIn("open_worklog_dashboard", mcp["tools"], mcp)
                self.assertEqual(mcp["serverInfo"]["version"], version)
                for surface, name in (("project", "panel"), ("dashboard", "dashboard")):
                    result = request("mcpServer/resource/read", {"threadId": thread, "server": mcp["name"],
                                     "uri": "ui://worklog-codex-panel/" + name}, 50 if surface == "project" else 51)
                    self.assertIn(f'data-surface="{surface}"', result["contents"][0]["text"])

                def call(tool, identifier, arguments=None, *, current_thread=thread, frame=None):
                    scoped = {**(arguments or {}), **({"panelViewId": frame} if frame else {})}
                    return request("mcpServer/tool/call", {"threadId": current_thread, "server": mcp["name"],
                                   "tool": tool, "arguments": scoped}, identifier)["structuredContent"]

                side_frame, board_frame = str(uuid4()), str(uuid4())
                self.assertEqual(call("worklog_panel_open", 4, {"surface": "project"}, frame=side_frame)["state"], "ready")
                self.assertEqual(call("worklog_panel_open", 6, {"surface": "dashboard"}, frame=board_frame)["state"], "ready")
                sidebar = call("open_worklog_codex_panel", 7, frame=side_frame)
                if sidebar["state"] == "project_required":
                    picked = sidebar["projects"][0]["id"]
                    sidebar = call("worklog_panel_select", 8, {"projectId": picked}, frame=side_frame)
                dashboard = call("open_worklog_dashboard", 9, frame=board_frame)
                update_status = call("read_worklog_update_status", 30, frame=side_frame)
                self.assertEqual(update_status["state"], "ready")
                version_manifest = self.skill / "scripts/release-version.json"
                skill_version = json.loads(version_manifest.read_text(encoding="utf-8"))["version"]
                self.assertIn(skill_version, [item["installed_version"] for item in update_status["installations"]
                                              if item["component"] == "cli"])
                self.assertFalse(call("set_worklog_update_auto", 31, {"enabled": False}, frame=side_frame)["auto_enabled"])
                self.assertEqual(call("run_worklog_update_check", 32, {"trigger": "auto"}, frame=side_frame)["state"], "disabled")
                saved_settings = call("read_worklog_update_status", 33, frame=side_frame)
                self.assertFalse(saved_settings["auto_enabled"])
                self.assertTrue(call("set_worklog_update_auto", 34, {"enabled": True}, frame=side_frame)["auto_enabled"])
                group, = dashboard["projects"]
                task, = sidebar["tasks"]
                self.assertEqual(group["tasks"][0]["id"], task["id"])
                for identifier, target in ((10, {"taskId": task["id"]}),
                                           (20, {"taskId": task["id"], "projectId": group["id"]})):
                    scope = side_frame if identifier == 10 else board_frame
                    material, = call("read_worklog_task_sections", identifier, target, frame=scope)["materials"]
                    self.assertEqual(material["address"], str(project / "已移动 原始资料.txt"))
                    origin, = material["sources"]
                    action = {**target, **origin, "action": "open", "dataGeneration": group["generation"]}
                    missing = call("access_worklog_material", identifier + 1, action, frame=scope)
                    self.assertEqual(missing["state"], "unavailable")
                    self.assertEqual(missing["code"], "material_file_unavailable" if sys.platform == "darwin"
                                     else "material_unsupported_platform")
                    stale = call("access_worklog_material", identifier + 2, {**action, "dataGeneration": "stale"}, frame=scope)
                    self.assertEqual(stale["code"], "project_mismatch")
                view = self.root / ".local/share/worklog/panel-task-views" / sidebar["taskViewId"]
                original_binding = json.loads(view.read_text(encoding="utf-8"))
                self.assertEqual(original_binding["source"], ["codex", sidebar["taskViewId"]])
                self.assertEqual(request("thread/read", {"threadId": thread}, 40)["thread"]["cwd"], str(project))
                definition = call("read_worklog_task_sections", 41, {"taskId": task["id"]},
                                  frame=side_frame)["definition"]
                self.assertEqual(definition["fields"]["objective"], "现行侧栏定义")

                other_project = self.root / "另一个同名任务项目"
                self.task(other_project)
                other = request("thread/start", {"cwd": str(other_project), "sandbox": "read-only"}, 46)["thread"]
                other_frame = str(uuid4())
                self.assertEqual(call("worklog_panel_open", 47, {"surface": "project"},
                                      current_thread=other["id"], frame=other_frame)["state"], "ready")
                other_sidebar = call("open_worklog_codex_panel", 48, current_thread=other["id"], frame=other_frame)
                if other_sidebar["state"] == "project_required":
                    other_id, = [p["id"] for p in other_sidebar["projects"] if p["path"] == str(other_project)]
                    other_sidebar = call("worklog_panel_select", 53, {"projectId": other_id},
                                         current_thread=other["id"], frame=other_frame)
                self.assertEqual(other_sidebar["path"], str(other_project))
                self.assertNotEqual(other_sidebar["id"], sidebar["id"])
                self.assertEqual(other_sidebar["tasks"][0]["number"], task["number"])
                self.assertEqual(call("read_worklog_task_sections", 54, {"taskId": task["id"]},
                                      frame=side_frame)["definition"], definition)
                arguments = {"command": "task-set-priority", "taskViewId": sidebar["taskViewId"], "request": {
                    "operation_id": str(uuid4()), "task_id": task["id"], "expected_revision": task["revision"], "priority": "p1",
                }}
                self.assertEqual(call("worklog_panel_close", 55, frame=side_frame)["state"], "ready")
                self.assertEqual(call("mutate_worklog_task", 56, arguments, frame=side_frame)["code"], "stale_view")
                new_frame = str(uuid4())
                self.assertEqual(call("worklog_panel_open", 57, {"surface": "project"}, frame=new_frame)["state"], "ready")
                reopened = call("open_worklog_codex_panel", 58, frame=new_frame)
                if reopened["state"] == "project_required":
                    reopened = call("worklog_panel_select", 59, {"projectId": sidebar["id"]}, frame=new_frame)
                self.assertNotEqual(reopened["taskViewId"], sidebar["taskViewId"])
                arguments["taskViewId"] = reopened["taskViewId"]
                saved = call("mutate_worklog_task", 60, arguments, frame=new_frame)
                self.assertEqual(saved["task"]["revision"], task["revision"] + 1)
                refreshed = call("open_worklog_dashboard", 61, frame=board_frame)
                self.assertIn("p1", [item["priority"] for group in refreshed["projects"] for item in group["tasks"]])
                self.assertFalse((self.root / ".local/share/worklog/proposals").exists())
                return reopened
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
        side, board = str(uuid4()), str(uuid4())
        def app_call(name, frame, *, thread=None, **args):
            return {"method": "tools/call", "params": {"name": name,
                    "arguments": {"panelViewId": frame, **args},
                    **({"_meta": {"threadId": thread}} if thread else {})}}
        [_, sidebar, _, dashboard, resource] = self.local_mcp(
            plugin, project,
            app_call("worklog_panel_open", side, thread="isolated-thread", surface="project"),
            app_call("open_worklog_codex_panel", side, thread="isolated-thread"),
            app_call("worklog_panel_open", board, surface="dashboard"),
            app_call("open_worklog_dashboard", board),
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
