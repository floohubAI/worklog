from contextlib import closing
import json
import os
import subprocess
import sys
import time
import unittest

from test_context import CLI, ContextCase, isolated_home
from worklog_store import WorklogError, connect
from worklog_update_guard import LOCK, blocked, business_write, change_gate, directory, installation
from worklog_weekly import save_json


class SharedGateTest(ContextCase):
    def test_nested_checks_keep_the_outer_lock(self):
        root = directory(self.home)
        self.assertFalse(blocked(root))
        self.assertFalse(root.exists())
        with business_write(self.home):
            self.assertFalse(blocked(root))
            with business_write(self.home):
                self.assertFalse(blocked(root))
            with self.assertRaises(BlockingIOError), change_gate(root):
                self.fail("outer write still holds the gate")
        self.assertFalse(blocked(root))

    def test_processes_share_writes_and_exclude_updates_in_both_directions(self):
        script = """
import sys
from worklog_store import WorklogError
from worklog_update_guard import business_write, change_gate, directory

try:
    with business_write() if sys.argv[1] == "write" else change_gate(directory()):
        print("acquired")
except BlockingIOError:
    print("busy")
except WorklogError as error:
    print(error.code)
"""

        def probe(mode):
            return subprocess.check_output(
                [sys.executable, "-B", "-c", script, mode], cwd=CLI.parent,
                env=isolated_home(self.home), text=True, timeout=10,
            ).strip()

        with business_write(self.home):
            self.assertEqual(probe("write"), "acquired")
            self.assertEqual(probe("update"), "busy")
        with change_gate(directory(self.home)):
            self.assertEqual(probe("write"), "update_verification_pending")
            self.assertEqual(probe("update"), "busy")
        self.assertEqual(probe("write"), "acquired")

    def test_exception_releases_each_gate(self):
        root = directory(self.home)
        with self.assertRaisesRegex(ValueError, "abort"), business_write(self.home):
            raise ValueError("abort")
        with self.assertRaisesRegex(ValueError, "abort"), change_gate(root):
            raise ValueError("abort")
        with business_write(self.home):
            self.assertFalse(blocked(root))

    @unittest.skipUnless(os.name == "nt", "Windows CRT interoperability")
    def test_legacy_crt_locks_and_new_gates_exclude_each_other(self):
        import msvcrt

        root = directory(self.home)
        root.mkdir(parents=True)
        with (root / LOCK).open("w+b") as legacy:
            for mode in (msvcrt.LK_NBRLCK, msvcrt.LK_NBLCK):
                msvcrt.locking(legacy.fileno(), mode, 1)
                try:
                    with self.assertRaises(WorklogError) as caught, business_write(self.home):
                        self.fail("legacy lock held")
                    self.assertEqual(caught.exception.code, "update_verification_pending")
                    with self.assertRaises(BlockingIOError), change_gate(root):
                        self.fail("legacy lock held")
                finally:
                    msvcrt.locking(legacy.fileno(), msvcrt.LK_UNLCK, 1)
                for gate in (business_write(self.home), change_gate(root)):
                    with gate, self.assertRaises(PermissionError):
                        msvcrt.locking(legacy.fileno(), mode, 1)
                msvcrt.locking(legacy.fileno(), mode, 1)
                msvcrt.locking(legacy.fileno(), msvcrt.LK_UNLCK, 1)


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
        waiting = self.root / "waiting"
        script = """
from pathlib import Path
import sys
import worklog

original = worklog.connect
def connect(path, mode):
    db = original(path, mode)
    if mode == "rw":
        db.set_trace_callback(lambda sql: Path(sys.argv[1]).touch() if sql == "BEGIN IMMEDIATE" else None)
    return db
worklog.connect = connect
raise SystemExit(worklog.main(sys.argv[2:]))
"""
        env = {**isolated_home(self.home), "PYTHONPATH": str(CLI.parent)}
        with closing(connect(self.db, "rw")) as held, held:
            held.execute("BEGIN IMMEDIATE")
            command = [sys.executable, "-B", "-c", script, str(waiting), "task-create"]
            with subprocess.Popen(command, cwd=self.project, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                process.stdin.write(json.dumps(self.request).encode())
                process.stdin.close()
                process.stdin = None
                deadline = time.monotonic() + 7
                while not waiting.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(waiting.exists(), "writer did not reach BEGIN IMMEDIATE")
                with change_gate(directory(self.home)):
                    held.rollback()
                    output, stderr = process.communicate(timeout=10)
        self.assertEqual((process.returncode, stderr), (4, b""))
        self.assertEqual(json.loads(output)["error"]["code"], "update_verification_pending")
        self.assertEqual(self.call("snapshot")["result"]["tasks"], [])
