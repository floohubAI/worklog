"""共享面板的任务操作，使用现有 workLog 本地写入规则。"""

from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from worklog_context import find_record, record
from worklog_followup import require_database_file
from worklog_update_guard import business_write, require_business_writes_enabled
from worklog_store import (
    OPEN_TASK_STATES, SCHEMA_VERSION, TAG_COMMANDS, TASK_TRANSITIONS, TASK_VISIBILITY_WRITES, WorklogError, connect,
    effective_blockers, effective_todos, entry_refs, integer, metadata, project_db,
    require_fields, require_project, require_task_state, schema_version, string_field, task_position, task_row,
    append_change, business_operation_id, change_view, create_task, json_text, timestamp, write_request,
)


ACTION_FIELDS = {
    "task-create": ("title",),
    "task-set-priority": ("priority",),
    **{command: ("tags",) for command in TAG_COMMANDS},
    **{command: () for command in TASK_TRANSITIONS},
    "task-cancel": ("reason",),
    "task-reopen": ("reason",),
    **{command: () for command in TASK_VISIBILITY_WRITES},
    "task-complete": ("completed_scope", "evidence"),
    "blocker-set": ("blocked_work", "unblock_condition"),
    "blocker-resolve": ("blocker_id", "outcome_md"),
}
BLOCKER_COMMANDS = {"blocker-set", "blocker-resolve"}
COMMON_FIELDS = ("operation_id", "project_id", "data_generation")
TASK_FIELDS = ("task_id", "expected_revision")
MESSAGES = {
    "invalid_input": "请补齐必填项并核对输入后重试。",
    "invalid_evidence": "所选完成依据已失效或不属于这项任务。请刷新后重新选择。",
    "task_blocked": "存在未解除的任务级阻塞。请处理阻塞后再确认完成。",
    "todo_disposition_required": "请刷新任务，并为每条当前开放的待办填写处置说明。",
    "revision_conflict": "任务已变化。请刷新列表后重新确认本次操作。",
    "record_conflict": "这条阻塞已变化。请刷新列表后重新选择。",
    "record_not_found": "这条阻塞已不可用。请刷新列表后重新选择。",
    "task_state_conflict": "任务当前状态不支持此操作。请刷新列表。",
    "task_not_found": "任务已不可用。请刷新列表。",
    "operation_conflict": "这次操作编号已用于其他请求。请刷新列表后重试。",
    "project_mismatch": "项目身份已变化。请核对项目登记并刷新列表。",
    "generation_mismatch": "项目数据已更换。请刷新列表后重试。",
    "upgrade_required": "当前数据库版本不受支持。请先备份，并使用 workLog CLI 升级。",
    "invalid_project_path": "项目目录或数据库已不可用。请检查目录并刷新列表。",
    "database_busy": "项目数据库正忙。可以重试本次操作。",
    "stale_view": "项目或视图已变化。请重新打开面板后确认本次操作。",
    "project_file_changed": "项目数据库已变化。请刷新面板后重新确认本次操作。",
    "outcome_unknown": "没有查到此次创建的结果。请核对任务列表，暂勿重复创建。",
    "receipt_unavailable": "此次创建的原结果无法核实。请核对任务列表，暂勿重复创建。",
    "storage_error": "无法写入 workLog 数据库。请检查文件权限和项目目录。",
}


def action_unavailable(error):
    if isinstance(error, WorklogError):
        code = error.code
    elif isinstance(error, sqlite3.Error):
        locked = str(error).startswith(("database is locked", "database table is locked", "database schema is locked"))
        code = "database_busy" if locked else "storage_error"
    elif isinstance(error, OSError):
        code = "storage_error"
    else:
        code = "invalid_input"
    return {
        "state": "unavailable",
        "code": code,
        "message": MESSAGES.get(code, "无法操作这项任务。请检查项目并刷新列表。"),
        "retryable": code in {"database_busy", "outcome_unknown"},
    }


def require_revision(task, expected_revision):
    if task["revision"] != integer(expected_revision, "expected_revision", 1):
        raise WorklogError("revision_conflict", "Task changed since it was read.")


