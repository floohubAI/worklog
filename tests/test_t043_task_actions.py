"""V2 chat task actions and legacy evidence against disposable projects."""
from contextlib import closing

from test_context import ContextCase
from worklog_store import connect


class ChatTaskActions(ContextCase):
    source = {"CODEX_THREAD_ID": "t043-independent-test"}

    def setUp(self):
        super().setUp()
        self.identity = self.call("init", data={"name": "V2 Task Actions"})
        created = self.write("task-create", "seed", self.identity, title="T043 seed")
        self.task = created["result"]["task"]

    def chat(self, command, data=None, error=None):
        return self.call("--chat", command, markers=self.source, data=data or {}, error=error)

    def task_request(self, number="T001"):
        result = self.chat("task_get", {"task": number})["result"]
        return {"task": number, "read_token": result["read_token"],
                "expected_revision": result["task"]["revision"]}

    def test_create_requires_confirmation_and_respects_full_candidate_and_record_transaction(self):
        before = self.chat("task_list", {"purpose": "attribution"})["result"]
        payload = {"title": "New task", "goal": {"objective": "Verify a dependency"},
                   "snapshot_digest": before["snapshot_digest"], "read_token": before["read_token"],
                   "authorization": "explicit_request",
                   "records": [{"type": "BLOCKER", "action": "add", "content": "Waiting on review",
                                "details": {"blocked_work": "review", "unblock_condition": "review completes"}}]}
        self.chat("task_create", payload, error="confirmation_required")
        bad = {**payload, "authorization": "confirmed", "records": [{"type": "BLOCKER", "action": "add",
                                                                    "content": "No condition supplied"}]}
        self.chat("task_create", bad, error="invalid_input")
        refreshed = self.chat("task_list", {"purpose": "attribution"})["result"]
        self.assertEqual(refreshed["candidate_count"], 1)
        result = self.chat("task_create", {**payload, "read_token": refreshed["read_token"],
                                          "snapshot_digest": refreshed["snapshot_digest"],
                                          "authorization": "confirmed"})["result"]
        self.assertEqual(result["items"][0]["task"], "T002", result)
        self.assertEqual(result["items"][0]["events"], ["task-create", "task-blockers"])
        self.assertEqual(self.chat("operation_get", {"task": "T002"})["result"], result)

    def test_cancel_needs_confirmation_and_reopen_does_not_store_user_reply(self):
        request = self.task_request()
        self.chat("task_status", {**request, "action": "cancel", "reason": "T043 sample",
                                  "authorization": "explicit_request"}, error="confirmation_required")
        cancelled = self.chat("task_status", {**request, "action": "cancel", "reason": "T043 sample",
                                             "authorization": "confirmed"})["result"]
        self.assertEqual(cancelled["items"][0]["events"], ["task-cancel"])
        request = self.task_request()
        archived = self.chat("task_archive", {**request, "archived": True, "authorization": "explicit_request"})["result"]
        self.assertEqual(archived["items"][0]["events"], ["task-archive"])
        request = self.task_request()
        self.chat("task_status", {**request, "action": "reopen", "reason": "Changed requirement",
                                  "evidence": [{"type": "USER_CONFIRMATION", "note": "PRIVATE exact user reply"}],
                                  "authorization": "explicit_request"})
        result = self.chat("task_get", {"task": "T001"})["result"]
        self.assertEqual(result["task"]["status"], "TODO")
        self.assertFalse(result["task"]["archived"])
        with closing(connect(self.db, "ro")) as db:
            self.assertFalse(db.execute("SELECT 1 FROM changes WHERE payload LIKE '%PRIVATE exact user reply%'").fetchone())

    def test_definition_and_related_project_decision_are_atomic(self):
        project_read = self.chat("followup_get")["result"]
        original = self.chat("record_write", {
            "scope": "PROJECT", "read_token": project_read["read_token"], "authorization": "explicit_request",
            "records": [{"type": "DECISION", "action": "add", "content": "Original project decision",
                         "decision_basis": "explicit_decision", "related_task_id": "T001"}],
        })["result"]
        target = original["items"][0]["records"][0]
        before = self.chat("task_get", {"task": "T001"})["result"]
        args = {"task": "T001", "read_token": before["read_token"], "authorization": "confirmed",
                "expected_revision": before["task"]["revision"],
                "expected_context_position": before["task"]["context_position"],
                "definition_basis": before["definition_basis"], "goal_record_id": None,
                "goal_patch": {"objective": "New task definition"},
                "decisions": [{"type": "DECISION", "action": "correct", "target": target,
                               "content": "Updated project decision", "related_task_id": "T001"}]}
        self.chat("task_define", {**args, "decisions": [*args["decisions"],
                  {"type": "DECISION", "action": "correct", "target": "MISSING", "content": "Invalid decision",
                   "related_task_id": "T001"}]}, error="record_not_found")
        self.assertEqual(self.chat("task_get", {"task": "T001"})["result"]["definition"], {"state": "missing"})
        written = self.chat("task_define", args)["result"]
        self.assertEqual(len(written["items"][0]["records"]), 2, written)
        after = self.chat("task_get", {"task": "T001"})["result"]
        self.assertEqual(after["definition"]["fields"]["objective"], "New task definition")
        project_decision = self.chat("record_get", {"record_id": written["items"][0]["records"][1]})["result"]
        self.assertEqual(project_decision["related_task_id"], self.task["task_id"])
        self.assertEqual(project_decision["replaces_id"], target)

    def test_legacy_relay_exact_request_and_damaged_evidence(self):
        original = self.baseline_write("claim", "old-claim", self.identity, task_id=self.task["task_id"],
                                       expected_revision=self.task["revision"], client="codex", session_id="old-thread")
        claimed = original["result"]["task"]
        request = {**self.identity_fields(self.identity), "operation_id": "old-handoff",
                   "task_id": self.task["task_id"], "expected_revision": claimed["revision"],
                   "run_id": claimed["active_run"]["run_id"], "summary": "Old summary",
                   "next_step": "Preserve original", "body_md": "Historical handoff content"}
        old = self.baseline_write("handoff", "old-handoff", self.identity,
                                  **{key: request[key] for key in ("task_id", "expected_revision", "run_id",
                                                                   "summary", "next_step", "body_md")})["result"]
        historical = self.chat("operation_get", {"operation_id": "old-handoff"})["result"]
        self.assertEqual(historical["event"], old)
        self.assertFalse(historical["original_request_verified"])
        exact = self.chat("operation_get", {"legacy_command": "handoff", "original_request": request})["result"]
        self.assertEqual(exact["result"], old)
        self.chat("operation_get", {"legacy_command": "handoff", "original_request": {**request, "body_md": "Changed"}},
                  error="operation_conflict")
        self.call("handoff", data={**request, "operation_id": "new-handoff"}, error="operation_result_unknown")
        with closing(connect(self.db, "rw")) as db:
            db.execute("DELETE FROM entries WHERE entry_id = ?", (old["entry"]["entry_id"],))
        self.chat("operation_get", {"operation_id": "old-handoff"}, error="operation_evidence_damaged")

    def test_legacy_private_proposal_files_are_ignored(self):
        proposals = self.home / ".local" / "share" / "worklog" / "proposals"
        proposals.mkdir()
        legacy = proposals / ".activity.json"
        legacy.write_bytes(b"{broken legacy format")
        legacy.chmod(0)
        self.addCleanup(legacy.chmod, 0o600)
        self.assertEqual(self.chat("operation_get", {"operation_id": "missing-old"})["result"]["status"], "unknown")
        self.assertEqual(legacy.stat().st_mode & 0o777, 0)
