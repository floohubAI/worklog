# workLog 安装后怎么用

在要跟进的项目目录打开本地聊天，加载 workLog Skill。已有 workLog 项目时，请先确认该聊天的目录能定位到项目数据库。新项目需要你明确要求初始化。

- 「用 workLog 看这个项目还有哪些任务」会读该项目的待完成及阻塞任务。
- 「把今天完成的检查和下一步记到本项目的 T001」会先核对任务和当前会话归属，再保存有依据的进展。
- 「把 T001 的结果保存为进展，把下一步加入待办」。另一个聊天从同一项目读取任务后即可继续。

## 桌面入口

| 客户端 | Dashboard | 项目侧栏 |
| --- | --- | --- |
| Codex | 主侧栏的应用或插件入口中打开 workLog Dashboard | 本地聊天右侧选择 workLog 项目侧栏 |
| DeepSeek Harness | 左侧全局面板中打开 workLog Dashboard | 项目会话的右侧添加 workLog 项目侧栏 |
| OpenCode | 桌面主页标题栏中的 workLog Dashboard | 本地聊天右侧「+」中选择 workLog 项目侧栏 |
| Agy | 打开已注册的 workLog Dashboard | 打开项目侧栏后核对项目名称和目录 |

Dashboard 显示当前已登记项目。侧栏打开时根据宿主目录定位项目，也可以手选。聊天切换时，面板保留自己的项目。若两处结果不同，先核对项目目录与项目身份。有旧项目但 Dashboard 为空时，使用现有的项目登记流程；从旧 schema 读取失败时，按备份流程升级再重试。

## 安装来源和数据

- 当前会话使用的 CLI 是实际加载的 `SKILL.md` 旁边的 `scripts/worklog.py`。运行该脚本的 `release-version` 可核对 CLI／Skill 的路径和发布版本，`--version` 显示 CLI 协议版本。插件自身的版本在宿主插件详情中查看。
- 四端聊天使用同一份公共 Skill。DeepSeek Harness 的随包资源供独立面板使用。若新聊天显示不同版本，核对项目级同名 Skill、宿主显式配置和实际路径。
- 用户配置和已登记项目位于 `~/.local/share/worklog/followup.sqlite3` 和 `projects.json`。真实任务记录在项目自己的 `.worklog/worklog.sqlite3`。周快照保存在用户目录，由同一个后台任务生成。
- 在 macOS，通过统一入口安装至少一个 Dashboard 插件后注册后台任务。通过宿主原生入口安装后，首次打开 Dashboard 时注册。卸载最后一个插件后，后台在下次检查时注销。
- 打开失败或升级失败时，先核对宿主版本、安装来源及公共 Skill 版本。保留原项目和安装配置，在宿主外使用目标交付包执行整体重装。命令参数见同目录的 [commands.md](commands.md)。

- 在面板点「发起升级请求」，把完整指令带到加载了 workLog Skill 的聊天。恢复或迁移项目库需逐项目确认。 [安装、升级和重装](UPGRADE.md)