def completion_options(db, task, expected_revision):
    require_revision(task, expected_revision)
    require_task_state(task, OPEN_TASK_STATES)
    task_id = task["task_id"]
    evidence = [{
        "label": "交接" if entry["kind"] == "HANDOFF" else "进展",
        "summary": entry["summary"], "at": entry["recorded_at"], "client": entry["client"],
        "ref": {"type": "ENTRY", "target_entry_id": entry["entry_id"]},
    } for entry in reversed(entry_refs(db, task_id))]
    # Match worklog_store.completion_sources, including project-level progress
    # explicitly associated with the task. The write revalidates the choice.
    progress = db.execute(
        "SELECT record_id, summary, recorded_at, client FROM context_index"
        " WHERE kind = 'PROGRESS' AND status = 'CURRENT'"
        " AND COALESCE(task_id, related_task_id) = ? ORDER BY position DESC",
        (task_id,),
    )
    evidence.extend({
        "label": "进展", "summary": row["summary"], "at": row["recorded_at"], "client": row["client"],
        "ref": {"type": "RECORD", "target_record_id": row["record_id"]},
    } for row in progress)
    return {
        "state": "ready",
        "completedScope": task["title"],
        "revision": task["revision"],
        "evidence": sorted(evidence, key=lambda item: item["at"], reverse=True),
        "todos": [{"id": row["record_id"], "summary": row["summary"]} for row in effective_todos(db, task_id)],
        "blockers": [{"id": row["record_id"], "summary": row["summary"]} for row in effective_blockers(db, task_id)],
    }


def blocker_options(db, task, expected_revision):
    require_revision(task, expected_revision)
    require_task_state(task, OPEN_TASK_STATES)
    task_id = task["task_id"]
    blockers = []
    for row in effective_blockers(db, task_id):
        details = json.loads(row["details_json"])
        blockers.append({
            "id": row["record_id"], "summary": row["summary"], "at": row["recorded_at"], "client": row["client"],
            "blockedWork": details["blocked_work"], "unblockCondition": details["unblock_condition"],
        })
    return {
        "state": "ready",
        "contextPosition": task_position(db, task_id),
        "blockers": blockers,
    }


def blocker_item(db, command, payload):
    if command == "blocker-set":
        work = string_field(payload, "blocked_work")
        condition = string_field(payload, "unblock_condition")
        return {
            "kind": "BLOCKER", "summary": work, "body_md": f"{work}\n\n解除条件：{condition}",
            "details": {"status": "OPEN", "blocked_work": work, "unblock_condition": condition},
        }
    original = find_record(db, string_field(payload, "blocker_id"))
    if (original["task_id"], original["scope"], original["kind"]) != (payload["task_id"], "TASK", "BLOCKER"):
        raise WorklogError("record_not_found", "Blocker does not belong to this task.")
    reason = string_field(payload, "outcome_md")
    details = json.loads(original["details_json"])
    return {
        "kind": "BLOCKER", "summary": f"已解除：{original['summary']}", "body_md": reason,
        "details": {
            "status": "RESOLVED", "blocked_work": details["blocked_work"],
            "unblock_condition": details["unblock_condition"], "outcome_md": reason,
        },
        "replaces_id": original["record_id"],
        "refs": [{"type": "USER_CONFIRMATION", "note": reason}],
    }


def mutate_blocker(db, project, task, command, payload, source):
    operation_id = string_field(payload, "operation_id")
    if not db.execute("SELECT 1 FROM context_operations WHERE operation_id = ?", (operation_id,)).fetchone():
        if task["archived"]:
            raise WorklogError("task_not_found", "Task is archived.")
        require_task_state(task, OPEN_TASK_STATES)
        if command == "blocker-resolve" and not any(
            row["record_id"] == payload["blocker_id"] for row in effective_blockers(db, task["task_id"])
        ):
            raise WorklogError("record_conflict", "Select a currently active blocker.")
    fields = COMMON_FIELDS + TASK_FIELDS + ("expected_context_position",)
    request = {key: payload[key] for key in fields}
    result = record(db, project, {
        **request, "scope": "TASK", "client": source[0], "session_id": source[1],
        "records": [blocker_item(db, command, payload)],
    })
    return {"state": "ready", "operationId": operation_id, "records": result["records"]}


def prepare_request(command, request):
    if not isinstance(command, str) or command not in ACTION_FIELDS or not isinstance(request, dict):
        raise WorklogError("invalid_input", "Invalid GUI task operation.")
    required = COMMON_FIELDS + ACTION_FIELDS[command]
    if command != "task-create":
        required += TASK_FIELDS
    optional = {"task-complete": ("todo_dispositions",), "task-create": ("tags",)}.get(command, ())
    if command in BLOCKER_COMMANDS:
        required += ("expected_context_position",)
    require_fields(request, required, optional)
    payload = dict(request)
    if command == "task-create":
        payload["title"] = string_field(payload, "title").strip()
    if command == "task-reopen":
        payload["evidence"] = [{"type": "USER_CONFIRMATION", "note": string_field(payload, "reason")}]
    return payload


