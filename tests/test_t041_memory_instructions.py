"""T041 directory instructions through the released CLI entry points."""

import sqlite3
import stat
import subprocess
import sys

from test_context import CLI, ContextCase, isolated_home
from worklog_followup import MEMORY_START
from worklog_store import project_db


class MemoryInstructionsTest(ContextCase):
    markers = {"CODEX_THREAD_ID": "directory-memory-fixture"}

    def cli(self, root, command, directory=None, identity=None, *, error=None, enable=False):
        options = [] if directory is None else ["--work-dir", str(directory)]
        if identity:
            options += ["--project-id", identity["project_id"], "--data-generation", identity["data_generation"]]
        if command == "apply":
            options.append("--write-instructions")
        if enable:
            options.append("--enable")
        response = self.call("--project", str(root), "followup", command, *options, error=error)
        return response["result" if error is None else "error"]

    def count_records(self, path):
        with sqlite3.connect(project_db(path)) as db:
            return db.execute("SELECT count(*) FROM context_records").fetchone()[0]

    def test_routes_keep_existing_followup_bytes_and_three_authorization_states(self):
        granted, absent, revoked = self.project, self.root / "Never granted", self.root / "Revoked"
        absent.mkdir()
        revoked.mkdir()
        directories = [granted, self.root / "First separated", self.root / "Second separated"]
        for directory in directories[1:]:
            directory.mkdir()
        identities = {}
        for root, enabled in ((granted, True), (absent, False), (revoked, True)):
            init_flags = ("--enable-followup",) if enabled else ()
            identities[root] = self.call("init", *init_flags, data={"name": root.name}, project=root)
            self.write("task-create", "directory-task", identities[root], project=root, title="Example")
        for directory in directories[1:]:
            self.cli(granted, "apply", directory, identities[granted])
        subprocess.run([sys.executable, "-B", "-c", "from worklog_followup import migrate_config; migrate_config()"],
                       cwd=CLI.parent, env=isolated_home(self.home), check=True)
        self.cli(revoked, "disable", identity=identities[revoked])
        mappings = [(granted, directory) for directory in directories] + [(absent, absent), (revoked, revoked)]
        for root, directory in mappings:
            with self.subTest(work_dir=directory.name):
                file = directory / "AGENTS.md"
                before = b"# Existing custom text\r\n\r\n" + file.read_bytes().replace(b"\n", b"\r\n")
                file.write_bytes(before)
                file.chmod(0o640)
                auth_before = self.cli(root, "status", directory)
                if sys.platform == "darwin":
                    subprocess.run(["chmod", "+a", "everyone allow read", str(file)],
                                   check=True, capture_output=True)
                    acl_before = subprocess.check_output(["ls", "-le", str(file)]).splitlines()[1:]
                config = self.home / ".local/share/worklog/followup.sqlite3"
                config_before = config.read_bytes()
                preview = self.cli(root, "memory-preview", directory)
                self.assertFalse(preview["memory_instructions_ready"])
                self.assertNotIn(str(root), preview["memory_instructions"])
                self.assertEqual(file.read_bytes(), before)
                self.assertEqual(self.cli(root, "memory-apply", directory, identities[root])["status"], "written")
                self.assertEqual(self.cli(root, "memory-apply", directory, identities[root])["status"], "already_present")
                self.assertEqual(file.read_bytes(), before + b"\r\n" + preview["memory_instructions"].encode().replace(b"\n", b"\r\n"))
                self.assertEqual(file.read_bytes().count(MEMORY_START), 1)
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o640)
                if sys.platform == "darwin":
                    self.assertEqual(subprocess.check_output(["ls", "-le", str(file)]).splitlines()[1:], acl_before)
                self.assertEqual(config.read_bytes(), config_before)
                self.assertEqual(self.cli(root, "status", directory), auth_before)
        for root, directory in ((granted, directories[1]), (absent, absent), (revoked, revoked)):
            with self.subTest(authorization=root.name):
                selection = self.call("--chat", "task_get", data={"task": "T001"}, markers=self.markers, project=directory)["result"]
                task = selection["task"]
                data = {"scope": "TASK", "authorization": "automatic", "read_token": selection["read_token"],
                        "tasks": [{"task": "T001", "expected_revision": task["revision"],
                                   "expected_context_position": task["context_position"],
                                   "records": [{"type": "PROGRESS", "action": "add", "content": "Recovered only this task",
                                                "details": {"processed_scope": ["Example"], "impacts": []}}]}]}
                before = {path: self.count_records(path) for path in identities}
                self.call("--chat", "record_write", data=data, markers=self.markers, project=directory,
                          error=None if root == granted else "followup_not_authorized")
                after = {path: self.count_records(path) for path in identities}
                if root == granted:
                    before[root] += 1
                self.assertEqual(after, before)

    def test_new_chat_project_requires_real_binding_before_adding_instructions(self):
        identity = self.call("--chat", "--project", str(self.project), "project_create",
                             markers=self.markers, data={"name": "Not bound", "authorization": "explicit_request"})
        self.cli(self.project, "memory-preview", self.project, error="memory_binding_invalid")
        self.cli(self.project, "memory-apply", self.project, identity, error="memory_binding_invalid")
        self.assertFalse((self.project / "AGENTS.md").exists())
        self.cli(self.project, "apply", self.project, identity)
        self.assertEqual(self.cli(self.project, "memory-apply", self.project, identity)["status"], "written")
        self.call("--chat", "memory_context", data={}, markers=self.markers)

    def test_binding_conflict_read_only_and_malformed_block_fail_without_write(self):
        alternate = self.root / "Alternate"
        alternate.mkdir()
        identity = self.call("init", data={"name": "Original"})
        other = self.call("init", data={"name": "Alternate"}, project=alternate)
        file = self.project / "AGENTS.md"
        original = file.read_bytes()
        self.cli(alternate, "memory-preview", self.project, error="memory_binding_invalid")
        self.cli(alternate, "memory-apply", self.project, other, error="memory_binding_invalid")
        self.assertEqual(file.read_bytes(), original)
        file.chmod(0o440)
        self.cli(self.project, "memory-apply", self.project, identity, error="invalid_memory_instructions")
        self.assertEqual(file.read_bytes(), original)
        file.chmod(0o640)
        malformed = original + b"\n" + MEMORY_START + b"\n"
        file.write_bytes(malformed)
        self.cli(self.project, "memory-preview", self.project, error="invalid_memory_instructions")
        self.cli(self.project, "memory-apply", self.project, identity, error="invalid_memory_instructions")
        self.assertEqual(file.read_bytes(), malformed)
