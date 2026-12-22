"""Serve the Agy MCP Apps from the verified public workLog Skill installed on this machine."""

from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys
from threading import Lock
from uuid import uuid4

from session import mcp_conversation, workspace_directories

HERE = Path(__file__).resolve().parent
SKILL = Path.home() / ".agents/skills/worklog"
BATCH = "worklog-schema5-v11"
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
HELPERS = {
    "worklog_agy_view": ({"surface": SURFACE, "previousViewId": STRING}, ["surface"]),
    "worklog_agy_select": ({"viewId": STRING, "projectId": STRING, "epoch": EPOCH}, ["viewId", "projectId", "epoch"]),
    "worklog_agy_call": ({"viewId": STRING, "epoch": EPOCH, "name": STRING, "arguments": {"type": "object"}},
                         ["viewId", "epoch", "name", "arguments"]),
    "worklog_agy_close": ({"viewId": STRING}, ["viewId"]),
}


class Unavailable(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class View:
    surface: str
    conversation: str | None = None
    epoch: int = 0
    panel_id: str | None = None


views = OrderedDict()
PLUGIN_FILES = ("plugin.json", "release-version.json", "server.py", "session.py",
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
    return entries + [tool(name, props, required, {"ui": {"visibility": ["app"]}}, name)
                      for name, (props, required) in HELPERS.items()]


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


def response(data):
    message = data.get("message", "workLog 已返回当前视图的数据。")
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
    properties, required = HELPERS.get(name, ({}, []))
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


def panel_call(surface, panel_id, name, args=None):
    from panel_bridge import call

    return call({"client": "agy", "runtimeBatch": BATCH, "surface": surface,
                 "panelViewId": panel_id, "name": name, "arguments": args or {}})["structuredContent"]


def close_view(key, conversation):
    view = views.get(key)
    if view and view.conversation == conversation:
        views.pop(key, None)
        return panel_call(view.surface, view.panel_id, "worklog_panel_close")
    return {"state": "ready"}


def suggested_project(conversation, choices):
    from project_panel import READ_ERRORS, locate_project

    ready = {(choice["path"], choice["id"]) for choice in choices}
    matches = set()
    for directory in workspace_directories(conversation):
        try:
            root, project_id = locate_project(directory)
        except READ_ERRORS:
            continue
        if (str(root), project_id) in ready:
            matches.add(project_id)
    return next(iter(matches)) if len(matches) == 1 else None


def operate(name, args, conversation):
    if name not in ENTRIES and name not in HELPERS:
        raise ValueError
    check_arguments(name, args)
    if name == "worklog_agy_close":
        return response(close_view(args["viewId"], conversation))
    ensure_runtime()
    if name in ENTRIES:
        return response({"state": "ready", "surface": ENTRIES[name][0]})
    if name == "worklog_agy_view":
        from project_panel import view_dashboard

        close_view(args.get("previousViewId"), conversation)
        if len(views) >= 128:
            previous, former = next(iter(views.items()))
            close_view(previous, former.conversation)
        key, panel_id = str(uuid4()), str(uuid4())
        opened = panel_call(args["surface"], panel_id, "worklog_panel_open")
        if opened.get("state") != "ready":
            return response(opened)
        view = View(args["surface"], conversation, panel_id=panel_id)
        views[key] = view
        data = {"state": "ready", "viewId": key, "projects": []}
        if view.surface == "project":
            choices = [{"id": p["id"], "name": p["projectName"], "path": p["path"]}
                       for p in view_dashboard()["projects"] if p["state"] == "ready"]
            data["projects"] = choices
            project_id = suggested_project(conversation, choices)
            if project_id is not None:
                data["suggestedProjectId"] = project_id
        return response(data)
    key = args["viewId"]
    view = views.get(key)
    if view is None or view.conversation != conversation:
        raise Unavailable("stale_view", REOPEN)
    if name == "worklog_agy_select":
        if view.surface != "project" or args["epoch"] <= view.epoch:
            raise Unavailable("stale_view", REOPEN)
        panel_call(view.surface, view.panel_id, "worklog_panel_close")
        view = View(view.surface, conversation, args["epoch"], str(uuid4()))
        views[key] = view
        opened = panel_call(view.surface, view.panel_id, "worklog_panel_open")
        if opened.get("state") != "ready":
            return response(opened)
        return response(panel_call(view.surface, view.panel_id, "open_worklog_codex_panel",
                                   {"projectId": args["projectId"]}))
    if args["epoch"] != view.epoch:
        raise Unavailable("stale_view", REOPEN)
    if args["name"] in {"worklog_panel_open", "worklog_panel_close"}:
        raise ValueError
    return response(panel_call(view.surface, view.panel_id, args["name"], args["arguments"]))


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
            return response({"state": "unavailable", "code": error.code, "message": str(error)})
    raise LookupError


def main():
    for marker in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "WORKLOG_CODEX_SKILL",
                   "OPENCODE_SESSION_ID", "OPENCODE", "AI_AGENT", "WORKLOG_CHAT_HOST", "DSH_SESSION_ID",
                   "DSH_PTY_SESSION_ID", "DSH_SHELL", "ANTIGRAVITY_CONVERSATION_ID",
                   "ANTIGRAVITY_ROOT_CONVERSATION_ID"):
        os.environ.pop(marker, None)
    sys.path.insert(0, str(SKILL / "scripts"))
    output_lock = Lock()

    def send(request):
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            reply["result"] = dispatch(request["method"], request.get("params", {}))
        except (ValueError, KeyError, TypeError, AttributeError):
            reply["error"] = {"code": -32602, "message": "无效的 workLog 请求。"}
        except LookupError:
            reply["error"] = {"code": -32601, "message": "未知的 workLog 方法。"}
        except Exception as error:
            print(f"workLog Agy: {type(error).__name__}", file=sys.stderr, flush=True)
            reply["error"] = {"code": -32603, "message": "workLog 无法完成请求，请检查本地候选并重试。"}
        with output_lock:
            print(json.dumps(reply, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(max_workers=4) as writes, ThreadPoolExecutor(max_workers=2) as memory_tests:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError
            except ValueError:
                request = {"id": None, "method": "invalid"}
            if "id" not in request:
                continue
            params = request.get("params")
            args = params.get("arguments") if isinstance(params, dict) else None
            action = (args.get("name") if request.get("method") == "tools/call" and isinstance(args, dict)
                      and params.get("name") == "worklog_agy_call" else None)
            if action == "mutate_worklog_task":
                writes.submit(send, request)
            elif action == "test_worklog_memory_backend":
                memory_tests.submit(send, request)
            else:
                send(request)


if __name__ == "__main__":
    main()
