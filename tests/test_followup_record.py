from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch
from zipfile import ZipFile

from scripts.package_skill import build_package
from test_context import CLI, ContextCase, isolated_home, item, progress, source_at
from test_task_lifecycle_upgrade import CONTEXT_FILES, HISTORICAL_REVISIONS
from worklog_followup import automatic_record
from worklog_store import WorklogError, connect, project_db


NATIVE_SOURCES = {
    "codex": ("CODEX_THREAD_ID", "synthetic-codex-thread"),
    "opencode": ("OPENCODE_SESSION_ID", "synthetic-opencode-session"),
    "dsh": ("DSH_SESSION_ID", "synthetic-dsh-session"),
}


def session_env(home, markers):
    env = isolated_home(home)
    for variable, _ in NATIVE_SOURCES.values():
        env.pop(variable, None)
    env.pop("CODEX_SESSION_ID", None)
    env.update(markers)
    return env


class FollowupRecordTest(ContextCase):
    def setUp(self):
        super().setUp()
        self.at = ("--project", str(self.project))
        self.identity = self.call(*self.at, "init", "--enable-followup", data={"name": "合成管理项目"})
        self.task = self.write("task-create", "create", self.identity, args=self.at,
                               title="合成样本复测")["result"]["task"]
        self.cli = CLI

    def context(self, task=None):
        return self.call(*self.at, "context", "--task", (task or self.task)["task_id"])["result"]

    def request(self, operation, *records, client="codex", task=None):
        task = self.context(task)["task"]
        return {**self.identity_fields(self.identity), "operation_id": operation, "scope": "TASK",
                "task_id": task["task_id"], "expected_revision": task["revision"],
                "expected_context_position": task["context_position"], "records": list(records),
                "client": client, "session_id": NATIVE_SOURCES[client][1]}

    def command(self, *args):
        return [sys.executable, "-B", str(self.cli), *args]

    def record_args(self, project, work_dir):
        return ("--project", str(project), "record", "--automatic", "--work-dir", str(work_dir))

    def disable_args(self):
        return (*self.at, "followup", "disable", "--project-id", self.identity["project_id"],
                "--data-generation", self.identity["data_generation"])

    def reply(self, code, stdout, stderr, error=None):
        self.assertEqual(stderr, b"")
        reply = json.loads(stdout)
        if error is None:
            self.assertEqual(code, 0, reply)
        else:
            self.assertNotEqual(code, 0, reply)
            self.assertEqual(reply["error"]["code"], error, reply)
        return reply

    def automatic(self, request, *, markers=None, error=None, project=None, work_dir=None, home=None, cwd=None):
        if markers is None:
            variable, session = NATIVE_SOURCES[request["client"]]
            markers = {variable: session}
        work_dir = work_dir or self.project
        completed = subprocess.run(
            self.command(*self.record_args(project or self.project, work_dir)), cwd=cwd or work_dir,
            input=json.dumps(request, ensure_ascii=False).encode(), capture_output=True, timeout=15,
            env=session_env(home or self.home, markers),
        )
        return self.reply(completed.returncode, completed.stdout, completed.stderr, error)

    def wait_for_write_lock(self, probe, process):
        probe.execute("PRAGMA busy_timeout = 0")
        deadline = time.monotonic() + 3
        while True:
            try:
                probe.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                self.assertIn("database is locked", str(error))
                return
            probe.rollback()
            self.assertIsNone(process.poll(), "The record process exited before taking the lock")
            self.assertLess(time.monotonic(), deadline, "The record process did not take the lock")
            time.sleep(0.01)

    def test_packaged_cli_saves_three_sources_without_starting_either_task(self):
        destination = self.root / "candidate"
        with ZipFile(build_package(destination, candidate_version="v0.0.0")) as package:
            package.extractall(destination)
        self.cli = destination / "worklog" / "scripts" / "worklog.py"
        second = self.write("task-create", "second", self.identity, args=self.at,
                            title="合成第二任务")["result"]["task"]
        records = [
            progress("阶段样本验收通过"),
            item("TODO", "复核第二份样本", details={"status": "OPEN"}),
            item("BLOCKER", "缺少复核材料", details={"status": "OPEN", "blocked_work": "复核",
                                                   "unblock_condition": "补齐合成材料"}),
        ]
        watermark = self.call(*self.at, "snapshot", cli=self.cli)["result"]["watermark"]
        for client, record in zip(NATIVE_SOURCES, records):
            request = self.request(client, record, client=client)
            receipt = self.automatic(request)
            with self.subTest(client=client):
                self.assertEqual(self.identity_fields(receipt), self.identity_fields(self.identity))
                self.assertEqual(receipt["result"]["task_id"], self.task["task_id"])
                record_id = receipt["result"]["records"][0]["record_id"]
                saved = self.call(*self.at, "record-get", record_id, cli=self.cli)["result"]
                self.assertEqual((saved["body_md"], saved["client"], saved["session_id"], saved["run_id"]),
                                 (record["body_md"], client, request["session_id"], None))
            if client == "codex":
                original_request, original_receipt = request, receipt
            if record["kind"] == "BLOCKER":
                blocker_id = record_id
        changes = self.call(*self.at, "changes", "--project-id", self.identity["project_id"],
                            "--data-generation", self.identity["data_generation"], "--after", str(watermark),
                            cli=self.cli)["result"]["changes"]
        change, = changes
        self.assertEqual(change["kind"], "task-blockers")
        self.assertEqual(change["task"]["display_status"], "BLOCKED")
        self.assertEqual(change["task"]["blocker_refs"], [{"command": "record-get", "id": blocker_id}])
        self.assertEqual(self.automatic(original_request), original_receipt)
        self.automatic({**original_request, "records": [progress("操作编号冲突")]}, error="operation_conflict")
        self.automatic({**original_request, "operation_id": "old-position"}, error="revision_conflict")
        self.automatic(self.request("second-progress", progress("第二任务已核验"), task=second))
        for task, count in ((self.task, 3), (second, 1)):
            result = self.context(task)
            self.assertEqual(sum(len(result[key]) for key in ("progress", "todos", "blockers")), count)
            current = result["task"]
            self.assertEqual((current["status"], current["revision"], current["active_run"]),
                             ("TODO", task["revision"], None))

    def test_rejects_missing_ambiguous_or_mismatched_native_source(self):
        request = self.request("source", progress("来源复核"))
        before = self.db.read_bytes()
        for markers in ({}, {"CODEX_SESSION_ID": request["session_id"]},
                        {"CODEX_THREAD_ID": ""}, {"CODEX_THREAD_ID": "different"},
                        {"OPENCODE_SESSION_ID": request["session_id"]},
                        {"CODEX_THREAD_ID": request["session_id"], "DSH_SESSION_ID": request["session_id"]}):
            with self.subTest(markers=markers):
                self.automatic(request, markers=markers, error="invalid_followup_source")
        self.assertEqual(self.db.read_bytes(), before)
        self.call("record", "--automatic", "--work-dir", str(self.project), data=request, error="invalid_input")
        self.call(*self.at, "record", "--automatic", data=request, error="invalid_input")
        self.call(*self.at, "record", "--work-dir", str(self.project), data=request, error="invalid_input")

    def test_binding_project_identity_user_isolation_and_revocation(self):
        work_dir = self.root / "代码目录"
        work_dir.mkdir()
        before = self.db.read_bytes()
        first = self.request("original", progress("核对管理项目甲"))
        other_home = self.root / "另一位用户"
        error = self.automatic(first, home=other_home, error="followup_not_authorized")["error"]
        self.assertEqual(error["details"]["reason"], "binding_missing")
        self.assertFalse(other_home.exists())
        self.automatic(first, work_dir=work_dir, error="followup_not_authorized")

        other_project = self.root / "另一管理项目"
        other_project.mkdir()
        other_identity = self.call("init", "--enable-followup", project=other_project, data={"name": "另一合成项目"})
        other_task = self.write("task-create", "create", other_identity, project=other_project,
                                title="同号任务")["result"]["task"]
        self.assertEqual(self.task["number"], other_task["number"])
        other_db = project_db(other_project)
        other_before = other_db.read_bytes()
        self.call(*self.at, "followup", "apply", "--work-dir", str(work_dir), "--write-instructions",
                  "--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"])
        other_request = {**first, **self.identity_fields(other_identity), "task_id": other_task["task_id"]}
        self.automatic(other_request, project=other_project, work_dir=work_dir, error="project_mismatch")
        for field, error in (("project_id", "project_mismatch"), ("data_generation", "generation_mismatch")):
            self.automatic({**first, field: other_identity[field]}, work_dir=work_dir, error=error)
        self.automatic({**first, "task_id": other_task["task_id"]}, work_dir=work_dir, error="task_not_found")
        self.automatic({**first, "task_id": self.task["number"]}, work_dir=work_dir, error="task_not_found")
        instructions = work_dir / "AGENTS.md"
        original_instructions = instructions.read_bytes()
        instructions.write_bytes(b"# Synthetic instructions")
        error = self.automatic(first, work_dir=work_dir, error="followup_not_authorized")["error"]
        self.assertEqual(error["details"]["reason"], "instructions_missing")
        instructions.write_bytes(original_instructions)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(other_db.read_bytes(), other_before)

        receipt = self.automatic(first, work_dir=work_dir, cwd=other_project)
        saved = receipt["result"]["records"][0]["record_id"]
        after = self.db.read_bytes()
        self.call(*self.disable_args())
        error = self.automatic(first, work_dir=work_dir, error="followup_not_authorized")["error"]
        self.assertEqual(error["details"]["reason"], "disabled")
        fresh = self.request("after-revocation", progress("撤销后的新结果"))
        self.automatic(fresh, work_dir=work_dir, error="followup_not_authorized")
        self.assertEqual(self.db.read_bytes(), after)
        self.assertEqual(instructions.read_bytes(), original_instructions)
        self.assertEqual(self.call(*self.at, "record-get", saved)["result"]["body_md"], first["records"][0]["body_md"])
        self.call(*self.at, "record", data={**fresh, "task_id": self.task["number"]})

    def test_task_scope_batch_rollback_and_terminal_task_protection(self):
        first = self.request("phase", progress("阶段验收通过"))
        before = self.db.read_bytes()
        project_scope = {key: value for key, value in first.items()
                         if key not in ("task_id", "expected_revision", "expected_context_position")}
        self.automatic({**project_scope, "scope": "PROJECT"}, error="invalid_input")
        self.automatic({**first, "records": [*first["records"], item("GOAL", "不允许的类型")]}, error="invalid_input")
        self.automatic({**first, "expected_revision": first["expected_revision"] + 1}, error="revision_conflict")
        self.assertEqual(self.db.read_bytes(), before)
        accepted = self.automatic(first)
        proof = accepted["result"]["records"][0]["record_id"]
        self.write("task-complete", "user-complete", self.identity, args=self.at, task_id=self.task["task_id"],
                   expected_revision=self.task["revision"], completed_scope="用户确认全部结束",
                   evidence=[{"type": "RECORD", "target_record_id": proof}])
        cancelled = self.write("task-create", "extra", self.identity, args=self.at,
                               title="待取消合成任务")["result"]["task"]
        self.write("task-cancel", "user-cancel", self.identity, args=self.at, task_id=cancelled["task_id"],
                   expected_revision=cancelled["revision"], reason="用户撤回样本")
        before = self.db.read_bytes()
        for task, status in ((self.task, "DONE"), (cancelled, "CANCELLED")):
            request = self.request(f"after-{status}", progress("终止后的历史记录"), task=task)
            error = self.automatic(request, error="task_state_conflict")["error"]
            self.assertEqual(error["details"]["status"], status)
        self.assertEqual(self.automatic(first), accepted)
        self.assertEqual(self.db.read_bytes(), before)
        manual = {**request, "task_id": cancelled["number"]}
        self.call(*self.at, "record", data=manual)
        before = self.db.read_bytes()
        self.automatic(manual, error="operation_conflict")
        self.assertEqual(self.db.read_bytes(), before)

    def test_requires_schema_four_but_keeps_manual_context_on_old_projects(self):
        old = source_at(HISTORICAL_REVISIONS[3], self.root / "schema-three-cli",
                        (*CONTEXT_FILES, "schema_lifecycle.sql"))
        older = self.root / "原 schema 三项目"
        older.mkdir()
        identity = self.call("init", project=older, cli=old, data={"name": "原库"})
        task = self.write("task-create", "old-create", identity, project=older, cli=old,
                          title="旧任务")["result"]["task"]
        self.call("--project", str(older), "init", "--enable-followup", data={"name": "原库"})
        request = {**self.request("old", progress("旧库记录")), **self.identity_fields(identity),
                   "task_id": task["task_id"], "expected_revision": task["revision"]}
        path = project_db(older)
        before = path.read_bytes()
        self.automatic(request, project=older, work_dir=older, error="upgrade_required")
        self.assertEqual(path.read_bytes(), before)
        self.call("--project", str(older), "record", data=request)

    def test_active_run_requires_its_native_owner_and_preserves_paused_state(self):
        _, session = NATIVE_SOURCES["codex"]
        claimed = self.write("claim", "claim", self.identity, args=self.at, task_id=self.task["task_id"],
                             expected_revision=self.task["revision"], client="codex", session_id=session)["result"]["task"]
        run = claimed["active_run"]["run_id"]
        request = self.request("in-progress", progress("进行中的阶段复核"))
        self.automatic({**request, "run_id": run})
        current = self.context()["task"]
        self.assertEqual((current["status"], current["revision"], current["active_run"]),
                         ("IN_PROGRESS", claimed["revision"], claimed["active_run"]))
        paused = self.write("task-pause", "pause", self.identity, args=self.at, task_id=self.task["task_id"],
                            expected_revision=claimed["revision"])["result"]["task"]
        before = self.db.read_bytes()
        owner_request = self.request("owner", progress("暂停前的阶段复核"))
        self.automatic(owner_request, error="stale_run")
        foreign_request = self.request("foreign", progress("另一会话尝试写入"), client="dsh")
        self.automatic({**foreign_request, "run_id": run}, error="stale_run")
        other_session = "synthetic-other-codex-thread"
        self.automatic({**owner_request, "run_id": run, "session_id": other_session},
                       markers={"CODEX_THREAD_ID": other_session}, error="stale_run")
        self.assertEqual(self.db.read_bytes(), before)
        receipt = self.automatic({**owner_request, "run_id": run})
        saved = self.call(*self.at, "record-get", receipt["result"]["records"][0]["record_id"])["result"]
        self.assertEqual((saved["client"], saved["session_id"], saved["run_id"]), ("codex", session, run))
        current = self.context()["task"]
        self.assertEqual((current["status"], current["revision"], current["active_run"]),
                         ("PAUSED", paused["revision"], paused["active_run"]))

    def test_rechecks_workspace_after_waiting_for_project_transaction(self):
        work_dir = self.root / "代码目录"
        work_dir.mkdir()
        self.call(*self.at, "followup", "apply", "--work-dir", str(work_dir), "--write-instructions",
                  "--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"])
        request = self.request("workspace-changed", progress("旧目录的结果"))
        variable, session = NATIVE_SOURCES["codex"]
        before = self.db.read_bytes()

        def replace_workspace_before_opening_project(path, mode):
            if path == self.db and mode == "rw":
                moved = work_dir.with_name("移出的代码目录")
                work_dir.rename(moved)
                work_dir.mkdir()
                (work_dir / "AGENTS.md").write_bytes((moved / "AGENTS.md").read_bytes())
            return connect(path, mode)

        with patch.dict(os.environ, session_env(self.home, {variable: session}), clear=True), \
                patch("worklog_followup.connect", side_effect=replace_workspace_before_opening_project):
            with self.assertRaises(WorklogError) as failure:
                automatic_record(self.project, work_dir, request)
        self.assertEqual(failure.exception.code, "followup_not_authorized")
        self.assertEqual(failure.exception.details["reason"], "binding_invalid")
        self.assertEqual(self.db.read_bytes(), before)

    def test_does_not_block_on_instruction_file_replaced_with_a_pipe(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("named pipes are unavailable on this platform")
        request = self.request("pipe", progress("普通文件已失效"))
        variable, session = NATIVE_SOURCES["codex"]
        instructions = self.project.resolve() / "AGENTS.md"
        before = self.db.read_bytes()
        open_file = os.open

        def open_after_replacement(path, flags, *args, **kwargs):
            if path == instructions:
                self.assertTrue(flags & os.O_NONBLOCK)
                instructions.unlink()
                os.mkfifo(instructions)
            return open_file(path, flags, *args, **kwargs)

        with patch.dict(os.environ, session_env(self.home, {variable: session}), clear=True), \
                patch("worklog_followup.os.open", side_effect=open_after_replacement):
            with self.assertRaises(WorklogError) as failure:
                automatic_record(self.project, self.project, request)
        self.assertEqual(failure.exception.code, "followup_not_authorized")
        self.assertEqual(failure.exception.details["reason"], "instructions_invalid")
        self.assertEqual(self.db.read_bytes(), before)

    def test_project_commit_precedes_waiting_revocation(self):
        request = self.request("race", progress("正在提交的记录"))
        variable, session = NATIVE_SOURCES["codex"]
        other_variable, other_session = NATIVE_SOURCES["opencode"]
        config = self.home / ".local" / "share" / "worklog" / "followup.sqlite3"
        with closing(connect(self.db, "rw")) as project_lock, closing(connect(self.db, "ro")) as project_reader, \
                closing(connect(config, "rw")) as config_probe, \
                subprocess.Popen(self.command(*self.record_args(self.project, self.project)), stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.project,
                                 env=session_env(self.home, {variable: session})) as writer:
            project_lock.execute("BEGIN IMMEDIATE")
            writer.stdin.write(json.dumps(request).encode())
            writer.stdin.close()
            writer.stdin = None
            self.wait_for_write_lock(config_probe, writer)
            self.assertIsNone(writer.poll())
            # The read transaction allows the project write to begin but holds up its commit.
            project_reader.execute("BEGIN")
            project_reader.execute("SELECT name FROM project").fetchone()
            project_lock.rollback()
            self.wait_for_write_lock(project_lock, writer)
            with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                config_probe.execute("BEGIN IMMEDIATE")
            self.assertIsNone(writer.poll())
            with subprocess.Popen(self.command(*self.disable_args()), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=self.project,
                                  env=session_env(self.home, {other_variable: other_session})) as revoker:
                with self.assertRaises(subprocess.TimeoutExpired):
                    revoker.communicate(timeout=0.2)
                project_reader.rollback()
                receipt = self.reply(writer.wait(timeout=8), writer.stdout.read(), writer.stderr.read())
                output, diagnostic = revoker.communicate(timeout=8)
                revoked = self.reply(revoker.returncode, output, diagnostic)
        self.assertTrue(revoked["result"]["revoked"])
        before = self.db.read_bytes()
        fresh = self.request("after-race", progress("撤销后另一个成果"))
        self.automatic(fresh, error="followup_not_authorized")
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual([row["record_id"] for row in self.context()["progress"]],
                         [receipt["result"]["records"][0]["record_id"]])


if __name__ == "__main__":
    import unittest

    unittest.main()
