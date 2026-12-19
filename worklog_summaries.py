"""SQL projections and read-only pagination for saved summaries."""

import base64
import binascii
import json
from datetime import datetime, timezone

from worklog_store import (
    BLOCKED_DISPLAY_BASE_STATES, CONTEXT_VERSION, KINDS, OPEN_TASK_STATES, PROTOCOL_V2_SCHEMA_VERSION,
    TERMINAL_TASK_STATES, WorklogError, context_supported, effective_blockers_sql, integer,
    entry_get, json_text, origin, schema_version, tag_names, task_row, watermark,
)

TASK_STATES = (*OPEN_TASK_STATES, *TERMINAL_TASK_STATES)
DISPLAY_STATES = (*TASK_STATES, "BLOCKED")
RECORD_STATES = ("OPEN", "RESOLVED", "CANCELLED", "CURRENT", "SUPERSEDED", "RECORDED")
WORK_UPDATES = "kind IN ('PROGRESS', 'HANDOFF') AND status IN ('CURRENT', 'RECORDED')"
LATEST_WORK_ORDER = """recorded_at DESC,
    CASE WHEN kind = 'HANDOFF' THEN 0 WHEN command = 'record-get' THEN 1 ELSE 2 END,
    position DESC
"""


def records_sql(db):
    legacy = """
        SELECT entry_id AS id, kind, 'RECORDED' AS status, 'TASK' AS scope, task_id,
               NULL AS related_task_id, summary, recorded_at, 'entry-get' AS command, position
        FROM entries
    """
    if not context_supported(db):
        return legacy
    return legacy + """
        UNION ALL
        SELECT record_id, kind, status, scope, task_id, related_task_id, summary, recorded_at, 'record-get', position
        FROM context_index
    """


def tasks_sql(db):
    if context_supported(db):
        blocked = f"""
            EXISTS(SELECT 1 FROM ({effective_blockers_sql(db)}) b WHERE b.task_id = t.task_id)
        """
        updated = """
            MAX(t.updated_at, COALESCE((SELECT MAX(recorded_at) FROM context_records r
                                       WHERE r.task_id = t.task_id), t.updated_at))
        """
    else:
        blocked, updated = "0", "t.updated_at"
    version = schema_version(db)
    schema4 = version >= PROTOCOL_V2_SCHEMA_VERSION
    archived = "t.archived" if schema4 else "0"
    priority = "t.priority" if schema4 else "NULL"
    tags = ("""(SELECT json_group_array(name) FROM (
                   SELECT name FROM task_tags WHERE task_id = t.task_id ORDER BY rowid
               ))""" if version >= 5 else "NULL")
    return f"""
        WITH recorded AS ({records_sql(db)})
        SELECT *, CASE WHEN blocked AND status IN {BLOCKED_DISPLAY_BASE_STATES}
                       THEN 'BLOCKED' ELSE status END AS display_status
        FROM (
            SELECT t.task_id AS id, t.number, t.title, t.status, {blocked} AS blocked, {archived} AS archived,
                   {priority} AS priority, {tags} AS tags_json, {updated} AS updated_at, recent.summary, recent.id AS source_id,
                   recent.command
            FROM tasks t
            LEFT JOIN recorded recent ON recent.id = (
                SELECT id FROM recorded WHERE task_id = t.task_id AND {WORK_UPDATES}
                ORDER BY {LATEST_WORK_ORDER} LIMIT 1
            )
        )
    """


def task_summary(row):
    result = dict(row)
    result["task_id"] = result.pop("id")
    result["blocked"] = bool(result["blocked"])
    result["archived"] = bool(result["archived"])
    tags = result.pop("tags_json")
    if tags is not None:
        result["tags"] = json.loads(tags)
    command, key = result.pop("command"), result.pop("source_id")
    result["source"] = origin(command, key) if key is not None else None
    return result


def project_tasks(db):
    return [task_summary(row) for row in db.execute(tasks_sql(db) + " WHERE archived = 0 ORDER BY number")]


def latest_work_update(db, task_id):
    update = db.execute(
        f"SELECT id, command FROM ({records_sql(db)}) WHERE task_id = ? AND {WORK_UPDATES}"
        f" ORDER BY {LATEST_WORK_ORDER} LIMIT 1", (task_id,),
    ).fetchone()
    if update is None:
        return None
    if update["command"] == "entry-get":
        return entry_get(db, update["id"])
    row = db.execute(
        "SELECT summary, recorded_at, client, session_id, details_json FROM context_records WHERE record_id = ?",
        (update["id"],),
    ).fetchone()
    result = dict(row)
    result["next_step"] = json.loads(result.pop("details_json")).get("suggested_next_step")
    return result


def dashboard_category(status, blocked):
    if status == "DONE":
        return "done"
    if status == "CANCELLED":
        return None
    return "blocked" if blocked else "pending"


def overview_counts(db):
    counts = dict.fromkeys(("done", "pending", "blocked"), 0)
    rows = db.execute(tasks_sql(db) + " WHERE archived = 0 OR status = 'DONE'")
    for row in rows:
        category = dashboard_category(row["status"], row["blocked"])
        if category is not None:
            counts[category] += 1
    return counts


def record_summary(row):
    result = dict(row)
    result.pop("position")
    result["source"] = origin(result.pop("command"), result.pop("id"))
    key = "entry_id" if result["source"]["command"] == "entry-get" else "record_id"
    result[key] = result["source"]["id"]
    return result


