"""Read project-level location hints or original evidence inside a selected project."""
from pathlib import Path
import sqlite3

from worklog_context import record_get
from worklog_followup import bound_project, config_transaction, status_in_config
from worklog_memory import read_global_memory, read_project_memory
from worklog_projects import registered_projects, registry_path
from worklog_store import (
    WorklogError, context_supported, effective_blockers_sql, effective_todos_sql, entry_get, integer, json_text,
    origin, require_fields, require_project_id, string_field, task_row,
)
from worklog_summaries import records_sql, task_summary, tasks_sql


def binding_hints(projects):
    by_project = {item["project_id"]: [] for item in projects}
    roots = {(item["project_id"], item["path"]) for item in projects}
    try:
        with config_transaction() as config:
            current, _ = status_in_config(config, ".")
            if config is not None:
                for binding in config.execute("SELECT * FROM directory_bindings ORDER BY work_dir"):
                    key = binding["project_id"]
                    if (key, binding["project_path"]) not in roots:
                        continue
                    try:
                        bound_project(binding["work_dir"], binding)
                    except (OSError, sqlite3.Error, WorklogError):
                        continue
                    by_project[key].append(binding["work_dir"])
    except (OSError, sqlite3.Error, WorklogError):
        # Registry hints remain available when local bindings cannot be verified.
        return None, {key: [] for key in by_project}
    return current["project_id"] if current is not None else None, by_project


def public_memory(read, *args, **kwargs):
    try:
        result = read(*args, **kwargs)
    except (KeyError, OSError, TypeError, ValueError, sqlite3.Error, WorklogError):
        return {"status": "unreadable", "body_md": None, "updated_at": None}
    return {"status": result["status"],
            "body_md": result["memory"] if result["status"] == "available" else None,
            "updated_at": result["updated_at"]}


def locate_projects(request):
    require_fields(request, (), ("query",))
    term = string_field(request, "query").strip().casefold() if "query" in request else None
    projects = [item for item in registered_projects(registry_path()) if item["status"] == "available"]
    current, directories = binding_hints(projects)
    matches = {item["project_id"]: item for item in projects if term is None or any(
        term in value.casefold() for value in (item["name"], item["project_id"], Path(item["path"]).name)
    )}
    options = matches or {item["project_id"]: item for item in projects}
    status = "found" if len(matches) == 1 else "clarify" if options else "not_found"
    return {
        "status": status, "current_project_id": current,
        "projects": [{"project_id": item["project_id"], "name": item["name"],
                      "work_dirs": directories[item["project_id"]]} for item in options.values()],
        "overview": public_memory(read_global_memory),
    }


def relevant_records(db, topic, task_id, limit, *, project_topic):
    where = ["r.status <> 'SUPERSEDED'"]
    params = []
    structured = context_supported(db)
    if structured:
        where.append(f"""(
            r.scope <> 'TASK' OR r.status <> 'OPEN' OR r.kind NOT IN ('TODO', 'BLOCKER')
            OR r.id IN (
                SELECT record_id FROM ({effective_blockers_sql(db)})
                UNION ALL SELECT record_id FROM ({effective_todos_sql(db)})
            )
        )""")
    if task_id is not None:
        where.append("(r.task_id = ? OR r.related_task_id = ? OR (r.scope = 'PROJECT' AND r.related_task_id IS NULL))")
        params.extend((task_id, task_id))
    if topic is not None:
        body = ["(SELECT body_md FROM entries e WHERE r.command = 'entry-get' AND e.entry_id = r.id)"]
        if structured:
            body.append("(SELECT body_md FROM context_records c WHERE r.command = 'record-get' AND c.record_id = r.id)")
        match = "memory_topic_match(r.summary, t.title, COALESCE(" + ", ".join([*body, "''"]) + "))"
        where.append(f"(r.scope = 'PROJECT' OR {match})" if project_topic else match)
    query = f"""
        SELECT r.id, r.command, r.scope, COALESCE(r.task_id, r.related_task_id) AS task_id
        FROM ({records_sql(db)}) r
        LEFT JOIN tasks t ON t.task_id = COALESCE(r.task_id, r.related_task_id)
        WHERE {" AND ".join(where)} AND r.scope = ?
        ORDER BY r.recorded_at DESC, r.position DESC, r.id ASC
        LIMIT ?
    """
    return {scope: list(db.execute(query, (*params, scope, limit + 1))) for scope in ("PROJECT", "TASK")}


def query_context(db, project, project_root, request):
    require_fields(request, (), ("project_id", "task", "topic", "limit"))
    if "project_id" in request:
        require_project_id(project, string_field(request, "project_id"))
    task_id = (task_row(db, string_field(request, "task"), allow_number=True)["task_id"]
               if "task" in request else None)
    topic = string_field(request, "topic").strip().casefold() if "topic" in request else None
    limit = integer(request.get("limit", 10), "limit", 1, 50)
    if topic is not None:
        db.create_function("memory_topic_match", -1,
                           lambda *values: any(topic in value.casefold() for value in values if value is not None))
    project_topic = topic is not None and topic in project["name"].casefold()
    records = relevant_records(db, topic, task_id, limit, project_topic=project_topic)
    originals = {}
    for scope, rows in records.items():
        originals[scope] = [
            record_get(db, row["id"], project_root) if row["command"] == "record-get" else {
                **entry_get(db, row["id"]), "status": "RECORDED", "scope": "TASK",
                "source": origin("entry-get", row["id"]),
            }
            for row in rows[:limit]
        ]
    if task_id is not None:
        task_filter, params = "id = ?", [task_id]
    else:
        related = {row["task_id"] for rows in records.values() for row in rows[:limit] if row["task_id"] is not None}
        task_filter, params = "id IN (SELECT value FROM json_each(?))", [json_text(sorted(related))]
        if topic is not None:
            task_filter += " OR memory_topic_match(title)"
    tasks = [task_summary(row) for row in db.execute(
        f"SELECT * FROM ({tasks_sql(db)}) WHERE {task_filter} ORDER BY updated_at DESC, id ASC LIMIT ?",
        (*params, limit),
    )]
    return {
        "project": {key: project[key] for key in ("project_id", "data_generation", "name")},
        "memory": public_memory(read_project_memory, {**project, "path": str(project_root)}, db=db),
        "tasks": tasks, "project_records": originals["PROJECT"], "task_records": originals["TASK"],
        "more_records": any(len(rows) > limit for rows in records.values()),
    }
