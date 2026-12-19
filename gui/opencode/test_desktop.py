#!/usr/bin/env python3
"""用 macOS OpenCode Desktop 和候选插件执行隔离验收。"""

import argparse
from contextlib import nullcontext
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
from select import select
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(command, *, env, cwd, request=None):
    result = subprocess.run(command, env=env, cwd=cwd, text=True, capture_output=True,
                            input=json.dumps(request, ensure_ascii=False) if request is not None else None,
                            timeout=15, check=False)
    if result.returncode:
        raise RuntimeError(f"{Path(command[0]).name} 退出码 {result.returncode}")
    return result.stdout


def seed_projects(workspace, home, cli, material_server=None):
    fixtures = []
    host_markers = {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "WORKLOG_CHAT_HOST",
                    "OPENCODE_SESSION_ID", "DSH_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID"}
    env = {key: value for key, value in os.environ.items() if key not in host_markers}
    env["HOME"] = str(home)
    for suffix in ("a", "b"):
        project = workspace / f"project-{suffix}"
        project.mkdir()
        name = f"Fixture {suffix.upper()}"

        def call(command, *args, request=None):
            return json.loads(run([sys.executable, "-B", str(cli), "--project", str(project), command, *args],
                                  env=env, cwd=workspace, request=request))

        identity = call("init", request={"name": name})
        guards = {key: identity[key] for key in ("project_id", "data_generation")}
        task = call("task-create", request={**guards, "operation_id": str(uuid4()), "title": f"{name} T001"})["result"]["task"]
        context = call("context", "--task", task["task_id"])["result"]["task"]
        material = {}
        body = "Fixture saved progress"
        if material_server:
            origin = f"http://127.0.0.1:{material_server.server_port}"
            sample = project / "验收 原值.html"
            marker = f"S02 system receipt {suffix}"
            sample.write_text(f'''<!doctype html><meta charset="utf-8"><title>workLog material acceptance</title>
<p id="fixture">{marker}</p><script>
const query = new URLSearchParams({{path: decodeURIComponent(location.pathname), body: document.querySelector('#fixture').textContent}});
location.replace('{origin}/file-receipt?' + query);
</script>''', encoding="utf-8")
            url = f"{origin}/{suffix}/网页%20样本?a=%2B&b=2#片段"
            missing = project / "已移动 原始资料.txt "
            missing.write_text("S02 moved fixture", encoding="utf-8")
            missing.rename(project / "移动后的资料.txt")
            no_base = "./缺少基准 示例.md "
            (project / no_base.removeprefix("./")).write_text("同名合成文件", encoding="utf-8")
            material = {"file": str(sample), "body": marker, "fileUrl": sample.as_uri(), "relative": f"./{sample.name}",
                        "url": url, "receivedUrl": quote(url, safe=":/?#=&%"), "missing": str(missing), "noBase": no_base}
            body = f"🧪 `{sample}`\n[参考网页]({url})\n{sample.as_uri()}\n`{missing}`\n`{no_base}`"
        call("record", request={**guards, "operation_id": str(uuid4()), "scope": "TASK", "task_id": task["task_id"],
                               "expected_revision": context["revision"], "expected_context_position": context["context_position"],
                               "client": "fixture", "session_id": "desktop-assistance", "records": [{
                                   "kind": "PROGRESS", "summary": "Fixture验收依据", "body_md": body,
                                   "details": {"processed_scope": ["fixture"], "impacts": []},
                               }]})
        if material:
            claim = call("claim", request={**guards, "operation_id": str(uuid4()), "task_id": task["task_id"],
                         "expected_revision": task["revision"], "client": "fixture", "session_id": "desktop-material"})["result"]["task"]
            call("handoff", request={**guards, "operation_id": str(uuid4()), "task_id": task["task_id"],
                 "expected_revision": claim["revision"], "run_id": claim["active_run"]["run_id"], "summary": "合成交接",
                 "body_md": f"`{sample}`", "next_step": f"基准目录：`{project}`\n`{material['relative']}`"})
        fixtures.append({**guards, "directory": str(project), "task": task, "material": material})
    write_json(workspace / "fixtures.json", fixtures)


