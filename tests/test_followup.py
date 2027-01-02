from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import os
import sqlite3
import stat
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_context import CLI, ContextCase, invoke, progress
import worklog_followup as followup
from worklog_followup import END, INSTRUCTIONS, LEGACY_INSTRUCTIONS, START, config_transaction, status_in_config
from worklog_store import WorklogError, connect, initialize, project_db


class FollowupTest(ContextCase):
    @property
    def config(self):
        return self.home / ".local" / "share" / "worklog" / "followup.sqlite3"

    def directory(self, name):
        path = self.root / name
        path.mkdir()
        return path

    def status(self, work_dir=None, **kwargs):
        return self.call("followup", "status", "--work-dir", str(work_dir or self.project), **kwargs)

    def preview(self, project, work_dir, **kwargs):
        return self.call("--project", str(project), "followup", "preview", "--work-dir", str(work_dir), **kwargs)

    def apply(self, project, work_dir, identity, *options, **kwargs):
        return self.call("--project", str(project), "followup", "apply", "--work-dir", str(work_dir),
                         "--project-id", identity["project_id"], "--data-generation", identity["data_generation"],
                         *options, **kwargs)

    def disable(self, project, identity, **kwargs):
        return self.call("--project", str(project), "followup", "disable", "--project-id", identity["project_id"],
                         "--data-generation", identity["data_generation"], **kwargs)

    def test_instruction_open_checks_each_file_attribute(self):
        path = self.project / "AGENTS.md"
        path.write_bytes(INSTRUCTIONS)
        info = path.lstat()
        fields = {key: getattr(info, key) for key in (
            "st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")}
        windows_birth = os.name == "nt" and hasattr(info, "st_birthtime_ns")
        if windows_birth:
            fields["st_birthtime_ns"] = info.st_birthtime_ns
            with patch.object(followup.os, "fstat", return_value=SimpleNamespace(
                    **{**fields, "st_ctime_ns": info.st_ctime_ns + 100})):
                self.assertEqual(followup.instruction_state(path), (INSTRUCTIONS, info, True))
        for key in fields:
            if windows_birth and key == "st_ctime_ns":
                continue
            changed = dict(fields)
            changed[key] = stat.S_IFDIR if key == "st_mode" else fields[key] + 1
            with self.subTest(key=key), patch.object(followup.os, "fstat", return_value=SimpleNamespace(**changed)):
                with self.assertRaises(WorklogError) as caught:
                    followup.instruction_state(path)
                self.assertEqual(caught.exception.code, "invalid_followup_instructions")

    def test_instruction_open_rejects_replaced_or_edited_file(self):
        path = self.project / "AGENTS.md"
        original_open = os.open
        for change in ("replace", "edit"):
            path.write_bytes(b"# Original")
            before = path.stat()

            def change_before_open(*args):
                if change == "replace":
                    other = self.project / "other"
                    other.write_bytes(path.read_bytes())
                    os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
                    os.replace(other, path)
                else:
                    path.write_bytes(b"# Modified")
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
                return original_open(*args)

            with self.subTest(change=change), patch.object(followup.os, "open", side_effect=change_before_open):
                with self.assertRaises(WorklogError) as caught:
                    followup.instruction_state(path)
                self.assertEqual(caught.exception.code, "invalid_followup_instructions")
                self.assertEqual(before.st_size, path.stat().st_size)
                self.assertEqual(os.path.samestat(before, path.stat()), change == "edit")
                self.assertEqual(before.st_mtime_ns == path.stat().st_mtime_ns, change == "replace")

    def test_instruction_write_preserves_concurrent_edit(self):
        path = self.project / "AGENTS.md"
        path.write_bytes(b"# Original")
        root, expected = followup.work_root(self.project)
        with followup.locked_work_dir(root, expected) as fd:
            content, info, ready = followup.instruction_state(path)
            self.assertFalse(ready)
            path.write_bytes(b"# Concurrent edit")
            with self.assertRaises(WorklogError) as caught:
                followup.write_instruction_file(path, content, info, fd, expected)
        self.assertEqual(caught.exception.code, "followup_instructions_changed")
        self.assertEqual(path.read_bytes(), b"# Concurrent edit")

    def test_instruction_write_rejects_restored_mtime_and_identical_replacement(self):
        path = self.project / "AGENTS.md"
        root, expected = followup.work_root(self.project)
        for change in ("edit", "replace"):
            with self.subTest(change=change), followup.locked_work_dir(root, expected) as fd:
                path.write_bytes(b"# Original")
                content, info, _ = followup.instruction_state(path)
                target = path if change == "edit" else self.project / "other"
                saved = b"# Modified" if change == "edit" else content
                target.write_bytes(saved)
                os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
                if change == "replace":
                    os.replace(target, path)
                current = path.stat()
                self.assertEqual((info.st_size, info.st_mtime_ns), (current.st_size, current.st_mtime_ns))
                self.assertEqual(os.path.samestat(info, current), change == "edit")
                with self.assertRaises(WorklogError) as caught:
                    followup.write_instruction_file(path, content, info, fd, expected)
                self.assertEqual(caught.exception.code, "followup_instructions_changed")
                self.assertTrue(os.path.samestat(current, path.stat()))
                self.assertEqual(path.read_bytes(), saved)
                self.assertFalse(list(self.project.glob(".worklog-agents-*")))

    @unittest.skipUnless(os.name == "nt", "Windows handle recheck")
    def test_instruction_read_rejects_handle_change_during_read(self):
        path = self.project / "AGENTS.md"
        path.write_bytes(INSTRUCTIONS)
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
        changed = SimpleNamespace(**{key: getattr(opened, key) for key in (
            "st_dev", "st_ino", "st_size", "st_mtime_ns")}, st_ctime_ns=opened.st_ctime_ns + 100)
        with patch.object(followup.os, "fstat", side_effect=[opened, changed]):
            with self.assertRaises(WorklogError) as caught:
                followup.instruction_state(path)
        self.assertEqual(caught.exception.code, "invalid_followup_instructions")

    @unittest.skipUnless(os.name == "nt", "Windows path recheck")
    def test_instruction_read_rejects_replacement_when_handle_closes(self):
        path = self.project / "AGENTS.md"
        other = self.project / "other"
        path.write_bytes(INSTRUCTIONS)
        other.write_bytes(INSTRUCTIONS)
        before = path.stat()
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        fdopen = os.fdopen

        @contextmanager
        def replace_after_read(*args):
            with fdopen(*args) as stream:
                yield stream
            os.replace(other, path)

        with patch.object(followup.os, "fdopen", replace_after_read):
            with self.assertRaises(WorklogError) as caught:
                followup.instruction_state(path)
        self.assertEqual(caught.exception.code, "invalid_followup_instructions")
        self.assertFalse(os.path.samestat(before, path.stat()))

        root, expected = followup.work_root(self.project)
        with followup.locked_work_dir(root, expected) as fd:
            content, info, _ = followup.instruction_state(path)
            other.write_bytes(content)
            replacement = other.stat()
            with patch.object(followup.os, "fdopen", replace_after_read):
                with self.assertRaises(WorklogError) as caught:
                    followup.write_instruction_file(path, content, info, fd, expected)
            self.assertEqual(caught.exception.code, "followup_instructions_changed")
            self.assertTrue(os.path.samestat(replacement, path.stat()))
            self.assertEqual(path.read_bytes(), content)

    def test_instruction_legacy_upgrade_preserves_user_bytes_after_conflict(self):
        identity = self.call("init", data={"name": "Test"})
        path = self.project / "AGENTS.md"
        prefix = b"\xef\xbb\xbf# Original\r\n\r\n"
        suffix = b"\r\n# Notes\r\n"
        legacy = b"""<!-- workLog:followup:start -->
## workLog follow-up

Load the installed workLog Skill and follow its project follow-up instructions.
Use `followup status --work-dir <session work root>` to check this directory's
binding and local permission. Use the returned management project path and
identity when the Skill permits automatic follow-up. Verify the task and
source session before saving. Task completion requires explicit confirmation.
<!-- workLog:followup:end -->
"""
        original = prefix + legacy.replace(b"\n", b"\r\n") + suffix
        path.write_bytes(original)
        before = path.stat()
        saved = original.replace(b"Original", b"Modified")
        sync = os.fsync

        def edit_after_staging(fd):
            sync(fd)
            path.write_bytes(saved)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        with patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)):
            with patch.object(followup.os, "fsync", edit_after_staging), self.assertRaises(WorklogError) as caught:
                followup.apply(self.project, self.project, identity["project_id"], identity["data_generation"],
                               write_instructions=True, enable=True)
        self.assertEqual(caught.exception.details["reason_code"], "followup_instructions_changed")
        self.assertEqual(path.read_bytes(), saved)
        self.assertFalse(self.status()["result"]["enabled"])
        result = self.apply(self.project, self.project, identity, "--write-instructions")["result"]
        self.assertEqual(result["steps"]["instructions"], "written")
        self.assertEqual(path.read_bytes(), prefix.replace(b"Original", b"Modified")
                         + INSTRUCTIONS.replace(b"\n", b"\r\n") + suffix)
        self.assertEqual(self.status()["result"]["reason"], "disabled")

    def test_empty_and_existing_projects_keep_init_receipt_and_one_block(self):
        self.assertEqual(self.status()["result"]["reason"], "binding_missing")
        self.assertFalse(self.home.exists())
        empty = self.call("init", data={"name": "新项目"})
        self.assertEqual(empty, self.call("identity"))
        self.assertEqual((self.project / "AGENTS.md").read_bytes(), INSTRUCTIONS)
        self.assertEqual(self.status()["result"]["reason"], "disabled")

        old_root = self.directory("原项目")
        old_db = project_db(old_root)
        old, _ = initialize(old_db, {"name": "原开发项目"})
        self.write("task-create", "original-task", old, project=old_root, title="既有任务")
        original_bytes = old_db.read_bytes()
        agent_file = old_root / "AGENTS.md"
        prefix = "# 原项目说明\r\n\r\n保留原始内容".encode()
        agent_file.write_bytes(prefix)
        agent_file.chmod(0o640)
        if os.name == "nt":
            mode = stat.S_IMODE(agent_file.stat().st_mode)
        else:
            mode = 0o640
        with ThreadPoolExecutor(max_workers=4) as pool:
            starts = [pool.submit(self.call, "init", project=old_root, data={"name": "原开发项目"})
                      for _ in range(4)]
            self.assertEqual([future.result() for future in starts], [self.call("identity", project=old_root)] * 4)
        self.assertEqual(self.call("init", project=old_root, data={"name": "原开发项目"})["project_id"], old["project_id"])
        self.assertEqual(old_db.read_bytes(), original_bytes)
        content = agent_file.read_bytes()
        self.assertEqual(content, prefix + b"\r\n\r\n" + INSTRUCTIONS.replace(b"\n", b"\r\n"))
        self.assertEqual(stat.S_IMODE(agent_file.stat().st_mode), mode)
        self.assertEqual(self.status(old_root)["result"]["reason"], "disabled")
        self.assertEqual([entry["project_id"] for entry in self.call("projects", "list")["result"]["projects"]],
                         [empty["project_id"]])

    def test_init_that_cannot_write_file_keeps_database_for_retry(self):
        agent_file = self.project / "AGENTS.md"
        agent_file.mkdir()
        request = {"name": "可重试项目"}
        failure = self.call("init", data=request, error="followup_setup_failed")["error"]["details"]
        self.assertEqual(failure["failed_step"], "instructions")
        self.assertEqual(failure["reason_code"], "invalid_followup_instructions")
        identity = self.call("identity")
        self.assertEqual(failure["project"]["project_id"], identity["project_id"])
        self.assertEqual(failure["project"]["data_generation"], identity["data_generation"])
        self.assertEqual(self.status()["result"]["reason"], "binding_missing")
        self.assertFalse(self.config.exists())

        self.write("task-create", "between-retries", identity, title="保留任务")
        original_bytes = self.db.read_bytes()
        agent_file.rmdir()
        self.assertEqual(self.call("init", "--enable-followup", data=request), identity)
        self.assertEqual(self.call("init", data=request), identity)
        self.assertEqual(self.db.read_bytes(), original_bytes)
        self.assertEqual(agent_file.read_bytes(), INSTRUCTIONS)
        self.assertTrue(self.status()["result"]["can_write"])

    def test_failed_binding_setup_preserves_completed_file_and_retries(self):
        project, _ = initialize(self.db, {"name": "管理项目"})
        self.call("projects", "register")
        work_dir = self.directory("独立工作目录")
        preview = self.preview(self.project, work_dir)
        self.assertEqual(preview["project_id"], project["project_id"])
        self.assertFalse(self.config.exists())
        original_db = self.db.read_bytes()
        path = work_dir / "AGENTS.md"
        path.mkdir()
        blocked = self.apply(self.project, work_dir, preview, "--write-instructions", "--enable",
                             error="followup_setup_failed")["error"]["details"]
        self.assertEqual(blocked["failed_step"], "instructions")
        self.assertEqual(blocked["reason_code"], "invalid_followup_instructions")
        self.assertTrue(path.is_dir())
        self.assertFalse(self.config.exists())
        path.rmdir()
        self.config.mkdir()
        failure = self.apply(self.project, work_dir, preview, "--write-instructions", "--enable",
                             error="followup_setup_failed")["error"]["details"]
        self.assertEqual(failure["failed_step"], "binding")
        self.assertEqual(failure["steps"], {"instructions": "written", "binding": "not_completed",
                                           "authorization": "not_completed"})
        info = path.stat()
        self.assertEqual(path.read_bytes(), INSTRUCTIONS)
        self.status(work_dir, error="invalid_followup_config")
        self.config.rmdir()
        self.assertFalse(self.status(work_dir)["result"]["can_write"])
        self.assertFalse(self.config.exists())

        result = self.apply(self.project, work_dir, preview, "--write-instructions", "--enable")["result"]
        self.assertEqual(result["steps"], {"instructions": "already_present", "binding": "saved",
                                          "authorization": "enabled"})
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (info.st_ino, info.st_mtime_ns))
        self.assertTrue(self.status(work_dir)["result"]["can_write"])
        self.assertEqual(self.db.read_bytes(), original_db)

    def test_preview_split_binding_and_grants_preserve_both_same_number_histories(self):
        roots = (self.project, self.directory("另一管理项目"))
        dirs = (self.directory("工作甲"), self.directory("工作乙"))
        saved = []
        for index, (project, work_dir) in enumerate(zip(roots, dirs)):
            identity, _ = initialize(project_db(project), {"name": project.name})
            self.preview(project, work_dir, error="project_not_registered")
            self.call("--project", str(project), "projects", "register")
            task = self.write("task-create", "task", identity, project=project,
                              title=f"合成任务 {index}")["result"]["task"]
            history = self.write("record", "progress", identity, project=project, scope="TASK",
                                 task_id=task["task_id"], expected_revision=task["revision"],
                                 expected_context_position=0, records=[progress(f"已确认成果 {index}")])
            saved.append((task, history["result"]["records"][0]))

        before = [project_db(root).read_bytes() for root in roots]
        self.call("followup", "preview", "--work-dir", str(dirs[0]), error="invalid_input")
        for index, (project, work_dir) in enumerate(zip(roots, dirs)):
            alias = self.root / f"工作目录别名 {index}"
            alias.symlink_to(work_dir, target_is_directory=True)
            preview = self.preview(project, alias)
            self.assertEqual(preview["result"]["work_dir"], str(work_dir.resolve()))
            self.assertEqual(preview["result"]["instructions_path"], str(work_dir.resolve() / "AGENTS.md"))
            self.assertEqual(list(work_dir.iterdir()), [])
            if index == 0:
                self.assertFalse(self.config.exists())
                first = self.apply(project, work_dir, preview, "--enable")["result"]
                self.assertEqual(first["steps"]["binding"], "not_requested")
                self.assertEqual(list(work_dir.iterdir()), [])
                self.assertEqual(self.status(work_dir)["result"]["reason"], "binding_missing")
                self.apply(project, work_dir, preview, "--write-instructions")
            else:
                self.apply(project, work_dir, preview, "--write-instructions")
                self.assertEqual(self.status(work_dir)["result"]["reason"], "disabled")
                self.apply(project, work_dir, preview, "--enable")
            state = self.status(alias)["result"]
            self.assertTrue(state["can_write"])
            self.assertEqual(state["project"], preview["result"]["project"])

            task, history = saved[index]
            at = ("--project", state["project"]["path"])
            resolved = self.call(*at, "task-get", "T001", project=work_dir)
            self.assertEqual(resolved["result"]["task_id"], task["task_id"])
            found = self.call(*at, "record-get", history["record_id"], project=work_dir)
            self.assertEqual(found["result"]["summary"], f"已确认成果 {index}")
            self.assertEqual(found["result"]["task_id"], task["task_id"])
            child = work_dir / "子目录"
            child.mkdir()
            self.assertEqual(self.status(child)["result"]["reason"], "binding_missing")

            other_home = self.root / "其他用户"
            code, other = invoke(CLI, work_dir, "followup", "status", "--work-dir", str(work_dir), home=other_home)
            self.assertEqual(code, 0, other)
            self.assertFalse(other["result"]["can_write"])
            self.assertFalse(other_home.exists())

        revoked = self.disable(roots[0], self.status(dirs[0]))["result"]
        self.assertTrue(revoked["revoked"])
        self.assertEqual(self.status(dirs[0])["result"]["reason"], "disabled")
        self.assertTrue(self.status(dirs[1])["result"]["can_write"])
        for directory in dirs:
            self.assertEqual((directory / "AGENTS.md").read_bytes(), INSTRUCTIONS)
        self.assertEqual([project_db(root).read_bytes() for root in roots], before)

    def test_same_directory_can_be_explicitly_enabled_from_a_new_user_config(self):
        identity = self.call("init", "--enable-followup", data={"name": "共享指令项目"})
        path = self.project / "AGENTS.md"
        before = path.stat()
        self.home = self.root / "其他配置"
        self.assertFalse(self.status()["result"]["can_write"])
        reply = self.apply(self.project, self.project, identity, "--enable")["result"]
        self.assertEqual(reply["steps"], {"instructions": "not_requested", "binding": "saved",
                                         "authorization": "enabled"})
        self.assertTrue(self.status()["result"]["can_write"])
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_write_transaction_can_hold_permission_through_a_dependent_commit(self):
        identity = self.call("init", "--enable-followup", data={"name": "事务复核项目"})
        with patch("worklog_followup.config_path", return_value=self.config):
            with config_transaction(writing=True) as config, closing(connect(self.config, "rw")) as competing:
                _, state = status_in_config(config, self.project)
                self.assertTrue(state["can_write"])
                competing.execute("PRAGMA busy_timeout = 0")
                with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                    competing.execute("BEGIN IMMEDIATE")
        self.assertTrue(self.disable(self.project, identity)["result"]["revoked"])
        self.assertFalse(self.status()["result"]["can_write"])

    def test_wrong_identity_registry_and_generation_fail_closed(self):
        first = self.call("init", data={"name": "管理项目甲"})
        second_root = self.directory("管理项目乙")
        second = self.call("init", project=second_root, data={"name": "管理项目乙"})
        work_dir = self.directory("工作目录")
        preview = self.preview(self.project, work_dir)
        for fields, error in (({"project_id": second["project_id"]}, "project_mismatch"),
                              ({"data_generation": second["data_generation"]}, "generation_mismatch")):
            self.apply(self.project, work_dir, {**preview, **fields}, "--write-instructions", "--enable", error=error)
            self.assertEqual(list(work_dir.iterdir()), [])
        self.apply(self.project, work_dir, preview, "--write-instructions", "--enable")
        good = self.call("--project", str(self.project), "followup", "status", "--work-dir", str(work_dir))
        self.assertTrue(good["result"]["can_write"])
        self.call("--project", str(second_root), "followup", "status", "--work-dir", str(work_dir),
                  error="project_mismatch")
        self.disable(self.project, {**first, "data_generation": second["data_generation"]}, error="generation_mismatch")

        path = work_dir / "AGENTS.md"
        path.unlink()
        self.assertEqual(self.status(work_dir)["result"]["reason"], "instructions_missing")
        conflict = self.apply(second_root, work_dir, second, "--write-instructions", "--enable",
                              error="followup_setup_failed")["error"]["details"]
        self.assertEqual(conflict["reason_code"], "followup_binding_conflict")
        self.assertFalse(path.exists())
        self.apply(self.project, work_dir, preview, "--write-instructions")
        self.assertTrue(self.status(work_dir)["result"]["can_write"])

        self.call("projects", "remove", "--project-id", first["project_id"])
        self.assertEqual(self.status(work_dir)["result"]["reason"], "binding_invalid")
        self.call("projects", "register")
        self.assertTrue(self.status(work_dir)["result"]["can_write"])
        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE project SET data_generation = 'replacement-generation'")
        invalid = self.status(work_dir)["result"]
        self.assertEqual(invalid["reason"], "binding_invalid")
        self.assertFalse(invalid["can_write"])
        self.apply(self.project, work_dir, preview, "--write-instructions", error="generation_mismatch")
        fresh = self.preview(self.project, work_dir)
        self.apply(self.project, work_dir, fresh, "--write-instructions")
        self.assertEqual(self.status(work_dir)["result"]["reason"], "disabled")

    def test_damaged_managed_block_and_config_are_reported(self):
        identity = self.call("init", data={"name": "检查损坏的设置"})
        path = self.project / "AGENTS.md"
        for malformed in (
                START + b"\nold stuff\n", END + b"\n" + INSTRUCTIONS, START + b"\narbitrary\n" + END,
                INSTRUCTIONS + b"\n" + LEGACY_INSTRUCTIONS,
                LEGACY_INSTRUCTIONS.replace(b"binding and local permission.", b"binding and permission."),
                b"```markdown\n" + LEGACY_INSTRUCTIONS + b"```\n",
                b"```markdown\n" + INSTRUCTIONS + b"```\n", b"~~~\n" + INSTRUCTIONS + b"~~~\n",
                b"<!--\n" + INSTRUCTIONS, b"<pre>\n" + INSTRUCTIONS + b"</pre>\n",
                b"```\nexample\n", b"text \xff", b"\xff\n" + INSTRUCTIONS):
            path.write_bytes(malformed)
            state = self.status()["result"]
            self.assertEqual(state["reason"], "instructions_invalid")
            self.assertFalse(state["can_write"])
            preview = self.preview(self.project, self.project)
            self.assertEqual(preview["project_id"], identity["project_id"])
            self.assertEqual(preview["result"]["instructions_path"], str(path.resolve()))
            self.assertFalse(preview["result"]["instructions_ready"])
            self.assertTrue(preview["result"]["instructions_error"])
            self.apply(self.project, self.project, identity, "--write-instructions", error="followup_setup_failed")
            grant = self.apply(self.project, self.project, identity, "--enable")["result"]
            self.assertEqual(grant["steps"], {"instructions": "not_requested", "binding": "not_requested",
                                             "authorization": "enabled"})
            state = self.status()["result"]
            self.assertTrue(state["enabled"])
            self.assertFalse(state["can_write"])
            self.assertEqual(path.read_bytes(), malformed)
        fenced = b"```md\n# An example\n```\n"
        path.write_bytes(fenced)
        self.apply(self.project, self.project, identity, "--write-instructions")
        self.assertEqual(path.read_bytes(), fenced + b"\n" + INSTRUCTIONS)
        self.assertTrue(self.status()["result"]["can_write"])
        self.config.write_bytes(b"damaged configuration")
        self.status(error="storage_error")

    @unittest.skipUnless(sys.platform == "darwin", "macOS ACLs")
    def test_append_preserves_macos_acl_mode_and_ownership(self):
        path = self.project / "AGENTS.md"
        original = b"# Existing instructions\n"
        path.write_bytes(original)
        path.chmod(0o640)
        subprocess.run(["/bin/chmod", "+a", "group:everyone allow read", str(path)], check=True)

        def permissions():
            info = path.stat()
            acl = subprocess.check_output(["/bin/ls", "-le", str(path)]).splitlines()[1:]
            return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), acl

        before = permissions()
        identity = self.call("init", data={"name": "ACL 项目"})
        self.assertEqual(identity, self.call("identity"))
        self.assertTrue(before[3])
        self.assertEqual(permissions(), before)
        self.assertEqual(path.read_bytes(), original + b"\n" + INSTRUCTIONS)

    def test_replacement_work_directory_requires_a_new_binding(self):
        identity = self.call("init", data={"name": "管理项目"})
        work_dir = self.directory("WorkRoot")
        self.apply(self.project, work_dir, identity, "--write-instructions", "--enable")
        moved = self.root / "FormerRoot"
        work_dir.rename(moved)
        work_dir.mkdir()
        path = work_dir / "AGENTS.md"
        path.write_bytes(INSTRUCTIONS)
        before = path.stat()
        state = self.status(work_dir)["result"]
        self.assertEqual(state["reason"], "binding_invalid")
        self.assertIsNone(state["project"])
        self.assertFalse(state["can_write"])
        self.assertFalse(self.status(moved)["result"]["can_write"])
        fresh = self.preview(self.project, work_dir)
        self.apply(self.project, work_dir, fresh, "--write-instructions")
        self.assertTrue(self.status(work_dir)["result"]["can_write"])
        self.assertEqual(path.stat().st_ino, before.st_ino)

    @unittest.skipUnless(sys.platform == "darwin", "case-insensitive macOS directory spelling")
    def test_case_alias_keeps_registry_selection_and_conflict_checks(self):
        manager = self.directory("ManagedRoot")
        work_dir = self.directory("WorkRoot")
        manager_alias = manager.with_name("managedroot")
        work_alias = work_dir.with_name("workroot")
        if not manager_alias.is_dir() or not work_alias.is_dir():
            self.skipTest("temporary directory is on a case-sensitive volume")
        first, _ = initialize(project_db(manager), {"name": "管理项目甲"})
        self.call("--project", str(manager_alias), "projects", "register")
        second = self.call("init", data={"name": "管理项目乙"})
        registry = self.config.with_name("projects.json")
        original_registry = registry.read_bytes()
        preview = self.preview(manager_alias, work_alias)
        self.assertEqual(preview["result"]["project"]["path"], str(manager.resolve()))
        self.assertEqual(preview["result"]["work_dir"], str(work_dir.resolve()))
        self.apply(manager_alias, work_alias, first, "--write-instructions", "--enable")
        self.assertEqual(self.status(work_alias)["result"], self.status(work_dir)["result"])
        with closing(connect(self.config, "rw")) as db:
            db.execute("UPDATE directory_bindings SET work_dir = ? WHERE work_dir = ?",
                       (str(work_alias.resolve()), str(work_dir.resolve())))
        self.assertTrue(self.status(work_dir)["result"]["can_write"])
        conflict = self.apply(self.project, work_dir, second, "--write-instructions", "--enable",
                              error="followup_setup_failed")["error"]["details"]
        self.assertEqual(conflict["reason_code"], "followup_binding_conflict")
        self.assertEqual(registry.read_bytes(), original_registry)

    def test_failed_authorization_insert_rolls_back_binding_and_leaves_file_for_retry(self):
        identity = self.call("init", data={"name": "管理项目"})
        work_dir = self.directory("工作目录")
        path = work_dir / "AGENTS.md"
        with closing(connect(self.config, "rw")) as db:
            db.execute("CREATE TRIGGER fail_grant BEFORE INSERT ON authorizations "
                       "BEGIN SELECT RAISE(ABORT, 'injected grant failure'); END")
        error = self.apply(self.project, work_dir, identity, "--write-instructions", "--enable",
                           error="followup_setup_failed")["error"]["details"]
        self.assertEqual(error["failed_step"], "authorization")
        self.assertEqual(error["steps"], {"instructions": "written", "binding": "not_completed",
                                         "authorization": "not_completed"})
        before = path.stat()
        self.assertEqual(self.status(work_dir)["result"]["reason"], "binding_missing")
        self.assertFalse(self.status()["result"]["enabled"])
        with closing(connect(self.config, "rw")) as db:
            db.execute("DROP TRIGGER fail_grant")
        retry = self.apply(self.project, work_dir, identity, "--write-instructions", "--enable")["result"]
        self.assertEqual(retry["steps"]["instructions"], "already_present")
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertTrue(self.status(work_dir)["result"]["can_write"])

    def test_late_binding_conflict_rolls_back_requested_grant(self):
        first = self.call("init", data={"name": "管理项目甲"})
        manager = self.directory("OtherManager")
        second = self.call("init", "--enable-followup", project=manager, data={"name": "管理项目乙"})
        work_dir = self.directory("LateBinding")
        root, directory = followup.work_root(work_dir)

        @contextmanager
        def insert_late(*, writing=False):
            if writing:
                with config_transaction(writing=True) as db:
                    db.execute("INSERT INTO directory_bindings VALUES (?, ?, ?, ?, ?, ?)", (
                        root, str(manager.resolve()), second["project_id"], second["data_generation"], *directory,
                    ))
            with config_transaction(writing=writing) as db:
                yield db

        with patch.object(followup, "registry_path", return_value=self.config.with_name("projects.json")):
            with patch.object(followup, "config_transaction", side_effect=insert_late):
                with self.assertRaises(WorklogError) as caught:
                    followup.apply(self.project, work_dir, first["project_id"], first["data_generation"],
                                   write_instructions=True, enable=True)
        self.assertEqual(caught.exception.details["reason_code"], "followup_binding_conflict")
        self.assertEqual(caught.exception.details["steps"]["authorization"], "not_completed")
        self.assertEqual(self.status(work_dir)["project_id"], second["project_id"])
        self.assertFalse(self.status()["result"]["enabled"])

    def test_late_file_creation_does_not_overwrite_another_writer(self):
        identity = self.call("init", data={"name": "管理项目"})
        work_dir = self.directory("LateFile")
        path = work_dir / "AGENTS.md"
        link = os.link

        def create_then_link(*args, **kwargs):
            path.write_bytes(b"# Concurrent instructions\n")
            return link(*args, **kwargs)

        with patch.object(followup, "registry_path", return_value=self.config.with_name("projects.json")):
            with patch.object(followup.os, "link", side_effect=create_then_link):
                with self.assertRaises(WorklogError) as caught:
                    followup.apply(self.project, work_dir, identity["project_id"], identity["data_generation"],
                                   write_instructions=True, enable=True)
        self.assertEqual(caught.exception.details["reason_code"], "followup_instructions_changed")
        self.assertEqual(path.read_bytes(), b"# Concurrent instructions\n")
        self.assertFalse(self.status(work_dir)["result"]["can_write"])

    def test_locked_directory_replacement_leaves_both_directories_untouched(self):
        identity = self.call("init", data={"name": "管理项目"})
        work_dir = self.directory("LockedRoot")
        former = self.root / "FormerRoot"
        locked = followup.locked_work_dir

        @contextmanager
        def replace_after_lock(*args):
            with locked(*args) as fd:
                work_dir.rename(former)
                work_dir.mkdir()
                (work_dir / "AGENTS.md").write_bytes(b"# Replacement directory\n")
                yield fd

        with patch.object(followup, "registry_path", return_value=self.config.with_name("projects.json")):
            with patch.object(followup, "locked_work_dir", side_effect=replace_after_lock):
                with self.assertRaises(WorklogError) as caught:
                    followup.apply(self.project, work_dir, identity["project_id"], identity["data_generation"],
                                   write_instructions=True, enable=True)
        self.assertEqual(caught.exception.details["reason_code"], "work_directory_changed")
        self.assertEqual((work_dir / "AGENTS.md").read_bytes(), b"# Replacement directory\n")
        self.assertFalse((former / "AGENTS.md").exists())
        self.assertFalse(self.status(work_dir)["result"]["can_write"])
