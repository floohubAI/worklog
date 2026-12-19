"""验证侧栏的项目隔离、只读详情与更新检查。"""

from argparse import Namespace
from contextlib import closing
import hashlib
from io import BytesIO
import json
import os
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

GUI = Path(__file__).resolve().parent
REPO = GUI.parent.parent
sys.path[:0] = [str(REPO), str(GUI / "worklog-panel"), str(GUI.parent / "shared"), str(REPO / "examples")]
from context_seed import seed as seed_context
from legacy_fixture import LEGACY_WRITES, seed_legacy_action
from worklog_context import record, record_get
from worklog_store import (
    WorklogError, connect, initialize, metadata, project_db, read_request, task_position, task_row,
)
from project_panel import PanelError, read_handoff, read_history, task_sections, view_project
from server import main, respond


def seed(directory, cli, alternate):
    run_cli = subprocess.run

    def run(args, **kwargs):
        command = args[-1]
        if command not in LEGACY_WRITES:
            return run_cli(args, **kwargs)
        request = json.loads(kwargs["input"])
        with closing(connect(project_db(directory), "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            result = seed_legacy_action(db, command, request)
        return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, "result": result}).encode(), b"")

    with patch("context_seed.subprocess.run", side_effect=run):
        return seed_context(directory, cli, alternate)


