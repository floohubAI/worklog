"""Explicit consistent backups and transactional schema upgrades."""

from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from time import monotonic
from uuid import uuid4

from worklog_followup import (
    database_file_id, read_restore_state, read_restore_version, require_database_file, require_database_target,
    require_restore_authority,
)
from worklog_projects import locked_registry, read_registry, registry_path
from worklog_update_guard import business_write, require_business_writes_enabled
from worklog_store import (
    CONTEXT_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION, LIFECYCLE_SCHEMA_VERSION, PROTOCOL_V2_SCHEMA_VERSION,
    SCHEMA_VERSION, WorklogError, connect, json_text, metadata, project_db, require_project, require_project_id,
    schema_version,
)


def require_migration_source(project, version, expected_id, expected_generation, expected_schema):
    if expected_generation is None:
        require_project_id(project, expected_id)
    else:
        require_project(project, expected_id, expected_generation)
    if expected_schema is not None and version != expected_schema:
        raise WorklogError("schema_changed", "The project schema changed after confirmation.")


def backup(path, destination, *, expected_id=None, expected_generation=None, expected_schema=None,
           expected_directory=None):
    output = Path(destination).expanduser().resolve()
    if expected_directory is not None and output.parent != expected_directory:
        raise WorklogError("invalid_backup", "The backup directory has changed.")
    if output.exists():
        raise WorklogError("backup_exists", "Backup destination already exists.")
    fd, name = tempfile.mkstemp(prefix=".worklog-backup-", dir=output.parent)
    os.close(fd)
    temp = Path(name)
    try:
        with closing(connect(path, "ro")) as source, closing(connect(temp, "rw")) as copy:
            source.execute("BEGIN")
            project = metadata(source)
            version = schema_version(source)
            require_migration_source(project, version, expected_id, expected_generation, expected_schema)
            source.backup(copy)
            if metadata(copy) != project or schema_version(copy) != version:
                raise WorklogError("invalid_backup", "Backup identity or schema differs.")
            check_integrity(copy)
        try:
            os.link(temp, output)
        except FileExistsError as exc:
            raise WorklogError("backup_exists", "Backup destination already exists.") from exc
    finally:
        temp.unlink()
    return project, {"backup_path": str(output), "schema_version": version}


def check_integrity(db):
    if [row[0] for row in db.execute("PRAGMA integrity_check")] != ["ok"] or db.execute(
        "PRAGMA foreign_key_check"
    ).fetchone():
        raise WorklogError("invalid_backup", "Database failed integrity or foreign key checks.")


def install_schema(db, filename, version):
    # executescript commits a pending transaction before running its script.
    schema = Path(__file__).with_name(filename).read_text(encoding="utf-8")
    for statement in schema.split(";"):
        if statement.strip():
            db.execute(statement)
    db.execute(f"PRAGMA user_version = {version}")


def install_context_schema(db):
    install_schema(db, "schema_context.sql", CONTEXT_SCHEMA_VERSION)


def install_lifecycle_schema(db):
    install_schema(db, "schema_lifecycle.sql", LIFECYCLE_SCHEMA_VERSION)


def install_v4_schema(db):
    install_schema(db, "schema_v4.sql", PROTOCOL_V2_SCHEMA_VERSION)


def distinct_backup(path, backup_name):
    copy = Path(backup_name).expanduser().resolve()
    if not copy.is_file() or copy.samefile(path):
        raise WorklogError("invalid_backup", "Supply a separate existing SQLite backup.")
    return copy


@contextmanager
def restore_lock(path):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path.with_name("restore.lock"), flags, 0o600), "r+b") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise WorklogError("invalid_restore_state", "The project restore lock must be a regular file.")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise WorklogError("project_restoring", "A restore already holds this project's recovery lock.") from exc
        yield


