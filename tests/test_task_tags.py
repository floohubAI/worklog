from test_context import SeededContextCase, source_at
from test_task_lifecycle_upgrade import CONTEXT_FILES


class TaskTagsTest(SeededContextCase):
    def change(self, command, op, task, tags, **options):
        return self.write(command, op, self.identity, task_id=task["number"],
                          expected_revision=task["revision"], tags=tags, **options)

    def test_tag_history_is_frozen_and_retries_return_the_original_receipt(self):
        first = self.call("snapshot")["result"]
        self.assertEqual(first["tasks"][0]["tags"], [])
        names = ["#售前", "＃客户A", "售前", "x_1-2", "e\u0301"]
        added = self.change("task-add-tags", "add", self.task, names)
        tagged = added["result"]["task"]
        self.assertEqual(tagged["tags"], ["售前", "客户A", "x_1-2", "e\u0301"])
        self.assertEqual(self.call("task-get", "T001")["result"]["tags"], tagged["tags"])
        self.assertEqual(self.task_context()["task"]["tags"], tagged["tags"])
        removed = self.change("task-remove-tags", "remove", tagged, ["售前", "未使用"])
        remaining = ["客户A", "x_1-2", "e\u0301"]
        self.assertEqual(removed["result"]["task"]["tags"], remaining)
        self.assertEqual(self.change("task-add-tags", "add", self.task, names), added)
        self.assertEqual(self.change("task-remove-tags", "remove", tagged, ["售前", "未使用"]), removed)
        self.change("task-remove-tags", "late", self.task, ["售前"], error="revision_conflict")
        self.change("task-add-tags", "add", self.task, ["其他"], error="operation_conflict")
        self.assertEqual(self.call("snapshot")["result"]["tasks"][0]["tags"], remaining)
        args = ("changes", "--project-id", self.identity["project_id"],
                "--data-generation", self.identity["data_generation"], "--limit", "1")
        page = self.call(*args, "--after", str(first["watermark"]))["result"]
        self.assertTrue(page["has_more"])
        self.assertEqual(page["changes"][0]["task"]["tags"], tagged["tags"])
        next_page = self.call(*args, "--after", str(page["next_after"]))["result"]
        self.assertFalse(next_page["has_more"])
        self.assertEqual(next_page["changes"][0]["task"]["tags"], remaining)

    def test_repeating_a_name_with_new_operation_keeps_one_association_and_one_revision_per_write(self):
        first = self.change("task-add-tags", "first", self.task, ["售前"])["result"]["task"]
        second = self.change("task-add-tags", "second", first, ["＃售前"])["result"]["task"]
        self.assertEqual(second["revision"], first["revision"] + 1)
        self.assertEqual(second["tags"], ["售前"])
        self.assertEqual(self.change("task-add-tags", "second", first, ["＃售前"])["result"]["task"], second)

    def test_full_name_or_filter_precedes_paging_and_composes_with_priority_and_status(self):
        for index, (name, priority, tags) in enumerate((
            ("A", "p1", ["客户A", "售前"]), ("B", "p1", ["计划"]), ("C", "p0", ["计划"]),
            ("D", "p1", ["客户"]), ("E", "p1", []),
        )):
            self.write("task-create", f"new-{index}", self.identity, title=name, priority=priority, tags=tags)
        args = ("summaries", "--type", "task", "--priority", "p1", "--status", "TODO", "--limit", "1")
        first = self.call(*args, "--tag", "客户A", "--tag", "计划")["result"]
        second = self.call(*args, "--tag", "#计划", "--tag", "＃客户A", "--cursor", first["next_cursor"])["result"]
        self.assertEqual({row["title"] for row in first["items"] + second["items"]}, {"A", "B"})
        self.assertIsNone(second["next_cursor"])
        self.call(*args, "--tag", "售前", "--cursor", first["next_cursor"], error="invalid_input")
        self.assertEqual(self.call(*args, "--tag", "客户")["result"]["items"][0]["title"], "D")
        self.call("summaries", "--type", "record", "--tag", "客户", error="invalid_input")

    def test_schema_four_accepts_ordinary_reads_but_tag_operations_require_an_upgrade(self):
        old = source_at("45886c60a847f98b5d190523a9ab9db7d18bf231", self.root / "schema4-cli", CONTEXT_FILES + (
            "schema_lifecycle.sql", "schema_v4.sql", "worklog_projects.py", "worklog_release.py", "release-version.json",
        ))
        project = self.root / "schema4-project"
        project.mkdir()
        identity = self.call("init", cli=old, project=project, data={"name": "schema 4 合成库"})
        self.write("task-create", "base", identity, cli=old, project=project, title="旧任务")
        before = self.call("snapshot", project=project)
        self.assertNotIn("tags", before["result"]["tasks"][0])
        for command in ("task-add-tags", "task-remove-tags"):
            self.write(command, "blocked", identity, project=project, task_id="T001",
                       expected_revision=1, tags=["测试"], error="upgrade_required")
        self.write("task-create", "blocked", identity, project=project, title="旧库", tags=[], error="upgrade_required")
        self.call("summaries", "--type", "task", "--tag", "测试", project=project, error="upgrade_required")
        self.assertEqual(self.call("snapshot", project=project), before)

    def test_invalid_batch_is_atomic_and_wrong_project_cannot_change_same_number(self):
        before = self.call("snapshot")
        for invalid in (["有效", "#"], ["bad tag"], ["a/b"], [9], [], "a"):
            self.change("task-add-tags", "invalid", self.task, invalid, error="invalid_input")
        self.write("task-create", "bad-create", self.identity, title="不会保存", tags=["a", "."],
                   error="invalid_input")
        self.assertEqual(self.call("snapshot"), before)
        other = self.root / "Beta"
        other.mkdir()
        beta = self.call("init", project=other, data={"name": "Beta"})
        self.write("task-create", "beta", beta, project=other, title="Beta", tags=["同名"])
        self.write("task-add-tags", "wrong", self.identity, project=other, task_id="T001",
                   expected_revision=1, tags=["误写"], error="project_mismatch")
        self.assertEqual(self.call("task-get", "T001", project=other)["result"]["tags"], ["同名"])
        self.assertEqual(self.call("snapshot"), before)
