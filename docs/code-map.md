# workLog 代码地图

按功能找到入口，再在当前工作树核对实际调用和相关测试。下表列出多条路径共用的实现和容易混淆的边界。条目有出入时以源码为准。

## 任务与记录

| 要查的功能 | 从哪里读 | 复用时留意 |
| --- | --- | --- |
| 命令与聊天操作 | [CLI 分发](../worklog.py) · [Skill 指引](../skills/worklog/SKILL.md) | 先确认实际调用来源。人工命令、聊天和面板的授权要求不同。 |
| 任务状态、分类和原接力历史 | [worklog_store.py](../worklog_store.py) | 标准任务操作共用 `write_request`。创建任务和保存变更分别由 `create_task`、`append_change` 负责。 |
| 任务定义、进展、决定、待办与阻塞 | [worklog_context.py](../worklog_context.py) | 人工 `record`、聊天记录分项和面板阻塞操作最终共用 `add_record`。判断生效阻塞复用 store 的 `effective_blockers`。 |
| 任务列表与筛选 | [worklog_summaries.py](../worklog_summaries.py) | CLI 和面板共用 `tasks_sql`、`task_summary`。Dashboard 统计和下钻共用 `dashboard_category`。区分基础状态、显示状态和工作台统计分组。 |
| 对外读取与同步 | [公开协议](read-protocol.md) · [worklog_store.py](../worklog_store.py) | `task-get`、`snapshot` 读取当前任务，`changes` 返回提交时保存的历史内容。 |

## Agent 跟进与提交

| 要查的功能 | 从哪里读 | 复用时留意 |
| --- | --- | --- |
| 项目登记、工作目录绑定与授权 | [worklog_projects.py](../worklog_projects.py) · [worklog_followup.py](../worklog_followup.py) | Dashboard 用登记表枚举项目。自动跟进另查目录绑定与授权。 |
| 聊天来源和读取版本 | [worklog_followup.py](../worklog_followup.py) | `chat_provenance` 读取原生当前会话，`chat_versions` 关联本机绑定和原数据库。 |
| 任务归属与确认 | [候选查询](../worklog_context.py) · [通用 Skill](../skills/worklog/SKILL.md) | `task_list` 的归属模式读取完整候选。Agent 取得所需确认，CLI 复核动作权限和版本。 |
| 提交、查证与重试 | [worklog_submission.py](../worklog_submission.py) | `submit_chat_records` 独立提交项目事实，任务记录按任务分项提交，成功项保存回执。CLI 的 `operation_get` 调用 `lookup_chat_operation` 查证实际结果。结果不明时先查证，再按证据判断能否重新发起。 |

## 共享记忆

| 要查的功能 | 从哪里读 | 复用时留意 |
| --- | --- | --- |
| 启用、后台与定时 | [运行和设置](../worklog_memory_runtime.py) · [后台分发与草稿解析](../worklog_memory_backend.py) · [调度](../worklog_schedule.py) | CLI 与 Dashboard 共用 `save_memory_settings()`。正式整理领用租约时固定后台及选项，每次提交前复核启用状态和租约。App-only 合成测试与正式整理共用适配器和草稿校验。 |
| 后台适配 | [Codex](../worklog_memory_codex.py) · [DSH](../worklog_memory_dsh.py) · [OpenCode](../worklog_memory_opencode.py) | 各自从本机配置读取模型与推理强度，沿用 Agent 原生认证，只接收当轮材料。打包及已登记的调度使用同批运行文件。 |
| 首轮、增量、发布和恢复 | [项目和全局存储](../worklog_memory.py) | 用登记判定就绪。任务变更与结构化记录分别维护检查点。项目和全局通过同一入口校验身份、运行、版本和证据后发布。 |
| 原文与项目定位 | [CLI 分发](../worklog.py) · [记忆查询](../worklog_memory_query.py) | 聊天原文受实际工作目录绑定约束。定位只提供项目级线索。人工显式入口和聊天复用上下文组装，并沿用原文查证。 |
| 全局汇总和保存容量 | [全局选材和计量](../worklog_memory_global.py) | 每个项目批次结束后检查一次全局。用于比较的概览 Hash 和正文实际采用的来源分开记录。 |
| 工作目录与面板 | [目录绑定和指引](../worklog_followup.py) · [Panel 概览和设置](../gui/shared/panel/memory.js) · [Panel 读取工具](../gui/shared/panel_tools.py) | 独立记忆指引保留已有跟进区块及授权。Dashboard 与侧栏共用行内概览卡，切换时校验项目身份和当前视图。读取工具复用记忆有效性检查和项目就绪判定，设置与更新页共用就绪反馈。 |

