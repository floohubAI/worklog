# Agy 会话与项目核对

此探针用于 Agy App 2.38.0。它只保存公开调用的字段形状、合成项目目录和可核对的标识。正式适配器通过本地插件提供。

1. 运行 `python3 -B gui/agy/probe/prepare.py /private/tmp/一个尚不存在的目录`。脚本创建独立 HOME、Alpha、Beta 和各自的 T001，并输出插件目录。
2. 使用该临时 HOME、临时 Electron 用户目录和已隔离的 Agy 实例，用官方 `agy plugin install <插件目录>` 安装。只在该实例内建立两个测试项目及测试会话。
3. 在 Alpha 侧栏首次打开 workLog Session Probe，进入 Beta 的新聊天，再切回 Alpha。每次先查看探针收到的入口、初始化和会话事件，逐次选择项目并核对任务 UUID。比较 `observations.jsonl` 的视图标识与 SessionStart 的 conversationId、cwd 和 workspacePaths，只有两个来源都能对应到同一视图时才可判断宿主自动关联成立。
4. 退出隔离实例并卸载探针。自动化复跑 `python3 -B gui/agy/probe/verify_probe.py` 使用空入口参数和三个独立视图，返回 Alpha／Beta／Alpha 的实际任务 UUID。该命令模拟宿主输入。原生窗口的观测结果另记在本版正式验收材料。

Agy 官方文档说明手动打开 aux_pane 时传入空对象。生命周期 Hook 单独提供会话信息。缺少当前视图与 Hook 的可靠关联时需要手选项目。同一编号可在多个项目出现。[MCP Apps](https://antigravity.google/docs/mcp-apps) · [生命周期 Hook](https://antigravity.google/docs/hooks)
