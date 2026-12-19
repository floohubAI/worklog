"""Dashboard 与项目侧栏共用的 MCP 数据和任务身份契约。"""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

GUI = Path(__file__).resolve().parent
sys.path[:0] = [str(GUI.parent.parent), str(GUI / "worklog-panel"), str(GUI.parent / "shared")]

from legacy_fixture import LEGACY_WRITES, seed_legacy_action
from panel_assets import RUNTIME_BATCH
from panel_bridge import call as call_bridge
from panel_tools import BLOCKERS, HANDOFF, HISTORY, MATERIAL, MUTATE, REPORT_READ, REPORT_SAVE, SECTIONS
from server import CONTINUE, DASHBOARD, TOOL, respond
from worklog_context import record, record_get
from worklog_store import connect, initialize, metadata, open_run, project_db, snapshot, task_position, task_row, write_request


class DashboardTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.registry = self.root / "projects.json"
        self.alpha, self.beta = [self.root / name for name in ("甲 项目", "乙 项目")]
        self.keys, self.tasks = {}, {}
        for root in (self.alpha, self.beta):
            root.mkdir()
            key, _ = initialize(project_db(root), {"name": root.name})
            self.keys[root] = key
            self.tasks[root] = self.write(root, "task-create", title=root.name)["task"]["task_id"]
        self.write_registry()
        registry = patch("project_panel.registry_path", return_value=self.registry)
        registry.start()
        self.addCleanup(registry.stop)
        environment = {key: value for key, value in os.environ.items()
                       if key not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL"}}
        environment["HOME"] = str(self.root)
        isolated = patch.dict(os.environ, environment, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        # Most tests exercise data binding. Archive-level tests exercise actual installed batches.
        batch = patch("server.require_runtime_batch")
        batch.start()
        self.addCleanup(batch.stop)
        self.global_panel = {}
        self.frames = {}
        self.task_views = {}

    def write_registry(self, additional=()):
        projects = [{"path": str(root), "project_id": key["project_id"]} for root, key in self.keys.items()]
        self.registry.write_text(json.dumps({"projects": projects + list(additional)}), encoding="utf-8")

    def write(self, root, command, **fields):
        with closing(connect(project_db(root), "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            project = metadata(db)
            task_id = self.tasks.get(root)
            guards = {}
            if task_id and command != "task-create":
                guards = {"task_id": task_id, "expected_revision": task_row(db, task_id)["revision"]}
            request = {**guards, **fields, "operation_id": str(uuid4()),
                       **{k: project[k] for k in ("project_id", "data_generation")}}
            if command == "record":
                return record(db, project, {
                    **request, "scope": "TASK", "expected_context_position": task_position(db, task_id),
                })
            if command in LEGACY_WRITES:
                return seed_legacy_action(db, command, request)
            return write_request(db, project, command, request)

    def handoff(self, root, source, summary, step, *, body=None):
        run = self.write(root, "claim", client="codex", session_id=source)["task"]["active_run"]
        self.write(root, "handoff", run_id=run["run_id"], summary=summary, body_md=body or summary, next_step=step)

    def progress(self, root, source, summary, step, *, body=None, refs=()):
        self.write(root, "record", client="codex", session_id=source, records=[{
            "kind": "PROGRESS", "summary": summary, "body_md": body or summary,
            "details": {"processed_scope": ["样本"], "impacts": [], "suggested_next_step": step},
            "refs": list(refs),
        }])

    def call(self, tool, args=None, *, folder=None):
        arguments = args or {}
        if tool is MUTATE and "taskViewId" not in arguments:
            request = {key: value for key, value in arguments["request"].items()
                       if key not in ("project_id", "data_generation")}
            arguments = {**arguments, "request": request, "taskViewId": self.task_views.get(folder, "unavailable")}
        role = "dashboard" if tool is DASHBOARD or folder is None else "project"
        key = role, folder
        if folder is not None:
            thread_id = "viewing-chat" if folder == self.alpha else f"viewing-chat-{folder.name}"
            meta = {"_meta": {"threadId": thread_id}}
        else:
            meta = {}
        with patch("server.Path.cwd", return_value=folder or self.root):
            if key not in self.frames:
                frame = self.frames[key] = str(uuid4())
                opened = respond({"id": 0, "method": "tools/call", "params": {"name": "worklog_panel_open",
                                  "arguments": {"panelViewId": frame, "surface": role}, **meta}}, self.global_panel)
                self.assertEqual(opened["result"]["structuredContent"]["state"], "ready")
            params = {"name": tool["name"], "arguments": {**arguments, "panelViewId": self.frames[key]}, **meta}
            response = respond({"id": 1, "method": "tools/call", "params": params}, self.global_panel)
            result = response.get("result", {}).get("structuredContent") or response.get("error")
            if tool in (TOOL, DASHBOARD) and "taskViewId" in result:
                self.task_views[folder] = result["taskViewId"]
            return result

    def test_both_views_show_server_pause_source_and_accept_resume_without_a_target(self):
        task = self.write(self.alpha, "task-pause")
        self.assertEqual(task["task"]["status"], "PAUSED")
        card = self.call(TOOL, folder=self.alpha)["tasks"][0]
        self.assertEqual((card["lifecycle"], card["pausedFromStatus"]), ("PAUSED", "TODO"))
        dashboard = self.by_project()[str(self.alpha)]["tasks"][0]
        self.assertEqual((dashboard["id"], dashboard["pausedFromStatus"]), (card["id"], "TODO"))
        request = {"operation_id": str(uuid4()), "task_id": card["id"], "expected_revision": card["revision"],
                   **{k: self.keys[self.alpha][k] for k in ("project_id", "data_generation")}}
        receipt = self.call(MUTATE, {"command": "task-resume", "request": request}, folder=self.alpha)
        self.assertEqual(receipt["task"]["status"], "TODO")
        restored = self.by_project()[str(self.alpha)]["tasks"][0]
        self.assertEqual((restored["lifecycle"], restored["pausedFromStatus"]), ("TODO", None))

    def test_report_settings_are_dashboard_bound_and_shared_across_hosts(self):
        with patch("worklog_weekly.user_dir", return_value=self.root), patch(
            "worklog_daily.user_dir", return_value=self.root,
        ), patch("server.register_schedule", return_value={"state": "registered"}), patch(
            "panel_bridge.register_schedule", return_value={"state": "registered"},
        ):
            dashboard = self.call(DASHBOARD)
            self.assertEqual(len(dashboard["weekly"]["weeks"]), 6)
            self.assertEqual(len(dashboard["daily"]["days"]), 7)
            self.assertIsNone(dashboard["daily"]["latest"])
            view_id = dashboard["reportSettingsViewId"]
            self.assertNotIn("reportSettingsViewId", self.call(TOOL, folder=self.alpha))
            self.assertNotIn("reportSettingsViewId", self.call(DASHBOARD, folder=self.alpha))
            self.assertEqual(self.call(DASHBOARD)["reportSettingsViewId"], view_id)
            args = {"group": "dailySnapshot", "reportSettingsViewId": view_id}
            report = {"state": "ready", "group": "dailySnapshot",
                      "settings": {"hour": 0, "minute": 0, "timezone": "system"}}
            self.assertEqual(self.call(REPORT_READ, args), report)
            for token in ("wrong-token", "错误绑定"):
                self.assertEqual(self.call(REPORT_READ, {**args, "reportSettingsViewId": token})["code"], "stale_view")

            # A project request remains forbidden even on a server that has also opened Dashboard.
            params = {"name": REPORT_SAVE["name"], "_meta": {"threadId": "test-thread"},
                      "arguments": {**args, "panelViewId": self.frames["dashboard", None], "settings": report["settings"]}}
            response = respond({"id": 1, "method": "tools/call", "params": params}, self.global_panel)
            self.assertEqual(response["result"]["structuredContent"]["code"], "dashboard_required")
            self.assertFalse((self.root / "config.json").exists())

            valid = {"hour": 8, "minute": 30, "timezone": "Asia/Singapore"}
            self.assertEqual(self.call(REPORT_SAVE, {**args, "settings": valid}), {**report, "settings": valid})
            invalid = self.call(REPORT_SAVE, {**args, "settings": {**valid, "hour": 24}})
            self.assertEqual(invalid["code"], "invalid_daily_config")
            self.assertIn("config.json", invalid["message"])

            for client in ("dsh", "opencode"):
                binding = {"runtimeBatch": RUNTIME_BATCH, "client": client}
                for surface in ("project", "dashboard"):
                    request = {**binding, "surface": surface, "panelViewId": str(uuid4())}
                    if surface == "project":
                        request["directory"] = str(self.alpha)
                    self.assertEqual(call_bridge({**request, "name": "worklog_panel_open",
                                                 "arguments": {}})["structuredContent"]["state"], "ready")
                    result = call_bridge({**request, "name": REPORT_READ["name"],
                                          "arguments": {"group": "dailySnapshot"}})["structuredContent"]
                    if surface == "project":
                        self.assertEqual(result["code"], "dashboard_required")
                    else:
                        self.assertEqual(result, {**report, "settings": valid})
                        report_data = call_bridge({**request, "name": DASHBOARD["name"], "arguments": {}})
                        self.assertEqual(len(report_data["structuredContent"]["daily"]["days"]), 7)

    def test_cli_and_both_gui_views_share_task_tags_and_project_identity(self):
        def cli(project, command, *args, data=None):
            result = subprocess.check_output(
                [sys.executable, "-B", str(GUI.parent.parent / "worklog.py"), "--project", str(project), command, *args],
                input=json.dumps(data).encode(), env={**os.environ, "HOME": str(self.root)},
            )
            return json.loads(result)["result"]

        self.call(TOOL, folder=self.alpha)
        groups = self.by_project()
        alpha = groups[str(self.alpha)]["tasks"][0]
        beta = groups[str(self.beta)]["tasks"][0]
        self.assertEqual((alpha["number"], beta["number"]), ("T001", "T001"))
        self.assertNotEqual(alpha["id"], beta["id"])
        guards = {key: self.keys[self.alpha][key] for key in ("project_id", "data_generation")}
        created = self.call(MUTATE, {
            "command": "task-create", "projectId": guards["project_id"],
            "request": {**guards, "operation_id": "tag-create", "title": "另一个任务", "tags": ["共同"]},
        })
        self.assertEqual(created["task"]["tags"], ["共同"])
        ref = {**guards, "task_id": alpha["id"], "expected_revision": alpha["revision"]}
        tagged = self.call(MUTATE, {"command": "task-add-tags", "request": {
            **ref, "operation_id": "tag-add", "tags": ["#共同", "＃客户A", "共同"],
        }}, folder=self.alpha)
        self.assertEqual(tagged["task"]["tags"], ["共同", "客户A"])
        self.assertEqual(cli(self.alpha, "task-get", "T001")["tags"], ["共同", "客户A"])
        self.assertEqual(cli(self.beta, "task-get", "T001")["tags"], [])
        cli(self.alpha, "task-remove-tags", data={**ref, "operation_id": "tag-remove",
            "expected_revision": tagged["task"]["revision"], "tags": ["共同"]})
        groups = self.by_project()
        by_id = {task["id"]: task["tags"] for task in groups[str(self.alpha)]["tasks"]}
        self.assertEqual(by_id, {alpha["id"]: ["客户A"], created["task"]["id"]: ["共同"]})
        self.assertEqual(groups[str(self.beta)]["tasks"][0]["tags"], [])
        sidebar = self.call(TOOL, folder=self.alpha)
        self.assertEqual({task["id"]: task["tags"] for task in sidebar["tasks"]}, by_id)
        selected = cli(self.alpha, "summaries", "--type", "task", "--tag", "共同")
        self.assertEqual([task["task_id"] for task in selected["items"]], [created["task"]["id"]])

    def by_project(self):
        return {project["path"]: project for project in self.call(DASHBOARD)["projects"]}

    def fingerprints(self):
        files = self.registry, project_db(self.alpha), project_db(self.beta)
        return [sha256(file.read_bytes()).hexdigest() for file in files]

    def test_global_directory_independence_and_read_only(self):
        wrong = self.root / "错误身份"
        wrong.mkdir()
        initialize(project_db(wrong), {"name": "身份不符"})
        self.write_registry([
            {"path": str(wrong), "project_id": "wrong"},
            {"path": str(self.root / "已移除目录"), "project_id": "missing"},
        ])
        before = self.fingerprints()
        views = self.by_project()
        alpha, beta = (views[str(folder)]["tasks"][0] for folder in (self.alpha, self.beta))
        self.assertEqual((alpha["number"], beta["number"]), ("T001", "T001"))
        self.assertNotEqual(alpha["id"], beta["id"])
        self.assertIsNone(alpha["progress"])
        self.assertEqual(views[str(wrong)]["code"], "project_mismatch")
        self.assertEqual(views[str(self.root / "已移除目录")]["code"], "invalid_project_path")
        for folder in (self.root, self.alpha, self.beta, self.alpha):
            self.assertEqual(self.call(DASHBOARD, folder=folder)["projects"], list(views.values()))
        self.assertEqual(self.call(TOOL, folder=self.alpha)["tasks"][0], alpha)
        self.assertEqual(self.fingerprints(), before)

    def test_history_materials_use_original_text_and_same_number_tasks_stay_isolated(self):
        address = "https://example.test/依据?lang=zh&mode=1&name=O'Brien#结论"
        different_query = address.replace("mode=1", "mode=2")
        different_fragment = address.replace("#结论", "#另一个片段")
        path = "/合成 资料/报告 第一期.pdf"
        file_url = "file://localhost/合成%20资料/报告%20第一期.pdf"
        relative = "../产出/接力 说明.md"
        progress = "\r\n".join([
            "🧪 依据" + address + "。",
            "参阅 `" + path + "`。",
            "基准目录：`/第一个 目录`",
            "```markdown",
            "基准目录：/仅作示例",
            "```",
            "[`相对说明`](<" + relative + ">)",
            "未采用网页：https://excluded.test/unused",
            "临时草稿：`/合成 资料/临时版.pdf`",
            different_query,
            different_fragment,
            "/别处/报告 第一期.pdf",
            file_url,
        ])
        handoff = "\n".join([f'[原有依据]({address} "网页标题")', path, "基准目录：/第一个 目录", f"`{relative}`"])
        next_step = "请复查 `/合成 资料/下一步.txt`。"
        self.progress(self.alpha, "a-progress", "甲进展", "核对", body=progress)
        self.handoff(self.alpha, "a-handoff", "甲交接", next_step, body=handoff)
        run = self.write(self.alpha, "claim", client="codex", session_id="a-legacy")["task"]["active_run"]
        self.write(self.alpha, "checkpoint", run_id=run["run_id"], summary="旧进展",
                   body_md=f"`{relative}`\n/老项目/材料.docx", next_step="旧条目预留字段")
        for summary, declarations in (
            ("第二个基准", "基准目录：/第二个目录"),
            ("冲突基准", "基准目录：/第一个 目录\n基准目录：/第二个目录"),
            ("无效基准", "基准目录：相对目录"),
        ):
            self.progress(self.alpha, "a-legacy", summary, "核对", body=f"{declarations}\n`{relative}`")
        self.progress(self.beta, "b-progress", "乙进展", "核对", body="`/另一个项目/乙交付.md`")
        before = self.fingerprints()
        self.by_project()
        for root, own_address in ((self.alpha, address), (self.beta, "/另一个项目/乙交付.md")):
            with self.subTest(project=root.name):
                self.call(TOOL, folder=root)
                task = {"taskId": self.tasks[root]}
                target = dict(task, projectId=self.keys[root]["project_id"])
                detail = self.call(SECTIONS, target)
                self.assertEqual(detail, self.call(SECTIONS, task, folder=root))
                self.assertIn(own_address, [item["address"] for item in detail["materials"]])
                if root == self.beta:
                    self.assertEqual(len(detail["materials"]), 1)
                    continue

                history = {(item["source"], item["id"]): item for item in detail["history"]}
                materials = {item["address"]: item for item in detail["materials"] if item["address"] != relative}
                self.assertEqual(set(materials), {
                    address, path, file_url, "/别处/报告 第一期.pdf", "/合成 资料/下一步.txt", "/老项目/材料.docx",
                    different_query, different_fragment,
                })
                for key in (address, path):
                    origins = materials[key]["sources"]
                    self.assertEqual({(origin["source"], history[origin["source"], origin["recordId"]]["kind"])
                                      for origin in origins}, {("entry", "HANDOFF"), ("record", "PROGRESS")})
                    for origin in origins:
                        args = {key: origin[key] for key in ("source", "recordId")}
                        original = self.call(HISTORY, target | args)
                        self.assertEqual(original, self.call(HISTORY, task | args, folder=root))
                        self.assertEqual(original["body"], handoff if origin["source"] == "entry" else progress)
                        self.assertEqual(original.get("nextStep"), next_step if origin["source"] == "entry" else None)
                        self.assertIn(key, original[origin["field"]][origin["start"]:origin["end"]])
                        if origin["source"] == "record":
                            self.assertEqual({ref["address"] for ref in original["materials"] if ref["excluded"]},
                                             {"https://excluded.test/unused", "/合成 资料/临时版.pdf"})
                        else:
                            self.assertEqual(original["materials"][-1]["field"], "nextStep")
                for key in (path, file_url, "/别处/报告 第一期.pdf"):
                    self.assertEqual(materials[key]["label"], "报告 第一期.pdf")
                relatives = [item for item in detail["materials"] if item["address"] == relative]
                self.assertEqual({item["label"] for item in relatives}, {"接力 说明.md"})
                self.assertCountEqual([(item["baseDirectory"], len(item["sources"])) for item in relatives], [
                    ("/第一个 目录", 2), ("/第二个目录", 1), (None, 1), (None, 1), (None, 1),
                ])
                self.assertTrue(all("body" not in item for item in history.values()))
                origin = materials[path]["sources"][0]
                args = {key: origin[key] for key in ("source", "recordId")}
                self.assertEqual(self.call(HISTORY, {"taskId": self.tasks[self.beta],
                                                     "projectId": self.keys[self.beta]["project_id"], **args})["state"], "unavailable")
                self.assertEqual(self.call(SECTIONS, {"taskId": self.tasks[self.alpha],
                                                       "projectId": self.keys[self.beta]["project_id"]})["state"], "unavailable")
        self.assertEqual(self.fingerprints(), before)

    def test_history_materials_preserve_wrappers_addresses_and_standalone_evidence(self):
        cases = [
            ("docs/report.md", "docs/report.md", "report.md"),
            ("docs/中文 报告.md", "docs/中文 报告.md", "中文 报告.md"),
            ("./中文 目录/报告.md", "./中文 目录/报告.md", "报告.md"),
            ("独立交付.md", "独立交付.md", "独立交付.md"),
            ("[报告 [最终]](</合成 资料/成品.md>)", "/合成 资料/成品.md", "成品.md"),
            ("[报告](/tmp/a(b(c)d).pdf)", "/tmp/a(b(c)d).pdf", "a(b(c)d).pdf"),
            ("[许可证](LICENSE)", "LICENSE", "LICENSE"),
            ("`LICENSE`", "LICENSE", "LICENSE"),
            ("https://example.test", "https://example.test", "https://example.test"),
            ("https://example.test/file!", "https://example.test/file!", "https://example.test/file!"),
            ("[感叹号](https://example.test/file!)", "https://example.test/file!", "感叹号"),
            ("https://example.test/资料", "https://example.test/资料", "https://example.test/资料"),
            ("`/tmp/f.pdf`", "/tmp/f.pdf", "f.pdf"),
            ("`/tmp/f.pdf `", "/tmp/f.pdf ", "f.pdf "),
            ("[文件](</tmp/f.pdf >)", "/tmp/f.pdf ", "f.pdf "),
        ]
        body = "\n".join([
            "交付物见 docs/报告.md", "说明：/tmp/report.md", "2026/12/02", "v0.7.1", "代码 `return` 和 `status`",
            "~~~markdown", "基准目录：`/示例目录`", "~~~",
            "- " + cases[0][0], "2. " + cases[1][0], *(item[0] for item in cases[2:8]),
            "/tmp/a.txt " + cases[8][0], cases[9][0], cases[10][0], "「" + cases[11][0] + "」",
            *(item[0] for item in cases[12:]),
        ])
        self.progress(self.alpha, "a-progress", "资料识别边界", "核对", body=body)
        self.by_project()
        self.call(TOOL, folder=self.alpha)
        for folder in (None, self.alpha):
            with self.subTest(folder=folder):
                target = {"taskId": self.tasks[self.alpha]}
                if folder is None:
                    target["projectId"] = self.keys[self.alpha]["project_id"]
                detail = self.call(SECTIONS, target, folder=folder)
                materials = {item["address"]: item for item in detail["materials"]}
                self.assertEqual(set(materials), {item[1] for item in cases})
                self.assertEqual(len(materials["https://example.test/file!"]["sources"]), 2)
                self.assertEqual(len(materials["/tmp/f.pdf "]["sources"]), 2)
                self.assertIsNone(materials["docs/report.md"]["baseDirectory"])
                self.assertEqual(materials["docs/中文 报告.md"]["label"], "中文 报告.md")
                history = next(item for item in detail["history"] if item["summary"] == "资料识别边界")
                original = self.call(HISTORY, {**target, "source": history["source"], "recordId": history["id"]}, folder=folder)
                self.assertEqual(original["body"], body)
                self.assertEqual([
                    (body[ref["start"]:ref["end"]], ref["address"], ref["label"]) for ref in original["materials"]
                ], cases)

    def test_materials_use_only_exact_file_refs_from_the_same_record(self):
        relative = "原型/交付 原值.md"
        other_files = ("原型/阶段:记录.md", "构建 说明")
        invalid_paths = (relative + "/", relative + "/.")
        unmatched = "原型/同目录.md"
        escaped = "原型/目录外.md"
        directory = "原型/样稿.v1"
        for root in (self.alpha, self.beta):
            (root / "原型").mkdir()
            (root / relative).write_text(root.name, encoding="utf-8")
        (self.alpha / unmatched).touch()
        (self.alpha / escaped).symlink_to(self.beta / relative)
        (self.alpha / directory).mkdir()
        for path in other_files:
            (self.alpha / path).touch()
        refs = [{"type": "FILE", "path": path} for path in (relative, escaped, directory, *other_files, *invalid_paths)]
        link = f"[目录](<{relative}>)"
        body = "\n".join([
            link, f"`{unmatched}`", f"`{escaped}`",
            "开发使用分支 `codex/feature`。", "原型保存在 `原型/`。",
            "分支名为 `codex/v2`。", "原型目录是 `原型/文件夹`。",
            f"[样稿]({directory})", f"[目录]({directory})",
            *(f"[查看](<{path}>)" for path in (*other_files, *invalid_paths)),
        ])
        expected_addresses = {relative, unmatched, escaped, *other_files, *invalid_paths}
        self.progress(self.alpha, "linked", "已附资料引用", "核对", body=body, refs=refs)
        self.progress(self.alpha, "unlinked", "没有本条引用", "核对", body=link)
        self.progress(self.alpha, "explicit", "指定其他基准", "核对",
                      body=f"基准目录：{self.beta}\n{link}", refs=refs)
        self.progress(self.alpha, "ambiguous", "两个基准", "核对",
                      body=f"基准目录：{self.alpha}\n基准目录：{self.beta}\n{link}", refs=refs)
        self.by_project()
        self.call(TOOL, folder=self.alpha)
        with patch("material_actions.sys", SimpleNamespace(platform="darwin")), patch("material_actions.subprocess.run") as run:
            for folder in (None, self.alpha):
                with self.subTest(surface="dashboard" if folder is None else "project"):
                    task = {"taskId": self.tasks[self.alpha]}
                    if folder is None:
                        task["projectId"] = self.keys[self.alpha]["project_id"]
                    details = self.call(SECTIONS, task, folder=folder)
                    names = {item["id"]: item["summary"] for item in details["history"]}
                    materials = details["materials"]
                    self.assertEqual({item["address"] for item in materials}, expected_addresses)
                    origins = {names[origin["recordId"]]: (item, origin) for item in materials
                               if item["address"] == relative for origin in item["sources"]}
                    self.assertEqual(
                        {name: item["baseDirectory"] for name, (item, _) in origins.items()},
                        {"已附资料引用": str(self.alpha), "没有本条引用": None,
                         "指定其他基准": str(self.beta), "两个基准": None},
                    )
                    item, origin = origins["已附资料引用"]
                    source = {key: origin[key] for key in ("source", "recordId")}
                    original = self.call(HISTORY, {**task, **source}, folder=folder)
                    self.assertEqual(original["body"], body)
                    self.assertEqual({ref["address"] for ref in original["materials"]}, expected_addresses)
                    original_ref = next(ref for ref in original["materials"] if ref["address"] == relative)
                    self.assertEqual(original_ref["baseDirectory"], item["baseDirectory"])
                    position = {key: original_ref[key] for key in ("field", "start", "end")}
                    request = {**task, "dataGeneration": self.keys[self.alpha]["data_generation"], "action": "open"}
                    for span in (origin, {**source, **position}):
                        self.assertEqual(self.call(MATERIAL, {**request, **span}, folder=folder), {"state": "opened"})
                        self.assertEqual(run.call_args.args, (["/usr/bin/open", "--", str(self.alpha / relative)],))
                    for path in other_files:
                        origin = next(item["sources"][0] for item in materials if item["address"] == path)
                        self.assertEqual(self.call(MATERIAL, {**request, **origin}, folder=folder), {"state": "opened"})
                        self.assertEqual(run.call_args.args, (["/usr/bin/open", "--", str(self.alpha / path)],))
                    valid_calls = run.call_count
                    for path in invalid_paths:
                        origin = next(item["sources"][0] for item in materials if item["address"] == path)
                        self.assertEqual(self.call(MATERIAL, {**request, **origin}, folder=folder)["code"],
                                         "material_file_unavailable")
                    self.assertEqual(run.call_count, valid_calls)
                    for item in materials:
                        if item["address"] in (unmatched, escaped):
                            self.assertIsNone(item["baseDirectory"])

    def test_material_actions_open_and_copy_from_the_bound_history_span(self):
        url = "https://example.test/报告?a=1&encoded=%2B#片段"
        system_url = "https://example.test/%E6%8A%A5%E5%91%8A?a=1&encoded=%2B#%E7%89%87%E6%AE%B5"
        unbound = "./缺基准 说明.md "
        missing = self.root / "移动后 缺失.txt "
        material = self.alpha / "资料 原值.txt"
        material.write_text("合成内容", encoding="utf-8")
        file_url = material.as_uri().replace("file:///", "file://localhost/")
        invalid_paths = (f"{material}/", f"{material}/.", file_url + "/")
        self.progress(self.alpha, "a-progress", "甲进展", "核对", body="\n".join([
            f"🧪 {url}", f"`{material}`", file_url, f"`{missing}`", *(f"`{path}`" for path in invalid_paths),
        ]))
        self.progress(self.alpha, "a-other", "无基准", "核对", body=f"`{unbound}`")
        relative = f"./{material.name}"
        relative_invalid = relative + "/."
        self.handoff(self.alpha, "a-handoff", "甲交接", f"基准目录：`{self.alpha}`\n`{relative}`\n`{relative_invalid}`",
                     body=f"交接资料 `{material}`")
        self.progress(self.beta, "b-progress", "乙进展", "核对", body="https://example.test/b?q=2#end")
        dashboard_project = self.by_project()[str(self.alpha)]
        sidebar_project = self.call(TOOL, folder=self.alpha)
        self.assertTrue(dashboard_project["materialActions"])
        self.assertTrue(sidebar_project["materialActions"])
        before = self.fingerprints()
        with patch("material_actions.sys", SimpleNamespace(platform="darwin")), patch("material_actions.subprocess.run") as run:
            for folder in (None, self.alpha):
                with self.subTest(surface="dashboard" if folder is None else "project"):
                    task = {"taskId": self.tasks[self.alpha]}
                    if folder is None:
                        task["projectId"] = self.keys[self.alpha]["project_id"]
                    materials = {ref["address"]: ref for ref in self.call(SECTIONS, task, folder=folder)["materials"]}
                    target = {**task, "dataGeneration": self.keys[self.alpha]["data_generation"]}
                    for address, expected in ((url, system_url), (str(material), str(material)),
                                              (file_url, str(material)), (relative, os.path.join(self.alpha, relative))):
                        for origin in materials[address]["sources"]:
                            args = {**target, **origin, "action": "open"}
                            self.assertEqual(self.call(MATERIAL, args, folder=folder), {"state": "opened"})
                            self.assertEqual(run.call_args.args, (["/usr/bin/open", "--", expected],))
                            self.assertNotIn("shell", run.call_args.kwargs)
                    entry = sidebar_project["tasks"][0]["handoff"]["id"]
                    original = self.call(HANDOFF, {**task, "entryId": entry}, folder=folder)
                    for field, address, expected in (("body", str(material), str(material)),
                                                     ("nextStep", relative, os.path.join(self.alpha, relative))):
                        ref = next(ref for ref in original["materials"] if ref["address"] == address)
                        self.assertEqual(ref["field"], field)
                        position = {key: ref[key] for key in ("field", "start", "end")}
                        self.assertEqual(self.call(MATERIAL, {**target, **position, "source": "entry",
                                                              "recordId": entry, "action": "open"}, folder=folder),
                                         {"state": "opened"})
                        self.assertEqual(run.call_args.args, (["/usr/bin/open", "--", expected],))
                    args = {**target, **materials[str(missing)]["sources"][0], "action": "open"}
                    valid_calls = run.call_count
                    self.assertEqual(self.call(MATERIAL, args, folder=folder)["code"], "material_file_unavailable")
                    for invalid in (*invalid_paths, relative_invalid):
                        failure = self.call(MATERIAL, {**target, **materials[invalid]["sources"][0], "action": "open"}, folder=folder)
                        self.assertEqual(failure["code"], "material_file_unavailable", invalid)
                    self.assertEqual(self.call(MATERIAL, {**target, **materials[unbound]["sources"][0], "action": "open"},
                                               folder=folder)["code"], "material_base_missing")
                    for mismatch in ({"field": "nextStep"}, {"start": args["start"] + 1}, {"end": args["end"] + 1},
                                     {"source": "entry"}, {"recordId": "wrong"}, {"action": "launch"},
                                     {"taskId": self.tasks[self.beta]}, {"dataGeneration": "stale"},
                                     {"projectId": self.keys[self.beta]["project_id"]}, {"address": url}):
                        self.assertEqual(self.call(MATERIAL, {**args, **mismatch}, folder=folder)["state"], "unavailable")
                    self.assertEqual(run.call_count, valid_calls)
                    for address in (str(missing), unbound, file_url, *invalid_paths, relative_invalid):
                        copy = {**target, **materials[address]["sources"][0], "action": "copy-path"}
                        run.side_effect = subprocess.CalledProcessError(1, "/usr/bin/pbcopy")
                        self.assertEqual(self.call(MATERIAL, copy, folder=folder)["code"], "material_copy_failed")
                        run.side_effect = None
                        self.assertEqual(self.call(MATERIAL, copy, folder=folder), {"state": "copied"})
                        self.assertEqual(run.call_args.args, (["/usr/bin/pbcopy"],))
                        self.assertEqual(run.call_args.kwargs["input"], address.encode("utf-8"))
                        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "en_US.UTF-8")
                    run.side_effect = subprocess.TimeoutExpired("/usr/bin/open", 5)
                    website = {**target, **materials[url]["sources"][0], "action": "open"}
                    self.assertEqual(self.call(MATERIAL, website, folder=folder)["code"], "material_open_failed")
                    run.side_effect = None
                    self.assertEqual(self.call(MATERIAL, website, folder=folder), {"state": "opened"})
        self.assertEqual(self.fingerprints(), before)

    def test_progress_precedence_handoff_fallback_and_terminal_next_step(self):
        self.handoff(self.beta, "beta-chat", "乙只有交接", "乙交接时下一步")
        self.progress(self.alpha, "alpha-progress", "甲普通进展", "甲进展时下一步")
        self.handoff(self.alpha, "alpha-handoff", "甲更新的交接", "甲当前下一步")
        views = self.by_project()
        a, b = (views[str(folder)]["tasks"][0] for folder in (self.alpha, self.beta))
        self.assertEqual(a["progress"]["summary"], "甲更新的交接")
        self.assertEqual(a["progress"]["sessionId"], "alpha-handoff")
        self.assertEqual(a["nextStep"], "甲当前下一步")
        self.assertEqual(b["progress"]["summary"], "乙只有交接")
        with closing(connect(project_db(self.alpha), "ro")) as db:
            before = snapshot(db)
        self.progress(self.alpha, "alpha-progress", "甲刷新后进展", "甲刷新后下一步")
        with closing(connect(project_db(self.alpha), "ro")) as db:
            self.assertEqual(snapshot(db), before)
        updated = self.by_project()[str(self.alpha)]["tasks"][0]
        self.assertEqual(updated, self.call(TOOL, folder=self.alpha)["tasks"][0])
        self.assertEqual(updated["progress"]["summary"], "甲刷新后进展")
        self.assertEqual(updated["nextStep"], "甲刷新后下一步")
        self.assertEqual(updated["handoff"]["nextStep"], "甲当前下一步")
        self.write(self.alpha, "task-cancel", reason="隔离样本")
        self.assertIsNone(self.by_project()[str(self.alpha)]["tasks"][0]["nextStep"])

    def test_draft_targets_both_same_number_tasks_and_session_dedup(self):
        self.handoff(self.alpha, "chat-A", "甲交接", "复测")
        self.progress(self.alpha, "chat-A", "A 的进展", "复测")
        self.by_project()
        self.call(TOOL, folder=self.beta)
        before = self.fingerprints()
        for root, folder in ((self.alpha, None), (self.beta, self.beta)):
            args = {"taskId": self.tasks[root]}
            if folder is None:
                args["projectId"] = self.keys[root]["project_id"]
            result = self.call(CONTINUE, args, folder=folder)
            parts = urlsplit(result["url"])
            self.assertEqual((parts.scheme, parts.netloc, parts.path), ("codex", "threads", "/new"))
            params = parse_qs(parts.query)
            self.assertEqual(params["path"], [str(root)])
            self.assertIn(self.keys[root]["project_id"], params["prompt"][0])
            self.assertIn(self.keys[root]["data_generation"], params["prompt"][0])
            self.assertIn(self.tasks[root], params["prompt"][0])
            self.assertIn("T001", params["prompt"][0])
            self.assertIn("读取并概述任务定义", params["prompt"][0])
            self.assertNotIn("授权本聊天", params["prompt"][0])
        self.assertEqual(self.fingerprints(), before)
        args = {"taskId": self.tasks[self.alpha], "projectId": self.keys[self.beta]["project_id"]}
        self.assertEqual(self.call(CONTINUE, args)["state"], "unavailable")
        self.write(self.alpha, "claim", client="codex", session_id="chat-B")
        self.progress(self.alpha, "chat-B", "B 的进展", "复测")
        self.call(TOOL, folder=self.alpha)
        args = {"taskId": self.tasks[self.alpha]}
        detail = self.call(SECTIONS, args, folder=self.alpha)
        self.assertEqual(detail["sessions"], [{"client": "codex", "sessionId": s} for s in ("chat-A", "chat-B")])
        self.assertEqual({item["sessionId"] for item in detail["history"] if item.get("sessionId")}, {"chat-A", "chat-B"})
        self.write(self.beta, "task-cancel", reason="候选测试")
        self.assertEqual(self.call(CONTINUE, {"taskId": self.tasks[self.beta], "projectId": self.keys[self.beta]["project_id"]})["code"], "terminal_task")

    def test_reopen_restores_effective_todo_and_retains_completion_history(self):
        self.progress(self.alpha, "alpha-progress", "完成依据", "复测")
        wrote = self.write(self.alpha, "record", records=[{
            "kind": "TODO", "summary": "待核对", "body_md": "待核对", "details": {"status": "OPEN"},
        }])
        todo = wrote["records"][0]["record_id"]
        with closing(connect(project_db(self.alpha), "ro")) as db:
            progress = db.execute(
                "SELECT record_id FROM context_records WHERE task_id = ? AND kind = 'PROGRESS'",
                (self.tasks[self.alpha],),
            ).fetchone()["record_id"]
        completed = self.write(
            self.alpha, "task-complete", completed_scope="已完成范围",
            evidence=[{"type": "RECORD", "target_record_id": progress}],
            todo_dispositions={todo: "本次处置"},
        )
        self.call(TOOL, folder=self.alpha)
        args = {"taskId": self.tasks[self.alpha]}
        detail = self.call(SECTIONS, args, folder=self.alpha)
        self.assertEqual(detail["todos"]["processed"][0]["outcome"], "本次处置")
        original = self.call(HISTORY, {
            **args, "source": "change", "recordId": completed["change_id"],
        }, folder=self.alpha)["body"]
        for value in ("已完成范围", progress, "本次处置"):
            self.assertIn(value, original)
        self.write(self.alpha, "task-reopen", reason="复核", evidence=[{
            "type": "USER_CONFIRMATION", "note": "复核",
        }])
        detail = self.call(SECTIONS, args, folder=self.alpha)
        self.assertEqual(detail["todos"]["open"][0]["summary"], "待核对")
        self.assertEqual(detail["todos"]["processed"], [])

    def test_both_entries_distinguish_disposed_and_resolved_todos_on_done_task(self):
        original = self.write(self.alpha, "record", records=[
            {"kind": "PROGRESS", "summary": "初验通过", "body_md": "初验原文",
             "details": {"processed_scope": ["初验"], "impacts": []}},
            {"kind": "TODO", "summary": "转交校对", "body_md": "校对原文", "details": {"status": "OPEN"}},
            {"kind": "TODO", "summary": "复测通过", "body_md": "复测原文", "details": {"status": "OPEN"}},
            {"kind": "TODO", "summary": "留待二次核对", "body_md": "二次核对原文", "details": {"status": "OPEN"}},
        ])["records"]
        proof, transfer, check, retained = [item["record_id"] for item in original]
        evidence = [{"type": "RECORD", "target_record_id": proof}]
        dispositions = {transfer: "等待交接", check: "等待复测", retained: "留在本任务"}
        completed = self.write(self.alpha, "task-complete", completed_scope="初次验收范围",
                               evidence=evidence, todo_dispositions=dispositions)
        self.write(self.alpha, "record", records=[
            {"kind": "TODO", "summary": "转交校对", "body_md": "同意转交", "replaces_id": transfer, "refs": evidence,
             "details": {"status": "RESOLVED", "outcome_kind": "DISPOSED", "outcome_md": "已转交 T002"}},
            {"kind": "TODO", "summary": "复测通过", "body_md": "完成实测", "replaces_id": check, "refs": evidence,
             "details": {"status": "RESOLVED", "outcome_md": "两个用例均通过"}},
        ])

        self.by_project()
        self.call(TOOL, folder=self.alpha)
        task = {"taskId": self.tasks[self.alpha]}
        targets = ((None, {**task, "projectId": self.keys[self.alpha]["project_id"]}), (self.alpha, task))
        before = self.fingerprints()
        for folder, args in targets:
            with self.subTest(folder=folder):
                detail = self.call(SECTIONS, args, folder=folder)
                self.assertEqual(detail["todos"]["open"], [])
                processed = {item["summary"]: (item["status"], item["outcome"])
                             for item in detail["todos"]["processed"]}
                self.assertEqual(processed, {
                    "转交校对": ("DISPOSED", "已转交 T002"),
                    "复测通过": ("RESOLVED", "两个用例均通过"),
                    "留待二次核对": ("DISPOSED", "留在本任务"),
                })
                history = self.call(HISTORY, {
                    **args, "source": "change", "recordId": completed["change_id"],
                }, folder=folder)
                for original_value in ("初次验收范围", proof, *dispositions.values()):
                    self.assertIn(original_value, history["body"])
        self.assertEqual(self.fingerprints(), before)

    def test_mcp_writes_and_retries_keep_the_two_same_number_tasks_separate(self):
        self.by_project()
        thread_view = self.call(TOOL, folder=self.beta)
        self.assertEqual(thread_view["tasks"][0]["number"], "T001")
        project = self.keys[self.alpha]
        args = {"projectId": project["project_id"], "command": "task-create", "request": {
            "operation_id": str(uuid4()), "project_id": project["project_id"],
            "data_generation": project["data_generation"], "title": "  从总览添加  ",
        }}
        created = self.call(MUTATE, args)
        self.assertEqual(created["task"]["number"], "T002")
        self.assertEqual(created, self.call(MUTATE, args))
        beta = self.keys[self.beta]
        args = {"command": "task-start", "request": {
            "operation_id": str(uuid4()), "project_id": beta["project_id"],
            "data_generation": beta["data_generation"], "task_id": self.tasks[self.beta],
            "expected_revision": thread_view["tasks"][0]["revision"],
        }}
        started = self.call(MUTATE, args, folder=self.beta)
        self.assertEqual(started["task"]["status"], "IN_PROGRESS")
        self.assertEqual(started, self.call(MUTATE, args, folder=self.beta))
        current = self.by_project()
        self.assertEqual([task["title"] for task in current[str(self.alpha)]["tasks"]], ["甲 项目", "从总览添加"])
        self.assertEqual(current[str(self.alpha)]["tasks"][0]["status"], "TODO")
        self.assertEqual(current[str(self.beta)]["tasks"][0]["status"], "IN_PROGRESS")
        args["request"]["operation_id"] = str(uuid4())
        self.assertEqual(self.call(MUTATE, args, folder=self.beta)["code"], "revision_conflict")

    def blocker_target(self, folder=None):
        project = self.call(TOOL, folder=self.alpha) if folder else self.by_project()[str(self.alpha)]
        task = project["tasks"][0]
        scope = {} if folder else {"projectId": project["id"]}
        options = self.call(BLOCKERS, {
            **scope, "taskId": task["id"], "expectedRevision": task["revision"],
        }, folder=folder)
        return scope, task, options

    def test_priority_updates_in_both_panels_and_cli_share_the_project_and_revision_guards(self):
        views = self.by_project()
        alpha, beta = views[str(self.alpha)], views[str(self.beta)]
        task = self.call(TOOL, folder=self.alpha)["tasks"][0]
        self.assertIsNone(task["priority"])
        request = {
            "operation_id": str(uuid4()), "project_id": alpha["id"], "data_generation": alpha["generation"],
            "task_id": task["id"], "expected_revision": task["revision"], "priority": "p1",
        }
        args = {"projectId": alpha["id"], "command": "task-set-priority", "request": request}
        saved = self.call(MUTATE, args)
        self.assertEqual(saved["state"], "ready")
        self.assertEqual(self.call(MUTATE, args), saved)
        for view in (self.by_project()[str(self.alpha)], self.call(TOOL, folder=self.alpha)):
            self.assertEqual(view["tasks"][0]["priority"], "p1")
        self.assertIsNone(self.by_project()[str(self.beta)]["tasks"][0]["priority"])

        def cli(command, *arguments, request=None):
            return json.loads(subprocess.check_output(
                [sys.executable, "-B", str(GUI.parent.parent / "worklog.py"), "--project",
                 str(self.alpha), command, *arguments],
                input=json.dumps(request), text=True,
            ))

        cleared = dict(request, operation_id=str(uuid4()), priority=None)
        self.assertEqual(self.call(MUTATE, {"command": "task-set-priority", "request": cleared},
                                   folder=self.alpha)["code"], "revision_conflict")
        self.assertEqual(cli("context", "--task", task["id"])["result"]["task"]["priority"], "p1")
        cleared["expected_revision"] = saved["task"]["revision"]
        self.assertEqual(self.call(MUTATE, {"command": "task-set-priority", "request": cleared},
                                   folder=self.alpha)["state"], "ready")
        current = cli("context", "--task", task["id"])["result"]["task"]
        self.assertIsNone(current["priority"])
        self.assertTrue(cli("task-set-priority", request=dict(
            request, operation_id=str(uuid4()), priority="p3", expected_revision=current["revision"],
        ))["ok"])
        self.assertEqual(self.call(TOOL, folder=self.alpha)["tasks"][0]["priority"], "p3")
        current = self.by_project()
        self.assertEqual(current[str(self.alpha)]["tasks"][0]["priority"], "p3")
        self.assertEqual(current[str(self.beta)]["tasks"], beta["tasks"])

    def test_entry_titles_and_continue_draft_use_their_selected_languages(self):
        for host, system, expected in (
            ("zh-Hans", "en_US.UTF-8", ("workLog 全局总览", "workLog 项目侧栏")),
            ("en-US", "zh_CN.UTF-8", ("workLog Dashboard", "workLog Project Sidebar")),
            (None, "zh_CN.UTF-8", ("workLog 全局总览", "workLog 项目侧栏")),
            ("ja-JP", "zh_CN.UTF-8", ("workLog Dashboard", "workLog Project Sidebar")),
        ):
            panel = {}
            with patch.dict(os.environ, {"LC_ALL": system}):
                respond({"id": 1, "method": "initialize", "params": {"_meta": {"locale": host}}}, panel)
                result = respond({"id": 2, "method": "tools/list"}, panel)["result"]["tools"]
            titles = {tool["name"]: tool["title"] for tool in result}
            self.assertEqual((titles[DASHBOARD["name"]], titles[TOOL["name"]]), expected)

        dashboard = self.by_project()[str(self.alpha)]
        self.call(TOOL, folder=self.alpha)
        for folder in (None, self.alpha):
            target = {} if folder else {"projectId": dashboard["id"]}
            draft = self.call(CONTINUE, {
                **target, "taskId": self.tasks[self.alpha], "locale": "en",
            }, folder=folder)
            query = parse_qs(urlsplit(draft["url"]).query)
            self.assertEqual(query["path"], [str(self.alpha)])
            self.assertIn("Use the workLog Skill to continue T001", query["prompt"][0])
            self.assertIn(dashboard["generation"], query["prompt"][0])
            self.assertIn(self.tasks[self.alpha], query["prompt"][0])

    def blocker_request(self, target, command="blocker-set", **fields):
        scope, task, options = target
        project = self.keys[self.alpha]
        if options.get("runId"):
            fields.setdefault("run_id", options["runId"])
        return {**scope, "command": command, "request": {
            "operation_id": str(uuid4()), "project_id": project["project_id"],
            "data_generation": project["data_generation"], "task_id": task["id"],
            "expected_revision": task["revision"], "expected_context_position": options.get("contextPosition", 0),
            **fields,
        }}

    def test_blockers_across_surfaces_keep_history_and_restore_base_status(self):
        for state in ("TODO", "IN_PROGRESS"):
            with self.subTest(base=state):
                if state == "IN_PROGRESS":
                    self.write(self.alpha, "task-start")
                ids = []
                for folder, label in ((None, "样本一"), (self.alpha, "样本二")):
                    target = self.blocker_target(folder)
                    before = self.fingerprints()
                    invalid = self.blocker_request(target, blocked_work=label, unblock_condition=" ")
                    self.assertEqual(self.call(MUTATE, invalid, folder=folder)["code"], "invalid_input")
                    self.assertEqual(self.fingerprints(), before)
                    request = self.blocker_request(target, blocked_work=label, unblock_condition="样本到齐")
                    wrote = self.call(MUTATE, request, folder=folder)
                    self.assertEqual(wrote, self.call(MUTATE, request, folder=folder))
                    ids.append(wrote["records"][0]["record_id"])
                    stale = self.blocker_request(target, blocked_work="过期提交", unblock_condition="输入已变化")
                    self.assertEqual(self.call(MUTATE, stale, folder=folder)["code"], "revision_conflict")
                for index, folder in enumerate((self.alpha, None)):
                    for surface in (None, self.alpha):
                        _, task, options = self.blocker_target(surface)
                        self.assertEqual((task["status"], task["lifecycle"]), ("BLOCKED", state))
                        self.assertEqual({row["id"] for row in options["blockers"]}, set(ids[index:]))
                    target = self.blocker_target(folder)
                    before = self.fingerprints()
                    invalid = self.blocker_request(target, "blocker-resolve", blocker_id=ids[index], outcome_md=" ")
                    self.assertEqual(self.call(MUTATE, invalid, folder=folder)["code"], "invalid_input")
                    self.assertEqual(self.fingerprints(), before)
                    request = self.blocker_request(target, "blocker-resolve", blocker_id=ids[index], outcome_md="已确认样本到齐")
                    result = self.call(MUTATE, request, folder=folder)
                    self.assertEqual(result, self.call(MUTATE, request, folder=folder))
                    resolution = result["records"][0]["record_id"]
                    args = {**target[0], "taskId": target[1]["id"]}
                    detail = self.call(SECTIONS, args, folder=folder)
                    entries = {row["id"]: row for row in detail["history"]}
                    self.assertTrue(entries[ids[index]]["superseded"])
                    expected_source = ("codex" if folder else "codex-dashboard", self.task_views[folder])
                    self.assertEqual((entries[resolution]["client"], entries[resolution]["sessionId"]), expected_source)
                    original = self.call(HISTORY, {
                        **args, "recordId": resolution, "source": "record",
                    }, folder=folder)
                    self.assertEqual(original["body"], "已确认样本到齐")
                    with closing(connect(project_db(self.alpha), "ro")) as db:
                        saved = record_get(db, resolution, self.alpha)
                        self.assertEqual(saved["replaces_id"], ids[index])
                        self.assertEqual(saved["refs"], [{"type": "USER_CONFIRMATION", "note": "已确认样本到齐"}])
                for surface in (None, self.alpha):
                    _, task, options = self.blocker_target(surface)
                    self.assertEqual((task["status"], task["lifecycle"]), (state, state))
                    self.assertEqual(options["blockers"], [])
                self.assertEqual(self.by_project()[str(self.beta)]["tasks"][0]["status"], "TODO")

    def test_manual_blockers_reuse_record_rules_despite_historical_claim(self):
        self.write(self.alpha, "claim", client="codex", session_id="historical-chat")
        target = self.blocker_target(self.alpha)
        self.assertEqual(target[2]["state"], "ready")
        request = self.blocker_request(target, blocked_work="原阻塞", unblock_condition="样本到齐")
        blocker_id = self.call(MUTATE, request, folder=self.alpha)["records"][0]["record_id"]
        current = self.blocker_target()
        resolved = self.blocker_request(current, "blocker-resolve", blocker_id=blocker_id, outcome_md="已核对")
        self.assertEqual(self.call(MUTATE, resolved)["state"], "ready")
        with closing(connect(project_db(self.alpha), "ro")) as db:
            self.assertEqual(open_run(db, self.tasks[self.alpha])["session_id"], "historical-chat")
        self.assertEqual(self.blocker_target(self.alpha)[2]["blockers"], [])

    def test_empty_malformed_and_removed_registry(self):
        self.by_project()
        self.registry.unlink()
        self.assertEqual(self.call(DASHBOARD)["projects"], [])
        self.registry.write_text('{"projects":[]}', encoding="utf-8")
        self.assertEqual(self.call(DASHBOARD)["projects"], [])
        self.registry.write_text("{", encoding="utf-8")
        self.assertEqual(self.call(DASHBOARD)["code"], "invalid_registry")
        self.write_registry()
        self.by_project()
        self.registry.write_text('{"projects":[]}', encoding="utf-8")
        project_id = self.keys[self.alpha]["project_id"]
        request = {"projectId": project_id, "command": "task-create", "request": {
            "operation_id": str(uuid4()), "project_id": project_id,
            "data_generation": self.keys[self.alpha]["data_generation"], "title": "不得写入",
        }}
        self.assertEqual(self.call(MUTATE, request)["code"], "stale_view")
        self.assertEqual(self.call(TOOL, folder=self.root)["state"], "project_required")

    def test_workbench_groups_paused_blockers_and_exposes_archived_details_read_only(self):
        url = "https://example.test/archived?proof=1#record"
        body = f"归档历史原文\n{url}"
        proof = self.write(self.alpha, "record", records=[{
            "kind": "PROGRESS", "summary": "完成依据", "body_md": body,
            "details": {"processed_scope": ["样本"], "impacts": []},
        }])["records"][0]["record_id"]
        self.write(self.alpha, "task-complete", completed_scope="已完成",
                   evidence=[{"type": "RECORD", "target_record_id": proof}])
        self.write(self.alpha, "task-archive")
        self.write(self.beta, "task-start")
        self.write(self.beta, "record", records=[{
            "kind": "BLOCKER", "summary": "环境不可用", "body_md": "环境不可用，等待恢复",
            "details": {"status": "OPEN", "blocked_work": "环境不可用", "unblock_condition": "恢复环境"},
        }])
        self.write(self.beta, "task-pause")
        self.write(self.beta, "task-create", title="等待任务")
        underway = self.write(self.beta, "task-create", title="进行中任务")["task"]
        self.write(self.beta, "task-start", task_id=underway["task_id"], expected_revision=underway["revision"])
        paused = self.write(self.beta, "task-create", title="暂停任务")["task"]
        paused = self.write(self.beta, "task-start", task_id=paused["task_id"],
                            expected_revision=paused["revision"])["task"]
        self.write(self.beta, "task-pause", task_id=paused["task_id"], expected_revision=paused["revision"])
        cancelled = self.write(self.beta, "task-create", title="取消任务")["task"]["task_id"]
        with closing(connect(project_db(self.beta), "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            write_request(db, metadata(db), "task-cancel", {
                "project_id": self.keys[self.beta]["project_id"],
                "data_generation": self.keys[self.beta]["data_generation"],
                "task_id": cancelled, "expected_revision": 1,
                "operation_id": str(uuid4()), "reason": "统计排除",
            })
        before = self.fingerprints()
        dashboard = self.call(DASHBOARD)
        self.assertRegex(dashboard["readAt"], r"\+00:00$")
        self.assertEqual(dashboard["totals"], {"done": 1, "pending": 3, "blocked": 1})
        views = {view["id"]: view for view in dashboard["projects"]}
        alpha_id = self.keys[self.alpha]["project_id"]
        beta_id = self.keys[self.beta]["project_id"]
        alpha, beta = views[alpha_id], views[beta_id]
        self.assertEqual(alpha["counts"], {"done": 1, "pending": 0, "blocked": 0})
        self.assertEqual(beta["counts"], {"done": 0, "pending": 3, "blocked": 1})
        self.assertEqual(alpha["tasks"], [])
        archived = alpha["archivedCompleted"][0]
        self.assertEqual((archived["id"], archived["archived"]), (self.tasks[self.alpha], True))
        args = {"taskId": archived["id"], "projectId": alpha_id}
        sections = self.call(SECTIONS, args)
        self.assertEqual(sections["state"], "ready")
        self.assertEqual(self.call(HISTORY, {**args, "source": "record", "recordId": proof})["body"], body)
        sidebar = self.call(TOOL, folder=self.alpha)
        self.assertEqual(sidebar["tasks"], [])
        self.assertEqual(sidebar["archivedCompleted"], [archived])
        material, = sections["materials"]
        origin, = material["sources"]
        action = {**args, **origin, "dataGeneration": alpha["generation"], "action": "open"}
        with patch("material_actions.sys", SimpleNamespace(platform="darwin")), patch("material_actions.subprocess.run") as run:
            self.assertEqual(self.call(MATERIAL, action), {"state": "opened"})
            self.assertEqual(run.call_args.args, (["/usr/bin/open", "--", url],))
            del action["projectId"]
            self.assertEqual(self.call(MATERIAL, action, folder=self.alpha)["state"], "unavailable")
            run.assert_called_once()
        sidebar_args = {"taskId": archived["id"]}
        self.assertEqual(self.call(SECTIONS, sidebar_args, folder=self.alpha), sections)
        self.assertEqual(self.call(HISTORY, {**sidebar_args, "source": "record", "recordId": proof},
                                   folder=self.alpha)["body"], body)
        write = {"command": "task-set-priority", "request": {
            "operation_id": str(uuid4()), "project_id": alpha_id, "data_generation": alpha["generation"],
            "task_id": archived["id"], "expected_revision": archived["revision"], "priority": "p1",
        }}
        self.assertEqual(self.call(MUTATE, write, folder=self.alpha)["state"], "ready")
        self.assertEqual(self.call(TOOL, folder=self.alpha)["archivedCompleted"][0]["priority"], "p1")
        self.assertEqual(self.call(SECTIONS, {**args, "projectId": beta_id})["state"], "unavailable")
        blocked = self.call(SECTIONS, {"taskId": self.tasks[self.beta], "projectId": beta_id})["blockers"]
        self.assertEqual(blocked, [{"summary": "环境不可用", "blockedWork": "环境不可用", "unblockCondition": "恢复环境"}])
        after = self.fingerprints()
        self.assertEqual((after[0], after[2]), (before[0], before[2]))

    def test_paused_task_can_add_and_resolve_blockers(self):
        self.write(self.alpha, "task-start")
        request = self.blocker_request(
            self.blocker_target(), blocked_work="待观测", unblock_condition="有测试结果"
        )
        initial = self.call(MUTATE, request)["records"][0]["record_id"]
        self.write(self.alpha, "task-pause")
        target = self.blocker_target(self.alpha)
        self.assertEqual((target[1]["status"], target[1]["blocked"]), ("PAUSED", True))
        self.assertEqual([row["id"] for row in target[2]["blockers"]], [initial])
        added = self.blocker_request(target, blocked_work="新阻塞", unblock_condition="有输入")
        second = self.call(MUTATE, added, folder=self.alpha)["records"][0]["record_id"]
        target = self.blocker_target(self.alpha)
        resolve = self.blocker_request(target, "blocker-resolve", blocker_id=initial, outcome_md="已有测试结果")
        self.assertEqual(self.call(MUTATE, resolve, folder=self.alpha)["state"], "ready")
        _, task, options = self.blocker_target()
        self.assertEqual((task["status"], task["blocked"], [row["id"] for row in options["blockers"]]),
                         ("PAUSED", True, [second]))


if __name__ == "__main__":
    unittest.main()
