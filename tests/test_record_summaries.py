from argparse import Namespace
from contextlib import closing

from test_context import SeededContextCase
from worklog_store import WorklogError, connect
from worklog_summaries import latest_work_update, summaries


class RecordSummaryTests(SeededContextCase):
    def query(self, db, **filters):
        options = dict(type="record", status=None, kind=None, task=None, blocked=False,
                       display_status=None, view=None, priority=None, tag=None, limit=20, cursor=None)
        return summaries(db, self.identity, Namespace(**(options | filters)))

    def save(self, db, key, at, *, kind="PROGRESS", task=True):
        db.execute(
            "INSERT INTO context_records (record_id, scope, task_id, kind, summary, body_md, details_json, recorded_at)"
            " VALUES (?, ?, ?, ?, ?, '合成原文', '{}', ?)",
            (key, "TASK" if task else "PROJECT", self.task["task_id"] if task else None, kind, key, at),
        )

    def test_filter_then_page_with_timezone_boundaries_and_scope(self):
        with closing(connect(self.db, "rw")) as db, db:
            for key, at in (
                ("before", "2026-12-16T23:59:59.999999+00:00"),
                ("start", "2026-12-17T00:00:00.000000+00:00"),
                ("inside", "2026-12-17T04:00:00.000000+00:00"),
                ("end", "2026-12-18T00:00:00.000000+00:00"),
            ):
                self.save(db, key, at)
            self.save(db, "decision", "2026-12-17T10:00:00.000000+00:00", kind="DECISION")
            self.save(db, "project", "2026-12-17T12:00:00.000000+00:00", task=False)
            whole = self.query(db)
            self.assertEqual(len(whole["items"]), 6)
            lower = "2026-12-17T08:00:00+08:00"
            upper = "2026-12-18T00:00:00Z"
            only_lower = self.query(db, kind="PROGRESS", scope="TASK", recorded_from=lower)
            self.assertEqual([row["record_id"] for row in only_lower["items"]], ["end", "inside", "start"])
            only_upper = self.query(db, kind="PROGRESS", scope="TASK", recorded_before=upper)
            self.assertEqual([row["record_id"] for row in only_upper["items"]], ["inside", "start", "before"])
            filters = dict(kind="PROGRESS", scope="TASK", recorded_from=lower, recorded_before=upper, limit=1)
            first = self.query(db, **filters)
            self.assertEqual(first["items"][0]["record_id"], "inside")
            cursor = first["next_cursor"]
            second = self.query(db, cursor=cursor, **(filters | {"recorded_from": "2026-12-17T00:00:00Z"}))
            self.assertEqual(second["items"][0]["record_id"], "start")
            self.assertIsNone(second["next_cursor"])
            self.assertNotIn("position", second["items"][0])
            with self.assertRaisesRegex(WorklogError, "belongs to another query"):
                self.query(db, cursor=cursor, **(filters | {"recorded_before": None}))
            with self.assertRaisesRegex(WorklogError, "UTC offset"):
                self.query(db, recorded_before="2026-12-18")
            with self.assertRaisesRegex(WorklogError, "must not be later"):
                self.query(db, recorded_from=upper, recorded_before=lower)

    def test_same_time_prefers_handoff_then_context_then_last_of_each_kind(self):
        task_id = self.task["task_id"]
        at = "2026-12-17T00:00:00.000000+00:00"
        with closing(connect(self.db, "rw")) as db, db:
            db.execute("INSERT INTO client_sessions VALUES ('codex', 'sample')")
            db.execute("INSERT INTO task_runs (run_id,task_id,client,session_id,working_directory,state,opened_at)"
                       " VALUES ('run', ?, 'codex', 'sample', ?, 'OPEN', ?)", (task_id, str(self.project), at))

            def legacy(key, kind):
                db.execute("INSERT INTO entries (entry_id,task_id,run_id,kind,summary,body_md,next_step,recorded_at)"
                           " VALUES (?, ?, 'run', ?, ?, '合成原文', '下一步', ?)", (key, task_id, kind, key, at))

            def latest(expected):
                self.assertEqual(latest_work_update(db, task_id)["summary"], expected)
                self.assertEqual(self.query(db, type="task")["items"][0]["source"]["id"], expected)

            for key in ("legacy-z", "legacy-a"):
                legacy(key, "PROGRESS")
            latest("legacy-a")
            for key in ("context-z", "context-a"):
                self.save(db, key, at)
            latest("context-a")
            for key in ("handoff-z", "handoff-a"):
                legacy(key, "HANDOFF")
            latest("handoff-a")
            self.save(db, "newer", "2026-12-17T00:00:00.000001+00:00")
            latest("newer")