def write_restore_state(path, project, version, state):
    marker = path.with_name("restore-state.json")
    fields = {key: project[key] for key in ("project_id", "data_generation")}
    output = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".restore-state-", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(json_text({**fields, "restore_version": version, "state": state}).encode("utf-8"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, marker)
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def require_restore_base(db, path, file_id, expected_id, expected_generation, expected_restore_version):
    project = metadata(db)
    require_project(project, expected_id, expected_generation)
    require_database_file(path, file_id)
    state = read_restore_state(path, project)
    require_restore_authority(state["restore_version"] if state is not None else None, expected_restore_version)
    return project


def restore(path, backup_name, *, expected_id, expected_generation, expected_restore_version=None):
    """Recover one installed database without replacing its file or public identity."""
    require_business_writes_enabled()
    copy_path = distinct_backup(path, backup_name)
    file_id = database_file_id(path)
    version = str(uuid4())
    with restore_lock(path), ExitStack() as update_guard, closing(connect(copy_path, "ro")) as copy, closing(connect(path, "rw")) as db:
        require_restore_base(db, path, file_id, expected_id, expected_generation, expected_restore_version)
        copy.execute("BEGIN")
        original = metadata(copy)
        require_project(original, expected_id, expected_generation)
        check_integrity(copy)
        schema = schema_version(copy)
        with db:
            db.execute("BEGIN IMMEDIATE")
            update_guard.enter_context(business_write())
            current = require_restore_base(db, path, file_id, expected_id, expected_generation, expected_restore_version)
            write_restore_state(path, current, version, "restoring")
        # A separate transaction is required by SQLite's backup API. The
        # project-wide marker continues to block all supported write paths.
        copy.backup(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            project = metadata(db)
            require_project(project, expected_id, expected_generation)
            require_database_file(path, file_id)
            if (schema_version(db) != schema or metadata(db) != original
                    or read_restore_state(path, project) != {
                        "project_id": expected_id, "data_generation": expected_generation,
                        "restore_version": version, "state": "restoring",
                    }):
                raise WorklogError("invalid_restore_state", "The restored database or its recovery marker changed.")
            check_integrity(db)
            write_restore_state(path, project, version, "ready")
    return project, {"state": "ready", "restore_version": version, "schema_version": schema}


def upgrade(path, backup_name, *, expected_id=None, expected_generation=None, expected_schema=None,
            expected_restore_version=None, home=None):
    require_business_writes_enabled(home)
    file_id = database_file_id(path)
    with closing(connect(path, "ro")) as source:
        restore_version = read_restore_version(path, metadata(source))
    require_restore_authority(restore_version, expected_restore_version)
    copy_path = distinct_backup(path, backup_name)
    with ExitStack() as update_guard, closing(connect(path, "rw")) as db, db:
        # The tasks table is rebuilt with the same keys. Check all foreign keys before commit.
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("BEGIN IMMEDIATE")
        update_guard.enter_context(business_write(home))
        project = metadata(db)
        require_database_target(path, project, file_id, restore_version)
        version = schema_version(db)
        require_migration_source(project, version, expected_id, expected_generation, expected_schema)
        if version == SCHEMA_VERSION:
            raise WorklogError("already_upgraded", "Database is already at the current schema.")
        with closing(connect(copy_path, "ro")) as copy, copy:
            copy.execute("BEGIN")
            if schema_version(copy) != version or metadata(copy) != project:
                raise WorklogError("invalid_backup", "Backup must have the original identity and schema.")
            check_integrity(copy)
            # Compare logical content, including saved receipts. A stale backup cannot protect newer writes.
            if list(copy.iterdump()) != list(db.iterdump()):
                raise WorklogError("invalid_backup", "Backup differs from the current database. Back up again.")
        if version == LEGACY_SCHEMA_VERSION:
            install_context_schema(db)
        if version < LIFECYCLE_SCHEMA_VERSION:
            install_lifecycle_schema(db)
        if version < PROTOCOL_V2_SCHEMA_VERSION:
            install_v4_schema(db)
        install_schema(db, "schema_v5.sql", SCHEMA_VERSION)
        check_integrity(db)
        require_database_target(path, project, file_id, restore_version)
    return project, {"previous_schema_version": version, "schema_version": SCHEMA_VERSION}


def registered_database(entry, *, checking=False):
    path = project_db(entry["path"])
    if str(path.parent.parent) != entry["path"] or path.resolve(strict=True) != path or not path.is_file():
        raise WorklogError("invalid_project_path", "The registered project database path has changed.")
    with closing(connect(path, "ro")) as db, db:
        if checking:
            db.execute("PRAGMA busy_timeout = 50")
        db.execute("BEGIN")
        project = metadata(db)
        require_project_id(project, entry["project_id"])
        version = schema_version(db)
        restore_version = read_restore_version(path, project)
    return path, project, version, restore_version


PROJECT_READ_ERRORS = (OSError, RuntimeError, ValueError, sqlite3.Error, WorklogError)


def project_migration_candidates(home):
    projects = []
    unreadable = 0
    entries = sorted(read_registry(registry_path(home)).values(), key=lambda entry: entry["path"])
    deadline = monotonic() + 4
    for position, entry in enumerate(entries):
        if monotonic() >= deadline:
            unreadable += len(entries) - position
            break
        try:
            path, project, version, restore_version = registered_database(entry, checking=True)
        except PROJECT_READ_ERRORS:
            unreadable += 1
            continue
        if version < SCHEMA_VERSION:
            projects.append({**project, "project_path": entry["path"], "schema_version": version,
                             "restore_version": restore_version, "target_schema": SCHEMA_VERSION,
                             "backup_directory": str(path.parent / "backups")})
    result = {"state": "ready", "projects": projects}
    if unreadable:
        result["message"] = f"有 {unreadable} 个已登记项目的数据库无法核对。请检查项目位置和访问权限。"
    return result


def upgrade_registered_project(home, project_path, project_id, data_generation, from_schema, to_schema,
                               *, expected_restore_version=None):
    changed = {"state": "confirmation_required", "message": "项目位置、身份、数据库或恢复版本已变化。请刷新并重新确认。"}
    if to_schema != SCHEMA_VERSION or not LEGACY_SCHEMA_VERSION <= from_schema < to_schema:
        return changed
    with business_write(home), locked_registry(home) as (_, projects):
        entry = projects.get(project_path)
        if entry is None or entry["project_id"] != project_id:
            return changed
        try:
            path, project, version, restore_version = registered_database(entry)
        except PROJECT_READ_ERRORS:
            return changed
        if (project["data_generation"] != data_generation or version != from_schema
                or restore_version != expected_restore_version):
            return changed
        return migrate_with_backup(path, project, from_schema, to_schema, expected_restore_version, home=home)


def current_migration_schema(path, project):
    entry = {"path": str(path.parent.parent), "project_id": project["project_id"]}
    try:
        _, current, schema, _ = registered_database(entry, checking=True)
    except PROJECT_READ_ERRORS:
        return None
    return schema if current["data_generation"] == project["data_generation"] else None


def migrate_with_backup(path, project, from_schema, to_schema, restore_version, *, home):
    directory = path.parent / "backups"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = directory / f"before-schema-{to_schema}-{stamp}-{uuid4().hex}.sqlite3"
    guards = {"expected_id": project["project_id"], "expected_generation": project["data_generation"],
              "expected_schema": from_schema}
    try:
        if directory.is_symlink():
            raise OSError("The backup directory must not be a symbolic link.")
        directory.mkdir(mode=0o700, exist_ok=True)
        _, saved = backup(path, backup_path, expected_directory=directory, **guards)
    except PROJECT_READ_ERRORS:
        return {"state": "failed", "project_path": str(path.parent.parent),
                "schema_version": current_migration_schema(path, project),
                "message": "未能创建并验证数据库备份。请检查项目和备份目录后重试。"}
    try:
        upgrade(path, saved["backup_path"], expected_restore_version=restore_version, home=home, **guards)
    except PROJECT_READ_ERRORS:
        state = "failed"
        message = "数据库升级未完成，备份已保留。请核对项目状态后重新确认。"
        current_schema = current_migration_schema(path, project)
    else:
        state = "upgraded"
        current_schema = to_schema
        message = f"项目数据库已从 schema {from_schema} 升到 schema {to_schema}。"
    return {"state": state, "message": message, "backup_path": saved["backup_path"],
            "project_name": project["name"], "project_path": str(path.parent.parent), "schema_version": current_schema}
