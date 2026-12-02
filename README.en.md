# workLog

[简体中文](README.md)

workLog turns information scattered across your chats with an agent into tasks, to-dos, and progress records you can track. Discuss the work as usual, then ask workLog to pull the agreed action items from the current chat and save them. As work progresses, ask your agent to update the records. This saves time you would spend creating tasks one by one, tracking progress by hand, and repeating context.

## Highlights

- **Find action items in chat.** The agent turns agreed work into tasks and to-dos and lists questions that still need a decision.
- **Track progress by task.** Save results, decisions, updates to to-dos, and next steps under the relevant task. Use the task ID to find its history and evidence of completion later.
- **Keep project data local.** Each project has its own SQLite database in `.worklog/` at the project root. The CLI can run on its own and provides a read-only interface for other tools.
- **Hand work across clients.** Create a task in Codex, pick it up and save progress in DeepSeek Harness, then read the same task and records in OpenCode.

## What's new

- **Overview and weekly report.** The Dashboard shows open, blocked, and completed task counts for each project. Click a count to open its task list. The Needs attention section gathers blocked tasks and high-priority open tasks.
- **Weekly snapshots across clients.** Codex, DeepSeek Harness, and OpenCode share one background job per macOS user. The report reads saved snapshots and can show a single project. [Weekly reports and snapshot settings (Chinese)](docs/user-guide.md#查看周报和配置快照)
- **Desktop installation from each host.** Codex uses the repository Marketplace, DeepSeek Harness accepts the TGZ from GitHub Releases, and OpenCode installs from a Git subdirectory. The unified macOS installer can scan for compatible desktop apps and install their plugins.
- **Existing projects continue to work.** The Dashboard and Project Sidebar share panel resources and support Simplified Chinese and English. Both can open existing schema 4 projects. The public read-only protocol is 2.0.

## Highlights from the previous release

- **Pick up work in a new chat.** Authorize workLog to follow one or more tasks in Codex. A new chat can read saved progress, to-dos, and blockers, then save its own results with their source. Completing the whole task still requires a separate confirmation.
- **Manage blockers and to-dos from either panel.** Set and clear blockers one at a time in the Dashboard or project sidebar. Both show to-do outcomes and their explanations. Recording an outcome for an older to-do preserves the original entry and completion evidence.
- **Browse and filter by page.** The Dashboard shows 20 tasks per page, and the project sidebar shows 12. Changing a filter returns to page one. Adding a task opens the page that contains it.
- **Read history and upgrade.** Open history entries with the mouse or keyboard. If GUI installation fails, the installer restores the previous plugin installation and enabled state. Existing schema 4 projects still work with read-only protocol 2.0.

## Installation

Choose the installation for your client. On macOS, you can use the unified installer to check which desktop apps it detects, then install the shared Skill and supported plugins. [Unified installer (Chinese)](docs/user-guide.md#统一安装桌面插件) · [Full installation and upgrade guide (Chinese)](docs/user-guide.md#1-安装)

| Component | Release | Installation |
| --- | --- | --- |
| General-purpose CLI and Skill | [v0.7.1](https://github.com/floohubAI/worklog/releases/tag/v0.7.1) | [Run the installer](#cli-edition-general-purpose-skill) on macOS or Linux |
| Codex GUI | [0.4.1](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.4.1) | [Install from the repository Marketplace](#gui-edition-codex-desktop) or use the full installer |
| DSH plugin | [0.2.1](https://github.com/floohubAI/worklog/releases/tag/dsh-v0.2.1) | [Install from Discover, npm, or the TGZ](#deepseek-harness-desktop-plugin), which includes the CLI and Skill |
| OpenCode GUI | [0.2.1](https://github.com/floohubAI/worklog/releases/tag/gui-opencode-v0.2.1) | Install the shared CLI and Skill, then [install from the Git subdirectory](#opencode-desktop-plugin) |

### CLI edition (general-purpose Skill)

Requires macOS or Linux with Python 3.9 or later and `curl`. Copy the entire block below into your agent chat.

```text
Please install the workLog CLI and its general-purpose Skill on this computer. Download the official installer below, run it with Bash, and tell me whether the installation succeeded and where it was installed.
https://raw.githubusercontent.com/floohubAI/worklog/main/scripts/install-cli.sh
```

The installer verifies the release package and installs the CLI and Skill to `~/.agents/skills/worklog`. If it finds an existing installation in the user-wide or legacy Codex location, it reports that path and keeps the installed version. After installation, start a new chat and load the `worklog` Skill. [Manual installation and upgrades (Chinese)](docs/user-guide.md#6-检查更新与升级)

### GUI edition (Codex desktop)

Requires a Mac with a Codex Desktop version that supports local plugins and Python 3.9 or later. Install using the `codex` command shipped with the desktop app.

```sh
codex plugin marketplace add https://github.com/floohubAI/worklog.git --ref codex-marketplace
codex plugin add worklog-codex@worklog-codex --json
```

Restart Codex when installation finishes. Open **workLog Dashboard** from the app list in the main sidebar, or open the workLog Project Sidebar on the right of a local project chat. The user guide covers migration from the previous ZIP installation and installation from the full package. [Installation and migration (Chinese)](docs/user-guide.md#在-macos-上安装-codex-gui) · [Codex GUI 0.4.1 full package](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.4.1)

### DeepSeek Harness desktop plugin

Verified with DeepSeek Harness Desktop 0.2.2-rc.5 on macOS arm64. Add the community index in Desktop Discover, search for `worklog-dsh`, and check the displayed version. You can also use the bundled `dsh` command to install from public npm or from the verified TGZ. [Installation guide (Chinese)](docs/user-guide.md#在-deepseek-harness-桌面安装插件)

### OpenCode desktop plugin

Verified with OpenCode Desktop 2.4.2 on macOS arm64. Install CLI and Skill v0.7.1 to `~/.agents/skills/worklog/`, then install from the `gui/opencode` subdirectory under the `gui-opencode-v0.2.1` tag. [Installation guide (Chinese)](docs/user-guide.md#在-opencode-桌面安装-gui)

## Getting started

Start a chat from your project's root directory and load the `worklog` Skill. If this is the first time using workLog in the project, say “Initialize workLog for this project.”

### 1. Create a task

- **CLI edition.** Once you've agreed on the work, say “Use workLog to create a task to verify the order amounts we just discussed. Add one to-do for regular orders and another for zero-amount orders.”
- **Codex GUI.** Send the same request in Codex. Open the project sidebar as described below and click **Refresh** (`刷新`) to see the new task.

### 2. Update a task

- **CLI edition.** When you have new results, say “Use workLog to update T001. The zero-amount orders are verified. Next, spot-check the refunds.” Replace `T001` with the task ID that workLog returned.
- **Codex GUI.** Click **Continue task** (`继续任务`) in the Dashboard or project sidebar to open an editable chat draft in the project's workLog directory. Send the prefilled draft to authorize that chat to follow the task. Click **Refresh** (`刷新`) after saving an update.
- **DSH or OpenCode.** Open a local chat in the same project directory and use the Skill to pick up the task and save progress. [Handoff between clients (Chinese)](docs/user-guide.md#在-codexdeepseek-harness-和-opencode-之间交接)

### 3. View a task

- **CLI edition.** Say “Use workLog to show the progress, open to-dos, and next step for T001.” If you don't know the task ID yet, ask “Which tasks are still open in this project?”
- **Codex GUI.** In a local Codex chat, show the tabs on the right and open **workLog Project Sidebar**. Filter tasks by status and expand a task to see its to-dos and history. [Add and open the sidebar (Chinese)](docs/user-guide.md#3-在-codex-侧栏查看任务)

## Screenshots

The Dashboard and project sidebar from the Codex GUI 0.2.0 release, shown with sample order-reconciliation data in the Chinese interface.

[![Side-by-side view of the workLog Dashboard task list and pagination and the project sidebar task details and to-dos](docs/images/codex-panels.png)](docs/images/codex-panels.png)

[Original Dashboard screenshot](docs/images/codex-dashboard.png) · [Original project sidebar screenshot](docs/images/codex-task-panel.png)

## Documentation

[User guide (Chinese)](docs/user-guide.md) · [CLI reference (Chinese)](docs/cli.md) · [Read-only protocol 2.0 (Chinese)](docs/read-protocol.md) · [Apache 2.0 license](LICENSE)
