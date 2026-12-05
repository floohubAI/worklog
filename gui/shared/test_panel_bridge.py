"""Run the shared operation bridge from the installed Skill against two projects."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from package_skill import build_package


class PanelBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="worklog-adapters-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = {**os.environ, "HOME": str(self.home)}
        with ZipFile(build_package(self.home)) as archive:
            archive.extractall(self.home / ".agents/skills")
        self.scripts = self.home / ".agents/skills/worklog/scripts"
        self.a = self.make_project("Alpha")
        self.b = self.make_project("Beta")

    def invoke(self, script, *args, request=None):
        report = subprocess.run(
            [sys.executable, "-B", str(self.scripts / script), *map(str, args)],
            input=json.dumps(request), env=self.env, text=True, capture_output=True, check=False,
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

    def bridge(self, client, surface, name, arguments, project=None):
        binding = {} if surface == "dashboard" or project is None else {"sessionId": project[0].name, "directory": str(project[0])}
        return self.invoke("panel_bridge.py", request={
            "runtimeBatch": "worklog-schema5-v10", "client": client, "surface": surface, "name": name, "arguments": arguments, **binding,
        })["structuredContent"]

    def write(self, client, surface, project, command, task=None, **fields):
        ref = {} if task is None else {"task_id": task["id"], "expected_revision": task["revision"]}
        args = {"command": command, "request": {
            "operation_id": str(uuid4()), **project[1], **ref, **fields,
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
                task = self.ready(self.write(client, "dashboard", project, "task-resume", task))["task"]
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
        self.assertFalse(initial["detail_available"])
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
            unavailable = self.bridge(client, surface, detail, {}, project)
            self.assertEqual((unavailable["state"], unavailable["code"]), ("unavailable", "update_detail_unavailable"))
            for name, args in (
                (status, None), (status, {"directory": str(self.home)}), (check, {}), (check, {"trigger": "weekly"}),
                (check, {"trigger": "manual", "path": str(self.home)}), (setting, {"enabled": 1}),
                (setting, {"enabled": "false"}), (setting, {"enabled": True, "projectId": "local"}),
                (detail, {"url": "https://example.invalid"}), (detail, {"command": "open"}),
            ):
                with self.subTest(client=client, surface=surface, name=name, args=args):
                    self.assertEqual(self.bridge(client, surface, name, args, project)["code"], "invalid_input")
        self.assertTrue(self.ready(self.bridge("opencode", "dashboard", setting, {"enabled": True}))["auto_enabled"])
        after = self.ready(self.bridge("dsh", "project", status, {}, self.a))
        self.assertTrue(after["auto_enabled"])
        self.assertEqual(after["installations"][0]["last_success_at"], checked["last_success_at"])

if __name__ == "__main__":
    unittest.main()
