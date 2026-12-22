#!/usr/bin/env python3
"""Run workLog commands using a JSON request on stdin and a JSON reply on stdout."""

import argparse
from contextlib import ExitStack, closing
import json
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import sys

# Direct invocations of the installed CLI must not create Python cache files.
if __name__ == "__main__":
    sys.dont_write_bytecode = True

from worklog_context import array_value, choice, context, file_evidence, inspect, record, record_get
import worklog_followup

from worklog_store import (
    CAPABILITIES, PROTOCOL_VERSION, TAG_COMMANDS, TASK_LIFECYCLE_WRITES, TASK_PRIORITIES, WorklogError,
    connect, initialize, json_text, metadata, project_db, read_request, require_fields, require_project,
    string_field, task_row, unique_keys, write_request,
)
from worklog_projects import (
    list_projects, move_project, read_identity, register_new_project, register_project, remove_project,
)
from worklog_release import VERSION_MANIFEST, check_update, parse_version, product_version, read_release_metadata
from worklog_update_guard import business_write, require_business_writes_enabled
from worklog_upgrade import backup, project_migration_candidates, restore, upgrade, upgrade_registered_project
from worklog_summaries import summaries
from worklog_weekly import read_settings

WRITES = ("task-create", *TASK_LIFECYCLE_WRITES, "task-set-priority", *TAG_COMMANDS, "record")
RELAY_HISTORY = ("claim", "checkpoint", "handoff")
LEGACY_LOOKUPS = (*WRITES, *RELAY_HISTORY, "record-automatic")
CHAT_READS = ("project_list", "project_get", "followup_get", "task_list", "task_get", "record_list", "record_get",
              "work_overview", "report_get", "operation_get", "memory_locate", "memory_context", "entry_get")
MEMORY_CHAT_READS = ("memory_locate", "memory_context", "entry_get")
MEMORY_COMMANDS = ("memory-settings", "memory-configure", "memory-check", "memory-context")
CHAT_WRITES = ("project_create", "project_registry", "followup_configure", "followup_set", "task_create",
               "task_define", "task_status", "task_archive", "task_classify", "record_write")
CHAT_COMMANDS = (*CHAT_READS, *CHAT_WRITES, "report_configure")

EXIT_CODES = {
    "invalid_input": 2, "invalid_project_path": 2,
    "not_initialized": 3, "task_not_found": 3, "entry_not_found": 3, "record_not_found": 3,
    "already_initialized": 4, "claim_conflict": 4, "stale_run": 4, "revision_conflict": 4,
    "operation_conflict": 4, "project_mismatch": 4, "generation_mismatch": 4, "cursor_ahead": 4,
    "backup_exists": 4, "already_upgraded": 4, "invalid_backup": 4,
    "upgrade_required": 4, "record_conflict": 4, "cursor_stale": 4,
    "task_state_conflict": 4, "invalid_evidence": 4, "task_blocked": 4,
    "incomplete_candidates": 4, "invalid_database": 4,
    "todo_disposition_required": 4,
    "project_not_registered": 3, "invalid_registry": 4, "project_registration_failed": 4,
    "followup_setup_failed": 4, "invalid_followup_config": 4, "invalid_followup_instructions": 4,
    "invalid_followup_source": 4, "followup_not_authorized": 4, "confirmation_required": 4,
    "work_directory_changed": 4,
    "invalid_proposal_store": 4, "proposal_stale": 4, "proposal_state_changed": 4,
    "invalid_confirmation": 4, "proposal_not_found": 3, "candidate_snapshot_changed": 4,
    "operation_not_sent": 4, "operation_cancelled": 4, "operation_not_committed": 4,
    "operation_evidence_damaged": 4, "operation_result_unknown": 4,
    "invalid_restore_state": 4, "project_restoring": 4, "restore_version_changed": 4, "project_file_changed": 4,
    "update_verification_pending": 4, "migration_failed": 4, "database_busy": 5,
    "stale_memory": 4, "stale_memory_run": 4,
}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise WorklogError("invalid_input", message)


