#!/usr/bin/env python3
"""Package an Agy local installer with an existing, byte-identical public Skill ZIP."""

import argparse
import ast
import io
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from install import BATCH, PLUGIN, digest, extracted_skill, tree

HERE = Path(__file__).resolve().parent
PLUGIN_FILES = ('plugin.json', 'mcp_config.json', 'hooks.json', 'server.py', 'session.py', 'view.html', 'view.js')


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode()


def build(output, skill_archive, version):
    if not re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', version):
        raise ValueError('Agy 本地候选版本必须使用 X.Y.Z 格式。')
    skill = skill_archive.read_bytes()
    with TemporaryDirectory() as staging:
        release = extracted_skill(io.BytesIO(skill), Path(staging))
        skill_files = tree(Path(staging))
        followup = Path(staging) / 'scripts/worklog_followup.py'
        if not followup.is_file() or not any(
                isinstance(node, ast.FunctionDef) and node.name == 'automatic_record_from_host'
                for node in ast.parse(followup.read_bytes()).body):
            raise ValueError('公共 CLI／Skill 缺少 Agy 自动跟进支持。请使用同批构建的公共包。')
    plugin = {name: (HERE / name).read_bytes() for name in PLUGIN_FILES}
    manifest = json.loads(plugin['plugin.json'])
    if manifest['name'] != PLUGIN:
        raise ValueError('Agy 插件清单的名称不一致。')
    manifest['version'] = version
    plugin['plugin.json'] = json_bytes(manifest)
    # Agy discovers skills inside its plugin, while all four clients share the same public CLI.
    plugin['skills/worklog/SKILL.md'] = """---
name: worklog
description: 在 Antigravity 聊天中管理 workLog 任务、标签和工作记录。项目 AGENTS.md 要求自动跟进时，请加载本 Skill。
---

# workLog

## 在当前 Agy 聊天自动跟进

当项目 AGENTS.md 要求 workLog 自动跟进时，使用插件 MCP 工具，不需要从终端打开公共 Skill。

1. 调用 `agy_followup_context`。任务编号明确时传入 `task`，否则先读取待跟进任务。用户指定项目时，核对返回的项目名称、路径或 ID 确实匹配，再按任务 UUID 读取最新上下文。项目不匹配时不使用本会话自动写入。只有已授权且确有工作结果、待办或阻塞时才保存。多个任务都可能接收该结果时，先询问用户。讨论、查询和重复结果无需写入。
2. 确认任务开放，若有接手，必须由本次 Agy 会话拥有。用返回的项目 ID、数据代次、任务 UUID、最新修订、上下文位置以及当前接手的 `run_id`（如有）构造任务范围请求。调用 `agy_followup_record`，使用唯一 `operation_id`、`scope: "TASK"` 和 `records`。插件会填入真实来源。不要从聊天文本、工具参数或面板取得会话编号。
3. 每条记录提供 `kind`、`summary`、`body_md` 和 `details`。进展用 `PROGRESS`，并提供 `details: {"processed_scope": ["已验证的范围"], "impacts": []}`。新待办用 `TODO` 和 `details.status: "OPEN"`。新增阻塞用 `BLOCKER`，并在 `details` 中提供 `status: "OPEN"`、`blocked_work` 和 `unblock_condition`。保存前查重，保留实际依据。写入未获授权、结果归属不明或被其他会话接手时，说明原因并停止自动写入。
4. 写入成功后再汇报。回执不明时重试同一个完整请求。冲突时重新读取项目和任务上下文，排除已有记录后再提交。依据普通聊天权限追加记录，任务生命周期仍以用户明确指令为准。

## 其他操作

先读取公共 Skill `~/.agents/skills/worklog/SKILL.md`。该文件所在目录是本次调用的 Skill 目录，
其 `references/` 包含完整命令说明。首次调用时运行以下命令，核对实际加载的 CLI 版本。

```sh
python3 -B "$HOME/.agents/skills/worklog/scripts/worklog.py" release-version
```

请按公共 Skill 的项目、任务与版本校验使用同一 CLI。聊天缺少可信目录或会话信息时，
请让用户选择已登记项目，并用 `--project` 指向该项目。Agy 的 GUI 从同一公共运行时读取数据。
""".encode()
    metadata = {'plugin': PLUGIN, 'version': version, 'runtimeBatch': BATCH,
                'skillVersion': release['version'], 'skillSha256': digest(skill), 'skillFiles': skill_files}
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
