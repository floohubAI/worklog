# workLog for DeepSeek Harness

workLog DSH 插件面向 DeepSeek Harness 桌面 `0.2.2-rc.5`。包内附 workLog CLI／Skill 及共用任务面板。运行需要 Python 3.9 或更新版本，并能通过 `python3` 调用。

## 安装和升级

启动一次桌面应用完成初始化并完全退出。使用桌面安装包随附的 `dsh`。可在桌面应用的「管理 dsh 命令」启用该命令。从发布页下载 TGZ 和 `SHA256SUMS`，在下载目录运行校验和安装命令。 [DSH 0.5.0 发布页](https://github.com/floohubAI/worklog/releases/tag/dsh-v0.5.0)

```sh
dsh --version
shasum -a 256 -c SHA256SUMS
dsh plugin --profile desktop add "$PWD/worklog-dsh-0.5.0.tgz" --ignore-scripts
dsh plugin --profile desktop list
```

已有 TGZ 或 npm 安装时，使用同一包名原地更新。

```sh
dsh plugin --profile desktop add "$PWD/worklog-dsh-0.5.0.tgz" --ignore-scripts
dsh plugin --profile desktop list
```

重新打开 DeepSeek Harness，在左侧全局入口进入「workLog Dashboard」。在本地会话的右侧栏，从添加面板的选项中打开「workLog 项目侧栏」。核对原有项目、任务和记录。

## npm 和 Discover

公共 npm 包名为 `worklog-dsh`。在桌面 Discover 中添加社区索引后，搜索 `worklog-dsh`，选择来源为 `floohubAI/worklog#dsh` 的条目，核对显示的版本并安装、启用。索引更新前可用 npm 或 GitHub TGZ 安装指定版本。 [公开 npm](https://www.npmjs.com/package/worklog-dsh) · [社区索引](https://awesome-dsh-plugin.com/index.json) · [DSH 插件市场说明](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/docs/user/guide/plugin-market.md)

首次成功打开 Dashboard 时，workLog 会注册或复用当前用户的日报和周报后台任务。

也可退出桌面后用公共 npm 安装或升级到指定版本。

```sh
dsh plugin --profile desktop add worklog-dsh@0.5.0 --registry https://registry.npmjs.org --ignore-scripts
dsh plugin --profile desktop list
```

## 核对实际使用的 Skill

宿主启动时优先使用经过验证的 `~/.agents/skills/worklog/`。公共同名 Skill 缺失、版本太旧或页面资源不兼容时，宿主会注册随包 Skill。两个面板使用同一份 CLI 和页面。更换公共安装后重启宿主，并在新聊天中核对实际加载的 `SKILL.md`、其相邻的 `scripts/worklog.py` 和 `release-version`。Dashboard 回执包含实际路径、版本及回退原因。

如果当前项目有同名 Skill，DSH 会依本身规则优先加载项目内的版本。请核对项目的 `.dsh/skills/` 或 `.agents/skills/`，并在确认后处理同名副本。两种方式都使用 `~/.local/share/worklog/` 下同一份配置、项目登记和锁文件。

## 构建候选包

在完整代码仓里使用 Python 和 npm 构建自包含的 `worklog-dsh-0.5.0.tgz`。

```sh
python3 -B plugins/dsh/build.py --output-dir dist
```

隔离验收可以附加 `--candidate-plugin-version X.Y.Z --candidate-cli-version vX.Y.Z`。包中包含 `dsh.bundle`、与 workLog 仓库对应的 npm 元数据、Skill 和面板资源。正式发布从对应 Git 提交构建，社区条目核对仓库、准确 npm 版本和发布时间。

## 隔离验收

准备独立的 DSH 配置目录、共享 Agent 配置目录和 Electron 用户目录。启动测试桌面时使用同一组测试目录，保持日常应用和项目的配置独立。首次启动隔离桌面，按欢迎页引导进入后退出，再向隔离 profile 安装候选包。

在两个合成项目分别创建同号任务，保存一次进展记录用于完成验收。分别从 Dashboard 和两个项目侧栏测试新增、各适用状态变更、手动设置和解除阻塞、完成、设置和清空优先级。每次保存后刷新同一个面板，并运行包内 CLI 的 `context --task` 核对任务 UUID、修订号和结果。一个会话提交后切到另一个会话，再打开原会话核对保存结果。对保存前已变化的任务核对版本冲突提示和原值。

验证安装和页面后，另外在同一合成项目执行 Codex 创建 → DSH 接手并保存 → OpenCode 读回的 CLI 接力。正式发行版本需从发布页重新下载并校验后复验。

## 卸载

退出 DeepSeek Harness，通过 `dsh plugin --profile desktop remove worklog-dsh` 卸载，然后重启。仍可用公共 CLI 读取项目下的 workLog 记录。后台任务在下次检查三端的实际安装登记，确认最后一个支持 Dashboard 的插件已卸载后注销。
