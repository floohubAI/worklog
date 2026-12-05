# Codex 会话侧栏

workLog 在 Codex 本地聊天右侧读取当前项目的未归档任务、当前进展、下一步、上次交接、待办和全部历史。页头平时显示「检查版本」，有可用新版时显示「更新」。进入更新页可查看已安装版本和更新设置。 [检查更新与升级](../../docs/user-guide.md#6-检查更新与升级)

## 仓库 Marketplace

发布时将生成的 `codex-marketplace/` 目录作为同一 GitHub 仓库的 `codex-marketplace` 分支根目录。目录包含插件、MCP 运行时和带校验值的共享 CLI／Skill 包。每次发布使用新的插件版本，Codex 在刷新 Marketplace 时据此替换缓存。

以下命令以隔离候选版本为例。正式构建使用对应的发布清单，省略候选版本参数。输出目录需为空或尚未存在。

```sh
python3 -B gui/codex/build_local.py --marketplace \
  --output-dir dist/marketplace-candidate \
  --candidate-version 0.3.90 --candidate-cli-version v0.6.1
```

用桌面随附的 Codex CLI 添加仓库目录并安装插件。需要 Python 3.9 或更新版本。

```sh
codex plugin marketplace add https://github.com/floohubAI/worklog.git --ref codex-marketplace
codex plugin add worklog-codex@worklog-codex --json
codex plugin marketplace upgrade worklog-codex
```

安装后重启 Codex。首次加载面板资源时，插件会将缺失的 CLI／Skill 安装到 `~/.agents/skills/worklog`。已有兼容版本继续使用。已安装版本过旧或共享资源不兼容时，面板会提示升级公共 CLI／Skill。Dashboard 从主侧栏打开，项目侧栏从项目目录下的本地聊天打开。 [Codex Marketplace 命令](https://developers.openai.com/plugins/build/plugins#add-a-marketplace-from-the-cli)

### 从 ZIP 安装迁移

从包含本版安装辅助程序的 workLog 源码目录运行以下命令，确认迁移旧插件。程序先读取和验证新插件的 MCP 资源，再移除旧 ZIP 插件登记。检测到 Codex 旧路径中的 Skill 时，会将其移到 `worklog-skill-backups/`，并在 JSON 回执中显示备份路径。兼容的公共 Skill、用户数据目录以及各项目的 SQLite 数据继续使用。

如果旧 ZIP 已在公共目录安装不兼容的 Skill，请先备份并升级到与目标 Marketplace 插件配套的 CLI／Skill，再迁移插件登记。也可以用统一安装入口的 `--migrate` 一次处理公共 Skill 与宿主插件。 [手动升级 Skill](../../docs/skill.md) · [用户指南](../../docs/user-guide.md)

```sh
python3 -B gui/codex/marketplace.py install --migrate
```

`marketplace.py` 也支持 `upgrade`、`--source`、`--ref` 及 `--codex`。可指定本地的候选目录和桌面随附可执行文件。测试时使用独立用户目录和 `CODEX_HOME`。旧 ZIP 安装、原生仓库分发和 OpenAI 官方目录提审各自验收。带本地 MCP 的官方目录提审资格等待发布组织确认。 [Desktop-only 提审资格](https://developers.openai.com/plugins/deploy/desktop-only)

## 构建完整包

ZIP 安装方式继续提供。[下载 Codex ZIP 安装脚本](https://github.com/floohubAI/worklog/releases/download/gui-codex-v0.7.1/install-codex.sh) · [核对 SHA256SUMS](https://github.com/floohubAI/worklog/releases/download/gui-codex-v0.7.1/SHA256SUMS)

在 workLog 仓库根目录运行以下命令。

```sh
python3 -B gui/codex/build_local.py
```

脚本在 `dist/` 输出 `worklog-codex-gui-v0.7.0-full.zip`，也可用 `--output-dir` 选择目录。完整包包含独立安装器、侧栏、CLI、Skill 及使用说明。安装步骤见 [INSTALL.md](INSTALL.md)。

准备 GitHub Release 附件时，运行以下命令。

```sh
python3 -B gui/codex/build_local.py --release-assets --output-dir dist/gui-codex-v0.7.1
```

该目录包含 `worklog-codex-gui-v0.7.0-full.zip`、`install-codex.sh` 和 `SHA256SUMS`。发布时把三份文件附到同一个 `gui-codex-v0.7.1` Release。下载脚本固定使用该版本和本次生成的 ZIP 校验值。

## 验证

```sh
python3 -B -m unittest discover -s gui/codex -q
python3 -B -m unittest discover -s tests -q
```

GUI 回归覆盖 Dashboard 和项目侧栏的跨项目读取、任务写入与继续任务草稿参数。安装测试覆盖整套替换、恢复以及校验失败，并在能够定位到真实 Codex CLI 时复跑独立安装。测试中的 Codex 配置和 Skill 目录均指向临时用户目录。

用正式 GUI 0.1.1 和 0.2.0 附件复跑实际安装后的回滚。把两个路径替换为对应 ZIP 的绝对路径。

```sh
WORKLOG_ROLLBACK_BASELINE=/path/to/worklog-codex-gui-v0.1.1-full.zip \
WORKLOG_ROLLBACK_CANDIDATE=/path/to/worklog-codex-gui-v0.2.0-full.zip \
python3 -B -m unittest discover -s gui/codex -p 'test_install.py' -k test_real_codex_restores_plugin_state_after_install_failure -v
```

使用 Chromium 验证两个面板的分页、分组、滚动位置和新增任务定位。测试默认调用与 Skill 打包相同的 Python 组装器，按 `gui/shared/panel/shell.html` 中的顺序内联各源码。要验证候选包，可在 Chromium 路径后传入解包后的 `worklog/gui/panel.html`。

```sh
node gui/codex/test_pagination.mjs /absolute/path/to/chromium
```

共享面板的 `shell.html` 列出源码装配顺序。`app.js` 初始化各功能并接收首次读取和刷新结果。`host.js` 管理宿主消息、请求 ID、超时和回执。`view-state.js` 保存列表筛选、页码、展开项及折叠项目。`navigation.js` 管理工作台的返回位置和焦点。`task-list.js` 渲染任务和筛选，`task-tags.js` 负责标签录入、筛选及任务标签弹层，`task-actions.js` 保管写入请求并用原请求重试。`history-materials.js` 读取任务详情、历史和资料。`reports.js` 按当前设置页面接收回执，`updates.js` 按检查顺序接收更新结果。

真实后端的 Chromium 验收使用 Node、Playwright、Chromium 和 Python 3。它在临时 HOME 内构建并解包 Skill，用 CLI 初始化 Alpha、Beta 两个项目，在浏览器中运行 OpenCode 的面板适配代码并调用包内实际操作桥。测试用 SDK 提供挂载、切换和 IPC 传输，可以延迟或丢弃一条实际回执。结束时自动清理用户目录、数据库和浏览器。已安装 Playwright 的环境可执行下方命令。如果 Playwright 是 npm 全局安装，在命令前设置 `NODE_PATH="$(npm root -g)"`。

```sh
node gui/shared/test_real_panel.cjs /absolute/path/to/chromium
node gui/shared/test_real_panel_tags.cjs /absolute/path/to/chromium
```


插件使用 Codex 本地兼容格式。安装器生成 MCP 配置时省略 `cwd`，侧栏由当前聊天对应的工作目录启动。项目定位会查找最近的 workLog 数据根，对已登记的项目核对数据库身份，且遇到当前 Git 仓库或 worktree 的根目录时停止向上查找。代码仓和项目管理目录分开的情况，请从项目管理目录新建本地聊天。

## 首版验收

在 macOS Codex 桌面端验证了完整安装、进展读回，以及 Codex 和 OpenCode 两次交接的摘要与原文。双版本验收中，聊天和侧栏均报告实际加载的 CLI／Skill `v0.4.1`，完整包随附 `v0.4.1`。未加载 Skill 的聊天提示「当前使用版本无法确认」。
