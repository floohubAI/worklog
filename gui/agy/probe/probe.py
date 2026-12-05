"""只观测公开 MCP、MCP Apps 和 SessionStart 的测试插件。"""

import json
import os
import subprocess
from pathlib import Path
import sys
from uuid import UUID, uuid4

URI = "ui://worklog-session-probe/project.html"
ENTRY = "open_session_probe"
REPORT = "record_probe_observation"


def append(root, event):
    with (root / "observations.jsonl").open("a", encoding="utf-8") as output:
        output.write(json.dumps(event, ensure_ascii=False) + "\n")


def signal_shape(value, fixtures):
    """只允许保存字段名、UUID 和这次验证建立的两个项目目录。"""
    paths = {item["path"]: name for name, item in fixtures.items()}
    result = {}

    def visit(obj, path):
        if isinstance(obj, dict):
            for key, item in obj.items():
                visit(item, f"{path}.{key}" if path else key)
        elif isinstance(obj, list):
            for index, item in enumerate(obj):
                visit(item, f"{path}[{index}]")
        elif isinstance(obj, str):
            if obj in paths:
                result[path] = paths[obj]
            elif any(key in path.lower() for key in ("conversation", "session", "callid", "workspace", "cwd")):
                try:
                    result[path] = str(UUID(obj))
                except ValueError:
                    result[path] = "empty" if not obj else "present"
            else:
                result[path] = "present"
        else:
            result[path] = type(obj).__name__

    visit(value, "")
    return result


def result(data):
    return {"structuredContent": data, "content": [{"type": "text", "text": json.dumps(data)}]}


def dispatch(root, fixtures, method, params):
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "serverInfo": {"name": "worklog-session-probe", "version": "0.1.0"},
                "capabilities": {"tools": {}, "resources": {}}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [
            {"name": ENTRY, "description": "打开合成项目会话验证",
             "inputSchema": {"type": "object", "properties": {}},
             "_meta": {"ui": {"resourceUri": URI}, "com.google.antigravity/ui": {
                 "entrypoints": [{"type": "aux_pane", "title": "workLog Session Probe"}]}}},
            {"name": REPORT, "description": "记录当前视图的公开输入和手选项目",
             "inputSchema": {"type": "object", "properties": {
                 "view": {"type": "string"}, "event": {"type": "string"},
                 "signal": {"type": "object"}, "project": {"type": "string"}}},
             "_meta": {"ui": {"visibility": ["app"]}}}
        ]}
    if method == "resources/list":
        return {"resources": [{"uri": URI, "name": "WorkLog Session Probe",
                                "mimeType": "text/html;profile=mcp-app"}]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read" and params.get("uri") == URI:
        return {"contents": [{"uri": URI, "mimeType": "text/html;profile=mcp-app",
                              "text": Path(__file__).with_name("probe.html").read_text(encoding="utf-8")}]}
    if method == "tools/call" and params.get("name") == ENTRY:
        invocation = str(uuid4())
        append(root, {"event": "entry", "invocation": invocation,
                      "fields": signal_shape(params, fixtures), "argumentKeys": sorted(params.get("arguments", {}))})
        return result({"invocation": invocation})
    if method == "tools/call" and params.get("name") == REPORT:
        args = params["arguments"]
        event = args["event"]
        view = str(UUID(args["view"]))
        if event == "select":
            name = args["project"]
            expected = fixtures[name]
            cli = json.loads((root / "cli.json").read_text())["cli"]
            reply = subprocess.run(
                [sys.executable, "-B", cli, "--project", expected["path"], "task-get", "T001"],
                input="{}", text=True, check=True, capture_output=True, timeout=10,
                env=dict(os.environ, HOME=str(root / "profile"), USERPROFILE=str(root / "profile")))
            data = json.loads(reply.stdout)
            item = data["result"]
            task = {"path": expected["path"], "project_id": data["project_id"],
                    "task_id": item["task_id"], "number": item["number"]}
            if task != expected:
                raise ValueError("项目或任务的身份发生变化")
            append(root, {"event": event, "view": view, "project": name, **task})
            return result(task)
        append(root, {"event": event if event in {"initialize", "toolInput", "toolResult", "contextChanged"} else "other",
                      "view": view, "fields": signal_shape(args.get("signal", {}), fixtures),
                      "transportFields": signal_shape(params.get("_meta", {}), fixtures)})
        return result({"ok": True})
    raise KeyError(method)


def main():
    root = Path(sys.argv[1])
    fixtures = json.loads((root / "fixtures.json").read_text(encoding="utf-8"))
    if sys.argv[2:] == ["hook"]:
        payload = json.load(sys.stdin)
        append(root, {"event": "SessionStart", "fields": signal_shape(
            {key: payload[key] for key in ("conversationId", "cwd", "workspacePaths") if key in payload}, fixtures)})
        print("{}")
        return
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            reply["result"] = dispatch(root, fixtures, request["method"], request.get("params", {}))
        except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            reply["error"] = {"code": -32602, "message": f"Invalid probe request ({type(exc).__name__})"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
