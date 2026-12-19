from contextlib import closing
import json
import os
from select import select
import subprocess
import sys

from test_context import CLI, ContextCase, isolated_home
from worklog_store import connect
from worklog_update_guard import blocked, business_write, change_gate, directory, installation
from worklog_weekly import save_json


class UpdateWriteGuardTest(ContextCase):
    def setUp(self):
        super().setUp()
        self.identity = self.call("init", data={"name": "隔离升级核验任务"})
        self.request = {**self.identity_fields(self.identity), "operation_id": "before-upgrade", "title": "等待写入"}

    def test_reads_stay_available_and_business_writes_are_blocked(self):
        before = self.db.read_bytes()
        with change_gate(directory(self.home)):
            self.assertEqual(self.call("snapshot")["result"]["tasks"], [])
            self.call("task-create", data=self.request, error="update_verification_pending")
            self.call("--project", str(self.project), "followup", "disable",
                      "--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"],
                      error="update_verification_pending")
            self.assertEqual(self.db.read_bytes(), before)
        self.call("task-create", data=self.request)

    def test_legacy_state_does_not_block_repair_or_writes(self):
        root = directory(self.home)
        save_json(root / "update-delivery-write-guard.json", {"state": "blocked"})
        save_json(root / "update-delivery.json", {"state": "installing"})
        with installation(self.home), change_gate(root):
            self.assertTrue(blocked(root))
        self.assertFalse(blocked(root))
        self.call("task-create", data=self.request)

    def test_ongoing_business_write_and_another_installer_keep_their_locks(self):
        with business_write(self.home):
            with self.assertRaises(BlockingIOError), change_gate(directory(self.home)):
                self.fail("an active business write must exclude installation")
        with installation(self.home):
            with self.assertRaises(BlockingIOError), installation(self.home):
                self.fail("a concurrent installer must fail")

    def test_writer_waiting_for_sqlite_rechecks_the_gate(self):
        read_fd, write_fd = os.pipe()
        script = """
import os
from pathlib import Path
import sys
import worklog

original = worklog.connect
def connect(path, mode):
    db = original(path, mode)
    if mode == "rw":
        db.set_trace_callback(lambda sql: os.write(int(sys.argv[1]), b"b") if sql == "BEGIN IMMEDIATE" else None)
    return db
worklog.connect = connect
raise SystemExit(worklog.main(sys.argv[2:]))
"""
        env = {**isolated_home(self.home), "PYTHONPATH": str(CLI.parent)}
        try:
            with closing(connect(self.db, "rw")) as held, held:
                held.execute("BEGIN IMMEDIATE")
                command = [sys.executable, "-B", "-c", script, str(write_fd), "task-create"]
                with subprocess.Popen(command, cwd=self.project, env=env, pass_fds=(write_fd,),
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                    process.stdin.write(json.dumps(self.request).encode())
                    process.stdin.close()
                    process.stdin = None
                    self.assertTrue(select([read_fd], [], [], 7)[0])
                    self.assertEqual(os.read(read_fd, 1), b"b")
                    with change_gate(directory(self.home)):
                        held.rollback()
                        output, stderr = process.communicate(timeout=10)
            self.assertEqual((process.returncode, stderr), (4, b""))
            self.assertEqual(json.loads(output)["error"]["code"], "update_verification_pending")
            self.assertEqual(self.call("snapshot")["result"]["tasks"], [])
        finally:
            os.close(read_fd)
            os.close(write_fd)
