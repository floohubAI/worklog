#!/usr/bin/env python3
"""Package an Agy local installer with an existing, byte-identical public Skill ZIP."""

import argparse
import io
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from install import BATCH, PLUGIN, digest, extracted_skill, tree

HERE = Path(__file__).resolve().parent
PLUGIN_FILES = ('plugin.json', 'mcp_config.json', 'server.py', 'session.py', 'view.html', 'view.js')


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode()


def build(output, skill_archive, version):
    if not re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', version):
        raise ValueError('Agy 本地候选版本必须使用 X.Y.Z 格式。')
    skill = skill_archive.read_bytes()
    with TemporaryDirectory() as staging:
        release = extracted_skill(io.BytesIO(skill), Path(staging))
        skill_files = tree(Path(staging))
    plugin = {name: (HERE / name).read_bytes() for name in PLUGIN_FILES}
    manifest = json.loads(plugin['plugin.json'])
    if manifest['name'] != PLUGIN:
        raise ValueError('Agy 插件清单的名称不一致。')
    manifest['version'] = version
    plugin['plugin.json'] = json_bytes(manifest)
    metadata = {'plugin': PLUGIN, 'version': version, 'runtimeBatch': BATCH,
                'skillVersion': release['version'], 'skillSha256': digest(skill), 'skillFiles': skill_files}
    metadata.update({key: release[key] for key in ('deliveryBatch', 'sourceCommit', 'productVersion', 'deliveryProfile')
                     if key in release})
    plugin['release-version.json'] = json_bytes(metadata)
    contents = {'plugin/' + name: data for name, data in plugin.items()}
    metadata['pluginFiles'] = {name: digest(data) for name, data in plugin.items()}
    contents.update({'bundle.json': json_bytes(metadata), 'skill.zip': skill,
                     'install.py': (HERE / 'install.py').read_bytes(),
                     'INSTALL.md': (HERE / 'INSTALL.md').read_bytes()})
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f'worklog-agy-{version}-local.zip'
    with NamedTemporaryFile(dir=output, delete=False) as handle:
        temp = Path(handle.name)
    try:
        with ZipFile(temp, 'w') as zipped:
            for name, data in sorted(contents.items()):
                member = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.external_attr = 0o100644 << 16
                zipped.writestr(member, data, compress_type=ZIP_DEFLATED)
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--skill', required=True, type=Path, help='本批次已生成的公共 CLI／Skill ZIP。')
    parser.add_argument('--version', required=True, help='本地插件候选版本，如 0.90.0。')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    print(build(args.output_dir, args.skill, args.version))


if __name__ == '__main__':
    main()
