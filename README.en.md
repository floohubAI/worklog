# workLog

[简体中文](README.md)

workLog turns information scattered across your chats with an agent into tasks, to-dos, and progress records you can track. Discuss the work as usual, then ask workLog to pull the agreed action items from the current chat and save them. As work progresses, ask your agent to update the records. This saves time you would spend creating tasks one by one, tracking progress by hand, and repeating context.

**Current stable release** [workLog v1.1.5](https://github.com/floohubAI/worklog/releases/tag/v1.1.5). The same package supports initial installation, full upgrades, and repair. [Installation and upgrade guide (Chinese)](UPGRADE.md)

## What's new in v1.1.5

- On Windows, `init` could incorrectly report `update_verification_pending` or reject an unchanged `AGENTS.md`. Before updating instructions, workLog now checks the original bytes and stops on conflicts so you can review changes and retry.
- Windows validation covers the Python [CLI and Skill ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-v1.1.5-shared-skill.zip). [Verify the checksum](https://github.com/floohubAI/worklog/releases/download/v1.1.5/SHA256SUMS), extract the ZIP and use Python to run `worklog/scripts/worklog.py`. Windows support excludes the unified installer, desktop plugins and background scheduling. Keep your existing project database.

## What's new in v1.1.4

- Failed chat record writes report unexpected or missing fields and locate invalid progress impacts. The command reference includes an example with file evidence and impacts.

## What's new in v1.1.3

- Fixed intermittent automatic project selection in the Antigravity (Agy) sidebar when SQLite auxiliary files are absent or the workspace is updated during lookup.

## What's new in v1.1.2

- The macOS installer prefers Codex's local plug-in inventory to reduce waits for the remote catalogue.
- OpenCode cache checks recognize known spellings of the same official repository and still verify the pinned commit and files.
- Upgrades can recheck the confirmed scan under the installation lock. The receipt reports elapsed time by phase, and the existing 60-second background schedule continues to run.

## What's new in v1.1.1

- **Check for updates manually.** Open **Versions and upgrades** in the Dashboard or project sidebar, then select **Check version** to query the configured channels. Automatic update checks and macOS update notifications have been removed.
- **Scheduled reports and memory maintenance continue.** The 60-second job still checks whether daily reports, weekly reports, and memory maintenance are due. Upgrades still require the user to confirm the full scope.

## Memory maintenance added in v1.1.0

- **Choose a memory backend.** Select Codex, DeepSeek Harness (DSH), or OpenCode in Dashboard Memory Settings or with the standalone CLI command `memory-configure`. Choose a model and reasoning effort from the agent's local configuration or follow its defaults. Read back your settings with `memory-settings`.
- **Test before saving.** The Dashboard tests the current selection with a fixed sample. Saved changes take effect on the next run. A run already in progress keeps its original settings.
- **Run memory maintenance on a macOS schedule.** After setup, workLog can update project memories and the global overview with the Dashboard closed. Each backend uses its existing agent login with execution tools disabled. workLog validates the draft before saving it. Upgrading from v1.0.2 preserves existing confirmation and memory checkpoints.

## Highlights

- **Find action items in chat.** The agent turns agreed work into tasks and to-dos and lists questions that still need a decision.
- **Track progress by task.** Save results, decisions, updates to to-dos, and next steps under the relevant task. Use the task ID to find its history and evidence of completion later.
- **Keep project data local.** Each project has its own SQLite database in `.worklog/` at the project root. The CLI can run on its own and provides a read-only interface for other tools.
- **Hand work across clients.** Create a task in Codex, pick it up and save progress in DeepSeek Harness, then read the same task and records in OpenCode.

## Features from earlier releases

- **Manage task tags from `#` on the task row.** In Dashboard Tasks and the project sidebar, select `#` next to the updated time to view, add, remove, or filter by tags.
- **Identify the current project and save the real conversation ID in Agy.** The project sidebar selects a verified project automatically. When automatic follow-up is enabled, task history includes the native Agy conversation UUID. [Agy installation and use (Chinese)](gui/agy/INSTALL.md)

- **Read seven days of daily reports in the Dashboard.** Daily and Weekly sit beside each other and share the project selection with Tasks. Daily reports use the same metrics as weekly reports: tasks created, advanced, completed, and chat records. Each report has its own schedule and time zone settings. [Daily and weekly reports (Chinese)](docs/user-guide.md#查看周报和配置快照)
- **Open materials from task history.** Open a web link or a local file from the original record in the Dashboard or Project Sidebar. The Materials section also lets you open an item or jump to each source record. Copy the original path if a file moved or a relative path has no base directory. [Open task materials (Chinese)](docs/user-guide.md#打开任务历史中的资料)
- **Record work from ordinary chats.** Automatic recording is off by default. Once you explicitly authorize a project, Codex, DeepSeek Harness, and OpenCode chats in a bound directory under the same macOS account can save new progress, concrete to-dos, and actual blockers to the relevant open task. You can revoke access at any time. Completing a task still requires separate confirmation. [Set up or revoke access (Chinese)](docs/user-guide.md#在普通聊天中自动记录工作成果)
- **Keep using existing projects.** The v0.10.3 CLI supports schemas 4 and 5. The new GUI requires schema 5 and the matching CLI/Skill release. The public read-only protocol remains 2.0.

## Highlights from the previous release

- **Overview.** See completed, open, and blocked task counts by project. Click a project or a count to open the matching task list. Open a task directly from **Needs attention**, which shows unfinished blocked tasks and unblocked P0 and P1 tasks that are still open.
- **Tasks.** Filter by project, status, and priority. Expand a task to see its progress, next step, to-dos, and history. Ask your agent to save an update in chat, then refresh the panel to see it in the task.
- **Weekly report.** See the latest saved snapshot and six weeks of task activity and chat records. Switch between totals and project comparisons. Tasks and Weekly report share the project selection. The three desktop plugins share one background job per macOS user to save snapshots on the configured schedule. [Weekly reports and snapshot settings (Chinese)](docs/user-guide.md#查看周报和配置快照)
- **Desktop installation.** Codex uses the repository Marketplace, DeepSeek Harness supports public npm, GitHub TGZ releases, and community Discover, and OpenCode installs from a Git subdirectory. The unified macOS installer can detect compatible desktop apps and install their plugins.

This patch restores the task title and project line on **Needs attention** cards in wide layouts. The Dashboard and project sidebar share a panel that supports Simplified Chinese and English. Existing schema 4 projects remain compatible with the public read-only protocol 2.0.

## Highlights from earlier releases

- **Pick up work in a new chat.** Authorize workLog to follow one or more tasks in Codex. A new chat can read saved progress, to-dos, and blockers, then save its own results with their source. Completing the whole task still requires a separate confirmation.
- **Manage blockers and to-dos from either panel.** Set and clear blockers one at a time in the Dashboard or project sidebar. Both show to-do outcomes and their explanations. Recording an outcome for an older to-do preserves the original entry and completion evidence.
- **Browse and filter by page.** The Dashboard’s Tasks tab shows 20 tasks per page, and the project sidebar shows 12. Changing a filter returns to page one. Adding a task opens the page that contains it.
- **Read history and upgrade.** Open history entries with the mouse or keyboard. If GUI installation fails, the installer restores the previous plugin installation and enabled state. Existing schema 4 projects still work with read-only protocol 2.0.

## Installation

Download the [v1.1.5 unified release ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-v1.1.5.zip), verify it against [SHA256SUMS](https://github.com/floohubAI/worklog/releases/download/v1.1.5/SHA256SUMS), and follow the [installation, upgrade, and repair guide (Chinese)](UPGRADE.md). To install just the shared CLI and Skill, run `bash install-cli.sh` from the extracted directory. For a standalone Antigravity installation, download the [matching Agy ZIP](https://github.com/floohubAI/worklog/releases/download/v1.1.5/worklog-agy-1.1.5-local.zip).

### Legacy installation options

Use the following instructions to maintain earlier releases.

| Component | Release | Installation |
| --- | --- | --- |
| General-purpose CLI and Skill | [v0.10.3](https://github.com/floohubAI/worklog/releases/tag/v0.10.3) | [Run the installer](#cli-edition-general-purpose-skill) on macOS or Linux |
| Codex GUI | [0.7.3](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.7.3) | [Install from the repository Marketplace](#gui-edition-codex-desktop) or use the full installer |
| DSH plugin | [0.5.0](https://github.com/floohubAI/worklog/releases/tag/dsh-v0.5.0) | [Install from npm or the GitHub TGZ](#deepseek-harness-desktop-plugin). Both include the CLI and Skill. |
| OpenCode GUI | [0.5.0](https://github.com/floohubAI/worklog/releases/tag/gui-opencode-v0.5.0) | Install the shared CLI and Skill, then [install from the Git subdirectory](#opencode-desktop-plugin) |
| Antigravity (Agy) plugin | [0.1.3](https://github.com/floohubAI/worklog/releases/tag/agy-v0.1.3) | [Download the local installer](#antigravity-desktop-plugin). It includes the CLI and Skill. |

### CLI edition (general-purpose Skill)

On macOS or Linux with Python 3.9 or later, use the [installer pinned to v0.10.3](https://raw.githubusercontent.com/floohubAI/worklog/v0.10.3/scripts/install-cli.sh) for CLI and Skill `v0.10.3`, or download and verify the [standalone Skill ZIP (Chinese)](docs/skill.md). After installation, start a new chat and load the `worklog` Skill.

If you have a development candidate containing `delivery.json` and `install-worklog.pyz`, verify it and run `bash install-cli.sh` from the extracted directory. To install desktop plugins or upgrade an existing installation, use the [candidate guide (Chinese)](UPGRADE.md).

### GUI edition (Codex desktop)

Requires a Mac with a Codex Desktop version that supports local plugins and Python 3.9 or later. Install using the `codex` command shipped with the desktop app.

```sh
codex plugin marketplace add https://github.com/floohubAI/worklog.git --ref codex-marketplace
codex plugin add worklog-codex@worklog-codex --json
```

Restart Codex when installation finishes. Open **workLog Dashboard** from the app list in the main sidebar, or open the workLog Project Sidebar on the right of a local project chat. The user guide covers migration from the previous ZIP installation and installation from the full package. [Installation and migration (Chinese)](docs/user-guide.md#在-macos-上安装-codex-gui) · [Codex GUI 0.7.3 full package](https://github.com/floohubAI/worklog/releases/tag/gui-codex-v0.7.3)

### DeepSeek Harness desktop plugin

Quit DeepSeek Harness, then use its bundled `dsh` command to install from public npm. You can also download and verify the TGZ from GitHub Releases. Discover uses a community index, so check the listed version before installing. [Installation guide (Chinese)](docs/user-guide.md#在-deepseek-harness-桌面安装插件)

```sh
dsh plugin --profile desktop add worklog-dsh@0.5.0 --registry https://registry.npmjs.org --ignore-scripts
dsh plugin --profile desktop list
```


### OpenCode desktop plugin

Install CLI and Skill v0.10.3 to `~/.agents/skills/worklog/`, then use the `opencode` command bundled with Desktop to install from the release tag. [Installation guide (Chinese)](docs/user-guide.md#在-opencode-桌面安装-gui)

```sh
opencode plugin add 'github:floohubAI/worklog#gui-opencode-v0.5.0::path:gui/opencode'
opencode plugin list
```

### Antigravity desktop plugin

Download and verify the local installer ZIP, quit Antigravity, then follow the bundled instructions. The plugin was tested with Antigravity App 2.38.0. Open Dashboard from Plugins. The sidebar selects a verified project automatically and offers manual selection when needed. [Installation (Chinese)](gui/agy/INSTALL.md)

## Getting started

Start a chat from your project's root directory and load the `worklog` Skill. If this is the first time using workLog in the project, say “Initialize workLog for this project.”

### 1. Create a task

- **CLI edition.** Once you've agreed on the work, say “Use workLog to create a task to verify the order amounts we just discussed. Add one to-do for regular orders and another for zero-amount orders.”
- **Codex GUI.** Send the same request in Codex. Open the project sidebar as described below and click **Refresh** (`刷新`) to see the new task.

### 2. Update a task

- **CLI edition.** When you have new results, say “Use workLog to update T001. The zero-amount orders are verified. Next, spot-check the refunds.” Replace `T001` with the task ID that workLog returned.
- **Codex GUI.** Click **Continue task** (`继续任务`) in the Dashboard or project sidebar to open an editable chat draft in the project's workLog directory. Send the prefilled draft to authorize that chat to follow the task. Click **Refresh** (`刷新`) after saving an update.
- **DSH or OpenCode.** Open a local chat in the same project directory and use the Skill to pick up the task and save progress. [Continue in another client (Chinese)](docs/user-guide.md#从另一个客户端继续任务)

### 3. View a task

- **CLI edition.** Say “Use workLog to show the progress, open to-dos, and next step for T001.” If you don't know the task ID yet, ask “Which tasks are still open in this project?”
- **Codex GUI.** In a local Codex chat, show the tabs on the right and open **workLog Project Sidebar**. Filter tasks by status and expand a task to see its to-dos and history. [Add and open the sidebar (Chinese)](docs/user-guide.md#3-在-codex-侧栏查看任务)

## Screenshots

All four images use sample data and the Simplified Chinese interface. The Overview and Project Sidebar were captured in a separate DeepSeek Harness test profile. Tasks and Weekly report preview the shared panel in a browser.

### Overview

[![The Overview shows project task counts and Needs attention cards](docs/images/dsh-dashboard-workbench.jpg)](docs/images/dsh-dashboard-workbench.jpg)

### Tasks

[![The Tasks tab shows a project selector, status and priority filters, a task list, and pagination](docs/images/dashboard-tasks.png)](docs/images/dashboard-tasks.png)

### Weekly report

[![The Weekly report shows the latest snapshot and six-week trends in task activity and chat records](docs/images/dashboard-weekly.png)](docs/images/dashboard-weekly.png)

### Project Sidebar

[![The Project Sidebar shows current progress, a next step, to-dos, and history](docs/images/dsh-project-sidebar.jpg)](docs/images/dsh-project-sidebar.jpg)

## Documentation

[User guide (Chinese)](docs/user-guide.md) · [CLI reference (Chinese)](docs/cli.md) · [Read-only protocol 2.0 (Chinese)](docs/read-protocol.md) · [Apache 2.0 license](LICENSE)
