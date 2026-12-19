# 安装 workLog Codex GUI

`gui-codex-v0.7.3` 完整包随附 workLog CLI／Skill `v0.10.3`。在 macOS 上需要 Python 3.9 或以上以及支持插件安装的 Codex 桌面端。 [仓库 Marketplace 安装及迁移](https://github.com/floohubAI/worklog/blob/gui-codex-v0.7.3/gui/codex/README.md#仓库-marketplace)

## 本地安装

解压完整包后，在终端进入 `worklog-codex-gui-v0.7.3` 目录运行以下命令。

```sh
python3 -B install.py
```

安装器会通过 Codex CLI 登记并启用本地侧栏。它会从 PATH 或应用安装目录查找 Codex CLI，也可以用 `--codex /absolute/path/to/codex` 指定。安装完成后可以移走解压目录。

Dashboard 和项目侧栏从 `~/.agents/skills/worklog/` 读取同一份 `gui/panel.html` 和 `gui-resource.json`。首次安装会将随包 CLI 和 Skill 放入这个目录。已有兼容版本时可以沿用。现有版本较旧、无法识别或与同版本随包文件有差异时，安装器会询问是否整套替换。共享资源缺失或不兼容时，需同意替换，或先安装兼容的独立 Skill，再运行 GUI 安装器。

如果 Codex 配置目录的 `skills/worklog/` 仍有旧安装，安装器会显示两处路径和版本，询问是否迁移。输入 `y` 后，安装器先校验 `~/.agents/skills/worklog/`，再将旧版移到 Codex 配置目录的 `worklog-skill-backups/` 并打印备份位置，最后启用 GUI。拒绝迁移或结束输入会保留原安装。安装失败时，安装器会恢复原 Skill、插件版本和启用状态，并显示失败步骤。

GUI 的本地插件文件保存在 Codex 配置目录的 `worklog/codex/`，默认配置目录为 `~/.codex`。项目级 Skill 由各项目维护。在不同项目中打开聊天时，通过「查看当前使用的 workLog 版本」可以确认实际选用的 Skill。

## 打开 Dashboard

安装后重启 Codex，从主侧栏的应用列表打开或固定 **workLog 全局总览**（**workLog Dashboard**）。Dashboard 可查看本机已登记的项目和任务，也可与项目侧栏同时使用。

## 打开项目侧栏

1. 从 workLog 项目根目录或其中的子目录新建本地 Codex 聊天。如果界面还处于草稿状态，先发一条消息建立聊天。
2. 在聊天里让 workLog Skill 读取任务。需要通过普通聊天写入时，在 Codex 审阅并信任插件包含的 workLog Hooks，随后开始新一轮。未看到有效原生提示时，聊天仍可读取。
3. 在右侧显示标签页，从「更多工具和快捷方式」打开 **workLog Project Sidebar**。部分宿主版本在「＋ → 更多工具 → 插件和 MCP」下显示 **workLog 项目侧栏**。
4. 展开任务查看上次交接、待办和全部历史。点击「刷新」读取侧栏当前项目的最新记录。侧栏打开时尝试从工作目录定位项目，也可在侧栏中选择已登记项目。新版侧栏要求 schema 5 和同批 CLI／Skill。升级已有项目时先用 CLI 备份，再显式执行 upgrade。

在侧栏点「检查版本」开始检查。有可用新版时，页头显示「更新」，点击查看检查结果。在更新页展开「已安装版本」可查看各安装项，选择「发起升级请求」并复制到聊天，由 Agent 核对目标和范围后请你确认。 [检查更新与升级](../../docs/user-guide.md#6-检查更新与升级)
