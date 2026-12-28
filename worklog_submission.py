"""Submit an original chat proposal in one transaction against its original project."""

from contextlib import ExitStack, closing, nullcontext
import hashlib
import json
import sqlite3
from uuid import UUID, uuid4

from worklog_context import (
    add_record, array_value, chat_record, chat_task_target, check_external_record_evidence, choice, details_for, find_record,
    goal_definition, object_value, references_for, require_file_evidence_versions,
)
from worklog_followup import (
    chat_project, chat_versions, config_file_id, config_path, config_transaction, database_file_id, migrate_config,
    read_restore_version, require_chat_versions, require_config_file, require_database_file, require_database_target,
    status_in_config,
)
from worklog_update_guard import business_write, require_business_writes_enabled
from worklog_store import (
    OPEN_TASK_STATES, PROTOCOL_V2_SCHEMA_VERSION, WorklogError, append_change, business_operation_id,
    change_view, connect, context_supported,
    create_task, effective_blockers, entry_get, integer, json_text, metadata, origin, project_db, require_fields,
    require_project, schema_version, string_field, tag_names, task_display_status, task_position, task_row,
    timestamp, unique_keys,
    v2_min_after,
)


def fingerprint(value):
    return hashlib.sha256(json_text(value).encode("utf-8")).hexdigest()


def event_operation_id(project, operation_id, kind):
    return "wl13:event:" + fingerprint([project["project_id"], project["data_generation"], operation_id, kind])


def stored_record(db, record_id, *, scoped_records=False):
    row = db.execute("SELECT * FROM context_records WHERE record_id = ?", (record_id,)).fetchone()
    if row is None:
        raise ValueError("A saved record is missing.")
    refs = [tuple(ref) for ref in db.execute(
        "SELECT ordinal, reference_json FROM context_record_refs WHERE record_id = ? ORDER BY ordinal", (record_id,),
    )]
    scope = {key: row[key] for key in ("scope", "related_task_id", "replaces_id")} if scoped_records else {}
    return {
        **scope, "record_id": row["record_id"], "task_id": row["task_id"], "position": row["position"], "kind": row["kind"],
        "recorded_at": row["recorded_at"], "client": row["client"], "session_id": row["session_id"],
        "summary": row["summary"], "body_md": row["body_md"],
        "details": json.loads(row["details_json"], object_pairs_hook=unique_keys),
        "refs": [json.loads(raw, object_pairs_hook=unique_keys) for _, raw in refs],
        "record_digest": fingerprint([dict(row), refs]),
    }


def stored_event(row):
    payload = json.loads(row["payload"], object_pairs_hook=unique_keys)
    return {
        "kind": payload["kind"], "seq": row["seq"], "change_id": row["change_id"],
        "event_digest": fingerprint([row["payload"], row["task_v2_json"]]),
    }


def verify_receipt_reference_targets(db, records):
    for record in records:
        for ref in record["refs"]:
            if ref["type"] == "RECORD":
                # Historical records remain valid targets after a replacement.
                target = db.execute("SELECT 1 FROM context_records WHERE record_id = ?",
                                    (ref["target_record_id"],)).fetchone()
            elif ref["type"] == "ENTRY":
                target = db.execute("SELECT 1 FROM entries WHERE entry_id = ?",
                                    (ref["target_entry_id"],)).fetchone()
            else:
                continue
            if target is None:
                raise ValueError(f"The original {ref['type']} reference target is missing.")


def require_legacy_source(source, client, session_id):
    if (client is None) != (session_id is None):
        raise ValueError("The original source evidence is incomplete.")
    expected = None if client is None else (client, session_id)
    if expected != source:
        raise WorklogError("followup_not_authorized", "The original operation belongs to a different source.")


def legacy_blocker_refs(db, task_id, sequence, position):
    # Current projections exclude superseded records and anything before the last reopen.
    # For a historical receipt, only consider rows that existed at that operation.
    rows = db.execute(
        """
        SELECT item.record_id FROM context_records item
        WHERE item.task_id = ? AND item.kind = 'BLOCKER' AND item.action_status = 'OPEN'
          AND item.position <= ?
          AND item.position > COALESCE((
              SELECT json_extract(payload, '$.lifecycle.context_position') FROM changes
              WHERE seq <= ? AND json_extract(payload, '$.task.task_id') = item.task_id
                AND json_extract(payload, '$.kind') = 'task-reopen'
              ORDER BY seq DESC LIMIT 1
          ), 0)
          AND NOT EXISTS (
              SELECT 1 FROM context_records replacement
              WHERE replacement.replaces_id = item.record_id AND replacement.position <= ?
          )
        ORDER BY item.position
        """,
        (task_id, position, sequence, position),
    )
    return [{"command": "record-get", "id": row["record_id"]} for row in rows]


def verify_legacy_blocker_event(db, receipt, records, event, expected_revision):
    task_id = receipt["task_id"]
    blockers = any(item["kind"] == "BLOCKER" and item["task_id"] for item in records)
    if not blockers or schema_version(db) < PROTOCOL_V2_SCHEMA_VERSION:
        if event is not None:
            raise ValueError("An event does not belong to this historical context receipt.")
        return
    if event is None:
        historical = db.execute(
            "SELECT seq, payload FROM changes WHERE json_extract(payload, '$.task.task_id') = ? "
            "AND json_extract(payload, '$.committed_at') <= ? ORDER BY seq DESC LIMIT 1",
            (task_id, receipt["committed_at"]),
        ).fetchone()
        if (historical is None or historical["seq"] <= v2_min_after(db)
                or json.loads(historical["payload"])["task"]["status"] not in OPEN_TASK_STATES):
            return
        sequence = historical["seq"]
    else:
        sequence = event["seq"] - 1
    old_refs = legacy_blocker_refs(db, task_id, sequence, records[0]["position"] - 1)
    refs = legacy_blocker_refs(db, task_id, sequence, receipt["context_position"])
    if event is None:
        if refs != old_refs:
            raise ValueError("The historical blocker event is missing.")
        return
    payload = json.loads(event["payload"], object_pairs_hook=unique_keys)
    projection = json.loads(event["task_v2_json"], object_pairs_hook=unique_keys)
    base = payload["task"]
    identity = task_row(db, task_id)
    raw_prior = db.execute(
        "SELECT payload FROM changes WHERE seq <= ? AND json_extract(payload, '$.task.task_id') = ? "
        "ORDER BY seq DESC LIMIT 1", (sequence, task_id),
    ).fetchone()
    if raw_prior is None:
        raise ValueError("The task state before the original blocker event is missing.")
    prior = json.loads(raw_prior["payload"], object_pairs_hook=unique_keys)["task"]
    unchanged = ("number", "title", "status", "revision", "created_at", "updated_at")
    if (payload["kind"] != "task-blockers" or payload["entry"] is not None
            or payload["committed_at"] != receipt["committed_at"] or base["task_id"] != task_id
            or base["revision"] != expected_revision
            or any(base[key] != identity[key] for key in ("number", "created_at"))
            or any(base[key] != prior[key] for key in unchanged)
            or base["status"] not in OPEN_TASK_STATES or old_refs == refs or event["visible_in_v1"]
            or any(projection[key] != value for key, value in base.items())
            or projection["blocker_refs"] != refs
            or projection["display_status"] != task_display_status(base["status"], refs)):
        raise ValueError("The original blocker event or projection differs from the receipt.")


