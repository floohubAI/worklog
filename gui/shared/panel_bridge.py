#!/usr/bin/env python3
"""Serve the shared panel's named operations from a trusted desktop adapter."""

import json
from pathlib import Path
import sys

from panel_assets import BATCH_ERROR, RUNTIME_BATCH
from panel_tools import (
    MEMORY_TOOLS, MUTATE, READ_ERRORS, REPORT_TOOLS, TASK_TOOLS, UPDATE_TOOLS, PanelError, adapter_result,
    run_memory_tool, run_report_tool, run_task_tool, run_update_tool, valid_arguments,
)
from project_panel import (
    bind_task_view, close_panel_view, open_panel_view, read_panel_view, task_view_target,
    view_dashboard, view_panel_project,
)
from worklog_daily import dashboard_daily
from worklog_followup import chat_source
from worklog_store import WorklogError
from worklog_release import check_update, read_release_version
from worklog_schedule import register_schedule
from worklog_weekly import dashboard_weekly


CLIENTS = {"codex", "dsh", "opencode", "agy"}
DASHBOARD = "open_worklog_dashboard"
PROJECT = "open_worklog_codex_panel"
UPDATE = "check_worklog_update"


def read_binding(request, *, codex_adapter=False):
    if not isinstance(request, dict):
        raise PanelError("请求无效。", "invalid_input")
    if request.get("runtimeBatch") != RUNTIME_BATCH:
        raise PanelError(BATCH_ERROR, "runtime_batch_mismatch")
    client, surface, name = (request.get(key) for key in ("client", "surface", "name"))
    arguments = request.get("arguments")
    if (not isinstance(client, str) or client not in CLIENTS
            or (client == "codex" and not codex_adapter)
            or surface not in ("dashboard", "project") or not isinstance(name, str)
            or not isinstance(arguments, dict)):
        raise PanelError("请求无效。", "invalid_input")
    view_id = request.get("panelViewId")
    directory = request.get("directory")
    if not isinstance(view_id, str) or not view_id or len(view_id) > 128:
        raise PanelError("请重新打开 workLog 面板。", "stale_view")
    if directory is not None and (not isinstance(directory, str) or not Path(directory).is_absolute()):
        raise PanelError("项目目录无效。", "invalid_input")
    if surface == "dashboard" and directory is not None:
        raise PanelError("请从 Dashboard 打开报表设置。", "dashboard_required")
    source = (f"{client}-dashboard" if surface == "dashboard" else client, view_id)
    return name, arguments, Path(directory) if directory is not None else None, source


def require_panel_source(codex_adapter):
    if codex_adapter:
        return
    try:
        from_chat = chat_source()
    except WorklogError:
        from_chat = True
    if from_chat:
        raise PanelError("请从实际 workLog 面板执行任务操作。", "panel_required")


def call(request, *, codex_adapter=False):
    tool = None
    try:
        name, arguments, directory, source = read_binding(request, codex_adapter=codex_adapter)
        dashboard = request["surface"] == "dashboard"
        trusted_codex = codex_adapter and request["client"] == "codex"
        if name in {"worklog_panel_open", "worklog_panel_close"} and not arguments:
            require_panel_source(trusted_codex)
            if name == "worklog_panel_open":
                open_panel_view(source, directory)
            else:
                close_panel_view(source)
            return adapter_result(data={"state": "ready"})
        read_panel_view(source)
        if name == DASHBOARD and dashboard and not arguments:
            bindings = {}
            data = view_dashboard(weekly=dashboard_weekly(), daily=dashboard_daily(), bindings=bindings)
            if request["client"] in {"opencode", "dsh"}:
                data["schedule"] = register_schedule(request["client"])
            bind_task_view(data, bindings, source, dashboard=True)
        elif name == PROJECT and not dashboard and (
            not arguments or (arguments.keys() == {"projectId"} and isinstance(arguments["projectId"], str))
        ):
            data = view_panel_project(source, arguments.get("projectId"))
        elif name == UPDATE and arguments == {"component": "cli"}:
            manifest = Path(__file__).with_name("release-version.json")
            data = {"state": "ready", "component": "cli",
                    **check_update("cli", read_release_version(manifest))}
        elif name in MEMORY_TOOLS:
            require_panel_source(trusted_codex)
            tool = MEMORY_TOOLS[name]
            data = run_memory_tool(tool, arguments, source)
        elif name in REPORT_TOOLS:
            if not dashboard:
                raise PanelError("请从 Dashboard 打开报表设置。", "dashboard_required")
            data = run_report_tool(REPORT_TOOLS[name], arguments)
        elif name in UPDATE_TOOLS and valid_arguments(UPDATE_TOOLS[name], arguments):
            data = run_update_tool(UPDATE_TOOLS[name], arguments)
        else:
            tool = TASK_TOOLS.get(name)
            if tool is None or not valid_arguments(tool, arguments):
                raise PanelError("工具名称或参数无效。", "invalid_input")
            project_id = arguments.get("projectId")
            view_id = arguments.get("taskViewId", source[1])
            if tool is MUTATE:
                require_panel_source(trusted_codex)
                lookup = arguments.get("mode") == "lookup"
                if lookup and arguments["command"] != "task-create":
                    raise PanelError("仅支持查证面板创建的原结果。", "invalid_input")
                if not lookup and "originalTaskViewId" in arguments:
                    raise PanelError("仅支持用原视图查证创建结果。", "invalid_input")
                if arguments["request"].keys() & {"project_id", "data_generation"}:
                    raise PanelError("任务写入必须使用面板选择的项目。", "invalid_input")
                if "taskViewId" not in arguments:
                    raise PanelError("请重新打开 workLog 面板。", "stale_view")
            root, project, guard = task_view_target(view_id, project_id, source)
            data = run_task_tool(tool, root, project, arguments, source, guard=guard)
    except READ_ERRORS as error:
        return adapter_result(error=error, tool=tool)
    return adapter_result(data=data)


def main():
    try:
        request = json.load(sys.stdin)
    except (ValueError, UnicodeError):
        result = adapter_result(error=PanelError("无效 JSON。", "invalid_input"))
    else:
        result = call(request)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
