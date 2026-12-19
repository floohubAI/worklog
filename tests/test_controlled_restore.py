"""Exercise restored projects through the real CLI, SQLite and shared panels."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
from select import select
import shutil
import sqlite3
import subprocess
import sys
from uuid import uuid4

from test_context import CLI, ContextCase, invoke, isolated_home
from worklog_store import connect, json_text, v2_min_after

FIXTURE_ENV = "WORKLOG13_OFFICIAL_FIXTURES"
BRIDGE = CLI.parent / "gui" / "shared"


class RestoreTest(ContextCase):
    def setUp(self):
        super().setUp()
        self.at = ("--project", str(self.project))
        self.fixture = os.environ.get(FIXTURE_ENV)
        if self.fixture:
            official = Path(self.fixture)
            self.manifest = json.loads((official / "manifest.json").read_text())
            self.db.parent.mkdir()
            shutil.copyfile(official / "schema-5-old-cli-backup.sqlite3", self.db)
            self.identity = self.manifest["5"]["guards"]
        else:
            self.identity = self.call(*self.at, "init", data={"name": "受控恢复隔离项目"})
            self.write("task-create", "seed-task", self.identity, args=self.at, title="已有任务")
        self.guard_args = ("--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"])
        self.marker = self.db.with_name("restore-state.json")
        self.backup = self.root / "isolated-backup.sqlite3"
        self.call(*self.at, "backup", "--output", str(self.backup))
        self.other_home = self.root / "other-home"

    def cli(self, *args, data=None, home=None, cwd=None, source=None, error=None):
        markers = {"CODEX_THREAD_ID": source} if isinstance(source, str) else source or {}
        result = subprocess.run([sys.executable, "-B", str(CLI), *self.at, *args], cwd=cwd or self.project,
                                env={**isolated_home(home or self.home), **markers}, input=json_text(data).encode(),
                                capture_output=True, timeout=15)
        self.assertEqual(result.stderr, b"", result.stderr)
        reply = json.loads(result.stdout)
        if error:
            self.assertNotEqual(result.returncode, 0, reply)
            self.assertEqual(reply["error"]["code"], error, reply)
            return reply["error"]
        self.assertEqual(result.returncode, 0, reply)
        return reply["result"]

    def bind(self, home, cwd):
        self.cli("projects", "register", home=home)
        self.cli("followup", "apply", "--work-dir", str(cwd), "--write-instructions", "--enable", *self.guard_args, home=home)
        self.assertTrue(self.cli("followup", "status", "--work-dir", str(cwd), home=home)["can_write"])

    def state(self, database=None):
        with closing(connect(database or self.db, "ro")) as db, db:
            db.execute("BEGIN")
            return list(db.iterdump())

    def chat_create_request(self, *, home=None, cwd=None, source):
        snapshot = self.cli("--chat", "task_list", data={"purpose": "attribution"},
                            home=home, cwd=cwd, source=source)
        return {"read_token": snapshot["read_token"], "snapshot_digest": snapshot["snapshot_digest"],
                "authorization": "confirmed", "title": "候选新任务", "goal": {"objective": "核对恢复版本"}}

    def bridge(self, home, name, args, *, client, view):
        script = """
import json
import sys
from panel_assets import RUNTIME_BATCH
from panel_bridge import call

