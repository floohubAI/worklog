#!/usr/bin/env python3
"""用 macOS OpenCode Desktop 和候选插件执行隔离验收。"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlsplit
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


def seed_projects(workspace, home, cli):
    fixtures = []
    env = {**os.environ, "HOME": str(home)}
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
        call("record", request={**guards, "operation_id": str(uuid4()), "scope": "TASK", "task_id": task["task_id"],
                               "expected_revision": context["revision"], "expected_context_position": context["context_position"],
                               "client": "fixture", "session_id": "desktop-assistance", "records": [{
                                   "kind": "PROGRESS", "summary": "Fixture验收依据", "body_md": "Fixture saved progress",
                                   "details": {"processed_scope": ["fixture"], "impacts": []},
                               }]})
        fixtures.append({**guards, "directory": str(project), "task": task})
    write_json(workspace / "fixtures.json", fixtures)


def install_package(plugin_tar, target):
    required = {"package/package.json", "package/gui-experimental.cjs", "package/README.md"}
    with tarfile.open(plugin_tar, "r:gz") as archive:
        members = archive.getmembers()
        if len(members) != len(required) or {member.name for member in members} != required:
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


def desktop_evidence(workspace, profile, cli, app, env):
    with socket.socket() as socket_reservation:
        socket_reservation.bind(("127.0.0.1", 0))
        port = socket_reservation.getsockname()[1]
    run([str(cli), "service", "set", "port", str(port)], env=env, cwd=workspace)
    events = []
    with (workspace / "desktop.log").open("wb") as log:
        instance = subprocess.Popen([str(app)], env=env, cwd=workspace, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        try:
            deadline = monotonic() + 95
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


def verify(skill_zip, plugin_tar, git_source, legacy_plugin, app_bundle, evidence_path):
    app = app_bundle / "Contents/MacOS/OpenCode"
    cli = app_bundle / "Contents/Resources/opencode-cli"
    with TemporaryDirectory(prefix="worklog-opencode-desktop-") as temporary:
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
        seed_projects(workspace, home, skill / "scripts/worklog.py")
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
        try:
            events = desktop_evidence(workspace, profile, cli, app, env)
            passed = bool(events and events[-1]["phase"] == "done")
            if passed and git_source and "scheduleLabel" in options:
                events.append(verify_uninstall(
                    cli, git_source, config, workspace, home, profile, options["scheduleLabel"], env,
                ))
        finally:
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
    args = parser.parse_args()
    if args.legacy_plugin and not args.git_source:
        parser.error("--legacy-plugin 需要 --git-source。")
    verify(args.skill.resolve(), args.plugin.resolve() if args.plugin else None, args.git_source,
           args.legacy_plugin.resolve() if args.legacy_plugin else None, args.app.resolve(), args.evidence.resolve())


if __name__ == "__main__":
    main()
