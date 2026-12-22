#!/usr/bin/env python3
"""通过 stdio 提供 workLog Dashboard 和项目侧栏。"""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from threading import Lock
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent / "runtime"))

from project_panel import READ_ERRORS, PanelError, task_reader, task_view_target
from panel_bridge import call as panel_call
from panel_tools import (
    IDENTIFIER, MATERIAL, MEMORY_TEST, MEMORY_TOOLS, MUTATE, REPORT_TOOLS, TASK_TOOLS, UPDATE_CHECK, UPDATE_STATUS, UPDATE_TOOLS,
    adapter_result, app_tool, run_update_tool, valid_arguments,
)
from codex_skill_version import current_skill_version
from panel_assets import RUNTIME_BATCH, SharedResourceError, load_panel_assets, require_runtime_batch, user_skill_path
from worklog_release import check_update, read_release_version
from worklog_store import TERMINAL_TASK_STATES
from worklog_schedule import register_schedule

PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
RESOURCE_URI = "ui://worklog-codex-panel/panel"
DASHBOARD_URI = "ui://worklog-codex-panel/dashboard"
DASHBOARD_UNAVAILABLE_URI = f"{DASHBOARD_URI}/unavailable"
MIME_TYPE = "text/html;profile=mcp-app"
TOOL = {
    "name": "open_worklog_codex_panel",
    "title": "workLog 项目侧栏",
    "description": "在当前聊天的侧栏查看 workLog 任务。",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "_meta": {
        "ui": {"resourceUri": RESOURCE_URI, "visibility": ["app"]},
        "openai/ui": {"entrypoints": [{"type": "thread"}]},
    },
}
DASHBOARD = {
    **TOOL,
    "name": "open_worklog_dashboard",
    "title": "workLog Dashboard",
    "description": "查看本机已登记项目的任务。",
    "_meta": {
        "ui": {"resourceUri": DASHBOARD_URI, "visibility": ["app"]},
        "openai/ui": {"entrypoints": [{"type": "global"}]},
    },
}
ENTRY_TITLES = {
    TOOL["name"]: {"zh-Hans": "workLog 项目侧栏", "en": "workLog Project Sidebar"},
    DASHBOARD["name"]: {"zh-Hans": "workLog 全局总览", "en": "workLog Dashboard"},
}
UPDATE = app_tool(
    "check_worklog_update", "检查 workLog 更新", "手动检查一个 workLog 组件的 GitHub 正式版本。",
    {"component": {"type": "string", "enum": ["codex", "cli"]}}, open_world=True,
)
CONTINUE = app_tool(
    "prepare_worklog_continue", "准备继续任务的草稿", "核对任务归属并准备 Codex 新聊天链接。",
    {"taskId": IDENTIFIER}, project=True,
)
CONTINUE["inputSchema"]["properties"]["locale"] = {"type": "string", "enum": ["zh-Hans", "en"]}
OPEN = app_tool(
    "worklog_panel_open", "开启面板视图", "为当前应用建立独立的视图。",
    {"surface": {"type": "string", "enum": ["dashboard", "project"]}},
)
SELECT = app_tool(
    "worklog_panel_select", "切换面板项目", "关闭原视图并打开所选项目。",
    {"projectId": IDENTIFIER},
)
CLOSE = app_tool("worklog_panel_close", "关闭面板视图", "撤销当前应用视图。", {})
TOOLS = {tool["name"]: tool for tool in (TOOL, DASHBOARD, UPDATE, CONTINUE, OPEN, SELECT, CLOSE)}
TOOLS.update(TASK_TOOLS)
TOOLS.update(UPDATE_TOOLS)
TOOLS.update(MEMORY_TOOLS)
REPORT_VIEW = "reportSettingsViewId"
for name, definition in REPORT_TOOLS.items():
    schema = definition["inputSchema"]
    TOOLS[name] = {**definition, "inputSchema": {
        **schema, "required": [*schema["required"], REPORT_VIEW],
        "properties": {**schema["properties"], REPORT_VIEW: IDENTIFIER},
    }}
FRAME = "panelViewId"
GUI_MANIFEST = Path(__file__).resolve().with_name("release-version.json")