def arguments(argv):
    parser = Parser(description=__doc__)
    parser.add_argument("--chat", action="store_true", help="use the public chat interface")
    parser.add_argument("--project", help="existing project directory (default: current directory)")
    parser.add_argument("--version", action="version", version=f"workLog CLI protocol {PROTOCOL_VERSION}")
    parser.add_argument("--restore-version", help="current project restore version for a new original CLI write")
    parser.add_argument("--protocol-version", choices=(PROTOCOL_VERSION,),
                        help=f"explicitly select the public read protocol (default: {PROTOCOL_VERSION})")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in (*WRITES, *RELAY_HISTORY, "identity", "snapshot"):
        commands.add_parser(command)
    for command in CHAT_COMMANDS:
        commands.add_parser(command).add_argument("--request-json")
    record_command = commands.choices["record"]
    record_command.add_argument("--automatic", action="store_true", help="use local automatic follow-up permission")
    record_command.add_argument("--work-dir", help="exact session work root for automatic follow-up")
    init = commands.add_parser("init")
    init.add_argument("--enable-followup", action="store_true", help="authorize local automatic follow-up")
    followup = commands.add_parser("followup").add_subparsers(dest="followup_command", required=True)
    for name in ("preview", "apply", "status", "memory-preview", "memory-apply"):
        followup.add_parser(name).add_argument("--work-dir", required=True)
    followup.add_parser("disable")
    for name in ("apply", "disable", "memory-apply"):
        followup.choices[name].add_argument("--project-id", required=True)
        followup.choices[name].add_argument("--data-generation", required=True)
    followup.choices["apply"].add_argument("--write-instructions", action="store_true")
    followup.choices["apply"].add_argument("--enable", action="store_true")
    commands.add_parser("memory-settings", help="read the current user's memory settings")
    memory_configure = commands.add_parser(
        "memory-configure", help="save memory settings for Codex, DSH or OpenCode",
        description="Set backend, model or reasoning. Use JSON null to follow the Agent default.",
    )
    memory_configure.add_argument("--request-json")
    commands.add_parser("memory-check", help="check for pending project and global memory updates")
    commands.add_parser("memory-context", help="read matching context in the explicitly selected project").add_argument("--request-json")
    commands.add_parser("release-version", help="read the installed CLI and Skill release version")
    commands.add_parser("weekly-settings", help="read effective Dashboard weekly snapshot settings")
    commands.add_parser("check-update", help="check GitHub Releases for a CLI and Skill update")
    backup_command = commands.add_parser("backup")
    backup_command.add_argument("--output", required=True)
    backup_command.add_argument("--project-id", help="verify the selected project's identity")
    upgrade_command = commands.add_parser("upgrade")
    upgrade_command.add_argument("--backup", required=True)
    upgrade_command.add_argument("--project-id", help="verify the selected project's identity")
    commands.add_parser("project-migrations", help="list registered project databases that need migration")
    migration = commands.add_parser("migrate-project", help="back up and migrate one confirmed registered project")
    migration.add_argument("--project-id", required=True)
    migration.add_argument("--data-generation", required=True)
    migration.add_argument("--schema-version", type=int, required=True)
    migration.add_argument("--target-schema", type=int, required=True)
    migration.add_argument("--confirm", action="store_true", help="confirm the listed project and schema migration")
    recovery = commands.add_parser("restore", help="restore one project from a verified separate backup")
    recovery.add_argument("--backup", required=True)
    recovery.add_argument("--project-id", required=True)
    recovery.add_argument("--data-generation", required=True)
    commands.add_parser("restore-status", help="read the project-wide restore status and version")
    registry = commands.add_parser("projects").add_subparsers(dest="projects_command", required=True)
    registry.add_parser("list")
    registry.add_parser("register")
    move = registry.add_parser("move")
    move.add_argument("--from", dest="previous_project", required=True)
    move.add_argument("--project-id", required=True)
    registry.add_parser("remove").add_argument("--project-id", required=True)
    commands.add_parser("task-get").add_argument("task", help="task ID or T001-style number")
    commands.add_parser("entry-get").add_argument("entry_id")
    commands.add_parser("context").add_argument("--task")
    inspect_command = commands.add_parser("inspect", help="read complete attribution candidates or exact evidence")
    inspect_command.add_argument("--task", help="task UUID for a directed read")
    inspect_command.add_argument("--record", action="append", default=[], help="read a context record by ID")
    inspect_command.add_argument("--evidence", action="append", default=[],
                                 help="include a context record ID in the complete candidate snapshot")
    inspect_command.add_argument("--entry-evidence", action="append", default=[],
                                 help="include a legacy entry ID in the complete candidate snapshot")
    lookup = commands.add_parser("lookup", help="verify an original historical operation")
    lookup.add_argument("--legacy-command", choices=LEGACY_LOOKUPS, required=True)
    commands.add_parser("record-get").add_argument("record_id")
    summary = commands.add_parser("summaries")
    summary.add_argument("--type", choices=("task", "record"), required=True)
    summary.add_argument("--task")
    summary.add_argument("--status")
    summary.add_argument("--display-status")
    summary.add_argument("--view", choices=("pending", "archived"))
    summary.add_argument("--priority", choices=TASK_PRIORITIES)
    summary.add_argument("--tag", action="append", help="match any of the supplied full tag names")
    summary.add_argument("--kind")
    summary.add_argument("--recorded-from")
    summary.add_argument("--recorded-before")
    summary.add_argument("--blocked", action="store_true")
    summary.add_argument("--cursor")
    summary.add_argument("--limit", type=int, default=100)
    changes = commands.add_parser("changes")
    changes.add_argument("--project-id", required=True)
    changes.add_argument("--data-generation", required=True)
    changes.add_argument("--after", type=int, required=True)
    changes.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    if args.protocol_version is not None and args.command not in CAPABILITIES:
        parser.error("Protocol 2.0 is available only for public read commands.")
    if (args.command == "inspect" and (args.evidence or args.entry_evidence)
            and (args.task is not None or args.record)):
        parser.error("Use --evidence and --entry-evidence with the complete candidate read.")
    if args.command == "followup":
        if args.followup_command != "status" and not args.project:
            parser.error("Select --project explicitly before the followup command.")
        return args
    if args.command == "memory-context" and not args.project:
        parser.error("Select --project explicitly before memory-context.")
    if args.command in MEMORY_COMMANDS and args.command != "memory-context" and args.project is not None:
        parser.error("Memory settings and checks apply to the current user. Omit --project.")
    if args.command == "record":
        if args.automatic and (not args.project or not args.work_dir):
            parser.error("Select --project and --work-dir explicitly for automatic records.")
        if not args.automatic and args.work_dir is not None:
            parser.error("Use --work-dir with --automatic.")
    if args.project is None and args.command not in CHAT_COMMANDS:
        args.project = "."
    return args


