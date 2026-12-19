# workLog OpenCode GUI

本版先以 macOS arm64 的 OpenCode Desktop `2.4.2` 验收。Dashboard 和项目侧栏使用本机 `~/.agents/skills/worklog/` 下的共享页面、配置和操作桥。项目侧栏打开时根据本地会话目录定位项目。无法定位时，可在侧栏中选择已登记项目。

Dashboard「任务」页和项目侧栏的任务标签收在更新时间左侧的 `#` 中。点击即可查看、添加、移除或筛选标签。

## 安装

1. 将通用 CLI／Skill v0.10.3 安装到 `~/.agents/skills/worklog/`，然后核对版本。新面板使用共享资源契约 2。如果通用脚本只识别到 Codex 旧路径，按手动步骤安装到公共路径。 [手动安装 Skill](https://github.com/floohubAI/worklog/blob/main/docs/user-guide.md#手动安装-skill)

   ```sh
   worklog_skill="$HOME/.agents/skills/worklog"
   (python3 -B "$worklog_skill/scripts/worklog.py" release-version &&
     for surface in dashboard project; do
       python3 -B "$worklog_skill/scripts/panel_assets.py" --skill "$worklog_skill" --surface "$surface" |
         python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("config", {}).get("version") != 2)' || exit 1
     done)
   ```

   检查失败时更新 Skill 后重试。缺少资源、摘要不匹配和契约版本不受支持都会使页面停止加载。
2. 通过 OpenCode 插件命令从公共 npm 安装 0.5.2，再核对登记版本。 [OpenCode 2.4.2 插件规范](https://github.com/anomalyco/opencode/blob/v2.4.2/services/site/src/content/plugins.mdx#L95-L131)

   ```sh
   opencode plugin add worklog-opencode-gui@0.5.2
   opencode plugin list
   ```

3. 重启 OpenCode Desktop。主页没有聊天时，也可以从标题栏打开 **workLog Dashboard**。在本地聊天中，从右侧栏的「+」菜单选择 **workLog 项目侧栏**。首次成功打开 Dashboard 时，workLog 注册或复用当前用户的日报、周报和更新检查后台任务。

## 升级和迁移

要订阅可升级的 Git 来源，使用发布说明列出的分支选择器。以下以 `main` 为例。同一个用户配置中应只有一个 workLog GUI 条目。 [OpenCode 插件管理](https://opencode.ai/docs/plugins/#manage)

```sh
worklog_source='github:floohubAI/worklog#main::path:gui/opencode'
opencode plugin add "$worklog_source"
opencode plugin check "$worklog_source"
opencode plugin update "$worklog_source"
```

OpenCode 会在启动后检查 Git 分支的更新。刚启动的服务可能尚未列出已登记的插件。请在同一项目目录等到 `opencode plugin list` 显示 workLog，再运行检查或更新命令。 [OpenCode 2.4.2 更新规则](https://github.com/anomalyco/opencode/blob/v2.4.2/services/site/src/docs/content/plugins.mdx#manage)

从 Git 固定标签、旧 TGZ 或旧的固定 npm 版本升级到 npm 0.5.2 时，先退出桌面并备份配置，再用 `opencode plugin remove <旧条目的完整值>` 移除旧条目，然后按上方步骤安装并核对。旧 Git 0.5.0 的完整来源是 `github:floohubAI/worklog#gui-opencode-v0.5.0::path:gui/opencode`。安装失败时，可按备份恢复旧条目。有效配置通常是 `~/.config/opencode/opencode.json` 或 `opencode.jsonc`，也可能由 `XDG_CONFIG_HOME` 或 `OPENCODE_CONFIG` 指定。

请在新聊天核对实际加载的 `SKILL.md` 和其相邻 CLI 的 `release-version`。项目、OpenCode 专用目录或显式 Skill 配置存在同名文件时，按照宿主实际使用的路径选择迁移。 [OpenCode 2.4.2 Skill 优先级](https://github.com/anomalyco/opencode/blob/v2.4.2/services/site/src/docs/content/skills.mdx#precedence)

卸载时使用 `opencode plugin remove <登记的完整来源>` 并重启。任务和记录继续保存在原 workLog 项目中。后台任务在下次检查三端安装登记，确认最后一个支持 Dashboard 的插件已卸载后注销。

### 将已有项目库从 schema 4 升级到 schema 5

按目标交付包整体升级软件，再核对旧库位置、当前和目标 schema、备份目录。逐个确认需要迁移的项目。完成后刷新面板并回读原历史。 [升级与迁移](../../UPGRADE.md)

## 本地 TGZ 安装

可运行 `npm pack --ignore-scripts worklog-opencode-gui@0.5.2` 下载正式 TGZ。在代码仓根目录也可运行 `npm pack --ignore-scripts --offline ./gui/opencode` 构建同名文件。

先按上文安装公共 CLI／Skill v0.10.3，再退出 OpenCode Desktop。把 TGZ 解压到计划长期保留的目录，用下面的命令生成解包后 `package` 目录的文件 URL。

```sh
worklog_candidate_tgz="/absolute/path/to/worklog-opencode-gui-0.5.2.tgz"
worklog_candidate_dir="/absolute/path/to/worklog-opencode-gui-0.5.2"
mkdir -p "$worklog_candidate_dir"
tar -xzf "$worklog_candidate_tgz" -C "$worklog_candidate_dir"
python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve().as_uri())' "$worklog_candidate_dir/package"
```

备份现有 OpenCode 配置，在 `opencode.json` 的 `plugins` 列表中用打印出的 `file://` URL 替换旧的 workLog 条目，保留其他插件配置。重开 OpenCode Desktop，再通过 `opencode plugin list` 和面板核对本地安装。

## 隔离桌面验收

使用测试用户目录和独立 `OPENCODE_DESKTOP_TEST_ROOT`，在其 `config/opencode/opencode.json` 中登记解包的候选包。通过临时用户目录中的 `~/.agents/skills/worklog/` 安装本版 Skill，并使用同一个测试用户目录创建两个合成 workLog 项目。给两个项目各建一个 `T001`，记录其 UUID、修订号和数据代次。

- 关闭所有聊天和草稿，回到主页。点击标题栏中的 Dashboard 入口，核对两个登记项目。记录应用版本、安装包 SHA-256 和实际加载的 Skill 路径。
- 打开两个本机会话。分别在右侧栏的「+」菜单打开 workLog，核对两个面板加载实际共享页面，以及当前侧栏的项目与会话工作目录一致。
- 在 Dashboard 和侧栏验证新增、开始、暂停、恢复、取消、重新打开、设置及解除阻塞、完成、优先级设置及清空。用 CLI 回读任务状态及记录。用外部 CLI 先写入再提交旧页面请求，确认返回版本冲突。
- 在 A 提交写入后迅速切换到 B，确认 B 不显示 A 的回执，也没有改动 B 的同号任务。重新打开 A，并分别用两个项目的 CLI 读回。只切换聊天后，原面板仍使用 A。在面板内改选项目或关闭后，原视图的请求应被拒绝。

运行 `npm --prefix gui/opencode test` 可单独验证适配层的消息和绑定行为。

要用候选包复跑 macOS 隔离桌面验收，指定 Skill ZIP、OpenCode GUI `.tgz` 和一个新的证据文件路径。脚本使用独立实例、独立随机端口，并在结束后关闭测试实例和服务。

```sh
python3 -B gui/opencode/test_desktop.py \
  --skill /absolute/path/worklog-skill-v0.10.3.zip \
  --plugin /absolute/path/worklog-opencode-gui-0.5.2.tgz \
  --evidence /absolute/path/opencode-desktop-evidence.json
```

要复验 Git 子目录安装，把 `--plugin` 换成 `--git-source`，传入包含 `::path:gui/opencode` 的完整候选来源。加上 `--legacy-plugin <旧版 TGZ>` 可在启动前通过 OpenCode 命令移除旧的本地路径，再从 Git 安装。使用本版 Skill 时，脚本记录首次打开 Dashboard 前后的隔离 LaunchAgent 状态。Git 验收还会通过 OpenCode 命令卸载插件，检查下次运行后台任务能否在包缓存仍存在时注销，以及配置和项目数据是否保留。

### 聊天使用公共 Skill

从普通 OpenCode 聊天加载 `~/.agents/skills/worklog/SKILL.md`，由 Shell 调用其相邻的公共 CLI。CLI 读取 OpenCode 提供的会话 ID，按当前项目和授权核对请求。面板单独使用打开时选定的项目。
