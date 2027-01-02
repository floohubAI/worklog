# workLog 安装、升级和重装

从 [workLog v1.1.5 正式发布页](https://github.com/floohubAI/worklog/releases/tag/v1.1.5)取得[统一交付 ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-v1.1.5.zip)和 [SHA-256 校验文件](https://github.com/floohubAI/worklog/releases/download/v1.1.5/SHA256SUMS)，校验后解压。本指南也适用于包含 `delivery.json` 和 `install-worklog.pyz` 的开发候选包。维护 CLI／Skill v0.10.3 请使用[旧版安装指南](https://github.com/floohubAI/worklog/blob/v0.10.3/docs/user-guide.md#1-安装)。

统一入口支持初次安装、全量升级和故障重装。Codex 和 OpenCode 使用公共 CLI／Skill 目录，DeepSeek Harness（DSH）保留随包副本，统一入口按同一交付清单管理 Agy，同时提供配套独立 ZIP。

## Windows CLI 使用范围

Windows 用户请下载[共享 CLI／Skill ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-v1.1.5-shared-skill.zip)，按上方 SHA-256 清单校验并解压到独立目录。使用 Python 3.13 运行其中的 `worklog/scripts/worklog.py`。以下统一安装器、桌面插件及后台服务步骤不适用于 Windows。

如果旧版初始化中断，请先在原项目中运行 `identity`、`projects list`、`followup status --work-dir .` 和 `--project . followup preview --work-dir .`，核对项目标识、数据代次、登记路径、绑定、指令和授权。确认一致后仅通过已有的 `--project . followup apply` 补齐缺失步骤，保留原数据库。未授权时不要加 `--enable`。如有文件冲突，请检查当前内容后重新预览。

## 先核对目标与已装组件

从同一目标版本的完整交付包取得安装程序、清单、校验文件和升级说明。先核对校验文件和清单中的产品版本、源码提交、各组件来源和版本，再在包目录内执行只读扫描。正式交付的产品更新按产品版本检查，CLI／Skill 仍显示自己的组件版本。本地候选使用固定交付批次。

```sh
python3 install-worklog.pyz --manifest delivery.json --scan > upgrade-scan.json
```

如果你是 Agent，请先读取目标包的升级说明、实际清单和 `upgrade-scan.json`。扫描已装 Agy 时需要独立的官方 `agy` CLI，可在扫描和执行命令中都追加 `--agy /绝对路径/agy`。Antigravity Desktop 本身不提供该命令。说明产品版本、各组件变化、使用影响、需升级的全部已装组件、需要退出的宿主和重开后的检查方法。让用户一次确认整个软件升级范围。版本检查、复制请求、发送请求和扫描只用于准备升级。用户只同意一部分或范围有变化时，停止执行本次升级。

## 执行已确认的操作

执行安装或升级前，退出本次范围内的 Codex、DSH、OpenCode 或 Antigravity 应用，并结束仍使用同一配置的宿主会话。DSH 首次安装前应先启动一次 Desktop，完成目标 profile 初始化。初装或以后新增宿主时，可重复使用 `--host` 选择接入对象。只装公共 Skill 可运行包内的 `install-cli.sh`。仅接入 Agy 时，使用 `--mode install --host agy`。检测到 Antigravity Desktop 本身不会把 Agy 插件加入升级范围。

```sh
python3 install-worklog.pyz --manifest delivery.json --mode install --host codex --host dsh
```

确认全量升级后，由用户在宿主外的终端运行以下命令。只有公共 Skill 和已安装的受支持插件进入升级范围。

```sh
python3 install-worklog.pyz --manifest delivery.json --mode upgrade --confirm --confirmed-scan upgrade-scan.json
```

`--confirmed-scan` 让安装器在写入前复核扫描时的清单、用户配置和已安装范围。扫描和执行请沿用同一工作目录和宿主配置。复核发现变化时，请重新扫描并确认范围。原有仅用 `--confirm` 的终端命令继续可用，执行时仍需明确确认全量范围。

如果软件文件损坏、安装中断或仍在使用旧版软件，从目标包整体重装，即使目标版本和当前显示版本相同。如果上一条升级命令使用了 `--confirmed-scan`，重装时沿用同一份已确认扫描结果。

```sh
python3 install-worklog.pyz --manifest delivery.json --mode reinstall --confirm --confirmed-scan upgrade-scan.json
```

执行结果以 JSON 返回组件状态、各阶段及总耗时。执行失败时记录组件、失败阶段、错误信息及使用的目标清单。解决报出的阻碍后，从目标包整体重装。遇到来源冲突或范围不明时，先核对实际登记再继续。软件操作保留项目库、项目登记、备份、用户配置、后台设置、业务回执和报表历史。

安装结果说明软件文件和宿主登记的状态。需要重开的宿主请先启动，然后在实际 Dashboard 或侧栏核对面板加载。在新聊天中调用 workLog Skill 的 `release-version`，核对实际加载的 CLI／Skill。统一升级会核对旧独立版 Agy 的登记并保留原启用状态。如果 Agy 已移除旧插件后中断，请使用原目标清单、原用户配置和原确认范围执行同批重装。安装器以官方 Agy CLI 回读的版本、安装路径、启用状态和实际文件为准。存在独立 ZIP 安装中断时，请先用原独立包恢复。

OpenCode 安装前检查用户配置、显式配置位置、当前目录和 HOME 的上级配置，以及已登记的配置文件。通过企业策略或系统配置安装的插件由对应配置维护者处理。其他工作区有单独的 OpenCode 插件登记时，请在扫描前提供该配置位置。

[OpenCode 可用配置位置](https://opencode.ai/docs/config/#locations)

## 跨 Agent 共享记忆

首次引入记忆时，记忆设置默认打开。整理范围是当前系统用户已登记且就绪的项目。需要在记忆设置中明确确认启用后台，并等待后台 CLI 就绪。首次项目整理只提供最近 100 个任务标题，增量使用本轮有效变化及上次项目记忆，全局整理使用有效项目概览。用户可在设置中随时关闭。原始记录查询、原有跟进授权和报表继续使用各自入口。

## 数据库另行确认

软件安装完成后，在独立终端中使用新 CLI 查询可迁移的已登记项目。

```sh
CLI="$HOME/.agents/skills/worklog/scripts/worklog.py"
python3 -B "$CLI" project-migrations
```

向用户说明该项目的路径 `project_path`、身份 `project_id`、数据代次 `data_generation`、原 schema `schema_version`、目标 schema `target_schema`、恢复版本 `restore_version` 和计划备份目录 `backup_directory`。只迁移逐项目确认的目标。把查到的值代入命令。若恢复版本为空，省略 `--restore-version`。

```sh
python3 -B "$CLI" --project "$PROJECT_PATH" --restore-version "$RESTORE_VERSION" migrate-project \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION" \
  --schema-version "$SCHEMA_VERSION" --target-schema "$TARGET_SCHEMA" --confirm
```

CLI 会复核项目状态，备份通过完整性验证后才迁移。迁移可以暂缓。完成后核对结果中的 `backup_path`、schema 和原项目记录。失败时查看 `error.details` 中可用的备份路径和数据库状态。恢复数据库使用独立确认，需重新核对当前项目身份、数据代次和恢复版本。输入当前数据库的项目身份和数据代次。若当前恢复版本为空，省略 `--restore-version`。

```sh
python3 -B "$CLI" --project "$PROJECT_PATH" --restore-version "$RESTORE_VERSION" restore \
  --backup "$BACKUP_PATH" --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION"
```
