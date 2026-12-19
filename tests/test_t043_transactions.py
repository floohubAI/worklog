"""Independent evidence for a writer waiting on SQLite and for process interruption."""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from test_context import CLI, isolated_home, invoke
from worklog_store import connect, project_db


class TransactionTest(TestCase):
    markers = {"CODEX_THREAD_ID": "t043-transaction-session"}

    def setUp(self):
        temporary = TemporaryDirectory(prefix="worklog-t043-transaction-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project, self.home = self.root / "project", self.root / "home"
        self.project.mkdir()
        self.db = project_db(self.project)
        identity = self.call("init", data={"name": "Transaction sample"})
        self.identity = {key: identity[key] for key in ("project_id", "data_generation")}
        for number in (1, 2):
            self.call("task-create", data={**self.identity, "operation_id": f"seed-{number}", "title": f"Task {number}"})
        self.config = self.home / ".local/share/worklog/followup.sqlite3"

    def call(self, *args, data=None, markers=None, error=None):
        code, reply = invoke(CLI, self.project, *args, data=data, home=self.home, markers=markers)
        if error is None:
            self.assertEqual(code, 0, reply)
            return reply
        self.assertNotEqual(code, 0, reply)
        self.assertEqual(reply["error"]["code"], error, reply)
        return reply

    def chat(self, command, data=None, *, error=None):
        return self.call("--chat", command, data=data or {}, markers=self.markers, error=error)

    def payload(self, *, authorization="explicit_request", count=2):
        reads = [self.chat("task_get", {"task": f"T{number:03}"})["result"] for number in range(1, count + 1)]
        items = [{"task": view["task"]["number"], "expected_revision": view["task"]["revision"],
                  "expected_context_position": view["task"]["context_position"],
                  "records": [{"type": "TODO", "action": "add", "content": f"Test task {view['task']['number']}"}]}
                 for view in reads]
        return {"scope": "TASK", "authorization": authorization, "read_token": reads[0]["read_token"], "tasks": items}

    def test_waiting_project_writer_allows_close_and_reopen_of_grant(self):
        # Migrate through an explicit write, keeping the grant initially off.
        self.chat("record_write", self.payload(count=1))
        self.chat("followup_set", {"enabled": True, "authorization": "confirmed"})
        data = self.payload(authorization="automatic")
        data["tasks"][0]["records"][0]["content"] = "Automatic after earlier explicit result"
        marker = self.root / "waiting"
        script = """
import sys
from pathlib import Path
import worklog_submission as submission
from worklog import main
original = submission.connect

def instrument(path, mode):
    db = original(path, mode)
    if mode == "rw":
        def saw_begin(sql):
            if sql == "BEGIN IMMEDIATE":
                Path(sys.argv[1]).touch()
        db.set_trace_callback(saw_begin)
    return db

submission.connect = instrument
sys.exit(main(["--chat", "record_write"]))
"""
        env = {**isolated_home(self.home), **self.markers, "PYTHONPATH": str(CLI.parent)}
        from time import monotonic, sleep

        with closing(connect(self.db, "rw")) as locked, locked:
            locked.execute("BEGIN IMMEDIATE")
            with subprocess.Popen([sys.executable, "-B", "-c", script, str(marker)], env=env, cwd=self.project,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
                writer.stdin.write(json.dumps(data).encode())
                writer.stdin.close()
                writer.stdin = None
                deadline = monotonic() + 4
                while monotonic() < deadline and not marker.exists():
                    sleep(0.01)
                self.assertTrue(marker.is_file(), "Writer did not enter BEGIN IMMEDIATE.")
                self.assertIsNone(writer.poll())
                self.chat("followup_set", {"enabled": False, "authorization": "explicit_request"})
                self.chat("followup_set", {"enabled": True, "authorization": "confirmed"})
                self.assertIsNone(writer.poll(), "Writer finished before the lock was released.")
                locked.rollback()
                stdout, stderr = writer.communicate(timeout=15)
        self.assertEqual(stderr, b"")
        result = json.loads(stdout)["result"]
        self.assertEqual([item["reason"] for item in result["items"]], ["followup_not_authorized"] * 2)
        with closing(connect(self.db, "ro")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM context_records").fetchone()[0], 1)

    def test_process_ends_after_first_commit_and_never_resumes_pending_item(self):
        data = self.payload()
        script = """
import os
import worklog_submission as submission
from worklog import main
real_save = submission.save_chat_records

def save(db, project, scope, item, auth, source, operation, request_digest, delegation, index, total, *args):
    if index == 2:
        os._exit(91)
    return real_save(db, project, scope, item, auth, source, operation, request_digest, delegation, index, total, *args)

submission.save_chat_records = save
main(["--chat", "record_write"])
"""
        env = {**isolated_home(self.home), **self.markers, "PYTHONPATH": str(CLI.parent)}
        run = subprocess.run([sys.executable, "-B", "-c", script], env=env, cwd=self.project,
                             input=json.dumps(data).encode(), capture_output=True, timeout=15)
        self.assertEqual((run.returncode, run.stdout, run.stderr), (91, b"", b""))
        with closing(connect(self.db, "ro")) as db:
            receipt = json.loads(db.execute("SELECT receipt FROM context_operations").fetchone()[0])
            self.assertEqual((receipt["index"], receipt["total"]), (1, 2))
        verified = self.chat("operation_get", {"operation_id": receipt["operation_id"]})["result"]
        self.assertEqual([item["status"] for item in verified["items"]], ["saved", "unknown"])
        repeated = self.chat("record_write", {**data, "operation_id": receipt["operation_id"]})["result"]
        self.assertEqual(repeated, verified)
        with closing(connect(self.db, "ro")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM context_records").fetchone()[0], 1)
        self.assertFalse((self.config.parent / "operations.sqlite3").exists())
        self.assertFalse((self.config.parent / "proposals").exists())

    def test_unknown_operation_id_cannot_trigger_a_new_write(self):
        data = {**self.payload(), "operation_id": str(uuid4())}
        self.assertEqual(self.chat("record_write", data)["result"]["status"], "unknown")
        with closing(connect(self.db, "ro")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM context_records").fetchone()[0], 0)

    def test_two_blocker_events_have_independent_receipts_and_no_second_write(self):
        initial = self.payload()
        for item in initial["tasks"]:
            item["records"] = [{"type": "BLOCKER", "action": "add", "content": "Blocked until verification",
                                "details": {"blocked_work": "integration", "unblock_condition": "tests pass"}}]
        blockers = self.chat("record_write", initial)["result"]
        self.assertEqual(blockers["status"], "saved", blockers)
        resolution = self.payload()
        for item, previous in zip(resolution["tasks"], blockers["items"]):
            item["records"] = [
                {"ref": "proof", "type": "PROGRESS", "action": "add", "content": "Integration passed",
                 "details": {"processed_scope": ["integration"]}},
                {"type": "BLOCKER", "action": "resolve", "target": previous["records"][0],
                 "outcome": "Verified resolution", "evidence": ["proof"]},
            ]
        result = self.chat("record_write", resolution)["result"]
        self.assertEqual(result["status"], "saved", result)
        receipt_ids = [item["receipt_id"] for item in result["items"]]
        self.assertEqual(len(set(receipt_ids)), 2)
        events = [item["events"] for item in result["items"]]
        self.assertEqual(events, [["task-blockers"], ["task-blockers"]])
        self.assertEqual(self.chat("record_write", resolution)["result"], result)
        with closing(connect(self.db, "ro")) as db:
            related = db.execute("SELECT COUNT(DISTINCT operation_id) FROM changes WHERE instr(operation_id, ?) = 1",
                                 ("wl-v2:" + result["operation_id"] + ":",)).fetchone()[0]
            self.assertEqual(related, 2)
