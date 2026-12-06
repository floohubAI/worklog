"""Serve the Agy MCP Apps from the verified public workLog Skill installed on this machine."""

from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from session import mcp_conversation, session_workspace

HERE = Path(__file__).resolve().parent
SKILL = Path.home() / ".agents/skills/worklog"
BATCH = "worklog-schema5-v10"
MIME = "text/html;profile=mcp-app"
UPDATE = "workLog 插件与 CLI／Skill 批次不匹配，请同步更新后重新打开。"
REOPEN = "当前视图或项目已变化，请重新选择项目。"
ENTRIES = {
    "open_worklog_agy_dashboard": ("dashboard", "global", "workLog Dashboard"),
    "open_worklog_agy_project": ("project", "aux_pane", "workLog 项目侧栏"),
}
STRING = {"type": "string", "minLength": 1}
EPOCH = {"type": "integer", "minimum": 0}
SURFACE = {"type": "string", "enum": ["project", "dashboard"]}
OBJECT = {"type": "object"}
RECORD_REQUEST = {
    "type": "object",
    "description": "从当前任务上下文取项目身份和写入校验字段。插件根据宿主元数据填入会话来源。",
    "properties": {
        "project_id": STRING,
        "data_generation": STRING,
        "operation_id": STRING,
        "scope": {"type": "string", "enum": ["TASK"]},
        "task_id": STRING,
        "expected_revision": EPOCH,
        "expected_context_position": EPOCH,
        "run_id": STRING,
        "records": {
            "type": "array", "minItems": 1,
            "items": {
                "type": "object",
                "description": "每条记录包含 kind、summary、body_md、details，必要时带 refs 或 replaces_id。",
                "properties": {
                    "kind": {"type": "string", "enum": ["PROGRESS", "TODO", "BLOCKER"]},
                    "summary": STRING, "body_md": STRING, "details": OBJECT,
                },
                "required": ["kind", "summary", "body_md", "details"],
            },
        },
    },
    "required": ["project_id", "data_generation", "operation_id", "scope", "task_id",
                 "expected_revision", "expected_context_position", "records"],
    "additionalProperties": False,
}
HELPERS = {
    "worklog_agy_view": ({"surface": SURFACE, "previousViewId": STRING}, ["surface"]),
    "worklog_agy_autoselect": ({"viewId": STRING}, ["viewId"]),
    "worklog_agy_select": ({"viewId": STRING, "projectId": STRING, "epoch": EPOCH}, ["viewId", "projectId", "epoch"]),
    "worklog_agy_call": ({"viewId": STRING, "epoch": EPOCH, "name": STRING, "arguments": {"type": "object"}},
                         ["viewId", "epoch", "name", "arguments"]),
    "worklog_agy_close": ({"viewId": STRING}, ["viewId"]),
}
FOLLOWUP = {
    "agy_followup_context": ({"task": STRING}, [], "读取当前 Agy 会话的 workLog 跟进授权与任务上下文"),
    "agy_followup_record": ({"request": RECORD_REQUEST}, ["request"], "为当前 Agy 会话授权的 workLog 任务追加历史"),
}


