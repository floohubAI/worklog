"""Launch the exact cached Marketplace package without changing the chat directory."""

import json
import os
from pathlib import Path
import re
import sys


def installed_plugin_root(codex_home, version):
    if not isinstance(version, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
        return None
    cache = codex_home / "plugins/cache/worklog-codex/worklog-codex"
    for directory in (cache / version, cache / "local"):
        manifest = directory / ".codex-plugin/plugin.json"
        if manifest.is_file() and (directory / "server.py").is_file():
            info = json.loads(manifest.read_text(encoding="utf-8"))
            if info.get("name") == "worklog-codex" and info.get("version") == version:
                return directory
    return None


if __name__ == "__main__":
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    version = sys.argv[1]
    plugin = installed_plugin_root(codex_home, version)
    if plugin is None:
        raise SystemExit(f"找不到已安装的 workLog Codex Marketplace 插件 {version}。")
    os.environ["WORKLOG_CODEX_SESSION_HOME"] = str(codex_home)
    os.execv(sys.executable, [sys.executable, "-B", str(plugin / "server.py")])