def verify_legacy_claim_owner(db, task_id, run_id):
    claim = db.execute(
        "SELECT payload FROM changes WHERE json_extract(payload, '$.kind') = 'claim' "
        "AND json_extract(payload, '$.task.task_id') = ? AND json_extract(payload, '$.task.active_run.run_id') = ?",
        (task_id, run_id),
    ).fetchall()
    if len(claim) != 1:
        raise ValueError("The historical claim for the original run is missing or ambiguous.")
    owner = json.loads(claim[0]["payload"], object_pairs_hook=unique_keys)["task"]["active_run"]
    run = db.execute("SELECT task_id, client, session_id, opened_at FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
    if run is None or tuple(run) != (task_id, owner["client"], owner["session_id"], owner["opened_at"]):
        raise ValueError("The original run does not match its historical claim.")
    return owner["client"], owner["session_id"]


def legacy_context_result(db, operation, request, source, context_row, event, *, manual_replay):
    if context_row is None:
        raise ValueError("The historical context receipt is missing.")
    receipt = json.loads(context_row["receipt"], object_pairs_hook=unique_keys)
    saved = receipt["records"]
    explicit_source = "client" in request or "session_id" in request
    if explicit_source:
        client, session = request.get("client"), request.get("session_id")
        if manual_replay:
            source = (client, session)
        require_legacy_source(source, client, session)
    scope = request["scope"]
    task_id = task_row(db, request["task_id"], allow_number=True)["task_id"] if scope == "TASK" else None
    if (receipt["operation_id"] != operation or receipt["scope"] != scope or receipt["task_id"] != task_id
            or not saved or len(saved) != len(request["records"])):
        raise ValueError("The original record batch differs from the receipt.")
    positions = [item["position"] for item in saved]
    if (positions != sorted(set(positions))
            or receipt["context_position"] != (positions[-1] if task_id is not None else None)):
        raise ValueError("The historical context positions have changed.")
    original_run = request.get("run_id")
    if original_run is not None:
        run_source = verify_legacy_claim_owner(db, task_id, original_run)
        if manual_replay and not explicit_source:
            source = run_source
    originals = []
    for index, (item, proposed) in enumerate(zip(saved, request["records"])):
        record = stored_record(db, item["record_id"], scoped_records=True)
        kind = proposed["kind"]
        refs = references_for(db, proposed.get("refs", []), saved[:index])
        if "carry_forward_id" in proposed:
            refs.append({"type": "RECORD", "target_record_id": proposed["carry_forward_id"],
                         "relation": "CARRY_FORWARD"})
        related = None
        if "related_task_id" in proposed:
            related = task_row(db, proposed["related_task_id"], allow_number=True)["task_id"]
        if (item["kind"] != kind or record["kind"] != kind or record["scope"] != scope
                or record["task_id"] != task_id or record["related_task_id"] != related
                or record["position"] != item["position"] or record["recorded_at"] != receipt["committed_at"]
                or record["replaces_id"] != proposed.get("replaces_id") or record["replaces_id"] != item["replaces_id"]
                or record["summary"] != proposed["summary"] or record["body_md"] != proposed["body_md"]
                or record["details"] != details_for(proposed, kind) or record["refs"] != refs):
            raise ValueError("The saved records or ordered references no longer match the original request.")
        actor = db.execute(
            "SELECT record.run_id, run.task_id, run.client, run.session_id FROM context_records record "
            "LEFT JOIN task_runs run ON record.run_id = run.run_id WHERE record.record_id = ?",
            (record["record_id"],),
        ).fetchone()
        if (actor["run_id"] != request.get("run_id")
                or (actor["run_id"] is not None and tuple(actor)[1:] != (task_id, record["client"], record["session_id"]))):
            raise ValueError("The original context run or its owner changed.")
        require_legacy_source(source, record["client"], record["session_id"])
        originals.append(record)
    verify_legacy_blocker_event(db, receipt, originals, event, request.get("expected_revision"))
    return receipt


def legacy_completion_evidence(db, task_id, evidence):
    """Reconstruct originally saved references even if subsequent writes superseded them."""
    saved = []
    for item in evidence:
        if item["type"] == "USER_CONFIRMATION":
            saved.append(item)
            continue
        if item["type"] == "RECORD":
            command, key = "record-get", item["target_record_id"]
            target = db.execute(
                "SELECT 1 FROM context_records WHERE record_id = ? AND kind = 'PROGRESS' "
                "AND COALESCE(task_id, related_task_id) = ?", (key, task_id),
            ).fetchone()
        else:
            command, key = "entry-get", item["target_entry_id"]
            target = db.execute("SELECT 1 FROM entries WHERE entry_id = ? AND task_id = ?", (key, task_id)).fetchone()
        if target is None:
            raise ValueError("The original completion or reopen evidence is missing.")
        saved.append(origin(command, key))
    return saved


def verify_legacy_task_fields(db, command, request, payload, projection):
    task = payload["task"]
    status = {"task-start": "IN_PROGRESS", "task-pause": "PAUSED", "task-complete": "DONE",
              "task-cancel": "CANCELLED", "task-reopen": "TODO"}.get(command)
    if status is not None and task["status"] != status:
        raise ValueError("The historical task state differs from the original operation.")
    if command not in ("checkpoint", "handoff") and payload["entry"] is not None:
        raise ValueError("The original command cannot create a work entry.")
    if command in ("task-complete", "task-cancel", "task-reopen") and task["active_run"] is not None:
        raise ValueError("The original task operation ends with no active run.")
    if command in ("task-cancel", "task-reopen") and payload["lifecycle"]["reason"] != request["reason"]:
        raise ValueError("The original lifecycle reason differs from the request.")
    if command in ("task-archive", "task-unarchive"):
        archived = command == "task-archive"
        if payload["lifecycle"]["archived"] != archived or projection["archived"] != archived:
            raise ValueError("The original archive status differs from the request.")
    if command == "task-complete":
        expected = {"completed_at": payload["committed_at"], "completed_scope": request["completed_scope"],
                    "evidence": legacy_completion_evidence(db, task["task_id"], request["evidence"]),
                    "todo_dispositions": request.get("todo_dispositions", {})}
        if task["completion"] != expected:
            raise ValueError("The original completion differs from the request.")
    if command == "task-reopen":
        expected = legacy_completion_evidence(db, task["task_id"], request["evidence"])
        if payload["lifecycle"]["evidence"] != expected or projection["archived"]:
            raise ValueError("The original reopen evidence differs from the request.")
    if command in ("task-create", "task-set-priority") and projection is not None:
        if projection["priority"] != request.get("priority"):
            raise ValueError("The original priority differs from the request.")
    if command in ("task-create", "task-add-tags", "task-remove-tags") and "tags" in request:
        requested = tag_names(request["tags"], allow_empty=command == "task-create")
        tags = task["tags"]
        if ((command == "task-create" and tags != requested)
                or (command == "task-add-tags" and not set(requested).issubset(tags))
                or (command == "task-remove-tags" and not set(requested).isdisjoint(tags))):
            raise ValueError("The original tags differ from the request.")


def legacy_task_result(db, command, request, source, event, *, manual_replay):
    if event is None:
        raise ValueError("The historical task event is missing.")
    payload = json.loads(event["payload"], object_pairs_hook=unique_keys)
    if payload["kind"] != command:
        raise ValueError("The historical event kind differs from the original command.")
    base = payload["task"]
    task_id = base["task_id"]
    task = task_row(db, task_id)
    if any(base[key] != task[key] for key in ("number", "created_at")):
        raise ValueError("The original task number or creation time changed.")
    if "task_id" in request and task_row(db, request["task_id"], allow_number=True)["task_id"] != task_id:
        raise ValueError("The historical task identity changed.")
    projection = None
    if schema_version(db) >= PROTOCOL_V2_SCHEMA_VERSION:
        projection = event["task_v2_json"]
        if projection is None and event["seq"] > v2_min_after(db):
            raise ValueError("The original task projection is missing.")
        if projection is not None:
            projection = json.loads(projection, object_pairs_hook=unique_keys)
            if any(projection[key] != value for key, value in base.items()):
                raise ValueError("The original task event and its saved projection disagree.")
    if command == "task-create":
        if (base["title"] != string_field(request, "title") or base["status"] != "TODO" or base["revision"] != 1
                or base["created_at"] != payload["committed_at"] or payload["entry"] is not None
                or any(base[key] is not None for key in ("active_run", "latest_entry", "latest_handoff", "next_step"))):
            raise ValueError("The historical creation differs from the original request.")
    elif base["revision"] != request["expected_revision"] + 1:
        raise ValueError("The original operation revision changed.")
    if base["updated_at"] != payload["committed_at"]:
        raise ValueError("The original task event time changed.")
    verify_legacy_task_fields(db, command, request, payload, projection)
    if command == "claim":
        owner = base["active_run"]
        run = db.execute("SELECT task_id, client, session_id, opened_at FROM task_runs WHERE run_id = ?",
                         (owner["run_id"],)).fetchone()
        if (run is None or tuple(run) != (task_id, request["client"], request["session_id"], payload["committed_at"])
                or any(owner[key] != run[key] for key in ("client", "session_id", "opened_at"))):
            raise ValueError("The original claim or its owner changed.")
        if not manual_replay:
            require_legacy_source(source, owner["client"], owner["session_id"])
    elif command in ("checkpoint", "handoff"):
        entry = entry_get(db, payload["entry"]["entry_id"])
        run_source = verify_legacy_claim_owner(db, task_id, request["run_id"])
        if (entry["run_id"] != request["run_id"] or entry["task_id"] != task_id
                or entry["recorded_at"] != payload["committed_at"]
                or entry["kind"] != ("HANDOFF" if command == "handoff" else "PROGRESS")
                or any(entry[key] != value for key, value in payload["entry"].items())
                or any(entry[key] != request[key] for key in ("body_md", "summary", "next_step"))):
            raise ValueError("The original work entry or its run differs from the request.")
        if not manual_replay:
            require_legacy_source(source, *run_source)
    else:
        require_legacy_source(source, None, None)
    return change_view(event)


def legacy_result(db, project, command, request, source, *, allow_automatic_receipt=False, manual_replay=False):
    """Return an old result only for the original command, request and source."""
    # An ordinary independent CLI retry can use source evidence from the exact
    # original request and historical claim. Explicit lookup and hosted calls
    # still require the real native source for a source-bearing operation.
    manual_replay = manual_replay and source is None and command != "record-automatic" and not allow_automatic_receipt
    for key in ("operation_id", "project_id", "data_generation"):
        if key not in request:
            raise WorklogError("invalid_input", f"Missing field: {key}.")
    operation = business_operation_id(request)
    require_project(project, string_field(request, "project_id"), string_field(request, "data_generation"))
    context_row = (db.execute("SELECT * FROM context_operations WHERE operation_id = ?", (operation,)).fetchone()
                   if context_supported(db) else None)
    event = db.execute("SELECT * FROM changes WHERE operation_id = ?", (operation,)).fetchone()
    if context_row is None and event is None:
        return None
    kind = (command, "record-automatic") if allow_automatic_receipt and command == "record" else (command,)
    fingerprints = {fingerprint([name, request]) for name in kind}
    primary = context_row if context_row is not None else event
    if primary["request_hash"] not in fingerprints:
        raise WorklogError("operation_conflict", "The original legacy command or full request does not match.")
    try:
        if command in ("record", "record-automatic"):
            if event is not None and event["request_hash"] != primary["request_hash"]:
                raise ValueError("The original event and context receipt fingerprints differ.")
            return legacy_context_result(db, operation, request, source, context_row, event,
                                         manual_replay=manual_replay)
        if context_row is not None:
            raise ValueError("A task operation unexpectedly shares its identifier with a context receipt.")
        return legacy_task_result(db, command, request, source, event, manual_replay=manual_replay)
    except WorklogError as error:
        if error.code == "followup_not_authorized":
            raise
        raise WorklogError("operation_evidence_damaged", "The original legacy evidence could not be verified.") from error
    except (IndexError, KeyError, TypeError, ValueError, RecursionError) as error:
        raise WorklogError("operation_evidence_damaged", "The original legacy evidence could not be verified.") from error


def lookup_legacy(project_path, work_dir, source, command, request, *, required=True,
                  allow_automatic_receipt=False, manual_replay=False):
    path = project_db(project_path)
    if not path.is_file():
        raise WorklogError("not_initialized", "No workLog database at the supplied project location.")
    file_id = database_file_id(path)
    config_file = config_path()
    config_id = config_file_id(config_file) if source is not None else None
    context = config_transaction(expected_id=config_id) if source is not None else nullcontext()
    with context as config, closing(connect(path, "ro")) as db, db:
        db.execute("BEGIN")
        project = metadata(db)
        require_database_file(path, file_id)
        if source is not None:
            bound, state = status_in_config(config, work_dir)
            if bound is None:
                raise WorklogError("followup_not_authorized", "The original workspace no longer has project read access.",
                                   reason=state["reason"])
            if state["project"]["path"] != str(path.parent.parent):
                raise WorklogError("project_mismatch", "Select the project bound to the original workspace.")
            require_project(project, bound["project_id"], bound["data_generation"])
        result = legacy_result(db, project, command, request, source,
                               allow_automatic_receipt=allow_automatic_receipt, manual_replay=manual_replay)
        if source is not None:
            require_config_file(config_file, config_id)
        if result is not None:
            return project, result
    if required:
        raise WorklogError("operation_result_unknown", "No verified legacy result exists for the original request.")
    return None


CHAT_RECEIPT = "wl-v2:"
CHAT_AUTHORIZATION = ("automatic", "explicit_request", "confirmed")


def chat_operation_id(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise WorklogError("invalid_input", "Use the operation ID returned by the CLI.")


def receipt_rows(db, operation):
    if not context_supported(db):
        return []
    prefix = CHAT_RECEIPT + operation + ":"
    return db.execute(
        "SELECT * FROM context_operations WHERE operation_id >= ? AND operation_id < ? ORDER BY operation_id",
        (prefix, prefix[:-1] + ";"),
    ).fetchall()


def matching_chat_operations(db, digest, source):
    if not context_supported(db):
        return []
    # Existing receipts may contain old JSON shapes; malformed rows are diagnosed
    # when looking up an explicit operation number.
    return [row[0] for row in db.execute(
        "SELECT DISTINCT json_extract(receipt, '$.operation_id') FROM context_operations"
        " WHERE operation_id LIKE ? AND CASE WHEN json_valid(receipt) THEN "
        " json_extract(receipt, '$.delegation_digest') = ?"
        " AND json_extract(receipt, '$.source.client') = ? AND json_extract(receipt, '$.source.session_id') = ? END",
        (CHAT_RECEIPT + "%", digest, source["client"], source["session_id"]),
    )]


def actual_record_links(db, record_id):
    record = stored_record(db, record_id, scoped_records=True)
    return {
        "record_id": record_id,
        "kind": record["kind"],
        "action_status": record["details"].get("status"),
        "replaces_id": record["replaces_id"],
        "evidence": [ref["target_record_id"] for ref in record["refs"] if ref["type"] == "RECORD"],
        "carry_forward": [ref["target_record_id"] for ref in record["refs"] if ref.get("relation") == "CARRY_FORWARD"],
        "source": [record["client"], record["session_id"]],
        "task_id": record["task_id"],
        "related_task_id": record["related_task_id"],
        "scope": record["scope"],
        "digest": record["record_digest"],
    }


def verified_chat_receipt(db, project, row):
    receipt = json.loads(row["receipt"], object_pairs_hook=unique_keys)
    source = receipt["source"]
    operation = receipt["operation_id"]
    index = integer(receipt["index"], "index", 1, 100)
    total = integer(receipt["total"], "total", index, 100)
    if (receipt["version"] != 2 or receipt["receipt_id"] != row["operation_id"]
            or row["operation_id"] != f"{CHAT_RECEIPT}{operation}:{index}"
            or receipt["item_digest"] != row["request_hash"]
            or [receipt["project_id"], receipt["data_generation"]]
            != [project["project_id"], project["data_generation"]]):
        raise ValueError("Receipt header or operation identity is inconsistent.")
    actual = []
    for target, saved in zip(receipt["targets"], receipt["records"]):
        link = actual_record_links(db, saved["record_id"])
        if (saved != link or link["scope"] != target.get("scope", receipt["scope"])
                or link["task_id"] != target.get("task_id", receipt["task_id"])
                or "related_task_id" in target and link["related_task_id"] != target["related_task_id"]
                or link["source"] != [source["client"], source["session_id"]] or link["kind"] != target["type"]):
            raise ValueError("Record, source, or actual links do not match the receipt.")
        original = target["target"]
        action = target["action"]
        status = link["action_status"]
        if action == "carry_forward":
            matches = link["carry_forward"] == [original] and link["replaces_id"] is None and status == "OPEN"
        elif action == "add":
            matches = original is None and link["replaces_id"] is None and status in (None, "OPEN")
        elif action == "correct":
            matches = original is not None and link["replaces_id"] == original and status == find_record(db, original)["action_status"]
        else:
            expected = {"resolve": "RESOLVED", "cancel": "CANCELLED"}.get(action)
            matches = original is not None and link["replaces_id"] == original and expected is not None and status == expected
        if not matches or (action != "carry_forward" and link["carry_forward"]):
            raise ValueError("The requested record differs from the saved reference.")
        actual.append(link)
    if len(actual) != len(receipt["records"]) or len(actual) != len(receipt["targets"]):
        raise ValueError("Record count differs from the approved actions.")
    verify_receipt_reference_targets(db, [stored_record(db, record["record_id"]) for record in actual])
    expected_event_ids = [event["operation_id"] for event in receipt["events"]]
    for event in receipt["events"]:
        candidate = db.execute("SELECT * FROM changes WHERE operation_id = ?", (event["operation_id"],)).fetchone()
        if (candidate is None or candidate["request_hash"] != row["request_hash"]
                or stored_event(candidate) != {key: event[key] for key in ("kind", "seq", "change_id", "event_digest")}
                or change_view(candidate)["task"]["task_id"] != receipt["task_id"]):
            raise ValueError("A required public event is missing or inconsistent.")
    actual_event_ids = [row[0] for row in db.execute(
        "SELECT operation_id FROM changes WHERE operation_id LIKE ? ORDER BY seq", (row["operation_id"] + ":%",),
    )]
    if actual_event_ids != expected_event_ids:
        raise ValueError("Public events do not match the item receipt.")
    return receipt, total


def chat_saved_result(db, project, operation, rows, *, digest=None):
    if not rows:
        return {"operation_id": operation, "status": "unknown", "items": []}
    receipts = {}
    try:
        for row in rows:
            receipt, total = verified_chat_receipt(db, project, row)
            receipts[receipt["index"]] = receipt
        seen_events = {event["operation_id"] for receipt in receipts.values() for event in receipt["events"]}
        actual_events = {row[0] for row in db.execute(
            "SELECT operation_id FROM changes WHERE instr(operation_id, ?) = 1",
            (CHAT_RECEIPT + operation + ":",),
        )}
        if actual_events != seen_events:
            raise ValueError("A public event exists without its corresponding item receipt.")
        first = next(iter(receipts.values()))
        if any((value["operation_id"], value["total"], value["request_digest"], value["source"])
               != (operation, total, first["request_digest"], first["source"]) for value in receipts.values()):
            raise ValueError("Saved items disagree about the original operation.")
    except (ValueError, WorklogError, KeyError, TypeError, IndexError) as problem:
        raise WorklogError("operation_evidence_damaged", "The stored results could not be verified.",
                           reason=str(problem), operation_id=operation) from problem
    if digest is not None and first["request_digest"] != digest:
        raise WorklogError("operation_conflict", "This operation ID was used for a different request.")
    items = [chat_item_result(receipts[index]) if index in receipts else
             {"index": index, "status": "unknown"} for index in range(1, total + 1)]
    return {"operation_id": operation, "total": total,
            "status": "saved" if len(receipts) == total else "partial", "items": items}


def chat_item_result(receipt):
    return {"index": receipt["index"], "task": receipt["task"], "status": "saved",
            "task_id": receipt["task_id"], "receipt_id": receipt["receipt_id"], "records": [record["record_id"] for record in receipt["records"]],
            "replaces": [record["replaces_id"] for record in receipt["records"] if record["replaces_id"] is not None],
            "evidence": [ref for record in receipt["records"] for ref in record["evidence"]],
            "events": [event["kind"] for event in receipt["events"]], "committed_at": receipt["committed_at"]}


def store_chat_result(db, project, scope, task, source, operation, request_digest, delegation_digest,
                      index, total, item, records, targets, events, at):
    receipt_id = f"{CHAT_RECEIPT}{operation}:{index}"
    item_digest = fingerprint([request_digest, index, item])
    receipt = {"version": 2, "operation_id": operation, "receipt_id": receipt_id, "index": index, "total": total,
               "request_digest": request_digest, "delegation_digest": delegation_digest, "item_digest": item_digest,
               "project_id": project["project_id"], "data_generation": project["data_generation"],
               "scope": scope, "task_id": task["task_id"] if task else None, "task": task["number"] if task else None,
               "source": source, "committed_at": at, "targets": targets, "records": records, "events": events}
    db.execute("INSERT INTO context_operations VALUES (?, ?, ?)", (receipt_id, item_digest, json_text(receipt)))
    row = db.execute("SELECT * FROM context_operations WHERE operation_id = ?", (receipt_id,)).fetchone()
    try:
        verified_chat_receipt(db, project, row)
    except (ValueError, WorklogError, KeyError, TypeError) as problem:
        raise WorklogError("operation_evidence_damaged", "The pending result differs from the approved actions.",
                           reason=str(problem)) from problem
    return chat_item_result(receipt)


def save_chat_records(db, project, scope, item, auth, source, operation, request_digest, delegation_digest,
                      index, total, path, work_dir, versions):
    records_path = f"tasks[{index - 1}].records" if scope == "TASK" else "records"
    raw_records = array_value(item["records"], "records", path=records_path)
    if not raw_records:
        raise WorklogError("invalid_input", "Provide at least one record for each item.")
    task = task_row(db, string_field(item, "task"), allow_number=True) if scope == "TASK" else None
    task_id = task["task_id"] if task is not None else None
    history = item.get("history", False)
    if type(history) is not bool or history and auth == "automatic":
        raise WorklogError("confirmation_required", "Historical recording requires an explicit instruction.")
    before = {row["record_id"] for row in effective_blockers(db, task_id)} if task else set()
    aliases, saved, records, targets = {}, [], [], []
    at = timestamp()
    for record_index, raw in enumerate(raw_records):
        record_path = f"{records_path}[{record_index}]"
        normalized = chat_record(db, scope, task_id, raw, aliases, auth, record_path=record_path)
        check_external_record_evidence(path.parent.parent, work_dir, normalized, versions)
        records.append(normalized)
        if task:
            # Recheck the whole item's history eligibility and read versions before its first insert.
            if not saved:
                chat_task_target(db, item, records, history=history)
            elif history:
                chat_task_target(db, {**item, "expected_context_position": task_position(db, task_id)},
                                 [normalized], history=True)
        if "ref" in raw:
            name = string_field(raw, "ref")
            if name in aliases:
                raise WorklogError("invalid_input", "Local record references must be unique in each task.")
            aliases[name] = len(saved)
        result = add_record(db, scope, task, (source["client"], source["session_id"], None), normalized, saved, at,
                            record_path=record_path)
        saved.append(result)
        targets.append({"type": raw["type"], "action": raw["action"], "target": raw.get("target")})
    events = []
    if task and schema_version(db) >= PROTOCOL_V2_SCHEMA_VERSION and before != {
        row["record_id"] for row in effective_blockers(db, task_id)
    }:
        event_id = f"{CHAT_RECEIPT}{operation}:{index}:blockers"
        item_digest = fingerprint([request_digest, index, item])
        event = append_change(db, "task-blockers", event_id, item_digest, at, task_id)
        row = db.execute("SELECT * FROM changes WHERE seq = ?", (event["seq"],)).fetchone()
        events.append({"operation_id": event_id, **stored_event(row)})
    links = [actual_record_links(db, record["record_id"]) for record in saved]
    return store_chat_result(db, project, scope, task, source, operation, request_digest, delegation_digest,
                             index, total, item, links, targets, events, at)


def versioned_chat_token(path, project, work_dir, source, token, config_id, *, automatic):
    """Validate before migration, then pin the exact new binding version for the caller's lock."""
    root = str(path.parent.parent)

    def verify(config):
        _, state, _ = chat_project(config, work_dir, root)
        require_chat_versions(config, state, path, project, source, token, automatic=automatic)

    def upgraded(config):
        _, state, _ = chat_project(config, work_dir, root)
        if state["reason"] not in ("ready", "disabled"):
            raise WorklogError("followup_not_authorized", "The migrated directory has no valid binding.")
        return chat_versions(config, state, path, project, source)

    with config_transaction(expected_id=config_id) as config:
        verify(config)
        if schema_version(config) == 2:
            return token
    migrated = migrate_config(before_upgrade=verify, after_upgrade=upgraded)
    if migrated is None or automatic:
        raise WorklogError("followup_not_authorized", "Read the migrated authorization before writing.")
    return migrated


def submit_chat_records(project_path, work_dir, source, request):
    require_fields(request, ("scope", "authorization", "read_token"), ("tasks", "records", "operation_id", "repeat_confirmed"))
    scope = choice(request, "scope", ("TASK", "PROJECT"))
    auth = choice(request, "authorization", CHAT_AUTHORIZATION)
    automatic = auth == "automatic"
    token = string_field(request, "read_token")
    operation = chat_operation_id(request["operation_id"]) if "operation_id" in request else str(uuid4())
    if scope == "TASK" and request.keys() >= {"tasks", "records"} or scope == "PROJECT" and "tasks" in request:
        raise WorklogError("invalid_input", "Project and task facts require separate calls.")
    if scope == "TASK":
        if "tasks" not in request:
            raise WorklogError("invalid_input", "Provide tasks for the task scope.")
        items = array_value(request["tasks"], "tasks")
        for item in items:
            object_value(item, "task item")
            require_fields(item, ("task", "expected_revision", "expected_context_position", "records"), ("history",))
    else:
        if "records" not in request:
            raise WorklogError("invalid_input", "Provide records for the project scope.")
        items = [{"records": request["records"]}]
    if not items or len(items) > 100:
        raise WorklogError("invalid_input", "Provide from one to 100 items.")
    digest = fingerprint({key: value for key, value in request.items() if key != "operation_id"})
    repeat_confirmed = request.get("repeat_confirmed", False)
    if type(repeat_confirmed) is not bool or repeat_confirmed and auth != "confirmed":
        raise WorklogError("confirmation_required", "A deliberate repeat needs the user's displayed confirmation.")
    config_id = config_file_id(config_path())
    with config_transaction(expected_id=config_id) as config:
        project, state, path = chat_project(config, work_dir, project_path)
        file_id, restored = database_file_id(path), read_restore_version(path, project)
        with closing(connect(path, "ro")) as db, db:
            db.execute("BEGIN")
            require_database_target(path, metadata(db), file_id, restored)
            require_project(metadata(db), project["project_id"], project["data_generation"])
            if not context_supported(db):
                raise WorklogError("upgrade_required", "Back up and upgrade before recording context.")
            facts = [{key: value for key, value in item.items()
                      if key not in ("expected_revision", "expected_context_position")} for item in items]
            if scope == "TASK":
                for fact in facts:
                    identifier = string_field(fact, "task")
                    try:
                        fact["task"] = task_row(db, identifier, allow_number=True)["task_id"]
                    except WorklogError as problem:
                        if problem.code != "task_not_found":
                            raise
                distinct = {fact["task"] for fact in facts}
                if len(distinct) != len(items):
                    raise WorklogError("invalid_input", "Each task can appear only once in the same call.")
            delegation = fingerprint([scope, facts])
            prior = receipt_rows(db, operation)
            if prior:
                return project, chat_saved_result(db, project, operation, prior, digest=digest)
            if "operation_id" in request:
                return project, chat_saved_result(db, project, operation, ())
            if not repeat_confirmed:
                matched = matching_chat_operations(db, delegation, source)
                if len(matched) == 1:
                    return project, chat_saved_result(db, project, matched[0], receipt_rows(db, matched[0]))
                if matched:
                    raise WorklogError("operation_result_unknown", "Several saved results match this delegation.")
        require_chat_versions(config, state, path, project, source, token, automatic=automatic)
    require_business_writes_enabled()
    results = []
    for index, item in enumerate(items, start=1):
        phase = "before_write"
        try:
            with ExitStack() as guard, closing(connect(path, "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                phase = "transaction"
                guard.enter_context(business_write())
                current = metadata(db)
                require_project(current, project["project_id"], project["data_generation"])
                require_database_target(path, current, file_id, restored)
                token = versioned_chat_token(path, current, work_dir, source, token, config_id, automatic=automatic)
                with config_transaction(writing=True, create=False, expected_id=config_id) as config:
                    require_database_target(path, current, file_id, restored)
                    _, state, _ = chat_project(config, work_dir, str(path.parent.parent))
                    require_chat_versions(config, state, path, current, source, token, automatic=automatic)
                    prior = receipt_rows(db, operation)
                    if prior and not any(result["status"] == "saved" for result in results):
                        return project, chat_saved_result(db, project, operation, prior, digest=digest)
                    matched = [] if repeat_confirmed else matching_chat_operations(db, delegation, source)
                    if len(matched) > 1 or matched and matched[0] != operation:
                        if len(matched) == 1:
                            return project, chat_saved_result(db, project, matched[0], receipt_rows(db, matched[0]))
                        raise WorklogError("operation_result_unknown", "Related saved items require verification before writing.")
                    versions = {}
                    saved = save_chat_records(db, current, scope, item, auth, source, operation, digest,
                                              delegation, index, len(items), path, work_dir, versions)
                    require_file_evidence_versions(path.parent.parent, versions)
                    require_config_file(config_path(), config_id)
                    require_database_target(path, current, file_id, restored)
                    phase = "commit"
                    try:
                        db.commit()
                    except sqlite3.Error:
                        if db.in_transaction:
                            db.rollback()
                            phase = "rolled_back"
                        raise
                    phase = "saved"
            results.append(saved)
        except (WorklogError, sqlite3.Error, OSError) as problem:
            if phase == "saved":
                results.append(saved)
                continue
            reason = problem.code if isinstance(problem, WorklogError) else (
                "database_busy" if isinstance(problem, sqlite3.OperationalError) and "locked" in str(problem)
                else "storage_error")
            result = {"index": index, "task": item.get("task"), "status": "unknown" if phase == "commit" else "failed",
                      "reason": reason, "message": str(problem)}
            if isinstance(problem, WorklogError) and problem.code == "invalid_input" and problem.details:
                result["details"] = problem.details
            if phase != "commit":
                result["committed"] = phase == "saved"
            results.append(result)
    return project, {"operation_id": operation, "total": len(items), "items": results,
                     "status": "saved" if all(item["status"] == "saved" for item in results) else "incomplete"}


def lookup_chat_operation(db, project, request):
    require_fields(request, (), ("operation_id", "legacy_command", "original_request", "request_digest",
                                "task", "client", "session_id", "record_type", "after", "before"))
    if "legacy_command" in request or "original_request" in request:
        require_fields(request, ("legacy_command", "original_request"), ("operation_id",))
        command = choice(request, "legacy_command", ("claim", "checkpoint", "handoff", "record", "record-automatic",
                         "task-create", "task-start", "task-pause", "task-resume", "task-complete",
                         "task-cancel", "task-reopen", "task-archive", "task-unarchive",
                         "task-set-priority", "task-add-tags", "task-remove-tags"))
        original = object_value(request["original_request"], "original request")
        if "operation_id" in request and request["operation_id"] != original.get("operation_id"):
            raise WorklogError("operation_conflict", "The requested operation ID differs from the original request.")
        actor = (original["client"], original["session_id"]) if "client" in original and "session_id" in original else None
        if command != "record-automatic":
            actor = None
        result = legacy_result(db, project, command, original, actor, manual_replay=True)
        return {"status": "saved", "result": result} if result is not None else {"status": "unknown"}
    if "operation_id" in request:
        operation = string_field(request, "operation_id")
        rows = receipt_rows(db, operation)
        if rows:
            return chat_saved_result(db, project, operation, rows, digest=request.get("request_digest"))
        return lookup_legacy_evidence(db, project, operation)
    terms = {key: string_field(request, key) for key in request}
    if not terms:
        raise WorklogError("invalid_input", "Provide an operation ID or at least one search criterion.")
    if not context_supported(db):
        return {"status": "unknown", "items": []}
    matches = {}
    for row in db.execute("SELECT * FROM context_operations WHERE operation_id LIKE ?", (CHAT_RECEIPT + "%",)):
        try:
            receipt = json.loads(row["receipt"])
            source = receipt["source"]
            fields = {"client": source["client"], "session_id": source["session_id"], "task": receipt["task"],
                      "request_digest": receipt["request_digest"]}
            if "task" in terms and terms["task"] not in (receipt["task"], receipt["task_id"]):
                continue
            if any(fields[key] != terms[key] for key in (fields.keys() & terms.keys()) - {"task"}):
                continue
            if "after" in terms and receipt["committed_at"] < terms["after"]:
                continue
            if "before" in terms and receipt["committed_at"] >= terms["before"]:
                continue
            if "record_type" in terms and not any(record["kind"] == terms["record_type"] for record in receipt["records"]):
                continue
            matches[receipt["operation_id"]] = receipt["committed_at"]
        except (ValueError, TypeError, KeyError) as problem:
            raise WorklogError("operation_evidence_damaged", "A candidate receipt cannot be read.") from problem
    if len(matches) == 1:
        operation = next(iter(matches))
        return chat_saved_result(db, project, operation, receipt_rows(db, operation))
    return {"status": "ambiguous" if matches else "unknown",
            "candidates": [{"operation_id": operation, "committed_at": at} for operation, at in matches.items()]}


def verified_legacy_event(db, event):
    result = change_view(event)
    task = result["task"]
    stored = task_row(db, task["task_id"])
    if (task["number"], task["created_at"]) != (stored["number"], stored["created_at"]):
        raise ValueError("The historical task identity is inconsistent.")
    if schema_version(db) >= PROTOCOL_V2_SCHEMA_VERSION:
        payload = event["task_v2_json"]
        if payload is None and event["seq"] > v2_min_after(db):
            raise ValueError("The historical public task projection is missing.")
        if payload is not None:
            projection = json.loads(payload, object_pairs_hook=unique_keys)
            if any(projection[key] != value for key, value in task.items()):
                raise ValueError("The historical task and public projection disagree.")
    if result["kind"] == "claim":
        run = task["active_run"]
        if verify_legacy_claim_owner(db, task["task_id"], run["run_id"]) != (run["client"], run["session_id"]):
            raise ValueError("The historical run does not match the saved claim.")
    if result["kind"] in ("checkpoint", "handoff"):
        saved = result["entry"]
        original = entry_get(db, saved["entry_id"])
        if original["task_id"] != task["task_id"] or any(original[key] != value for key, value in saved.items()):
            raise ValueError("The stored relay entry differs from the historical event.")
        verify_legacy_claim_owner(db, task["task_id"], original["run_id"])
    return result


def lookup_legacy_evidence(db, project, operation):
    row = db.execute("SELECT * FROM context_operations WHERE operation_id = ?", (operation,)).fetchone() if context_supported(db) else None
    event = db.execute("SELECT * FROM changes WHERE operation_id = ?", (operation,)).fetchone()
    if row is None and event is None:
        if db.execute("SELECT 1 FROM changes WHERE instr(operation_id, ?) = 1", (CHAT_RECEIPT + operation + ":",)).fetchone():
            raise WorklogError("operation_evidence_damaged", "A saved event exists without an item receipt.")
        expected = [event_operation_id(project, operation, kind) for kind in ("task-create", "task-blockers")]
        if db.execute("SELECT 1 FROM changes WHERE operation_id IN (?, ?)", expected).fetchone():
            raise WorklogError("operation_evidence_damaged", "An original public event exists without its receipt.")
        return {"operation_id": operation, "status": "unknown", "items": []}
    result = {"operation_id": operation, "status": "saved", "original_request_verified": False}
    try:
        if row is not None:
            receipt = json.loads(row["receipt"], object_pairs_hook=unique_keys)
            if receipt["operation_id"] != operation:
                raise ValueError("The receipt's operation ID does not match.")
            stored = receipt["records"]
            if receipt.get("version") == 1:
                for record in stored:
                    if stored_record(db, record["record_id"], scoped_records="scope" in record) != record:
                        raise ValueError("A stored record or reference no longer matches.")
                internal = []
                for saved in receipt["events"]:
                    operation_key = event_operation_id(project, operation, saved["kind"])
                    found = db.execute("SELECT * FROM changes WHERE operation_id = ?", (operation_key,)).fetchone()
                    if found is None or found["request_hash"] != row["request_hash"] or stored_event(found) != saved:
                        raise ValueError("A previously saved public event is absent or damaged.")
                    internal.append(saved)
                result["events"] = internal
            else:
                resolved = [stored_record(db, record["record_id"], scoped_records=True) for record in stored]
                if any(record["position"] != verified["position"] or record["kind"] != verified["kind"]
                       or record.get("replaces_id") != verified["replaces_id"]
                       for record, verified in zip(stored, resolved)):
                    raise ValueError("The historical receipt does not match its actual records.")
                receipt = {**receipt, "records": resolved}
            verify_receipt_reference_targets(db, receipt["records"])
            result["receipt"] = receipt
        if event is not None:
            if row is not None and event["request_hash"] != row["request_hash"]:
                raise ValueError("The stored event and receipt disagree.")
            result["event"] = verified_legacy_event(db, event)
    except (ValueError, TypeError, IndexError, KeyError, WorklogError) as problem:
        raise WorklogError("operation_evidence_damaged", "Historical evidence is inconsistent.",
                           reason=str(problem)) from problem
    return result


TASK_STATUS_COMMANDS = {action: f"task-{action}" for action in
                        ("start", "pause", "resume", "complete", "cancel", "reopen")}
TASK_CLASSIFY_COMMANDS = {"set_priority": "task-set-priority", "add_tags": "task-add-tags",
                          "remove_tags": "task-remove-tags"}


def submit_chat_task(entry, path, project, source, request):
    common = ("read_token", "authorization")
    optional = ("operation_id",)
    auth = choice(request, "authorization", ("explicit_request", "confirmed"))
    if entry == "task_create":
        require_fields(request, (*common, "title", "goal", "snapshot_digest"), (*optional, "priority", "tags", "records", "evidence", "entry_evidence"))
        action = "task-create"
    elif entry == "task_define":
        require_fields(request, (*common, "task", "expected_revision", "expected_context_position",
                                  "definition_basis", "goal_patch", "goal_record_id"),
                       (*optional, "convert_legacy", "decisions"))
        action = "task-define"
    else:
        common = (*common, "task", "expected_revision")
        if entry == "task_status":
            require_fields(request, (*common, "action"),
                           (*optional, "completed_scope", "evidence", "todo_dispositions", "reason"))
            action = TASK_STATUS_COMMANDS[choice(request, "action", TASK_STATUS_COMMANDS)]
        elif entry == "task_archive":
            require_fields(request, (*common, "archived"), optional)
            if type(request["archived"]) is not bool:
                raise WorklogError("invalid_input", "archived must be a boolean.")
            action = "task-archive" if request["archived"] else "task-unarchive"
        else:
            require_fields(request, (*common, "action"), (*optional, "priority", "tags"))
            action = TASK_CLASSIFY_COMMANDS[choice(request, "action", TASK_CLASSIFY_COMMANDS)]
    if action in ("task-create", "task-define", "task-cancel") and auth != "confirmed":
        raise WorklogError("confirmation_required", "The user must confirm the full change and its effects.")
    operation = chat_operation_id(request["operation_id"]) if "operation_id" in request else str(uuid4())
    digest = fingerprint([entry, {key: value for key, value in request.items() if key != "operation_id"}])
    delegation = fingerprint([entry, {key: value for key, value in request.items()
                                      if key not in ("operation_id", "read_token")}])
    token = string_field(request, "read_token")
    config_id = config_file_id(config_path())
    file_id, restored = database_file_id(path), read_restore_version(path, project)
    if "operation_id" in request:
        with closing(connect(path, "ro")) as db, db:
            db.execute("BEGIN")
            current = metadata(db)
            require_project(current, project["project_id"], project["data_generation"])
            require_database_target(path, current, file_id, restored)
            return project, chat_saved_result(db, project, operation, receipt_rows(db, operation), digest=digest)
    require_business_writes_enabled()
    with ExitStack() as guard, closing(connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        guard.enter_context(business_write())
        current = metadata(db)
        require_project(current, project["project_id"], project["data_generation"])
        require_database_target(path, current, file_id, restored)
        token = versioned_chat_token(path, current, ".", source, token, config_id, automatic=False)
        with config_transaction(writing=True, create=False, expected_id=config_id) as config:
            require_database_target(path, current, file_id, restored)
            _, state, _ = chat_project(config, ".", str(path.parent.parent))
            require_chat_versions(config, state, path, current, source, token, automatic=False)
            matched = matching_chat_operations(db, delegation, source)
            if matched:
                if len(matched) != 1:
                    raise WorklogError("operation_result_unknown", "Several saved results match this action.")
                previous = matched[0]
                return project, chat_saved_result(db, project, previous, receipt_rows(db, previous))
            versions = {}
            result = save_chat_task(db, current, action, request, source, operation, digest, delegation, path, versions)
            require_file_evidence_versions(path.parent.parent, versions)
            require_config_file(config_path(), config_id)
            require_database_target(path, current, file_id, restored)
            try:
                db.commit()
            except (OSError, sqlite3.Error) as problem:
                raise WorklogError("operation_result_unknown", "The commit result could not be verified.",
                                   operation_id=operation) from problem
    return project, {"operation_id": operation, "status": "saved", "total": 1, "items": [result]}


def save_chat_task(db, project, action, request, source, operation, digest, delegation, path, versions):
    from worklog_context import definition_basis, inspect, inspect_candidates, source_for
    from worklog_store import write_request

    if not context_supported(db):
        raise WorklogError("upgrade_required", "Back up and upgrade before using chat task writes.")
    if action in ("task-create", "task-define") and schema_version(db) < 5:
        raise WorklogError("upgrade_required", "Back up and upgrade to schema 5 for structured task definitions.")
    at = timestamp()
    actor = (source["client"], source["session_id"], None)
    event_prefix = f"{CHAT_RECEIPT}{operation}:1:"
    item = {**request}
    item_digest = fingerprint([digest, 1, item])
    events = []
    records, targets = [], []

    def remember_event(seq, key):
        row = db.execute("SELECT * FROM changes WHERE seq = ?", (seq,)).fetchone()
        db.execute("UPDATE changes SET request_hash = ? WHERE seq = ?", (item_digest, seq))
        events.append({"operation_id": key, **stored_event(row)})

    def add_goal(task, raw, target=None, *, convert=False):
        goal = {"kind": "GOAL", "details": raw,
                "refs": [{"type": "USER_CONFIRMATION", "note": "用户已确认展示内容"}]}
        if target is not None:
            goal["replaces_id"] = target
        saved = add_record(db, "TASK", task, actor, goal, [], at, structured_goal=True, convert_legacy=convert)
        if saved:
            records.append(actual_record_links(db, saved["record_id"]))
            targets.append({"type": "GOAL", "action": "correct" if target else "add", "target": target})

    if action == "task-create":
        current_candidates = inspect_candidates(
            db, project, array_value(request.get("evidence", []), "evidence"),
            entry_evidence_ids=array_value(request.get("entry_evidence", []), "entry_evidence"),
        )
        if current_candidates["snapshot_digest"] != string_field(request, "snapshot_digest"):
            raise WorklogError("candidate_snapshot_changed", "Read the complete task candidates again before creating.")
        goal = goal_definition(request["goal"])
        task_fields = {key: request[key] for key in ("title", "priority", "tags") if key in request}
        task_id, _ = create_task(db, task_fields, at)
        task = task_row(db, task_id)
        event_id = event_prefix + "create"
        event = append_change(db, "task-create", event_id, item_digest, at, task_id,
                              include_tags="tags" in request)
        remember_event(event["seq"], event_id)
        add_goal(task, goal)
        aliases, saved = {}, []
        for raw in array_value(request.get("records", []), "records"):
            normalized = chat_record(db, "TASK", task_id, raw, aliases, "confirmed")
            check_external_record_evidence(path.parent.parent, ".", normalized, versions)
            if raw["action"] != "add":
                raise WorklogError("invalid_input", "A new task can only contain new initial records.")
            if "ref" in raw:
                name = string_field(raw, "ref")
                if name in aliases:
                    raise WorklogError("invalid_input", "Local record references must be unique.")
                aliases[name] = len(saved)
            result = add_record(db, "TASK", task, actor, normalized, saved, at)
            saved.append(result)
            records.append(actual_record_links(db, result["record_id"]))
            targets.append({"type": raw["type"], "action": "add", "target": None})
        if effective_blockers(db, task_id):
            event_id = event_prefix + "blockers"
            event = append_change(db, "task-blockers", event_id, item_digest, at, task_id)
            remember_event(event["seq"], event_id)
    elif action == "task-define":
        task, _ = source_for(db, "TASK", {**request, "task_id": request["task"]})
        task_id = task["task_id"]
        inspected = inspect(db, project, None, task_id=task_id)
        if definition_basis(inspected) != request["definition_basis"]:
            raise WorklogError("record_conflict", "The definition or a related decision changed.")
        add_goal(task, request["goal_patch"], request["goal_record_id"], convert=request.get("convert_legacy", False))
        for raw in array_value(request.get("decisions", []), "decisions"):
            raw = object_value(raw, "related decision")
            if raw.get("type") != "DECISION" or raw.get("action") not in ("add", "correct"):
                raise WorklogError("invalid_input", "Only related decisions can be included in the definition revision.")
            if "related_task_id" in raw and task_row(db, raw["related_task_id"], allow_number=True)["task_id"] != task_id:
                raise WorklogError("invalid_input", "The project decision must reference this same task.")
            scope = "PROJECT" if "related_task_id" in raw else "TASK"
            target_task = task_id if scope == "TASK" else None
            if scope == "PROJECT" and raw.get("action") == "correct" and (
                find_record(db, string_field(raw, "target"))["related_task_id"] != task_id
            ):
                raise WorklogError("invalid_input", "The original project decision is linked to a different task.")
            normalized = chat_record(db, scope, target_task, raw, {}, "confirmed")
            check_external_record_evidence(path.parent.parent, ".", normalized, versions)
            result = add_record(db, scope, task if target_task else None, actor, normalized, [], at)
            records.append(actual_record_links(db, result["record_id"]))
            targets.append({"type": "DECISION", "action": raw["action"], "target": raw.get("target"),
                            "scope": scope, "task_id": target_task, "related_task_id": task_id if scope == "PROJECT" else None})
    else:
        task = task_row(db, string_field(request, "task"), allow_number=True)
        event_id = event_prefix + action
        args = {key: request[key] for key in ("expected_revision", "completed_scope", "evidence",
                                             "todo_dispositions", "reason", "priority", "tags") if key in request}
        if action == "task-reopen" and "evidence" in args:
            refs = array_value(args["evidence"], "evidence")
            args["evidence"] = [{"type": "USER_CONFIRMATION", "note": "用户明确要求重开"}
                                if isinstance(ref, dict) and ref.get("type") == "USER_CONFIRMATION" else ref
                                for ref in refs]
        result = write_request(db, project, action, {**args, "task_id": task["task_id"], "operation_id": event_id,
                              "project_id": project["project_id"], "data_generation": project["data_generation"]})
        remember_event(result["seq"], event_id)
    if not records and not events:
        raise WorklogError("invalid_input", "No task change was requested.")
    return store_chat_result(db, project, "TASK", task, source, operation, digest, delegation,
                             1, 1, item, records, targets, events, at)