def panel_create_result(db, operation_id, digest, title):
    row = db.execute("SELECT * FROM changes WHERE operation_id = ?", (operation_id,)).fetchone()
    if row is None:
        if db.execute("SELECT 1 FROM context_operations WHERE operation_id = ?", (operation_id,)).fetchone():
            raise WorklogError("operation_conflict", "Operation ID belongs to a context request.")
        return None
    if row["request_hash"] != digest:
        raise WorklogError("operation_conflict", "Operation ID belongs to another panel request.")
    try:
        result = change_view(row)
        saved = result["task"]
        actual = task_row(db, saved["task_id"])
        published = json.loads(row["task_v2_json"])
        if (result["kind"] != "task-create" or result["entry"] is not None or saved["status"] != "TODO"
                or saved["revision"] != 1 or saved["title"] != title
                or saved["number"] != actual["number"]
                or any(published[key] != saved[key] for key in ("task_id", "number", "title", "status", "revision"))):
            raise ValueError("Invalid task-create receipt.")
        return result
    except (KeyError, TypeError, ValueError, WorklogError):
        raise WorklogError("receipt_unavailable", "The original panel result could not be verified.") from None


def create_from_view(db, payload, view_id, *, lookup=False):
    operation_id = business_operation_id(payload)
    digest = sha256(json_text(["panel-task-create", view_id, payload]).encode("utf-8")).hexdigest()
    prior = panel_create_result(db, operation_id, digest, payload["title"])
    if prior is not None:
        return prior
    if lookup:
        raise WorklogError("outcome_unknown", "No verified receipt for the original panel request.")
    at = timestamp()
    task_id, _ = create_task(db, payload, at)
    return append_change(db, "task-create", operation_id, digest, at, task_id, include_tags="tags" in payload)


def mutate_task(root, expected_project, command, request, *, source=None, guard=None, view_id=None, lookup=False):
    """Write to a management directory already resolved by the calling panel."""
    try:
        payload = prepare_request(command, request)
        root = Path(root)
        database = project_db(root)
        if database.parent.parent != root or not database.is_file() or database.resolve() != database:
            raise WorklogError("invalid_project_path", "The selected database path is unavailable.")
        if lookup and (guard is None or command != "task-create"):
            raise WorklogError("stale_view", "The original panel view is required for lookup.")
        if not lookup:
            require_business_writes_enabled()
        with ExitStack() as update_guard, closing(connect(database, "ro" if lookup else "rw")) as db, db:
            db.execute("BEGIN" if lookup else "BEGIN IMMEDIATE")
            if not lookup:
                update_guard.enter_context(business_write())
            if schema_version(db) != SCHEMA_VERSION:
                raise WorklogError("upgrade_required", f"The GUI requires schema {SCHEMA_VERSION}. Back up and upgrade the project.")
            project = metadata(db)
            require_project(project, *expected_project)
            require_project(project, string_field(payload, "project_id"), string_field(payload, "data_generation"))
            file_id = guard(database, project) if guard is not None else None
            operation_id = string_field(payload, "operation_id")
            if command == "task-create" and guard is not None:
                result = create_from_view(db, payload, view_id, lookup=lookup)
            elif command in BLOCKER_COMMANDS:
                if source is None:
                    raise WorklogError("invalid_input", "Missing workLog panel source.")
                task = task_row(db, string_field(payload, "task_id"))
                result = mutate_blocker(db, project, task, command, payload, source)
            else:
                if command != "task-create":
                    # The GUI sends the internal ID. A display number cannot be used as a write target.
                    task = task_row(db, string_field(payload, "task_id"))
                    if task["archived"] and command not in (*TAG_COMMANDS, "task-set-priority", "task-unarchive", "task-reopen") and not db.execute(
                        "SELECT 1 FROM changes WHERE operation_id = ?", (operation_id,),
                    ).fetchone():
                        raise WorklogError("task_not_found", "Task is archived.")
                result = write_request(db, project, command, payload)
            if file_id is not None:
                require_database_file(database, file_id)
        if command in BLOCKER_COMMANDS:
            return result
        task = result["task"]
        return {
            "state": "ready",
            "operationId": operation_id,
            "task": {"id": task["task_id"], **{key: task[key] for key in ("number", "status", "revision")},
                     **({"tags": task["tags"]} if "tags" in task else {})},
        }
    except (WorklogError, sqlite3.Error, OSError, ValueError) as error:
        return action_unavailable(error)