request = json.load(sys.stdin)
result = call({"runtimeBatch": RUNTIME_BATCH, **request})
print(json.dumps(result["structuredContent"], ensure_ascii=False))
"""
        env = isolated_home(home)
        env["PYTHONPATH"] = os.pathsep.join((str(BRIDGE), str(CLI.parent)))
        reply = subprocess.run([sys.executable, "-B", "-c", script], cwd=self.project, env=env,
                               input=json_text({"surface": "dashboard", "name": name, "arguments": args,
                                                "client": client, "panelViewId": view}).encode(), capture_output=True, timeout=15)
        self.assertEqual((reply.returncode, reply.stderr), (0, b""), reply.stderr)
        return json.loads(reply.stdout)

    def restore(self, *, version=None, **kwargs):
        version_args = ("--restore-version", version) if version is not None else ()
        return self.cli(*version_args, "restore", "--backup", str(self.backup), *self.guard_args, **kwargs)

    def create_body(self, key):
        return {**self.identity_fields(self.identity), "operation_id": key, "title": "仅标题的人工新增"}

    def test_hard_link_cannot_give_same_database_an_independent_restore_marker(self):
        alias = self.root / "database-alias"
        alias_storage = alias / ".worklog"
        alias_storage.mkdir(parents=True)
        os.link(self.db, alias_storage / self.db.name)
        self.assertTrue(os.path.samestat(self.db.stat(), (alias_storage / self.db.name).stat()))
        before = self.state()
        self.restore(error="project_file_changed")
        self.call("--project", str(alias), "task-create", data=self.create_body("in-file-alias"),
                  error="project_file_changed")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.marker.exists())
        self.assertFalse((alias_storage / self.marker.name).exists())

    def test_same_database_and_public_identity_keep_old_views_and_requests_invalid_in_two_configs(self):
        if self.fixture:
            self.assertEqual(self.cli("restore-status"), {"state": "initial", "restore_version": None})
        before = self.state()
        initial_inode = self.db.stat()
        self.assertFalse(self.marker.exists())
        workspaces = [(self.home, self.project, "writer-a", "opencode"),
                      (self.other_home, self.root / "child-b", "writer-b", "dsh")]
        workspaces[1][1].mkdir()
        pending = []
        for index, (home, cwd, session, client) in enumerate(workspaces):
            self.bind(home, cwd)
            marker = "OPENCODE_SESSION_ID" if client == "opencode" else "DSH_SESSION_ID"
            source = {marker: session}
            view = str(uuid4())
            self.assertEqual(self.bridge(home, "worklog_panel_open", {}, client=client, view=view)["state"], "ready")
            dashboard = self.bridge(home, "open_worklog_dashboard", {}, client=client, view=view)
            self.assertEqual(dashboard["state"], "ready", dashboard)
            self.assertEqual(dashboard["taskViewId"], view)
            request = self.chat_create_request(home=home, cwd=cwd, source=source)
            old = {"command": "task-create", "taskViewId": view, "projectId": self.identity["project_id"],
                   "request": {"title": "恢复前打开的视图", "operation_id": f"view-old-{index}"}}
            pending.append((home, cwd, source, client, request, old))
        self.assertFalse(self.marker.exists())
        configs = [home / ".local/share/worklog/followup.sqlite3" for home, *_ in workspaces]
        config_contents = [path.read_bytes() for path in configs]
        backup_contents = self.backup.read_bytes()
        lock = self.db.with_name("restore.lock")
        with closing(connect(self.db, "rw")) as held, held:
            held.execute("BEGIN IMMEDIATE")
            with subprocess.Popen([sys.executable, "-B", str(CLI), *self.at, "restore", "--backup", str(self.backup),
                                   *self.guard_args], cwd=self.project, env=isolated_home(self.home),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                import fcntl
                from time import monotonic, sleep
                timeout = monotonic() + 5
                while monotonic() < timeout:
                    if lock.is_file():
                        with lock.open("rb") as probe:
                            try:
                                fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                break
                    sleep(0.01)
                else:
                    self.fail("The restore did not acquire its lock before waiting for SQLite.")
                self.assertFalse(self.marker.exists())
                self.assertIsNone(process.poll())
                held.rollback()
                output, error = process.communicate(timeout=15)
        self.assertEqual((process.returncode, error), (0, b""), error)
        restored = json.loads(output)
        self.assertEqual(restored["data_generation"], self.identity["data_generation"])
        self.assertTrue(os.path.samestat(self.db.stat(), initial_inode))
        self.assertEqual(self.state(), before)
        self.assertEqual([path.read_bytes() for path in configs], config_contents)
        self.assertEqual(self.backup.read_bytes(), backup_contents)
        version = restored["result"]["restore_version"]
        for index, (home, cwd, source, client, original, old) in enumerate(pending):
            self.assertEqual(self.cli("restore-status", home=home)["restore_version"], version)
            self.cli("--chat", "task_create", data=original, source=source, cwd=cwd, home=home,
                     error="work_directory_changed")
            stale_panel = self.bridge(home, "mutate_worklog_task", old, client=client, view=old["taskViewId"])
            self.assertEqual(stale_panel["code"], "stale_view")
            self.cli("task-create", data=self.create_body(f"stale-{index}"), cwd=cwd, home=home,
                     error="restore_version_changed")
        self.assertEqual(self.state(), before)
        self.cli("--restore-version", version, "task-create", data=self.create_body("explicit-new"))
        result = self.cli("--restore-version", version, "upgrade", "--backup", str(self.backup), error="already_upgraded")
        self.assertEqual(result["code"], "already_upgraded")
        fresh_state = self.state()
        fresh_marker = self.marker.read_bytes()
        other_cwd = workspaces[1][1]
        self.restore(home=self.other_home, cwd=other_cwd, error="restore_version_changed")
        self.assertEqual(self.state(), fresh_state)
        self.assertEqual(self.marker.read_bytes(), fresh_marker)
        current = self.cli("restore-status", home=self.other_home, cwd=other_cwd)
        recovered = self.restore(version=current["restore_version"], home=self.other_home, cwd=other_cwd)
        self.assertNotEqual(recovered["restore_version"], version)
        self.assertEqual(self.state(), before)
        self.restore(version=version, error="restore_version_changed")
        self.assertEqual(self.state(), before)

    def test_known_chat_source_cannot_restore_even_with_current_version(self):
        ready = self.restore()
        version = ready["restore_version"]
        self.cli("--restore-version", version, "task-create", data=self.create_body("protected-from-chat"))
        before = self.state()
        original_marker = self.marker.read_bytes()
        self.assertFalse(self.other_home.exists())
        native = {"OPENCODE_SESSION_ID": "independent-native-session"}
        self.assertEqual(self.cli("restore-status", home=self.other_home, source=native), {
            **self.identity_fields(self.identity), "state": "ready", "restore_version": version,
        })
        self.restore(version=version, home=self.other_home, source=native, error="confirmation_required")
        self.restore(version=version, home=self.other_home, source={"DSH_SHELL": "1"}, error="invalid_followup_source")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.marker.read_bytes(), original_marker)
        self.assertFalse(self.other_home.exists())

    def test_original_manual_task_creation_returns_the_old_event_after_restore_and_later_change(self):
        original = {**self.create_body("original-title-command"), "title": " 手工标题的原始空格 "}
        created = self.cli("task-create", data=original)
        saved = self.root / "known-manual-event.sqlite3"
        self.cli("backup", "--output", str(saved))
        self.backup = saved
        original_bytes = saved.read_bytes()
        ready = self.restore()
        self.assertEqual(saved.read_bytes(), original_bytes)
        target = created["task"]
        self.cli("--restore-version", ready["restore_version"], "task-set-priority", data={
            **self.identity_fields(self.identity), "task_id": target["task_id"], "expected_revision": target["revision"],
            "operation_id": "change-after-receipt", "priority": "p1",
        })
        before = self.state()
        self.assertEqual(self.cli("lookup", "--legacy-command", "task-create", data=original), created)
        self.assertEqual(self.cli("task-create", data=original), created)
        self.cli("lookup", "--legacy-command", "task-create", data={**original, "title": "变造历史标题"},
                 error="operation_conflict")
        self.assertEqual(self.state(), before)
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("UPDATE changes SET payload = json_set(payload, '$.task.status', 'DONE') WHERE operation_id = ?",
                       (original["operation_id"],))
        tampered = self.state()
        self.cli("lookup", "--legacy-command", "task-create", data=original, error="operation_evidence_damaged")
        self.cli("task-create", data=original, error="operation_evidence_damaged")
        self.assertEqual(self.state(), tampered)

    def test_real_interruption_leaves_restoring_and_blocks_upgrade_until_explicit_recovery(self):
        before = self.state()
        self.cli("task-create", data=self.create_body("inventoried-later-data"))
        prior_live_state = self.state()
        self.assertNotEqual(prior_live_state, before)
        fault = """
