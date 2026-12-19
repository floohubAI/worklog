"""Shared workLog panel tool definitions and dispatch."""

import re

import worklog_update
from material_actions import access_material
from project_panel import READ_ERRORS, PanelError, read_handoff, read_history, task_reader, task_sections, unavailable
from task_actions import ACTION_FIELDS, action_unavailable, blocker_options, completion_options, mutate_task
from worklog_schedule import SCHEDULE_ERRORS
from worklog_store import WorklogError
from worklog_weekly import REPORT_DEFAULTS, read_report_settings, save_report_settings


def app_tool(name, title, description, properties, *, open_world=False, project=False, write=False):
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": {
            "type": "object", "required": list(properties),
            "properties": {**properties, **({"projectId": IDENTIFIER} if project else {})},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": not write, "openWorldHint": open_world},
        "_meta": {"ui": {"visibility": ["app"]}},
    }


IDENTIFIER = {"type": "string", "minLength": 1, "maxLength": 128}
HANDOFF = app_tool(
    "read_worklog_codex_handoff", "读取交接原文", "按侧栏当前任务读取该任务的最近一次交接原文。",
    {"taskId": IDENTIFIER, "entryId": IDENTIFIER}, project=True,
)
SECTIONS = app_tool(
    "read_worklog_task_sections", "读取待办和历史", "读取当前任务的待办、历史摘要和资料汇总。",
    {"taskId": IDENTIFIER}, project=True,
)
HISTORY = app_tool(
    "read_worklog_history", "读取历史原文", "读取当前任务中的一条历史记录及其中的资料地址位置。",
    {"taskId": IDENTIFIER, "source": {"type": "string", "enum": ["entry", "record", "change"]},
     "recordId": IDENTIFIER}, project=True,
)
MATERIAL = app_tool(
    "access_worklog_material", "打开历史资料或复制原路径", "按当前任务历史原文中的位置打开资料或复制文件的原路径。",
    {"action": {"type": "string", "enum": ["open", "copy-path"]}, "dataGeneration": IDENTIFIER,
     "taskId": IDENTIFIER, "source": {"type": "string", "enum": ["entry", "record", "change"]},
     "recordId": IDENTIFIER, "field": {"type": "string", "enum": ["body", "nextStep"]},
     "start": {"type": "integer", "minimum": 0}, "end": {"type": "integer", "minimum": 1}},
    open_world=True, project=True, write=True,
)
COMPLETION = app_tool(
    "read_worklog_completion_options", "读取完成任务的依据与待办", "读取任务的可用完成依据及开放事项。",
    {"taskId": IDENTIFIER, "expectedRevision": {"type": "integer", "minimum": 1}}, project=True,
)
BLOCKERS = app_tool(
    "read_worklog_blocker_options", "读取任务阻塞", "读取当前任务的生效阻塞。",
    {"taskId": IDENTIFIER, "expectedRevision": {"type": "integer", "minimum": 1}}, project=True,
)
MUTATE = app_tool(
    "mutate_worklog_task", "保存任务操作", "按项目和任务版本校验并保存用户提交的任务操作。",
    {"command": {"type": "string", "enum": list(ACTION_FIELDS)}, "request": {"type": "object"}},
    project=True, write=True,
)
MUTATE["inputSchema"]["properties"].update(
    mode={"type": "string", "enum": ["lookup"]}, originalTaskViewId=IDENTIFIER,
)
UPDATE_STATUS = app_tool(
    "read_worklog_update_status", "读取 workLog 更新状态", "读取已安装组件和保存的本机检查结果。", {},
)
UPDATE_CHECK = app_tool(
    "run_worklog_update_check", "检查 workLog 更新", "通过本机共用检查服务检查更新。",
    {"trigger": {"type": "string", "enum": ["auto", "manual"]}}, open_world=True, write=True,
)
UPDATE_AUTO = app_tool(
    "set_worklog_update_auto", "设置 workLog 自动检查更新", "设置本机共用的更新检查开关。",
    {"enabled": {"type": "boolean"}}, write=True,
)
REPORT_GROUP = {"type": "string", "enum": list(REPORT_DEFAULTS)}
REPORT_READ = app_tool(
    "read_worklog_report_settings", "读取报表设置", "在 Dashboard 读取指定报表的当前配置。",
    {"group": REPORT_GROUP},
)
REPORT_SAVE = app_tool(
    "save_worklog_report_settings", "保存报表设置", "在 Dashboard 保存并读回指定报表的配置。",
    {"group": REPORT_GROUP, "settings": {"type": "object"}}, write=True,
)
REPORT_TOOLS = {tool["name"]: tool for tool in (REPORT_READ, REPORT_SAVE)}