def update_component(component, thread_id):
    if component == "codex":
        installed = read_release_version(GUI_MANIFEST, "codex")
    else:
        installed = current_skill_version(thread_id)
    return {"state": "ready", "component": component, **check_update(component, installed)}


def prepare_continue(root, task, project_key, language):
    if task["status"] in TERMINAL_TASK_STATES:
        raise PanelError("任务已完成或取消。请刷新任务列表。", "terminal_task")
    path = json.dumps(str(root), ensure_ascii=False)
    if language == "en":
        prompt = (
            f'Use the workLog Skill to continue {task["number"]}. Confirm the actual working directory '
            f'(pwd -P) is {path}. Verify project ID {project_key[0]}, data generation {project_key[1]}, '
            f'and task ID {task["task_id"]}. If the directory or identity differs, tell me and stop. '
            'Read the task definition, latest progress, decisions, to-do items, and blockers, then summarize them.'
        )
    else:
        prompt = (
            f'请使用 workLog Skill 继续 {task["number"]}。先核对当前聊天的实际工作目录（pwd -P）是 {path}。'
            f'核对项目 ID {project_key[0]}、数据代次 {project_key[1]} 和任务 ID {task["task_id"]}。'
            '如目录或身份不符，请告知我并停止。核对一致后，读取并概述任务定义、最新进展、决定、待办和阻塞。'
        )
    query = urlencode({"path": str(root), "prompt": prompt}, quote_via=quote)
    return {"state": "ready", "url": f"codex://threads/new?{query}"}