def request_json(inline=None, *, empty=False):
    try:
        raw = sys.stdin.buffer.read().decode("utf-8") if inline is None else inline
        request = {} if empty and not raw.strip() else json.loads(raw, object_pairs_hook=unique_keys)
        if not isinstance(request, dict):
            raise ValueError("Expected a JSON object.")
        # Reject invalid Unicode and non-JSON numeric values before opening a write transaction.
        json_text(request).encode("utf-8")
        return request
    except (ValueError, RecursionError) as exc:
        location = "on stdin" if inline is None else "in --request-json"
        raise WorklogError("invalid_input", f"Expected one valid UTF-8 JSON object {location}.") from exc


def chat_file_versions(path, requested):
    files = array_value(requested, "files")
    if any(not isinstance(relative, str) for relative in files):
        raise WorklogError("invalid_input", "File evidence paths must be strings.")
    return {relative: file_evidence(path.parent.parent, relative)[0] for relative in set(files)}


def chat_request(args):
    from worklog_submission import lookup_chat_operation, submit_chat_records

    command = args.command
    request = request_json(args.request_json, empty=command in CHAT_READS)
    writing = command in CHAT_WRITES or command == "report_configure" and request.get("action") == "set"
    try:
        source = worklog_followup.chat_provenance()
    except WorklogError as failure:
        if writing:
            return None, {"status": "unsaved_draft", "reason": failure.code, "message": str(failure)}
        source = None
    if writing and not args.chat:
        raise WorklogError("invalid_followup_source", "Pass --chat for all chat operations.")
    if command in MEMORY_CHAT_READS and not args.chat:
        raise WorklogError("invalid_followup_source", "Pass --chat for memory chat reads.")
    if command == "memory_locate":
        from worklog_memory_query import locate_projects

        if args.project is not None:
            raise WorklogError("invalid_input", "Omit --project to locate a project; use the current bound directory to read it.")
        return None, locate_projects(request)
    if command == "record_write":
        return submit_chat_records(args.project, ".", source, request)
    if command == "project_create":
        require_fields(request, ("name", "authorization"), ())
        choice(request, "authorization", ("explicit_request", "confirmed"))
        if args.project is None:
            raise WorklogError("invalid_input", "Select the project directory explicitly.")
        path = project_db(args.project)
        with business_write():
            project, result = initialize(path, {"name": request["name"]})
            try:
                registration = register_project(path.parent.parent)
            except (OSError, sqlite3.Error, WorklogError) as failure:
                registration = {"status": "failed", "message": str(failure)}
        return project, {**result, "registration": registration}
    if command == "followup_get":
        require_fields(request, ())
        with worklog_followup.config_transaction() as config:
            project, state = worklog_followup.status_in_config(config, ".")
            if project is not None:
                _, _, path = worklog_followup.chat_project(config, ".", args.project)
                if source is not None:
                    state["read_token"] = worklog_followup.chat_versions(config, state, path, project, source)
            return project, {**state, "source": source}
    if command == "followup_configure":
        require_fields(request, ("authorization", "project_id", "data_generation"), ("previous_binding",))
        choice(request, "authorization", ("confirmed",))
        if args.project is None:
            raise WorklogError("invalid_input", "Provide the confirmed management project path using --project.")
        previous = request.get("previous_binding")
        if previous is not None:
            from worklog_context import object_value

            previous = object_value(previous, "previous binding")
            require_fields(previous, ("path", "project_id", "data_generation"))
            previous = tuple(string_field(previous, key) for key in ("path", "project_id", "data_generation"))
        return worklog_followup.apply(args.project, ".", string_field(request, "project_id"),
                                      string_field(request, "data_generation"),
                                      write_instructions=True, enable=False, replace_binding=previous)
    if command == "project_registry":
        require_fields(request, ("action", "authorization"), ("previous_path", "project_id"))
        choice(request, "authorization", ("explicit_request", "confirmed"))
        action = choice(request, "action", ("add", "move", "remove"))
        if args.project is None:
            raise WorklogError("invalid_input", "Provide the exact project directory using --project.")
        with business_write():
            if action == "add":
                return None, register_project(args.project)
            if "project_id" not in request:
                raise WorklogError("invalid_input", "Provide the project_id of the existing registration.")
            project_id = string_field(request, "project_id")
            previous = string_field(request, "previous_path") if "previous_path" in request else args.project
            bindings = worklog_followup.affected_bindings(previous, project_id)
            if action == "move":
                result = move_project(previous, args.project, project_id)
            else:
                result = remove_project(args.project, project_id)
            return None, {**result, "affected_bindings": bindings}
    with worklog_followup.config_transaction() as config:
        project, state, path = worklog_followup.chat_project(config, ".", args.project)
        file_id = worklog_followup.database_file_id(path)
        restored = worklog_followup.read_restore_version(path, project)
        if source is not None:
            token = worklog_followup.chat_versions(config, state, path, project, source)
        else:
            token = None
    if writing:
        if command == "followup_set":
            require_fields(request, ("enabled", "authorization"))
            if type(request["enabled"]) is not bool:
                raise WorklogError("invalid_input", "enabled must be a boolean.")
            root = str(path.parent.parent)
            if request["enabled"]:
                choice(request, "authorization", ("confirmed",))
                return worklog_followup.apply(root, ".", project["project_id"], project["data_generation"],
                                              write_instructions=False, enable=True)
            choice(request, "authorization", ("explicit_request", "confirmed"))
            return worklog_followup.disable(root, project["project_id"], project["data_generation"])
        if command == "report_configure":
            raise WorklogError("followup_not_authorized", "Report settings require global configuration permission.")
        from worklog_submission import submit_chat_task
        return submit_chat_task(command, path, project, source, request)
    if command in ("project_get", "project_list"):
        require_fields(request, (), ("files",) if command == "project_get" else ())
        from worklog_projects import registered_projects, registry_path

        entries = registered_projects(registry_path(), project_id=project["project_id"])
        status = next((item["status"] for item in entries if item["path"] == str(path.parent.parent)), "unregistered")
        result = {**state["project"], "work_dir": state["work_dir"], "registration_status": status}
        return project, ({"projects": [result], "source": source} if command == "project_list"
                         else {**result, "source": source, "read_token": token,
                               "file_versions": chat_file_versions(path, request.get("files", []))})
    if command == "report_get":
        from worklog_weekly import get_report
    if command == "work_overview":
        from worklog_summaries import overview_counts

    with closing(connect(path, "ro")) as db, db:
        db.execute("BEGIN")
        current = metadata(db)
        require_project(current, project["project_id"], project["data_generation"])
        worklog_followup.require_database_target(path, current, file_id, restored)
        if command == "operation_get":
            return current, lookup_chat_operation(db, current, request)
        if command == "memory_context":
            from worklog_memory_query import query_context

            return current, query_context(db, current, path.parent.parent, request)
        if command == "entry_get":
            require_fields(request, ("entry_id",))
            return current, read_request(db, current, "entry-get",
                                         SimpleNamespace(entry_id=string_field(request, "entry_id")))
        if command == "record_get":
            require_fields(request, ("record_id",))
            return current, record_get(db, string_field(request, "record_id"), path.parent.parent)
        if command == "task_get":
            require_fields(request, ("task",), ("files",))
            files = chat_file_versions(path, request.get("files", []))
            task = task_row(db, string_field(request, "task"), allow_number=True)
            result = inspect(db, current, path.parent.parent, task_id=task["task_id"])
            return current, {**result, "context": context(db, current, task["task_id"], path.parent.parent),
                             "read_token": token, "source": source, "file_versions": files}
        if command == "task_list" and request.get("purpose") == "attribution":
            require_fields(request, ("purpose",), ("evidence", "entry_evidence"))
            result = inspect(db, current, path.parent.parent, evidence_ids=request.get("evidence", ()),
                             entry_evidence_ids=request.get("entry_evidence", ()))
            return current, {**result, "read_token": token, "source": source}
        if command in ("task_list", "record_list"):
            common = {"task": None, "status": None, "cursor": None, "limit": 100}
            task_filters = {"display_status": None, "view": None, "priority": None, "tag": [], "blocked": False}
            record_filters = {"kind": None, "scope": None, "recorded_from": None, "recorded_before": None}
            filters = task_filters if command == "task_list" else record_filters
            require_fields(request, (), (*common, *filters))
            options = SimpleNamespace(type="task" if command == "task_list" else "record",
                                      **{**common, **task_filters, **record_filters, **request})
            return current, {**summaries(db, current, options), "read_token": token, "source": source}
        if command == "work_overview":
            require_fields(request, ())
            from worklog_projects import registered_projects, registry_path

            entries = registered_projects(registry_path(), project_id=current["project_id"])
            if any(entry["status"] == "duplicate_project" for entry in entries):
                return current, {"status": "unmeasured", "reason": "duplicate_project"}
            return current, {"status": "measured", **overview_counts(db)}
        if command == "report_get":
            require_fields(request, ("type",), ("period",))
            return current, get_report(choice(request, "type", ("daily", "weekly")), request.get("period"),
                                       project_ids={current["project_id"]})
        if command == "report_configure":
            raise WorklogError("followup_not_authorized", "Report settings require global configuration permission.")
    raise WorklogError("invalid_input", "Unknown chat command.")