import os
import sys
import worklog
import worklog_upgrade as upgrade

script_fd, *args = sys.argv[1:]
original = upgrade.write_restore_state
def wait_after_database_copy(path, project, version, state):
    if state == "ready":
        os.write(int(script_fd), b"r")
        signal.pause()
    original(path, project, version, state)
import signal
upgrade.write_restore_state = wait_after_database_copy
raise SystemExit(worklog.main(args))
"""
        notify, writer = os.pipe()
        env = isolated_home(self.home)
        env["PYTHONPATH"] = str(CLI.parent)
        try:
            with subprocess.Popen([sys.executable, "-B", "-c", fault, str(writer), *self.at, "restore", "--backup",
                                   str(self.backup), *self.guard_args], cwd=self.project, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(writer,)) as process:
                self.assertTrue(select([notify], [], [], 8)[0], "The restore never reached its final verification.")
                self.assertEqual(os.read(notify, 1), b"r")
                interrupted = json.loads(self.marker.read_text(encoding="utf-8"))
                self.assertEqual(interrupted["state"], "restoring")
                self.restore(error="project_restoring")
                process.kill()
                process.communicate(timeout=8)
        finally:
            os.close(notify)
            os.close(writer)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.cli("restore-status"), interrupted)
        self.cli("upgrade", "--backup", str(self.backup), error="project_restoring")
        self.cli("task-create", data=self.create_body("must-not-write"), error="project_restoring")
        self.assertEqual(self.state(), before)
        self.restore(error="restore_version_changed")
        self.assertEqual(self.cli("restore-status"), interrupted)
        recovered = self.restore(version=interrupted["restore_version"])
        self.assertNotEqual(recovered["restore_version"], interrupted["restore_version"])
        self.assertEqual(recovered["state"], "ready")
        self.assertEqual(self.state(), before)


class OfficialLegacyHostTest(ContextCase):
    cli = RestoreTest.cli
    bind = RestoreTest.bind
    state = RestoreTest.state
    restore = RestoreTest.restore
    chat_create_request = RestoreTest.chat_create_request
    create_body = RestoreTest.create_body

    def load_fixture(self, name, guards):
        self.at = ("--project", str(self.project))
        self.identity = guards
        self.guard_args = ("--project-id", guards["project_id"], "--data-generation", guards["data_generation"])
        self.db.parent.mkdir(exist_ok=True)
        self.backup = self.root / "fixture.sqlite3"
        shutil.copyfile(self.official / f"{name}-old-cli-backup.sqlite3", self.backup)
        shutil.copyfile(self.backup, self.db)

    def setUp(self):
        super().setUp()
        sample_path = os.environ.get(FIXTURE_ENV)
        if not sample_path:
            self.skipTest(f"Set {FIXTURE_ENV} to the released v0.10.3 acceptance fixtures.")
        self.official = Path(sample_path)
        self.manifest = json.loads((self.official / "manifest.json").read_text())

    def test_original_dsh_dual_table_receipt_and_damaged_evidence(self):
        fixture = json.loads((self.official / "legacy-blocker.json").read_text())
        self.load_fixture("legacy-blocker", fixture["guards"])
        request = fixture["request"]
        native = {"DSH_SESSION_ID": request["session_id"]}
        original_workdir = self.root / "separate-workspace"
        original_workdir.mkdir()
        self.bind(self.home, original_workdir)
        self.cli("followup", "disable", *self.guard_args)
        before = self.state()
        self.assertEqual(self.cli("lookup", "--legacy-command", "record", data=request, cwd=original_workdir,
                                  source=native), fixture["receipt"])
        def operation_get(body):
            return self.cli("--chat", "operation_get", data=body, cwd=original_workdir, source=native)

        lookup = {"operation_id": request["operation_id"]}
        expected = operation_get(lookup)
        self.assertEqual(expected["status"], "saved")
        self.assertFalse(expected["original_request_verified"])
        self.assertEqual(expected["receipt"]["records"][0]["record_id"], fixture["receipt"]["records"][0]["record_id"])
        self.assertEqual(operation_get({"legacy_command": "record", "original_request": request}),
                         {"status": "saved", "result": fixture["receipt"]})
        scope_key = sha256(json_text(["dsh", request["session_id"]]).encode()).hexdigest()
        proposals = self.home / ".local/share/worklog/proposals" / scope_key
        proposals.mkdir(parents=True)
        activity = proposals / ".activity.json"
        activity.write_text("Historical test: unreadable proposal activity")
        self.assertEqual(operation_get(lookup), expected)
        activity.chmod(0)
        try:
            self.assertEqual(operation_get(lookup), expected)
            self.assertEqual(activity.stat().st_mode & 0o777, 0)
        finally:
            activity.chmod(0o600)
        self.assertEqual(activity.read_text(), "Historical test: unreadable proposal activity")
        self.assertEqual(self.cli("record", data=request), fixture["receipt"])
        for source, cwd in (({"DSH_SESSION_ID": "different"}, original_workdir), (native, self.root)):
            self.cli("lookup", "--legacy-command", "record", data=request, cwd=cwd, source=source,
                     error="followup_not_authorized")
        self.cli("lookup", "--legacy-command", "record-automatic", data=request, cwd=original_workdir,
                 source=native, error="operation_conflict")
        self.cli("lookup", "--legacy-command", "record", data={**request, "records": [
            {**request["records"][0], "body_md": "并非历史原文"},
        ]}, cwd=original_workdir, source=native, error="operation_conflict")
        self.assertEqual(self.state(), before)
        for fault in ("event", "receipt", "projection", "projected-title", "projected-refs", "revision", "body", "run"):
            with self.subTest(fault=fault):
                with closing(connect(self.db, "rw")) as db, db:
                    if fault == "event":
                        db.execute("DELETE FROM changes WHERE operation_id = ?", (request["operation_id"],))
                    elif fault == "receipt":
                        db.execute("DELETE FROM context_operations WHERE operation_id = ?", (request["operation_id"],))
                    elif fault == "projection":
                        db.execute("UPDATE changes SET task_v2_json = '{}' WHERE operation_id = ?",
                                   (request["operation_id"],))
                    elif fault == "projected-title":
                        db.execute("UPDATE changes SET task_v2_json = json_set(task_v2_json, '$.title', '更换标题') "
                                   "WHERE operation_id = ?", (request["operation_id"],))
                    elif fault == "projected-refs":
                        db.execute("UPDATE changes SET task_v2_json = json_set(task_v2_json, "
                                   "'$.blocker_refs', json('[]'), '$.display_status', 'IN_PROGRESS') "
                                   "WHERE operation_id = ?", (request["operation_id"],))
                    elif fault == "revision":
                        db.execute("UPDATE changes SET payload = json_set(payload, '$.task.revision', 900), "
                                   "task_v2_json = json_set(task_v2_json, '$.revision', 900) WHERE operation_id = ?",
                                   (request["operation_id"],))
                    elif fault == "body":
                        db.execute("UPDATE context_records SET body_md = '被改写的正文' WHERE record_id = ?",
                                   (fixture["receipt"]["records"][0]["record_id"],))
                    else:
                        db.execute("UPDATE context_records SET run_id = NULL WHERE record_id = ?",
                                   (fixture["receipt"]["records"][0]["record_id"],))
                damaged = self.state()
                self.cli("lookup", "--legacy-command", "record", data=request, cwd=original_workdir,
                         source=native, error="operation_evidence_damaged")
                self.assertEqual(self.state(), damaged)
                self.restore(version=self.cli("restore-status")["restore_version"])
                self.assertEqual(self.state(), before)
        unknown = {**request, "operation_id": "no-such-historical-operation"}
        self.cli("lookup", "--legacy-command", "record", data=unknown, cwd=original_workdir,
                 source=native, error="operation_result_unknown")
        other_source = self.replace_current_run_owner(request["run_id"])
        tampered = self.state()
        self.cli("lookup", "--legacy-command", "record", data=request, cwd=original_workdir,
                 source=other_source, error="followup_not_authorized")
        self.cli("lookup", "--legacy-command", "record", data=request, cwd=original_workdir,
                 source=native, error="operation_evidence_damaged")
        self.assertEqual(self.state(), tampered)

    def replace_current_run_owner(self, run_id):
        other = "other-native-dsh-session"
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("INSERT INTO client_sessions VALUES ('dsh', ?)", (other,))
            db.execute("UPDATE task_runs SET session_id = ? WHERE run_id = ?", (other, run_id))
            db.execute("UPDATE context_records SET session_id = ? WHERE run_id = ?", (other, run_id))
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
        return {"DSH_SESSION_ID": other}

    def test_legacy_closed_blocker_correction_has_a_valid_single_table_receipt(self):
        released = self.official / "released" / "worklog" / "scripts" / "worklog.py"
        fixture = json.loads((self.official / "legacy-blocker.json").read_text())
        self.load_fixture("legacy-blocker", fixture["guards"])
        self.bind(self.home, self.project)
        request = dict(fixture["request"])
        native = {"DSH_SESSION_ID": request.pop("session_id")}
        request.pop("client")
        saved, = fixture["receipt"]["records"]
        for operation in ("resolve-in-released-cli", "correct-the-resolution"):
            body = {**request["records"][0], "replaces_id": saved["record_id"],
                    "refs": [{"type": "USER_CONFIRMATION", "note": operation}]}
            body["details"] = {**body["details"], "status": "RESOLVED", "outcome_md": operation}
            current = {**request, "operation_id": operation, "expected_context_position": saved["position"],
                       "records": [body]}
            result = self.call(*self.at, "record", data=current, cli=released)
            saved, = result["result"]["records"]

        with closing(connect(self.db, "ro")) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM changes WHERE operation_id = ?", (operation,)).fetchone())
        before = self.state()
        self.assertEqual(self.cli("lookup", "--legacy-command", "record", data=current, source=native),
                         result["result"])
        original = self.cli("lookup", "--legacy-command", "record", data=fixture["request"], source=native)
        self.assertEqual(original, fixture["receipt"])
        self.assertEqual(self.state(), before)
        other_source = self.replace_current_run_owner(request["run_id"])
        tampered = self.state()
        self.cli("lookup", "--legacy-command", "record", data=current, source=other_source,
                 error="operation_evidence_damaged")
        self.assertEqual(self.state(), tampered)

    def test_legacy_cancel_reads_original_reason_after_valid_reopen_and_rejects_tampering(self):
        released = self.official / "released" / "worklog" / "scripts" / "worklog.py"
        fixture = json.loads((self.official / "legacy-blocker.json").read_text())
        self.load_fixture("legacy-blocker", fixture["guards"])
        task = fixture["task"]
        request = {**fixture["guards"], "task_id": task["task_id"], "expected_revision": task["revision"],
                   "operation_id": "released-task-cancel", "reason": "原始取消理由"}
        original = self.call(*self.at, "task-cancel", data=request, cli=released)["result"]
        reopened = {**request, "operation_id": "released-task-reopen", "expected_revision": original["task"]["revision"],
                    "reason": "核对后重新打开", "evidence": [{"type": "USER_CONFIRMATION", "note": "用户要求恢复"}]}
        self.call(*self.at, "task-reopen", data=reopened, cli=released)
        self.assertEqual(self.cli("lookup", "--legacy-command", "task-cancel", data=request), original)
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("UPDATE changes SET payload = json_set(payload, '$.lifecycle.reason', '改过的取消理由') "
                       "WHERE operation_id = ?", (request["operation_id"],))
        before = self.state()
        self.cli("lookup", "--legacy-command", "task-cancel", data=request, error="operation_evidence_damaged")
        self.assertEqual(self.state(), before)

    def test_real_schema_four_and_five_preserve_the_existing_release_boundary(self):
        fixture = self.manifest["4"]
        self.load_fixture("schema-4", fixture["guards"])
        self.bind(self.home, self.project)
        current = fixture["context_request"]
        codex = current["session_id"]
        self.assertEqual(self.cli("lookup", "--legacy-command", "record", data=current, source=codex),
                         fixture["context_receipt"])
        with closing(connect(self.db, "ro")) as db:
            cursor_boundary = v2_min_after(db)
        created = self.cli("task-create", data={**self.create_body("schema4-manual-title"), "priority": "p2"})
        created_id = created["task"]["task_id"]
        self.assertEqual(created["task"]["status"], "TODO")
        self.assertEqual(self.cli("context", "--task", created_id)["task"]["priority"], "p2")
        self.assertIsNone(self.cli("context", "--task", created_id)["goal"])
        before = self.state()
        self.cli("task-create", data=self.create_body("schema4-host-title"), source=codex,
                 error="invalid_followup_source")
        self.cli("--chat", "task_create", data=self.chat_create_request(source=codex),
                 source=codex, error="upgrade_required")
        directed = self.cli("--chat", "task_get", data={"task": created_id}, source=codex)
        task = directed["task"]
        self.cli("--chat", "task_define", data={"task": created_id, "read_token": directed["read_token"],
                 "authorization": "confirmed", "expected_revision": task["revision"],
                 "expected_context_position": task["context_position"], "definition_basis": directed["definition_basis"],
                 "goal_record_id": None, "goal_patch": {"objective": "首次填写定义"}},
                 source=codex, error="upgrade_required")
        item = {"task": created_id, "expected_revision": task["revision"],
                "expected_context_position": task["context_position"]}
        common = {"scope": "TASK", "read_token": directed["read_token"]}
        mixed = self.cli("--chat", "record_write", data={**common, "authorization": "explicit_request", "tasks": [
            {**item, "records": [
                {"type": "PROGRESS", "action": "add", "content": "整批回滚",
                 "details": {"processed_scope": ["试验"], "impacts": []}},
                {"type": "GOAL", "action": "add", "content": "未确认"},
            ]},
        ]}, source=codex)
        self.assertEqual(mixed["items"][0]["status"], "failed")
        self.assertEqual(self.state(), before)

        appended = self.cli("--chat", "record_write", data={**common, "authorization": "confirmed", "tasks": [
            {**item, "records": [
                {"type": "DECISION", "action": "add", "content": "保留已有记录能力"},
                {"type": "QUESTION", "action": "add", "content": "待复核实际输入"},
            ]},
        ]}, source=codex)
        saved = []
        for record_id in appended["items"][0]["records"]:
            record = self.cli("--chat", "record_get", data={"record_id": record_id}, source=codex)
            saved.append(record["kind"])
        self.assertEqual(saved, ["DECISION", "QUESTION"])
        before = self.state()
        verified = self.root / "verified-copy-of-newer-schema4.sqlite3"
        self.cli("backup", "--output", str(verified))
        rollback = """
