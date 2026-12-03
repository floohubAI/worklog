#!/usr/bin/env python3
"""构建供 DSH 安装及 npm 发布的自包含插件包。"""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


PLUGIN = Path(__file__).resolve().parent
ROOT = PLUGIN.parents[1]
sys.path.insert(0, str(ROOT))
from scripts.package_skill import NATIVE_EXECUTABLE, build_package


def build_bundle(output_dir, *, candidate_cli_version=None, candidate_plugin_version=None, macos_update_app=None):
    if candidate_plugin_version is not None and not re.fullmatch(
        r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", candidate_plugin_version
    ):
        raise ValueError("DSH 插件候选版本须为 X.Y.Z。")
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worklog-dsh-", dir=output_dir) as temporary:
        staging = Path(temporary)
        bundle = staging / "package"
        bundle.mkdir()
        for name in ("package.json", "cordis.patch.yml", "host.mjs", "client.js", "README.md"):
            shutil.copyfile(PLUGIN / name, bundle / name)
        if candidate_plugin_version is not None:
            manifest_file = bundle / "package.json"
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            manifest["version"] = candidate_plugin_version
            manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        skill_zip = build_package(staging, candidate_version=candidate_cli_version, macos_update_app=macos_update_app)
        with ZipFile(skill_zip) as archive:
            required = {
                "worklog/SKILL.md", "worklog/gui/panel.html", "worklog/gui-resource.json",
                "worklog/scripts/panel_assets.py", "worklog/scripts/panel_bridge.py",
            }
            if required.difference(archive.namelist()):
                raise ValueError("Skill 安装包缺少共享页面或操作桥。请从完整代码构建。")
            archive.extractall(bundle / "skills")
            if NATIVE_EXECUTABLE in archive.namelist():
                (bundle / "skills" / NATIVE_EXECUTABLE).chmod(0o755)
        result = subprocess.run(
            ["npm", "pack", str(bundle), "--ignore-scripts", "--offline",
             "--cache", str(staging / "npm-cache"), "--pack-destination", str(staging), "--json"],
            check=True, capture_output=True, text=True,
        )
        name = json.loads(result.stdout)[0]["filename"]
        package = output_dir / name
        (staging / name).replace(package)
        return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--candidate-cli-version")
    parser.add_argument("--candidate-plugin-version")
    parser.add_argument("--macos-update-app", type=Path, help="加入预编译的 macOS 更新详情 App。")
    args = parser.parse_args()
    print(build_bundle(args.output_dir, candidate_cli_version=args.candidate_cli_version,
                       candidate_plugin_version=args.candidate_plugin_version, macos_update_app=args.macos_update_app))


if __name__ == "__main__":
    main()
