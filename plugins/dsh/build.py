#!/usr/bin/env python3
"""构建供 DSH 安装及 npm 发布的自包含插件包。"""

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


PLUGIN = Path(__file__).resolve().parent
ROOT = PLUGIN.parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_npm import pack, stage_package
from scripts.package_skill import build_package


def build_bundle(output_dir, *, candidate_cli_version=None, candidate_plugin_version=None, skill_zip=None):
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worklog-dsh-", dir=output_dir) as temporary:
        staging = Path(temporary)
        bundle = staging / "package"
        stage_package(PLUGIN, bundle, candidate_plugin_version, generated=("skills",))
        package = skill_zip or build_package(staging, candidate_version=candidate_cli_version)
        with ZipFile(package) as archive:
            required = {
                "worklog/SKILL.md", "worklog/gui/panel.html", "worklog/gui-resource.json",
                "worklog/scripts/panel_assets.py", "worklog/scripts/panel_bridge.py",
            }
            if required.difference(archive.namelist()):
                raise ValueError("Skill 安装包缺少共享页面或操作桥。请从完整代码构建。")
            archive.extractall(bundle / "skills")
        packed = pack(bundle, staging, staging / "npm-cache")
        return packed.replace(output_dir / packed.name)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--candidate-cli-version")
    parser.add_argument("--candidate-plugin-version")
    args = parser.parse_args()
    print(build_bundle(args.output_dir, candidate_cli_version=args.candidate_cli_version,
                       candidate_plugin_version=args.candidate_plugin_version))


if __name__ == "__main__":
    main()
