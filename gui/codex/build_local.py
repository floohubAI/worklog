#!/usr/bin/env python3
"""从 workLog 源码构建可独立安装的 Codex GUI 完整包。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import re
import stat
import sys

EXAMPLE = Path(__file__).resolve().parent
REPO = EXAMPLE.parent.parent
sys.path.insert(0, str(REPO / "scripts"))

from package_skill import build_package

PLUGIN_FILES = (
    ".codex-plugin/plugin.json", "codex_skill_version.py",
    "release-version.json", "server.py",
)
RUNTIME_FILES = (
    "worklog_context.py", "worklog_projects.py", "worklog_release.py",
    "worklog_store.py", "worklog_summaries.py", "worklog_weekly.py", "worklog_schedule.py",
    "worklog_daily.py", "worklog_update.py", "worklog_update_native.py", "worklog_update_sources.py",
)


def build_full_package(output_dir, *, candidate_version=None, candidate_cli_version=None, macos_update_app=None):
    plugin = EXAMPLE / "worklog-panel"
    version = json.loads((plugin / "release-version.json").read_text(encoding="utf-8"))
    plugin_manifest = json.loads((plugin / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    gui_release = version["version"]
    released_gui_version = plugin_manifest["version"]
    if f"gui-codex-v{released_gui_version}" != gui_release:
        raise ValueError("插件版本与 Codex GUI 发布版本不一致。")
    bundled_release = version["bundled_cli_version"]
    if candidate_cli_version is not None and candidate_version is None:
        raise ValueError("指定候选 CLI／Skill 时也需指定候选插件版本。")
    if candidate_version is not None:
        if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", candidate_version):
            raise ValueError("本机候选包需要 X.Y.Z 格式的插件版本。")
        plugin_manifest["version"] = candidate_version
        version["version"] = f"gui-codex-v{candidate_version}"
        if candidate_cli_version is not None:
            version["bundled_cli_version"] = candidate_cli_version
    archive_root = f"worklog-codex-gui-v{plugin_manifest['version']}"
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{archive_root}-full.zip"
    with TemporaryDirectory(prefix=".worklog-codex-build-", dir=output_dir) as temporary:
        package = build_package(Path(temporary), candidate_version=candidate_cli_version,
                                macos_update_app=macos_update_app)
        if package.name != f"worklog-skill-{version['bundled_cli_version']}.zip":
            raise ValueError("随包 CLI／Skill 版本与 Codex GUI 发布清单不一致。")
        sources = {
            ".agents/plugins/marketplace.json": EXAMPLE / ".agents/plugins/marketplace.json",
            "INSTALL.md": EXAMPLE / "INSTALL.md",
            "install.py": EXAMPLE / "install.py",
            package.name: package,
        }
        sources.update({f"worklog-panel/{name}": plugin / name for name in PLUGIN_FILES})
        sources.update({f"worklog-panel/runtime/{name}": REPO / name for name in RUNTIME_FILES})
        sources.update({
            f"worklog-panel/runtime/{name}": REPO / "gui/shared" / name
            for name in ("material_actions.py", "materials.py", "panel_assets.py", "panel_tools.py",
                         "project_panel.py", "task_actions.py")
        })
        payload = {name: source.read_bytes() for name, source in sources.items()}
        if candidate_version is not None:
            for name, manifest in (
                (".codex-plugin/plugin.json", plugin_manifest), ("release-version.json", version),
            ):
                payload[f"worklog-panel/{name}"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
            docs = payload["INSTALL.md"].decode()
            docs = docs.replace(f"worklog-codex-gui-v{released_gui_version}", archive_root)
            docs = docs.replace(gui_release, version["version"])
            docs = docs.replace(f"`{bundled_release}`", f"`{version['bundled_cli_version']}`")
            payload["INSTALL.md"] = ("# 本机 Dashboard 候选包\n\n"
                "此包用于本机验收。安装后从 Codex 主侧栏应用列表打开或固定 workLog Dashboard。"
                "聊天右侧可以继续使用 workLog 项目侧栏。\n\n" + docs).encode()
        payload["sha256.json"] = (
            json.dumps({name: sha256(data).hexdigest() for name, data in payload.items()},
                       indent=2, sort_keys=True) + "\n"
        ).encode()
        staged_zip = Path(temporary) / output.name
        with ZipFile(staged_zip, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in sorted(payload.items()):
                member = ZipInfo(f"{archive_root}/{name}")
                member.create_system = 3
                member.external_attr = (stat.S_IFREG | 0o644) << 16
                member.compress_type = ZIP_DEFLATED
                archive.writestr(member, data)
        staged_zip.replace(output)
    return output


def build_release_assets(output_dir, *, macos_update_app=None):
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worklog-codex-release-", dir=output_dir) as temporary:
        staging = Path(temporary)
        archive = build_full_package(staging, macos_update_app=macos_update_app)
        version = archive.name.removeprefix("worklog-codex-gui-").removesuffix("-full.zip")
        digest = sha256(archive.read_bytes()).hexdigest()

        launcher = staging / "install-codex.sh"
        template = (EXAMPLE / launcher.name).read_text(encoding="utf-8")
        launcher.write_text(
            template.replace("@RELEASE_TAG@", f"gui-codex-{version}")
                    .replace("@ARCHIVE_NAME@", archive.name)
                    .replace("@ARCHIVE_SHA256@", digest),
            encoding="utf-8",
        )
        launcher.chmod(0o755)

        checksums = staging / "SHA256SUMS"
        launcher_digest = sha256(launcher.read_bytes()).hexdigest()
        checksums.write_text(
            f"{digest}  {archive.name}\n{launcher_digest}  {launcher.name}\n",
            encoding="utf-8",
        )
        return tuple(asset.replace(output_dir / asset.name) for asset in (archive, launcher, checksums))


def build_marketplace(output_dir, *, candidate_version=None, candidate_cli_version=None, macos_update_app=None):
    """Stage a Git marketplace root without replacing the installed ZIP channel."""
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "codex-marketplace"
    if destination.exists():
        raise ValueError(f"目标目录已存在。请选择新的输出目录 {destination}。")
    with TemporaryDirectory(prefix=".worklog-codex-marketplace-", dir=output_dir) as temporary:
        staging = Path(temporary)
        bundle = build_full_package(staging, candidate_version=candidate_version,
                                    candidate_cli_version=candidate_cli_version, macos_update_app=macos_update_app)
        root = staging / "source"
        catalog_path = root / ".agents/plugins/marketplace.json"
        catalog_path.parent.mkdir(parents=True)
        with ZipFile(bundle) as archive:
            entries = {name.partition("/")[2]: archive.read(name) for name in archive.namelist()}
        for name, data in entries.items():
            if name.startswith("worklog-panel/"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        catalog = json.loads(entries[".agents/plugins/marketplace.json"])
        catalog["name"] = "worklog-codex"
        catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        plugin = root / "worklog-panel"
        (plugin / "marketplace_runtime.py").write_bytes(
            (EXAMPLE / "worklog-panel/marketplace_runtime.py").read_bytes()
        )
        (plugin / "worklog_install.py").write_bytes(entries["install.py"])
        version_path = plugin / "release-version.json"
        version = json.loads(version_path.read_text(encoding="utf-8"))
        skill_archive = entries[f"worklog-skill-{version['bundled_cli_version']}.zip"]
        (plugin / "worklog-skill.zip").write_bytes(skill_archive)
        version["skill_sha256"] = sha256(skill_archive).hexdigest()
        version_path.write_text(json.dumps(version, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        launcher = (EXAMPLE / "marketplace_launcher.py").read_text(encoding="utf-8")
        mcp = {"mcpServers": {"worklog-codex-panel": {
            "command": "/usr/bin/env",
            # The tested Codex compatibility manifest leaves cwd at the chat directory.
            "args": ["python3", "-I", "-B", "-c", launcher, version["version"].removeprefix("gui-codex-v")],
            "env_vars": ["CODEX_HOME"],
        }}}
        (plugin / ".mcp.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        root.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=REPO / "dist")
    variant = parser.add_mutually_exclusive_group()
    variant.add_argument("--candidate-version", help="指定本机候选包的插件版本（X.Y.Z）")
    variant.add_argument("--release-assets", action="store_true", help="同时生成下载脚本和 SHA-256 校验文件。")
    parser.add_argument("--marketplace", action="store_true", help="生成可提交到 Git 分支的 Codex Marketplace 目录。")
    parser.add_argument("--candidate-cli-version", help="随包的本机 CLI／Skill 候选版本（vX.Y.Z）")
    parser.add_argument("--macos-update-app", type=Path, help="将预编译的更新详情 App 加入随包 Skill。")
    args = parser.parse_args()
    if args.candidate_cli_version and not args.candidate_version:
        parser.error("--candidate-cli-version 需要同时指定 --candidate-version")
    if args.release_assets and args.marketplace:
        parser.error("--release-assets 和 --marketplace 不能同时使用")
    output_dir = args.output_dir.resolve()
    if args.release_assets:
        for asset in build_release_assets(output_dir, macos_update_app=args.macos_update_app):
            print(asset)
    elif args.marketplace:
        print(build_marketplace(output_dir, candidate_version=args.candidate_version,
                                candidate_cli_version=args.candidate_cli_version,
                                macos_update_app=args.macos_update_app))
    else:
        print(build_full_package(output_dir, candidate_version=args.candidate_version,
                                 candidate_cli_version=args.candidate_cli_version,
                                 macos_update_app=args.macos_update_app))


if __name__ == "__main__":
    main()