class BrowserReceipt(BaseHTTPRequestHandler):
    def do_GET(self):
        target = urlsplit(self.path)
        if target.path == "/file-receipt":
            query = parse_qs(target.query)
            record = {key: query.get(key, [""])[0] for key in ("path", "body")}
            with (self.server.workspace / "file-receipts.jsonl").open("a", encoding="utf-8") as output:
                output.write(json.dumps(record) + "\n")
            body = b'''<!doctype html><title>workLog file received</title>
<p>Synthetic workLog file received.</p>
<script>if (history.length === 1) window.close();</script>'''
        else:
            body = b'''<!doctype html><title>workLog material acceptance</title>
<p>Synthetic workLog material acceptance</p><script>
fetch('/receipt', {method: 'POST', body: location.href}).then(() => { if (history.length === 1) window.close(); });
</script>'''
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        address = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        with (self.server.workspace / "browser-receipts.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(address) + "\n")
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


def clipboard_snapshot(workspace):
    executable = workspace / "clipboard"
    source = workspace / "clipboard.swift"
    source.write_text('''import AppKit
struct ClipboardState: Codable {
    let change: Int
    let owned: Bool
}

let board = NSPasteboard.general
let args = CommandLine.arguments
let stateFile = URL(fileURLWithPath: args[2])
func readState() throws -> ClipboardState {
    try JSONDecoder().decode(ClipboardState.self, from: Data(contentsOf: stateFile))
}
func saveState(_ change: Int, owned: Bool) throws {
    try JSONEncoder().encode(ClipboardState(change: change, owned: owned)).write(to: stateFile, options: .atomic)
}
func fail() -> Never {
    FileHandle.standardError.write(Data("Clipboard changed or the synthetic copy could not be verified.\\n".utf8))
    exit(1)
}

switch args[1] {
case "snapshot":
    let initialChange = board.changeCount
    let original: [NSPasteboardItem] = board.pasteboardItems?.map { source in
        let saved = NSPasteboardItem()
        for type in source.types {
            guard let data = source.data(forType: type), saved.setData(data, forType: type) else { fail() }
        }
        return saved
    } ?? []
    guard board.changeCount == initialChange else { fail() }
    try saveState(initialChange, owned: false)
    print("ready")
    fflush(stdout)
    _ = readLine()
    let state = try readState()
    if board.changeCount != state.change {
        print("unverified-change")
    } else if state.owned {
        board.clearContents()
        if !original.isEmpty && !board.writeObjects(original as [any NSPasteboardWriting]) { exit(1) }
        print("restored")
    } else {
        print("untouched")
    }
case "guard":
    let state = try readState()
    guard board.changeCount == state.change else { fail() }
    print(state.change)
case "confirm":
    let state = try readState()
    let expected = args[4]
    let change = state.change + 1
    guard Int(args[3]) == state.change, board.changeCount == change,
          let value = board.string(forType: .string), Data(value.utf8) == Data(expected.utf8),
          board.changeCount == change else { fail() }
    try saveState(change, owned: true)
    print(String(decoding: try JSONEncoder().encode(expected), as: UTF8.self))
default:
    fail()
}
''', encoding="utf-8")
    subprocess.run(["/usr/bin/xcrun", "swiftc", "-module-cache-path", str(workspace / "swift-cache"),
                    str(source), "-o", str(executable)], check=True, timeout=60)
    return subprocess.Popen([executable, "snapshot", workspace / "clipboard-state.json"], text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def restore_clipboard(clipboard):
    try:
        output, _ = clipboard.communicate("restore\n" if clipboard.poll() is None else None, timeout=5)
    except subprocess.TimeoutExpired:
        clipboard.kill()
        clipboard.communicate()
        return "restore-timeout"
    return "restore-failed" if clipboard.returncode else output.strip()


def install_package(plugin_tar, target):
    required = {"package/package.json", "package/gui-experimental.cjs", "package/README.md"}
    with tarfile.open(plugin_tar, "r:gz") as archive:
        members = archive.getmembers()
        files = {member.name for member in members}
        allowed = {"package/server.mjs", "package/runtime.cjs"}
        if len(files) != len(members) or not required <= files <= required | allowed:
            raise RuntimeError("OpenCode 包文件清单有误。")
        (target / "package").mkdir(parents=True)
        for member in members:
            if not member.isfile():
                raise RuntimeError("OpenCode 包文件必须是普通文件。")
            with archive.extractfile(member) as source:
                (target / member.name).write_bytes(source.read())
    return target / "package"


def stop_service(profile, cli, port, env, cwd):
    config = profile / "config/opencode/service.json"
    state = profile / "state/opencode/service.json"
    if not config.is_file() or not state.is_file():
        return
    endpoint = urlsplit(json.loads(state.read_text())["url"])
    if port == 49374 or endpoint.hostname != "127.0.0.1" or endpoint.port != port or json.loads(config.read_text()).get("port") != port:
        raise RuntimeError("测试后台服务与隔离端口不符。")
    run([str(cli), "service", "stop"], env=env, cwd=cwd)


def desktop_evidence(workspace, profile, cli, app, env, *, timeout=95):
    with socket.socket() as socket_reservation:
        socket_reservation.bind(("127.0.0.1", 0))
        port = socket_reservation.getsockname()[1]
    run([str(cli), "service", "set", "port", str(port)], env=env, cwd=workspace)
    events = []
    with (workspace / "desktop.log").open("wb") as log:
        instance = subprocess.Popen([str(app)], env=env, cwd=workspace, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        try:
            deadline = monotonic() + timeout
            while monotonic() < deadline and instance.poll() is None:
                event_file = workspace / "probe.jsonl"
                if event_file.is_file():
                    try:
                        events = [json.loads(line) for line in event_file.read_text().splitlines()]
                    except json.JSONDecodeError:
                        continue
                    if any(event["phase"] in {"done", "error"} for event in events):
                        break
                sleep(0.2)
        finally:
            if instance.poll() is None:
                os.killpg(instance.pid, signal.SIGTERM)
                try:
                    instance.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(instance.pid, signal.SIGKILL)
                    instance.wait(timeout=5)
            stop_service(profile, cli, port, env, workspace)
    return events


def launch_agent_status(label):
    return subprocess.run(
        ["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, timeout=10,
    ).returncode == 0


def stop_schedule(home, label):
    if not label.startswith("ai.floohub.worklog.weekly.isolated."):
        raise RuntimeError("只能清理隔离验收的后台任务。")
    service = f"gui/{os.getuid()}/{label}"
    if launch_agent_status(label):
        subprocess.run(["/bin/launchctl", "bootout", service], capture_output=True, timeout=10, check=True)
        if launch_agent_status(label):
            raise RuntimeError("隔离验收的后台任务尚未注销。")
    (home / "Library/LaunchAgents" / f"{label}.plist").unlink(missing_ok=True)


def verify_uninstall(cli, git_source, config, workspace, home, profile, label, env):
    plist = home / "Library/LaunchAgents" / f"{label}.plist"
    program = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    shared = home / ".local/share/worklog"
    files = [shared / name for name in ("config.json", "projects.json")]
    files.extend(workspace.glob("project-*/.worklog/worklog.sqlite3"))
    cache = list((profile / "cache").rglob("worklog-opencode-gui/package.json"))
    if len(files) != 4 or not cache:
        raise RuntimeError("缺少项目数据库或 OpenCode 候选缓存。")
    before = [sha256(file.read_bytes()).hexdigest() for file in [*files, *cache]]
    cached_packages = [
        {"version": json.loads(file.read_text())["version"],
         "entrypoint_sha256": sha256(file.with_name("gui-experimental.cjs").read_bytes()).hexdigest()}
        for file in sorted(cache)
    ]
    run([str(cli), "plugin", "remove", git_source], env=env, cwd=workspace)
    if git_source in json.loads(config.read_text())["plugins"]:
        raise RuntimeError("OpenCode 尚未移除候选来源。")
    result = json.loads(run(program, env=env, cwd=workspace))
    if result["state"] != "unregistered" or plist.exists() or launch_agent_status(label):
        raise RuntimeError("OpenCode 卸载后后台任务未注销。")
    if [sha256(file.read_bytes()).hexdigest() for file in [*files, *cache]] != before:
        raise RuntimeError("OpenCode 卸载改变了共享配置、项目或包缓存。")
    return {"phase": "native-uninstall", "label": label, "state": result["state"],
            "cached_packages": cached_packages, "preserved_files": len(files)}


def verify(skill_zip, plugin_tar, git_source, legacy_plugin, app_bundle, evidence_path, *, materials_only=False):
    app = app_bundle / "Contents/MacOS/OpenCode"
    cli = app_bundle / "Contents/Resources/opencode-cli"
    with TemporaryDirectory(prefix="worklog-opencode-desktop-") as temporary, \
            ThreadingHTTPServer(("127.0.0.1", 0), BrowserReceipt) if materials_only else nullcontext() as material_server:
        workspace = Path(temporary).resolve()
        home = workspace / "home"
        skill = home / ".agents/skills/worklog"
        with ZipFile(skill_zip) as archive:
            archive.extractall(skill.parent)
        probe = workspace / "probe"
        probe.mkdir()
        shutil.copyfile(HERE / "test_desktop_probe.cjs", probe / "index.cjs")
        write_json(probe / "package.json", {"name": "worklog-opencode-test-probe", "version": "0.0.0",
                                           "exports": {"./gui-experimental": "./index.cjs"}})
        if material_server:
            material_server.workspace = workspace
            for name in ("browser-receipts.jsonl", "file-receipts.jsonl"):
                (workspace / name).touch()
        seed_projects(workspace, home, skill / "scripts/worklog.py", material_server)
        profile = workspace / "desktop-profile"
        env = {**os.environ, "OPENCODE_DESKTOP_TEST_ROOT": str(profile),
               "OPENCODE_DISABLE_AUTOUPDATE": "true", "OPENCODE_DISABLE_EXTERNAL_SKILLS": "true"}
        for key in ("config", "data", "cache", "state"):
            directory = profile / key
            directory.mkdir(parents=True)
            env[f"XDG_{key.upper()}_HOME"] = str(directory)
        config = profile / "config/opencode/opencode.json"
        config.parent.mkdir()
        env["OPENCODE_CONFIG"] = str(config)
        version = run([str(cli), "--version"], env=env, cwd=workspace).strip()
        options = {"workspace": str(workspace)}
        if materials_only:
            options["materials"] = True
        registrations = [{"package": probe.as_uri(), "options": options}]
        if (skill / "scripts/worklog_schedule.py").is_file():
            options["scheduleLabel"] = run(
                [sys.executable, "-B", "-c",
                 "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                 "from worklog_schedule import job_label; print(job_label(Path(sys.argv[2])))",
                 str(skill / "scripts"), str(home)], env=env, cwd=workspace,
            ).strip()
        if git_source:
            if legacy_plugin:
                previous = install_package(legacy_plugin, workspace / "legacy").as_uri()
                write_json(config, {"update": "disable", "plugins": [*registrations, previous]})
                run([str(cli), "plugin", "remove", previous], env=env, cwd=workspace)
            else:
                write_json(config, {"update": "disable", "plugins": registrations})
            run([str(cli), "plugin", "add", git_source], env=env, cwd=workspace)
            if json.loads(config.read_text())["plugins"] != [*registrations, git_source]:
                raise RuntimeError("OpenCode 未登记唯一的 Git 候选包。")
        else:
            package = install_package(plugin_tar, workspace / "installed")
            write_json(config, {"update": "disable", "plugins": [*registrations, package.as_uri()]})
        databases = sorted(workspace.glob("project-*/.worklog/worklog.sqlite3"))
        before = {file.parent.parent.name: sha256(file.read_bytes()).hexdigest() for file in databases}
        clipboard = material_thread = None
        events, passed = [], False
        try:
            if material_server:
                material_thread = Thread(target=material_server.serve_forever, daemon=True)
                material_thread.start()
                clipboard = clipboard_snapshot(workspace)
                if not select([clipboard.stdout], [], [], 5)[0] or clipboard.stdout.readline() != "ready\n":
                    raise RuntimeError("未能准备合成资料的剪贴板验收。")
            events = desktop_evidence(workspace, profile, cli, app, env, timeout=300 if materials_only else 95)
            passed = bool(events and events[-1]["phase"] == "done")
            if materials_only:
                after = {file.parent.parent.name: sha256(file.read_bytes()).hexdigest() for file in databases}
                events.append({"phase": "material-databases", "before": before, "after": after})
                passed = passed and before == after
                if not passed:
                    events.append({"phase": "desktop-log", "tail": (workspace / "desktop.log").read_text()[-2000:]})
            if passed and git_source and "scheduleLabel" in options:
                events.append(verify_uninstall(
                    cli, git_source, config, workspace, home, profile, options["scheduleLabel"], env,
                ))
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            if not materials_only:
                raise
            events.append({"phase": "error", "message": str(error)})
            passed = False
        finally:
            try:
                if clipboard:
                    clipboard_state = restore_clipboard(clipboard)
                    restored = clipboard_state in {"restored", "untouched"}
                    events.append({"phase": "material-clipboard-cleanup", "state": clipboard_state, "successful": restored})
                    passed = passed and restored
            finally:
                if material_thread is not None:
                    material_server.shutdown()
                if "scheduleLabel" in options:
                    stop_schedule(home, options["scheduleLabel"])
    evidence = {
        "opencode_cli": version, "git_source": git_source,
        "plugin_sha256": sha256(plugin_tar.read_bytes()).hexdigest() if plugin_tar else None,
        "legacy_sha256": sha256(legacy_plugin.read_bytes()).hexdigest() if legacy_plugin else None,
        "skill_sha256": sha256(skill_zip.read_bytes()).hexdigest(), "events": events,
    }
    with evidence_path.open("x", encoding="utf-8") as file:
        json.dump(evidence, file, ensure_ascii=False, indent=2)
        file.write("\n")
    if not passed:
        raise SystemExit(f"OpenCode 隔离桌面验收未完成，见 {evidence_path}")
    print(f"OpenCode 隔离桌面验收通过，见 {evidence_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill", required=True, type=Path)
    plugin = parser.add_mutually_exclusive_group(required=True)
    plugin.add_argument("--plugin", type=Path)
    plugin.add_argument("--git-source")
    parser.add_argument("--legacy-plugin", type=Path, help="从已解包 TGZ 的配置迁移到 --git-source。")
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--app", type=Path, default=Path("/Applications/OpenCode.app"))
    parser.add_argument("--materials-only", action="store_true", help="只验收合成项目中的资料操作。")
    args = parser.parse_args()
    if args.legacy_plugin and not args.git_source:
        parser.error("--legacy-plugin 需要 --git-source。")
    verify(args.skill.resolve(), args.plugin.resolve() if args.plugin else None, args.git_source,
           args.legacy_plugin.resolve() if args.legacy_plugin else None, args.app.resolve(), args.evidence.resolve(),
           materials_only=args.materials_only)


if __name__ == "__main__":
    main()