class Unavailable(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class View:
    surface: str
    conversation: str | None = None
    epoch: int = 0
    project: tuple | None = None
    automatic: bool = False


views = OrderedDict()
PLUGIN_FILES = ("plugin.json", "release-version.json", "server.py", "session.py", "hooks.json",
                "view.js", "view.html", "mcp_config.json")


def plugin_fingerprint():
    return tuple(hashlib.sha256((HERE / name).read_bytes()).digest() for name in PLUGIN_FILES)


STARTUP_VERSION = json.loads((HERE / "plugin.json").read_bytes())["version"]
STARTUP_FINGERPRINT = plugin_fingerprint()


def uri(surface):
    return f"ui://worklog/{surface}.html"


def tool(name, properties, required, meta, description):
    return {"name": name, "description": description, "_meta": meta,
            "inputSchema": {"type": "object", "properties": properties, "required": required,
                            "additionalProperties": False}}


def tools():
    entries = [tool(name, {}, [], {"ui": {"resourceUri": uri(surface)}, "com.google.antigravity/ui": {
        "entrypoints": [{"type": kind, "title": title}]}}, title)
        for name, (surface, kind, title) in ENTRIES.items()]
    return (entries + [tool(name, props, required, {"ui": {"visibility": ["app"]}}, name)
                       for name, (props, required) in HELPERS.items()]
            + [tool(name, props, required, {}, description)
               for name, (props, required, description) in FOLLOWUP.items()])


def ensure_runtime():
    try:
        if plugin_fingerprint() != STARTUP_FINGERPRINT:
            raise ValueError
        plugin = json.loads((HERE / "release-version.json").read_bytes())
        installed = json.loads((SKILL / "scripts/release-version.json").read_bytes())
        files = plugin["skillFiles"]
        if (plugin["version"] != STARTUP_VERSION or plugin["runtimeBatch"] != BATCH or installed["runtimeBatch"] != BATCH
                or installed["version"] != plugin["skillVersion"] or not isinstance(files, dict)
                or not {"scripts/panel_bridge.py", "scripts/worklog.py", "gui/panel.html", "gui-resource.json"} <= files.keys()):
            raise ValueError
        for relative, expected in files.items():
            path = SKILL / relative
            if not path.resolve(strict=True).is_relative_to(SKILL.resolve()) or not path.is_file():
                raise ValueError
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise Unavailable("runtime_batch_mismatch", UPDATE) from None


def response(data, *, model=False):
    message = json.dumps(data, ensure_ascii=False) if model else data.get("message", "workLog 已返回当前视图的数据。")
    return {"content": [{"type": "text", "text": message}], "structuredContent": data}


def resource(surface):
    try:
        ensure_runtime()
        from panel_assets import load_panel_assets
        panel = load_panel_assets(SKILL, "project")["html"]
        html = (HERE / "view.html").read_text().replace("__SURFACE__", surface).replace(
            "__PANEL_BASE64__", base64.b64encode(panel.encode()).decode()).replace(
            "__ADAPTER_JS__", (HERE / "view.js").read_text())
    except Unavailable:
        html = f'<!doctype html><meta charset="utf-8"><p role="alert">{UPDATE}</p>'
    return {"uri": uri(surface), "mimeType": MIME, "text": html}


def check_arguments(name, args):
    properties, required = FOLLOWUP[name][:2] if name in FOLLOWUP else HELPERS.get(name, ({}, []))
    if not isinstance(args, dict) or args.keys() - properties.keys() or not set(required) <= args.keys():
        raise ValueError
    for key, value in args.items():
        schema = properties[key]
        if schema["type"] == "string" and (not isinstance(value, str) or not 1 <= len(value) <= 128
                                           or ("enum" in schema and value not in schema["enum"])):
            raise ValueError
        if schema["type"] == "integer" and (type(value) is not int or value < 0):
            raise ValueError
        if schema["type"] == "object" and not isinstance(value, dict):
            raise ValueError


def workspace_project(workspace):
    from project_panel import READ_ERRORS, dashboard_target, locate_project, open_project, project_key
    from worklog_followup import status

    if workspace is None:
        return None
    cwd, roots = workspace
    matches = set()
    for path in dict.fromkeys([cwd, *roots]):
        try:
            _, state = status(path)
            if state["reason"] == "binding_invalid":
                return None
            if state["project"] is not None:
                root = Path(state["project"]["path"])
                project = project_key(state["project"])
            else:
                root, expected_id = locate_project(path)
                with open_project(root, expected_id) as (_, identity):
                    project = project_key(identity)
            if dashboard_target(project[0]) != (root, project):
                return None
        except READ_ERRORS as error:
            if getattr(error, "code", None) == "not_initialized":
                continue
            return None
        matches.add((root, project))
    return next(iter(matches)) if len(matches) == 1 else None


def followup(name, args, conversation):
    from project_panel import PanelError, open_project
    from worklog_context import context
    from worklog_followup import automatic_record_from_host, status
    from worklog_store import OPEN_TASK_STATES, WorklogError, require_project
    from worklog_summaries import project_tasks

    workspace = session_workspace(conversation, active_only=True)
    project = workspace_project(workspace)
    if project is None:
        raise Unavailable("project_required", "无法确认当前 Agy 会话对应的 workLog 项目。")
    cwd, _ = workspace
    target, key = project
    try:
        _, state = status(cwd)
        source = {"client": "agy", "session_id": conversation}
        read = name == "agy_followup_context"
        if read and not state["can_write"]:
            return response({"state": "ready", "can_write": False, "reason": state["reason"]}, model=True)
        if read:
            with open_project(target, key[0]) as (db, identity):
                require_project(identity, *key)
                task = args.get("task")
                data = ({"context": context(db, identity, task, target)} if task else
                        {"tasks": [item for item in project_tasks(db) if item["status"] in OPEN_TASK_STATES]})
            return response({"state": "ready", "can_write": True, "project_id": key[0], "data_generation": key[1],
                             "project": state["project"], "source": source, **data}, model=True)
        request = args["request"]
        if source.keys() & request.keys():
            raise Unavailable("invalid_followup_source", "会话来源由 Agy 宿主提供。")
        _, receipt = automatic_record_from_host(target, cwd, {**request, **source}, ("agy", conversation))
        return response({"state": "ready", **receipt}, model=True)
    except (PanelError, WorklogError) as error:
        raise Unavailable(error.code, str(error)) from None
    except (OSError, sqlite3.Error):
        raise Unavailable("followup_unavailable", "当前无法访问 workLog 跟进数据。") from None


def operate(name, args, conversation):
    if name not in ENTRIES and name not in HELPERS and name not in FOLLOWUP:
        raise ValueError
    check_arguments(name, args)
    ensure_runtime()
    if name in FOLLOWUP:
        return followup(name, args, conversation)
    from panel_bridge import call
    from project_panel import dashboard_target, view_dashboard, READ_ERRORS
    if name in ENTRIES:
        return response({"state": "ready", "surface": ENTRIES[name][0]})
    if name == "worklog_agy_close":
        former = views.get(args["viewId"])
        if former and former.conversation == conversation:
            views.pop(args["viewId"], None)
        return response({"state": "ready"})
    if name == "worklog_agy_view":
        former = views.get(args.get("previousViewId"))
        if former and former.conversation == conversation:
            views.pop(args["previousViewId"], None)
        key = str(uuid4())
        if len(views) >= 128:
            views.popitem(last=False)
        view = View(args["surface"], conversation)
        views[key] = view
        choices = []
        if view.surface == "project":
            choices = [{"id": p["id"], "name": p["projectName"]} for p in view_dashboard()["projects"]
                       if p["state"] == "ready"]
            view.project = workspace_project(session_workspace(conversation))
            view.automatic = view.project is not None
        return response({"state": "ready", "viewId": key, "projects": choices,
                         "autoProjectId": view.project[1][0] if view.automatic else None})
    key = args["viewId"]
    view = views.get(key)
    if view is None or view.conversation != conversation:
        raise Unavailable("stale_view", REOPEN)
    views.move_to_end(key)
    if name == "worklog_agy_autoselect":
        if view.surface == "project" and view.epoch == 0 and view.project is None:
            view.project = workspace_project(session_workspace(conversation))
            view.automatic = view.project is not None
        return response({"state": "ready", "autoProjectId": view.project[1][0] if view.automatic else None})
    if name == "worklog_agy_select":
        if view.surface != "project" or args["epoch"] <= view.epoch:
            raise Unavailable("stale_view", REOPEN)
        view.epoch, view.project = args["epoch"], None
        view.automatic = False
        try:
            view.project = dashboard_target(args["projectId"])
        except READ_ERRORS:
            raise Unavailable("project_mismatch", REOPEN) from None
        return response({"state": "ready"})
    if args["epoch"] != view.epoch:
        raise Unavailable("stale_view", REOPEN)
    binding = {}
    if view.surface == "project":
        if view.project is None:
            raise Unavailable("project_required", "请先选择所属项目。")
        if view.automatic and workspace_project(session_workspace(conversation)) != view.project:
            raise Unavailable("project_context_changed", REOPEN)
        root, identity = view.project
        try:
            if dashboard_target(identity[0]) != view.project:
                raise Unavailable("project_mismatch", REOPEN)
        except READ_ERRORS:
            raise Unavailable("project_mismatch", REOPEN) from None
        binding = {"directory": str(root), "sessionId": conversation or key}
    reply = call({"client": "agy", "runtimeBatch": BATCH, "surface": view.surface,
                  "name": args["name"], "arguments": args["arguments"], **binding})
    return response(reply["structuredContent"])


def dispatch(method, params):
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "serverInfo": {"name": "worklog", "version": STARTUP_VERSION}, "capabilities": {"tools": {}, "resources": {}}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools()}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/list":
        return {"resources": [{"uri": uri(s), "mimeType": MIME, "name": title} for s, _, title in ENTRIES.values()]}
    if method == "resources/read":
        for surface, _, _ in ENTRIES.values():
            if params.get("uri") == uri(surface):
                return {"contents": [resource(surface)]}
        raise ValueError
    if method == "tools/call":
        try:
            return operate(params["name"], params.get("arguments", {}), mcp_conversation(params.get("_meta")))
        except Unavailable as error:
            return response({"state": "unavailable", "code": error.code, "message": str(error)},
                            model=params["name"] in FOLLOWUP)
    raise LookupError


def main():
    sys.path.insert(0, str(SKILL / "scripts"))
    for line in sys.stdin:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError
            if "id" not in request:
                continue
            reply["id"] = request["id"]
            reply["result"] = dispatch(request["method"], request.get("params", {}))
        except (ValueError, KeyError, TypeError, AttributeError):
            reply["error"] = {"code": -32602, "message": "无效的 workLog 请求。"}
        except LookupError:
            reply["error"] = {"code": -32601, "message": "未知的 workLog 方法。"}
        except Exception as error:
            print(f"workLog Agy: {type(error).__name__}", file=sys.stderr, flush=True)
            reply["error"] = {"code": -32603, "message": "workLog 无法完成请求，请检查本地候选并重试。"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
