"""Synthetic project and database fixtures for T041 A1–A3."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
import json
from pathlib import Path
import shutil
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from test_context import ContextCase, item, progress
import worklog_memory as memory
from worklog_store import WorklogError, append_change, connect, project_db, timestamp, uid, write_request
from worklog_upgrade import write_restore_state

DRAFT = {"memory": "# 项目主题\n\n测试与交付。", "overview": "测试与交付"}


class ProjectMemoryTest(ContextCase):
    def setUp(self):
        super().setUp()
        self.identity = self.call("init", data={"name": "隔离记忆"})
        self.draft_count = 0
        self.enabled = True

        # Fix the runtime and capacity inputs so A can prove its own branches
        # with no model invocation. AT-06 and AT-09 test these boundaries themselves.
        runtime = SimpleNamespace(
            read_memory_settings=lambda **_: {"enabled": self.enabled},
            publication_guard=lambda *_, **__: nullcontext(),
        )
        capacity = SimpleNamespace(validate_capacity=lambda *a: None)
        modules = patch.dict(sys.modules, {"worklog_memory_runtime": runtime, "worklog_memory_global": capacity})
        modules.start()
        self.addCleanup(modules.stop)

    @property
    def project_row(self):
        return next(row for row in memory.memory_projects(home=self.home) if row["path"] == str(self.project.resolve()))

    @property
    def storage(self):
        return memory.project_memory_path(self.identity, home=self.home)

    def state(self):
        return memory.read_state(self.storage)

    def prepare(self):
        return memory.prepare_project(self.project_row, home=self.home)

    def publish(self, plan, draft=DRAFT):
        self.draft_count += 1
        return memory.publish_memory(plan, draft, run={"test_only": True}, home=self.home)

    def read(self):
        return memory.read_project_memory(self.project_row, home=self.home)

    def tasks(self, count):
        ids = []
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for index in range(count):
                title = f"标题 {index + 1:03d}" if index not in (4, 5) else "重名任务"
                payload = {**self.identity_fields(self.identity), "title": title, "operation_id": uid()}
                task = write_request(db, self.identity, "task-create", payload)["task"]
                ids.append(task["task_id"])
            db.execute("UPDATE tasks SET updated_at = '2026-01-01T00:00:00Z'")
        return ids

    def write(self, command, operation, identity, *, args=(), project=None, **fields):
        marker = project_db(project or self.project).with_name("restore-state.json")
        if marker.is_file():
            version = json.loads(marker.read_text())["restore_version"]
            args = (*args, "--restore-version", version)
        return super().write(command, operation, identity, args=args, project=project, **fields)

    def task_progress(self, task_id, summary):
        task = self.call("context", "--task", task_id)["result"]["task"]
        return self.write("record", uid(), self.identity, scope="TASK", task_id=task_id,
                          expected_revision=task["revision"], expected_context_position=task["context_position"],
                          records=[progress(summary)])["result"]["records"][0]

    def decision(self, summary, *, replaces=None):
        proof = {"type": "USER_CONFIRMATION", "note": "隔离项目中的明确决定"}
        fields = {} if replaces is None else {"replaces_id": replaces}
        chosen = item("DECISION", summary, refs=[proof], **fields)
        return self.write("record", uid(), self.identity, scope="PROJECT", records=[chosen])["result"]["records"][0]

    def backup(self, name):
        path = self.root / name
        self.call("backup", "--output", str(path))
        return path

    def restore(self, path, version=None):
        args = () if version is None else ("--restore-version", version)
        self.call(*args, "restore", "--backup", str(path), "--project-id", self.identity["project_id"],
                  "--data-generation", self.identity["data_generation"])

    def assert_rejected(self, plan, *, draft=DRAFT, code="stale_memory"):
        before = (self.storage / "state.json").read_bytes()
        with self.assertRaises(WorklogError) as failure:
            self.publish(plan, draft)
        self.assertEqual(failure.exception.code, code)
        self.assertEqual((self.storage / "state.json").read_bytes(), before)

    def test_at02_empty_and_title_boundaries(self):
        self.assertIsNone(self.prepare())
        self.assertFalse(self.storage.exists())
        for size in (12, 100, 101):
            with self.subTest(size=size):
                with closing(connect(self.db, "rw")) as db:
                    db.execute("DELETE FROM changes")
                    db.execute("DELETE FROM tasks")
                ids = self.tasks(size)
                expected = sorted(zip(ids, [f"标题 {index + 1:03d}" if index not in (4, 5) else "重名任务"
                                            for index in range(size)]))
                if self.storage.exists():
                    shutil.rmtree(self.storage)
                extra = self.root / f"未登记 {size}"
                extra.mkdir()
                with patch("worklog_memory.registered_projects", wraps=memory.registered_projects) as registry:
                    plan = self.prepare()
                    self.assertTrue(registry.called)
                self.assertEqual(plan["material"], {"titles": [sample[1] for sample in expected[:100]]})
                if size == 101:
                    last = expected[-1]
                    with closing(connect(self.db, "ro")) as db:
                        before = db.execute("SELECT updated_at FROM tasks WHERE task_id = ?", (last[0],)).fetchone()[0]
                    self.task_progress(last[0], "仅追加一条进展")
                    with closing(connect(self.db, "ro")) as db:
                        self.assertEqual(db.execute("SELECT updated_at FROM tasks WHERE task_id = ?", (last[0],)).fetchone()[0],
                                         before)
                    self.assertEqual(self.prepare()["material"]["titles"],
                                     [last[1], *(sample[1] for sample in expected[:99])])

    def test_at02_unmanaged_file_is_preserved(self):
        self.tasks(1)
        self.storage.mkdir(parents=True)
        raw = self.storage / "MEMORY.md"
        raw.write_text("已有文档。", encoding="utf-8")
        with self.assertRaises(WorklogError) as failure:
            self.prepare()
        self.assertEqual(failure.exception.code, "memory_storage_invalid")
        self.assertEqual(raw.read_text(), "已有文档。")

    def test_at03_initial_positions_survive_retry_and_leave_later_changes(self):
        (task_id,) = self.tasks(1)
        self.decision("起点之前的决定")
        plan = self.prepare()
        self.assertEqual(plan["material"], {"titles": ["标题 001"]})
        latest = self.task_progress(task_id, "起点之后的工作")
        self.assertEqual(self.call("record-get", latest["record_id"])["result"]["summary"], "起点之后的工作")
        self.assert_rejected(plan, draft={"memory": "存在正文但不含概览"}, code="invalid_memory_draft")
        retry = self.prepare()
        self.assertEqual(retry["checkpoints"], plan["checkpoints"])
        self.assertGreater(retry["observed"]["records"][0], retry["checkpoints"]["records"][0])
        self.publish(retry)
        delta = self.prepare()
        self.assertEqual([row["record_id"] for row in delta["material"]["changes"]["records"]], [latest["record_id"]])
        self.publish(delta)
        self.assertIsNone(self.prepare())

    def test_at04_increment_covers_task_changes_and_unsequenced_records(self):
        (first,) = self.tasks(1)
        self.publish(self.prepare())
        new = self.write("task-create", uid(), self.identity, title="首次整理后的任务")["result"]["task"]["task_id"]
        self.assertEqual(self.prepare()["material"]["changes"]["tasks"][0]["kind"], "task-create")
        self.publish(self.prepare())
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE tasks SET title = '同 ID 改名' WHERE task_id = ?", (new,))
            append_change(db, "task-rename", uid(), uid(), timestamp(), new)
        self.assertEqual(self.prepare()["material"]["changes"]["tasks"], [
            {"kind": "task-rename", "task_id": new, "title": "同 ID 改名", "status": "TODO", "archived": 0},
        ])
        self.publish(self.prepare())
        task = self.call("task-get", first)["result"]
        self.write("task-start", uid(), self.identity, task_id=first, expected_revision=task["revision"])
        self.assertEqual(self.prepare()["material"]["changes"]["tasks"][0]["status"], "IN_PROGRESS")
        self.publish(self.prepare())
        original = self.decision("现行决定一")
        decision_plan = self.prepare()
        self.publish(decision_plan)
        updated = self.decision("现行决定二", replaces=original["record_id"])
        changes = self.prepare()
        self.assertEqual(changes["observed"]["tasks"], decision_plan["observed"]["tasks"])
        self.assertEqual([record["record_id"] for record in changes["material"]["changes"]["records"]], [updated["record_id"]])
        self.publish(changes)
        self.assertIsNone(self.prepare())

    def test_at04_consecutive_replacements_identify_old_adopted_content(self):
        self.tasks(1)
        self.publish(self.prepare())
        old = self.decision("旧决定已在正文中使用")
        self.publish(self.prepare(), {**DRAFT, "memory": "旧决定已在正文中使用"})
        interim = self.decision("中间决定", replaces=old["record_id"])
        final = self.decision("最终决定", replaces=interim["record_id"])
        changes = self.prepare()["material"]["changes"]
        self.assertEqual([row["record_id"] for row in changes["records"]], [final["record_id"]])
        self.assertEqual([row["record_id"] for row in changes["invalidated_records"]], [old["record_id"]])
        self.assertEqual(changes["invalidated_records"][0]["summary"], "旧决定已在正文中使用")

    def test_at08_inline_project_identifiers_must_match_real_local_evidence(self):
        self.tasks(1)
        plan = self.prepare()
        for draft in ({**DRAFT, "memory": "请查看 T999"}, {**DRAFT, "overview": f"请查看记录 {uid()}"}):
            with self.subTest(draft=draft):
                self.assert_rejected(plan, draft=draft, code="invalid_memory_draft")
        self.publish(plan, {**DRAFT, "overview": "请查看 T001"})

    def test_at05_append_is_deferred_and_late_correction_rejects_unreferenced_draft(self):
        (task,) = self.tasks(1)
        self.publish(self.prepare())
        decision = self.decision("记忆采用的决定")
        plan = self.prepare()
        appended = self.task_progress(task, "并发普通追加")
        first = self.publish(plan)
        self.assertEqual(first["checkpoints"], plan["checkpoints"])
        following = self.prepare()
        self.assertEqual(following["material"]["changes"]["records"][0]["record_id"], appended["record_id"])

        ordinary_source = memory.source_database

        @contextmanager
        def correction_before_sqlite(*args, **kwargs):
            if kwargs.get("write_guard"):
                self.decision("在最终事务前更正", replaces=decision["record_id"])
            with ordinary_source(*args, **kwargs) as locked:
                yield locked

        with patch.object(memory, "source_database", correction_before_sqlite):
            self.assert_rejected(following)
        self.assertEqual(self.read()["status"], "invalid")
        self.assertEqual(self.call("record-get", decision["record_id"])["result"]["status"], "SUPERSEDED")

    def test_at05_save_holds_business_db_until_publication(self):
        self.tasks(1)
        self.publish(self.prepare())
        decision = self.decision("先发布的决定")
        plan = self.prepare()
        correction_started = Event()
        publishing = memory.save_frame
        future = None

        def amend():
            correction_started.set()
            return self.decision("发布后才提交的更正", replaces=decision["record_id"])

        with ThreadPoolExecutor(max_workers=1) as worker:
            def around_publication(*args, **kwargs):
                nonlocal future
                future = worker.submit(amend)
                self.assertTrue(correction_started.wait(3))
                self.assertFalse(future.done())
                return publishing(*args, **kwargs)

            with patch.object(memory, "save_frame", side_effect=around_publication):
                self.assertEqual(self.publish(plan)["status"], "published")
            self.assertIsNotNone(future.result(timeout=10))
        self.assertEqual(self.read()["status"], "invalid")

    def test_at08_invalid_and_interrupted_publication_never_exposes_new_state(self):
        self.tasks(1)
        self.publish(self.prepare())
        self.decision("正在整理")
        plan = self.prepare()
        for draft in ({}, {"memory": "", "overview": "有概览"}, {**DRAFT, "extra": {}},
                      {**DRAFT, "project_id": uid()}, {**DRAFT, "references": {"task_ids": [uid()]}},
                      {**DRAFT, "references": {"record_ids": [uid()]}}):
            with self.subTest(draft=draft):
                self.assert_rejected(plan, draft=draft, code="invalid_memory_draft")
        before = self.read()
        with patch.object(memory, "save_state", side_effect=OSError("staged body but commit interrupted")):
            with self.assertRaises(OSError):
                self.publish(plan)
        self.assertEqual(self.read(), before)
        self.publish(plan)
        self.assert_rejected(plan)

    def test_at11_recover_with_same_frame_or_last_trusted_position(self):
        self.tasks(1)
        self.publish(self.prepare())
        second = self.decision("首轮后增量")
        first_update = self.publish(self.prepare())
        current = first_update["checkpoints"]
        fresh = self.decision("尚未处理的决定")
        original = self.state()["current"]
        path = memory.frame_path(self.storage, original)
        path.unlink()
        self.assertEqual(self.read()["status"], "recovering")
        plan = self.prepare()
        self.assertEqual(plan["mode"], "recovery")
        self.assertEqual(plan["checkpoints"], current)
        with patch.object(memory, "save_state", side_effect=OSError("interrupt a recovery")):
            with self.assertRaises(OSError):
                self.publish(plan)
        self.assertEqual(self.state()["current"], original)
        self.publish(plan)
        self.assertEqual([row["record_id"] for row in self.prepare()["material"]["changes"]["records"]],
                         [fresh["record_id"]])
        self.assertEqual(self.call("record-get", second["record_id"])["result"]["summary"], "首轮后增量")

        # A pre-existing transaction copy with exactly the current body and
        # progress is enough to replace a missing body without a new draft.
        state = self.state()
        frame = state["current"]
        alternate = {**frame, "version": uid()}
        copy_path = memory.frame_path(self.storage, alternate)
        copy_path.parent.mkdir()
        shutil.copyfile(memory.frame_path(self.storage, frame), copy_path)
        memory.save_state(self.storage, {**state, "previous": alternate})
        memory.frame_path(self.storage, frame).unlink()
        self.assertEqual(self.prepare()["mode"], "restore")
        self.publish(self.prepare(), None)
        self.assertEqual(self.read()["status"], "available")

    def test_at17_cross_schema_conflict_and_independent_old_project(self):
        self.tasks(1)
        duplicate = self.root / "跨 schema 的旧身份副本"
        duplicate.mkdir()
        copy = project_db(duplicate)
        copy.parent.mkdir()
        shutil.copyfile(self.backup("duplicate.sqlite3"), copy)
        with closing(connect(copy, "rw")) as db:
            db.execute("PRAGMA user_version=4")
        self.call("projects", "register", project=duplicate)
        self.assertEqual({row["status"] for row in memory.memory_projects(home=self.home)}, {"duplicate_project"})
        self.assertIsNone(self.prepare())
        self.assertEqual(self.call("task-get", "T001", project=duplicate)["result"]["title"], "标题 001")

        legacy = self.root / "独立旧项目"
        legacy.mkdir()
        # Create a schema 4 fixture without changing the current installation.
        legacy_identity = self.call("init", data={"name": "独立旧项目"}, project=legacy)
        legacy_db = project_db(legacy)
        with closing(connect(legacy_db, "rw")) as db:
            db.execute("PRAGMA user_version=4")
        self.write("task-create", uid(), legacy_identity, project=legacy, title="旧版任务")
        states = {Path(row["path"]).name: row["status"] for row in memory.memory_projects(home=self.home)}
        self.assertEqual(states[legacy.name], "upgrade_required")
        self.assertEqual(self.call("task-get", "T001", project=legacy)["result"]["title"], "旧版任务")

    def test_at18_restore_record_and_task_source_forks(self):
        (task,) = self.tasks(1)
        self.publish(self.prepare())
        older = self.backup("before-fork.sqlite3")
        decision = self.decision("被旧库恢复撤掉的决定")
        self.publish(self.prepare())
        source = self.read()["source"]
        self.publish({"scope": "global", "base_version": None, "compared": {source["project_id"]: "固定 Hash"},
                      "sources": [source]}, {"memory": "围绕交付开展工作。", "sources": [source["project_id"]]})
        self.task_progress(task, "旧草稿读取到的进展")
        inflight = self.prepare()
        self.restore(older)
        for summary in ("不同决定追平原记录位", "不同决定超过原记录位"):
            self.decision(summary)
        self.assert_rejected(inflight)
        self.assertEqual(self.read()["status"], "invalid")
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "invalid")
        self.assertEqual(self.prepare()["mode"], "recovery")
        self.publish(self.prepare())
        self.publish(self.prepare())

        task_older = self.backup("before-task-fork.sqlite3")
        state = self.call("task-get", task)["result"]
        self.write("task-start", uid(), self.identity, task_id=task, expected_revision=state["revision"])
        self.publish(self.prepare())
        before = self.state()["current"]["checkpoints"]
        marker = json.loads(self.db.with_name("restore-state.json").read_text())
        self.restore(task_older, marker["restore_version"])
        for title in ("不同任务变更追平", "不同任务变更超过"):
            self.write("task-create", uid(), self.identity, title=title)
        self.assertEqual(self.prepare()["observed"]["records"], before["records"])
        self.assertGreater(self.prepare()["observed"]["tasks"][0], before["tasks"][0])
        self.assertEqual(self.read()["status"], "invalid")

    def test_at18_global_hides_a_source_during_recovery_but_not_an_offline_source(self):
        self.tasks(1)
        self.publish(self.prepare())
        source = self.read()["source"]
        plan = {"scope": "global", "base_version": None, "compared": {source["project_id"]: "固定 Hash"},
                "sources": [source]}
        draft = {"memory": "有依据的项目联系。", "sources": [source["project_id"]]}
        saved = self.publish(plan, draft)
        original = memory.read_global_memory(home=self.home)

        offline = self.root / "暂离线的工作项目.sqlite3"
        self.db.rename(offline)
        self.assertEqual(memory.read_global_memory(home=self.home), original)

        restore_version = uid()
        write_restore_state(self.db, self.identity, restore_version, "restoring")
        hidden = memory.read_global_memory(home=self.home)
        self.assertEqual((hidden["status"], hidden["memory"], hidden["version"]), ("invalid", None, saved["version"]))
        offline.rename(self.db)
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "invalid")

        retained = {**plan, "base_version": saved["version"], "sources": [{**source, "retained": True}]}
        with self.assertRaises(WorklogError) as failure:
            self.publish(retained, draft)
        self.assertEqual(failure.exception.code, "stale_memory")
        self.assertEqual(memory.read_global_memory(home=self.home)["version"], saved["version"])

        write_restore_state(self.db, self.identity, restore_version, "ready")
        self.assertEqual(memory.read_global_memory(home=self.home), original)
        self.db.with_name("restore-state.json").write_text("{损坏的恢复标记")
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "invalid")

    def test_at08_global_rejects_direct_task_and_record_identifiers(self):
        (task_id,) = self.tasks(1)
        self.publish(self.prepare())
        record_id = self.decision("记录原文")["record_id"]
        self.publish(self.prepare())
        source = self.read()["source"]
        plan = {"scope": "global", "base_version": None, "compared": {source["project_id"]: "固定 Hash"},
                "sources": [source]}
        draft = {"memory": "继续整理项目概览。", "sources": [source["project_id"]]}
        invalid = (
            {**draft, "memory": "建议继续核对任务T001原文。"},
            {**draft, "memory": f"任务 `{task_id}` 尚未完成。"},
            {**draft, "memory": f"记录[{record_id.upper()}]需回查。"},
            {**draft, "references": {"record_ids": [record_id]}},
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(WorklogError) as failure:
                self.publish(plan, value)
            self.assertEqual(failure.exception.code, "invalid_memory_draft")
            self.assertEqual(memory.read_global_memory(home=self.home)["status"], "missing")
        self.assertEqual(self.publish(plan, draft)["status"], "published")

    def test_at08_global_allows_full_names_only_for_selected_project_identities(self):
        self.tasks(1)
        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE project SET name = ?", ("T041 记忆方案",))
        self.publish(self.prepare())
        source = self.read()["source"]

        def add_project(label, title):
            path = self.root / label
            path.mkdir()
            identity = self.call("init", data={"name": title}, project=path)
            self.write("task-create", uid(), identity, project=path, title="隔离任务")
            project = next(row for row in memory.memory_projects(home=self.home)
                           if row["project_id"] == identity["project_id"])
            self.publish(memory.prepare_project(project, home=self.home))
            return memory.read_project_memory(project, home=self.home)["source"]

        same_name = add_project("同名项目", "T041 记忆方案")
        other = add_project("未选择项目", "T043 升级方案")
        candidates = [source, same_name, other]
        plan = {"scope": "global", "base_version": None, "compared": {}, "sources": candidates}
        for body in ("# T041 记忆方案续篇", "# T043 升级方案", "## T041 记忆方案\n回查任务 T041。"):
            with self.subTest(body=body), self.assertRaises(WorklogError) as failure:
                self.publish(plan, {"memory": body, "sources": [source["project_id"]]})
            self.assertEqual(failure.exception.code, "invalid_memory_draft")

        global_body = "## T041 记忆方案\n继续核对 **T041 记忆方案** 的项目级范围。"
        saved = self.publish(plan, {"memory": global_body, "sources": [source["project_id"]]})
        self.assertEqual([row["project_id"] for row in saved["sources"]], [source["project_id"]])
        self.assertEqual(memory.read_global_memory(home=self.home)["memory"], global_body)

        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE project SET name = ?", ("T042 记忆方案",))
        renamed = self.read()["source"]
        renamed_plan = {**plan, "base_version": saved["version"], "sources": [renamed, same_name]}
        published = self.publish(renamed_plan, {"memory": "## T042 记忆方案\n原项目名称为 T041 记忆方案。",
                                             "sources": [source["project_id"]]})
        self.assertEqual(published["sources"][0]["project_names"], ["T041 记忆方案", "T042 记忆方案"])
        self.assertEqual([row["project_id"] for row in published["sources"]], [source["project_id"]])
