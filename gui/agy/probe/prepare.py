"""准备一次可删除的 Agy 本地桌面验证。输出目录必须尚不存在。"""

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parent
CLI = SOURCE.parents[2] / "worklog.py"


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prepare(root):
    root.mkdir(mode=0o700)
    profile = root / "profile"
    profile.mkdir()
    plugin = root / "worklog-session-probe"
    plugin.mkdir()
    shutil.copy2(SOURCE / "probe.py", plugin / "probe.py")
    shutil.copy2(SOURCE / "probe.html", plugin / "probe.html")
    dump(plugin / "plugin.json", {
        "name": "worklog-session-probe", "displayName": "workLog Session Probe",
        "description": "核验测试会话与合成项目的匹配关系", "version": "0.1.0",
    })
    command = [sys.executable, "-B", str(plugin / "probe.py"), str(root)]
    dump(plugin / "mcp_config.json", {"mcpServers": {
        "probe": {"command": command[0], "args": command[1:]}
    }})
    hook = {"type": "command", "command": shlex.join([*command, "hook"])}
    dump(plugin / "hooks.json", {"worklog-session-probe": {"SessionStart": [hook]}})

    # 仅改变 CLI 子进程的用户配置，与仓内测试夹具的隔离方式一致。
    env = dict(os.environ, HOME=str(profile), USERPROFILE=str(profile))

    def cli(project, *args, request=None):
        reply = subprocess.run([sys.executable, "-B", str(CLI), "--project", str(project), *args],
                               env=env, input=json.dumps(request or {}), text=True,
                               capture_output=True, check=True, timeout=15)
        return json.loads(reply.stdout)

    tasks = {}
    for name in ("Alpha", "Beta"):
        project = root / name
        project.mkdir()
        identity = cli(project, "init", request={"name": name})
        request = {key: identity[key] for key in ("project_id", "data_generation")}
        cli(project, "task-create", request={**request, "operation_id": f"probe-{name}", "title": name})
        task = cli(project, "task-get", "T001")["result"]
        tasks[name] = {"path": str(project), "project_id": identity["project_id"],
                       "task_id": task["task_id"], "number": task["number"]}
    if (tasks["Alpha"]["task_id"] == tasks["Beta"]["task_id"] or
            tasks["Alpha"]["project_id"] == tasks["Beta"]["project_id"]):
        raise RuntimeError("合成项目的身份需各自独立。")
    dump(root / "fixtures.json", tasks)
    dump(root / "cli.json", {"cli": str(CLI)})
    return plugin


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_directory", type=Path)
    print(prepare(parser.parse_args().new_directory.resolve()))
