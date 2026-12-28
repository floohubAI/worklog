"""T043 V2 record contract through the actual CLI and isolated schema 5 projects."""
from contextlib import closing
from unittest.mock import patch

from test_context import ContextCase
from worklog_context import add_record
from worklog_store import connect, task_row, timestamp


class RecordBatchTest(ContextCase):
    markers = {"CODEX_THREAD_ID": "t043-codex-main", "CODEX_SESSION_ID": "t043-codex-root"}

    def setUp(self):
        super().setUp()
        self.identity = self.call("init", data={"name": "T043 V2 合成项目"})
        for number in range(1, 10):
            self.write("task-create", f"setup-{number}", self.identity, title=f"T043 sample {number}")
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            task = task_row(db, "T008", allow_number=True)
            with patch("worklog_context.uid", return_value="B001"):
                add_record(db, "TASK", task, (None, None, None), {
                    "kind": "BLOCKER", "summary": "等待接口联调", "body_md": "等待接口联调。",
                    "details": {"blocked_work": "接口联调", "unblock_condition": "联调通过", "status": "OPEN"},
                }, [], timestamp())

    def chat(self, command, data=None, *, markers=None, error=None):
        markers = self.markers if markers is None else markers
        return self.call("--chat", command, data=data or {}, markers=markers, error=error)

    def payload(self):
        eighth = self.chat("task_get", {"task": "T008"})["result"]
        ninth = self.chat("task_get", {"task": "T009"})["result"]
        tasks = []
        for number, view in zip(("T008", "T009"), (eighth, ninth)):
            tasks.append({"task": number, "expected_revision": view["task"]["revision"],
                          "expected_context_position": view["task"]["context_position"]})
        tasks[0]["records"] = [
            {"ref": "p1", "type": "PROGRESS", "action": "add", "content": "接口联调通过",
             "details": {"processed_scope": ["接口联调"], "impacts": []}},
            {"type": "BLOCKER", "action": "resolve", "target": "B001",
             "outcome": "联调通过，阻塞解除", "evidence": ["p1"]},
        ]
        tasks[1]["records"] = [{"type": "TODO", "action": "add", "content": "准备测试环境"}]
        return {"scope": "TASK", "authorization": "explicit_request", "read_token": eighth["read_token"], "tasks": tasks}

    def counts(self):
        with closing(connect(self.db, "ro")) as db:
            return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                         for table in ("context_records", "context_operations", "changes"))

    def test_two_saved_items_replay_and_other_session_lookup(self):
        before = self.counts()
        payload = self.payload()
        (self.project / "report.txt").write_text("联调结果", encoding="utf-8")
        read = self.chat("task_get", {"task": "T008", "files": ["report.txt"]})["result"]
        progress_input = payload["tasks"][0]["records"][0]
        impact = {"target_type": "FILE", "target": "report.txt", "effect": "记录联调结果"}
        progress_input["details"]["impacts"] = [impact]
        progress_input["evidence"] = [
            {"type": "FILE", "path": "report.txt", "file_version": read["file_versions"]["report.txt"]},
        ]
        self.assertEqual(self.chat("followup_get")["result"]["reason"], "disabled")
        self.assertEqual(self.counts(), before)
        result = self.chat("record_write", payload)["result"]
        self.assertEqual(result["status"], "saved", result)
        first, second = result["items"]
        self.assertEqual(first["events"], ["task-blockers"])
        self.assertEqual(first["replaces"], ["B001"])
        progress = first["records"][0]
        self.assertEqual(first["evidence"], [progress])
        saved_progress = self.chat("record_get", {"record_id": progress})["result"]
        self.assertEqual(saved_progress["details"]["impacts"], [impact])
        self.assertEqual(saved_progress["refs"], [{"type": "FILE", "path": "report.txt", "availability": "AVAILABLE"}])
        self.assertEqual(second["events"], [])
        after = self.counts()
        self.assertEqual(tuple(b - a for a, b in zip(before, after)), (3, 2, 1))
        self.assertEqual(self.chat("record_write", {**payload, "operation_id": result["operation_id"]})["result"], result)
        self.assertEqual(self.chat("record_write", payload)["result"], result)
        self.assertEqual(self.chat("operation_get", {"operation_id": result["operation_id"]},
                                   markers={"CODEX_THREAD_ID": "new-session"})["result"], result)
        by_task = self.chat("operation_get", {"task": "T009", "record_type": "TODO"})["result"]
        self.assertEqual(by_task, result)
        self.assertEqual(self.chat("followup_get")["result"]["reason"], "disabled")
        self.assertEqual(self.counts(), after)

    def test_conflict_and_invalid_local_ref_roll_back_independent_item(self):
        for conflicting_record in (True, False):
            with self.subTest(record_conflict=conflicting_record):
                payload = self.payload()
                if conflicting_record:
                    with closing(connect(self.db, "rw")) as db, db:
                        db.execute("BEGIN IMMEDIATE")
                        task = task_row(db, "T008", allow_number=True)
                        add_record(db, "TASK", task, (None, None, None), {
                            "kind": "BLOCKER", "summary": "更新后的事项", "body_md": "需补验另一接口。",
                            "details": {"blocked_work": "接口联调", "unblock_condition": "补验通过", "status": "OPEN"},
                            "replaces_id": "B001",
                        }, [], timestamp())
                else:
                    payload["tasks"][0]["records"][1]["evidence"] = ["not-defined"]
                    payload["tasks"][1]["records"][0]["content"] = "准备单独回归测试环境"
                before = self.counts()
                result = self.chat("record_write", payload)["result"]
                self.assertEqual([item["status"] for item in result["items"]], ["failed", "saved"], result)
                self.assertFalse(result["items"][0]["committed"])
                lookup = self.chat("operation_get", {"operation_id": result["operation_id"]})["result"]
                self.assertEqual(lookup["items"][0], {"index": 1, "status": "unknown"})
                self.assertEqual(tuple(b - a for a, b in zip(before, self.counts())), (1, 1, 0))

    def test_record_input_errors_locate_the_field_and_roll_back_only_the_failed_task(self):
        record_path = "tasks[0].records[1]"
        impact = {"target_type": "SCOPE", "target": "接口", "effect": "记录联调结果"}
        for name, fields, expected in (
            ("refs", {"refs": []}, {"path": record_path, "missing": [], "unknown": ["refs"]}),
            ("impacts", {"details": {"processed_scope": ["接口"], "impacts": [impact, "report.txt"]}},
             {"path": f"{record_path}.details.impacts[1]"}),
            ("effect", {"details": {"processed_scope": ["接口"], "impacts": [impact, {**impact, "effect": ""}]}},
             {"path": f"{record_path}.details.impacts[1].effect"}),
        ):
            with self.subTest(field=name):
                payload = self.payload()
                first, second = payload["tasks"]
                first["records"].insert(1, {
                    "type": "PROGRESS", "action": "add", "content": "验证输入错误",
                    "details": {"processed_scope": ["接口"]}, **fields,
                })
                second["records"][0]["content"] = f"验证 {name} 失败时仍保存本任务"
                before = self.counts()

                result = self.chat("record_write", payload)["result"]
                failed, saved = result["items"]
                self.assertEqual((result["status"], failed["status"], failed["reason"], failed["committed"]),
                                 ("incomplete", "failed", "invalid_input", False))
                self.assertEqual(failed["index"], 1)
                self.assertEqual(failed.get("details"), expected)
                self.assertEqual(saved["status"], "saved")
                self.assertEqual(tuple(b - a for a, b in zip(before, self.counts())), (1, 1, 0))
                stored = self.chat("record_get", {"record_id": saved["records"][0]})["result"]
                self.assertEqual(stored["summary"], second["records"][0]["content"])

    def test_project_record_input_error_locates_the_missing_impact_field(self):
        read = self.chat("followup_get")["result"]
        before = self.counts()
        result = self.chat("record_write", {
            "scope": "PROJECT", "authorization": "explicit_request", "read_token": read["read_token"],
            "records": [{
                "type": "PROGRESS", "action": "add", "content": "完成项目联调",
                "details": {"processed_scope": ["项目联调"],
                            "impacts": [{"target_type": "SCOPE", "target": "项目联调"}]},
            }],
        })["result"]
        failed, = result["items"]
        self.assertEqual((failed["status"], failed["reason"], failed["committed"]),
                         ("failed", "invalid_input", False))
        self.assertEqual(failed.get("details"), {
            "path": "records[0].details.impacts[0]", "missing": ["effect"], "unknown": [],
        })
        self.assertEqual(self.counts(), before)

    def test_missing_or_conflicting_source_keeps_reads_and_never_writes(self):
        payload = self.payload()
        before = self.counts()
        for flags in ({}, {"CODEX_THREAD_ID": " "}, {**self.markers, "DSH_SESSION_ID": "dsh"}):
            self.assertIsNone(self.chat("task_get", {"task": "T008"}, markers=flags)["result"]["read_token"])
            self.assertEqual(self.chat("record_write", payload, markers=flags)["result"]["status"], "unsaved_draft")
        self.chat("record_write", payload, markers={"CODEX_THREAD_ID": "other"}, error="work_directory_changed")
        self.assertEqual(self.counts(), before)

    def test_orphan_event_and_changed_file_are_not_reported_as_saved(self):
        source_file = self.project / "report.txt"
        source_file.write_text("first")
        data = self.payload()
        read = self.chat("task_get", {"task": "T008", "files": ["report.txt"]})["result"]
        data["tasks"][0]["records"][0]["evidence"] = [
            {"type": "FILE", "path": "report.txt", "file_version": read["file_versions"]["report.txt"]},
        ]
        source_file.write_text("changed")
        outcome = self.chat("record_write", data)["result"]
        self.assertEqual([item["status"] for item in outcome["items"]], ["failed", "saved"])
        payload = self.payload()
        payload["tasks"][1]["records"][0]["content"] = "准备第二套测试环境"
        result = self.chat("record_write", payload)["result"]
        self.assertEqual(result["status"], "saved", result)
        with closing(connect(self.db, "rw")) as db:
            db.execute("DELETE FROM context_operations WHERE operation_id = ?", (result["items"][0]["receipt_id"],))
        self.chat("operation_get", {"operation_id": result["operation_id"]}, error="operation_evidence_damaged")

    def test_fresh_versions_after_lost_response_do_not_repeat_the_delegation(self):
        first = self.chat("record_write", self.payload())["result"]
        before = self.counts()
        payload = self.payload()
        payload["tasks"][1]["task"] = self.chat("task_get", {"task": "T009"})["result"]["task"]["task_id"]
        replay = self.chat("record_write", payload)["result"]
        self.assertEqual(replay, first)
        self.assertEqual(self.counts(), before)

    def test_only_authorized_source_keeps_private_project_reads(self):
        other = self.root / "other"
        other.mkdir()
        identity = self.call("init", project=other, data={"name": "Other"})
        self.write("task-create", "other-task", identity, project=other, title="Other task")
        self.call("--project", str(other), "context", "--task", "T001",
                  markers=self.markers, error="invalid_followup_source")
        self.call("--project", str(other), "--chat", "task_get", data={"task": "T001"},
                  markers=self.markers, error="project_mismatch")
