# 公共 CLI 与 Skill 调用

本文说明当前源码中的 CLI。使用已发布的 v0.10.3 时，请以[该版本的 CLI 指南](https://github.com/floohubAI/worklog/blob/v0.10.3/docs/cli.md)为准。

## 运行

使用 Python 3.9 或以上版本及仓库源码，或使用 Skill 包的完整 `scripts/` 目录。标准库提供 SQLite 支持。默认使用当前目录，多个客户端也可显式指定同一项目根。`init` 是显式操作，每个实际项目应分别初始化。上下文读写、摘要筛选和旧库备份升级见 [项目上下文 CLI](context-cli.md)。

```sh
WORKLOG_REPO="/path/to/workLog"
PROJECT="$(mktemp -d)"
CLI="$WORKLOG_REPO/worklog.py"
printf '%s\n' '{"name":"北辰合成项目"}' | python3 "$CLI" --project "$PROJECT" init
python3 "$CLI" --project "$PROJECT" identity
python3 "$CLI" --version
```

数据位于项目根下的 `.worklog/worklog.sqlite3`。同一位置用原名称重试 `init` 返回原项目身份。用不同名称会收到 `already_initialized`。目录移动时应移动目录及其完整数据，并核对项目身份。

公开只读命令默认使用 2.0，支持 schema 4 和 5。也可在公开只读子命令前显式传入 `--protocol-version 2.0`。显式请求 1.0 会返回 `invalid_input`。旧库可用 `context` 核对身份及 schema 版本。升级时先用 `backup` 创建一致备份，再用 `upgrade` 执行升级。本地命令直接调用。 [公开只读协议](read-protocol.md) · [旧库升级](context-cli.md#备份和升级)

## 输入和回执

成功和失败都向 stdout 写一行 UTF-8 JSON。`init`、任务写命令和项目级 `record` 从 stdin 读取一个 UTF-8 JSON 对象。程序退出后再消费输出。成功回执的 `protocol_version` 为 `2.0`。写操作的 `result` 保持对应命令的回执结构。帮助和版本开关输出可读文本。

| 命令 | 输入或参数 | 成功结果 `result` |
| --- | --- | --- |
| `init` | `name`。用户明确授权时可传 `--enable-followup`。 | 项目名称和 CLI 声明的公开只读能力。初始化会补写 `AGENTS.md` 并建立同目录绑定。新项目使用 schema 5。已有 schema 4 的库可直接使用协议 2.0，schema 1～3 的库需要先备份并显式升级。 |
| `task-create` | 公共写入字段与 `title`。schema 4 及以上可另传 `priority`，schema 5 可传 `tags` 字符串数组。 | 变化回执，含新任务 ID、项目内编号和版本 |
| `task-get T001` | 任务编号或内部 `task_id` | 返回任务的基础状态、显示状态、归档标记、优先级、接手及记录引用。完成的任务含 `completion`。 |
| `task-start` | 公共写入字段、`task_id`、`expected_revision` | `result.task` 为 `IN_PROGRESS`。无需接手。 |
| `task-pause` | 与 `task-start` 相同 | schema 5 可暂停 `TODO` 或 `IN_PROGRESS`，保存来源并保留已有接手。 |
| `task-resume` | 与 `task-start` 相同 | 恢复到服务端保存的原状态并保留已有接手。schema 4 的旧暂停来源固定为 `IN_PROGRESS`。 |
| `task-complete` | 与 `task-start` 相同，另加 `completed_scope` 和 `evidence`。可传 `todo_dispositions`。 | `result.task` 为 `DONE`，含 `completion` 和原文引用。详见[开始和完成任务](context-cli.md#开始和完成任务)。 |
| `task-add-tags`、`task-remove-tags` | 公共写入字段、`task_id`、`expected_revision`、非空 `tags` 数组，要求 schema 5 | 添加或移除当前任务的标签。`result.task.tags` 按加入顺序返回完整标签。 |
| `task-set-priority` | 公共写入字段、`task_id`、`expected_revision`、`priority` | `result.task` 含提交后的优先级和任务版本。详见[设置任务优先级](context-cli.md#设置任务优先级)。 |
| `identity`、`snapshot`、`changes`、`entry-get` | 见[只读协议](read-protocol.md) | 项目身份、快照、增量或原始工作记录 |

人工写入字段包括 `operation_id`、`project_id` 和 `data_generation`。操作 ID 由调用方生成。下例中的项目身份及代次替换为实际读取值。

```json
{"operation_id":"order-check-1","project_id":"<project_id>","data_generation":"<data_generation>","title":"核对样例订单金额"}
```

已有 `claim`、`checkpoint`、`handoff` 的结果可用 `lookup --legacy-command <命令>` 和原始输入查证。原有进展和交接原文可用 `entry-get` 读取。

| 退出码 | 判定和调用方行为 |
| --- | --- |
| 0 | 成功，保存原始回执或继续查询 |
| 2 | `invalid_input` 或 `invalid_project_path`，更正参数 |
| 3 | `not_initialized`、`task_not_found` 或 `entry_not_found`，核对项目或对象 |
| 4 | 接手、任务版本、操作、项目身份、增量编号或分页标记冲突。根据 `error.code` 刷新或请用户处理 |
| 5 | `database_busy`，等待后用原请求和原操作 ID 重试 |
| 6 | `unsupported_schema`、`storage_error` 等，保留原请求并排查 |

任务状态操作及相关读取可能返回以下错误。

| `error.code` | 含义与处理 |
| --- | --- |
| `task_state_conflict` | 当前状态不允许请求的操作。用 `context --task` 获取最新状态。 |
| `invalid_evidence` | 依据不存在、归属不符或不是合格的有效记录。定位可用的原文后调整请求。 |
| `task_blocked` | 有未解除的任务级阻塞。先按现有记录流程处理。 |
| `todo_disposition_required` | 仍开放的任务待办需要逐项处置说明。刷新待办并补充说明。 |
| `upgrade_required` | 当前 schema 低于命令要求。使用项目授权的一致备份及显式升级流程。 |
| `cursor_stale` | 公开增量上次读到的编号早于最早接续编号。从新快照开始。本地摘要的分页标记失效时从第一页重新查询。 |
| `cursor_ahead` | 公开增量上次读到的编号高于当前最新编号。先核对身份与数据历史，确认后用新快照恢复。 |

## 设置本机自动跟进权限

新项目默认关闭自动跟进权限。`init` 在工作根目录添加一段通用 workLog 指令，保留原 `AGENTS.md` 的内容和权限，并建立同目录绑定。已有项目也可先预览，再按用户确认补写指令或授权。管理项目与聊天工作目录分开时，管理项目需要先出现在 `projects list` 中。补写和授权都不会修改任务或历史记录。

```sh
python3 -B "$CLI" --project "$PROJECT" followup preview --work-dir "$WORK_DIR"
python3 -B "$CLI" --project "$PROJECT" followup apply --work-dir "$WORK_DIR" \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION" --write-instructions --enable
python3 -B "$CLI" followup status --work-dir "$WORK_DIR"
```

需要撤销时，使用已确认的项目身份，并重新查看状态。

```sh
python3 -B "$CLI" --project "$PROJECT" followup disable \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION"
python3 -B "$CLI" followup status --work-dir "$WORK_DIR"
```

- `preview` 只读，返回规范路径、目标 `AGENTS.md`、项目 ID 和数据代次。指令文件有问题时，回执会显示 `instructions_error`。用预览回执中的两个 ID 填写 `apply` 的参数。
- `apply` 可以单用 `--write-instructions` 补写共享指令并保存目录绑定，也可以单用 `--enable` 给当前用户授权。管理项目和工作目录相同且共享指令已就绪时，单独授权也会保存同目录绑定。用户确认两项操作时可以同时传入两个开关。
- `status` 使用确切的聊天工作根目录，返回有效的 `result.project` 和当前许可。显式传入 `--project` 时，CLI 会核对解析结果是否与指定的管理项目一致。只有绑定有效、指令就绪且本机已授权时，`result.can_write` 才为 `true`。读取状态不会创建本机配置。绑定和授权保存在当前用户的 `~/.local/share/worklog/followup.sqlite3`，四端共用。
- `disable` 根据管理项目和两个已确认的 ID 撤销本机授权。撤销立即反映到 `status`，共享指令和绑定会保留。
- `followup_setup_failed` 的 `error.details.failed_step`、`reason` 和 `steps` 会说明是否已写入指令及本机步骤的失败原因。按回执修复后重试同一操作，已完成的文件不会重写。新项目登记失败仍通过 `projects register` 修复，然后可以重试初始化补齐指令和绑定。

## 从普通聊天使用 workLog

Codex、OpenCode、DeepSeek Harness 和 Agy 均在聊天的实际工作目录加载同一份 Skill，每次调用携带 `--chat`。先查询绑定、项目和任务，再按明确委托或已开启的跟进权限保存有依据的记录。普通明确委托可以在自动跟进关闭时执行，开关仍关闭。聊天中的工作概览、历史日报和周报只读取当前绑定项目，跨项目统计及报表设置仍通过 Dashboard 操作。

```sh
python3 -B "$CLI" --chat followup_get </dev/null
printf '%s\n' '{"task":"T001"}' | python3 -B "$CLI" --chat task_get
python3 -B "$CLI" --chat record_write < request.json
printf '%s\n' '{"operation_id":"<operation ID>"}' | python3 -B "$CLI" --chat operation_get
```

`record_write` 按任务分别提交。同一任务关联的进展、阻塞或待办一起保存，每个成功分项有独立回执。丢回复时查询原操作。只有手上有未提交或已回滚的确证，并重新核对了权限及版本，才能重新发起剩余项。 [聊天命令与请求格式](../skills/worklog/references/commands.md)

公共工具校验来源、权限、任务版本和重复提交。日常开始和完成任务见[开始和完成任务](context-cli.md#开始和完成任务)，安装见 [workLog Skill 安装包](skill.md)。

## 从不同目录复跑

下面在临时目录初始化一个合成项目，再从两个不同的目录指定同一个项目路径。两个调用应返回同一个项目身份和数据代次。此示例不需要启动宿主。

```sh
WORKLOG_REPO="/path/to/workLog"
CLI="$WORKLOG_REPO/worklog.py"
CASE="$(mktemp -d)"
mkdir "$CASE/project" "$CASE/caller-a" "$CASE/caller-b"
printf '%s\n' '{"name":"合成项目"}' | python3 -B "$CLI" --project "$CASE/project" init
(cd "$CASE/caller-a" && python3 -B "$CLI" --project "$CASE/project" identity)
(cd "$CASE/caller-b" && python3 -B "$CLI" --project "$CASE/project" identity)
```

历史接力示例见 [v0.1.0 示例](https://github.com/floohubAI/worklog/tree/v0.1.0/examples)。

## CLI 任务标签

创建任务时可以分别提供标题和标签，例如 `"title": "整理报价单", "tags": ["售前", "客户A"]`。已有任务用 `task-add-tags` 或 `task-remove-tags`。这两个命令同样读取 JSON，例如下面的请求字段。请从该项目的 `identity` 和 `task-get T001` 取得实际身份和修订，每次新操作使用自己的操作 ID，重试使用原请求。

```json
{"operation_id":"示例操作","project_id":"项目 ID","data_generation":"数据代次","task_id":"T001","expected_revision":1,"tags":["#售前","＃客户A"]}
```

标签名支持 Unicode 字母、组合标记、数字、下划线和连字符。开头的半角或全角井号可以省略。名称按完整文字和大小写匹配，每个任务的同名标签只保存一次。在一条任务上移除标签后，其他任务的标签仍然保留。

```sh
python3 -B "$CLI" --project "$PROJECT" task-get T001
python3 -B "$CLI" --project "$PROJECT" summaries --type task --tag 售前 --tag 客户A --status TODO --priority p1
```

多个 `--tag` 按任一匹配，再与项目、任务状态和优先级取交集，之后按现有规则分页。`context --task T001`、任务摘要、公开协议 2.0 单任务和快照均可读取标签。协议增量携带每次提交时的任务标签。
