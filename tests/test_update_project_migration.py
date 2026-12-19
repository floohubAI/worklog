from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_context import ContextCase, progress, source_at
from test_task_lifecycle_upgrade import CONTEXT_FILES
from worklog_store import connect, project_db, schema_version, uid
from worklog_update_guard import change_gate, directory
import worklog_upgrade


class UpdateProjectMigrationTest(ContextCase):
    def setUp(self):
        super().setUp()
        old = source_at("v0.4.0", self.root / "schema4-cli", CONTEXT_FILES + (
            "schema_lifecycle.sql", "schema_v4.sql", "worklog_projects.py", "worklog_release.py", "release-version.json",
        ))
        self.identity = self.call("init", cli=old, data={"name": "旧版合成项目"})
        self.other = self.root / "另一个旧项目"
        self.other.mkdir()
        self.call("init", cli=old, project=self.other, data={"name": "另一个旧项目"})
        self.current = self.root / "新版项目"
        self.current.mkdir()
        self.call("init", project=self.current, data={"name": "新版项目"})

    def query(self):
        return self.call("project-migrations")["result"]["projects"]

    def selected(self):
        return next(row for row in self.query() if row["project_path"] == str(self.project.resolve()))

    def confirm(self, row, *, error=None, confirmed=True, markers=None):
        version = row.get("restore_version")
        version_args = ("--restore-version", version) if version is not None else ()
        confirmation_args = ("--confirm",) if confirmed else ()
        response = self.call(
            "--project", row["project_path"], *version_args, "migrate-project", "--project-id", row["project_id"],
            "--data-generation", row["data_generation"], "--schema-version", str(row["schema_version"]),
            "--target-schema", str(row["target_schema"]), *confirmation_args, error=error, markers=markers,
        )
        return response["result"] if error is None else response["error"]["details"]

    def restore_same_schema_four(self):
        backup = self.root / "identical-schema-four.sqlite3"
        self.call("backup", "--output", str(backup))
        guards = ("--project-id", self.identity["project_id"], "--data-generation", self.identity["data_generation"])
        ready = self.call("restore", "--backup", str(backup), *guards)["result"]
        self.assertEqual(ready["schema_version"], 4)
        return backup, ready["restore_version"]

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
        self.assertEqual(result["project_name"], "旧版合成项目")
        self.assertEqual(result["schema_version"], 5)
        for path in (backup, self.db):
            with closing(connect(path, "ro")) as db:
                self.assertEqual([r["title"] for r in db.execute("SELECT title FROM tasks")], ["保留任务"])
                self.assertEqual([r["summary"] for r in db.execute("SELECT summary FROM context_records")], ["保留历史"])
        self.assertEqual(self.confirm(row, error="confirmation_required")["state"], "confirmation_required")
        self.assertEqual(list(backup.parent.iterdir()), [backup])

    def test_another_restore_version_requires_fresh_confirmation(self):
        old = self.selected()
        self.assertIsNone(old["restore_version"])
        _, version = self.restore_same_schema_four()
        self.assertEqual(self.confirm(old, error="confirmation_required")["state"], "confirmation_required")
        self.assertFalse(Path(old["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)
        fresh = self.selected()
        self.assertEqual(fresh["restore_version"], version)
        self.assertEqual(self.confirm(fresh)["state"], "upgraded")
        self.assertEqual(self.database_schema(self.db), 5)
        self.assertEqual(self.database_schema(project_db(self.other)), 4)

    def test_cli_upgrade_requires_current_restore_version(self):
        backup, version = self.restore_same_schema_four()
        original = ("upgrade", "--backup", str(backup), "--project-id", self.identity["project_id"])
        self.call(*original, error="restore_version_changed")
        self.call("--restore-version", uid(), *original, error="restore_version_changed")
        self.assertEqual(self.database_schema(self.db), 4)
        self.assertEqual(self.call("--restore-version", version, *original)["result"]["schema_version"], 5)

    def test_another_data_generation_requires_fresh_confirmation(self):
        row = self.selected()
        with closing(connect(self.db, "rw")) as db:
            db.execute("UPDATE project SET data_generation = ?", (uid(),))
        self.assertEqual(self.confirm(row, error="confirmation_required")["state"], "confirmation_required")
        self.assertFalse(Path(row["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)

    def test_unusable_backup_directory_blocks_upgrade(self):
        row = self.selected()
        other_directory = self.root / "other-backups"
        other_directory.mkdir()
        Path(row["backup_directory"]).symlink_to(other_directory)
        result = self.confirm(row, error="migration_failed")
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("backup_path", result)
        self.assertEqual(list(other_directory.iterdir()), [])
        self.assertEqual(self.database_schema(self.db), 4)

    def test_live_software_install_blocks_backup_and_migration(self):
        row = self.selected()
        with change_gate(directory(self.home)):
            self.confirm(row, error="update_verification_pending")
        self.assertFalse(Path(row["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)

    def test_migration_requires_explicit_manual_confirmation(self):
        row = self.selected()
        self.confirm(row, error="confirmation_required", confirmed=False)
        self.confirm(row, error="confirmation_required", markers={"CODEX_THREAD_ID": "local-test"})
        self.assertFalse(Path(row["backup_directory"]).exists())
        self.assertEqual(self.database_schema(self.db), 4)

    def test_busy_database_does_not_hide_other_projects(self):
        with closing(connect(project_db(self.other), "rw")) as busy, busy:
            busy.execute("BEGIN EXCLUSIVE")
            result = self.call("project-migrations")["result"]
        self.assertEqual([row["project_path"] for row in result["projects"]], [str(self.project.resolve())])
        self.assertIn("1 个", result["message"])

    def test_backup_failure_reports_a_concurrent_manual_migration(self):
        row = self.selected()
        backup = worklog_upgrade.backup
        manual_backup = self.root / "manual-before-schema-five.sqlite3"

        def concurrent_upgrade(path, *args, **kwargs):
            backup(path, manual_backup)
            worklog_upgrade.upgrade(path, manual_backup, home=self.home)
            return backup(path, *args, **kwargs)

        with patch.object(worklog_upgrade, "backup", side_effect=concurrent_upgrade):
            result = worklog_upgrade.upgrade_registered_project(
                self.home, row["project_path"], row["project_id"], row["data_generation"], 4, 5,
            )
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("backup_path", result)
        self.assertEqual(result["schema_version"], self.database_schema(self.db))
        self.assertEqual(result["schema_version"], 5)
        self.assertEqual(self.database_schema(manual_backup), 4)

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
