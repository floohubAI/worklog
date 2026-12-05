# workLog OpenCode GUI

本版先以 macOS arm64 的 OpenCode Desktop `2.4.2` 验收。Dashboard 和项目侧栏使用本机 `~/.agents/skills/worklog/` 下的共享页面、配置和操作桥。项目侧栏根据本地会话目录定位项目。

## 安装

1. 将通用 CLI／Skill v0.10.0 或兼容更新版本安装到 `~/.agents/skills/worklog/`，然后核对版本。新面板使用共享资源契约 2。如果通用脚本只识别到 Codex 旧路径，按手动步骤安装到公共路径。 [手动安装 Skill](https://github.com/floohubAI/worklog/blob/main/docs/user-guide.md#手动安装-skill)

   ```sh
   worklog_skill="$HOME/.agents/skills/worklog"
   (python3 -B "$worklog_skill/scripts/worklog.py" release-version &&
     for surface in dashboard project; do
       python3 -B "$worklog_skill/scripts/panel_assets.py" --skill "$worklog_skill" --surface "$surface" |
         python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("config", {}).get("version") != 2)' || exit 1
     done)
   ```

   检查失败时更新 Skill 后重试。缺少资源、摘要不匹配和契约版本不受支持都会使页面停止加载。
2. 通过 OpenCode V2 的插件命令安装 workLog 仓库的 `gui/opencode` 子目录。固定版本使用发布说明里的 Git 标签。 [OpenCode 2.4.2 插件规范](https://github.com/anomalyco/opencode/blob/v2.4.2/services/site/src/docs/content/plugins.mdx#L95-L131)

   ```sh
   opencode plugin add 'github:floohubAI/worklog#gui-opencode-v0.5.0::path:gui/opencode'
   opencode plugin list
   ```

   已完成第 1 步时，也可以添加公共 npm 来源，并由 OpenCode 管理该来源的更新。

   ```sh
   opencode plugin add worklog-opencode-gui@latest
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

固定标签或旧 TGZ 本地路径用户先退出桌面。在 OpenCode 的有效用户配置中核对 workLog 的旧条目，备份配置，然后用 `opencode plugin remove <旧条目的完整值>` 移除该条。按上文添加新来源后，核对 `opencode plugin list`、桌面两处入口及已有任务。安装失败时，可按备份恢复旧 workLog 条目。有效配置通常是 `~/.config/opencode/opencode.json` 或 `opencode.jsonc`，也可能由 `XDG_CONFIG_HOME` 或 `OPENCODE_CONFIG` 指定。

请在新聊天核对实际加载的 `SKILL.md` 和其相邻 CLI 的 `release-version`。项目、OpenCode 专用目录或显式 Skill 配置存在同名文件时，按照宿主实际使用的路径选择迁移。 [OpenCode 2.4.2 Skill 优先级](https://github.com/anomalyco/opencode/blob/v2.4.2/services/site/src/docs/content/skills.mdx#precedence)

卸载时使用 `opencode plugin remove <登记的完整来源>` 并重启。任务和记录继续保存在原 workLog 项目中。后台任务在下次检查三端安装登记，确认最后一个支持 Dashboard 的插件已卸载后注销。

## 构建候选包

在代码仓根目录运行 `npm pack --ignore-scripts ./gui/opencode`。生成的 `worklog-opencode-gui-0.5.0.tgz` 可离线解包。

## 隔离桌面验收

使用测试用户目录和独立 `OPENCODE_DESKTOP_TEST_ROOT`，在其 `config/opencode/opencode.json` 中登记解包的候选包。通过临时用户目录中的 `~/.agents/skills/worklog/` 安装本版 Skill，并使用同一个测试用户目录创建两个合成 workLog 项目。给两个项目各建一个 `T001`，记录其 UUID、修订号和数据代次。

- 关闭所有聊天和草稿，回到主页。点击标题栏中的 Dashboard 入口，核对两个登记项目。记录应用版本、安装包 SHA-256 和实际加载的 Skill 路径。
- 打开两个本机会话。分别在右侧栏的「+」菜单打开 workLog，核对两个面板加载实际共享页面，以及当前侧栏的项目与会话工作目录一致。
- 在 Dashboard 和侧栏验证新增、开始、暂停、恢复、取消、重新打开、设置及解除阻塞、完成、优先级设置及清空。用 CLI 回读任务状态及记录。用外部 CLI 先写入再提交旧页面请求，确认返回版本冲突。
- 在 A 提交写入后迅速切换到 B，确认 B 不显示 A 的回执，也没有改动 B 的同号任务。重新打开 A，并分别用两个项目的 CLI 读回。提交前切换会话时，核对旧页操作已失效。

运行 `npm --prefix gui/opencode test` 可单独验证适配层的消息和绑定行为。

要用候选包复跑 macOS 隔离桌面验收，指定 Skill ZIP、OpenCode GUI `.tgz` 和一个新的证据文件路径。脚本使用独立实例、独立随机端口，并在结束后关闭测试实例和服务。

```sh
python3 -B gui/opencode/test_desktop.py \
  --skill /absolute/path/worklog-skill-v0.10.0.zip \
  --plugin /absolute/path/worklog-opencode-gui-0.5.0.tgz \
  --evidence /absolute/path/opencode-desktop-evidence.json
```

要复验 Git 子目录安装，把 `--plugin` 换成 `--git-source`，传入包含 `::path:gui/opencode` 的完整候选来源。加上 `--legacy-plugin <旧版 TGZ>` 可在启动前通过 OpenCode 命令移除旧的本地路径，再从 Git 安装。使用本版 Skill 时，脚本记录首次打开 Dashboard 前后的隔离 LaunchAgent 状态。Git 验收还会通过 OpenCode 命令卸载插件，检查下次运行后台任务能否在包缓存仍存在时注销，以及配置和项目数据是否保留。
