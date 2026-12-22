# workLog 用户指南

workLog 在项目里保存任务、待办、进展和交接记录。你可以在 Codex、DeepSeek Harness、OpenCode 或 Agy 中保存进展，再从另一个客户端打开同一个项目，读回原文并继续工作。

已发布版本包括 **CLI／Skill v0.10.3**、**Codex GUI 0.7.3**、**DSH 插件 0.5.0** 和 **OpenCode GUI 0.5.0**。Agy 0.1.3 的安装与卸载见专门的[安装说明](../gui/agy/INSTALL.md)。对应的 GUI 使用 schema 5，CLI 同时支持 schema 4 和 5。公开只读协议沿用 2.0。统一安装和新版面板更新步骤只适用于包含清单和统一安装程序的交付包。

当前正式版为 [v1.0.2](https://github.com/floohubAI/worklog/releases/tag/v1.0.2)。安装新版或从旧版升级，请下载[统一交付 ZIP](https://github.com/floohubAI/worklog/releases/download/v1.0.2/worklog-v1.0.2.zip)和 [SHA-256 校验文件](https://github.com/floohubAI/worklog/releases/download/v1.0.2/SHA256SUMS)，并使用[统一安装、升级和重装指南](../UPGRADE.md)。本页的组件安装命令适用于上文所列旧版本。

## 1. 安装

| 使用方式 | 安装入口 |
| --- | --- |
| 在聊天中使用 workLog | [安装通用 CLI／Skill](#安装通用-skill) |
| 在 macOS 上验证开发候选包的桌面插件 | [统一安装桌面插件](#统一安装桌面插件) |
| 在 macOS 的 Codex 桌面使用面板 | [安装 Codex GUI](#在-macos-上安装-codex-gui)，完整包随附 CLI／Skill |
| 在 DeepSeek Harness 桌面使用面板 | [安装 DSH 插件](#在-deepseek-harness-桌面安装插件)，插件随附 CLI／Skill |
| 在 OpenCode 桌面使用面板 | 先[安装通用 CLI／Skill](#安装通用-skill)，再[安装 OpenCode GUI](#在-opencode-桌面安装-gui) |

### 安装通用 Skill

使用[正式版安装脚本](https://raw.githubusercontent.com/floohubAI/worklog/main/scripts/install-cli.sh)安装已发布的 CLI／Skill v0.10.3，或按[独立 Skill ZIP](skill.md)的说明安装。公共 CLI／Skill 安装到 `~/.agents/skills/worklog/`。新建聊天后，通过 Skill 选择器或宿主的 Skill 工具加载 workLog。

如已取得包含 `delivery.json` 和 `install-worklog.pyz` 的开发候选包，校验后在解压目录运行 `bash install-cli.sh`。 [开发候选包安装、升级和重装](../UPGRADE.md)

### 统一安装桌面插件

使用已取得并校验的开发候选包，先运行包内安装器扫描，再选择首次接入的宿主。安装 DSH 前先初始化独立 Desktop profile，然后完全退出。升级已有安装时，按候选包指南确认全量范围。正式版仍使用下文的 Marketplace、ZIP、TGZ、npm 或固定 Git 发布地址。 [候选包安装命令](../UPGRADE.md)

### 在 macOS 上安装 Codex GUI

准备支持本地插件的 Codex 桌面端和 Python 3.9 或更新版本。新安装可使用桌面随附的 `codex` 命令，从 workLog 的仓库 Marketplace 安装插件。

```sh
codex plugin marketplace add https://github.com/floohubAI/worklog.git --ref codex-marketplace
codex plugin add worklog-codex@worklog-codex --json
```

装好后重启 Codex。首次加载面板资源会补装缺失的用户级 CLI／Skill，已有兼容版本可以继续使用。若提示公共 Skill 版本太旧，先按发布版本升级。旧 ZIP 安装迁移到 Marketplace 时，先确认公共 CLI／Skill 已升级，再从 `v0.10.3` 源码目录运行 `python3 -B gui/codex/marketplace.py install --migrate`。迁移会验证新插件，处理旧插件登记，并备份 Codex 旧路径中的 Skill。 [Codex 安装、升级和迁移说明](../gui/codex/README.md)

需要完整包时，可在交互式终端运行发布页的安装脚本。脚本会下载并校验完整 ZIP。已有 Skill 需要替换或迁移时，按终端提示操作。

```sh
(worklog_installer="$(curl -fsSL https://github.com/floohubAI/worklog/releases/download/gui-codex-v0.7.3/install-codex.sh)" && /bin/bash -c "$worklog_installer")
```

手动安装可从同一发布页下载 `worklog-codex-gui-v0.7.3-full.zip` 和 `SHA256SUMS`，在下载目录运行 `shasum -a 256 -c SHA256SUMS --ignore-missing`。确认完整 ZIP 的校验结果为 `OK`，解压后在包目录运行 `python3 -B install.py`。需要指定桌面随附 CLI 时，可追加 `--codex /absolute/path/to/codex`。 [Codex GUI 发布页](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.7.3) · [完整包安装与恢复](../gui/codex/INSTALL.md)

### 手动安装 Skill

从发布页把 `worklog-skill-v0.10.3.zip` 和 `SHA256SUMS` 下载到同一目录。准备 Python 3.9 或更新版本和 `unzip`，将下面两处路径换成实际绝对路径。 [CLI／Skill 发布页](https://github.com/floohubAI/worklog/releases/tag/v0.10.3)

```sh
PROJECT_ROOT="/absolute/path/to/your-project"
DOWNLOAD_DIR="/absolute/path/to/downloads"
SKILLS_DIR="$PROJECT_ROOT/.agents/skills"

(cd "$DOWNLOAD_DIR" && shasum -a 256 -c SHA256SUMS) &&
  mkdir -p "$SKILLS_DIR" &&
  test ! -e "$SKILLS_DIR/worklog" &&
  unzip -n "$DOWNLOAD_DIR/worklog-skill-v0.10.3.zip" -d "$SKILLS_DIR" &&
  python3 -B "$SKILLS_DIR/worklog/scripts/worklog.py" release-version
```

手动安装用户级 Skill 时，将 `SKILLS_DIR` 改为 `"$HOME/.agents/skills"`。OpenCode GUI 依赖这个位置。若通用安装脚本只发现 Codex 的旧路径，可在这里手动安装新 Skill。目标目录已有 `worklog` 时，按[检查更新与升级](#6-检查更新与升级)处理。 [Skill 安装说明](skill.md)

### 在 DeepSeek Harness 桌面安装插件

准备 Python 3.9 或更新版本，启动一次桌面应用完成初始化，并通过「管理 dsh 命令」启用 `dsh`。退出 DeepSeek Harness 后，用公共 npm 安装并核对版本。 [公开 npm](https://www.npmjs.com/package/worklog-dsh)

```sh
dsh plugin --profile desktop add worklog-dsh@0.5.0 --registry https://registry.npmjs.org --ignore-scripts
dsh plugin --profile desktop list
```

也可以从同一 GitHub 发布页下载 `worklog-dsh-0.5.0.tgz` 和 `SHA256SUMS`，在下载目录运行校验。 [DSH 插件发布页](https://github.com/floohubAI/worklog/releases/tag/dsh-v0.5.0)

```sh
shasum -a 256 -c SHA256SUMS
```

校验通过后，退出 DeepSeek Harness。在同一个下载目录运行安装命令。

```sh
dsh plugin --profile desktop add "$PWD/worklog-dsh-0.5.0.tgz" --offline --ignore-scripts
dsh plugin --profile desktop list
```

重启应用。从左侧打开 **workLog Dashboard**。在本地会话中，从右侧栏的添加面板入口打开 **workLog 项目侧栏**。插件优先使用兼容的用户级 Skill，也随附 CLI／Skill v0.10.0，可独立工作。项目级同名 Skill 继续遵循 DSH 的加载规则。在桌面 Discover 里添加社区索引后，可搜索 `worklog-dsh`。先核对来源 `floohubAI/worklog#dsh` 和索引实际显示的版本。需要指定版本时，可使用上面的 npm 或 TGZ 命令。 [社区索引](https://awesome-dsh-plugin.com/index.json) · [DSH 安装说明](../plugins/dsh/README.md)

### 在 OpenCode 桌面安装 GUI

先将 CLI／Skill v0.10.3 安装到 `~/.agents/skills/worklog/`。如果通用脚本只识别到 Codex 旧路径，按手动安装步骤写入用户级目录。使用 OpenCode Desktop 随附的 `opencode` 命令，从 Git 仓库的发布标签安装。 [手动安装 Skill](#手动安装-skill) · [OpenCode GUI 发布页](https://github.com/floohubAI/worklog/releases/tag/gui-opencode-v0.5.0)

```sh
opencode plugin add 'github:floohubAI/worklog#gui-opencode-v0.5.0::path:gui/opencode'
opencode plugin list
```

也可以在 npm 提供所需版本后，从 npm 安装同一个插件。公共 CLI／Skill 仍需安装到上述目录。

```sh
opencode plugin add 'worklog-opencode-gui@0.5.0'
opencode plugin list
```

重启后，可在没有聊天时从主页标题栏打开 **workLog Dashboard**，也可在本地聊天中从右侧栏「＋」打开 **workLog 项目侧栏**。需要随 Git 分支更新时，使用 `github:floohubAI/worklog#main::path:gui/opencode`。切换安装来源时，先备份实际使用的用户配置，再用 `opencode plugin remove <旧条目的完整值>` 移除旧登记，然后添加目标来源。同一个用户配置中保留一个 workLog 插件条目。 [OpenCode 安装、升级与迁移](../gui/opencode/README.md)

## 2. 从创建任务到记录进展

从要管理的项目根目录开启聊天并加载 `worklog`。项目已经启用 workLog 时，可以直接查看任务。项目管理目录和代码仓分开时，请明确给出存放 workLog 数据的项目目录。下面用 `T001` 举例，请以客户端返回的编号为准。

1. **首次启用并创建任务。**「为当前目录初始化 workLog，项目名用『示例项目』。」如需从聊天写任务，请在预览并确认工作目录与项目绑定后，请 Agent 展示并确认新任务「核对订单合计」。
2. **开始任务。**「开始 T001。」任务进入进行中，可以直接保存进展。
3. **保存已确认的进展。**「给 T001 记一条进展。已核对两笔订单，金额 2 和 3，合计 5。下一步加入一笔零金额订单，再算一次。」如果要保存验证输出、Markdown 或代码块，可以把原文一起提供。
4. **从新聊天继续。**「用 workLog 列出当前项目还没结束的任务，查看 T001 的进展、待办、阻塞和下一步。只查询。」你也可以单独让它读回某条进展或交接的原文。

在有多个项目的聊天中，给出项目根目录的绝对路径和任务编号。每个项目独立编号，因此两个项目都可以有 `T001`。

### 从另一个客户端继续任务

1. 在当前聊天中保存明确的进展和待办。例如「给 T001 记两笔订单合计 5，再加一项待办检查零金额订单。」
2. 在另一个已绑定同一项目的聊天中加载公共 Skill，读取 T001 的目标、进展、待办和阻塞，再继续工作。
3. 保存新结果后，记下操作编号。回复丢失时，新会话按该编号查证。已保存的原交接还可按编号读回原文。

### 在普通聊天中自动记录工作成果

自动记录默认关闭。聊天初始化只建库并登记。需要绑定时，确认目标项目、工作目录以及 `AGENTS.md` 的说明变更。自动写入另需明确开启，可以在任一端对 Agent 说「为当前 workLog 项目开启普通聊天自动记录」。已有项目或代码目录与管理目录分开时，先请 Agent 用给定的管理目录和聊天工作目录预览设置，再明确确认是否补写 `AGENTS.md`、绑定目录和授权。

同一个系统账号下的 Codex、DeepSeek Harness、OpenCode 和 Agy 共用授权。授权按项目生效，工作目录须已绑定该项目。Agent 可把能够归到已有开放任务的新进展、具体待办和实际阻塞写入历史，并保存宿主提供的会话来源。讨论、只读查询和复述已保存的成果都不会新增记录。任务归属不清时，Agent 会先询问。阶段验收按进展保存，整项任务完成仍需单独确认。

Agy 面板使用同批公共 Skill 资源。首次打开时根据可靠的宿主目录定位，缺少目录信息时可以在侧栏手选。打开后的侧栏保留当前项目，直到用户在面板中切换或重新打开。 [Agy 安装与使用](../gui/agy/INSTALL.md)

你可以在任一端说「撤销当前 workLog 项目的普通聊天自动记录授权」，再查询状态。撤销生效后，已打开的其他聊天也会在下一次自动写入时使用新的授权状态。共享指令、绑定、已有记录和显式要求保存的方式继续可用。

如果使用终端，先按第 5 节设置 `CLI`。将 `PROJECT_ROOT` 和 `WORK_DIR` 换成实际的绝对路径。从独立的聊天工作目录绑定已有项目时，先用 `projects list` 查管理项目的登记。缺少登记时，运行 `python3 -B "$CLI" --project "$PROJECT_ROOT" projects register`。

```sh
PROJECT_ROOT="/absolute/path/to/worklog-project"
WORK_DIR="/absolute/path/to/chat-work-directory"

python3 -B "$CLI" --project "$PROJECT_ROOT" followup preview --work-dir "$WORK_DIR"
```

用预览回执中的 `project_id` 和 `data_generation` 替换下列占位值。明确同意补写指令和授权时，同时传入 `--write-instructions` 和 `--enable`。只确认其中一项时，保留相应的开关。`result.can_write` 为 `true` 表示该目录当前可以自动记录。

```sh
PROJECT_ID="<project_id>"
DATA_GENERATION="<data_generation>"

python3 -B "$CLI" --project "$PROJECT_ROOT" followup apply --work-dir "$WORK_DIR" \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION" --write-instructions --enable
python3 -B "$CLI" --project "$PROJECT_ROOT" followup status --work-dir "$WORK_DIR"
```

撤销时使用相同的项目身份，随后再查一次状态。 [自动记录的 CLI 接口和回执](cli.md#设置本机自动跟进权限)

```sh
python3 -B "$CLI" --project "$PROJECT_ROOT" followup disable \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION"
python3 -B "$CLI" --project "$PROJECT_ROOT" followup status --work-dir "$WORK_DIR"
```

## 3. 在 Codex 侧栏查看任务

1. 从包含 workLog 数据的项目根目录或其子目录开启本地 Codex 聊天。如果还是草稿，先发一条消息建立聊天。
2. 点击「显示标签页」打开聊天右侧的标签栏，再打开 **workLog Project Sidebar**。如果标签栏中还没有该入口，选择「新标签页」和「更多工具和快捷方式选项」，然后选择 **workLog Project Sidebar**。
3. 在任务列表中按状态筛选，直接看「当前进展」和「下一步」。点任务标题，展开「上次交接」「待办」和「全部历史」。
4. 点「查看交接原文」可以核对交接当时留下的内容和下一步。「全部历史」按时间倒序展示进展、交接、决策和状态变更，可展开单条原文。「待办」包含未完成事项和可展开的已处理事项。

新版侧栏使用 schema 5 的项目数据库，可添加任务、切换状态和确认完成。「全部」显示当前项目所有未归档任务。用聊天里的 Skill 保存进展后，点侧栏的「刷新」查看新结果。

点击任务编号旁的优先级图标可选 `P0` 至 `P3` 或清空。短横线表示未设置。顶部的状态和优先级各选一项，列表显示同时满足两个条件的任务。

### 查看 Dashboard

从 Codex 或 DSH 的主侧栏打开 **workLog Dashboard**。在 OpenCode 中从主页标题栏打开。

- **工作台**显示所有已登记项目的已完成、待完成和受阻数量。点项目名进入该项目的任务列表，点数量跳转到对应筛选结果。暂时无法读取的项目会显示原因。「需关注」汇总受阻任务和 `P0`／`P1` 待完成任务，点一项就能展开它。
- **任务**可按项目、状态和优先级筛选，每页 20 条。项目侧栏每页 12 条。用列表底部的箭头翻页，切换筛选会回到第一页。
- **周报**显示最近一次周快照和六周趋势。 [报表设置](#查看周报和配置快照)
- **日报**显示最近七个完整自然日的新增、推进、完成和会话记录。「任务」「周报」「日报」共用项目筛选。 [报表设置](#查看周报和配置快照)

在 Codex 中，Dashboard 和项目侧栏的「继续任务」都会在项目管理目录打开可编辑的聊天草稿。发送预填草稿即授权该聊天跟进对应任务。整项任务完成仍需单独确认。

### 打开任务历史中的资料

在 Dashboard 或项目侧栏展开任务，再展开「全部历史」中的一条记录。点击原文中识别出的网页链接或文件名，macOS 会交给默认浏览器或对应的默认应用打开。文件按钮显示文件名和扩展名。原记录保留所保存的地址。

任务的「资料汇总」会合并同一地址，保留每条来源。同名但地址不同的文件，以及基准目录不同的相对路径，会分别显示。点击资料名称可以打开，点击下面的记录类型和时间可以跳到「全部历史」中的对应原文。最近一次交接也可从「查看交接原文」直接打开资料。

相对路径优先使用原文明确声明的唯一可用基准目录。原文没有声明时，同一条记录中与链接目标完全相同的项目相对 `FILE` 引用可以用来定位项目内文件，基准为项目管理根目录。路径不明确或文件不可用时，面板会说明原因，并提供「复制原路径」。明确写作 Git 分支或目录的文本保留在历史原文中。

保存新资料时，在正文写入 Markdown 链接，项目内相对地址配合本条记录的同路径 `FILE` 引用。项目外的本机文件使用绝对链接。这个写法适用于手动记录和自动跟进。聊天工作目录用于核对自动跟进的写入权限。

### 查看周报和配置快照

打开 Dashboard 的「周报」或「日报」查看已保存的快照。两种报表的任务和会话记录统计口径一致，都支持汇总与项目对比。`0` 表示项目已统计且结果为零。「无快照」表示该周期或所选项目没有可用的快照数据。无法读取的项目会列为未统计。

同一个 macOS 用户的三个桌面端共用一个后台任务。统一安装器成功安装或复用至少一个 Dashboard 插件时会登记任务。通过宿主原生渠道安装后，首次成功打开 Dashboard 时登记。后台检查确认最后一个支持 Dashboard 的插件已经卸载后会注销任务。配置、项目登记、项目数据和已保存的快照会保留。

从两个报表各自的「统计设置」入口设置更新时间和时区。周报默认在系统时区每周六 01:00 生成，错过时会补算最近一个到期周期。日报默认在系统时区每天 00:00 生成前一天的快照，按当地时间 00:00 至次日 00:00 统计，保留截至昨天的最近七天。

新版后台首次运行且有可统计的项目时，补齐最近七天。之后恢复运行时，会补上七天范围内已经到期的缺口。更改时区后，已保存的日报保留原日期、区间和时区。两组设置保存在 `~/.local/share/worklog/config.json`，默认值如下。

```json
{
  "weeklySnapshot": {
    "enabled": true,
    "weekday": 6,
    "hour": 1,
    "minute": 0,
    "timezone": "system"
  },
  "dailySnapshot": {
    "hour": 0,
    "minute": 0,
    "timezone": "system"
  }
}
```

`weekday` 按周一为 `1`、周日为 `7`。`timezone` 可用 `system` 或 IANA 时区名，例如 `Asia/Singapore`。关闭周报自动生成后，日报仍按自己的时间更新。后台约每分钟读取配置。运行 `python3 -B "$CLI" weekly-settings` 可核对周报实际设置，其中 `CLI` 是已安装的 `scripts/worklog.py` 绝对路径。周报保存在 `~/.local/share/worklog/weekly/`，日报保存在 `~/.local/share/worklog/daily/`。

## 4. 管理任务状态、优先级和完成依据

| 状态 | 含义 |
| --- | --- |
| 待开始 `TODO` | 任务已创建，可以显式开始。 |
| 进行中 `IN_PROGRESS` | 任务已开始。 |
| 受阻 `BLOCKED` | 待开始或进行中的任务存在仍有效的任务级阻塞。解除后会恢复显示原有状态。 |
| 已暂停 `PAUSED` | 暂停会保留当前接手。任务同时存在阻塞时仍显示为已暂停。恢复后回到原来的待开始或进行中。阻塞仍然生效时，列表显示受阻。 |
| 已完成 `DONE` | 已保存完成范围及可查回的依据。已有接手会同时结束。 |
| 已取消 `CANCELLED` | 已记录取消原因。之前的任务历史仍可查阅。 |

你可以请 workLog 设置 `p0` 至 `p3` 的优先级、清除优先级或按优先级筛选任务。已完成和已取消的任务可以归档，也可以移出归档。重开时请写明原因和依据，任务会回到待开始并移出归档。如果要恢复历史待办或阻塞，可以从 workLog 返回的可恢复事项中选出需要带回的条目。

### 标记完成

先保存一条与任务相关的有效进展，或确认已有可引用的进展或交接记录。标记完成时说明实际完成的范围，引用至少一条已保存的依据。任务还有有效阻塞时，先处理阻塞并写回解决结果。仍开放的任务待办要逐条说明如何处置，要更新待办状态时请明确要求保存处理结果。

> 引用刚才保存的零金额验证记录，将 T001 标记为完成。完成范围包括普通订单和零金额订单的合计验证。先检查有没有尚未处理的阻塞或待办。

完成后，可以请 workLog「查看 T001 的完成时间、完成范围和依据，打开引用的验证记录原文」。 [完成规则与 CLI 示例](context-cli.md#开始和完成任务)

## 5. 在终端查询项目

把 `CLI` 换成实际安装的 `scripts/worklog.py` 的绝对路径。使用源码时，可以指向仓库根目录的 `worklog.py`。CLI 默认按当前目录找数据库。从子目录或其他目录调用时，把 `--project` 放在子命令前。

```sh
CLI="/absolute/path/to/worklog/scripts/worklog.py"
PROJECT_ROOT="/absolute/path/to/your-project"

python3 -B "$CLI" --project "$PROJECT_ROOT" context
python3 -B "$CLI" --project "$PROJECT_ROOT" summaries --type task --view pending
python3 -B "$CLI" --project "$PROJECT_ROOT" context --task T001
python3 -B "$CLI" --project "$PROJECT_ROOT" summaries --type task --status DONE
python3 -B "$CLI" --project "$PROJECT_ROOT" summaries --type task --view archived
python3 -B "$CLI" projects list
```

从任务上下文获取记录 ID 后，可以用 `record-get <记录 ID>` 查回上下文记录原文，用 `entry-get <条目 ID>` 查回接力进展或交接原文。终端写入命令通过标准输入接收 JSON。其他程序可通过公开只读协议 2.0 读取项目数据。 [CLI 命令和示例](cli.md) · [上下文命令](context-cli.md) · [只读接口说明](read-protocol.md)

### 数据与项目路径

- 项目数据库位于项目根目录下的 `.worklog/worklog.sqlite3`。Codex、DSH 和 OpenCode 在本机使用同一个项目路径时可以接续工作。使用 Git 管理项目时，可以把 `.worklog/` 加入该项目的 `.gitignore`。
- 同一系统用户的客户端使用本机的项目登记文件 `~/.local/share/worklog/projects.json`。新项目初始化时自动登记。项目更换位置后，可用 `projects list` 核对路径和身份，再更新登记。只移除登记条目时，仍可用实际路径访问数据库。 [注册、移动和移除登记](context-cli.md#从项目登记选择升级)

## 6. 检查更新与升级

### 从 macOS 桌面面板更新

下列界面适用于采用统一安装入口的版本。已发布版的更新方式可查 [v0.10.3 指南](https://github.com/floohubAI/worklog/blob/v0.10.3/docs/user-guide.md#6-检查更新与升级)。

1. 在 Dashboard 或项目侧栏点「检查版本」。在「已安装版本」中查看当前版本、目标版本、状态和上次成功检查时间。
2. 点「发起升级请求」，复制完整指令到加载了 workLog Skill 的聊天中。Agent 会核对目标发布说明和全量安装范围，说明需要退出的宿主，等你明确确认。退出宿主后可在独立终端运行目标包的安装程序。
3. 在「更新设置」中可切换「自动检查更新」，两处面板和 macOS 后台共用该开关。macOS 会按通知设置显示新版提醒。收到提醒后可在任一已安装面板查看版本并发起升级请求。系统权限或专注模式可能隐藏提醒，面板仍显示保存的检查结果。 [macOS 通知机制](https://developer.apple.com/library/archive/documentation/LanguagesUtilities/Conceptual/MacAutomationScriptingGuide/DisplayNotifications.html)

### 从聊天或终端检查并手动升级

你可以在聊天中问「当前用的是哪个 workLog 版本」或「检查 workLog 是否有更新」。在终端用实际加载的 Skill 旁边的 CLI 执行 `release-version` 和 `check-update`。如果目标交付包包含统一安装程序，先确认软件的目标版本和全量范围，再使用包内入口。 [统一安装操作](../UPGRADE.md)

### 既有发布版桌面验证记录

- 历史资料的打开、回到原文及原路径复制已在隔离的 OpenCode 2.4.3 和 DeepSeek Harness 0.2.2-rc.5 桌面场景验证。Codex 随附 App Server 已验证两处面板的工具路由，隔离桌面已验证 Dashboard 打开一份本机文件。Codex 项目侧栏的实际点击和两处入口的剪贴板复验仍待完成。
- 普通聊天自动记录已经验证 CLI 的授权、来源检查、写入和撤销。三端普通桌面聊天使用真实模型时的自动加载和写入仍待复验。

### 升级已有的项目数据库

软件升级结束后，可以继续使用旧项目可用的功能，或逐个迁移需要新 schema 的项目。采用统一安装入口的版本可先查看已登记项目的迁移候选，核对数据代次、当前和目标 schema、备份位置，再对单个项目独立确认。 [迁移操作](../UPGRADE.md#数据库另行确认)

如果你从较早版本升级，先用 `context` 查看 `result.schema_version`。新版 Dashboard 和项目侧栏要求 schema 5，并与同批 CLI／Skill 一起使用。schema 4 可以继续使用 CLI 的协议 2.0 和自动跟进。要用新版 GUI、任务标签或暂停待开始任务，请先备份，再显式升级到 schema 5。schema 1 至 3 可先用本地 `context` 和 `summaries` 查询。

以下为明确指定项目路径时的手动备份和升级命令。将 `PROJECT_ID` 换成该项目的 `project_id`，将 `BACKUP_PATH` 换成已存在目录下一个尚未创建的绝对文件路径。

```sh
PROJECT_ID="<project_id>"
BACKUP_PATH="/absolute/path/to/backups/project-before-upgrade.sqlite3"

python3 -B "$CLI" --project "$PROJECT_ROOT" backup --output "$BACKUP_PATH" --project-id "$PROJECT_ID" &&
  python3 -B "$CLI" --project "$PROJECT_ROOT" upgrade --backup "$BACKUP_PATH" --project-id "$PROJECT_ID"
```

升级会保留任务、历史、项目身份和原有接手。如果备份和升级之间数据库有新写入，请换一个路径重新备份，再用新备份升级。升级后用 `context` 确认 schema 版本，核对已有任务和交接。 [详细备份、升级与恢复验证](context-cli.md#备份和升级)

## 7. 遇到提示时怎么处理

| 提示 | 处理方法 |
| --- | --- |
| 项目尚未初始化（`not_initialized`） | 先核对聊天目录或 `--project` 路径。确实是首次使用时，再请 workLog 初始化。 |
| 找不到任务（`task_not_found`） | 核对项目和编号。需要找归档任务时，请查看归档列表。 |
| 侧栏没有显示项目 | 确认聊天已建立，打开它的目录与项目数据位置一致，再重试读取。旧库可先用本地 CLI 查询。 |
| 数据已更新（`revision_conflict`、`record_conflict`） | 重新读取任务和原记录，核对相关事实后继续。 |
| 无法完成任务（`invalid_evidence`、`task_blocked`、`todo_disposition_required`） | 核对已保存的依据、仍生效的阻塞和开放待办，处理后重新提交。 |
| 数据库忙（`database_busy`）或保存后未收到回执 | 先用操作编号查证。确定未提交后，重新核对权限和任务版本，再处理未保存部分。 |
| 更新状态「无法判断」 | 确认聊天实际加载的版本，检查是否可以访问 GitHub Releases，再重试更新检查。 |

## 8. 用现成的示例项目练习

如果你有 workLog 源码，可以从源码仓库根目录运行下面的命令。它会创建并登记一个临时示例项目，里面已有 T001、待办、阻塞和可复算的样例数据。

```sh
DEMO_DIR="$(mktemp -d)"
git -C "$DEMO_DIR" init &&
  python3 -B examples/context_seed.py "$DEMO_DIR" &&
  printf '%s\n' "$DEMO_DIR"
```

从输出的目录开启新聊天并加载 `worklog`。先让它查询 T001 的待办和阻塞，再让它按待办复测零金额。复算结果应为 `2 + 3 + 0 = 5`。确认通过后，请它在一次写回中保存验证结果、完成对应待办并解除阻塞。另开聊天可以复查已处理事项、仍待决定的问题和原始记录。
