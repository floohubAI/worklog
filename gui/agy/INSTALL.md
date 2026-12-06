# 在 Antigravity 安装 workLog

本安装包已在 Antigravity App 2.38.0 验证。它包含一份 Agy 插件和同一批次的公共 CLI／Skill。插件使用公共的 `~/.agents/skills/worklog` 读取页面并调用 CLI。本地验收使用临时用户目录及合成项目，已有日报和周报可供查看。报表自动调度沿用既有三个客户端的设置。

## 构建

在代码仓根目录运行以下命令。请指定本批次的正式 CLI／Skill ZIP。

```sh
python3 -B gui/agy/build_local.py --version 0.90.0 \
  --skill /path/to/worklog-skill-v0.90.0.zip --output-dir /path/to/local-packages
```

这里的版本是本地候选号。程序会检查公共资源契约、页面摘要、schema 5 迁移文件、运行时批次和 Agy 自动跟进支持，然后生成 `worklog-agy-0.90.0-local.zip`。安装包内的 `skill.zip` 保留传入文件的原始字节。

## 安装、升级和卸载

Agy 0.1.3 与公共 CLI／Skill v0.10.3 配套。若 Agy 安装器管理现有公共 Skill，可用本包的升级命令一起更新。若公共 Skill 由其他客户端维护，请先将它更新到同批版本，再用本包升级 Agy。

需要 Python 3、已安装的 Antigravity App，以及独立的官方 `agy` CLI。用 `agy plugin --help` 检查命令可用。请完全退出 Antigravity，把本地安装 ZIP 解压到空目录，再进入该目录。目标用户目录必须先创建，并在每次调用中明确指定。如果 `agy` 未加入 PATH，请在命令后加 `--agy /absolute/path/to/agy`。

```sh
python3 -B install.py install --home "$HOME"
```

安装器调用 `agy plugin install`，再以 `agy plugin list --json` 的实际登记路径、版本和已安装文件核对结果。Agy 插件位于目标 HOME 的 `.gemini/config/plugins/worklog`。Agy 的插件清单会列出 `worklog` MCP 服务和同名的聊天 Skill。聊天 Skill 读取公共 Skill 的说明并调用同一份 CLI。见 [Antigravity 官方插件命令](https://antigravity.google/docs/marketplace/)。

重新打开 Antigravity 后，从插件列表打开 Dashboard，从聊天侧栏打开 workLog。Agy 聊天开始处理请求后提供工作目录。侧栏在可确认唯一 workLog 项目时直接显示任务。需要手动选择时，展开「选择项目」。任务已显示后，可以从侧栏底部展开「切换项目」。升级时退出 Antigravity，进入新版 ZIP 的解压目录，继续使用同一个 HOME。重复安装同一版本可直接复用。

普通聊天的自动跟进沿用工作目录的 workLog 授权。启用后，聊天按项目规则保存确有依据的进展、待办和阻塞，历史来源使用 Agy 的真实会话 UUID。单独打开侧栏或选择项目不会授权聊天自动写入。

```sh
python3 -B install.py upgrade --home "$HOME"
python3 -B install.py uninstall --home "$HOME"
```

如果公共 Skill 已由其他客户端安装，只有内容一致时才会复用。内容不同或被修改时，安装器保留现有文件，并提示先协调更新依赖它的客户端。安装器可升级自己此前安装、内容仍与记录相符的公共 Skill。如安装失败，安装器先恢复原公共 Skill。宿主暂时不可用时会保留恢复记录；用同一个 HOME 重跑安装或升级命令，即可恢复插件并继续操作。卸载只移除来源与安装记录吻合的 Agy 插件，公共 Skill 会保留给其他客户端。安装记录在目标 HOME 的 `.local/share/worklog-agy-candidate` 中。

要隔离验收，可将 `--home` 指向一个新建的临时目录，再让独立 Agy 实例使用同一测试 HOME 和独立 Electron 用户配置目录。两个入口使用同一份面板。
