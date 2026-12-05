from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_context import ContextCase, ROOT, invoke, progress, source_at
from test_task_lifecycle_upgrade import CONTEXT_FILES
from worklog_store import connect, project_db, schema_version, uid
from worklog_update_transaction import RECEIPT
from worklog_weekly import save_json
import worklog_upgrade


class UpdateProjectMigrationTest(ContextCase):
    def setUp(self):
        super().setUp()
        old = source_at("45886c60a847f98b5d190523a9ab9db7d18bf231", self.root / "schema4-cli", CONTEXT_FILES + (
            "schema_lifecycle.sql", "schema_v4.sql", "worklog_projects.py", "worklog_release.py", "release-version.json",
        ))
        self.identity = self.call("init", cli=old, data={"name": "旧版合成项目"})
        self.other = self.root / "另一个旧项目"
        self.other.mkdir()
        self.call("init", cli=old, project=self.other, data={"name": "另一个旧项目"})
        self.current = self.root / "新版项目"
        self.current.mkdir()
        self.call("init", project=self.current, data={"name": "新版项目"})

    def update_service(self, action, *args):
        status, result = invoke(ROOT / "worklog_update_transaction.py", self.project, action, "--home", str(self.home),
                                *args, home=self.home)
        self.assertEqual(status, 0, result)
        return result

    def query(self):
        return self.update_service("project-status")["projects"]

    def selected(self):
        return next(row for row in self.query() if row["project_path"] == str(self.project.resolve()))

    def confirm(self, row):
        return self.update_service(
            "project-upgrade", "--project-path", row["project_path"], "--project-id", row["project_id"],
            "--data-generation", row["data_generation"], "--schema-version", str(row["schema_version"]),
            "--target-schema", str(row["target_schema"]),
        )

    def database_schema(self, path):
        with closing(connect(path, "ro")) as db:
            return schema_version(db)

    def test_preview_is_read_only_and_confirmation_migrates_only_one_database(self):
        self.write("task-create", "task", self.identity, title="保留任务")
        self.write("record", "progress", self.identity, scope="PROJECT", records=[progress("保留历史")])
        rows = {row["project_path"]: row for row in self.query()}
        project = str(self.project.resolve())
        self.assertEqual(set(rows), {project, str(self.other.resolve())})
        row = rows[project]
        self.assertEqual((row["schema_version"], row["target_schema"]), (4, 5))
        self.assertFalse(Path(row["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)

        result = self.confirm(row)
        self.assertEqual(result["state"], "upgraded", result)
        backup = Path(result["backup_path"])
        self.assertEqual(backup.parent, Path(row["backup_directory"]))
        self.assertEqual(backup.stat().st_mode & 0o077, 0)
        self.assertEqual(self.database_schema(backup), 4)
        self.assertEqual(self.database_schema(self.db), 5)
        self.assertEqual(self.database_schema(project_db(self.other)), 4)
        latest = self.update_service("project-status")["last_migration"]
        self.assertEqual(latest["backup_path"], str(backup))
        self.assertEqual(latest["project_name"], "旧版合成项目")
        for path in (backup, self.db):
            with closing(connect(path, "ro")) as db:
                self.assertEqual([r["title"] for r in db.execute("SELECT title FROM tasks")], ["保留任务"])
                self.assertEqual([r["summary"] for r in db.execute("SELECT summary FROM context_records")], ["保留历史"])
        self.assertEqual(self.confirm(row)["state"], "confirmation_required")
        self.assertEqual(list(backup.parent.iterdir()), [backup])

    def test_another_data_generation_requires_fresh_confirmation(self):
        row = self.selected()
        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE project SET data_generation = ?", (uid(),))
        self.assertEqual(self.confirm(row)["state"], "confirmation_required")
        self.assertFalse(Path(row["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)

    def test_unusable_backup_directory_blocks_upgrade(self):
        row = self.selected()
        other_directory = self.root / "other-backups"
        other_directory.mkdir()
        Path(row["backup_directory"]).symlink_to(other_directory)
        result = self.confirm(row)
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("backup_path", result)
        self.assertEqual(list(other_directory.iterdir()), [])
        self.assertEqual(self.database_schema(self.db), 4)

    def test_interrupted_software_update_blocks_backup_and_migration(self):
        row = self.selected()
        receipt = self.home / ".local/share/worklog" / RECEIPT
        save_json(receipt, {"schema": 1, "active": {"waiting": True}})
        self.assertEqual(self.confirm(row)["state"], "busy")
        self.assertFalse(Path(row["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)

    def test_busy_database_does_not_hide_other_projects(self):
        with closing(connect(project_db(self.other), "rw")) as busy, busy:
            busy.execute("BEGIN EXCLUSIVE")
            result = self.update_service("project-status")
        self.assertEqual([row["project_path"] for row in result["projects"]], [str(self.project.resolve())])
        self.assertIn("1 个", result["message"])

    def test_concurrent_write_preserves_the_backup_and_leaves_the_database_at_schema_four(self):
        row = self.selected()
        backup = worklog_upgrade.backup

        def backup_and_write(*args, **kwargs):
            result = backup(*args, **kwargs)
            self.write("task-create", "concurrent-task", self.identity, title="备份之后新增")
            return result

        with patch.object(worklog_upgrade, "backup", side_effect=backup_and_write):
            result = worklog_upgrade.upgrade_registered_project(
                self.home, row["project_path"], row["project_id"], row["data_generation"], 4, 5,
            )
        self.assertEqual(result["state"], "failed")
        self.assertEqual(self.database_schema(Path(result["backup_path"])), 4)
        self.assertEqual(self.database_schema(self.db), 4)
        self.assertEqual(self.call("task-get", "T001")["result"]["title"], "备份之后新增")
