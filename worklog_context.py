"""Versioned project and task context stored alongside the legacy read model."""

import hashlib
from itertools import groupby
import json
from operator import itemgetter
import os
from pathlib import PurePosixPath
import re
import stat
import subprocess
from time import perf_counter

from worklog_store import (
    CONTEXT_SCHEMA_VERSION, CONTEXT_VERSION, CURRENT_TASK_ACTIONS_SQL, KINDS, OPEN_TASK_STATES, PROTOCOL_V2_SCHEMA_VERSION,
    SCHEMA_VERSION, TASK_ACTIONS, WorklogError, append_change, available_reopen_candidates, business_operation_id, candidate_tasks,
    context_supported, effective_blockers, effective_todos, entry_get, entry_refs, integer, json_text, latest_entry,
    origin, require_fields, require_project,
    require_task_state, run_history, schema_version, string_field, task_display_status,
    task_lifecycle_history, task_position, task_row, task_tags, task_v2_view, task_view, timestamp, uid, unique_keys,
)
from worklog_summaries import latest_work_update, project_tasks

ACTIONS = ("QUESTION", "TODO", "BLOCKER")
ACTION_STATES = ("OPEN", "RESOLVED", "CANCELLED")
DETAILS = {
    "GOAL": ((), ("completion_criteria",)),
    "CONSTRAINT": ((), ()),
    "DECISION": ((), ()),
    "DOCUMENT": (("path", "purpose"), ("locator",)),
    "PROGRESS": (("processed_scope", "impacts"), ("suggested_next_step",)),
    "QUESTION": (("status",), ("outcome_md",)),
    "TODO": (("status",), ("outcome_md", "outcome_kind")),
    "BLOCKER": (("status", "blocked_work", "unblock_condition"), ("outcome_md",)),
}
GOAL_LISTS = ("scope", "exclusions", "deliverables", "completion_criteria")
GOAL_LABELS = {
    "objective": "目标",
    "background": "背景",
    "scope": "工作范围",
    "exclusions": "范围限制",
    "deliverables": "交付物",
    "completion_criteria": "完成条件",
}
REFERENCE_FIELDS = {
    "FILE": (("path",), ("locator",)),
    "RECORD": ((), ("target_record_id", "batch_index")),
    "ENTRY": (("target_entry_id",), ()),
    "COMMIT": (("commit_hash",), ()),
    "USER_CONFIRMATION": (("note",), ()),
}


def invalid(message, *, path=None):
    details = {} if path is None else {"path": path}
    raise WorklogError("invalid_input", message, **details)


def choice(obj, key, values, *, path=None):
    if key not in obj:
        invalid(f"{key} is required.", path=path)
    value = string_field(obj, key, path=path)
    if value not in values:
        invalid(f"{key} must be one of: {', '.join(values)}.", path=path)
    return value


def object_value(value, label, *, path=None):
    if not isinstance(value, dict):
        invalid(f"{label} must be an object.", path=path)
    return value


def array_value(value, label, *, path=None):
    if not isinstance(value, list):
        invalid(f"{label} must be an array.", path=path)
    return value


def goal_definition(raw):
    goal = object_value(raw, "goal")
    require_fields(goal, ("objective",), ("version", "background", *GOAL_LISTS))
    if "version" in goal and (type(goal["version"]) is not int or goal["version"] != 1):
        raise WorklogError("invalid_input", "Task GOAL format version must be 1.")
    result = {"version": 1, "objective": string_field(goal, "objective").strip()}
    if "background" in goal:
        result["background"] = string_field(goal, "background").strip()
    for field in GOAL_LISTS:
        if field in goal:
            items = goal[field]
            if not isinstance(items, list) or any(not isinstance(text, str) or not text.strip() for text in items):
                raise WorklogError("invalid_input", f"{field} must be a list of non-empty text.")
            result[field] = [text.strip() for text in items]
    return result


def goal_markdown(goal, *, paragraph_labels=False):
    separator = "\n\n" if paragraph_labels else "\n"
    parts = []
    for field, label in GOAL_LABELS.items():
        if field in goal:
            value = goal[field]
            if isinstance(value, list):
                value = "\n".join(f"- {item}" for item in value) if value else "明确无此项"
            parts.append(f"**{label}**{separator}{value}")
    return "\n\n".join(parts)


def relative_path(obj, field, *, path=None):
    value = string_field(obj, field, path=path)
    relative = PurePosixPath(value)
    if relative == PurePosixPath(".") or relative.is_absolute() or ".." in relative.parts or "\\" in value or "\x00" in value:
        invalid(f"{field} must be a relative project path without '..'.", path=path)
    return value


def details_for(item, kind, *, path=None):
    details = object_value(item["details"], "details", path=path)
    required, optional = DETAILS[kind]
    require_fields(details, required, optional, path=path)
    for key in details:
        if key not in ("processed_scope", "impacts", "completion_criteria"):
            string_field(details, key)
    for key in ("processed_scope", "completion_criteria"):
        if key in details:
            for text in array_value(details[key], key):
                if not isinstance(text, str) or not text.strip():
                    invalid(f"{key} must contain non-empty strings.")
    if kind == "DOCUMENT":
        relative_path(details, "path")
    if kind == "PROGRESS":
        impacts_path = f"{path}.impacts" if path is not None else None
        for index, raw in enumerate(array_value(details["impacts"], "impacts", path=impacts_path)):
            impact_path = f"{impacts_path}[{index}]" if impacts_path is not None else None
            impact = object_value(raw, "impact", path=impact_path)
            require_fields(impact, ("target_type", "target", "effect"), ("note",), path=impact_path)
            type_path = f"{impact_path}.target_type" if impact_path is not None else None
            if choice(impact, "target_type", ("FILE", "SCOPE"), path=type_path) == "FILE":
                target_path = f"{impact_path}.target" if impact_path is not None else None
                relative_path(impact, "target", path=target_path)
            for key in impact:
                field_path = f"{impact_path}.{key}" if impact_path is not None else None
                string_field(impact, key, path=field_path)
    if kind in ACTIONS:
        status = choice(details, "status", ACTION_STATES)
        if ("outcome_md" in details) != (status != "OPEN"):
            invalid("Closed records require outcome_md. OPEN records omit it.")
        if "outcome_kind" in details and (status != "RESOLVED" or details["outcome_kind"] != "DISPOSED"):
            invalid("outcome_kind can be DISPOSED only on a closed TODO with status RESOLVED.")
    return details