def valid_arguments(tool, arguments):
    schema = tool["inputSchema"]
    properties = schema["properties"]
    if not isinstance(arguments, dict) or not set(schema.get("required", ())) <= arguments.keys() <= properties.keys():
        return False
    for key, value in arguments.items():
        check = properties[key]
        if check["type"] == "string" and (
            not isinstance(value, str) or not 0 < len(value) <= 128 or value not in check.get("enum", (value,))
        ):
            return False
        if check["type"] == "integer" and (type(value) is not int or value < check["minimum"]):
            return False
        if check["type"] == "object" and not isinstance(value, dict):
            return False
        if check["type"] == "boolean" and type(value) is not bool:
            return False
    return True


TASK_TOOLS = {tool["name"]: tool for tool in (HANDOFF, SECTIONS, HISTORY, MATERIAL, COMPLETION, BLOCKERS, MUTATE)}
for task_tool in TASK_TOOLS.values():
    task_tool["inputSchema"]["properties"]["taskViewId"] = IDENTIFIER

UPDATE_TOOLS = {tool["name"]: tool for tool in (UPDATE_STATUS, UPDATE_CHECK, UPDATE_AUTO)}


def run_report_tool(tool, arguments):
    if not valid_arguments(tool, arguments):
        raise PanelError("报表设置请求无效。", "invalid_input")
    group = arguments["group"]
    try:
        if tool is REPORT_SAVE:
            settings = save_report_settings(group, arguments["settings"])
        else:
            settings, _ = read_report_settings(group)
    except WorklogError as error:
        raise PanelError(str(error), error.code) from None
    return {"state": "ready", "group": group, "settings": settings}


def update_panel_snapshot(result):
    rows = []
    for row in result["installations"]:
        success = row.get("last_success") or {}
        message = None
        if row["status"] == "failed":
            reason = row.get("message") or ""
            message = (reason if isinstance(reason, str)
                       and re.fullmatch(r"查询安装渠道失败（HTTP [0-9]{3}）。", reason)
                       else "无法读取安装渠道的更新信息。")
        elif row["status"] == "locked":
            message = "当前安装固定在指定版本或 Git 引用。"
        rows.append({
            "installation_id": row["installation_id"],
            "component": row["component"],
            "installed_version": row["installed_version"],
            "target_version": (row.get("target") or {}).get("version"),
            "status": row["status"],
            "message": message,
            "last_success_at": success.get("at"),
            "last_success_status": success.get("status"),
            "next_auto_check_at": row["next_auto_check_at"],
        })
    return {"state": result["state"], "auto_enabled": result["auto_enabled"], "installations": rows}


def run_update_tool(tool, arguments):
    try:
        if tool is UPDATE_AUTO:
            return worklog_update.set_auto(arguments["enabled"])
        result = worklog_update.check(arguments["trigger"]) if tool is UPDATE_CHECK else worklog_update.status()
        return update_panel_snapshot(result)
    except SCHEDULE_ERRORS:
        # Errors may contain local paths. Only return fields the panel can display.
        messages = {
            UPDATE_STATUS["name"]: "无法读取更新状态，请重试。",
            UPDATE_CHECK["name"]: "检查更新失败，请重试。",
            UPDATE_AUTO["name"]: "无法保存自动检查设置，请重试。",
        }
        current = {}
        if tool is UPDATE_CHECK:
            try:
                current = update_panel_snapshot(worklog_update.status())
            except SCHEDULE_ERRORS:
                pass
        return {**current, "state": "unavailable", "code": "update_unavailable",
                "message": messages[tool["name"]]}


def run_task_tool(tool, root, project, arguments, source, *, guard=None):
    if tool is MUTATE:
        request = arguments["request"]
        if guard is not None:
            request = {**request, "project_id": project[0], "data_generation": project[1]}
        return mutate_task(root, project, arguments["command"], request, source=source, guard=guard,
                           view_id=arguments.get("originalTaskViewId", arguments.get("taskViewId")), lookup=arguments.get("mode") == "lookup")
    task_id = arguments["taskId"]
    archived_completed = source[0].endswith("-dashboard")
    if tool is MATERIAL:
        return access_material(root, project, arguments, archived_completed=archived_completed)
    if tool is HANDOFF:
        return read_handoff(root, task_id, arguments["entryId"], project, exact=True,
                            archived_completed=archived_completed)
    if tool is SECTIONS:
        return task_sections(root, task_id, project, exact=True, archived_completed=archived_completed)
    if tool is HISTORY:
        return read_history(root, task_id, arguments["source"], arguments["recordId"], project, exact=True,
                            archived_completed=archived_completed, archived_history=True)
    with task_reader(root, task_id, project, exact=True) as (db, task, _root):
        if tool is BLOCKERS:
            return blocker_options(db, task, arguments["expectedRevision"])
        return completion_options(db, task, arguments["expectedRevision"])


def adapter_result(*, data=None, error=None, tool=None):
    if error is not None:
        if ((tool is COMPLETION and getattr(error, "code", None) == "revision_conflict")
                or (tool is BLOCKERS and not isinstance(error, PanelError))):
            data = action_unavailable(error)
        else:
            data = unavailable(error)
    return {"content": [], "structuredContent": data}
