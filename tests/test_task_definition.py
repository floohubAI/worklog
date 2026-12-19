from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Event

from test_context import ROOT, ContextCase
from worklog_context import add_record, plan_task_definition
from worklog_store import WorklogError, connect, json_text, project_db, task_row


class TaskDefinitionTest(ContextCase):
    def setUp(self):
        super().setUp()
        self.identity = self.call("init", data={"name": "任务定义合成库"})
        self.task = self.write("task-create", "task", self.identity, title="可编辑任务")["result"]["task"]["task_id"]
        self.other = self.write("task-create", "other", self.identity, title="独立任务")["result"]["task"]["task_id"]

    def apply(self, db, fields, *, task=None, replaces_id=None, convert_legacy=False, refs=()):
        raw = {"kind": "GOAL", "details": fields, "refs": list(refs)}
        if replaces_id is not None:
            raw["replaces_id"] = replaces_id
        return add_record(db, "TASK", task_row(db, task or self.task), ("codex", "fixture", None), raw, [],
                          "2026-12-17T01:00:00Z", structured_goal=True, convert_legacy=convert_legacy)

    def inspect(self, task=None, *, error=None):
        reply = self.call("inspect", "--task", task or self.task, error=error)
        return reply["error"] if error else reply["result"]

    def test_patch_merge_clear_empty_and_equivalent_noop(self):
        self.assertEqual(self.inspect()["definition"], {"state": "missing"})
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            first = self.apply(db, {"objective": " 优化首屏 ", "deliverables": [" 交互稿 "]})["record_id"]
            proposed = plan_task_definition(db, self.task, {"background": "联验"}, replaces_id=first)
            self.assertEqual(proposed["details"], {"version": 1, "objective": "优化首屏",
                                                  "background": "联验", "deliverables": ["交互稿"]})
            second = self.apply(db, {"background": "联验"}, replaces_id=first)["record_id"]
            third = self.apply(db, {"deliverables": None}, replaces_id=second)["record_id"]
            fourth = self.apply(db, {"deliverables": []}, replaces_id=third)["record_id"]
        before = self.db.read_bytes()
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.assertIsNone(plan_task_definition(db, self.task, {}, replaces_id=fourth))
            self.assertIsNone(self.apply(db, {"objective": "  优化首屏 ", "deliverables": []}, replaces_id=fourth))
        result = self.inspect()
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(result["definition"]["fields"]["deliverables"], [])
        self.assertIn("明确无此项", result["definition"]["body_md"])
        history = result["definition_history"]
        self.assertEqual([row["record_id"] for row in history], [fourth, third, second, first])
        self.assertEqual(history[0]["changes"], {"deliverables": {"before": None, "after": []}})
        self.assertEqual(history[1]["changes"], {"deliverables": {"before": ["交互稿"], "after": None}})
        self.assertEqual(history[2]["changes"], {"background": {"before": None, "after": "联验"}})
        self.assertEqual(sum(row["superseded_by"] is None for row in result["history"]), 1)

    def test_legacy_conversion_preserves_original_and_carries_conditions(self):
        body = "# 自定义段落\n\n旧计划中的例外说明。"
        refs = [{"type": "USER_CONFIRMATION", "note": "旧记录确认依据"}]
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = add_record(db, "TASK", task_row(db, self.task), ("codex", "old-session", None), {
                "kind": "GOAL", "summary": "旧摘要", "body_md": body,
                "details": {"completion_criteria": ["保留已有条件"]}, "refs": refs,
            }, [], "2026-12-16T01:00:00Z")["record_id"]
        before = self.db.read_bytes()
        old_view = self.inspect()
        self.assertEqual(old_view["definition"]["state"], "legacy")
        self.assertEqual(old_view["goal"]["body_md"], body)
        with closing(connect(self.db, "ro")) as db, db:
            db.execute("BEGIN")
            with self.assertRaises(WorklogError) as missing_conversion:
                plan_task_definition(db, self.task, {"objective": "新目标"}, replaces_id=old)
            self.assertEqual(missing_conversion.exception.code, "confirmation_required")
            self.assertEqual(plan_task_definition(db, self.task, {"objective": "新目标"}, replaces_id=old,
                                                  convert_legacy=True)["details"]["completion_criteria"],
                             ["保留已有条件"])
        self.assertEqual(self.db.read_bytes(), before)
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            new = self.apply(db, {"objective": "新目标"}, replaces_id=old, convert_legacy=True)["record_id"]
        converted = self.inspect()
        self.assertEqual(converted["definition"]["record_id"], new)
        self.assertEqual(converted["goal"]["refs"][0]["target_record_id"], old)
        historic = self.call("record-get", old)["result"]
        self.assertEqual((historic["body_md"], historic["refs"], historic["session_id"]), (body, refs, "old-session"))

    def test_validated_structure_is_authoritative_while_original_words_remain(self):
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            goal = self.apply(db, {"objective": "真实目标", "scope": ["仅首页"]})["record_id"]
            db.execute("UPDATE context_records SET summary = ?, body_md = ? WHERE record_id = ?",
                       ("旧显示摘要", "旧显示正文", goal))
        snapshot = self.inspect()
        context = self.call("context", "--task", self.task)["result"]
        self.assertEqual(snapshot["goal"]["summary"], "旧显示摘要")
        self.assertEqual(snapshot["history"][0]["body_md"], "旧显示正文")
        self.assertEqual(snapshot["definition"]["summary"], "真实目标")
        self.assertIn("仅首页", snapshot["definition"]["body_md"])
        self.assertEqual(context["definition"], snapshot["definition"])

    def test_invalid_inputs_status_and_legacy_shortcut_are_rejected(self):
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for fields in ({}, {"objective": None}, {"objective": "  "},
                           {"objective": "目标", "exclusions": [" "]}, {"objective": "目标", "version": True}):
                with self.subTest(fields=fields), self.assertRaises(WorklogError) as bad:
                    self.apply(db, fields)
                self.assertEqual(bad.exception.code, "invalid_input")
            goal = self.apply(db, {"objective": "初版"})["record_id"]
            with self.assertRaises(WorklogError) as bad:
                self.apply(db, {"objective": None}, replaces_id=goal)
            self.assertEqual(bad.exception.code, "invalid_input")
            with self.assertRaises(WorklogError) as legacy:
                add_record(db, "TASK", task_row(db, self.task), (None, None, None), {
                    "kind": "GOAL", "summary": "企图更换格式", "body_md": "旧格式正文",
                    "details": {}, "replaces_id": goal,
                }, [], "2026-12-17T01:00:00Z")
            self.assertEqual(legacy.exception.code, "confirmation_required")
            for status, archived, complete in (("DONE", 0, "{}"), ("CANCELLED", 1, None), ("CANCELLED", 0, None)):
                with self.subTest(status=status, archived=archived):
                    db.execute("UPDATE tasks SET status = ?, archived = ?, completion_json = ? WHERE task_id = ?",
                               (status, archived, complete, self.task))
                    with self.assertRaises(WorklogError) as terminal:
                        self.apply(db, {"background": "越权更改"}, replaces_id=goal)
                    self.assertEqual(terminal.exception.code, "task_state_conflict")
                    with self.assertRaises(WorklogError) as old_terminal:
                        add_record(db, "TASK", task_row(db, self.task), (None, None, None), {
                            "kind": "GOAL", "summary": "套用旧格式", "body_md": "旧格式正文",
                            "details": {}, "replaces_id": goal,
                        }, [], "2026-12-17T01:00:00Z")
                    self.assertEqual(old_terminal.exception.code, "task_state_conflict")
        self.assertEqual(self.inspect()["definition"]["fields"], {"version": 1, "objective": "初版"})

    def test_schema_four_reads_legacy_definition_and_blocks_structure_until_upgrade(self):
        older = self.root / "schema-four"
        older.mkdir()
        path = project_db(older)
        path.parent.mkdir()
        with closing(connect(path, "rwc")) as db:
            db.executescript("\n".join((ROOT / filename).read_text(encoding="utf-8") for filename in (
                "schema.sql", "schema_context.sql", "schema_lifecycle.sql", "schema_v4.sql",
            )))
            db.execute("INSERT INTO project VALUES (1,'legacy-project','legacy-generation','旧合成库')")
            db.execute("PRAGMA user_version = 4")
        identity = self.call("identity", project=older)
        task = self.write("task-create", "old-task", identity, project=older, title="旧库任务")["result"]["task"]["task_id"]
        with closing(connect(path, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            legacy = add_record(db, "TASK", task_row(db, task), (None, None, None), {
                "kind": "GOAL", "summary": "旧目标", "body_md": "旧目标原文。",
                "details": {"completion_criteria": ["已有条件"]},
            }, [], "2026-12-17T01:00:00Z")
            with self.assertRaises(WorklogError) as outdated:
                self.apply(db, {"objective": "结构化方向"}, task=task, replaces_id=legacy["record_id"],
                           convert_legacy=True)
            self.assertEqual(outdated.exception.code, "upgrade_required")
        before = path.read_bytes()
        result = self.call("inspect", "--task", task, project=older)["result"]
        self.assertEqual((result["definition"]["state"], result["goal"]["body_md"]), ("legacy", "旧目标原文。"))
        self.assertEqual(path.read_bytes(), before)

    def test_damaged_definition_blocks_its_editor_and_leaves_other_tasks_readable(self):
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            bad = self.apply(db, {"objective": "原定义"})["record_id"]
            healthy = self.apply(db, {"objective": "健康目标"}, task=self.other)["record_id"]
        for damage in ("{invalid-json", json_text({"version": 1, "objective": "目标", "scope": "错误类型"}),
                       json_text({"version": 2, "objective": "未知版本"}), '{"version":1,"objective":"一","objective":"二"}'):
            with self.subTest(damage=damage):
                with closing(connect(self.db, "rw")) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE context_records SET details_json = ? WHERE record_id = ?", (damage, bad))
                    with self.assertRaises(WorklogError) as invalid:
                        self.apply(db, {"objective": "修复无效数据"}, replaces_id=bad)
                    self.assertEqual(invalid.exception.code, "invalid_database")
                before = self.db.read_bytes()
                directed_error = self.inspect(error="invalid_database")
                self.assertEqual(directed_error["details"]["record_id"], bad)
                self.assertEqual(directed_error["details"]["body_md"], "**目标**\n原定义")
                context_error = self.call("context", "--task", self.task, error="invalid_database")["error"]
                self.assertEqual(context_error["details"], directed_error["details"])
                self.assertEqual(self.inspect(self.other)["definition"]["record_id"], healthy)
                self.assertEqual(self.db.read_bytes(), before)
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE context_records SET details_json = ? WHERE record_id = ?",
                       (json_text({"version": 1, "objective": "可读目标"}), bad))
            db.execute(
                "INSERT INTO context_records (record_id,scope,task_id,kind,summary,body_md,details_json,recorded_at)"
                " SELECT 'duplicate-goal',scope,task_id,kind,summary,body_md,details_json,recorded_at"
                " FROM context_records WHERE record_id = ?", (bad,),
            )
            with self.assertRaises(WorklogError) as duplicate:
                self.apply(db, {"objective": "当前有两份"}, replaces_id=bad)
            self.assertEqual(duplicate.exception.code, "invalid_database")
            db.execute("DELETE FROM context_records WHERE record_id = 'duplicate-goal'")
            db.execute("INSERT INTO context_record_refs VALUES (?, 0, ?)",
                       (bad, json_text({"type": "RECORD", "target_record_id": "missing-evidence"})))
            with self.assertRaises(WorklogError) as bad_reference:
                self.apply(db, {"objective": "当前依据损坏"}, replaces_id=bad)
            self.assertEqual(bad_reference.exception.code, "invalid_database")
            db.execute("DELETE FROM context_record_refs WHERE record_id = ?", (bad,))
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("UPDATE context_records SET replaces_id = 'absent-goal' WHERE record_id = ?", (bad,))
        self.assertEqual(self.inspect(error="invalid_database")["details"]["record_id"], bad)
        self.assertEqual(self.inspect(self.other)["definition"]["record_id"], healthy)

    def test_second_connection_recomputes_first_definition_under_its_write_lock(self):
        attempted = Event()
        released = Event()

        def competing_writer():
            with closing(connect(self.db, "rw")) as db:
                db.execute("PRAGMA busy_timeout=40")
                with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                    db.execute("BEGIN IMMEDIATE")
                attempted.set()
                self.assertTrue(released.wait(5), "first writer did not release the project lock")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    with self.assertRaises(WorklogError) as stale:
                        self.apply(db, {"objective": "另一份首版"})
                    return stale.exception

        with ThreadPoolExecutor(max_workers=1) as worker, closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            future = worker.submit(competing_writer)
            try:
                self.assertTrue(attempted.wait(5), "second writer did not reach the lock")
                first = self.apply(db, {"objective": "先提交的首版"})["record_id"]
                db.commit()
            finally:
                released.set()
            stale = future.result(timeout=5)
        self.assertEqual(stale.code, "record_conflict")
        self.assertEqual(stale.details["current_record_id"], first)
        self.assertEqual(len(self.inspect()["history"]), 1)
