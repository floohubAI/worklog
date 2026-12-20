"""Exercise T041 project lookup, authoritative evidence and global publication."""
from contextlib import closing, nullcontext
import json
from unittest.mock import patch

from test_context import ContextCase, item, progress, source_at
from test_task_lifecycle_upgrade import CONTEXT_FILES
import worklog_memory as memory
from worklog_memory_global import GLOBAL_LIMIT, PROJECT_LIMIT, memory_token_count, prepare_global
from worklog_store import WorklogError, connect, project_db, uid


class MemoryQueryGlobalTest(ContextCase):
    def setUp(self):
        super().setUp()
        runtime = patch("worklog_memory_runtime.publication_guard", return_value=nullcontext())
        runtime.start()
        self.addCleanup(runtime.stop)
        self.identity = self.call("init", data={"name": "纸舟记忆方案"})
        self.task = self.write("task-create", "make", self.identity, title="记忆方案选型")["result"]["task"]

    def project_row(self, identity):
        return next(row for row in memory.memory_projects(home=self.home)
                    if row["project_id"] == identity["project_id"])

    def new_project(self, directory, name):
        path = self.root / directory
        path.mkdir()
        identity = self.call("init", data={"name": name}, project=path)
        self.write("task-create", uid(), identity, project=path, title="另一项目的机密任务标题")
        return path, identity

    def publish(self, plan, draft):
        result = memory.publish_memory(plan, draft, run="test-run", home=self.home)
        self.assertEqual(result["status"], "published")
        return result

    def draft_project(self, identity=None, overview="记忆方案概览", body="# 记忆主题"):
        row = self.project_row(identity or self.identity)
        plan = memory.prepare_project(row, home=self.home)
        self.assertIsNotNone(plan)
        return self.publish(plan, {"memory": body, "overview": overview})

    def draft_global(self, plan, body="纸舟项目与同行项目有已核实的交接。", sources=None):
        return self.publish(plan, {"memory": body, "sources": sources or [plan["sources"][0]["project_id"]]})

    def append(self, marker, identity=None, path=None):
        identity = identity or self.identity
        self.write("task-create", uid(), identity, title=marker, project=path)

    def decision(self, summary, reason, *, replaces=None):
        refs = [{"type": "USER_CONFIRMATION", "note": "人工确认的隔离样本"}]
        fields = {"replaces_id": replaces} if replaces else {}
        payload = item("DECISION", summary, refs=refs, **fields)
        payload["body_md"] = f"决定：{summary}。理由：{reason}。"
        return self.write("record", uid(), self.identity, scope="PROJECT", records=[payload])["result"]["records"][0]

    def test_at06_each_save_rejects_only_above_mixed_language_limit(self):
        # Each repetition is independently six storage tokens: #, space, abCD, 中, !, newline.
        def mixed(count):
            return "# abCD中!\n" * (count // 6) + "测" * (count % 6)

        for count in (PROJECT_LIMIT - 1, PROJECT_LIMIT, PROJECT_LIMIT + 1):
            self.assertEqual(memory_token_count(mixed(count - 1)) + memory_token_count("览"), count)
            row = self.project_row(self.identity)
            plan = memory.prepare_project(row, home=self.home)
            draft = {"memory": mixed(count - 1), "overview": "览"}
            if count <= PROJECT_LIMIT:
                self.publish(plan, draft)
                self.assertEqual(memory.read_project_memory(row, home=self.home)["memory"], draft["memory"])
                self.append(f"项目容量样本 {count}")
            else:
                state = memory.project_memory_path(row, home=self.home) / "state.json"
                prior = state.read_bytes()
                visible = memory.read_project_memory(row, home=self.home)
                with self.assertRaises(WorklogError) as failure:
                    self.publish(plan, draft)
                self.assertEqual(failure.exception.code, "memory_capacity_exceeded")
                self.assertEqual(failure.exception.details["tokens"], count)
                self.assertEqual(state.read_bytes(), prior)
                self.assertEqual(memory.read_project_memory(row, home=self.home), visible)

        for count in (GLOBAL_LIMIT - 1, GLOBAL_LIMIT, GLOBAL_LIMIT + 1):
            self.assertEqual(memory_token_count(mixed(count)), count)
            plan = prepare_global(home=self.home)
            if count <= GLOBAL_LIMIT:
                self.draft_global(plan, mixed(count))
                self.assertEqual(memory.read_global_memory(home=self.home)["memory"], mixed(count))
                self.draft_project(overview=f"新概览 {count}")
                self.append(f"全局容量样本 {count}")
            else:
                state = memory.global_memory_path(home=self.home) / "state.json"
                prior = state.read_bytes()
                visible = memory.read_global_memory(home=self.home)
                with self.assertRaises(WorklogError) as failure:
                    self.draft_global(plan, mixed(count))
                self.assertEqual(failure.exception.code, "memory_capacity_exceeded")
                self.assertEqual(failure.exception.details["tokens"], count)
                self.assertEqual(state.read_bytes(), prior)
                self.assertEqual(memory.read_global_memory(home=self.home), visible)

    def test_at07_compare_all_and_publish_actual_sources_with_one_global_plan(self):
        sources = [(self.project, self.identity)]
        self.draft_project(overview="低活跃" + "的" * 6990)
        for number in (1, 2):
            path, identity = self.new_project(f"project-{number}", "协作项目")
            self.draft_project(identity, overview="较活跃" + "的" * 6990)
            sources.append((path, identity))

        first = prepare_global(home=self.home)
        chosen = [row["project_id"] for row in first["material"]["projects"]]
        anchor = self.identity["project_id"]
        self.assertEqual(len(first["compared"]), 3)
        self.assertNotIn(anchor, chosen)
        self.draft_global(first, sources=[chosen[0]])
        before = memory.read_global_memory(home=self.home)
        self.assertEqual(len(before["compared"]), 3)
        self.assertEqual([source["project_id"] for source in before["sources"]], [chosen[0]])

        self.append("提升原略过项目的活跃度")
        self.assertIsNone(prepare_global(home=self.home))
        self.assertEqual(memory.read_global_memory(home=self.home), before)
        path, identity = sources[1]
        self.append("随后改变另一项目的概览", identity, path)
        self.draft_project(identity, overview="更新概览" + "的" * 6990)

        plan = prepare_global(home=self.home)
        self.assertIn(anchor, [row["project_id"] for row in plan["material"]["projects"]])
        self.assertEqual(plan["material"]["previous_memory"], before["memory"])
        self.assertEqual(set(plan["compared"]), {identity["project_id"] for _, identity in sources})
        self.draft_global(plan, sources=[anchor])
        self.assertIsNone(prepare_global(home=self.home))
        for path, identity in sources[1:]:
            self.append("同时改变另两个项目概览", identity, path)
            self.draft_project(identity, overview="同批更新")
        combined = prepare_global(home=self.home)
        same_round = [identity["project_id"] for _, identity in sources[1:]]
        self.assertTrue(all(combined["compared"][key] != plan["compared"][key] for key in same_round))
        self.draft_global(combined, sources=same_round)
        self.assertIsNone(prepare_global(home=self.home))
        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE project SET name = '新名称'")
        renamed = prepare_global(home=self.home)
        self.assertNotEqual(renamed["compared"][anchor], combined["compared"][anchor])

    def test_at07_wait_repair_remove_and_rebuild(self):
        self.draft_project()
        path, other = self.new_project("another", "纸舟记忆方案")
        self.draft_project(other, overview="协作而非重名推断")
        first = prepare_global(home=self.home)
        self.draft_global(first, sources=[other["project_id"]])
        offline = self.root / "temporarily-unavailable"
        path.rename(offline)
        self.assertIsNone(prepare_global(home=self.home))
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "available")
        offline.rename(path)
        self.call("--project", str(path), "projects", "remove", "--project-id", other["project_id"])
        self.assertIsNone(prepare_global(home=self.home))
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "available")
        with patch("worklog_memory_global.read_memory_settings",
                   return_value={"enabled": True, "global_retry": True}):
            self.assertIsNotNone(prepare_global(home=self.home))
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "available")

        new_path, new_identity = self.new_project("same-name", "纸舟记忆方案")
        self.draft_project(new_identity)
        second = prepare_global(home=self.home)
        self.assertIn(new_identity["project_id"], second["compared"])
        self.assertNotIn(other["project_id"], second["compared"])
        self.assertEqual(second["material"]["previous_project_ids"], [other["project_id"]])
        self.draft_global(second, sources=[new_identity["project_id"]])

        with closing(connect(project_db(new_path), "rw")) as db:
            db.execute("UPDATE tasks SET title = '失效原采用标题'")
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "invalid")
        recovery = prepare_global(home=self.home)
        self.assertIsNone(recovery["material"]["previous_memory"])
        with self.assertRaises(WorklogError):
            self.draft_global(recovery, body="")
        self.assertEqual(memory.read_global_memory(home=self.home)["status"], "invalid")
        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE tasks SET title = '失效剩下的概览'")
        self.assertIsNone(prepare_global(home=self.home))

    def test_at10_chat_and_explicit_cli_read_same_authoritative_sources(self):
        other, other_id = self.new_project("other-work", "纸舟记忆方案")
        self.draft_project(other_id, overview="只有项目层定位")
        first = self.draft_project(overview="纸舟记忆方向")
        owner = self.baseline_write("claim", "claim-seed", self.identity, task_id=self.task["task_id"],
                                    expected_revision=self.task["revision"], client="codex",
                                    session_id="origin-isolated")["result"]["task"]
        legacy = self.baseline_write("handoff", "handoff-seed", self.identity, task_id=self.task["task_id"],
                                     expected_revision=owner["revision"], run_id=owner["active_run"]["run_id"],
                                     summary="记忆方案旧交接", body_md="历史交接正文。", next_step="等待查证")["result"]["entry"]
        old = self.decision("首轮强制注入", "当时希望省去手工查找")
        task_context = self.call("context", "--task", "T001")["result"]["task"]
        blocker = {"status": "OPEN", "blocked_work": "记忆方案验证", "unblock_condition": "样本通过"}
        activity = self.write("record", "work-evidence", self.identity, scope="TASK", task_id=self.task["task_id"],
                              expected_revision=task_context["revision"],
                              expected_context_position=task_context["context_position"],
                              records=[progress("已比较两种记忆方案"),
                                       item("BLOCKER", "等待记忆方案验证", details=blocker)])["result"]["records"]
        published = self.draft_project(overview="纸舟记忆方向", body="旧决定：首轮强制注入")
        self.assertNotEqual(first["version"], published["version"])
        prior_source = memory.read_project_memory(self.project_row(self.identity), home=self.home)["source"]
        self.assertIn(old["record_id"], prior_source["adopted_records"])
        self.draft_global(prepare_global(home=self.home), body="纸舟记忆方案有两个独立登记。")
        current = self.decision("按需读取", "普通问候无需注入项目背景", replaces=old["record_id"])
        task_context = self.call("context", "--task", "T001")["result"]["task"]
        resolved = item("BLOCKER", "记忆方案验证完成",
                        details={**blocker, "status": "RESOLVED", "outcome_md": "已对照两份样本"},
                        refs=[{"type": "RECORD", "target_record_id": activity[0]["record_id"]}],
                        replaces_id=activity[1]["record_id"])
        self.write("record", "resolve", self.identity, scope="TASK", task_id=self.task["task_id"],
                   expected_revision=task_context["revision"],
                   expected_context_position=task_context["context_position"], records=[resolved])

        markers = {"CODEX_THREAD_ID": "t041-query-isolated"}
        query = {"topic": "记忆方案", "project_id": self.identity["project_id"]}
        manual = self.call("--project", str(self.project), "memory-context", data=query)
        chat = self.call("--chat", "memory_context", data=query, markers=markers)
        self.assertEqual(chat, manual)
        self.assertEqual(chat["result"]["project"]["project_id"], self.identity["project_id"])
        self.assertEqual(chat["result"]["project_records"][0]["record_id"], current["record_id"])
        self.assertIn("普通问候无需注入项目背景", chat["result"]["project_records"][0]["body_md"])
        self.assertNotIn(old["record_id"], {row["record_id"] for row in chat["result"]["project_records"]})
        blockers = [row for row in chat["result"]["task_records"] if row["kind"] == "BLOCKER"]
        self.assertEqual([row["status"] for row in blockers], ["RESOLVED"])
        self.assertEqual(blockers[0]["details"]["outcome_md"], "已对照两份样本")
        self.assertFalse(chat["result"]["tasks"][0]["blocked"])
        self.assertEqual(chat["result"]["memory"]["status"], "invalid")
        original = self.call("--chat", "entry_get", data={"entry_id": legacy["entry_id"]}, markers=markers)
        self.assertEqual(original["result"]["body_md"], "历史交接正文。")
        self.call("--chat", "entry_get", data={"entry_id": legacy["entry_id"]}, project=other,
                  markers=markers, error="entry_not_found")

        unbound = self.root / "unbound"
        unbound.mkdir()
        self.call("--chat", "memory_context", data={}, project=unbound, markers=markers,
                  error="followup_not_authorized")
        locate = self.call("--chat", "memory_locate", data={"query": "纸舟"}, project=unbound, markers=markers)["result"]
        self.assertEqual(locate["status"], "clarify")
        self.assertEqual({item["project_id"] for item in locate["projects"]},
                         {self.identity["project_id"], other_id["project_id"]})
        self.assertNotIn("另一项目的机密任务标题", json.dumps(locate, ensure_ascii=False))
        self.call("--chat", "memory_context", data={"project_id": other_id["project_id"]}, markers=markers,
                  error="project_mismatch")
        self.call("--chat", "--project", str(other), "memory_context", data={}, markers=markers,
                  error="project_mismatch")
        switched = self.call("--chat", "memory_context", data={"task": "T001"}, project=other, markers=markers)
        self.assertEqual(switched["result"]["project"]["project_id"], other_id["project_id"])
        self.assertEqual(switched["result"]["tasks"][0]["title"], "另一项目的机密任务标题")
        before = self.db.read_bytes()
        self.call("memory-configure", data={"enabled": False})
        closed = self.call("--chat", "memory_context", data=query, markers=markers)["result"]
        self.assertEqual(closed["memory"]["status"], "disabled")
        self.assertIsNone(closed["memory"]["body_md"])
        self.assertEqual(closed["project_records"], chat["result"]["project_records"])
        self.assertEqual(self.db.read_bytes(), before)

    def test_at10_task_filter_preserves_selected_task_and_its_own_evidence_at_limit_one(self):
        other = self.write("task-create", "competing-task", self.identity,
                           title="记忆方案另一任务")["result"]["task"]
        matching = self.write("record", "matching-project-evidence", self.identity, scope="PROJECT",
                              records=[progress("现行记忆方案", related_task_id=self.task["number"])])
        self.write("record", "more-recent-other-evidence", self.identity, scope="PROJECT",
                   records=[progress("其他任务的现行记忆方案", related_task_id=other["number"])])

        request = {"task": self.task["number"], "topic": "记忆方案", "limit": 1}
        chat = self.call("--chat", "memory_context", data=request, markers={"CODEX_THREAD_ID": "scope-sample"})
        manual = self.call("--project", str(self.project), "memory-context", data=request)
        self.assertEqual(chat, manual)
        self.assertEqual([row["task_id"] for row in chat["result"]["tasks"]], [self.task["task_id"]])
        self.assertEqual([row["record_id"] for row in chat["result"]["project_records"]],
                         [matching["result"]["records"][0]["record_id"]])

    def test_at10_current_query_omits_terminal_and_earlier_open_actions(self):
        details = {"status": "OPEN", "blocked_work": "整理试验", "unblock_condition": "已经复验"}
        task_id = self.task["task_id"]
        seeded = self.write("record", "seed-action-history", self.identity, scope="TASK", task_id=task_id,
                            expected_revision=self.task["revision"], expected_context_position=0,
                            records=[progress("历史进展"), item("TODO", "以前的待办", details={"status": "OPEN"}),
                                     item("BLOCKER", "以前的阻塞", details=details)])["result"]["records"]
        markers = {"CODEX_THREAD_ID": "history-sample"}
        def fetch():
            return self.call("--chat", "memory_context", data={"task": "T001"}, markers=markers)["result"]

        self.assertEqual({row["record_id"] for row in fetch()["task_records"]}, {row["record_id"] for row in seeded})

        current = self.call("context", "--task", "T001")["result"]["task"]
        cancelled = self.write("task-cancel", "cancel-actions", self.identity, task_id=task_id,
                               expected_revision=current["revision"], reason="停止合成项目")["result"]["task"]
        self.assertEqual([row["record_id"] for row in fetch()["task_records"]], [seeded[0]["record_id"]])
        self.write("task-reopen", "reopen-actions", self.identity, task_id=task_id,
                   expected_revision=cancelled["revision"], reason="按新范围复查",
                   evidence=[{"type": "USER_CONFIRMATION", "note": "隔离测试确认按新范围复查"}])
        self.assertEqual([row["record_id"] for row in fetch()["task_records"]], [seeded[0]["record_id"]])
        current = self.call("context", "--task", "T001")["result"]["task"]
        new_item = item("TODO", "新一轮待办", details={"status": "OPEN"})
        saved, = self.write("record", "new-action", self.identity, scope="TASK", task_id=task_id,
                            expected_revision=current["revision"], expected_context_position=current["context_position"],
                            records=[new_item])["result"]["records"]
        self.assertEqual({row["record_id"] for row in fetch()["task_records"]},
                         {seeded[0]["record_id"], saved["record_id"]})
        history = self.call("--chat", "record_get", data={"record_id": seeded[2]["record_id"]}, markers=markers)
        self.assertEqual(history["result"]["status"], "OPEN")

    def test_at10_schema_four_originals_survive_corrupt_memory_runtime(self):
        old_cli = source_at("v0.4.0", self.root / "schema4-cli", CONTEXT_FILES + (
            "schema_lifecycle.sql", "schema_v4.sql", "worklog_projects.py", "worklog_release.py", "release-version.json",
        ))
        path = self.root / "old-project"
        path.mkdir()
        identity = self.call("init", cli=old_cli, project=path, data={"name": "旧合成项目"})
        task = self.write("task-create", "old-task", identity, cli=old_cli, project=path,
                          title="旧任务入口")["result"]["task"]
        records = [item("TODO", "仍待处理", details={"status": "OPEN"}),
                   item("BLOCKER", "仍待核对", details={
                       "status": "OPEN", "blocked_work": "核对", "unblock_condition": "收到依据",
                   })]
        expected = self.write("record", "old-items", identity, cli=old_cli, project=path, scope="TASK",
                              task_id=task["task_id"], expected_revision=task["revision"],
                              expected_context_position=0, records=records)["result"]["records"]

        def fetch():
            return self.call("--project", str(path), "memory-context", data={"task": task["number"]})["result"]

        ready = fetch()
        self.assertEqual(ready["memory"]["status"], "upgrade_required")
        self.assertEqual({row["record_id"] for row in ready["task_records"]},
                         {item["record_id"] for item in expected})
        settings = self.home / ".local/share/worklog/memory-runtime.json"
        for malformed in ("{broken", '{"lease":true}'):
            with self.subTest(malformed=malformed):
                settings.write_text(malformed)
                readable = fetch()
                self.assertEqual(readable["memory"], {"status": "unreadable", "body_md": None, "updated_at": None})
                self.assertEqual(readable["task_records"], ready["task_records"])
                self.assertEqual(settings.read_text(), malformed)
