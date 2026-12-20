"""Collect committed work and publish complete memory snapshots."""

from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile
from uuid import UUID

from worklog_context import record_view
from worklog_followup import database_file_id, read_restore_version, require_database_target
from worklog_projects import locked_registry, registered_projects, registry_path
from worklog_store import (
    EFFECTIVE_TODOS_SQL, SCHEMA_VERSION, WorklogError, change_view, connect, effective_blockers_sql, json_text,
    metadata, project_db, require_project, schema_version, timestamp, uid,
)
from worklog_summaries import tasks_sql
from worklog_update_guard import business_write, directory

SOURCES = {
    "tasks": ("changes", "seq", "seq, change_id, payload"),
    "records": ("context_records", "position", "*"),
}
TASK_EVENTS = {
    "task-create", "task-rename", "task-start", "task-pause", "task-resume",
    "task-complete", "task-cancel", "task-reopen", "task-archive", "task-unarchive",
}
UNAVAILABLE = (OSError, ValueError, RuntimeError, sqlite3.Error, WorklogError)
NO_BODY = {"memory": None, "overview": None, "updated_at": None, "source": None}
GLOBAL_DETAIL_ID = re.compile(
    r"(?<![A-Za-z0-9])(?:T[0-9]{3,}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def memory_root(home=None):
    return directory(home) / "memory"


def fingerprint(value):
    return sha256(json_text(value).encode("utf-8")).hexdigest()


def project_memory_path(project, *, home=None):
    key = fingerprint([project["project_id"], project["data_generation"]])
    return memory_root(home) / "projects" / key


def global_memory_path(*, home=None):
    return memory_root(home) / "global"


def read_text(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "r", encoding="utf-8", newline="") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("Expected a regular snapshot file.")
        return source.read()


def sync_directory(path):
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_text(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent.resolve() != path.parent:
        raise WorklogError("memory_storage_invalid", "Memory storage must use its original directory.")
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False)
    pending = Path(temporary.name)
    try:
        with temporary:
            temporary.write(value)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(pending, path)
        sync_directory(path.parent)
    finally:
        pending.unlink(missing_ok=True)


def frame_path(storage, frame):
    version = frame["version"]
    if str(UUID(version)) != version:
        raise ValueError("Invalid memory version.")
    return storage / version / "MEMORY.md"


def read_state(storage):
    try:
        state = json.loads(read_text(storage / "state.json"))
        if (state["format"] != 1 or not isinstance(state["history"], list)
                or state["current"] is not None and not isinstance(state["current"], dict)):
            raise ValueError("Unknown memory snapshot format.")
        return state
    except FileNotFoundError:
        if os.path.lexists(storage / "MEMORY.md"):
            raise WorklogError("memory_storage_invalid", "An unmanaged MEMORY.md exists in the memory directory.")
        return {"format": 1, "first": None, "current": None, "history": []}
    except (TypeError, KeyError, ValueError, RecursionError) as exc:
        raise WorklogError("memory_storage_invalid", "Check the saved memory snapshot before using it.") from exc


def read_body(storage, frame):
    try:
        memory = read_text(frame_path(storage, frame))
        if fingerprint(memory) == frame["body_digest"]:
            return memory
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return None


def save_state(storage, state):
    atomic_text(storage / "state.json", json_text(state) + "\n")


def save_frame(storage, state, frame, memory):
    old = state["current"]
    frame = {**frame, "version": uid(), "body_digest": fingerprint(memory), "updated_at": timestamp()}
    atomic_text(frame_path(storage, frame), memory)
    history = state["history"]
    if old is not None and ("checkpoints" in old):
        prior = old["checkpoints"]
        if prior not in history:
            history = [*history, prior]
    # The manifest references an immutable file. Replacing it is the publication.
    next_state = {**state, "current": frame, "previous": old, "history": history}
    save_state(storage, next_state)
    previous = state.get("previous")
    if previous is not None:
        try:
            retired = frame_path(storage, previous)
            retired.unlink(missing_ok=True)
            retired.parent.rmdir()
        except (OSError, ValueError):
            pass
    return frame


def memory_projects(*, home=None):
    projects = []
    for registered in registered_projects(registry_path(home)):
        project = {**registered, "name": registered.get("name"), "data_generation": None}
        if registered["status"] == "available":
            try:
                path = project_db(project["path"])
                database_file_id(path)
                with closing(connect(path, "ro")) as db:
                    db.execute("BEGIN")
                    identity = metadata(db)
                    if identity["project_id"] != project["project_id"]:
                        project.update(status="identity_mismatch")
                    else:
                        project.update(identity)
                        project["status"] = "ready" if schema_version(db) == SCHEMA_VERSION else "upgrade_required"
                        if project["status"] == "ready":
                            read_restore_version(path, identity)
            except UNAVAILABLE:
                project.update(status="unavailable")
        reasons = {
            "unavailable": "Check the registered database path, permissions and restore status.",
            "duplicate_project": "Resolve the duplicate registration before organizing memory.",
            "identity_mismatch": "Correct the registration to match the database identity.",
            "upgrade_required": "Use the existing per-project backup and upgrade to schema 5.",
        }
        project["reason"] = reasons.get(project["status"])
        projects.append(project)
    return projects


def registered_project(project, home):
    for current in memory_projects(home=home):
        if current["path"] == project["path"]:
            if (current["project_id"] != project["project_id"] or project.get("data_generation") is not None
                    and current["data_generation"] != project["data_generation"]):
                return {**current, "status": "identity_mismatch", "reason": "The selected project's identity changed."}
            return current
    return {**project, "status": "not_registered", "reason": "Register this project before organizing memory."}


@contextmanager
def source_database(project, *, write_guard=False):
    path = project_db(project["path"])
    file_id = database_file_id(path)
    with closing(connect(path, "rw" if write_guard else "ro")) as db, db:
        db.execute("BEGIN IMMEDIATE" if write_guard else "BEGIN")
        current = metadata(db)
        require_project(current, project["project_id"], project["data_generation"])
        if schema_version(db) != SCHEMA_VERSION:
            raise WorklogError("upgrade_required", "Memory requires schema 5.")
        restore_version = read_restore_version(path, current)
        require_database_target(path, current, file_id, restore_version)
        yield db, file_id, restore_version
        require_database_target(path, current, file_id, restore_version)


def source_checkpoints(db, requested=None):
    checkpoints = {}
    for source, (table, column, fields) in SOURCES.items():
        position = db.execute(f"SELECT COALESCE(MAX({column}), 0) FROM {table}").fetchone()[0]
        if requested is not None:
            position = requested[source][0]
        payload = sha256()
        last = 0
        for row in db.execute(f"SELECT {fields} FROM {table} WHERE {column} <= ? ORDER BY {column}", (position,)):
            last = row[column]
            payload.update(json_text(list(row)).encode("utf-8") + b"\n")
            if source == "records":
                refs = db.execute("SELECT reference_json FROM context_record_refs WHERE record_id = ? ORDER BY ordinal",
                                  (row["record_id"],))
                for ref in refs:
                    payload.update(json_text(ref[0]).encode("utf-8") + b"\n")
        checkpoints[source] = [last, payload.hexdigest()]
    return checkpoints


def checkpoints_match(db, checkpoints):
    return source_checkpoints(db, checkpoints) == checkpoints


def recent_titles(db):
    return [dict(row) for row in db.execute(
        "SELECT id AS task_id, title FROM (" + tasks_sql(db) + ") ORDER BY updated_at DESC, id ASC LIMIT 100"
    )]


def increment(db, after, through):
    tasks = {}
    for row in db.execute("SELECT * FROM changes WHERE seq > ? AND seq <= ? ORDER BY seq",
                          (after["tasks"][0], through["tasks"][0])):
        event = change_view(row)
        if event["kind"] in TASK_EVENTS:
            task_id = event["task"]["task_id"]
            task = db.execute("SELECT task_id, title, status, archived FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if task is not None:
                tasks[task_id] = {"kind": event["kind"], **dict(task)}

    rows = db.execute("SELECT * FROM context_index WHERE position > ? AND position <= ?"
                      " AND superseded_by IS NULL ORDER BY position", (after["records"][0], through["records"][0]))
    records = []
    for row in rows:
        if row["kind"] in ("BLOCKER", "TODO") and row["status"] == "OPEN" and not record_active(db, row["record_id"]):
            continue
        view = record_view(db, row, None, include_body=True)
        fields = ("record_id", "task_id", "related_task_id", "scope", "kind", "status", "summary", "body_md",
                  "details", "replaces_id", "refs")
        records.append({key: view[key] for key in fields})
    return {"tasks": list(tasks.values()), "records": records}


def record_active(db, record_id):
    row = db.execute("SELECT kind, status, scope FROM context_index WHERE record_id = ?", (record_id,)).fetchone()
    if row is None or row["status"] == "SUPERSEDED":
        return False
    if row["kind"] in ("BLOCKER", "TODO") and row["status"] == "OPEN" and row["scope"] == "TASK":
        effective = effective_blockers_sql(db) if row["kind"] == "BLOCKER" else EFFECTIVE_TODOS_SQL
        return db.execute(f"SELECT 1 FROM ({effective}) WHERE record_id = ?", (record_id,)).fetchone() is not None
    return True


def task_active(db, task_id, expected):
    task = db.execute("SELECT title, status, archived FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    return task is not None and all(task[key] == value for key, value in expected.items())


def adopted_current(db, frame):
    return (
        all(record_active(db, key) for key in frame["adopted_records"])
        and all(task_active(db, key, fields) for key, fields in frame["adopted_tasks"].items())
    )


def project_evidence(db, frame):
    return checkpoints_match(db, frame["checkpoints"]) and adopted_current(db, frame)


def prepare_project(project, *, home=None):
    current = registered_project(project, home)
    if current["status"] != "ready":
        return None
    with business_write(home), locked_registry(home):
        current = registered_project(current, home)
        if current["status"] != "ready":
            return None
        return _prepare_project(current, home)


def _prepare_project(project, home):
    storage = project_memory_path(project, home=home)
    state = read_state(storage)
    prior = state["current"]
    with source_database(project) as (db, file_id, restore_version):
        through = source_checkpoints(db)
        plan = {
            "scope": "project", "project": project, "file_id": file_id, "restore_version": restore_version,
            "base_version": prior["version"] if prior else None,
            "observed": through, "adopted_records": [], "adopted_tasks": {},
        }
        if prior and checkpoints_match(db, prior["checkpoints"]):
            body = read_body(storage, prior)
            if body is not None:
                changes = increment(db, prior["checkpoints"], through)
                records = {key for key in prior["adopted_records"] if record_active(db, key)}
                invalidated = sorted(set(prior["adopted_records"]) - records)
                if invalidated:
                    discarded = []
                    for key in invalidated:
                        row = db.execute("SELECT * FROM context_index WHERE record_id = ?", (key,)).fetchone()
                        if row is not None:
                            view = record_view(db, row, None, include_body=True)
                            discarded.append({field: view[field] for field in ("record_id", "kind", "summary", "body_md")})
                    changes["invalidated_records"] = discarded
                if not any(changes.values()):
                    return None
                tasks = {key: fields for key, fields in prior["adopted_tasks"].items() if task_active(db, key, fields)}
                tasks.update({task["task_id"]: {key: task[key] for key in ("title", "status", "archived")}
                              for task in changes["tasks"]})
                records.update(record["record_id"] for record in changes["records"])
                return {**plan, "mode": "incremental", "checkpoints": through, "adopted_tasks": tasks,
                        "adopted_records": sorted(records), "material": {"memory": body, "changes": changes}}

            alternate = state.get("previous")
            if (alternate and all(prior[key] == alternate[key] for key in
                                  ("checkpoints", "adopted_records", "adopted_tasks", "body_digest", "overview"))
                    and adopted_current(db, alternate) and read_body(storage, alternate) is not None):
                return {**plan, "mode": "restore", "checkpoints": prior["checkpoints"], "restore_frame": alternate,
                        "adopted_tasks": alternate["adopted_tasks"], "adopted_records": alternate["adopted_records"],
                        "material": {}}

        first = state["first"]
        titles = recent_titles(db)
        if not titles:
            return None
        if prior:
            choices = [*state["history"], prior["checkpoints"]]
            if first is not None:
                choices.insert(0, first)
            trusted = next((point for point in reversed(choices) if checkpoints_match(db, point)), None)
            if trusted is None:
                raise WorklogError("memory_repair_required", "No trusted progress is available. Check the project backup.")
            mode = "recovery"
        else:
            if first is None:
                first = through
                save_state(storage, {**state, "first": first})
            if not checkpoints_match(db, first):
                raise WorklogError("memory_repair_required", "The first memory checkpoint has changed after recovery.")
            trusted, mode = first, "first"

        return {**plan, "mode": mode, "checkpoints": trusted,
                "adopted_tasks": {row["task_id"]: {"title": row["title"]} for row in titles},
                "material": {"titles": [row["title"] for row in titles]}}


def read_project_memory(project, *, home=None, db=None):
    from worklog_memory_runtime import read_memory_settings

    if not read_memory_settings(home=home)["enabled"]:
        return {**NO_BODY, "status": "disabled"}
    project = registered_project(project, home)
    if project["status"] != "ready":
        return {**NO_BODY, "status": project["status"], "reason": project["reason"]}
    try:
        storage = project_memory_path(project, home=home)
        frame = read_state(storage)["current"]
        if frame is None:
            return {**NO_BODY, "status": "missing"}
        body = read_body(storage, frame)
        if body is None:
            # An old frame can be retired while a caller is reading it.
            frame = read_state(storage)["current"]
            body = read_body(storage, frame) if frame else None
        if body is None:
            return {**NO_BODY, "status": "recovering", "reason": "The current memory body is missing."}
        with ExitStack() as stack:
            if db is None:
                db, _, __ = stack.enter_context(source_database(project))
            else:
                current = metadata(db)
                require_project(current, project["project_id"], project["data_generation"])
                read_restore_version(project_db(project["path"]), current)
            if not project_evidence(db, frame):
                return {**NO_BODY, "status": "invalid", "reason": "The saved evidence has changed."}
            activity = db.execute("SELECT MAX(updated_at) FROM (" + tasks_sql(db) + ")").fetchone()[0]
            recorded_at = db.execute("SELECT MAX(recorded_at) FROM context_records").fetchone()[0]
            if recorded_at is not None:
                activity = max(activity or "", recorded_at)
        source = {key: frame[key] for key in ("version", "checkpoints", "adopted_records", "adopted_tasks")}
        source.update({key: project[key] for key in ("project_id", "data_generation", "path", "name")})
        return {"status": "available", "memory": body, "overview": frame["overview"], "activity_at": activity,
                "updated_at": frame["updated_at"], "source": source,
                "kind": frame["kind"], "version": frame["version"], "overview_hash": frame["overview_hash"]}
    except (KeyError, TypeError, *UNAVAILABLE) as exc:
        return {**NO_BODY, "status": "unreadable", "reason": str(exc)}


def source_project(source, projects):
    same_id = [row for row in projects if row["project_id"] == source["project_id"]]
    expected = next((row for row in same_id if row["path"] == source["path"]), None)
    if expected is None and len(same_id) == 1 and same_id[0]["status"] == "ready":
        expected = same_id[0]  # A verified move retains the original project and evidence.
    if expected is None and not same_id:
        expected = source  # Removal does not itself invalidate available historical facts.
    if expected is None or expected.get("status") in ("duplicate_project", "identity_mismatch", "upgrade_required"):
        return None
    if expected.get("status") != "unavailable" and expected["data_generation"] != source["data_generation"]:
        return None
    return source | {"path": expected["path"]}


def source_verdict(source, projects):
    project = source_project(source, projects)
    if project is None:
        return "invalid"
    try:
        # The restore marker can rule out this source even when the database
        # is temporarily missing, such as between two steps of recovery.
        read_restore_version(project_db(project["path"]), project)
        with source_database(project) as (db, _, __):
            valid = project_evidence(db, source)
        return "valid" if valid else "invalid"
    except WorklogError as exc:
        return "unavailable" if exc.code == "invalid_project_path" else "invalid"
    except (OSError, sqlite3.OperationalError):
        return "unavailable"
    except (KeyError, TypeError, ValueError, sqlite3.DatabaseError):
        return "invalid"


def read_global_memory(*, home=None):
    from worklog_memory_runtime import read_memory_settings

    base = {"memory": None, "updated_at": None, "version": None, "compared": {}, "sources": []}
    if not read_memory_settings(home=home)["enabled"]:
        return {**base, "status": "disabled"}
    storage = global_memory_path(home=home)
    try:
        frame = read_state(storage)["current"]
        if frame is None:
            return {**base, "status": "missing"}
        body = read_body(storage, frame)
        if body is None:
            frame = read_state(storage)["current"]
            body = read_body(storage, frame) if frame else None
        base.update({key: frame[key] for key in ("updated_at", "version", "compared", "sources")})
        if body is None:
            return {**base, "status": "missing"}
        projects = memory_projects(home=home)
        if any(source_verdict(source, projects) == "invalid" for source in frame["sources"]):
            return {**base, "status": "invalid"}
        return {**base, "status": "available", "memory": body}
    except (KeyError, TypeError, *UNAVAILABLE) as exc:
        return {**base, "status": "unreadable", "reason": str(exc)}


def validated_draft(scope, draft):
    from worklog_memory_global import validate_capacity

    allowed = {"memory", "overview", "references", "project_id", "data_generation"} if scope == "project" else {"memory", "sources"}
    if not isinstance(draft, dict) or set(draft) - allowed:
        raise WorklogError("invalid_memory_draft", "Memory drafts must use the expected object format.")
    memory, overview = draft.get("memory"), draft.get("overview")
    if not isinstance(memory, str) or not memory.strip() or scope == "project" and (
            not isinstance(overview, str) or not overview.strip()):
        raise WorklogError("invalid_memory_draft", "The memory body and required overview must be nonempty.")
    references = draft.get("references", {})
    if not isinstance(references, dict) or set(references) - {"task_ids", "record_ids"} or any(
            not isinstance(items, list) or any(not isinstance(key, str) or not key for key in items)
            for items in references.values()):
        raise WorklogError("invalid_memory_draft", "Use task_ids and record_ids arrays for draft references.")
    validate_capacity(scope, memory, overview)
    return memory, overview, references


def stale():
    return WorklogError("stale_memory", "Memory evidence changed during generation. Check again before publishing.")


def checked_state(storage, plan):
    state = read_state(storage)
    current = state["current"]
    if (current["version"] if current else None) != plan["base_version"]:
        raise stale()
    return state


def inline_project_references(db, project, memory, overview):
    """Resolve identifiers explicitly written into project prose or overview."""
    body = "\n".join((memory, overview))
    task_ids = set()
    record_ids = set()
    for match in GLOBAL_DETAIL_ID.finditer(body):
        key = match[0]
        if key[0] in ("T", "t"):
            task = db.execute("SELECT task_id FROM tasks WHERE number = ?", (key.upper(),)).fetchone()
        else:
            task = db.execute("SELECT task_id FROM tasks WHERE task_id = ?", (key.lower(),)).fetchone()
        if task is not None:
            task_ids.add(task["task_id"])
        elif key.lower() != project["project_id"].lower():
            record_ids.add(key.lower())
    return task_ids, record_ids


def project_frame(db, plan, draft, memory, overview, references):
    project = plan["project"]
    if draft is not None and any(key in draft and draft[key] != project[key]
                               for key in ("project_id", "data_generation")):
        raise WorklogError("invalid_memory_draft", "The draft belongs to a different project.")
    tasks = dict(plan["adopted_tasks"])
    inline_tasks, inline_records = inline_project_references(db, project, memory, overview)
    for key in inline_tasks.union(references.get("task_ids", ())):
        row = db.execute("SELECT title, status, archived FROM tasks WHERE task_id = ?", (key,)).fetchone()
        if row is None:
            raise WorklogError("invalid_memory_draft", "A draft task reference does not belong to this project.")
        tasks[key] = dict(row)
    records = set(plan["adopted_records"])
    for key in inline_records.union(references.get("record_ids", ())):
        row = db.execute("SELECT position FROM context_records WHERE record_id = ?", (key,)).fetchone()
        if row is None or row["position"] > plan["observed"]["records"][0]:
            raise WorklogError("invalid_memory_draft", "A draft record reference is outside the collected project evidence.")
        records.add(key)
    mode = plan["mode"]
    return {"overview": overview, "overview_hash": fingerprint([project["name"], overview]), "adopted_tasks": tasks,
            "adopted_records": sorted(records), "kind": mode, "checkpoints": plan["checkpoints"]}


def publish_project(plan, draft, validated, run, home):
    from worklog_memory_runtime import publication_guard

    project = registered_project(plan["project"], home)
    if project["status"] != "ready" or project["name"] != plan["project"]["name"]:
        raise stale()
    storage = project_memory_path(project, home=home)
    state = checked_state(storage, plan)
    with source_database(project, write_guard=True) as (db, file_id, restore_version):
        if file_id != plan["file_id"] or restore_version != plan["restore_version"]:
            raise stale()
        if not checkpoints_match(db, plan["observed"]) or not adopted_current(db, plan):
            raise stale()
        if plan["mode"] == "restore":
            alternate = plan["restore_frame"]
            memory = read_body(storage, alternate)
            if memory is None:
                raise stale()
            overview, references = alternate["overview"], {}
        else:
            memory, overview, references = validated
        frame = project_frame(db, plan, draft, memory, overview, references)
        if not adopted_current(db, frame):
            raise stale()
        with publication_guard(run, home=home):
            require_database_target(project_db(project["path"]), project, file_id, restore_version)
            return save_frame(storage, state, frame, memory)


def choose_global_sources(plan, draft):
    chosen = draft.get("sources")
    available = {source["project_id"]: source for source in plan["sources"]}
    if (not isinstance(chosen, list) or not chosen
            or any(not isinstance(key, str) or key not in available for key in chosen)
            or len(chosen) != len(set(chosen))):
        raise WorklogError("invalid_memory_draft", "Select one or more distinct projects from the current global materials.")
    return {**plan, "sources": [available[key] for key in chosen]}


def validate_global_details(memory, sources):
    allowed_spans = []
    for name in {name for source in sources for name in source["project_names"]}:
        whole_name = r"(?<![^\W_])" + re.escape(name) + r"(?![^\W_])"
        allowed_spans.extend(match.span() for match in re.finditer(whole_name, memory))
    for detail in GLOBAL_DETAIL_ID.finditer(memory):
        if not any(start <= detail.start() and detail.end() <= end for start, end in allowed_spans):
            raise WorklogError("invalid_memory_draft", "Global memory can contain only project-level information.")


def publish_global(plan, memory, run, home):
    from worklog_memory_runtime import publication_guard

    storage = global_memory_path(home=home)
    state = checked_state(storage, plan)
    previous = state["current"]["sources"] if state["current"] else ()
    historical_names = {(source["project_id"], source["data_generation"]): source.get("project_names", [])
                        for source in previous}
    projects = memory_projects(home=home)
    targets = []
    for source in plan["sources"]:
        target = source_project(source, projects)
        if target is None:
            raise stale()
        targets.append((target["path"], target, source))
    with ExitStack() as locks:
        databases = {}
        verified = []
        names = {}
        for path, target, source in sorted(targets, key=lambda item: item[0]):
            known = set(historical_names.get((source["project_id"], source["data_generation"]), ()))
            try:
                if path not in databases:
                    databases[path] = locks.enter_context(source_database(target, write_guard=True))
                db, file_id, restore_version = databases[path]
                if not project_evidence(db, source):
                    raise stale()
                if not source.get("retained"):
                    current = read_state(project_memory_path(target, home=home))["current"]
                    if current is None or current["version"] != source["version"]:
                        raise stale()
                    current_name = metadata(db)["name"]
                    if source.get("name", current_name) != current_name:
                        raise stale()
                    known.add(current_name)
                verified.append((target, file_id, restore_version))
            except UNAVAILABLE as exc:
                if not source.get("retained") or source_verdict(source, projects) != "unavailable":
                    raise stale() from exc
            names[source["project_id"]] = sorted(known)
        adopted = [{**source, "project_names": names[source["project_id"]]} for source in plan["sources"]]
        validate_global_details(memory, adopted)
        frame = {"compared": plan["compared"], "sources": adopted}
        with publication_guard(run, home=home):
            for target, file_id, restore_version in verified:
                require_database_target(project_db(target["path"]), target, file_id, restore_version)
            return save_frame(storage, state, frame, memory)


def publish_memory(plan, draft, *, run, home=None):
    """Publish project or global memory using the same locked write boundary."""
    scope = plan["scope"]
    if scope not in ("project", "global"):
        raise WorklogError("invalid_memory_draft", "Unknown memory draft scope.")
    restore = scope == "project" and plan["mode"] == "restore"
    validated = None if restore else validated_draft(scope, draft)
    if scope == "global":
        plan = choose_global_sources(plan, draft)
    with business_write(home), locked_registry(home):
        frame = (publish_project(plan, draft, validated, run, home) if scope == "project"
                 else publish_global(plan, validated[0], run, home))
    return {"status": "published", **frame}
