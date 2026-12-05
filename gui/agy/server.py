"""Serve the Agy MCP Apps from the verified public workLog Skill installed on this machine."""

from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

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


@dataclass
class View:
    surface: str
    epoch: int = 0
    project: tuple | None = None


views = OrderedDict()
PLUGIN_FILES = ("plugin.json", "release-version.json", "server.py", "view.js", "view.html", "mcp_config.json")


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


def operate(name, args):
    if name not in ENTRIES and name not in HELPERS:
        raise ValueError
    check_arguments(name, args)
    ensure_runtime()
    from panel_bridge import call
    from project_panel import dashboard_target, view_dashboard, READ_ERRORS
    if name in ENTRIES:
        return response({"state": "ready", "surface": ENTRIES[name][0]})
    if name == "worklog_agy_close":
        views.pop(args["viewId"], None)
        return response({"state": "ready"})
    if name == "worklog_agy_view":
        views.pop(args.get("previousViewId"), None)
        key = str(uuid4())
        if len(views) >= 128:
            views.popitem(last=False)
        view = View(args["surface"])
        views[key] = view
        choices = []
        if view.surface == "project":
            choices = [{"id": p["id"], "name": p["projectName"]} for p in view_dashboard()["projects"]
                       if p["state"] == "ready"]
        return response({"state": "ready", "viewId": key, "projects": choices})
    key = args["viewId"]
    view = views.get(key)
    if view is None:
        raise Unavailable("stale_view", REOPEN)
    views.move_to_end(key)
    if name == "worklog_agy_select":
        if view.surface != "project" or args["epoch"] <= view.epoch:
            raise Unavailable("stale_view", REOPEN)
        view.epoch, view.project = args["epoch"], None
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
        root, identity = view.project
        try:
            if dashboard_target(identity[0]) != view.project:
                raise Unavailable("project_mismatch", REOPEN)
        except READ_ERRORS:
            raise Unavailable("project_mismatch", REOPEN) from None
        binding = {"directory": str(root), "sessionId": key}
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
            return operate(params["name"], params.get("arguments", {}))
        except Unavailable as error:
            return response({"state": "unavailable", "code": error.code, "message": str(error)})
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
