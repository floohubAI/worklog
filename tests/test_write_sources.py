"""Verify the CLI distinguishes native chat writes from independent manual writes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from threading import Event
from unittest.mock import patch

from test_context import CLI, ROOT, ContextCase, invoke, isolated_home, progress
import worklog
import worklog_followup as followup
import worklog_submission as submission
from worklog_store import WorklogError, append_change, connect, create_task, json_text, project_db


class WriteSourcesTest(ContextCase):
    def setUp(self):
        super().setUp()
        self.args = ("--project", str(self.project))
        self.host = {"CODEX_THREAD_ID": "synthetic-codex-thread"}
        self.identity = self.call(*self.args, "init", "--enable-followup", data={"name": "合成项目"})
        self.task = self.write("task-create", "manual", self.identity, args=self.args,
                               title="合成样本")["result"]["task"]
        self.config = self.home / ".local" / "share" / "worklog" / "followup.sqlite3"

    def cli(self, command, data=None, *, marks=None, cwd=None, error=None, path=None, restore_version=None, chat=False):
        env = {**isolated_home(self.home), **(marks or {})}
        payload = data if isinstance(data, bytes) else json_text(data or {}).encode()
        version_args = ["--restore-version", restore_version] if restore_version is not None else []
        chat_args = ["--chat"] if chat else []
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), "--project", str(path or self.project), *version_args, *chat_args, command],
            cwd=cwd or self.project, env=env, input=payload, capture_output=True, timeout=15,
        )
        self.assertFalse(result.stderr, result.stderr)
        reply = json.loads(result.stdout)
        if error is not None:
            self.assertNotEqual(result.returncode, 0, reply)
            self.assertEqual(reply["error"]["code"], error, reply)
        else:
            self.assertEqual(result.returncode, 0, reply)
        return reply

    def request(self, operation, *records):
        current = self.call(*self.args, "context", "--task", self.task["task_id"])["result"]["task"]
        return {**self.identity_fields(self.identity), "operation_id": operation, "scope": "TASK",
                "task_id": self.task["task_id"], "expected_revision": current["revision"],
                "expected_context_position": current["context_position"], "records": list(records)}

    def chat_record(self, body, *, marks=None, cwd=None, error=None, path=None):
        return self.cli("record_write", body, marks=self.host if marks is None else marks, cwd=cwd,
                        error=error, path=path, chat=True)

    def chat_request(self, content, *, marks=None, cwd=None):
        reply = self.cli("task_get", {"task": self.task["task_id"]}, marks=self.host if marks is None else marks,
                         cwd=cwd, chat=True)["result"]
        task = reply["task"]
        return {"scope": "TASK", "authorization": "explicit_request", "read_token": reply["read_token"], "tasks": [
            {"task": task["task_id"], "expected_revision": task["revision"],
             "expected_context_position": task["context_position"], "records": [
                {"type": "PROGRESS", "action": "add", "content": content,
                 "details": {"processed_scope": ["隔离样本"]}},
             ]},
        ]}

    def test_ordinary_task_create_requires_confirmed_chat_entry(self):
        create = {**self.identity_fields(self.identity), "operation_id": "new-from-chat", "title": "另一个标题"}
        before = self.db.read_bytes()
        for marker in self.host, {"OPENCODE_SESSION_ID": "oc"}, {"DSH_SESSION_ID": "dsh"}:
            with self.subTest(marker=marker):
                self.cli("task-create", create, marks=marker, error="invalid_followup_source")
        self.assertEqual(before, self.db.read_bytes())
        result = self.cli("task-create", create)["result"]["task"]
        self.assertEqual((result["title"], result["status"]), ("另一个标题", "TODO"))

    def test_source_errors_are_distinguished_before_business_json(self):
        invalid_markers = (
            {"WORKLOG_CODEX_SKILL": "1"}, {"CODEX_SESSION_ID": "not-thread-id"},
            {"WORKLOG_CHAT_HOST": "dsh"}, {"OPENCODE": "1"}, {"CODEX_THREAD_ID": ""},
            {**self.host, "OPENCODE_SESSION_ID": "oc"}, {**self.host, "WORKLOG_CHAT_HOST": "dsh"},
        )
        before = self.db.read_bytes()
        for marker in invalid_markers:
            with self.subTest(marker=marker):
                self.cli("record", b"not JSON", marks=marker, error="invalid_followup_source")
        request = self.chat_request("进展")
        for field, value in (("client", "human"), ("session_id", "borrowed")):
            with self.subTest(field=field):
                self.chat_record({**request, field: value}, error="invalid_input")
        self.assertEqual(self.db.read_bytes(), before)

    def test_ordinary_chat_record_preserves_the_native_source_on_a_valid_append(self):
        for client, variable in (("codex", "CODEX_THREAD_ID"), ("opencode", "OPENCODE_SESSION_ID"),
                                 ("dsh", "DSH_SESSION_ID"), ("agy", "ANTIGRAVITY_CONVERSATION_ID")):
            with self.subTest(client=client):
                identity = "synthetic-" + client
                markers = {variable: identity}
                request = self.chat_request("已完成合成工作", marks=markers)
                receipt = self.chat_record(request, marks=markers)["result"]["items"][0]
                record_id, = receipt["records"]
                stored = self.call(*self.args, "record-get", record_id)["result"]
                self.assertEqual((stored["client"], stored["session_id"], stored["run_id"]),
                                 (client, identity, None))
        task = self.call(*self.args, "context", "--task", self.task["task_id"])["result"]["task"]
        self.assertEqual((task["status"], task["active_run"]), ("TODO", None))

    def test_confirmation_only_records_reject_the_whole_batch(self):
        before = self.db.read_bytes()
        for record_type, reason in (("DECISION", "confirmation_required"), ("GOAL", "invalid_input")):
            with self.subTest(record_type=record_type):
                request = self.chat_request("不应单独写入的进展")
                item = request["tasks"][0]
                records = [*item["records"], {"type": record_type, "action": "add", "content": "未经确认"}]
                result = self.chat_record({**request, "tasks": [{**item, "records": records}]})["result"]
                attempt, = result["items"]
                self.assertEqual((attempt["status"], attempt["reason"], attempt["committed"]),
                                 ("failed", reason, False))
        self.assertEqual(self.db.read_bytes(), before)

    def test_ordinary_chat_checks_actual_binding_and_existing_run(self):
        workspace = self.root / "另一工作区"
        workspace.mkdir()
        changes = self.chat_request("核验目录")
        before = self.db.read_bytes()
        self.chat_record(changes, cwd=workspace, error="followup_not_authorized")
        guard = ("--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"])
        self.call(*self.args, "followup", "apply", "--work-dir", str(workspace), "--write-instructions", *guard)
        self.chat_record(changes, cwd=workspace, error="work_directory_changed")
        local = self.chat_request("确认目录", cwd=workspace)
        alternate = self.root / "同名项目"
        alternate.mkdir()
        self.call("--project", str(alternate), "init", project=alternate, data={"name": "合成项目"})
        other = project_db(alternate)
        other_before = other.read_bytes()
        self.chat_record(local, cwd=workspace, path=alternate, error="project_mismatch")
        self.assertEqual(other.read_bytes(), other_before)
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            workspace.chmod(0o555)
            try:
                response = self.chat_record(local, cwd=workspace, error="followup_not_authorized")
                self.assertEqual(response["error"]["details"]["reason"], "work_directory_not_writable")
            finally:
                workspace.chmod(0o755)
        (workspace / "AGENTS.md").write_text("合成指令已经移除。", encoding="utf-8")
        self.chat_record(local, cwd=workspace, error="followup_not_authorized")
        self.assertEqual(self.db.read_bytes(), before)
        claimed = self.baseline_write("claim", "other-run", self.identity, args=self.args,
                                      task_id=self.task["task_id"], expected_revision=self.task["revision"],
                                      client="opencode", session_id="other-owner")["result"]
        ownership = self.chat_request("另一会话记录新进展")
        item, = self.chat_record(ownership)["result"]["items"]
        self.assertEqual(item["status"], "saved")
        task = self.call(*self.args, "context", "--task", self.task["task_id"])["result"]["task"]
        self.assertEqual(task["active_run"], claimed["task"]["active_run"])

    def test_schema_four_independent_title_creation_is_retained(self):
        project = self.root / "隔离旧库"
        project.mkdir()
        database_path = project_db(project)
        database_path.parent.mkdir()
        with closing(connect(database_path, "rwc")) as db:
            db.executescript("\n".join((ROOT / name).read_text() for name in (
                "schema.sql", "schema_context.sql", "schema_lifecycle.sql", "schema_v4.sql",
            )))
            db.execute("INSERT INTO project VALUES (1, 'schema-four', 'original-generation', '旧库')")
            db.execute("PRAGMA user_version = 4")
        request = {"project_id": "schema-four", "data_generation": "original-generation",
                   "operation_id": "create-legacy", "title": "人工标题"}
        original = database_path.read_bytes()
        self.cli("task-create", request, marks=self.host, path=project, error="invalid_followup_source")
        self.assertEqual(database_path.read_bytes(), original)
        self.cli("task-create", {**request, "tags": ["release"]}, path=project, error="upgrade_required")
        self.assertEqual(database_path.read_bytes(), original)
        receipt = self.cli("task-create", {**self.identity_fields(self.identity), "operation_id": "priority",
                                           "title": "当前库标题", "priority": "p1"})
        task = receipt["result"]["task"]["task_id"]
        self.assertEqual(self.call(*self.args, "task-get", task)["result"]["priority"], "p1")
        created = self.cli("task-create", {**request, "priority": "p1"}, path=project)
        self.assertEqual(self.call("--project", str(project), "task-get",
                                   created["result"]["task"]["task_id"], project=project)["result"]["priority"], "p1")
        with closing(connect(database_path, "ro")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual([tuple(row) for row in db.execute("SELECT title,status FROM tasks")],
                             [("人工标题", "TODO")])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM context_records WHERE kind = 'GOAL'").fetchone()[0], 0)

        historical = {**request, "operation_id": "legacy-priority-existing", "priority": "p1"}
        attribution = hashlib.sha256(json_text(["task-create", historical]).encode("utf-8")).hexdigest()
        at = "2026-12-17T00:00:00+00:00"
        with closing(connect(database_path, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old_id, _ = create_task(db, historical, at)
            append_change(db, "task-create", historical["operation_id"], attribution, at, old_id)
        original = database_path.read_bytes()
        replayed = self.cli("task-create", historical, path=project)["result"]
        self.assertEqual(replayed["task"]["task_id"], old_id)
        self.assertEqual(database_path.read_bytes(), original)

    def test_migration_is_explicit_and_versions_change_only_with_authority(self):
        config = self.config
        disabled = self.root / "未开启跟进"
        disabled.mkdir()
        self.call("init", project=disabled, data={"name": "未开启"})
        original = config.read_bytes()
        registry = config.with_name("projects.json")
        registry_original = registry.read_bytes()
        self.call(*self.args, "followup", "status", "--work-dir", str(self.project))
        self.assertEqual(config.read_bytes(), original)
        project_original = self.db.read_bytes()
        with patch.object(followup, "config_path", return_value=config):
            followup.migrate_config()
            self.assertEqual(registry.read_bytes(), registry_original)
            ready, state = followup.status(self.project)
            _, off = followup.status(disabled)
            self.assertTrue(state["enabled"])
            self.assertFalse(off["enabled"])
            self.assertTrue(off["authorization_version"])
            self.assertTrue(state["authorization_version"])
            self.assertTrue(state["binding_version"])
            self.assertNotEqual(state["binding_version"], off["binding_version"])
            created_after_migration = self.root / "迁移后新绑定"
            created_after_migration.mkdir()
            new_project = self.call("init", project=created_after_migration, data={"name": "新绑定"})
            _, newly_bound = followup.status(created_after_migration)
            self.assertFalse(newly_bound["can_write"])
            self.assertEqual(newly_bound["reason"], "disabled")
            self.assertTrue(newly_bound["authorization_version"])
            self.assertNotEqual(newly_bound["authorization_version"], off["authorization_version"])
            revoked = followup.disable(created_after_migration, new_project["project_id"], new_project["data_generation"])
            self.assertFalse(revoked[1]["revoked"])
            self.assertEqual(followup.status(created_after_migration)[1], newly_bound)
            followup.migrate_config()
            self.assertEqual(followup.status(self.project)[1], state)
            followup.apply(self.project, self.project, ready["project_id"], ready["data_generation"],
                           write_instructions=True, enable=True)
            self.assertEqual(followup.status(self.project)[1], state)
            followup.disable(self.project, ready["project_id"], ready["data_generation"])
            revoked = followup.status(self.project)[1]
            self.assertFalse(revoked["enabled"])
            self.assertNotEqual(revoked["authorization_version"], state["authorization_version"])
            self.assertEqual(revoked["binding_version"], state["binding_version"])
            followup.disable(self.project, ready["project_id"], ready["data_generation"])
            self.assertEqual(followup.status(self.project)[1], revoked)
            followup.apply(self.project, self.project, ready["project_id"], ready["data_generation"],
                           write_instructions=False, enable=True)
            fresh = followup.status(self.project)[1]
            self.assertTrue(fresh["enabled"])
            self.assertNotIn(fresh["authorization_version"],
                             (state["authorization_version"], revoked["authorization_version"]))
            self.assertEqual(fresh["binding_version"], state["binding_version"])

            shadow = self.root / "旧项目目录"
            self.project.rename(shadow)
            self.project.mkdir()
            (shadow / "AGENTS.md").rename(self.project / "AGENTS.md")
            (shadow / ".worklog").rename(self.project / ".worklog")
            # Same path and data, new working-directory identity.
            followup.apply(self.project, self.project, ready["project_id"], ready["data_generation"],
                           write_instructions=True, enable=True)
            rebound = followup.status(self.project)[1]
            self.assertNotEqual(rebound["binding_version"], fresh["binding_version"])
            self.assertEqual(rebound["authorization_version"], fresh["authorization_version"])
        self.assertEqual(self.db.read_bytes(), project_original)
        with closing(connect(config, "ro")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            grants = [tuple(row) for row in db.execute("SELECT enabled FROM authorizations ORDER BY enabled")]
            self.assertEqual(grants, [(0,), (0,), (1,)])

    def test_failed_migration_rolls_back_its_schema_and_data(self):
        config = self.config
        with closing(connect(config, "rw")) as db:
            db.execute("CREATE TRIGGER interrupt_migration BEFORE UPDATE ON authorizations"
                       " BEGIN SELECT RAISE(ABORT,'synthetic migration failure'); END")
        baseline = config.read_bytes()
        with patch.object(followup, "config_path", return_value=config):
            with self.assertRaisesRegex(sqlite3.Error, "synthetic migration failure"):
                followup.migrate_config()
            self.assertTrue(followup.status(self.project)[1]["can_write"])
        self.assertEqual(config.read_bytes(), baseline)
        self.assertFalse(followup.config_format_path(config).exists())
        with closing(connect(config, "ro")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_migrated_configuration_rejects_version_downgrade_and_lost_file(self):
        old_copy = self.root / "authorization-before-revocation"
        shutil.copyfile(self.config, old_copy)
        with patch.object(followup, "config_path", return_value=self.config):
            followup.migrate_config()
            followup.disable(self.project, self.identity["project_id"], self.identity["data_generation"])
        request = self.chat_request("不得执行")
        before = self.db.read_bytes()
        with closing(connect(self.config, "rw")) as db:
            db.execute("PRAGMA user_version = 1")
        self.chat_record(request, error="invalid_followup_config")
        self.assertEqual(self.db.read_bytes(), before)
        marker = followup.config_format_path(self.config)
        ready_bytes = marker.read_bytes()
        marker.unlink()
        self.chat_record(request, error="invalid_followup_config")
        self.assertEqual(self.db.read_bytes(), before)
        marker.write_bytes(ready_bytes)
        shutil.copyfile(old_copy, self.config)
        self.chat_record(request, error="invalid_followup_config")
        self.assertEqual(self.db.read_bytes(), before)
        self.config.unlink()
        options = (*self.args, "followup", "apply", "--work-dir", str(self.project), "--enable",
                   "--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"])
        result = self.call(*options, error="followup_setup_failed")
        self.assertEqual(result["error"]["details"]["reason_code"], "invalid_followup_config")
        self.assertFalse(self.config.exists())
        self.assertEqual(self.db.read_bytes(), before)

    def test_old_v2_configuration_replacement_cannot_restore_a_revoked_grant(self):
        previous = self.root / "旧版授权配置副本"
        with patch.object(followup, "config_path", return_value=self.config):
            followup.migrate_config()
            self.assertTrue(followup.status(self.project)[1]["can_write"])
            shutil.copyfile(self.config, previous)
            followup.disable(self.project, self.identity["project_id"], self.identity["data_generation"])
            self.assertFalse(followup.status(self.project)[1]["can_write"])

        request = self.chat_request("不得恢复旧授权")
        before = self.db.read_bytes()
        previous.replace(self.config)
        self.chat_record(request, error="invalid_followup_config")
        self.assertEqual(self.db.read_bytes(), before)

    def test_pending_format_marker_requires_explicit_recovery_on_the_same_file(self):
        original_writer = followup.write_config_format
        marker_path = followup.config_format_path(self.config)
        ready = followup.config_format_value(followup.config_file_id(self.config), "ready")

        def interrupt_publish(path, value):
            if value == ready:
                raise OSError("injected failure after SQLite commit")
            original_writer(path, value)

        with patch.object(followup, "config_path", return_value=self.config):
            with patch.object(followup, "write_config_format", side_effect=interrupt_publish):
                with self.assertRaisesRegex(OSError, "after SQLite commit"):
                    followup.migrate_config()
            self.assertTrue(marker_path.exists())
            with self.assertRaises(WorklogError) as failure:
                followup.status(self.project)
            self.assertEqual(failure.exception.code, "invalid_followup_config")
            with closing(connect(self.config, "ro")) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            followup.migrate_config()
            self.assertTrue(followup.status(self.project)[1]["can_write"])
            self.assertEqual(marker_path.read_bytes(), ready)

    def test_v2_records_and_rejects_corrupt_version_tokens(self):
        with patch.object(followup, "config_path", return_value=self.config):
            followup.migrate_config()
        valid = self.chat_request("新版配置授权后写入")
        self.chat_record(valid)
        before = self.db.read_bytes()
        for table, field in (("authorizations", "authorization_version"), ("directory_bindings", "binding_version")):
            with closing(connect(self.config, "rw")) as db:
                prior = db.execute(f"SELECT {field} FROM {table}").fetchone()[0]
                db.execute(f"UPDATE {table} SET {field} = 'invalid-token'")
            invalid = self.chat_request("损坏配置拒绝")
            response = self.chat_record(invalid, error="followup_not_authorized")
            self.assertEqual(response["error"]["details"]["reason"], "configuration_version_missing")
            self.assertEqual(self.db.read_bytes(), before)
            with closing(connect(self.config, "rw")) as db:
                db.execute(f"UPDATE {table} SET {field} = ?", (prior,))

    def test_physical_database_marker_cannot_be_bypassed_through_file_symlink(self):
        alias = self.root / "别名工作区"
        alias.mkdir()
        path = project_db(alias)
        path.parent.mkdir()
        path.symlink_to(self.db)
        other_home = self.root / "第二套配置"
        identity = self.identity_fields(self.identity)
        code, reply = invoke(CLI, alias, "--project", str(alias), "projects", "register", home=other_home)
        self.assertEqual(code, 0, reply)
        code, reply = invoke(CLI, alias, "--project", str(alias), "followup", "apply", "--work-dir", str(alias),
                             "--write-instructions", "--enable", "--project-id", identity["project_id"],
                             "--data-generation", identity["data_generation"], home=other_home)
        self.assertEqual(code, 0, reply)
        request = self.chat_request("不得经别名写入")
        marker = self.db.with_name("restore-state.json")
        state = {**identity, "restore_version": "a2027b03-52fb-4dd1-8d04-720bee83f4b7", "state": "restoring"}
        marker.write_text(json_text(state), encoding="utf-8")
        before = self.db.read_bytes()
        self.chat_record(request, error="project_restoring")
        completed = subprocess.run(
            [sys.executable, "-B", str(CLI), "--project", str(alias), "--chat", "record_write"],
            cwd=alias, env={**isolated_home(other_home), **self.host}, input=json_text(request).encode(),
            capture_output=True, timeout=15,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["error"]["code"], "project_file_changed")
        self.assertEqual(self.db.read_bytes(), before)

    def test_restore_marker_blocks_writes_when_not_ready(self):
        marker = self.db.with_name("restore-state.json")
        self.assertIsNone(followup.read_restore_version(self.db, self.identity))
        self.assertFalse(marker.exists())
        metadata = self.identity_fields(self.identity)
        version = "a2027b03-52fb-4dd1-8d04-720bee83f4b7"
        state = {**metadata, "restore_version": version, "state": "restoring"}
        ordinary = self.chat_request("恢复核验后写入")
        create = {**metadata, "operation_id": "manual-restore", "title": "恢复验证"}
        before = self.db.read_bytes()
        for content, code in (
            (json_text(state), "project_restoring"),
            ("{!", "invalid_restore_state"),
            (json_text({**state, "state": "ready", "project_id": "other"}), "invalid_restore_state"),
        ):
            marker.write_text(content, encoding="utf-8")
            self.chat_record(ordinary, error=code)
            self.cli("task-create", create, error=code)
            self.assertEqual(self.db.read_bytes(), before)
        marker.write_text(json_text({**state, "state": "ready"}), encoding="utf-8")
        self.assertEqual(followup.read_restore_version(self.db, self.identity), version)
        self.chat_record(ordinary, error="work_directory_changed")
        self.cli("task-create", create, error="restore_version_changed")
        self.assertEqual(self.db.read_bytes(), before)
        self.chat_record(self.chat_request("恢复核验后写入"))
        self.cli("task-create", create, restore_version=version)

    def ready_restore_marker(self):
        self.db.with_name("restore-state.json").write_text(json_text({
            **self.identity_fields(self.identity), "restore_version": "a2027b03-52fb-4dd1-8d04-720bee83f4b7",
            "state": "ready",
        }), encoding="utf-8")

    def during_wait(self, operation, *, connect_path, lock_path, change, code, reason=None):
        received = Event()
        original = connect

        def observe_before_connect(path, mode):
            if path == connect_path and mode == "rw":
                received.set()
            return original(path, mode)

        before = self.db.read_bytes()
        with patch.object(followup, "config_path", return_value=self.config), patch.object(
            followup, "connect", side_effect=observe_before_connect
        ), patch.object(worklog, "connect", side_effect=observe_before_connect), ThreadPoolExecutor(
            max_workers=1
        ) as executor, closing(connect(lock_path, "rw")) as held:
            held.execute("BEGIN IMMEDIATE")
            reply = executor.submit(operation)
            self.assertTrue(received.wait(3), "The writer did not reach its second connection.")
            change()
            held.rollback()
            with self.assertRaises(WorklogError) as error:
                reply.result(timeout=10)
        self.assertEqual(error.exception.code, code)
        if reason is not None:
            self.assertEqual(error.exception.details["reason"], reason)
        self.assertEqual(self.db.read_bytes(), before)

    def queued_record(self, content, change, *, lock_on_config=False):
        request = self.chat_request(content)
        lock_path = self.config if lock_on_config else self.db
        received = Event()
        before = self.db.read_bytes()
        actor = {"client": "codex", "session_id": self.host["CODEX_THREAD_ID"], "root_session_id": None}

        def observe_before_connect(path, mode):
            if path == lock_path and mode == "rw":
                received.set()
            return connect(path, mode)

        with patch.object(followup, "config_path", return_value=self.config), patch.object(
            followup, "connect", side_effect=observe_before_connect
        ), patch.object(submission, "config_path", return_value=self.config), patch.object(
            submission, "connect", side_effect=observe_before_connect
        ), ThreadPoolExecutor(
            max_workers=1
        ) as executor, closing(connect(lock_path, "rw")) as held:
            held.execute("BEGIN IMMEDIATE")
            reply = executor.submit(submission.submit_chat_records, self.project, self.project, actor, request)
            self.assertTrue(received.wait(3), "The writer did not reach the locked connection.")
            change()
            held.rollback()
            result = reply.result(timeout=10)[1]
        self.assertEqual(result["items"][0]["status"], "failed", result)
        self.assertEqual(self.db.read_bytes(), before)
        return result["items"][0]

    def test_restore_version_is_rechecked_after_waiting_for_project_lock(self):
        item = self.queued_record("恢复时等待项目锁", self.ready_restore_marker)
        self.assertEqual(item["reason"], "restore_version_changed")

    def test_restore_version_is_bound_before_waiting_for_config_lock(self):
        item = self.queued_record("恢复时等待配置锁", self.ready_restore_marker, lock_on_config=True)
        self.assertIn(item["reason"], ("work_directory_changed", "restore_version_changed"), item)

    def test_config_change_during_project_wait_rejects_old_connection(self):
        for replacing in (False, True):
            with self.subTest(replacing=replacing):
                old = self.root / f"saved-config-{replacing}"
                copied = self.root / "replacement-config"
                shutil.copyfile(self.config, copied)

                def change():
                    self.config.rename(old)
                    if replacing:
                        copied.rename(self.config)

                item = self.queued_record(f"隔离配置换库-{replacing}", change)
                self.assertEqual(item["reason"], "invalid_followup_config")
                old.replace(self.config)

    def test_config_replacement_after_writes_rolls_back_the_batch(self):
        before = self.db.read_bytes()
        copied = self.root / "new-config"
        with patch.object(followup, "config_path", return_value=self.config):
            followup.migrate_config()
        request = self.chat_request("事务尾更换配置")
        shutil.copyfile(self.config, copied)
        original = submission.save_chat_records
        actor = {"client": "codex", "session_id": self.host["CODEX_THREAD_ID"], "root_session_id": None}

        def replace_after_write(*args, **kwargs):
            receipt = original(*args, **kwargs)
            self.config.rename(self.root / "detached-config")
            copied.rename(self.config)
            return receipt

        with patch.object(followup, "config_path", return_value=self.config), patch.object(
            submission, "save_chat_records", side_effect=replace_after_write
        ), patch.object(submission, "config_path", return_value=self.config):
            result = submission.submit_chat_records(self.project, self.project, actor, request)[1]
        self.assertEqual(result["items"][0]["reason"], "invalid_followup_config")
        self.assertEqual(self.db.read_bytes(), before)

    def test_same_database_identity_replaced_while_waiting_on_config_is_rejected(self):
        replacement = self.root / "replacement-project"
        shutil.copyfile(self.db, replacement)
        original = self.root / "replaced-project"

        def change():
            self.db.rename(original)
            replacement.rename(self.db)

        item = self.queued_record("等锁期间项目同路径换库", change, lock_on_config=True)
        self.assertIn(item["reason"], ("work_directory_changed", "project_file_changed"), item)
        self.assertEqual(self.db.read_bytes(), original.read_bytes())

    def test_removing_managed_instructions_during_wait_rejects_write(self):
        path = self.project / "AGENTS.md"
        item = self.queued_record("等待锁时移除托管说明", lambda: path.write_text("用户保留的说明。"))
        self.assertEqual(item["reason"], "followup_not_authorized", item)

    def test_manual_record_rechecks_restore_version_after_waiting(self):
        args = worklog.arguments([*self.args, "record"])
        request = self.request("manual-wait", progress("等锁期间恢复"))
        with patch.object(worklog, "request_json", return_value=request), patch.object(
            followup, "chat_source", return_value=None
        ):
            self.during_wait(lambda: worklog.execute(args), connect_path=self.db, lock_path=self.db,
                             change=self.ready_restore_marker, code="restore_version_changed")


if __name__ == "__main__":
    import unittest

    unittest.main()
