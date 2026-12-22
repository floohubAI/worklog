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
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

from package_skill import build_package

from worklog_release import VERSION_NUMBER
from worklog_runtime_files import CODEX_FILES, PANEL_MODULES


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def assembled_payload(output_dir, *, candidate_version=None, candidate_cli_version=None, skill_zip=None,
                      bundle_skill=True):
    """Assemble plugin files once per bundle policy, for ZIP and Marketplace."""
    plugin = EXAMPLE / "worklog-panel"
    version = json.loads((plugin / "release-version.json").read_bytes())
    plugin_manifest = json.loads((plugin / ".codex-plugin/plugin.json").read_bytes())
    gui_release, released_gui_version = version["version"], plugin_manifest["version"]
    bundled_release = version["bundled_cli_version"]
    if f"gui-codex-v{released_gui_version}" != gui_release:
        raise ValueError("插件版本与 Codex GUI 发布版本不一致。")
    if candidate_cli_version is not None and candidate_version is None:
        raise ValueError("指定候选 CLI／Skill 时也需指定候选插件版本。")
    if candidate_version is not None:
        if not re.fullmatch(VERSION_NUMBER, candidate_version):
            raise ValueError("本机候选包需要 X.Y.Z 格式的插件版本。")
        plugin_manifest["version"] = candidate_version
        version["version"] = f"gui-codex-v{candidate_version}"
        version["bundled_cli_version"] = candidate_cli_version or bundled_release

    if skill_zip is None and not bundle_skill:
        raise ValueError("统一 Codex 插件需要同批公共 Skill 用于校验。")
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worklog-codex-build-", dir=output_dir) as temporary:
        package = skill_zip or build_package(Path(temporary), candidate_version=candidate_cli_version)
        if package.name != f"worklog-skill-{version['bundled_cli_version']}.zip":
            raise ValueError("公共 CLI／Skill 版本与 Codex GUI 发布清单不一致。")
        skill_data = package.read_bytes()
        package_name = package.name
        with ZipFile(package) as archive:
            shared = json.loads(archive.read("worklog/scripts/release-version.json"))
            files = {name.removeprefix("worklog/"): sha256(archive.read(name)).hexdigest()
                     for name in archive.namelist() if not name.endswith("/")}
    version["bundle_skill"] = bundle_skill
    version["runtimeBatch"] = shared["runtimeBatch"]
    if bundle_skill:
        version["skill_sha256"] = sha256(skill_data).hexdigest()
    else:
        version["skill_files"] = files
        version["sourceCommit"] = shared["sourceCommit"]

    sources = {
        ".agents/plugins/marketplace.json": EXAMPLE / ".agents/plugins/marketplace.json",
        "INSTALL.md": EXAMPLE / "INSTALL.md",
        "install.py": EXAMPLE / "install.py",
        "worklog-panel/worklog_install.py": EXAMPLE / "install.py",
    }
    sources.update({f"worklog-panel/{name}": plugin / name
                    for name in ("codex_skill_version.py", "marketplace_runtime.py", "server.py")})
    sources.update({f"worklog-panel/runtime/{name}": REPO / name for name in CODEX_FILES})
    sources.update({f"worklog-panel/runtime/{name}": REPO / "gui/shared" / name for name in PANEL_MODULES})
    payload = {name: source.read_bytes() for name, source in sources.items()}
    payload["worklog-panel/.codex-plugin/plugin.json"] = json_bytes(plugin_manifest)
    payload["worklog-panel/release-version.json"] = json_bytes(version)
    launcher = (EXAMPLE / "marketplace_launcher.py").read_text(encoding="utf-8")
    payload["worklog-panel/.mcp.json"] = json_bytes({"mcpServers": {"worklog-codex-panel": {
        "command": "/usr/bin/env",
        # Codex leaves the working directory at the active chat directory.
        "args": ["python3", "-I", "-B", "-c", launcher, plugin_manifest["version"]],
        "env_vars": ["CODEX_HOME"],
        "tool_timeout_sec": 335,
    }}})
    if bundle_skill:
        # Full ZIP install.py can use the versioned top-level package path.
        payload[package_name] = payload["worklog-panel/worklog-skill.zip"] = skill_data
    else:
        catalog = json.loads(payload[".agents/plugins/marketplace.json"])
        catalog["name"] = "worklog-codex"
        payload[".agents/plugins/marketplace.json"] = json_bytes(catalog)
        payload["INSTALL.md"] = (
            "此 Codex 插件依赖同批公共 CLI／Skill。请在交付件根目录运行 install-worklog.pyz。\n"
        ).encode()
    archive_root = f"worklog-codex-gui-v{plugin_manifest['version']}"
    if candidate_version is not None and bundle_skill:
        docs = payload["INSTALL.md"].decode()
        docs = docs.replace(f"worklog-codex-gui-v{released_gui_version}", archive_root)
        docs = docs.replace(gui_release, version["version"])
        docs = docs.replace(f"`{bundled_release}`", f"`{version['bundled_cli_version']}`")
        payload["INSTALL.md"] = ("# 本机 Dashboard 候选包\n\n" + docs).encode()
    return archive_root, payload


