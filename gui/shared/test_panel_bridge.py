"""Run the shared operation bridge from the installed Skill against two projects."""

import json
import os
import shutil
import sqlite3
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from package_skill import build_package
from gui.shared.panel_assets import RUNTIME_BATCH


class PanelBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="worklog-adapters-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}
        self.views = {}
        with ZipFile(build_package(self.home)) as archive:
            archive.extractall(self.home / ".agents/skills")
        self.scripts = self.home / ".agents/skills/worklog/scripts"
        self.a = self.make_project("Alpha")
        self.b = self.make_project("Beta")

    def invoke(self, script, *args, request=None, env=None, cwd=None):
        report = subprocess.run(
            [sys.executable, "-B", str(self.scripts / script), *map(str, args)],
            input=json.dumps(request), env=self.env if env is None else env, cwd=cwd,
            text=True, capture_output=True, check=False,
        )
        self.assertTrue(report.stdout, report.stderr)
        return json.loads(report.stdout)

    def cli(self, root, *args, request=None):
        report = self.invoke("worklog.py", "--project", root, *args, request=request)
        self.assertTrue(report["ok"], report)
        return report

    def make_project(self, name):
        root = (self.home / name).resolve()
        root.mkdir()
        response = self.cli(root, "init", request={"name": name})
        return root, {key: response[key] for key in ("project_id", "data_generation")}

    def bridge(self, client, surface, name, arguments, project=None, *, view=None, directory=None):
        directory = str(project[0]) if project is not None and surface == "project" else directory
        if view is None:
            key = client, surface, directory
            if key not in self.views:
                self.views[key] = self.new_view(client, surface, directory=directory)
            view = self.views[key]
        return self.invoke("panel_bridge.py", request={
            "runtimeBatch": RUNTIME_BATCH, "client": client, "surface": surface,
            "name": name, "arguments": arguments, "panelViewId": view, "directory": directory,
        })["structuredContent"]

    def new_view(self, client, surface, *, directory=None):
        view = str(uuid4())
        self.ready(self.bridge(client, surface, "worklog_panel_open", {}, view=view, directory=directory))
        return view

    def write(self, client, surface, project, command, task=None, **fields):
        name = "open_worklog_dashboard" if surface == "dashboard" else "open_worklog_codex_panel"
        view = self.ready(self.bridge(client, surface, name, {}, project))
        ref = {} if task is None else {"task_id": task["id"], "expected_revision": task["revision"]}
        args = {"command": command, "taskViewId": view["taskViewId"], "request": {
            "operation_id": str(uuid4()), **ref, **fields,
        }}
        if surface == "dashboard":
            args["projectId"] = project[1]["project_id"]
        return self.bridge(client, surface, "mutate_worklog_task", args, project)

    def ready(self, result):
        self.assertEqual(result["state"], "ready", result)
        return result

    def task(self, project, number):
        return self.cli(project[0], "context", "--task", number)["result"]["task"]

    def card(self, client, project):
        view = self.ready(self.bridge(client, "project", "open_worklog_codex_panel", {}, project))
        task, = view["tasks"]
        return task

    def dashboard_create(self):
        view_id = self.new_view("opencode", "dashboard")
        view = self.ready(self.bridge("opencode", "dashboard", "open_worklog_dashboard", {}, view=view_id))
        return {"command": "task-create", "taskViewId": view["taskViewId"], "projectId": self.a[1]["project_id"],
                "request": {"operation_id": str(uuid4()), "title": "Shared panel title"}}

    def submit(self, args, client="opencode", view=None):
        return self.bridge(client, "dashboard", "mutate_worklog_task", args, view=view or args.get("taskViewId"))

    def snapshot(self):
        return [self.cli(project[0], "snapshot") for project in (self.a, self.b)]

    def test_panel_view_and_original_create_lookup(self):
        before = self.snapshot()
        auth_args = ("followup", "status", "--work-dir", self.a[0])
        authorization = self.cli(self.a[0], *auth_args)["result"]
        create = self.dashboard_create()
        with self.subTest("no view, wrong surface source, and chat cannot use the GUI writer"):
            self.assertEqual(self.submit({k: v for k, v in create.items() if k != "taskViewId"})["code"], "stale_view")
            self.assertEqual(self.submit(create, client="dsh")["code"], "stale_view")
            self.env["OPENCODE_SESSION_ID"] = "synthetic-chat"
            self.assertEqual(self.submit(create)["code"], "panel_required")
            del self.env["OPENCODE_SESSION_ID"]
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.submit({**create, "mode": "lookup"})["code"], "outcome_unknown")
        self.assertEqual(self.snapshot(), before)
        first = self.ready(self.submit(create))
        self.assertEqual(self.task(self.a, first["task"]["id"])["status"], "TODO")
        self.assertIsNone(self.cli(self.a[0], "context", "--task", first["task"]["id"])["result"]["goal"])
        self.assertEqual(self.cli(self.a[0], *auth_args)["result"], authorization)
        state = self.snapshot()
        self.assertEqual(self.submit({**create, "mode": "lookup"}), first)
        self.assertEqual(self.submit({**create, "mode": "lookup", "request": {
            **create["request"], "title": "Other title",
        }})["code"], "operation_conflict")
        another = self.dashboard_create()
        self.assertEqual(self.submit({**create, "mode": "lookup", "taskViewId": another["taskViewId"]})["code"],
                         "operation_conflict")
        self.assertEqual(self.snapshot(), state)
        database = self.a[0] / ".worklog/worklog.sqlite3"
        with sqlite3.connect(database) as conn:
            conn.execute("UPDATE changes SET task_v2_json = '{}' WHERE operation_id = ?",
                         (create["request"]["operation_id"],))
        damaged = database.read_bytes()
        self.assertEqual(self.submit({**create, "mode": "lookup"})["code"], "receipt_unavailable")
        self.assertEqual(database.read_bytes(), damaged)

    def test_memory_probe_fixed_input_and_live_dashboard(self):
        probe = "test_worklog_memory_backend"
        window = self.new_view("opencode", "dashboard")
        selection = {"backend": "codex", "model": None, "reasoning": None}
        args = {"selection": selection}
        save = {"settings": {"backend": "codex"}}
        self.assertEqual(self.bridge("opencode", "project", probe, args, self.a)["code"], "dashboard_required")
        self.assertEqual(self.bridge("opencode", "project", "save_worklog_memory_settings", save, self.a)["code"],
                         "dashboard_required")
        for invalid in ({"selection": {"backend": "codex", "material": "private sample"}},
                        {"selection": {"model": None}}):
            self.assertEqual(self.bridge("opencode", "dashboard", probe, invalid, view=window)["code"], "invalid_input")
        self.assertEqual(self.bridge("dsh", "dashboard", probe, args, view=window)["code"], "stale_view")
        self.env["OPENCODE_SESSION_ID"] = "synthetic-chat"
        self.assertEqual(self.bridge("opencode", "dashboard", probe, args, view=window)["code"], "panel_required")
        del self.env["OPENCODE_SESSION_ID"]

        # Keep the backend model response pending while closing the actual view.
        payload = """
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch
import json
import sys

sys.path.insert(0, sys.argv[1])
from panel_bridge import call
from panel_tools import MEMORY_TEST
import worklog_memory_runtime as runtime

view = {"runtimeBatch": sys.argv[2], "client": "opencode", "surface": "dashboard",
        "panelViewId": sys.argv[3], "directory": None}
selection = {"backend": "codex", "model": None, "reasoning": None}
entered = Event()
release = Event()
requested = []
hold = False

class Execution:
    def start(self):
        requested.append("submitted")
        return "synthetic"

    def finish(self, child, *, submit):
        assert child == "synthetic"
        if hold:
            entered.set()
            assert release.wait(5)
        return {"memory": "示例项目的测试核对", "overview": "已核对测试用例"}

class Adapter:
    model = "fixture-model"
    reasoning = "low"

    def problem(self):
        return None

    def select(self, model, reasoning):
        assert model is None and reasoning is None

    @contextmanager
    def prepare(self, plan, *, run):
        assert plan == {"scope": "project", "mode": "first", "material": {
            "titles": ["检查示例项目的测试用例", "核对示例项目的交付说明"]}}
        assert run == "synthetic"
        yield Execution()

def probe():
    return call({**view, "name": MEMORY_TEST["name"],
                 "arguments": {"selection": selection}})["structuredContent"]

with patch.object(runtime, "memory_adapter", return_value=Adapter()):
    passed = probe()
    assert passed["diagnosis"]["status"] == "passed"
    assert "memory" not in passed["diagnosis"]
    hold = True
    with ThreadPoolExecutor(max_workers=2) as worker:
        paused = worker.submit(probe)
        try:
            assert entered.wait(5)
            revoked = worker.submit(call, {**view, "name": "worklog_panel_close", "arguments": {}})
            assert revoked.result(timeout=5)["structuredContent"]["state"] == "ready"
        finally:
            release.set()
        assert paused.result(timeout=5)["code"] == "stale_view"
    assert probe()["code"] == "stale_view"
assert requested == ["submitted", "submitted"]
"""
        databases = [proj[0] / ".worklog/worklog.sqlite3" for proj in (self.a, self.b)]
        shared = self.home / ".local/share/worklog"

        def snapshots():
            files = [*databases, shared / "memory-runtime.json", shared / "schedule.json",
                     *sorted((shared / "memory").rglob("*"))]
            return {path: path.read_bytes() if path.is_file() else None for path in files}

        before = snapshots()
        result = subprocess.run([sys.executable, "-B", "-c", payload, str(self.scripts), RUNTIME_BATCH, window],
                                env=self.env, check=False, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(snapshots(), before)

    def test_create_lookup_preserves_original_result_after_current_task_changes(self):
        create = self.dashboard_create()
        first = self.ready(self.submit(create))
        self.ready(self.write("dsh", "project", self.a, "task-start", first["task"]))
        database = self.a[0] / ".worklog/worklog.sqlite3"
        # There is no public rename command yet. Change only the current task, preserving the creation event.
        with sqlite3.connect(database) as conn:
            conn.execute("UPDATE tasks SET title = ? WHERE task_id = ?", ("Renamed after creation", first["task"]["id"]))
        current = self.cli(self.a[0], "task-get", first["task"]["id"])["result"]
        self.assertEqual(current["title"], "Renamed after creation")
        self.assertEqual(current["status"], "IN_PROGRESS")
        state = self.snapshot()
        self.assertEqual(self.submit({**create, "mode": "lookup"}), first)
        self.assertEqual(self.snapshot(), state)

    def test_restore_and_same_path_replacement_invalidate_the_view(self):
        root, identity = self.a
        database = root / ".worklog/worklog.sqlite3"
        marker = database.with_name("restore-state.json")
        saved = self.dashboard_create()
        first = self.ready(self.submit(saved))
        old = self.dashboard_create()
        marker.write_text(json.dumps({**identity, "restore_version": str(uuid4()), "state": "ready"}))
        before = self.snapshot()
        self.assertEqual(self.submit(old)["code"], "stale_view")
        self.assertEqual(self.submit({**saved, "mode": "lookup"})["code"], "stale_view")
        reopened = self.dashboard_create()["taskViewId"]
        self.assertEqual(self.submit({**saved, "mode": "lookup", "taskViewId": reopened,
                                      "originalTaskViewId": saved["taskViewId"]}), first)
        self.assertEqual(self.snapshot(), before)
        request = self.dashboard_create()
        replacement = database.with_name("replacement.sqlite3")
        shutil.copy2(database, replacement)
        os.replace(replacement, database)
        self.assertEqual(self.submit(request)["code"], "stale_view")
        self.assertEqual(self.snapshot(), before)
        refreshed = self.ready(self.submit(self.dashboard_create()))
        self.assertNotEqual(refreshed["task"]["id"], first["task"]["id"])

    def test_duplicate_project_registration_invalidates_old_dashboard_view(self):
        create = self.dashboard_create()
        copy = self.home / "AlphaCopy"
        shutil.copytree(self.a[0], copy)
        with sqlite3.connect(copy / ".worklog/worklog.sqlite3") as connection:
            connection.execute("PRAGMA user_version = 4")
        self.cli(copy, "projects", "register")
        before = self.snapshot()
        copied_before = self.cli(copy, "snapshot")
        self.assertEqual(self.submit(create)["code"], "stale_view")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.cli(copy, "snapshot"), copied_before)

        # A missing database may remain in the registry after a manual move.
        (copy / ".worklog/worklog.sqlite3").unlink()
        first = self.ready(self.submit(create))
        self.assertEqual(self.task(self.a, first["task"]["id"])["status"], "TODO")
        self.assertEqual(self.cli(self.b[0], "snapshot"), before[1])

    def test_duplicate_project_registration_during_actual_project_lock_wait_rejects(self):
        create = self.dashboard_create()
        copy = self.home / "AlphaCopy"
        shutil.copytree(self.a[0], copy)
        copied_before = self.cli(copy, "snapshot")
        self.assert_rejected_after_lock_wait(create, lambda: self.cli(copy, "projects", "register"))
        self.assertEqual(self.cli(copy, "snapshot"), copied_before)

    def test_restore_change_during_actual_project_lock_wait_rejects(self):
        def replace_restore_version():
            database = self.a[0] / ".worklog/worklog.sqlite3"
            database.with_name("restore-state.json").write_text(json.dumps({
                **self.a[1], "restore_version": str(uuid4()), "state": "ready",
            }))

        self.assert_rejected_after_lock_wait(self.dashboard_create(), replace_restore_version)

    def test_sidebar_keeps_project_until_its_own_close_and_reopen(self):
        open_name, write_name = "open_worklog_codex_panel", "mutate_worklog_task"
        root = str(self.a[0])
        view = self.new_view("dsh", "project", directory=root)
        original = self.ready(self.bridge("dsh", "project", open_name, {}, view=view, directory=root))
        self.assertEqual(original["path"], root)
        self.assertEqual({p["id"] for p in original["projectChoices"]},
                         {self.a[1]["project_id"], self.b[1]["project_id"]})
        # A later chat change cannot relink the panel, including when the host sends another directory.
        with_other_directory = self.bridge("dsh", "project", open_name, {}, self.b, view=view)
        self.assertEqual(with_other_directory["path"], root)
        args = {"command": "task-create", "taskViewId": view,
                "request": {"operation_id": str(uuid4()), "title": "Original sidebar"}}
        saved = self.ready(self.bridge("dsh", "project", write_name, args, self.b, view=view))
        self.assertEqual(self.task(self.a, saved["task"]["id"])["status"], "TODO")
        self.assertEqual(self.bridge("dsh", "project", write_name, {**args, "mode": "lookup"},
                                     self.a, view=view), saved)
        delayed = {**args, "request": {**args["request"], "operation_id": str(uuid4())}}

        def switch_while_waiting():
            self.ready(self.bridge("dsh", "project", "worklog_panel_close", {}, view=view))
            beta_id = self.new_view("dsh", "project")
            chooser = self.bridge("dsh", "project", open_name, {}, view=beta_id)
            self.assertEqual(chooser["state"], "project_required")
            selected = self.ready(self.bridge("dsh", "project", open_name,
                                              {"projectId": self.b[1]["project_id"]}, view=beta_id))
            self.assertEqual(selected["path"], str(self.b[0]))

        self.assert_rejected_after_lock_wait(delayed, switch_while_waiting, client="dsh", surface="project")
        self.assertEqual(self.bridge("dsh", "project", open_name, {}, self.a, view=view)["code"], "stale_view")
        self.assertEqual(self.bridge("dsh", "project", "worklog_panel_open", {}, self.a, view=view)["code"], "stale_view")
        reopened = self.new_view("dsh", "project", directory=root)
        self.ready(self.bridge("dsh", "project", open_name, {}, self.a, view=reopened))
        lookup = {**args, "mode": "lookup", "taskViewId": reopened, "originalTaskViewId": view}
        self.assertEqual(self.bridge("dsh", "project", write_name, lookup, self.a, view=reopened), saved)
        self.assertEqual(self.bridge("dsh", "project", write_name, delayed, self.a, view=view)["code"], "stale_view")
        self.assertEqual(self.bridge("dsh", "project", write_name, delayed, self.a, view=reopened)["code"], "stale_view")
        self.assertNotEqual(view, reopened)

    def assert_rejected_after_lock_wait(self, args, while_waiting, **binding):
        request = {"runtimeBatch": RUNTIME_BATCH, "client": "opencode", "surface": "dashboard",
                   "name": "mutate_worklog_task", "arguments": args, "panelViewId": args["taskViewId"], **binding}
        database = self.a[0] / ".worklog/worklog.sqlite3"
        attempted = self.home / "attempted-lock"
        script = """
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from panel_bridge import call
import task_actions
connect = task_actions.connect
attempted = Path(sys.argv[2])

def tracked_connect(path, mode):
    db = connect(path, mode)
    def trace(statement):
        if statement == "BEGIN IMMEDIATE":
            attempted.touch()
    db.set_trace_callback(trace)
    return db

task_actions.connect = tracked_connect
print(json.dumps(call(json.load(sys.stdin))))
"""
        before = self.snapshot()
        db = sqlite3.connect(database)
        db.execute("BEGIN IMMEDIATE")
        proc = subprocess.Popen([sys.executable, "-B", "-c", script, str(self.scripts), str(attempted)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self.env, text=True)
        try:
            proc.stdin.write(json.dumps(request))
            proc.stdin.close()
            deadline = time.monotonic() + 3
            while not attempted.exists() and time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.01)
            self.assertTrue(attempted.exists(), "Request did not reach the already-held project write lock.")
            self.assertIsNone(proc.poll())
            while_waiting()
            db.commit()
            self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
            self.assertEqual(json.load(proc.stdout)["structuredContent"]["code"], "stale_view")
            self.assertEqual(self.snapshot(), before)
        finally:
            db.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def test_schema_four_and_blank_title_reject_without_writing(self):
        create = self.dashboard_create()
        before = self.snapshot()
        self.assertEqual(self.submit({**create, "request": {**create["request"], "title": "   "}})["code"],
                         "invalid_input")
        self.assertEqual(self.snapshot(), before)
        database = self.a[0] / ".worklog/worklog.sqlite3"
        with sqlite3.connect(database) as conn:
            conn.execute("PRAGMA user_version = 4")
        original = database.read_bytes()
        self.assertEqual(self.submit(create)["code"], "unsupported_schema")
        self.assertEqual(database.read_bytes(), original)

    def test_agy_reads_existing_reports_without_registering_a_scheduler_and_writes_selected_project(self):
        dashboard = self.ready(self.bridge("agy", "dashboard", "open_worklog_dashboard", {}))
        self.assertEqual({p["id"] for p in dashboard["projects"]}, {self.a[1]["project_id"], self.b[1]["project_id"]})
        self.assertIn("days", dashboard["daily"])
        self.assertIn("weeks", dashboard["weekly"])
        self.assertNotIn("schedule", dashboard)
        self.assertFalse(list(self.home.rglob("schedule.json")))
        for project in (self.a, self.b):
            self.ready(self.write("agy", "project", project, "task-create", title=project[0].name))
        alpha = self.card("agy", self.a)
        beta = self.card("agy", self.b)
        self.assertEqual((alpha["number"], beta["number"]), ("T001", "T001"))
        self.assertNotEqual(alpha["id"], beta["id"])
        self.ready(self.write("agy", "project", self.a, "task-add-tags", alpha, tags=["客户"]))
        self.assertEqual(self.task(self.a, "T001")["tags"], ["客户"])
        self.assertEqual(self.task(self.b, "T001")["tags"], [])

    def test_two_clients_write_all_operations_with_identity_and_revision_guards(self):
        for client, project in (("dsh", self.a), ("opencode", self.b)):
            with self.subTest(client=client):
                task = self.ready(self.write(client, "dashboard", project, "task-create", title=client))["task"]
                self.assertEqual(task["number"], "T001")
                task = self.ready(self.write(client, "project", project, "task-start", task))["task"]
                older = task
                task = self.ready(self.write(client, "dashboard", project, "task-set-priority", task, priority="p1"))["task"]
                self.assertEqual(self.task(project, "T001")["priority"], "p1")
                self.assertEqual(self.card(client, project)["priority"], "p1")
                failure = self.write(client, "project", project, "task-set-priority", older, priority=None)
                self.assertEqual(failure["code"], "revision_conflict")
                task = self.ready(self.write(client, "project", project, "task-set-priority", task, priority=None))["task"]
                self.assertIsNone(self.card(client, project)["priority"])
                self.assertIsNone(self.task(project, "T001")["priority"])
                request = self.task(project, task["id"])
                block = self.ready(self.write(
                    client, "project", project, "blocker-set", task,
                    expected_context_position=request["context_position"], blocked_work="Wait", unblock_condition="Ready",
                ))
                self.assertEqual(self.card(client, project)["status"], "BLOCKED")
                request = self.task(project, task["id"])
                self.ready(self.write(
                    client, "dashboard", project, "blocker-resolve", self.card(client, project),
                    expected_context_position=request["context_position"],
                    blocker_id=block["records"][0]["record_id"], outcome_md="Ready",
                ))
                self.assertEqual(self.card(client, project)["status"], "IN_PROGRESS")
                task = self.ready(self.write(client, "project", project, "task-pause", self.card(client, project)))["task"]
                pause = self.task(project, task["id"])
                block = self.ready(self.write(client, "project", project, "blocker-set", task,
                    expected_context_position=pause["context_position"], blocked_work="Pause blocker",
                    unblock_condition="Test-ready"))
                card = self.card(client, project)
                self.assertTrue(card["blocked"])
                self.assertEqual(card["status"], "PAUSED")
                pause = self.task(project, task["id"])
                self.ready(self.write(client, "project", project, "blocker-resolve", card,
                    expected_context_position=pause["context_position"], blocker_id=block["records"][0]["record_id"],
                    outcome_md="Test-ready"))
                self.assertEqual(self.card(client, project)["status"], "PAUSED")
                task = self.ready(self.write(client, "dashboard", project, "task-resume", self.card(client, project)))["task"]
                record = self.cli(project[0], "record", request={
                    "operation_id": str(uuid4()), **project[1], "scope": "TASK", "task_id": task["id"],
                    "expected_revision": task["revision"], "expected_context_position": self.task(project, task["id"])["context_position"],
                    "records": [{"kind": "PROGRESS", "summary": "Validated", "body_md": "Validated",
                                 "details": {"processed_scope": ["Checks"], "impacts": []}}],
                })
                evidence = [{"type": "RECORD", "target_record_id": record["result"]["records"][0]["record_id"]}]
                task = self.card(client, project)
                self.ready(self.write(client, "dashboard", project, "task-complete", task,
                                      completed_scope="Checks", evidence=evidence))
                self.assertEqual(self.task(project, "T001")["status"], "DONE")
                self.assertEqual(self.card(client, project)["status"], "DONE")
                archived = self.ready(self.write(client, "project", project, "task-archive",
                                                  self.card(client, project)))["task"]
                priority = self.ready(self.write(client, "project", project, "task-set-priority",
                                                  archived, priority="p1"))["task"]
                self.assertTrue(self.task(project, "T001")["archived"])
                self.assertEqual(self.task(project, "T001")["priority"], "p1")
                reopened = self.ready(self.write(client, "project", project, "task-reopen", priority,
                                                  reason="Run another validation"))["task"]
                self.assertEqual(reopened["status"], "TODO")
                self.assertFalse(self.task(project, "T001")["archived"])

        a, b = self.card("dsh", self.a), self.card("opencode", self.b)
        self.assertNotEqual(a["id"], b["id"])
        error = self.write("dsh", "project", self.b, "task-set-priority", a, priority="p0")
        self.assertEqual(error["code"], "task_not_found")
        self.assertEqual(self.card("dsh", self.a), a)
        self.assertEqual(self.card("opencode", self.b), b)

    def test_packaged_bridge_binds_material_requests_to_surface_project_and_span(self):
        for client, project, other in (("dsh", self.a, self.b), ("opencode", self.b, self.a)):
            task = self.ready(self.write(client, "dashboard", project, "task-create", title=client))["task"]
            task = self.ready(self.write(client, "project", project, "task-start", task))["task"]
            address = f"https://example.test/{client}?a=1&b=%2B#fragment"
            self.cli(project[0], "record", request={
                "operation_id": str(uuid4()), **project[1], "scope": "TASK", "task_id": task["id"],
                "expected_revision": task["revision"], "expected_context_position": self.task(project, task["id"])["context_position"],
                "records": [{"kind": "PROGRESS", "summary": "Material fixture", "body_md": f"🧪 {address}",
                             "details": {"processed_scope": ["Checks"], "impacts": []}}],
            })
            for surface in ("dashboard", "project"):
                with self.subTest(client=client, surface=surface):
                    bound = {"taskId": task["id"]}
                    if surface == "dashboard":
                        bound["projectId"] = project[1]["project_id"]
                    detail = self.ready(self.bridge(client, surface, "read_worklog_task_sections", bound, project))
                    material, = detail["materials"]
                    self.assertEqual(material["address"], address)
                    args = {**bound, **material["sources"][0], "dataGeneration": project[1]["data_generation"],
                            "action": "copy-path"}
                    for changes, code in (({}, "material_invalid_action"),
                                          ({"dataGeneration": other[1]["data_generation"]}, "project_mismatch"),
                                          ({"start": args["start"] + 1}, "material_mismatch"),
                                          ({"action": "other"}, "invalid_input"),
                                          ({"projectId": other[1]["project_id"]}, "project_mismatch")):
                        failure = self.bridge(client, surface, "access_worklog_material", {**args, **changes}, project)
                        self.assertEqual((failure["state"], failure["code"]), ("unavailable", code))
                    self.assertEqual(self.bridge(client, surface, "access_worklog_material", args, project)["code"],
                                     "material_invalid_action")

    def test_packaged_update_tools_share_settings_and_strict_arguments_across_clients_and_surfaces(self):
        status, check, setting = (
            "read_worklog_update_status", "run_worklog_update_check", "set_worklog_update_auto",
        )
        detail = "open_worklog_update_detail"
        # A local CLI without Skill metadata is discovered as an unknown channel.
        # Manual checks can classify it without querying a live release.
        (self.scripts.parent / "SKILL.md").unlink()
        initial = self.ready(self.bridge("dsh", "dashboard", status, {}))
        self.assertTrue(initial["auto_enabled"])
        row, = initial["installations"]
        self.assertEqual((row["component"], row["status"]), ("cli", "pending"))
        version = json.loads((self.scripts / "release-version.json").read_text())["version"]
        self.assertEqual(row["installed_version"], version)
        self.assertIsNotNone(row["next_auto_check_at"])
        self.assertNotIn("evidence", row)
        self.assertNotIn(str(self.home), json.dumps(initial))

        self.assertFalse(self.ready(self.bridge("dsh", "project", setting, {"enabled": False}, self.a))["auto_enabled"])
        self.assertEqual(self.bridge("opencode", "dashboard", check, {"trigger": "auto"})["state"], "disabled")
        manual = self.bridge("opencode", "project", check, {"trigger": "manual"}, self.b)
        self.assertEqual((manual["state"], manual["auto_enabled"]), ("checked", False))
        checked, = manual["installations"]
        self.assertEqual((checked["installation_id"], checked["status"]), (row["installation_id"], "manual"))
        self.assertIsNotNone(checked["last_success_at"])
        self.assertEqual(checked["last_success_status"], "manual")
        self.assertIsNone(checked["next_auto_check_at"])
        self.assertEqual(self.ready(self.bridge("dsh", "dashboard", status, {}))["installations"], [checked])

        for client, surface, project in (("dsh", "project", self.a), ("opencode", "dashboard", None)):
            for name, args in (
                (status, None), (status, {"directory": str(self.home)}), (check, {}), (check, {"trigger": "weekly"}),
                (check, {"trigger": "manual", "path": str(self.home)}), (setting, {"enabled": 1}),
                (setting, {"enabled": "false"}), (setting, {"enabled": True, "projectId": "local"}),
                (detail, {}),
            ):
                with self.subTest(client=client, surface=surface, name=name, args=args):
                    self.assertEqual(self.bridge(client, surface, name, args, project)["code"], "invalid_input")
        self.assertTrue(self.ready(self.bridge("opencode", "dashboard", setting, {"enabled": True}))["auto_enabled"])
        after = self.ready(self.bridge("dsh", "project", status, {}, self.a))
        self.assertTrue(after["auto_enabled"])
        self.assertEqual(after["installations"][0]["last_success_at"], checked["last_success_at"])

if __name__ == "__main__":
    unittest.main()