def file_evidence_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_evidence(root, relative):
    relative_path({"path": relative}, "path")
    try:
        actual = (root / relative).resolve(strict=True)
        if not actual.is_relative_to(root):
            invalid("File evidence must remain within the project directory.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(actual, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("File evidence requires a regular file.")
            version = file_evidence_version(info)
            digest = hashlib.sha256(json_text([str(actual), version]).encode())
            for data in iter(lambda: stream.read(65536), b""):
                digest.update(data)
            if version != file_evidence_version(os.fstat(stream.fileno())):
                raise ValueError("The referenced file changed while it was read.")
        return digest.hexdigest(), (actual, version)
    except (OSError, RuntimeError, ValueError) as problem:
        raise WorklogError("invalid_evidence", "Cannot read the referenced project file.", path=relative) from problem


def require_file_evidence_versions(root, versions):
    for relative, (original, version) in versions.items():
        try:
            current = (root / relative).resolve(strict=True)
            if current == original and file_evidence_version(current.lstat()) == version:
                continue
        except OSError:
            pass
        raise WorklogError("record_conflict", "The evidence file changed. Read it again before saving.", path=relative)


def check_external_record_evidence(root, work_dir, record, versions):
    for ref in record["refs"]:
        if not isinstance(ref, dict):
            invalid("A reference must be an object or a prior local record name.")
        if ref.get("type") == "FILE":
            require_fields(ref, ("type", "path", "file_version"), ("locator",))
            path = relative_path(ref, "path")
            digest, version = file_evidence(root, path)
            if ref.pop("file_version", None) != digest:
                raise WorklogError("record_conflict", "Read the referenced file version before writing.", path=path)
            versions[path] = version
        elif ref.get("type") == "COMMIT":
            require_fields(ref, ("type", "commit_hash"))
            commit = string_field(ref, "commit_hash")
            if not re.fullmatch(r"(?:[0-9a-fA-F]{7,40}|[0-9a-fA-F]{64})", commit):
                invalid("commit_hash must be a hexadecimal Git object ID.")
            try:
                result = subprocess.run(["git", "-C", work_dir, "cat-file", "-t", commit], check=True,
                                        capture_output=True, timeout=5, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
                if result.stdout.strip() != b"commit":
                    raise ValueError("The Git object is not a commit.")
            except (OSError, ValueError, subprocess.SubprocessError) as problem:
                raise WorklogError("invalid_evidence", "Cannot read the referenced commit in the bound directory.",
                                   commit_hash=commit) from problem


def find_record(db, record_id):
    row = db.execute("SELECT * FROM context_index WHERE record_id = ?", (record_id,)).fetchone()
    if row is None:
        raise WorklogError("record_not_found", "Context record does not exist.", record_id=record_id)
    return row


def references_for(db, raw_refs, saved):
    refs = []
    for raw in array_value(raw_refs, "refs"):
        ref = object_value(raw, "reference").copy()
        kind = choice(ref, "type", REFERENCE_FIELDS)
        required, optional = REFERENCE_FIELDS[kind]
        require_fields(ref, ("type", *required), optional)
        for key in ref.keys() - {"batch_index"}:
            string_field(ref, key)
        if kind == "FILE":
            relative_path(ref, "path")
        elif kind == "RECORD":
            if ("batch_index" in ref) == ("target_record_id" in ref):
                invalid("RECORD references require exactly one of target_record_id or batch_index.")
            if "batch_index" in ref:
                index = integer(ref.pop("batch_index"), "batch_index", 0, len(saved) - 1)
                ref["target_record_id"] = saved[index]["record_id"]
            else:
                find_record(db, string_field(ref, "target_record_id"))
        elif kind == "ENTRY":
            if db.execute("SELECT 1 FROM entries WHERE entry_id = ?", (ref["target_entry_id"],)).fetchone() is None:
                raise WorklogError("entry_not_found", "Referenced work entry does not exist.",
                                   entry_id=ref["target_entry_id"])
        elif kind == "COMMIT" and not re.fullmatch(r"(?:[0-9a-fA-F]{7,40}|[0-9a-fA-F]{64})", ref["commit_hash"]):
            invalid("commit_hash must be a hexadecimal Git object ID.")
        refs.append(ref)
    return refs


def check_replacement(db, scope, task_id, kind, details, replaces):
    if replaces is not None:
        older = find_record(db, replaces)
        if (older["scope"], older["task_id"], older["kind"]) != (scope, task_id, kind):
            invalid("Replacement must keep the original scope, owning task and kind.")
        if older["superseded_by"] is not None:
            raise WorklogError("record_conflict", "Record already has a replacement.",
                               superseded_by=older["superseded_by"])
        if kind in ACTIONS and older["status"] != "OPEN" and details["status"] != older["status"]:
            raise WorklogError("record_conflict", "A closed item can only be corrected in its current state.")
        if task_id and kind in TASK_ACTIONS and older["status"] == "OPEN" and db.execute(
            f"SELECT 1 FROM ({CURRENT_TASK_ACTIONS_SQL}) WHERE record_id = ?", (replaces,),
        ).fetchone() is None:
            raise WorklogError("record_conflict", "Carry forward a historical item before changing it.",
                               record_id=replaces)
    elif kind in ACTIONS and details["status"] != "OPEN":
        invalid("New items start OPEN. Close an existing item by replacing it.")
    elif kind == "GOAL" and db.execute(
        "SELECT 1 FROM context_index WHERE scope = ? AND task_id IS ?"
        " AND kind = 'GOAL' AND superseded_by IS NULL", (scope, task_id)
    ).fetchone():
        raise WorklogError("record_conflict", "Replace the current goal explicitly.")


def source_for(db, scope, request, *, automatic=False):
    client = string_field(request, "client") if "client" in request else None
    session = string_field(request, "session_id") if "session_id" in request else None
    if (client is None) != (session is None):
        invalid("Provide client and session_id together.")
    if scope == "PROJECT":
        return None, (client, session, None)
    task = task_row(db, string_field(request, "task_id"), allow_number=not automatic)
    if automatic:
        require_task_state(task, OPEN_TASK_STATES)
    task_id = task["task_id"]
    expected_revision = integer(request["expected_revision"], "expected_revision", 1)
    expected_position = integer(request["expected_context_position"], "expected_context_position", 0)
    position = task_position(db, task_id)
    if task["revision"] != expected_revision or position != expected_position:
        raise WorklogError("revision_conflict", "Task or task context changed since it was read.",
                           current_revision=task["revision"], current_context_position=position)
    return task, (client, session, None)


def carry_forward_ref(db, task, kind, details, item):
    require_task_state(task, OPEN_TASK_STATES)
    original_id = string_field(item, "carry_forward_id")
    if kind not in TASK_ACTIONS or details["status"] != "OPEN" or "replaces_id" in item:
        invalid("Carry forward a task TODO or BLOCKER as a new open item.")
    original = find_record(db, original_id)
    if (original["task_id"], original["kind"], original["status"]) != (task["task_id"], kind, "OPEN"):
        invalid("Carry forward an open historical item of the same task and kind.")
    if not any(candidate["record_id"] == original_id for candidate in
               available_reopen_candidates(db, task["task_id"])):
        raise WorklogError("record_conflict", "Item is unavailable for carry-forward after this reopen.",
                           record_id=original_id)
    return {"type": "RECORD", "target_record_id": original_id, "relation": "CARRY_FORWARD"}


def add_record(db, scope, task, source, raw, saved, at, *, automatic=False, structured_goal=False,
               convert_legacy=False, record_path=None):
    task_id = task["task_id"] if task is not None else None
    item = object_value(raw, "record")
    optional = ("refs", "replaces_id", "related_task_id") if scope == "PROJECT" else (
        "refs", "replaces_id", "carry_forward_id",
    )
    kind = choice(item, "kind", ("PROGRESS", *TASK_ACTIONS) if automatic else KINDS)
    task_goal = scope == "TASK" and kind == "GOAL"
    planned = None
    replaces = string_field(item, "replaces_id") if "replaces_id" in item else None
    if structured_goal and task_goal:
        require_fields(item, ("kind", "details"), ("refs", "replaces_id", "summary", "body_md"))
        planned = plan_task_definition(db, task_id, item["details"], replaces_id=replaces,
                                       convert_legacy=convert_legacy)
        if planned is None:
            return None
        summary, body, details = planned["summary"], planned["body_md"], planned["details"]
    else:
        require_fields(item, ("kind", "summary", "body_md", "details"), optional)
        summary, body = (string_field(item, key) for key in ("summary", "body_md"))
        details_path = f"{record_path}.details" if record_path is not None else None
        details = details_for(item, kind, path=details_path)
        if task_goal:
            require_editable_task_definition(task)
            current = current_task_goal(db, task_id)
            if current is not None and "version" in current["details"]:
                raise WorklogError("confirmation_required", "Use the definition editor to replace a structured task GOAL.")
    if task is None and "outcome_kind" in details:
        invalid("outcome_kind is available only for task TODOs.")
    if task is not None and kind in TASK_ACTIONS:
        allowed_states = OPEN_TASK_STATES if kind == "TODO" and details["status"] == "OPEN" else (
            *OPEN_TASK_STATES, "DONE",
        )
        require_task_state(task, allowed_states)
    refs = references_for(db, item.get("refs", []), saved)
    if planned is not None:
        for ref in planned.get("refs", ()):
            if ref not in refs:
                refs.append(ref)
    if "carry_forward_id" in item:
        refs.append(carry_forward_ref(db, task, kind, details, item))
    if (kind in ("DECISION", "CONSTRAINT") or details.get("outcome_md")) and not refs:
        invalid("Decisions, constraints and closed items require evidence in refs.")
    related = None
    if "related_task_id" in item:
        related = task_row(db, string_field(item, "related_task_id"), allow_number=True)["task_id"]
    check_replacement(db, scope, task_id, kind, details, replaces)
    record_id = uid()
    position = db.execute(
        "INSERT INTO context_records (record_id, scope, task_id, related_task_id, kind, summary,"
        " body_md, details_json, action_status, replaces_id, recorded_at, client, session_id, run_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (record_id, scope, task_id, related, kind, summary, body, json_text(details),
         details.get("status"), replaces, at, *source),
    ).lastrowid
    db.executemany("INSERT INTO context_record_refs VALUES (?, ?, ?)",
                   [(record_id, index, json_text(ref)) for index, ref in enumerate(refs)])
    return {"record_id": record_id, "position": position, "kind": kind, "replaces_id": replaces}


def chat_task_target(db, task_input, records, *, history=False):
    require_fields(task_input, ("task", "expected_revision", "expected_context_position", "records"), ("history",))
    task, _ = source_for(db, "TASK", {**task_input, "task_id": task_input["task"]})
    if not history:
        if task["status"] not in OPEN_TASK_STATES or ("archived" in task.keys() and task["archived"]):
            raise WorklogError("task_state_conflict", "Choose historical recording or reopen the finished task.")
        return task
    if task["status"] not in ("DONE", "CANCELLED"):
        raise WorklogError("task_state_conflict", "Historical follow-up requires a finished or cancelled task.")
    for item in records:
        kind = item["kind"]
        if kind in ("DECISION", "QUESTION") and "replaces_id" not in item:
            raise WorklogError("task_state_conflict", "Historical decisions and questions must correct an original record.")
        if kind == "TODO" and (task["status"] != "DONE" or "replaces_id" not in item
                               or item["details"]["status"] == "OPEN"):
            raise WorklogError("task_state_conflict", "Historical TODOs can only update an existing completed-task TODO.")
        if kind == "BLOCKER" and (task["status"] != "DONE" or "carry_forward_id" in item):
            raise WorklogError("task_state_conflict", "This historical operation cannot record a blocker.")
    return task


def chat_record(db, scope, task_id, raw, aliases, authorization, *, record_path=None):
    """Translate an approved business action into the existing record contract."""
    item = object_value(raw, "record", path=record_path)
    require_fields(item, ("type", "action"), ("content", "summary", "details", "target",
                   "evidence", "outcome", "ref", "decision_basis", "related_task_id"), path=record_path)
    kind = choice(item, "type", KINDS)
    action = choice(item, "action", ("add", "resolve", "cancel", "correct", "carry_forward"))
    if (action in ("resolve", "cancel") and kind not in ACTIONS
            or action == "carry_forward" and kind not in TASK_ACTIONS
            or scope == "TASK" and kind == "GOAL"):
        invalid("This action is unavailable for this record type.")
    if (action == "add") == ("target" in item):
        invalid("Specify the original record only when changing or carrying forward an item.")
    decision_basis = item.get("decision_basis")
    if decision_basis is not None and (kind != "DECISION" or decision_basis != "explicit_decision"):
        invalid("Use the explicit decision basis for a decision made by the user.")
    level = ("confirmed" if kind == "CONSTRAINT" or
             kind == "DECISION" and (action != "add" or decision_basis is None) else "explicit_request"
             if kind in ("DECISION", "QUESTION") or action in ("cancel", "correct", "carry_forward")
             or scope == "PROJECT" else "automatic")
    if authorization == "automatic" and level != "automatic" or level == "confirmed" and authorization != "confirmed":
        raise WorklogError("confirmation_required", "This record needs the user's explicit instruction or confirmation.")
    details_path = f"{record_path}.details" if record_path is not None else None
    details = object_value(item.get("details", {}), "details", path=details_path).copy()
    record = {"kind": kind}
    if "related_task_id" in item:
        record["related_task_id"] = string_field(item, "related_task_id")
    old = None
    if "target" in item:
        target = string_field(item, "target")
        old = find_record(db, target)
        if (old["scope"], old["task_id"], old["kind"]) != (scope, task_id, kind):
            invalid("The original record belongs to another scope, task or record type.")
        field = "carry_forward_id" if action == "carry_forward" else "replaces_id"
        record[field] = target
        details = {**json.loads(old["details_json"]), **details}
        if kind == "BLOCKER" and action in ("resolve", "cancel"):
            previous = json.loads(old["details_json"])
            details.update(blocked_work=previous["blocked_work"], unblock_condition=previous["unblock_condition"])
    if kind in ACTIONS:
        if action in ("add", "carry_forward"):
            details["status"] = "OPEN"
            details.pop("outcome_md", None)
        elif action in ("resolve", "cancel"):
            if old["status"] != "OPEN":
                raise WorklogError("record_conflict", "Only an open item can be closed.", record_id=old["record_id"])
            details["status"] = "RESOLVED" if action == "resolve" else "CANCELLED"
            if "outcome" not in item:
                invalid("Provide the actual outcome when closing an item.")
            details["outcome_md"] = string_field(item, "outcome")
        elif details["status"] != old["status"]:
            invalid("A correction must retain the existing action status.")
    if kind == "PROGRESS":
        details.setdefault("impacts", [])
        if not details.get("processed_scope"):
            invalid("Provide the scope of the work actually completed in details.processed_scope.")
    content = string_field(item, "content") if "content" in item else (
        details.get("outcome_md") if action in ("resolve", "cancel") else old["body_md"] if old else None)
    if not content:
        invalid("Provide the content to record.")
    summary = string_field(item, "summary") if "summary" in item else (
        old["summary"] if old else content.splitlines()[0])
    refs = []
    for raw_ref in array_value(item.get("evidence", []), "evidence"):
        if isinstance(raw_ref, str):
            if raw_ref not in aliases:
                invalid("Record evidence must use an earlier local reference or an explicit reference object.")
            raw_ref = {"type": "RECORD", "batch_index": aliases[raw_ref]}
        raw_ref = object_value(raw_ref, "evidence reference").copy()
        if raw_ref.get("type") == "USER_CONFIRMATION":
            invalid("Provide the confirmation category on the request, without the user's reply text.")
        if raw_ref.get("type") == "RECORD" and "target_record_id" in raw_ref:
            evidence = find_record(db, string_field(raw_ref, "target_record_id"))
            owner = evidence["task_id"] or evidence["related_task_id"]
            if owner is not None and owner != task_id:
                invalid("Record evidence cannot reference another task.")
        if raw_ref.get("type") == "ENTRY" and "target_entry_id" in raw_ref:
            entry = entry_get(db, string_field(raw_ref, "target_entry_id"))
            if entry["task_id"] != task_id:
                invalid("Entry evidence cannot reference another task.")
        refs.append(raw_ref)
    if decision_basis is not None or (level == "confirmed" and authorization == "confirmed"):
        refs.append({"type": "USER_CONFIRMATION",
                     "note": "用户明确决定" if decision_basis else "用户已确认展示内容"})
    if action in ("resolve", "cancel") and not refs:
        invalid("Provide evidence for closing the original item.")
    return {**record, "summary": summary, "body_md": content, "details": details, "refs": refs}


def record(db, project, request, *, automatic=False):
    if schema_version(db) < (PROTOCOL_V2_SCHEMA_VERSION if automatic else CONTEXT_SCHEMA_VERSION):
        raise WorklogError("upgrade_required", "Back up and explicitly upgrade before saving context records.")
    scope = choice(request, "scope", ("PROJECT", "TASK")) if "scope" in request else None
    if automatic and scope != "TASK":
        invalid("Automatic records require TASK scope.")
    common = ("project_id", "data_generation", "operation_id", "scope", "records")
    required = ("task_id", "expected_revision", "expected_context_position") if scope == "TASK" else ()
    optional = ("client", "session_id")
    require_fields(request, common + required, optional)
    require_project(project, string_field(request, "project_id"), string_field(request, "data_generation"))
    operation_id = business_operation_id(request)
    operation_kind = "record-automatic" if automatic else "record"
    digest = hashlib.sha256(json_text([operation_kind, request]).encode("utf-8")).hexdigest()
    prior = db.execute("SELECT * FROM context_operations WHERE operation_id = ?", (operation_id,)).fetchone()
    if prior:
        if prior["request_hash"] != digest:
            raise WorklogError("operation_conflict", "Operation ID already belongs to a different request.")
        return json.loads(prior["receipt"])
    if db.execute("SELECT 1 FROM changes WHERE operation_id = ?", (operation_id,)).fetchone():
        raise WorklogError("operation_conflict", "Operation ID already belongs to a legacy request.")
    raw_records = array_value(request["records"], "records")
    if not raw_records:
        invalid("records must contain at least one item.")
    task, source = source_for(db, scope, request, automatic=automatic)
    task_id = task["task_id"] if task is not None else None
    before = None
    if task_id is not None and schema_version(db) >= PROTOCOL_V2_SCHEMA_VERSION:
        before = {row["record_id"] for row in effective_blockers(db, task_id)}
    at = timestamp()
    saved = []
    for raw in raw_records:
        saved.append(add_record(db, scope, task, source, raw, saved, at, automatic=automatic))
    result = {
        "context_version": CONTEXT_VERSION, "operation_id": operation_id, "committed_at": at,
        "scope": scope, "task_id": task_id, "records": saved,
        "context_position": saved[-1]["position"] if task_id else None,
    }
    db.execute("INSERT INTO context_operations VALUES (?, ?, ?)", (operation_id, digest, json_text(result)))
    if before is not None and before != {row["record_id"] for row in effective_blockers(db, task_id)}:
        append_change(db, "task-blockers", operation_id, digest, at, task_id)
    return result


def availability(root, path):
    try:
        source = (root / path).resolve()
        return "AVAILABLE" if source.is_relative_to(root) and source.is_file() else "NEEDS_CHECK"
    except (OSError, RuntimeError):
        return "NEEDS_CHECK"


def record_view(db, row, root, include_body=False, *, stored_refs=None):
    result = dict(row)
    body = result.pop("body_md")
    result.pop("action_status")
    keys = unique_keys if row["kind"] == "GOAL" and row["scope"] == "TASK" else None
    details = json.loads(result.pop("details_json"), object_pairs_hook=keys)
    if result["kind"] == "DOCUMENT" and root is not None:
        details["availability"] = availability(root, details["path"])
    if stored_refs is None:
        stored_refs = (ref_row[0] for ref_row in db.execute(
            "SELECT reference_json FROM context_record_refs WHERE record_id = ? ORDER BY ordinal",
            (row["record_id"],),
        ))
    refs = []
    for raw_ref in stored_refs:
        ref = json.loads(raw_ref, object_pairs_hook=keys)
        if ref["type"] == "FILE" and root is not None:
            ref["availability"] = availability(root, ref["path"])
        elif ref["type"] == "RECORD":
            ref["source"] = origin("record-get", ref["target_record_id"])
        elif ref["type"] == "ENTRY":
            ref["source"] = origin("entry-get", ref["target_entry_id"])
        refs.append(ref)
    result.update(details=details, refs=refs, source=origin("record-get", row["record_id"]))
    if include_body:
        result["body_md"] = body
    return result


def record_get(db, record_id, root):
    if not context_supported(db):
        raise WorklogError("record_not_found", "This project has no context records.", record_id=record_id)
    row = find_record(db, record_id)
    if row["scope"] == "TASK" and row["kind"] == "GOAL":
        return inspected_record_get(db, record_id, root)
    return {"context_version": CONTEXT_VERSION, **record_view(db, row, root, include_body=True)}


SNAPSHOT_FIELDS = ("kind", "project_id", "data_generation", "schema_version", "candidate_count",
                   "candidates", "project_goal", "evidence")


def snapshot_bytes(snapshot):
    return json_text({key: snapshot[key] for key in SNAPSHOT_FIELDS}).encode("utf-8")


def require_complete_snapshot(snapshot):
    """Verify the whole inspect response before relying on its digest.

    The writer must still recompute the digest in its own transaction.
    """
    try:
        candidates = snapshot["candidates"]
        if (snapshot["kind"] == "candidate_snapshot" and isinstance(candidates, list)
                and snapshot["candidate_count"] == len(candidates)
                and snapshot["snapshot_digest"] == hashlib.sha256(snapshot_bytes(snapshot)).hexdigest()):
            return
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise WorklogError("incomplete_candidates", "Read the entire candidate snapshot again before continuing.")


ATTRIBUTION_RECORDS = (
    "(item.kind = 'GOAL' OR (item.kind = 'DECISION'"
    " AND COALESCE(item.task_id, item.related_task_id) IS NOT NULL))"
)


def inspection_error(row, message):
    return WorklogError("invalid_database", message,
                        record_id=row["record_id"], task_id=row["task_id"] or row["related_task_id"],
                        body_md=row["body_md"])


def validate_inspection_links(db, condition, params):
    # Each replacement must point backwards within the same record series.
    # Checking both sides also catches a cross-series successor that would
    # otherwise hide a valid record before it could reach the read result.
    invalid_row = db.execute(
        "SELECT item.* FROM context_index item"
        " LEFT JOIN context_records prior ON prior.record_id = item.replaces_id"
        " LEFT JOIN context_records later ON later.record_id = item.superseded_by"
        " LEFT JOIN tasks owner ON owner.task_id = COALESCE(item.task_id, item.related_task_id)"
        f" WHERE ({condition}) AND ("
        " (COALESCE(item.task_id, item.related_task_id) IS NOT NULL AND owner.task_id IS NULL)"
        " OR (item.replaces_id IS NOT NULL AND (prior.position IS NULL OR prior.position >= item.position"
        " OR prior.scope != item.scope OR prior.task_id IS NOT item.task_id OR prior.kind != item.kind))"
        " OR (item.superseded_by IS NOT NULL AND (later.position <= item.position"
        " OR later.scope != item.scope OR later.task_id IS NOT item.task_id OR later.kind != item.kind)))"
        " ORDER BY item.position LIMIT 1", params,
    ).fetchone()
    if invalid_row is not None:
        raise inspection_error(invalid_row, "Context record has a missing task or an invalid replacement link.")


def inspection_view(db, row, root, *, stored_refs=None):
    try:
        result = record_view(db, row, root, include_body=True, stored_refs=stored_refs)
        if not isinstance(result["details"], dict) or any(
            ref["type"] not in REFERENCE_FIELDS for ref in result["refs"]
        ):
            raise ValueError("Unexpected stored record format.")
        json_text((result["details"], result["refs"]))
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise inspection_error(row, "Cannot decode stored context details or references.") from exc
    details = result["details"]
    if row["kind"] == "GOAL" and row["scope"] == "TASK":
        try:
            if "version" in details:
                goal_definition(details)
            else:
                details_for(result, "GOAL")
            references_for(db, [{key: value for key, value in ref.items() if key not in ("source", "availability")}
                                for ref in result["refs"]], [])
        except WorklogError as exc:
            raise inspection_error(row, str(exc)) from exc
    return result


def inspected_record_get(db, record_id, root):
    row = find_record(db, record_id)
    validate_inspection_links(db, "item.record_id = ?", (record_id,))
    return {"context_version": CONTEXT_VERSION, **inspection_view(db, row, root)}


def inspection_records(db, root, condition, params=()):
    rows = db.execute(
        "SELECT item.*, ref.reference_json AS stored_reference FROM context_index item"
        " LEFT JOIN context_record_refs ref ON ref.record_id = item.record_id"
        f" WHERE {condition} ORDER BY item.record_id, ref.ordinal", params,
    )
    for _, group in groupby(rows, key=lambda row: row["record_id"]):
        first = next(group)
        row = dict(first)
        reference = row.pop("stored_reference")
        refs = [] if reference is None else [reference, *(other["stored_reference"] for other in group)]
        yield inspection_view(db, row, root, stored_refs=refs)


def require_pause_origin(task):
    if task["status"] == "PAUSED" and task["paused_from_status"] not in ("TODO", "IN_PROGRESS"):
        raise WorklogError("invalid_database", "Paused task is missing its original status.", task_id=task["task_id"])


def unique_inspected_goal(previous, current):
    if previous is not None:
        duplicate = max(previous, current, key=itemgetter("position"))
        raise inspection_error(duplicate, "More than one current GOAL exists for this scope and task.")
    return current


def current_task_goal(db, task_id):
    condition = "item.scope = 'TASK' AND item.kind = 'GOAL' AND item.task_id = ?"
    validate_inspection_links(db, condition, (task_id,))
    current = None
    for row in inspection_records(db, None, condition, (task_id,)):
        if row["superseded_by"] is None:
            current = unique_inspected_goal(current, row)
    return current


def require_editable_task_definition(task):
    if "archived" in task.keys() and task["archived"]:
        raise WorklogError("task_state_conflict", "Restore the task before editing its definition.", archived=True)
    require_task_state(task, OPEN_TASK_STATES)


def plan_task_definition(db, task_id, changes, *, replaces_id, convert_legacy=False):
    """Resolve an authorized definition patch without writing it."""
    if not db.in_transaction:
        raise RuntimeError("Task definition planning requires an open transaction.")
    if schema_version(db) < SCHEMA_VERSION:
        raise WorklogError("upgrade_required", "Explicitly upgrade before saving a structured task definition.")
    require_editable_task_definition(task_row(db, task_id))
    current = current_task_goal(db, task_id)
    current_id = current["record_id"] if current else None
    if replaces_id != current_id:
        raise WorklogError("record_conflict", "Read and confirm the current task definition.",
                           current_record_id=current_id)
    legacy = current is not None and "version" not in current["details"]
    if type(convert_legacy) is not bool or (convert_legacy and not legacy):
        invalid("Only a legacy task definition can be converted.")
    if legacy and not convert_legacy:
        raise WorklogError("confirmation_required", "Explicitly confirm conversion of the legacy task definition.")

    delta = object_value(changes, "goal")
    require_fields(delta, (), ("version", *GOAL_LABELS))
    previous = current["details"] if current else {}
    merged = {**previous, **delta}
    for key in ("background", *GOAL_LISTS):
        if merged.get(key) is None:
            merged.pop(key, None)
    details = goal_definition(merged)
    if current and not legacy and details == goal_definition(previous):
        return None
    result = {"kind": "GOAL", "summary": details["objective"], "body_md": goal_markdown(details), "details": details}
    if current_id is not None:
        result["replaces_id"] = current_id
    if legacy:
        result["refs"] = [{"type": "RECORD", "target_record_id": current_id}]
    return result


def definition_view(goal):
    if goal is None:
        return {"state": "missing"}
    if "version" not in goal["details"]:
        return {"state": "legacy", "record_id": goal["record_id"], "fields": goal["details"],
                "summary": goal["summary"], "body_md": goal["body_md"]}
    details = goal_definition(goal["details"])
    return {"state": "structured", "record_id": goal["record_id"], "fields": details,
            "summary": details["objective"], "body_md": goal_markdown(details)}


def definition_field_changes(before, after):
    return {field: {"before": before.get(field), "after": after.get(field)}
            for field in GOAL_LABELS if before.get(field) != after.get(field)}


def definition_history(history):
    goals = {row["record_id"]: row for row in history if row["kind"] == "GOAL"}
    versions = {key: definition_view(row) for key, row in goals.items()}
    result = []
    for key, row in goals.items():
        version = versions[key]
        before = versions.get(row["replaces_id"], {}).get("fields", {})
        result.append({**version, "replaces_id": row["replaces_id"],
                       "changes": definition_field_changes(before, version["fields"])})
    return result


def inspect_candidates(db, project, evidence_ids=(), *, entry_evidence_ids=()):
    """Read all attribution inputs in the caller's single SQLite transaction."""
    if not db.in_transaction:
        raise RuntimeError("Candidate inspection requires an open transaction.")
    version = schema_version(db)
    if version < PROTOCOL_V2_SCHEMA_VERSION:
        raise WorklogError("upgrade_required", "Back up and explicitly upgrade before inspecting candidates.")
    started = perf_counter()
    candidates = {task["task_id"]: dict(task, goal=None, decisions=[]) for task in candidate_tasks(db)}
    for task in candidates.values():
        require_pause_origin(task)
    validate_inspection_links(db, ATTRIBUTION_RECORDS, ())
    project_goal = None
    for row in inspection_records(db, None, f"item.superseded_by IS NULL AND {ATTRIBUTION_RECORDS}"):
        if row["kind"] == "GOAL" and row["scope"] == "PROJECT":
            project_goal = unique_inspected_goal(project_goal, row)
            continue
        candidate = candidates[row["task_id"] or row["related_task_id"]]
        if row["kind"] == "DECISION":
            candidate["decisions"].append(row)
        else:
            candidate["goal"] = unique_inspected_goal(candidate["goal"], row)
    # File availability is presentation metadata and stays outside the digest.
    evidence = [inspected_record_get(db, record_id, None) for record_id in sorted(set(evidence_ids))]
    evidence.extend(dict(entry_get(db, entry_id), source=origin("entry-get", entry_id))
                    for entry_id in sorted(set(entry_evidence_ids)))
    snapshot = {
        "kind": "candidate_snapshot",
        "project_id": project["project_id"], "data_generation": project["data_generation"],
        "schema_version": version, "candidate_count": len(candidates),
        "candidates": list(candidates.values()), "project_goal": project_goal, "evidence": evidence,
    }
    payload = snapshot_bytes(snapshot)
    snapshot["snapshot_digest"] = hashlib.sha256(payload).hexdigest()
    snapshot["read_metrics"] = {"task_count": len(candidates), "read_bytes": len(payload),
                                "elapsed_ms": (perf_counter() - started) * 1000}
    return snapshot


def definition_basis(result):
    """Fingerprint the current definition and decisions, independently of file availability."""
    records = ([result["goal"]] if result["goal"] is not None else []) + result["decisions"]
    raw = [{**record, "refs": [{key: value for key, value in ref.items() if key != "availability"}
                               for ref in record["refs"]]} for record in records]
    return hashlib.sha256(json_text([result["task"]["task_id"], raw]).encode("utf-8")).hexdigest()


def inspect(db, project, root, *, task_id=None, record_ids=(), evidence_ids=(), entry_evidence_ids=()):
    if task_id is None and not record_ids:
        return inspect_candidates(db, project, evidence_ids, entry_evidence_ids=entry_evidence_ids)
    version = schema_version(db)
    if version < PROTOCOL_V2_SCHEMA_VERSION:
        raise WorklogError("upgrade_required", "Back up and explicitly upgrade before inspecting candidates.")
    result = {"kind": "directed_read", "context_version": CONTEXT_VERSION, "schema_version": version,
              "records": [inspected_record_get(db, record_id, root) for record_id in sorted(set(record_ids))]}
    if task_id is not None:
        task = task_row(db, task_id)
        task_info = task_v2_view(db, task, task_view(db, task))
        task_info["context_position"] = task_position(db, task_id)
        task_info["paused_from_status"] = task["paused_from_status"] if "paused_from_status" in task.keys() else (
            "IN_PROGRESS" if task["status"] == "PAUSED" else None
        )
        require_pause_origin(task_info)
        condition = (f"{ATTRIBUTION_RECORDS} AND (item.task_id = ?"
                     " OR (item.kind = 'DECISION' AND item.related_task_id = ?))")
        params = (task_id, task_id)
        validate_inspection_links(db, condition, params)
        history = sorted(inspection_records(db, root, condition, params), key=itemgetter("position"), reverse=True)
        goal = None
        decisions = []
        for row in history:
            if row["superseded_by"] is None:
                if row["kind"] == "GOAL":
                    goal = unique_inspected_goal(goal, row)
                else:
                    decisions.append(row)
        result.update(task=task_info, goal=goal, history=history, decisions=decisions,
                      definition=definition_view(goal), definition_history=definition_history(history))
        result["definition_basis"] = definition_basis(result)
    return result


def newest_first(db, root, condition, params=()):
    if not context_supported(db):
        return []
    rows = db.execute("SELECT * FROM context_index WHERE superseded_by IS NULL AND " + condition
                      + " ORDER BY position DESC", params)
    return [record_view(db, row, root) for row in rows]


def evidence_value(value, row):
    return {"value": value, "source": row["source"], "refs": row["refs"]}


def impact_view(progress, task_history):
    history = {}
    for row in progress:
        for impact in row["details"]["impacts"]:
            key = (impact["target_type"], impact["target"])
            target = history.setdefault(key, {"target_type": key[0], "target": key[1], "evidence": []})
            target["evidence"].append(evidence_value(impact, row))
    latest = progress[0] if progress else None
    if task_history and (latest is None or
                         (task_history[0]["recorded_at"], task_history[0]["kind"] == "HANDOFF")
                         > (latest["recorded_at"], False)):
        latest_impact = {"value": None, "source": task_history[0]["source"], "refs": []}
    else:
        latest_impact = evidence_value(latest["details"]["impacts"], latest) if latest else None
    return {"latest": latest_impact, "history": list(history.values()),
            "legacy_unrecorded": [row["source"] for row in task_history]}


def context(db, project, task_key, root):
    task = task_row(db, task_key, allow_number=True) if task_key is not None else None
    task_id = task["task_id"] if task is not None else None
    definition = definition_view(current_task_goal(db, task_id)) if task_id is not None and context_supported(db) else None
    own = newest_first(db, root, "scope = 'PROJECT'" if task_id is None else "task_id = ?",
                       () if task_id is None else (task_id,))
    buckets = {kind: [row for row in own if row["kind"] == kind] for kind in KINDS}
    blockers = [record_view(db, row, root, include_body=task_id is not None)
                for row in reversed(effective_blockers(db, task_id))]
    progress = buckets["PROGRESS"]
    goals = buckets["GOAL"]
    legacy = []
    if task_id:
        legacy = [row for row in (latest_entry(db, task_id, "PROGRESS"),
                                 latest_entry(db, task_id, "HANDOFF")) if row is not None]
        legacy.sort(key=lambda row: (row["recorded_at"], row["kind"] == "HANDOFF"), reverse=True)
        for row in legacy:
            row["source"] = origin("entry-get", row["entry_id"])
            row["impacts_recorded"] = False
    result = {
        "context_version": CONTEXT_VERSION, "schema_version": schema_version(db),
        "project_name": project["name"], "scope": "TASK" if task_id else "PROJECT",
        "goal": goals[0] if goals else None,
        "processed_scope": [evidence_value(value, row) for row in progress
                            for value in row["details"]["processed_scope"]],
        "decisions": buckets["DECISION"], "impacts": impact_view(progress, legacy),
        "open_questions": [row for row in buckets["QUESTION"] if row["status"] == "OPEN"],
        "todos": [row for row in buckets["TODO"] if row["status"] == "OPEN"],
        "blockers": blockers if task_id else [row for row in buckets["BLOCKER"] if row["status"] == "OPEN"],
        "constraints": buckets["CONSTRAINT"], "documents": buckets["DOCUMENT"],
        "progress": progress, "legacy_latest": legacy,
    }
    if definition is not None:
        result["definition"] = definition
    sections = {"goal": "GOAL", "processed_scope": "PROGRESS", "impacts": "PROGRESS",
                "decisions": "DECISION", "open_questions": "QUESTION", "todos": "TODO",
                "blockers": "BLOCKER"}
    result["unrecorded"] = [
        name for name, kind in sections.items()
        if not buckets[kind] or (name == "processed_scope" and not result[name])
    ]
    if task_id:
        result["latest_work_update"] = latest_work_update(db, task_id)
        result["task"] = task_view(db, task)
        if "paused_from_status" in task.keys():
            result["task"]["tags"] = task_tags(db, task_id)
            result["task"]["paused_from_status"] = task["paused_from_status"]
        result["task"]["display_status"] = task_display_status(task["status"], blockers)
        result["task"]["context_position"] = task_position(db, task_id)
        result["task"]["priority"] = task["priority"] if "priority" in task.keys() else None
        result["project_context"] = newest_first(
            db, root, "scope = 'PROJECT' AND (kind IN ('CONSTRAINT', 'DECISION', 'DOCUMENT')"
            " OR (kind = 'PROGRESS' AND related_task_id = ?))", (task_id,)
        )
        if "archived" in task.keys():
            result["task"]["archived"] = bool(task["archived"])
            result["todos"] = [record_view(db, row, root) for row in reversed(effective_todos(db, task_id))]
            effective_ids = {row["record_id"] for row in (*result["todos"], *blockers)}
            result["action_history"] = [record_view(db, row, root) for row in db.execute(
                f"SELECT * FROM context_index WHERE task_id = ? AND kind IN {TASK_ACTIONS}"
                " ORDER BY position DESC", (task_id,),
            ) if row["record_id"] not in effective_ids]
            result["lifecycle_history"] = task_lifecycle_history(db, task_id)
            result["run_history"] = run_history(db, task_id)
            result["entry_refs"] = entry_refs(db, task_id)
            result["reopen_candidates"] = available_reopen_candidates(db, task_id) \
                if task["status"] in OPEN_TASK_STATES else []
    else:
        result["related_tasks"] = project_tasks(db)
        result["task_blockers"] = blockers
    return result