def write_full_package(output_dir, archive_root, payload):
    full = dict(payload)
    # Both channel formats carry the same plugin. ZIP also carries root instructions and installer.
    # A single embedded archive is sufficient for both the launcher and independent installer.
    bundled = next((name for name in full if name.startswith("worklog-skill-") and name.endswith(".zip")), None)
    if bundled is not None:
        full.pop("worklog-panel/worklog-skill.zip")
    full["sha256.json"] = json_bytes({name: sha256(data).hexdigest() for name, data in full.items()})
    output = output_dir / f"{archive_root}-full.zip"
    with TemporaryDirectory(prefix=".worklog-codex-zip-", dir=output_dir) as temporary:
        staged = Path(temporary) / output.name
        with ZipFile(staged, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in sorted(full.items()):
                member = ZipInfo(f"{archive_root}/{name}")
                member.create_system = 3
                member.external_attr = (stat.S_IFREG | 0o644) << 16
                member.compress_type = ZIP_DEFLATED
                archive.writestr(member, data)
        staged.replace(output)
    return output


def write_marketplace(output_dir, payload):
    destination = output_dir / "codex-marketplace"
    if destination.exists():
        raise ValueError(f"目标目录已存在。请选择新的输出目录 {destination}。")
    with TemporaryDirectory(prefix=".worklog-codex-marketplace-", dir=output_dir) as temporary:
        root = Path(temporary) / "source"
        for name, data in payload.items():
            if name.startswith("worklog-panel/") or name == ".agents/plugins/marketplace.json":
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        catalog_path = root / ".agents/plugins/marketplace.json"
        catalog = json.loads(catalog_path.read_bytes())
        if catalog["name"] != "worklog-codex":
            catalog["name"] = "worklog-codex"
            catalog_path.write_bytes(json_bytes(catalog))
        root.rename(destination)
    return destination


def build_full_package(output_dir, **options):
    return write_full_package(output_dir, *assembled_payload(output_dir, **options))


def build_marketplace(output_dir, **options):
    _, payload = assembled_payload(output_dir, **options)
    return write_marketplace(output_dir, payload)


def build_release_assets(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worklog-codex-release-", dir=output_dir) as temporary:
        staging = Path(temporary)
        archive = build_full_package(staging)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=REPO / "dist")
    variant = parser.add_mutually_exclusive_group()
    variant.add_argument("--candidate-version", help="指定本机候选包的插件版本（X.Y.Z）")
    variant.add_argument("--release-assets", action="store_true", help="同时生成下载脚本和 SHA-256 校验文件。")
    parser.add_argument("--marketplace", action="store_true", help="生成可提交到 Git 分支的 Codex Marketplace 目录。")
    parser.add_argument("--candidate-cli-version", help="随包的本机 CLI／Skill 候选版本（vX.Y.Z）")
    args = parser.parse_args()
    if args.candidate_cli_version and not args.candidate_version:
        parser.error("--candidate-cli-version 需要同时指定 --candidate-version")
    if args.release_assets and args.marketplace:
        parser.error("--release-assets 和 --marketplace 不能同时使用")
    output_dir = args.output_dir.resolve()
    if args.release_assets:
        for asset in build_release_assets(output_dir):
            print(asset)
    elif args.marketplace:
        print(build_marketplace(output_dir, candidate_version=args.candidate_version,
                                candidate_cli_version=args.candidate_cli_version))
    else:
        print(build_full_package(output_dir, candidate_version=args.candidate_version,
                                 candidate_cli_version=args.candidate_cli_version))


if __name__ == "__main__":
    main()
