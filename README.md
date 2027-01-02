# workLog

[English](README.en.md)

workLog 把和 Agent 聊天时确认的工作整理成任务、待办和进展。你可以让 Agent 保存已确认的事项，在有新结果时更新对应任务，再从另一个聊天读回进度和下一步。

**当前正式版** [workLog v1.1.5](https://github.com/floohubAI/worklog/releases/tag/v1.1.5)。首次安装、全量升级和故障重装使用同一交付包。 [安装与升级说明](UPGRADE.md)

## v1.1.5 更新

- 修复 Windows 下 `init` 误报 `update_verification_pending` 及正常的 `AGENTS.md` 被判为已变更的问题。补写指令前会核对原文件，发现冲突时保留用户修改并提示重试。
- Windows 的验证范围为 Python 版 [CLI／Skill ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-v1.1.5-shared-skill.zip)。请先[核对摘要](https://github.com/floohubAI/worklog/releases/download/v1.1.5/SHA256SUMS)，解压后用 Python 运行 `worklog/scripts/worklog.py`。Windows 统一安装器、桌面插件和后台调度不在本次支持范围内。已有项目不需要重建数据库。

## v1.1.4 更新

- 保存聊天记录失败时，分项回执会指出多余或缺失的字段，以及进展影响项的具体位置。命令参考增加了文件依据和影响项的示例。

## v1.1.3 更新

- 修复 Antigravity（Agy）项目侧栏间歇性无法自动选中项目的问题。当会话库的辅助文件缺失，或宿主在读取期间提交新的工作区信息时，侧栏会读取当前项目。

## v1.1.2 更新

- macOS 安装器优先读取 Codex 本机插件登记，减少查询远程目录的等待。
- OpenCode 原生缓存兼容同一个官方仓库的已知地址写法，继续核对固定提交和交付文件。
- 升级可以在安装锁内复核已确认的扫描范围，回执提供各阶段耗时。60 秒后台沿用原有调度。

## v1.1.1 更新

- **手动检查更新**。在 Dashboard 或项目侧栏打开「版本与升级」，点页内「检查版本」查询各组件的安装渠道。自动更新检查和 macOS 更新通知已移除。
- **后台继续维护报表和记忆**。60 秒调度继续为日报、周报和记忆整理检查到期状态。发起升级请求后，仍由用户确认软件升级范围。

## v1.1.0 的记忆整理功能

- **选择记忆整理后台**。在 Dashboard 的「记忆设置」或独立 CLI 的 `memory-configure` 中选择 Codex、DeepSeek Harness（DSH）或 OpenCode，以及对应的模型和推理强度。模型和推理强度可以跟随 Agent 默认值，CLI 可用 `memory-settings` 回读。
- **先测试，再保存**。Dashboard 可以用固定示例测试当前选择。保存的设置从下一轮整理生效，已经开始的一轮继续使用原设置。
- **macOS 定时整理**。Dashboard 关闭后，已启用的后台仍可按计划整理项目记忆和全局概览。后台复用 Agent 自己的登录，关闭执行工具，草稿由 workLog 校验后写回。v1.0.2 升级时沿用已确认的设置和记忆进度。

## 项目特色

- **从聊天里提取要做的事**。Agent 根据上下文把已明确的工作整理成任务和待办，并列出需要确认的问题。
- **按任务追踪进展**。把结果、决定、待办的处理情况和下一步记到对应任务上。之后按任务编号就能查回记录和完成依据。
- **记录保存在项目本地**。每个项目都有独立的 SQLite 数据库，位于项目根目录的 `.worklog/`。CLI 可单独使用，并提供只读接口供其他工具查询。
- **跨客户端任务接力**。在 Codex 创建任务，由 DeepSeek Harness 接手并保存，再到 OpenCode 读回同一项目的任务和记录。

## 此前发布的功能

- **在任务行用 `#` 管理标签**。Dashboard「任务」页和项目侧栏的 `#` 位于更新时间左侧。点开可查看、添加、移除标签或按标签筛选。
- **Agy 自动识别聊天项目并保存真实会话编号**。项目侧栏在归属明确时自动选择项目。启用自动跟进后，Agy 把本次进展和真实会话 UUID 一起写入任务历史。 [Agy 安装与使用](gui/agy/INSTALL.md)

- **在 Dashboard 查看最近七天的日报**。日报和周报并列，共用任务页的项目筛选。日报沿用周报的统计口径，按天显示新增、推进、完成和会话记录。两个报表各有独立的设置页，可调整生成时间和时区。 [查看日报和周报](docs/user-guide.md#查看周报和配置快照)
- **从任务历史打开资料**。在 Dashboard 和项目侧栏点开原文中的网页或本机文件，也可以从「资料汇总」直接打开并跳回每条来源。文件移动或保存的相对路径缺少基准时，可以复制原路径。 [查看任务资料](docs/user-guide.md#打开任务历史中的资料)
- **在普通聊天中自动记录工作成果**。功能默认关闭。你明确授权后，同一 macOS 用户可在已绑定目录中的 Codex、DeepSeek Harness 或 OpenCode 聊天里，把新进展、具体待办和实际阻塞保存到对应的开放任务。授权可撤销，整项任务完成仍需单独确认。 [设置和撤销授权](docs/user-guide.md#在普通聊天中自动记录工作成果)
- **继续使用已有项目**。v0.10.3 CLI 支持 schema 4 和 5。新版 GUI 要求项目升级到 schema 5，并使用同批 CLI／Skill。公开只读协议沿用 2.0。

## 上一版的主要功能

- **工作台**。按项目查看已完成、待完成和受阻任务数。点击项目名或计数进入对应的任务列表。点击「需关注」中的卡片可直接打开任务。清单包括受阻的未完成任务，以及未受阻的 P0、P1 待完成任务。
- **任务**。按项目、状态和优先级筛选任务。展开任务可查看进展、下一步、待办和历史。在聊天中请 Agent 保存进展后，刷新面板即可核对写回的结果。
- **周报**。查看最近一份快照和近六周的新增、推进、完成及会话记录。支持汇总与项目对比，任务和周报共用项目范围。三个桌面插件为同一 macOS 用户复用一个后台任务，按设置生成周快照。 [查看周报和配置快照](docs/user-guide.md#查看周报和配置快照)
- **三端安装渠道**。Codex 支持仓库 Marketplace，DeepSeek Harness 支持公共 npm、GitHub TGZ 和社区 Discover，OpenCode 支持从 Git 子目录安装。macOS 上也可通过统一入口扫描并安装已支持的桌面插件。

本次补丁修复了「需关注」卡片在宽屏中的文字裁切。Dashboard 和项目侧栏共用页面，支持简体中文和英文。已有 schema 4 项目可继续使用，公开只读协议为 2.0。

## 更早版本的主要功能

- **跨聊天继续任务**。明确授权后，workLog 可以在一个 Codex 聊天跟进一个或多个任务。换到新聊天可以读回进展、待办和阻塞，再保存带来源的成果。整项任务完成仍需单独确认。
- **在两个面板管理阻塞和待办**。Dashboard 和项目侧栏均可设置和逐条解除阻塞，显示待办的「已处置」或「已解决」及说明。补录旧待办时保留原文和原完成依据。
- **分页浏览和筛选**。Dashboard 的「任务」页每页 20 条，项目侧栏每页 12 条。切换筛选会回到第一页，新增任务后定位到新任务所在页。
- **查看原文与升级**。任务历史支持鼠标和键盘展开原文。GUI 安装失败会恢复升级前的插件安装和启用状态。现有 schema 4 项目可继续使用，公开只读协议沿用 2.0。

## 安装

下载 [v1.1.5 统一交付 ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-v1.1.5.zip) 和 [SHA-256 校验文件](https://github.com/floohubAI/worklog/releases/download/v1.1.5/SHA256SUMS)，校验后按[安装、升级和重装指南](UPGRADE.md)操作。仅安装通用 CLI／Skill 时，在解压目录运行 `bash install-cli.sh`。独立安装 Agy 可下载[配套 ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-agy-1.1.5-local.zip)。

### 旧版安装入口

以下步骤供维护旧版本的用户使用。

| 组件 | 正式版 | 接下来怎么装 |
| --- | --- | --- |
| 通用 CLI／Skill | [v0.10.3](https://github.com/floohubAI/worklog/releases/tag/v0.10.3) | [运行通用安装脚本](#cli-版通用-skill)，适用于 macOS 和 Linux |
| Codex GUI | [0.7.3](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.7.3) | [从仓库 Marketplace 安装](#gui-版codex-桌面端)，也可使用完整包 |
| DSH 插件 | [0.5.0](https://github.com/floohubAI/worklog/releases/tag/dsh-v0.5.0) | [从 npm 或 GitHub TGZ 安装](#deepseek-harness-桌面插件)，随包提供 CLI／Skill |
| OpenCode GUI | [0.5.0](https://github.com/floohubAI/worklog/releases/tag/gui-opencode-v0.5.0) | 先安装通用 CLI／Skill，再[从 Git 子目录安装](#opencode-桌面插件) |
| Antigravity（Agy）插件 | [0.1.3](https://github.com/floohubAI/worklog/releases/tag/agy-v0.1.3) | [下载本地安装包](#antigravity-桌面插件)，随包提供 CLI／Skill |

### CLI 版（通用 Skill）

在安装了 Python 3.9 或更新版本的 macOS 或 Linux 上，可以使用[v0.10.3 的固定安装脚本](https://raw.githubusercontent.com/floohubAI/worklog/v0.10.3/scripts/install-cli.sh)安装已发布的 CLI／Skill `v0.10.3`，也可以下载并校验[独立 Skill ZIP](docs/skill.md)。安装后新建聊天并加载 `worklog` Skill。

如已取得包含 `delivery.json` 和 `install-worklog.pyz` 的开发候选包，校验后在解压目录运行 `bash install-cli.sh`。要安装桌面插件或整体升级，请使用[开发候选包指南](UPGRADE.md)。

### GUI 版（Codex 桌面端）

在装有支持本地插件的 Codex 桌面端及 Python 3.9 或更新版本的 Mac 上，用桌面随附的 `codex` 命令安装。

```sh
codex plugin marketplace add https://github.com/floohubAI/worklog.git --ref codex-marketplace
codex plugin add worklog-codex@worklog-codex --json
```

安装后重启 Codex，从主侧栏应用列表打开 **workLog Dashboard**，或在项目的本地聊天右侧打开 workLog 项目侧栏。旧 ZIP 安装的迁移步骤和完整包安装入口见用户指南。 [安装与迁移](docs/user-guide.md#在-macos-上安装-codex-gui) · [Codex GUI 0.7.3 完整包](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.7.3)

### DeepSeek Harness 桌面插件

退出 DeepSeek Harness 后，可用桌面随附的 `dsh` 从公共 npm 安装。也可下载并校验 GitHub 发布的 TGZ。Discover 显示的版本取决于社区索引的同步情况，安装前请核对。 [安装步骤](docs/user-guide.md#在-deepseek-harness-桌面安装插件)

```sh
dsh plugin --profile desktop add worklog-dsh@0.5.0 --registry https://registry.npmjs.org --ignore-scripts
dsh plugin --profile desktop list
```


### OpenCode 桌面插件

先将 CLI／Skill v0.10.3 安装到 `~/.agents/skills/worklog/`，再用桌面随附的 `opencode` 从对应标签安装。 [安装步骤](docs/user-guide.md#在-opencode-桌面安装-gui)

```sh
opencode plugin add 'github:floohubAI/worklog#gui-opencode-v0.5.0::path:gui/opencode'
opencode plugin list
```

### Antigravity 桌面插件

下载并校验 Antigravity 本地安装 ZIP，退出应用后按包内说明安装。已验证 Antigravity App 2.38.0。Dashboard 从插件列表打开，项目侧栏在归属明确时自动选择，信息不足时可以手选。[安装步骤](gui/agy/INSTALL.md)

## 三个使用场景

先从项目根目录开启聊天，加载 `worklog` Skill。如果项目是第一次使用 workLog，先说「为当前项目初始化 workLog。」

### 1. 新建任务

- **CLI 版**。讨论清楚后，在聊天中说「用 workLog 把刚才确认的订单金额核对建成任务，把核对普通订单和核对零金额订单分别列为待办。」
- **Codex GUI**。在 Codex 聊天中发送同样的指令。打开项目侧栏（入口见下方），点「刷新」即可看到新任务。

### 2. 更新任务

- **CLI 版**。有新结果时，说「用 workLog 更新 T001。零金额订单已核对，下一步抽查退款订单。」用 workLog 返回的任务编号替换 `T001`。
- **Codex GUI**。在 Dashboard 或项目侧栏点「继续任务」，打开项目管理目录下的可编辑聊天草稿。发送预填草稿即可授权该聊天跟进任务。保存后点「刷新」，查看更新。
- **DSH 或 OpenCode**。在同一项目目录开启本地聊天，使用 Skill 接手和保存。 [跨客户端接力](docs/user-guide.md#从另一个客户端继续任务)

### 3. 查看任务

- **CLI 版**。在聊天中说「用 workLog 查看 T001 的进展、未完成的待办和下一步。」还不知道任务编号时，可以先问「当前项目有哪些任务还没结束？」
- **Codex GUI**。在本地聊天中点击「显示标签页」，从右侧打开 **workLog Project Sidebar**。可以按状态筛选任务，点开任务查看待办和历史记录。 [添加和打开侧栏](docs/user-guide.md#3-在-codex-侧栏查看任务)

## 界面预览

四张图均使用简体中文界面和示例数据。工作台与项目侧栏来自 DeepSeek Harness 隔离桌面，任务与周报为共用界面的浏览器预览。

### 工作台

[![工作台的项目任务计数和需关注卡片](docs/images/dsh-dashboard-workbench.jpg)](docs/images/dsh-dashboard-workbench.jpg)

### 任务

[![任务页中的项目选择、状态与优先级筛选、任务列表和分页](docs/images/dashboard-tasks.png)](docs/images/dashboard-tasks.png)

### 周报

[![周报的最近快照、近六周任务数及会话记录趋势](docs/images/dashboard-weekly.png)](docs/images/dashboard-weekly.png)

### 项目侧栏

[![项目侧栏里的当前进展、下一步、待办和历史](docs/images/dsh-project-sidebar.jpg)](docs/images/dsh-project-sidebar.jpg)

## 文档

[用户指南](docs/user-guide.md) · [CLI 命令](docs/cli.md) · [只读协议 2.0](docs/read-protocol.md) · [Apache 2.0 许可证](LICENSE)