def execute(args):
    command = args.command
    if command in CHAT_COMMANDS:
        return chat_request(args)
    if getattr(args, "chat", False) and command not in ("release-version", "check-update"):
        raise WorklogError("invalid_followup_source", "Use the public chat commands after --chat.")
    if command in {"release-version", "check-update"}:
        cli_path = Path(__file__).resolve()
        release_metadata = read_release_metadata(cli_path.with_name(VERSION_MANIFEST)) or {}
        installed_version = release_metadata.get("version")
        if not parse_version(installed_version):
            installed_version = None
        installed_product = product_version(release_metadata)
        identity = ({"product_version": installed_product, "delivery_profile": release_metadata["deliveryProfile"]}
                    if installed_product else {})
        if command == "release-version":
            return None, {
                "command": command,
                "release_version": installed_version,
                **identity,
                "cli_path": str(cli_path),
                "status": "recognized" if installed_version else "unknown",
                "message": None if installed_version else "无法识别",
            }
        if installed_product and release_metadata["deliveryProfile"] == "local-test":
            result = {"installed_version": installed_product, "latest_version": None, "status": "unknown",
                      "release_url": None, "error": "本地测试包固定在指定交付批次。请从同一批候选资料核对版本。"}
        elif installed_product:
            result = check_update("product", installed_product)
        else:
            result = check_update("cli", installed_version)
        if installed_product:
            result.update(identity, release_version=installed_version)
        result["installed_version_label"] = result["installed_version"] or "无法识别"
        result["status_label"] = {
            "update_available": "有更新",
            "up_to_date": "已是最新版本",
            "ahead": "本机版本较新",
            "unknown": "无法判断",
        }[result["status"]]
        return None, result
    if command in {"project-migrations", "migrate-project"}:
        if worklog_followup.chat_source() is not None:
            raise WorklogError("confirmation_required", "Use an independent manual CLI for project migrations.")
        if command == "project-migrations":
            return None, project_migration_candidates(Path.home())
        if not args.project or not args.confirm:
            raise WorklogError("confirmation_required", "Supply the confirmed project path and --confirm.")
        response = upgrade_registered_project(
            Path.home(), args.project, args.project_id, args.data_generation, args.schema_version,
            args.target_schema, expected_restore_version=args.restore_version,
        )
        if response["state"] != "upgraded":
            code = "confirmation_required" if response["state"] == "confirmation_required" else "migration_failed"
            raise WorklogError(code, response["message"], **{key: value for key, value in response.items() if key != "message"})
        return None, response
    manual_writes = (*WRITES, "init")
    private_reads = ("context", "inspect", "record-get", "summaries", "weekly-settings")
    if (command in (*manual_writes, *private_reads) or command in ("projects", "followup")):
        if worklog_followup.chat_source() is not None:
            raise WorklogError("invalid_followup_source", "Use the public --chat entry for host business operations.")
    if command in MEMORY_COMMANDS and worklog_followup.chat_source() is not None:
        raise WorklogError("invalid_followup_source", "Use public memory reads via --chat, or an independent local CLI for configuration.")
    if command in ("memory-settings", "memory-configure", "memory-check"):
        from worklog_memory_runtime import read_memory_settings, run_memory_check, save_memory_settings

        if command == "memory-settings":
            return None, read_memory_settings()
        if command == "memory-configure":
            return None, save_memory_settings(request_json(args.request_json))
        return None, run_memory_check()
    if command == "weekly-settings":
        settings, zone = read_settings()
        return None, {"settings": settings, "effective_timezone": zone.key}
    if command == "projects":
        if args.projects_command == "list":
            return None, list_projects()
        with business_write():
            if args.projects_command == "register":
                return None, register_project(args.project)
            if args.projects_command == "move":
                return None, move_project(args.previous_project, args.project, args.project_id)
            return None, remove_project(args.project, args.project_id)
    if command == "followup":
        if args.followup_command == "status":
            return worklog_followup.status(args.work_dir, project_path=args.project)
        if args.followup_command == "preview":
            return worklog_followup.preview(args.project, args.work_dir)
        if args.followup_command == "memory-preview":
            return worklog_followup.memory_preview(args.project, args.work_dir)
        if args.followup_command == "memory-apply":
            return worklog_followup.memory_apply(args.project, args.work_dir, args.project_id, args.data_generation)
        if args.followup_command == "disable":
            return worklog_followup.disable(args.project, args.project_id, args.data_generation)
        return worklog_followup.apply(args.project, args.work_dir, args.project_id, args.data_generation,
                                     write_instructions=args.write_instructions, enable=args.enable)
    writing = command in WRITES
    if command == "lookup":
        from worklog_submission import lookup_legacy

        source = worklog_followup.chat_source()
        return lookup_legacy(args.project, ".", source, args.legacy_command, request_json(),
                             manual_replay=source is None)
    if command in RELAY_HISTORY:
        from worklog_submission import lookup_legacy

        source = worklog_followup.chat_source()
        previous = lookup_legacy(args.project, ".", source, command, request_json(), required=False,
                                 manual_replay=source is None)
        if previous is not None:
            return previous
        raise WorklogError("operation_result_unknown", "There is no saved relay result for this original request.")
    if writing:
        if command == "record" and args.automatic:
            raise WorklogError("invalid_followup_source", "Automatic chat records use --chat record_write.")
        request = request_json()
        from worklog_submission import legacy_result, lookup_legacy

        historical = lookup_legacy(args.project, ".", None, command, request, required=False, manual_replay=True)
        if historical is not None:
            return historical
        require_business_writes_enabled()
    path = project_db(args.project)
    if command == "init":
        with business_write():
            project, result = initialize(path, request_json(), on_create=register_new_project)
            root = str(path.parent.parent)
            worklog_followup.apply(root, root, project["project_id"], project["data_generation"],
                                  write_instructions=True, enable=args.enable_followup)
        return project, result
    if not path.is_file():
        raise WorklogError("not_initialized", "No workLog database at the supplied project location.")
    if command == "backup":
        return backup(path, args.output, expected_id=getattr(args, "project_id", None))
    if command == "upgrade":
        if worklog_followup.chat_source() is not None:
            raise WorklogError("confirmation_required", "Upgrade the project from an independent manual CLI.")
        return upgrade(path, args.backup, expected_id=getattr(args, "project_id", None),
                       expected_restore_version=getattr(args, "restore_version", None))
    if command == "restore":
        if worklog_followup.chat_source() is not None:
            raise WorklogError("confirmation_required", "Restore the project from an independent manual CLI.")
        return restore(path, args.backup, expected_id=args.project_id, expected_generation=args.data_generation,
                       expected_restore_version=args.restore_version)
    if writing:
        file_id = worklog_followup.database_file_id(path)
        restored_version = worklog_followup.read_restore_version(path, read_identity(args.project))
        worklog_followup.require_restore_authority(restored_version, args.restore_version)
    with ExitStack() as update_guard, closing(connect(path, "rw" if writing else "ro")) as db, db:
        db.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        project = metadata(db)
        if writing:
            update_guard.enter_context(business_write())
            worklog_followup.require_database_target(path, project, file_id, restored_version)
            historical = legacy_result(db, project, command, request, None, manual_replay=True)
            if historical is not None:
                return project, historical
            if command == "record":
                result = record(db, project, request)
            else:
                result = write_request(db, project, command, request)
            worklog_followup.require_database_file(path, file_id)
            return project, result
        if command == "restore-status":
            marker = worklog_followup.read_restore_state(path, project)
            return project, (marker if marker is not None else {"state": "initial", "restore_version": None})
        if command == "context":
            return project, context(db, project, args.task, path.parent.parent)
        if command == "memory-context":
            from worklog_memory_query import query_context

            return project, query_context(db, project, path.parent.parent,
                                          request_json(args.request_json, empty=True))
        if command == "inspect":
            return project, inspect(db, project, path.parent.parent, task_id=args.task,
                                    record_ids=args.record, evidence_ids=args.evidence, entry_evidence_ids=args.entry_evidence)
        if command == "record-get":
            return project, record_get(db, args.record_id, path.parent.parent)
        if command == "summaries":
            return project, summaries(db, project, args)
        return project, read_request(db, project, command, args)


def error_reply(error):
    print(json_text({"ok": False, "error": {
        "code": error.code, "message": str(error), "details": error.details,
    }}))
    return EXIT_CODES.get(error.code, 6)


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        args = arguments(argv)
        project, result = execute(args)
    except WorklogError as error:
        return error_reply(error)
    except sqlite3.Error as error:
        if str(error).startswith(("database is locked", "database table is locked", "database schema is locked")):
            return error_reply(WorklogError("database_busy", "Database lock timed out. Retry the request."))
        return error_reply(WorklogError("storage_error", "SQLite operation failed.", reason=str(error)))
    except OSError as error:
        return error_reply(WorklogError("storage_error", "Local file operation failed.", reason=str(error)))
    envelope = {"ok": True, "protocol_version": PROTOCOL_VERSION, "result": result}
    if project is not None:
        envelope.update(project_id=project["project_id"], data_generation=project["data_generation"])
    print(json_text(envelope))
    return 0


if __name__ == "__main__":
    sys.exit(main())