import sqlite3
import worklog
import worklog_upgrade as upgrade
import sys
original = upgrade.install_schema
def failure(db, name, version):
    original(db, name, version)
    if version == 5:
        raise sqlite3.OperationalError("injected failure after actual schema-5 migration")
upgrade.install_schema = failure
raise SystemExit(worklog.main(sys.argv[1:]))
"""
        env = isolated_home(self.home)
        env["PYTHONPATH"] = str(CLI.parent)
        result = subprocess.run([sys.executable, "-B", "-c", rollback, *self.at, "upgrade", "--backup", str(verified)],
                                cwd=self.project, env=env, capture_output=True, timeout=12)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "storage_error")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.db.with_name("restore-state.json").exists())
        upgraded = self.cli("upgrade", "--backup", str(verified))
        self.assertEqual(upgraded, {"previous_schema_version": 4, "schema_version": 5})
        self.assertEqual(self.cli("context")["schema_version"], 5)
        with closing(connect(self.db, "ro")) as db:
            self.assertEqual(v2_min_after(db), cursor_boundary)
        self.assertEqual(self.cli("--chat", "operation_get", data={"operation_id": appended["operation_id"]},
                                  source=codex), appended)
        self.assertEqual(self.cli("lookup", "--legacy-command", "record", data=current, source=codex),
                         fixture["context_receipt"])
        source = "new-schema5-codex"
        new = self.cli("--chat", "task_create", data=self.chat_create_request(source=source), source=source)
        record_id, = new["items"][0]["records"]
        goal = self.cli("--chat", "record_get", data={"record_id": record_id}, source=source)
        self.assertEqual(goal["kind"], "GOAL")

        self.project = self.root / "existing-schema-five"
        self.project.mkdir()
        self.db = self.project / ".worklog/worklog.sqlite3"
        existing = self.manifest["5"]
        self.load_fixture("schema-5", existing["guards"])
        self.bind(self.home, self.project)
        before = self.state()
        self.cli("upgrade", "--backup", str(self.backup), error="already_upgraded")
        self.assertEqual(self.state(), before)
        legacy = existing["context_request"]
        self.assertEqual(self.cli("lookup", "--legacy-command", "record", data=legacy, source=legacy["session_id"]),
                         existing["context_receipt"])
