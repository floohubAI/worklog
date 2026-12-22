# workLog for DeepSeek Harness

workLog DSH 插件使用 DeepSeek Harness 桌面的 Dashboard、项目侧栏、会话与工作目录接口。v1.1.0 已在 DeepSeek Harness 0.3.0-rc.4 验证原生 Dashboard 和定时记忆整理。请在安装后打开 Dashboard 和项目侧栏核对加载结果。包内附 workLog CLI／Skill 及共用任务面板。运行需要 Python 3.9 或更新版本，并能通过 `python3` 调用。

Dashboard「任务」页和项目侧栏的任务标签收在更新时间左侧的 `#` 中。点击即可查看、添加、移除或筛选标签。

## 安装和升级

启动一次桌面应用完成初始化并完全退出。使用桌面安装包随附的 `dsh`，可在桌面应用的「管理 dsh 命令」启用它。已从 TGZ 或 npm 安装时，可以用同一包名原地升级。以下 npm 命令以已发布的 0.5.2 为例，该版本的宿主要求以该包声明为准。 [npm 发布页](https://www.npmjs.com/package/worklog-dsh/v/0.5.2)

```sh
dsh --version
dsh plugin --profile desktop add worklog-dsh@0.5.2 --registry https://registry.npmjs.org --ignore-scripts
dsh plugin --profile desktop list
```

使用本地 0.5.2 TGZ 时，请在包含 TGZ 和校验文件的目录运行下列命令。

```sh
shasum -a 256 -c SHA256SUMS --ignore-missing &&
  dsh plugin --profile desktop add "$PWD/worklog-dsh-0.5.2.tgz" --ignore-scripts
dsh plugin --profile desktop list
```

重新打开 DeepSeek Harness，在左侧全局入口进入「workLog Dashboard」。在本地会话的右侧栏，从添加面板的选项中打开「workLog 项目侧栏」。核对原有项目、任务和记录。

## npm 和 Discover

公共 npm 包名为 `worklog-dsh`。在桌面 Discover 中添加社区索引后，搜索 `worklog-dsh`，选择来源为 `floohubAI/worklog#dsh` 的条目，核对显示的版本并安装、启用。索引更新前可用 npm 或 GitHub TGZ 安装指定版本。 [公开 npm](https://www.npmjs.com/package/worklog-dsh) · [社区索引](https://awesome-dsh-plugin.com/index.json) · [DSH 插件市场说明](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/docs/user/guide/plugin-market.md)

首次成功打开 Dashboard 时，workLog 会注册或复用当前用户的日报和周报后台任务。

## 核对实际使用的 Skill

宿主启动时优先使用经过验证的 `~/.agents/skills/worklog/`。公共 Skill 缺失、批次不同、版本太旧或页面资源不兼容时，宿主使用与插件同批的随包 Skill、CLI 和面板。Dashboard 和项目侧栏的「workLog 运行组件」可展开查看实际路径、版本、批次和 SHA-256。回退时摘要行会显示原因。更换公共安装后请重启宿主，在新聊天中核对实际 Skill 及其相邻的 CLI。

普通聊天从用户安装的公共 Skill 调用 CLI。请核对聊天实际加载的 `SKILL.md` 和相邻 CLI。该插件的运行组件信息显示面板使用的文件，聊天的 Skill 选择由 DSH 处理。

项目侧栏打开时根据本地工作目录定位项目。无法定位时，在面板内选择项目。侧栏按已选项目保存，聊天切换不会改变侧栏的项目。关闭侧栏或在侧栏内切换时，已发出且尚未提交的旧视图请求会被拒绝。

## 升级 schema 4 项目库

按目标交付包整体升级软件，再核对旧库位置、当前和目标 schema、备份目录。逐个确认需要迁移的项目。完成后刷新面板并回读原历史。 [升级与迁移](../../UPGRADE.md)

## 构建候选包

从固定提交运行 `scripts/worklog_delivery.py`。DSH 的自包含 TGZ 复用同批公共 Skill。单端调试可用 `python3 -B plugins/dsh/build.py --output-dir dist`。

## 隔离验收

准备独立的 DSH 配置目录、共享 Agent 配置目录和 Electron 用户目录。启动测试桌面时使用同一组测试目录，保持日常应用和项目的配置独立。首次启动隔离桌面，按欢迎页引导进入后退出，再向隔离 profile 安装候选包。

在两个合成项目分别创建同号任务，保存一次进展记录用于完成验收。分别从 Dashboard 和两个项目侧栏测试新增、各适用状态变更、手动设置和解除阻塞、完成、设置和清空优先级。每次保存后刷新同一个面板，并运行包内 CLI 的 `context --task` 核对任务 UUID、修订号和结果。一个会话提交后切到另一个会话，再打开原会话核对保存结果。对保存前已变化的任务核对版本冲突提示和原值。

验证安装和页面后，另外在同一合成项目执行 Codex 创建 → DSH 接手并保存 → OpenCode 读回的 CLI 接力。正式发行版本需从发布页重新下载并校验后复验。

## 卸载

退出 DeepSeek Harness，通过 `dsh plugin --profile desktop remove worklog-dsh` 卸载，然后重启。仍可用公共 CLI 读取项目下的 workLog 记录。后台任务在下次检查三端的实际安装登记，确认最后一个支持 Dashboard 的插件已卸载后注销。