## 界面与运行维护

| 要查的功能 | 从哪里读 | 复用时留意 |
| --- | --- | --- |
| Dashboard 与项目侧栏 | [共享页面](../gui/shared/panel/) · [project_panel.py](../gui/shared/project_panel.py) | 页面负责交互和筛选，Python 组装卡片、详情与跨项目统计。 |
| 面板工具与写入 | [Codex 服务](../gui/codex/worklog-panel/server.py) · [其他宿主桥接](../gui/shared/panel_bridge.py) | 两条路径共用 [工具分发](../gui/shared/panel_tools.py) 和 [任务操作](../gui/shared/task_actions.py)。写入取得项目锁后复核原视图的项目、数据库及失效状态。切换或关闭可先撤销视图。 |
| 宿主专有接入 | [Codex](../gui/codex/) · [OpenCode](../gui/opencode/) · [DSH](../plugins/dsh/) · [Agy](../gui/agy/) | 先查宿主如何提供会话、工作区和界面入口。 |
| 日报、周报与后台任务 | [日报](../worklog_daily.py) · [周报](../worklog_weekly.py) · [调度](../worklog_schedule.py) | 日报复用周报模块的项目统计。共用的 60 秒后台调度检查日报、周报和记忆整理是否到期。 |
| 打包配置与交付 | [打包入口](../scripts/worklog_delivery.py) · [两套配置](../scripts/delivery/) · [公共运行文件](../worklog_runtime_files.py) | 公共 CLI／Skill 每批只构建一次。四端和公共组件使用同一批次。宿主打包处理格式和特有依赖，安装清单固定各组件的渠道、版本、源码及文件摘要。第三版清单纳入 Agy，并保留来自同一载荷的独立 ZIP。安装器继续读取第二版清单。新 DSH 包不限定宿主版本，旧清单的 DSH 版本声明仍可读取。 |
| 初装、全量升级、重装 | [独立安装器](../scripts/install-worklog.py) · [清单读取](../worklog_install_manifest.py) · [宿主配置](../worklog_host_config.py) | `--scan` 返回可供确认的交付和原生登记范围。`--confirmed-scan` 在现有安装锁内复核该范围，执行回执包含各阶段耗时。Codex 优先查询本机插件列表，OpenCode 仅在原生缓存核对中识别同一官方 Git 来源的不同写法。固定版本 npm 登记的旧 OpenCode 插件仍可升级至清单指定的 Git 提交。DSH 链接限于同一 profile 的原生虚拟目录。[原锁文件](../worklog_update_guard.py)保护安装互斥和业务写入。后台按原加载状态刷新。Agy 先记录范围、批次、目标配置和启用状态，再通过官方 CLI 回读完成登记。 |
| 软件版本与升级 | [手动更新检查](../worklog_update.py) · [Panel 版本与升级入口](../gui/shared/panel/updates.js) | 版本页读取本机安装和检查历史，用户点击页内按钮时查询安装渠道。Panel 可生成和复制聊天请求，升级由独立安装程序执行。产品版本与组件版本可以不同。 |
| 项目库备份、升级、恢复 | [CLI](../worklog.py) · [数据库保护](../worklog_upgrade.py) | 使用 `project-migrations` 和 `migrate-project`。逐项目确认，复核身份、数据代次和恢复版本，先验证备份。独立恢复仍要求明确授权。 |
