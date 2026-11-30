#!/usr/bin/env python3
"""Install or upgrade workLog through Codex's native repository Marketplace."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp

from install import InstallError, checked_run, exists, find_codex, locked, restore_disabled_plugin
from marketplace_launcher import installed_plugin_root


SOURCE = "https://github.com/floohubAI/worklog.git"
SOURCE_REF = "codex-marketplace"
MARKET = "worklog-codex"
PLUGIN = "worklog-codex@worklog-codex"
LEGACY = "worklog-codex@worklog-codex-local"


def verify_runtime(plugin, codex_home, environment):
    resource = "ui://worklog-codex-panel/panel"
    request = {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": resource}}
    manifest = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))
    launch = manifest["mcpServers"]["worklog-codex-panel"]
    result = subprocess.run(
        [launch["command"], *launch["args"]],
        input=json.dumps(request) + "\n", cwd=codex_home, text=True, capture_output=True,
        env=environment, timeout=20,
    )
    if result.returncode:
        raise InstallError(result.stderr.strip() or "无法启动 Marketplace 的 workLog MCP。")
    response = json.loads(result.stdout)
    if "error" in response:
        raise InstallError(response["error"]["message"])
    if response["result"]["contents"][0]["uri"] != resource:
        raise InstallError("workLog MCP 未返回共享页面。")


def install_marketplace(codex, codex_home, *, source=SOURCE, ref=None, upgrade=False, migrate=False):
    source = os.fspath(source)
    if ref is None and source == SOURCE:
        ref = SOURCE_REF
    source_path = Path(source).expanduser()
    if source_path.is_dir():
        source = str(source_path.resolve())
    environment = {**os.environ, "CODEX_HOME": str(codex_home)}

    def native(*args):
        return checked_run([str(codex), "plugin", *args], codex_home, environment)

    def installed():
        return {item["pluginId"]: item for item in json.loads(native("list", "--json"))["installed"]}

    def markets():
        return {item["name"]: item for item in json.loads(native("marketplace", "list", "--json"))["marketplaces"]}

    with locked(codex_home, ".worklog-codex-install.lock"):
        initial = installed()
        references = markets()
        market = references.get(MARKET)
        previous = initial.get(PLUGIN)
        legacy_plugin = initial.get(LEGACY)
        legacy_skill = codex_home / "skills/worklog"
        if (legacy_plugin or exists(legacy_skill)) and not migrate:
            raise InstallError("检测到旧 ZIP 插件或旧路径的 workLog Skill。请使用 --migrate 确认迁移。")
        if market and market.get("marketplaceSource", {}).get("source") not in {source, None}:
            raise InstallError("同名 workLog Marketplace 已登记到其他来源。请先核对 Codex 插件设置。")

        moved_skill = None
        if exists(legacy_skill):
            backup_parent = codex_home / "worklog-skill-backups"
            backup_parent.mkdir(exist_ok=True)
            moved_skill = Path(mkdtemp(prefix="marketplace-", dir=backup_parent)) / legacy_skill.name
            legacy_skill.rename(moved_skill)
        stage = "登记仓库 Marketplace"
        try:
            if market is None:
                arguments = ["marketplace", "add", source]
                if ref:
                    arguments.extend(["--ref", ref])
                native(*arguments)
            elif upgrade:
                native("marketplace", "upgrade", MARKET)
            stage = "安装并验证新版插件"
            report = installed().get(PLUGIN)
            if report is None:
                native("add", PLUGIN, "--json")
                report = installed()[PLUGIN]
                if legacy_plugin and not legacy_plugin["enabled"]:
                    restore_disabled_plugin(str(codex), codex_home, environment, PLUGIN)
                    report = installed()[PLUGIN]
            plugin = installed_plugin_root(codex_home, report["version"])
            if plugin is None:
                raise InstallError(f"找不到与 Codex 登记一致的插件缓存 {report['version']}。")
            verify_runtime(plugin, codex_home, environment)
            if legacy_plugin:
                stage = "移除旧 ZIP 插件登记"
                native("remove", LEGACY)
        except (Exception, KeyboardInterrupt) as error:
            # Keep a pre-existing native installation and any valid shared Skill on retry.
            try:
                if moved_skill is not None and not exists(legacy_skill):
                    moved_skill.rename(legacy_skill)
                    moved_skill.parent.rmdir()
                if previous is None and PLUGIN in installed():
                    native("remove", PLUGIN)
                if market is None and MARKET in markets():
                    native("marketplace", "remove", MARKET)
            except (InstallError, KeyError, ValueError, OSError) as recovery_error:
                raise InstallError(f"Codex Marketplace {stage}失败。{error}。恢复失败。{recovery_error}") from error
            raise InstallError(f"Codex Marketplace {stage}失败。{error}") from error

        state = "installed" if previous is None else ("reused" if previous["version"] == report["version"] else "upgraded")
        skill = Path.home() / ".agents/skills/worklog"
        skill_manifest = json.loads((skill / "scripts/release-version.json").read_text(encoding="utf-8"))
        return {"state": state, "plugin": PLUGIN, "version": report["version"], "enabled": report["enabled"],
                "profile": str(codex_home), "installedPath": str(plugin), "source": source, "ref": ref,
                "skill": str(skill), "skillVersion": skill_manifest["version"],
                "legacySkillBackup": str(moved_skill) if moved_skill is not None else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "upgrade"])
    parser.add_argument("--codex", help="Codex CLI 可执行文件路径")
    parser.add_argument("--source", default=SOURCE, help="Git 仓库地址或本地 Marketplace 目录")
    parser.add_argument("--ref", help="选择 Git 分支或标签")
    parser.add_argument("--migrate", action="store_true", help="验证后移除旧 ZIP 插件登记并备份旧路径的 Skill")
    args = parser.parse_args()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    try:
        report = install_marketplace(find_codex(args.codex), home, source=args.source, ref=args.ref,
                                     migrate=args.migrate, upgrade=args.action == "upgrade")
    except (InstallError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