class ProjectPanelTests(unittest.TestCase):
    def setUp(self):
        batch = patch("server.require_runtime_batch")
        batch.start()
        self.addCleanup(batch.stop)
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = {key: value for key, value in os.environ.items()
                       if key not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL"}}
        environment["HOME"] = home.name
        isolated = patch.dict(os.environ, environment, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)

    def open_frame(self, panel, surface="project", thread="test-chat"):
        frame = str(uuid4())
        params = {"name": "worklog_panel_open", "arguments": {"panelViewId": frame, "surface": surface}}
        if thread is not None:
            params["_meta"] = {"threadId": thread}
        response = respond({"id": 0, "method": "tools/call", "params": params}, panel)
        self.assertEqual(response["result"]["structuredContent"]["state"], "ready")
        return frame

    def test_read_projects_and_isolate_handoffs(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            first, second, unrelated = (root / name for name in ("first", "second", "unrelated"))
            for path in (first, second, unrelated):
                path.mkdir()
            for path, name in ((first, "北辰合成项目"), (second, "南星合成项目")):
                initialize(project_db(path), {"name": name})
                seed(path, REPO / "worklog.py", alternate=path == second)
            before = hashlib.sha256(project_db(first).read_bytes()).digest()
            subdir = first / "child"
            subdir.mkdir()
            registry = root / "registry.json"
            with closing(connect(project_db(first), "ro")) as db:
                first_id = metadata(db)["project_id"]
            registry.write_text(json.dumps({"projects": [{"path": str(first), "project_id": first_id}]}))

            with patch("project_panel.registry_path", return_value=registry):
                first_view, first_key = view_project(subdir)
                second_view, second_key = view_project(second)
                first_task = first_view["tasks"][0]
                second_task = second_view["tasks"][0]
                self.assertEqual((first_task["number"], second_task["number"]), ("T001", "T001"))
                self.assertNotEqual(first_task["id"], second_task["id"])
                self.assertEqual(first_task["nextStep"], "复查包含零金额的样本。")
                self.assertEqual(first_task["status"], "BLOCKED")
                self.assertEqual(first_view["projectName"], "北辰合成项目")
                self.assertEqual(second_view["projectName"], "南星合成项目")
                self.assertNotIn("body", first_task["handoff"])
                args = (first_task["id"], first_task["handoff"]["id"])
                self.assertIn("请沿用原证据", read_handoff(first, *args, first_key)["body"])
                with self.assertRaises(PanelError):
                    read_handoff(second, *args, second_key)
                with self.assertRaises(PanelError):
                    read_handoff(first, *args, second_key)
                with self.assertRaises(PanelError):
                    read_history(second, second_task["id"], "entry", args[1], second_key)
                with self.assertRaises(PanelError):
                    task_sections(second, args[0], first_key)
                with self.assertRaises(PanelError):
                    view_project(unrelated)
                (unrelated / ".worklog").symlink_to(second / ".worklog")
                with self.assertRaises(PanelError):
                    view_project(unrelated)
                (subdir / ".git").write_text("gitdir: synthetic-only")
                with self.assertRaises(PanelError):
                    view_project(subdir)
                registry.write_text(json.dumps({"projects": [{"path": str(first), "project_id": "wrong"}]}))
                with self.assertRaisesRegex(WorklogError, "does not match"):
                    view_project(first)
            self.assertEqual(hashlib.sha256(project_db(first).read_bytes()).digest(), before)

    def test_entry_invocation_requires_an_app_view_before_project_read(self):
        with patch("server.call_view") as read:
            response = respond({"id": 1, "method": "tools/call", "params": {"name": "open_worklog_codex_panel"}}, {})
        self.assertEqual(response["result"]["structuredContent"]["state"], "opening")
        read.assert_not_called()

    def test_frame_is_preserved_across_chat_metadata_changes(self):
        panel = {}
        with patch("server.call_view", return_value={"structuredContent": {"state": "ready"}}) as read:
            frame = self.open_frame(panel, thread="a")
            params = {"name": "open_worklog_codex_panel", "arguments": {"panelViewId": frame}}
            for thread in ("a", "b"):
                response = respond({"id": 1, "method": "tools/call", "params": {
                    **params, "_meta": {"threadId": thread},
                }}, panel)
                self.assertEqual(response["result"]["structuredContent"]["state"], "ready")
            self.assertEqual(read.call_args_list[-2], read.call_args_list[-1])

    def test_progress_without_next_step_does_not_resurface_old_step(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            initialize(project_db(root), {"name": "北辰合成项目"})
            task_id = seed(root, REPO / "worklog.py", alternate=False)["task_id"]
            with patch("project_panel.registry_path", return_value=root / "test-registry.json"):
                before, _ = view_project(root)
                with closing(connect(project_db(root), "rw")) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    project = metadata(db)
                    task = task_row(db, task_id)
                    position = db.execute("SELECT MAX(position) FROM context_records WHERE task_id=?", (task_id,)).fetchone()[0]
                    record(db, project, {
                        **{key: project[key] for key in ("project_id", "data_generation")},
                        "operation_id": str(uuid4()), "task_id": task_id, "scope": "TASK",
                        "expected_revision": task["revision"], "expected_context_position": position,
                        "records": [{
                            "kind": "PROGRESS", "summary": "复查已完成", "body_md": "复查已完成。",
                            "details": {"processed_scope": ["复查"], "impacts": []},
                        }],
                    })
                after, _ = view_project(root)
            self.assertTrue(before["tasks"][0]["nextStep"])
            self.assertIsNone(after["tasks"][0]["nextStep"])
            self.assertEqual(after["tasks"][0]["handoff"], before["tasks"][0]["handoff"])

    def test_history_matches_cli_and_keeps_todos_separate(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            database = project_db(root)
            initialize(database, {"name": "北辰合成项目"})
            seeded = seed(root, REPO / "worklog.py", alternate=False)
            task_id = seeded["task_id"]
            with closing(connect(database, "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                project = metadata(db)
                task = task_row(db, task_id)
                common = {key: project[key] for key in ("project_id", "data_generation")}
                recorded = record(db, project, {
                    **common, "operation_id": str(uuid4()), "scope": "PROJECT", "records": [{
                        "kind": "DECISION", "summary": "未关联项目记录", "body_md": "不应进入历史",
                        "details": {}, "refs": [{"type": "USER_CONFIRMATION", "note": "合成记录"}],
                    }],
                })
                unrelated = recorded["records"][0]["record_id"]
                recorded = record(db, project, {
                    **common, "operation_id": str(uuid4()), "scope": "TASK", "task_id": task_id,
                    "expected_revision": task["revision"], "expected_context_position": task_position(db, task_id),
                    "records": [
                        {
                            "kind": "TODO", "summary": "已核对边界清单", "body_md": "合成处理结果",
                            "details": {"status": "RESOLVED", "outcome_md": "已逐条核对"},
                            "replaces_id": seeded["todo_id"],
                            "refs": [{"type": "USER_CONFIRMATION", "note": "合成确认"}],
                        },
                        {"kind": "TODO", "summary": "仍待核对的项目", "body_md": "合成待办", "details": {"status": "OPEN"}},
                    ],
                })

            before = hashlib.sha256(database.read_bytes()).digest()
            with patch("project_panel.registry_path", return_value=root / "test-registry.json"):
                view, project_key = view_project(root)
                detail = task_sections(root, task_id, project_key)
                history = detail["history"]
                indexed = {row["id"]: row for row in history}
                self.assertEqual({row["kind"] for row in history},
                                 {"PROGRESS", "HANDOFF", "DECISION", "STATUS", "BLOCKER", "GOAL"})
                self.assertEqual([row["at"] for row in history], sorted((row["at"] for row in history), reverse=True))
                self.assertIn(view["tasks"][0]["progress"]["summary"], [row["summary"] for row in history])
                self.assertIn(view["tasks"][0]["handoff"]["id"], indexed)
                self.assertTrue(indexed[seeded["old_decision_id"]]["superseded"])
                self.assertTrue(indexed[seeded["current_decision_id"]]["projectRecord"])
                self.assertIn("项目已准备第二份订单样本", [row["summary"] for row in history])
                self.assertNotIn(unrelated, indexed)
                self.assertNotIn(seeded["todo_id"], indexed)
                for item in recorded["records"]:
                    self.assertNotIn(item["record_id"], indexed)
                self.assertEqual(detail["todos"]["open"], [{
                    "summary": "仍待核对的项目", "status": "OPEN", "outcome": None,
                }])
                self.assertEqual(detail["todos"]["processed"], [{
                    "summary": "已核对边界清单", "status": "RESOLVED", "outcome": "已逐条核对",
                }])

                with closing(connect(database, "ro")) as db:
                    for item in history:
                        self.assertNotIn("body", item)
                        original = read_history(root, task_id, item["source"], item["id"], project_key)
                        if item["source"] == "entry":
                            cli = read_request(db, project, "entry-get", Namespace(entry_id=item["id"]))
                            self.assertEqual((item["summary"], original["body"]), (cli["summary"], cli["body_md"]))
                        elif item["source"] == "record":
                            cli = record_get(db, item["id"], root)
                            self.assertEqual((item["summary"], original["body"]), (cli["summary"], cli["body_md"]))
                            if item["kind"] == "GOAL":
                                self.assertEqual(item["original"], cli["body_md"])
                        else:
                            self.assertIn(item["summary"], original["body"])
                    with self.assertRaises(PanelError):
                        read_history(root, task_id, "record", unrelated, project_key)
                    with self.assertRaises(PanelError):
                        read_history(root, task_id, "record", recorded["records"][0]["record_id"], project_key)
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)

    def test_schema_check_stops_before_task_reads(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            initialize(project_db(root), {"name": "数据库兼容性验证"})
            request = {"id": 1, "method": "tools/call",
                       "params": {"name": "open_worklog_codex_panel", "_meta": {"threadId": "test-chat"}}}
            with patch("server.Path.cwd", return_value=root), \
                    patch("project_panel.registry_path", return_value=root / "test-registry.json"):
                for version in (3, 4, 6):
                    with closing(connect(project_db(root), "rw")) as db:
                        db.execute(f"PRAGMA user_version = {version}")
                    before = hashlib.sha256(project_db(root).read_bytes()).digest()
                    panel = {}
                    request["params"]["arguments"] = {"panelViewId": self.open_frame(panel)}
                    with patch("project_panel.project_tasks") as read_tasks:
                        result = respond(request, panel)["result"]["structuredContent"]
                    self.assertEqual(result["state"], "unavailable")
                    self.assertEqual(result["schemaVersion"], version)
                    self.assertEqual(result["supportedSchemas"], [5])
                    read_tasks.assert_not_called()
                    self.assertEqual(hashlib.sha256(project_db(root).read_bytes()).digest(), before)

    def test_checks_use_separate_components_without_opening_the_project(self):
        panel = {}
        frame = self.open_frame(panel)

        def call(component, thread_id="test-chat"):
            request = {"id": 2, "method": "tools/call", "params": {
                "name": "check_worklog_update", "arguments": {"component": component, "panelViewId": frame},
                "_meta": {"threadId": thread_id},
            }}
            return respond(request, panel)["result"]["structuredContent"]

        def check(component, installed):
            error = component == "codex" and check_version.call_count == 1
            return {
                "status": "unknown" if error or installed is None else "ahead",
                "installed_version": installed,
                "latest_version": None if error else {"codex": "gui-codex-v0.0.1", "cli": "v0.3.0"}[component],
                "error": "GitHub Releases 请求失败" if error else None,
            }

        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "release-version.json"
            manifest.write_text('{"version":"gui-codex-v0.1.0","bundled_cli_version":"v0.4.0"}')
            with patch("server.GUI_MANIFEST", manifest), patch("panel_bridge.view_panel_project") as read, \
                    patch("server.current_skill_version", side_effect=["v0.5.0", None]) as skill, \
                    patch("server.check_update", side_effect=check) as check_version:
                self.assertEqual(call("codex")["error"], "GitHub Releases 请求失败")
                self.assertEqual(call("cli")["installed_version"], "v0.5.0")
                self.assertEqual(call("codex")["installed_version"], "gui-codex-v0.1.0")
                unavailable_cli = call("cli")
                self.assertEqual((unavailable_cli["installed_version"], unavailable_cli["status"]), (None, "unknown"))
                self.assertEqual(unavailable_cli["latest_version"], "v0.3.0")
                self.assertEqual([args.args for args in skill.call_args_list], [("test-chat",), ("test-chat",)])
                read.assert_not_called()

    def test_shared_update_tools_are_app_only_and_global_or_thread_bound(self):
        status, check, setting = (
            "read_worklog_update_status", "run_worklog_update_check", "set_worklog_update_auto",
        )
        global_panel, thread_panel = {}, {}
        thread = {"threadId": "chat-a"}
        global_frame = self.open_frame(global_panel, surface="dashboard", thread=None)
        thread_frame = self.open_frame(thread_panel, thread="chat-a")

        def call(panel, name, arguments, meta=None):
            frame = global_frame if panel is global_panel else thread_frame
            params = {"name": name, "arguments": {**arguments, "panelViewId": frame}}
            if meta is not None:
                params["_meta"] = meta
            result = respond({"id": 2, "method": "tools/call", "params": params}, panel)
            return result.get("result", {}).get("structuredContent", result.get("error"))

        toc = respond({"id": 1, "method": "tools/list"}, global_panel)["result"]["tools"]
        advertised = {tool["name"]: tool for tool in toc}
        self.assertNotIn("open_worklog_update_detail", advertised)
        for name in (status, check, setting, "check_worklog_update"):
            self.assertEqual(advertised[name]["_meta"]["ui"]["visibility"], ["app"])
            self.assertFalse(advertised[name]["inputSchema"]["additionalProperties"])
        snapshot = {"state": "ready", "auto_enabled": False, "installations": [{
            "installation_id": "dsh:fixture", "component": "dsh", "installed_version": "1.0.0",
            "fingerprint": "private", "evidence": {"installed_path": "/synthetic/private"},
            "target": {"version": "2.0.0", "asset_url": "https://example.invalid/private"},
            "status": "failed", "message": "查询安装渠道失败（HTTP 503）。",
            "last_success": {"at": "2026-12-01T00:00:00Z", "status": "update_available", "id": "private"},
            "next_auto_check_at": "2026-12-02T00:30:00Z",
        }]}
        with patch("panel_tools.worklog_update.status", return_value=snapshot) as read, \
                patch("panel_tools.worklog_update.check", side_effect=[
                    {**snapshot, "state": "checked"}, OSError("Cannot read /synthetic/private"),
                ]) as run, patch("panel_tools.worklog_update.set_auto",
                                 return_value={"state": "ready", "auto_enabled": True}) as save:
            global_status = call(global_panel, status, {})
            self.assertEqual(call(thread_panel, status, {}, thread), global_status)
            self.assertEqual(call(global_panel, check, {"trigger": "manual"})["state"], "checked")
            failed = call(thread_panel, check, {"trigger": "auto"}, thread)
            self.assertEqual(failed["code"], "update_unavailable")
            self.assertEqual(failed["installations"], global_status["installations"])
            self.assertNotIn("private", json.dumps(failed))
            row, = failed["installations"]
            self.assertEqual(row, {
                "installation_id": "dsh:fixture", "component": "dsh", "installed_version": "1.0.0",
                "target_version": "2.0.0", "status": "failed", "message": "查询安装渠道失败（HTTP 503）。",
                "last_success_at": "2026-12-01T00:00:00Z", "last_success_status": "update_available",
                "next_auto_check_at": "2026-12-02T00:30:00Z",
            })
            self.assertTrue(call(thread_panel, setting, {"enabled": True}, thread)["auto_enabled"])
            for name, args in ((status, {"path": "/synthetic"}), (check, {"trigger": "auto", "home": "/synthetic"}),
                               (setting, {"enabled": 1}), (setting, {"enabled": "true"})):
                self.assertEqual(call(global_panel, name, args)["code"], -32602)
            self.assertEqual(read.call_count, 3)
            self.assertEqual([args.args for args in run.call_args_list], [("manual",), ("auto",)])
            save.assert_called_once_with(True)

    def test_stdio_delivers_status_and_tasks_while_both_check_workers_wait(self):
        entered = {trigger: Event() for trigger in ("auto", "manual")}
        sent = {request_id: Event() for request_id in (3, 4)}
        release = Event()
        snapshot = {"state": "ready", "auto_enabled": True, "installations": []}

        def suspended_check(trigger):
            entered[trigger].set()
            self.assertTrue(release.wait(10), "test did not release the suspended query")
            return {**snapshot, "state": "checked"}

        frame = str(uuid4())

        def request(request_id, name, arguments):
            return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                               "params": {"name": name, "arguments": {**arguments, "panelViewId": frame},
                                          "_meta": {"threadId": "test-chat"}}}).encode() + b"\n"

        def requests():
            try:
                yield request(0, "worklog_panel_open", {"surface": "project"})
                yield request(1, "run_worklog_update_check", {"trigger": "auto"})
                yield request(2, "run_worklog_update_check", {"trigger": "manual"})
                for event in entered.values():
                    self.assertTrue(event.wait(5), "check workers did not enter controlled calls")
                yield request(3, "read_worklog_update_status", {})
                yield request(4, "open_worklog_codex_panel", {})
                for event in sent.values():
                    self.assertTrue(event.wait(5), "status or task response waited behind a suspended query")
            finally:
                release.set()

        class ResponseStream(BytesIO):
            def write(self, payload):
                count = super().write(payload)
                request_id = json.loads(payload)["id"]
                if request_id in sent:
                    sent[request_id].set()
                return count

        output = ResponseStream()
        with patch("server.sys.stdin", SimpleNamespace(buffer=requests())), \
                patch("server.sys.stdout", SimpleNamespace(buffer=output)), \
                patch("panel_tools.worklog_update.status", return_value=snapshot), \
                patch("panel_tools.worklog_update.check", side_effect=suspended_check), \
                patch("panel_bridge.view_panel_project", return_value={"state": "ready", "tasks": [{"id": "task-a"}]}):
            main()
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual({item["id"] for item in replies[1:3]}, {3, 4})
        results = {item["id"]: item["result"]["structuredContent"] for item in replies}
        self.assertEqual(results[3], snapshot)
        self.assertEqual(results[4]["tasks"], [{"id": "task-a"}])
        self.assertEqual((results[1]["state"], results[2]["state"]), ("checked", "checked"))


if __name__ == "__main__":
    unittest.main()