def host_thread(params):
    metadata = params.get("_meta")
    value = metadata.get("threadId") if isinstance(metadata, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def call_view(view, name, arguments=None):
    surface, panel_id, directory = view
    return panel_call({"runtimeBatch": RUNTIME_BATCH, "client": "codex", "surface": surface, "directory": directory,
                       "panelViewId": panel_id, "name": name, "arguments": arguments or {}}, codex_adapter=True)


def valid_frame(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def read_panel(params, panel):
    name = params.get("name")
    tool = TOOLS.get(name) if isinstance(name, str) else None
    raw_arguments = params.get("arguments", {})
    if tool is None or not isinstance(raw_arguments, dict):
        return None
    arguments = raw_arguments.copy()
    frame = arguments.pop(FRAME, None)
    if not valid_arguments(tool, arguments):
        if tool is MATERIAL:
            return adapter_result(error=PanelError("工具名称或参数无效。", "invalid_input"))
        return None
    if tool in (TOOL, DASHBOARD) and frame is None:
        # Codex invokes the app entry point with empty arguments. The frame opens
        # its dedicated view after the app connection is initialized.
        return adapter_result(data={"state": "opening"})

    views = panel.setdefault("views", {})
    try:
        if not valid_frame(frame):
            raise PanelError("请重新打开 workLog 面板。", "stale_view")
        thread = host_thread(params)
        view = views.get(frame)
        if tool is CLOSE:
            if view:
                views.pop(frame, None)
                return call_view(view, name)
            return adapter_result(data={"state": "ready"})
        if name not in UPDATE_TOOLS and tool is not UPDATE:
            skill = user_skill_path()
            if not skill.exists() and GUI_MANIFEST.with_name("worklog_install.py").is_file():
                panel_assets_for_surface("project")
            require_runtime_batch(skill)
        if tool is OPEN:
            surface = arguments["surface"]
            native_thread = os.getenv("CODEX_THREAD_ID")
            if view or (thread and native_thread and thread != native_thread):
                raise PanelError("当前面板来源无法核实。请重新打开 workLog。", "stale_view")
            if len(views) >= 128:
                oldest = next(iter(views))
                call_view(views.pop(oldest), CLOSE["name"])
            view = (surface, str(uuid4()), str(Path.cwd()) if surface == "project" and thread else None)
            opened = call_view(view, name)
            if opened.get("structuredContent", {}).get("state") == "ready":
                views[frame] = view
            return opened
        if view is None:
            raise PanelError("请重新打开 workLog 面板。", "stale_view")
        surface, panel_id, directory = view
        if tool is SELECT:
            if surface != "project":
                raise PanelError("此入口仅限项目侧栏。", "invalid_input")
            call_view(view, CLOSE["name"])
            view = (surface, str(uuid4()), None)
            opened = call_view(view, OPEN["name"])
            if opened.get("structuredContent", {}).get("state") != "ready":
                views.pop(frame, None)
                return opened
            views[frame] = view
            return call_view(view, TOOL["name"], arguments)
        if tool is UPDATE:
            return adapter_result(data=update_component(arguments["component"], thread))
        if name in UPDATE_TOOLS:
            return adapter_result(data=run_update_tool(tool, arguments))
        if tool is CONTINUE:
            source = ("codex-dashboard" if surface == "dashboard" else "codex", panel_id)
            root, project, _guard = task_view_target(panel_id, arguments.get("projectId"), source)
            with task_reader(root, arguments["taskId"], project, exact=True) as (_, task, _root):
                return adapter_result(data=prepare_continue(root, task, project, arguments.get("locale", "zh-Hans")))
        if name in REPORT_TOOLS:
            if thread or surface != "dashboard":
                raise PanelError("请从 Dashboard 打开报表设置。", "dashboard_required")
            if arguments.pop(REPORT_VIEW) != frame:
                raise PanelError("请重新打开 Dashboard 后再修改报表设置。", "stale_view")
        result = call_view(view, name, arguments)
        if tool is DASHBOARD and result.get("structuredContent", {}).get("state") == "ready":
            data = result["structuredContent"]
            if not thread:
                data[REPORT_VIEW] = frame
            session_home = os.getenv("WORKLOG_CODEX_SESSION_HOME")
            profile = Path(session_home) / "config.toml" if session_home else None
            data["schedule"] = register_schedule("codex", profile)
        return result
    except SharedResourceError as error:
        return adapter_result(error=PanelError(str(error), "runtime_batch_mismatch"))
    except READ_ERRORS as error:
        return adapter_result(error=error, tool=tool)


def entry_language(params):
    meta = params.get("_meta")
    host = meta.get("locale") if isinstance(meta, dict) else None
    preferred = next((value.strip() for value in (host, os.getenv("LC_ALL"), os.getenv("LC_MESSAGES"), os.getenv("LANG"))
                      if isinstance(value, str) and value.strip()), "")
    tag = preferred.split(".", 1)[0].lower().replace("_", "-")
    return "zh-Hans" if tag in {"zh", "zh-cn", "zh-sg", "zh-hans"} or tag.startswith("zh-hans-") else "en"


def panel_assets_for_surface(surface):
    if GUI_MANIFEST.with_name("worklog_install.py").is_file():
        from marketplace_runtime import marketplace_panel_assets

        return marketplace_panel_assets(surface)
    skill = user_skill_path()
    require_runtime_batch(skill)
    return load_panel_assets(skill, surface)


def codex_panel_html(assets, surface):
    return assets["html"].replace(
        f'data-surface="{surface}"', f'data-surface="{surface}" data-update-tools="true" data-panel-client="codex"', 1,
    )


def dashboard_resource_uri(assets=None, html=None):
    # Codex retains the global app resource by URI across launches.
    if assets is None:
        try:
            assets = panel_assets_for_surface("dashboard")
        except SharedResourceError:
            return DASHBOARD_UNAVAILABLE_URI
    if html is None:
        html = codex_panel_html(assets, "dashboard")
    packaged_digest = assets["config"]["panelSha256"]
    rendered_digest = sha256(html.encode("utf-8")).hexdigest()
    return f"{DASHBOARD_URI}/{packaged_digest}-{rendered_digest}"


def resource_surface(uri):
    if uri == RESOURCE_URI:
        return "project"
    if not isinstance(uri, str):
        return None
    base, _, digest = uri.rpartition("/")
    if uri in (DASHBOARD_URI, DASHBOARD_UNAVAILABLE_URI) or (
        base == DASHBOARD_URI and re.fullmatch(r"[0-9a-f]{64}(?:-[0-9a-f]{64})?", digest)
    ):
        return "dashboard"
    return None


def entry_tool(tool, language, dashboard_uri):
    if tool is DASHBOARD:
        metadata = tool["_meta"]
        tool = {**tool, "_meta": {**metadata, "ui": {**metadata["ui"], "resourceUri": dashboard_uri}}}
    schema = tool["inputSchema"]
    tool = {**tool, "inputSchema": {**schema, "properties": {**schema["properties"], FRAME: IDENTIFIER}}}
    titles = ENTRY_TITLES.get(tool["name"])
    return {**tool, "title": titles[language]} if titles else tool


def described_resource(uri, panel):
    tool = TOOL if uri == RESOURCE_URI else DASHBOARD
    language = panel.get("entryLanguage", entry_language({}))
    return {"uri": uri, "name": ENTRY_TITLES[tool["name"]][language], "mimeType": MIME_TYPE}


def respond(message, panel):
    if "id" not in message:
        return None

    response = {"jsonrpc": "2.0", "id": message["id"]}
    method = message.get("method")
    params = message.get("params", {})
    if method == "initialize":
        panel["entryLanguage"] = entry_language(params)
        requested = params.get("protocolVersion")
        protocol_version = requested if isinstance(requested, str) and requested in PROTOCOL_VERSIONS else "2025-11-25"
        release = read_release_version(GUI_MANIFEST, "codex")
        result = {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "worklog-codex-panel",
                           "version": release.removeprefix("gui-codex-v") if release else "0.1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        language = panel.get("entryLanguage", entry_language({}))
        dashboard_uri = dashboard_resource_uri()
        result = {"tools": [entry_tool(tool, language, dashboard_uri) for tool in TOOLS.values()]}
    elif method == "resources/list":
        uris = (RESOURCE_URI, dashboard_resource_uri())
        result = {"resources": [described_resource(uri, panel) for uri in uris]}
    elif method == "resources/templates/list":
        result = {"resourceTemplates": []}
    elif method == "tools/call":
        result = read_panel(params, panel)
        if result is None:
            return {**response, "error": {"code": -32602, "message": "工具名称或参数无效。"}}
    elif method == "resources/read":
        uri = params.get("uri")
        surface = resource_surface(uri)
        if surface is None:
            return {**response, "error": {"code": -32602, "message": "未知工具、参数或资源。"}}
        try:
            assets = panel_assets_for_surface(surface)
        except SharedResourceError as error:
            return {**response, "error": {"code": -32000, "message": str(error), "data": error.response()}}
        html = codex_panel_html(assets, surface)
        if surface == "dashboard" and uri not in (DASHBOARD_URI, dashboard_resource_uri(assets, html)):
            return {**response, "error": {"code": -32000, "message": "页面版本已变化。请重新打开 Dashboard。"}}
        result = {"contents": [{**described_resource(uri, panel), "text": html}]}
    else:
        return {**response, "error": {"code": -32601, "message": "不支持此方法。"}}
    return {**response, "result": result}


def main():
    panel = {}
    output_lock = Lock()

    def send(response):
        if response is None:
            return
        line = (json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8")
        with output_lock:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

    def send_response(request):
        send(respond(request, panel))

    with ThreadPoolExecutor(max_workers=2) as checks, ThreadPoolExecutor(max_workers=1) as statuses, \
            ThreadPoolExecutor(max_workers=4) as writes, ThreadPoolExecutor(max_workers=2) as memory_tests:
        for line in sys.stdin.buffer:
            try:
                message = json.loads(line)
            except ValueError:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "无效 JSON。"}})
                continue
            if (
                not isinstance(message, dict)
                or message.get("jsonrpc") != "2.0"
                or not isinstance(message.get("method"), str)
                or not isinstance(message.get("params", {}), dict)
            ):
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "无效请求。"}})
                continue
            name = message.get("params", {}).get("name") if message["method"] == "tools/call" else None
            if name == MUTATE["name"]:
                writes.submit(send_response, message)
            elif name == MEMORY_TEST["name"]:
                memory_tests.submit(send_response, message)
            elif name == UPDATE_STATUS["name"]:
                statuses.submit(send_response, message)
            elif name in (UPDATE["name"], UPDATE_CHECK["name"]):
                checks.submit(send_response, message)
            else:
                send_response(message)

if __name__ == "__main__":
    main()
