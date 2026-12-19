from contextlib import closing
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import worklog_context
from test_context import CLI, ROOT, invoke
from worklog_context import inspect_candidates, require_complete_snapshot, snapshot_bytes
from worklog_store import WorklogError, connect, initialize, json_text, metadata, project_db


class InspectTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="worklog-inspect-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = project_db(self.root)
        self.project, _ = initialize(self.database, {"name": "候选合成项目"})

    def cli(self, *args, error=None):
        code, reply = invoke(CLI, self.root, "--project", str(self.root), *args)
        if error:
            self.assertNotEqual(code, 0, reply)
            self.assertEqual(reply["error"]["code"], error)
        else:
            self.assertEqual(code, 0, reply)
            self.assertEqual(reply["project_id"], self.project["project_id"])
        return reply["error"] if error else reply["result"]

    def task(self, db, index, title=None):
        task_id = f"00000000-0000-4000-8000-{index:012d}"
        db.execute(
            "INSERT INTO tasks (task_id, number, title, status, revision, created_at, updated_at)"
            " VALUES (?, ?, ?, 'TODO', 1, '2026-12-17', '2026-12-17')",
            (task_id, f"T{index:03d}", title or f"任务 {index}"),
        )
        return task_id

    def record(self, db, record_id, task_id, kind, body, *, details=None, refs=(), replaces=None):
        scope = "TASK" if task_id else "PROJECT"
        db.execute(
            "INSERT INTO context_records (record_id, scope, task_id, kind, summary, body_md,"
            " details_json, replaces_id, recorded_at, client, session_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, '2026-12-17', 'codex', 'isolated-thread')",
            (record_id, scope, task_id, kind, body.splitlines()[0], body, json_text(details or {}), replaces),
        )
        db.executemany("INSERT INTO context_record_refs VALUES (?, ?, ?)", (
            (record_id, index, json_text(reference)) for index, reference in enumerate(refs)
        ))

    def test_complete_candidates_include_head_tail_and_all_task_states(self):
        goal_details = {"version": 1, "objective": "完成 UX", "background": "已有后台",
                        "scope": ["搜索"], "exclusions": [], "deliverables": ["原型"],
                        "completion_criteria": ["验证一次"]}
        with closing(connect(self.database, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            ids = [self.task(db, i) for i in reversed(range(1, 133))]
            first, last = ids[-1], ids[0]
            self.record(db, "project-goal", None, "GOAL", "项目目标")
            self.record(db, "first-decision", first, "DECISION", "架构只包含存储",
                        refs=({"type": "USER_CONFIRMATION", "note": "原会话确认"},))
            self.record(db, "legacy-conflicting-decision", first, "DECISION", "拟覆盖 UX",
                        refs=({"type": "RECORD", "target_record_id": "first-decision"},))
            self.record(db, "tail-goal", last, "GOAL", "完成 UX", details=goal_details,
                        refs=({"type": "USER_CONFIRMATION", "note": "确认创建理由"},))
            self.record(db, "tail-old-decision", last, "DECISION", "旧决定",
                        refs=({"type": "USER_CONFIRMATION", "note": "旧理由"},))
            self.record(db, "tail-decision", last, "DECISION", "新决定\n\n完整原文。",
                        refs=({"type": "RECORD", "target_record_id": "first-decision"},
                              {"type": "USER_CONFIRMATION", "note": "最后确认"}),
                        replaces="tail-old-decision")
            db.execute("UPDATE tasks SET status = 'PAUSED', paused_from_status = 'TODO' WHERE number = 'T002'")
            db.execute("UPDATE tasks SET status = 'DONE', archived = 1, completion_json = '{}' WHERE number = 'T003'")
            db.execute("UPDATE tasks SET status = 'CANCELLED' WHERE number = 'T004'")
            db.execute("INSERT INTO client_sessions VALUES ('opencode', 'owner')")
            db.execute("INSERT INTO task_runs VALUES ('run', ?, 'opencode', 'owner', ?,"
                       " 'OPEN', '2026-12-17', NULL)", (ids[-5], str(self.root)))

        original = self.database.read_bytes()
        snapshot = self.cli("inspect")
        require_complete_snapshot(snapshot)
        self.assertEqual(snapshot["candidate_count"], 132)
        self.assertEqual(snapshot["read_metrics"]["read_bytes"], len(snapshot_bytes(snapshot)))
        self.assertEqual(snapshot["read_metrics"]["task_count"], 132)
        self.assertGreaterEqual(snapshot["read_metrics"]["elapsed_ms"], 0)
        candidates = snapshot["candidates"]
        self.assertEqual([task["task_id"] for task in candidates], list(reversed(ids)))
        self.assertEqual([task["task_id"] for task in candidates if task["goal"]], [last])
        self.assertIsNone(candidates[0]["goal"])
        self.assertEqual(len(candidates[0]["decisions"]), 2)
        self.assertEqual(snapshot["project_goal"]["body_md"], "项目目标")
        self.assertEqual((candidates[1]["status"], candidates[1]["paused_from_status"]), ("PAUSED", "TODO"))
        self.assertEqual((candidates[2]["status"], candidates[2]["archived"]), ("DONE", True))
        self.assertEqual((candidates[3]["status"], candidates[3]["archived"]), ("CANCELLED", False))
        self.assertEqual(candidates[4]["active_run"]["session_id"], "owner")
        self.assertEqual(candidates[-1]["goal"]["details"], goal_details)
        self.assertEqual([row["record_id"] for row in candidates[-1]["decisions"]], ["tail-decision"])
        candidate_decision = candidates[-1]["decisions"][0]
        self.assertEqual(candidate_decision["body_md"], "新决定\n\n完整原文。")
        self.assertEqual([reference["type"] for reference in candidate_decision["refs"]],
                         ["RECORD", "USER_CONFIRMATION"])
        self.assertEqual(self.cli("inspect")["snapshot_digest"], snapshot["snapshot_digest"])
        for identity_key in ("project_id", "data_generation"):
            with self.subTest(identity_key=identity_key), self.assertRaises(WorklogError):
                require_complete_snapshot(dict(snapshot, **{identity_key: "different-identity"}))

        readback = self.cli("inspect", "--task", last, "--record", "first-decision")
        self.assertEqual(readback["kind"], "directed_read")
        self.assertNotIn("snapshot_digest", readback)
        self.assertEqual(readback["goal"]["refs"][0]["note"], "确认创建理由")
        decision = readback["decisions"][0]
        self.assertEqual(decision["body_md"], "新决定\n\n完整原文。")
        self.assertEqual(decision["session_id"], "isolated-thread")
        self.assertEqual(decision["refs"][0]["target_record_id"], readback["records"][0]["record_id"])
        self.assertEqual(readback["records"][0]["body_md"], "架构只包含存储")
        self.assertEqual(self.cli("inspect", "--record", "tail-old-decision")["records"][0]["body_md"], "旧决定")
        self.assertEqual(len(readback["history"]), 3)
        self.cli("inspect", "--record", "missing", error="record_not_found")
        self.cli("inspect", "--task", "T132", error="task_not_found")
        self.cli("inspect", "--evidence", "missing", error="record_not_found")
        self.cli("--protocol-version", "2.0", "inspect", error="invalid_input")
        self.assertEqual(self.database.read_bytes(), original)

        with closing(connect(self.database, "rw")) as db:
            self.record(db, "head-goal", first, "GOAL", "完成 UX", details=goal_details)
        refreshed = self.cli("inspect")
        self.assertNotEqual(refreshed["snapshot_digest"], snapshot["snapshot_digest"])
        self.assertEqual([task["task_id"] for task in refreshed["candidates"] if task["goal"]], [first, last])

    def test_incomplete_or_changed_candidate_payload_cannot_validate(self):
        with closing(connect(self.database, "rw")) as db:
            for index in range(1, 6):
                self.task(db, index)
        snapshot = self.cli("inspect")
        for problem in ("truncated", "adjusted_count", "wrong_count", "missing_digest", "mixed_snapshot"):
            with self.subTest(problem=problem):
                bad = deepcopy(snapshot)
                if problem == "truncated":
                    bad["candidates"].pop()
                elif problem == "adjusted_count":
                    bad["candidates"].pop()
                    bad["candidate_count"] -= 1
                elif problem == "wrong_count":
                    bad["candidate_count"] = 1
                elif problem == "missing_digest":
                    del bad["snapshot_digest"]
                else:
                    bad["candidates"][-1]["title"] = "另一读取中的标题"
                with self.assertRaisesRegex(WorklogError, "Read the entire"):
                    require_complete_snapshot(bad)
        with closing(connect(self.database, "rw")) as db:
            db.execute("DROP VIEW context_index")
        self.cli("inspect", error="storage_error")

    def test_only_selected_ordinary_evidence_affects_the_digest(self):
        with closing(connect(self.database, "rw")) as db:
            unrelated = self.task(db, 1)
            subject = self.task(db, 2)
            self.record(db, "earlier-evidence", subject, "PROGRESS", "关联依据")
        before = self.cli("inspect")
        with_evidence = self.cli("inspect", "--evidence", "earlier-evidence")
        self.assertNotEqual(with_evidence["snapshot_digest"], before["snapshot_digest"])
        self.assertEqual(with_evidence["evidence"][0]["body_md"], "关联依据")
        with closing(connect(self.database, "rw")) as db:
            self.record(db, "unrelated-progress", unrelated, "PROGRESS", "无关进展")
        after = self.cli("inspect")
        self.assertEqual(after["snapshot_digest"], before["snapshot_digest"])
        self.assertGreater(self.cli("inspect", "--task", unrelated)["task"]["context_position"], 0)
        with closing(connect(self.database, "rw")) as db:
            self.record(db, "new-evidence", subject, "PROGRESS", "更正依据", replaces="earlier-evidence")
        self.assertEqual(self.cli("inspect")["snapshot_digest"], before["snapshot_digest"])
        self.assertNotEqual(self.cli("inspect", "--evidence", "earlier-evidence")["snapshot_digest"],
                            with_evidence["snapshot_digest"])

    def test_project_decision_related_to_task_is_in_snapshot_and_history(self):
        with closing(connect(self.database, "rw")) as db, db:
            task_id = self.task(db, 1)
            self.record(db, "z-original-goal", task_id, "GOAL", "原目标")
            self.record(db, "a-updated-goal", task_id, "GOAL", "现行目标", replaces="z-original-goal")
        before = self.cli("inspect")["snapshot_digest"]
        code, receipt = invoke(CLI, self.root, "record", data={
            "operation_id": "related-decision", "project_id": self.project["project_id"],
            "data_generation": self.project["data_generation"], "scope": "PROJECT",
            "records": [{"kind": "DECISION", "summary": "关联决定", "body_md": "关联决定原文。",
                         "details": {}, "related_task_id": task_id,
                         "refs": [{"type": "USER_CONFIRMATION", "note": "确认理由"}]}],
        })
        self.assertEqual(code, 0, receipt)
        original = self.database.read_bytes()
        after = self.cli("inspect")
        self.assertNotEqual(after["snapshot_digest"], before)
        related, = after["candidates"][0]["decisions"]
        self.assertEqual((related["scope"], related["related_task_id"]), ("PROJECT", task_id))
        self.assertEqual(related["body_md"], "关联决定原文。")
        self.assertEqual(related["refs"][0]["note"], "确认理由")
        directed = self.cli("inspect", "--task", task_id)
        self.assertEqual(directed["decisions"], [related])
        history_ids = [item["record_id"] for item in directed["history"]]
        self.assertEqual(history_ids[-2:], ["a-updated-goal", "z-original-goal"])
        self.assertEqual(directed["history"][-1]["body_md"], "原目标")
        self.assertEqual(self.database.read_bytes(), original)

    def test_corrupt_attribution_does_not_mint_digest_and_healthy_task_is_readable(self):
        for damage, reported_id, body_md in (
            ("cross-task", "stored-goal", "原文"),
            ("reverse-order", "stored-goal", "原文"),
            ("broken-predecessor", "stored-goal", "原文"),
            ("malformed-json", "stored-goal", "原文"),
            ("bad-details-shape", "stored-goal", "原文"),
            ("malformed-reference", "stored-goal", "原文"),
            ("unknown-version", "stored-goal", "原文"),
            ("duplicate-goal", "extra-goal", "另一份原文"),
            ("orphaned-record", "stored-goal", "原文"),
            ("paused-without-origin", None, None),
        ):
            with self.subTest(damage=damage), closing(connect(self.database, "rw")) as db:
                db.execute("PRAGMA foreign_keys = OFF")
                with db:
                    db.execute("DELETE FROM context_record_refs")
                    db.execute("DELETE FROM context_records")
                    db.execute("DELETE FROM tasks")
                    other = self.task(db, 1)
                    task_id = self.task(db, 2)
                    self.record(db, "stored-goal", task_id, "GOAL", "原文")
                    if damage == "cross-task":
                        self.record(db, "successor", other, "DECISION", "被串用的决定", replaces="stored-goal")
                    elif damage == "reverse-order":
                        self.record(db, "successor", task_id, "GOAL", "同任务逆向替换")
                        db.execute("UPDATE context_records SET replaces_id = 'successor' WHERE record_id = 'stored-goal'")
                    elif damage == "broken-predecessor":
                        db.execute("UPDATE context_records SET replaces_id = 'missing-record'")
                    elif damage in {"malformed-json", "bad-details-shape", "unknown-version"}:
                        details = {"malformed-json": "{!", "bad-details-shape": "[]",
                                   "unknown-version": '{"version":133}'}[damage]
                        db.execute("UPDATE context_records SET details_json = ? WHERE record_id = 'stored-goal'",
                                   (details,))
                    elif damage == "malformed-reference":
                        db.execute("INSERT INTO context_record_refs VALUES ('stored-goal', 0, '{!')")
                    elif damage == "duplicate-goal":
                        self.record(db, "extra-goal", task_id, "GOAL", "另一份原文")
                    elif damage == "orphaned-record":
                        db.execute("UPDATE context_records SET task_id = 'missing-task' WHERE record_id = 'stored-goal'")
                    elif damage == "paused-without-origin":
                        db.execute("UPDATE tasks SET status = 'PAUSED' WHERE task_id = ?", (task_id,))
                    healthy = self.task(db, 3)
                before = self.database.read_bytes()
                error = self.cli("inspect", error="invalid_database")
                self.assertNotIn("snapshot_digest", error)
                if reported_id is not None:
                    self.assertEqual(error["details"]["record_id"], reported_id)
                    self.assertEqual(error["details"]["body_md"], body_md)
                else:
                    self.assertEqual(error["details"]["task_id"], task_id)
                if damage == "malformed-json":
                    direct_error = self.cli("inspect", "--record", "stored-goal", error="invalid_database")
                    self.assertEqual(direct_error["details"], error["details"])
                self.assertEqual(self.cli("inspect", "--task", healthy)["task"]["task_id"], healthy)
                self.assertEqual(self.database.read_bytes(), before)

    def test_entry_evidence_has_original_text_and_participates_in_digest(self):
        with closing(connect(self.database, "rw")) as db, db:
            task_id = self.task(db, 1)
            db.execute("INSERT INTO client_sessions VALUES ('codex', 'owner')")
            db.execute("INSERT INTO task_runs VALUES ('run', ?, 'codex', 'owner', ?,"
                       " 'CLOSED', '2026-12-17', '2026-12-17')", (task_id, str(self.root)))
            db.execute("INSERT INTO entries (entry_id, task_id, run_id, kind, summary, body_md, next_step, recorded_at)"
                       " VALUES ('old-entry', ?, 'run', 'PROGRESS', '旧版进展', '旧版原文', '后续', '2026-12-17')",
                       (task_id,))
        baseline = self.cli("inspect")
        with_entry = self.cli("inspect", "--entry-evidence", "old-entry")
        require_complete_snapshot(with_entry)
        self.assertNotEqual(with_entry["snapshot_digest"], baseline["snapshot_digest"])
        evidence, = with_entry["evidence"]
        self.assertEqual(evidence["source"], {"command": "entry-get", "id": "old-entry"})
        self.assertEqual(evidence["body_md"], "旧版原文")
        self.cli("inspect", "--entry-evidence", "missing", error="entry_not_found")

    def test_wal_update_during_inspection_cannot_mix_two_reads(self):
        with closing(connect(self.database, "rw")) as db:
            db.execute("PRAGMA journal_mode = WAL")
            task_id = self.task(db, 1, "原名称")
            self.record(db, "original-goal", task_id, "GOAL", "原目标")
        read_tasks = worklog_context.candidate_tasks

        def change_after_read(db):
            yield from read_tasks(db)
            with closing(connect(self.database, "rw")) as writer, writer:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE tasks SET title = '新名称' WHERE task_id = ?", (task_id,))
                self.record(writer, "revised-goal", task_id, "GOAL", "新目标", replaces="original-goal")

        with closing(connect(self.database, "ro")) as db, db:
            db.execute("BEGIN")
            with patch("worklog_context.candidate_tasks", change_after_read):
                snapshot = inspect_candidates(db, metadata(db))
        candidate, = snapshot["candidates"]
        self.assertEqual((candidate["title"], candidate["goal"]["body_md"]), ("原名称", "原目标"))
        next_candidate, = self.cli("inspect")["candidates"]
        self.assertEqual((next_candidate["title"], next_candidate["goal"]["body_md"]), ("新名称", "新目标"))

    def test_schema_four_preserves_legacy_goal_and_pause_semantics(self):
        self.database.unlink()
        with closing(connect(self.database, "rwc")) as db:
            db.executescript("\n".join((ROOT / name).read_text() for name in (
                "schema.sql", "schema_context.sql", "schema_lifecycle.sql", "schema_v4.sql",
            )))
            db.execute("INSERT INTO project VALUES (1, ?, ?, ?)",
                       tuple(self.project[key] for key in ("project_id", "data_generation", "name")))
            db.execute("PRAGMA user_version = 4")
            task_id = self.task(db, 1)
            db.execute("UPDATE tasks SET status = 'PAUSED' WHERE task_id = ?", (task_id,))
            self.record(db, "legacy-goal", task_id, "GOAL", "保留旧版原文", details={"completion_criteria": ["完成"]})
        before = self.database.read_bytes()
        result = self.cli("inspect")
        require_complete_snapshot(result)
        self.assertEqual(result["schema_version"], 4)
        candidate, = result["candidates"]
        self.assertEqual(candidate["paused_from_status"], "IN_PROGRESS")
        self.assertEqual(candidate["goal"]["details"], {"completion_criteria": ["完成"]})
        directed = self.cli("inspect", "--task", task_id)
        self.assertEqual(directed["task"]["paused_from_status"], "IN_PROGRESS")
        self.assertEqual(directed["goal"]["body_md"], "保留旧版原文")
        self.assertEqual(self.database.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