def cursor_text(key, stamp, at, row_id):
    payload = json_text([key, stamp, at, row_id]).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def cursor_position(cursor, key, stamp):
    try:
        if len(cursor) > 4096:
            raise ValueError
        saved_key, saved_stamp, at, row_id = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if saved_key != key or not isinstance(at, str) or not isinstance(row_id, str):
            raise ValueError
    except (ValueError, TypeError, binascii.Error, RecursionError) as exc:
        raise WorklogError("invalid_input", "Cursor is malformed or belongs to another query.") from exc
    if saved_stamp != stamp:
        raise WorklogError("cursor_stale", "Project changed since the previous page. Start a new query.")
    return at, row_id


def recorded_bound(value, field):
    if value is None:
        return None
    try:
        source = value[:-1] + "+00:00" if value.endswith("Z") else value
        date = datetime.fromisoformat(source)
        if date.tzinfo is None:
            raise ValueError
        return date.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise WorklogError("invalid_input", f"{field} requires an ISO 8601 timestamp with a UTC offset.") from exc


def summaries(db, project, args):
    is_task = args.type == "task"
    recorded_from = recorded_bound(getattr(args, "recorded_from", None), "recorded_from")
    recorded_before = recorded_bound(getattr(args, "recorded_before", None), "recorded_before")
    scope = getattr(args, "scope", None)
    if scope is not None and scope not in ("TASK", "PROJECT"):
        raise WorklogError("invalid_input", "scope must be TASK or PROJECT.")
    if is_task and (recorded_from or recorded_before or scope is not None):
        raise WorklogError("invalid_input", "Record scope and time filters require --type record.")
    if recorded_from and recorded_before and recorded_from > recorded_before:
        raise WorklogError("invalid_input", "recorded_from must not be later than recorded_before.")
    states = TASK_STATES if is_task else RECORD_STATES
    if args.status is not None and args.status not in states:
        raise WorklogError("invalid_input", f"Invalid {args.type} status. Expected one of: {', '.join(states)}.")
    if args.display_status is not None and (not is_task or args.display_status not in DISPLAY_STATES):
        raise WorklogError("invalid_input", "--display-status requires a known display status and --type task.")
    if args.kind is not None and (is_task or args.kind not in (*KINDS, "HANDOFF")):
        raise WorklogError("invalid_input", "--kind requires a known record kind and --type record.")
    if args.view is not None and not is_task:
        raise WorklogError("invalid_input", "--view requires --type task.")
    if args.priority is not None and not is_task:
        raise WorklogError("invalid_input", "--priority requires --type task.")
    tags = sorted(tag_names(args.tag)) if args.tag else []
    if tags and not is_task:
        raise WorklogError("invalid_input", "--tag requires --type task.")
    if tags and schema_version(db) < 5:
        raise WorklogError("upgrade_required", "Back up and upgrade to schema 5 before filtering task tags.")
    limit = integer(args.limit, "limit", 1, 500)
    task_id = task_row(db, args.task, allow_number=True)["task_id"] if args.task is not None else None
    identity = [project["project_id"], project["data_generation"]]
    key = [*identity, args.type, args.status, args.kind, task_id, args.blocked]
    if args.display_status is not None:
        key.append(args.display_status)
    if args.view is not None:
        key.append(args.view)
    if args.priority is not None:
        key.append(args.priority)
    if tags:
        key.append(tags)
    if recorded_from is not None or recorded_before is not None:
        key.append(["recorded_at", recorded_from, recorded_before])
    if scope is not None:
        key.append(["scope", scope])
    latest_position = db.execute("SELECT COALESCE(MAX(position), 0) FROM context_records").fetchone()[0] \
        if context_supported(db) else 0
    stamp = [watermark(db), latest_position]
    time_field = "updated_at" if is_task else "recorded_at"
    conditions, params = [], []
    if is_task:
        conditions.append("archived = ?")
        params.append(args.view == "archived")
    if args.view == "pending":
        conditions.append(f"status IN {OPEN_TASK_STATES}")
    if args.priority is not None:
        conditions.append("priority = ?")
        params.append(args.priority)
    if tags:
        conditions.append("id IN (SELECT task_id FROM task_tags WHERE name IN (SELECT value FROM json_each(?)))")
        params.append(json_text(tags))
    if task_id is not None:
        conditions.append("id = ?" if is_task else "(task_id = ? OR related_task_id = ?)")
        params.extend([task_id] if is_task else [task_id, task_id])
    if args.status is not None:
        conditions.append("status = ?")
        params.append(args.status)
    elif not is_task:
        conditions.append("status <> 'SUPERSEDED'")
    if args.display_status is not None:
        conditions.append("display_status = ?")
        params.append(args.display_status)
    if args.kind is not None:
        conditions.append("kind = ?")
        params.append(args.kind)
    if args.blocked:
        conditions.append("blocked = 1" if is_task else "(kind = 'BLOCKER' AND status = 'OPEN')")
    if scope is not None:
        conditions.append("scope = ?")
        params.append(scope)
    if recorded_from is not None:
        conditions.append("recorded_at >= ?")
        params.append(recorded_from)
    if recorded_before is not None:
        conditions.append("recorded_at < ?")
        params.append(recorded_before)
    if args.cursor is not None:
        at, row_id = cursor_position(args.cursor, key, stamp)
        conditions.append(f"({time_field} < ? OR ({time_field} = ? AND id > ?))")
        params.extend([at, at, row_id])
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    projection = tasks_sql(db) if is_task else records_sql(db)
    rows = db.execute(
        f"SELECT * FROM ({projection}){where} ORDER BY {time_field} DESC, id ASC LIMIT ?",
        (*params, limit + 1),
    ).fetchall()
    page = rows[:limit]
    convert = task_summary if is_task else record_summary
    next_cursor = cursor_text(key, stamp, page[-1][time_field], page[-1]["id"]) if len(rows) > limit else None
    return {"context_version": CONTEXT_VERSION, "type": args.type,
            "items": [convert(row) for row in page], "next_cursor": next_cursor}
