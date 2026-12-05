# workLog bundled CLI

Use Python 3.9 or newer and the absolute path to the bundled `scripts/worklog.py`. The CLI defaults to the current directory. Use `--project <root>` before the command to select another confirmed project. Data is under that project's `.worklog` directory.

| Intent | Command | Input and result |
| --- | --- | --- |
| Read the installed release | `release-version` | Returns `result.release_version` and the running CLI path, with the CLI protocol in `protocol_version`. A missing or invalid manifest yields a null release version and 「无法识别」. |
| Check for an update | `check-update` | Requests official GitHub Releases and returns installed and latest CLI／Skill releases, a comparison status, the Release link when available, and the reason for a failed lookup. |
| Identify project | `identity` | Returns `result.name` and supported read capabilities. Project data responses contain `project_id`, `data_generation` and `protocol_version`. |
| Read task | `task-get T001` | Accepts a display number or UUID. Includes base and display states, archive flag, nullable priority, active run and record references. Includes completion details for a `DONE` task. |
| Discover tasks | `summaries --type task --status IN_PROGRESS` | Default: unarchived tasks. Select `--view pending` or `--view archived`; combine `--status`, `--display-status`, `--blocked`, `--priority p0…p3` and `--task`. Includes base and display states plus nullable priority. |
| Find record summaries | `summaries --type record --status OPEN --task T001` | Also filters by `--kind` or `--blocked`. Use `RESOLVED` for closed work and `SUPERSEDED` for replaced versions. Pass `--limit` and use `next_cursor` with `--cursor` for the next page. |
| Read project or task context | `context`, `context --task T001` | Goals, progress, decisions, impacts, open items, constraints, documents and source references. Task includes `revision` and `context_position`, plus `completion` when `DONE`. Schema 4 task detail includes `entry_refs`, `lifecycle_history` and `reopen_candidates`. |
| Open context record | `record-get <record_id>` | Saved Markdown, details, references and replacement links. |
| Save a context batch | `record` | Read the fields below. The receipt contains the saved IDs and the new task context position. |
| Automatically save a task result | `record --automatic --work-dir <chat-work-root>` | Requires an explicit `--project` with the bound management path and a matching native host session. Uses the original `record` request and receipt. |
| Read original | `entry-get <entry_id>` | Returns unchanged `result.body_md` and metadata. Use an entry ID from the same project's task context, completion evidence or snapshot. |
| List tasks and record references | `snapshot` | Returns `watermark`, all tasks including archived tasks, and progress and handoff references. |
| Read changes after a snapshot | `changes --project-id <id> --data-generation <generation> --after <seq>` | Returns changes in ascending sequence, `next_after`, `has_more` and `watermark`. Pass `--limit` for pages of 1 to 500 changes. |
| Initialize on request | `init` | Reads JSON with `name`. Adds the shared instructions and a local binding. Existing project with the same name returns its existing identity. Pass `--enable-followup` to grant local permission explicitly. |
| Read or filter tags | `task-get T001`, `summaries --type task --tag 售前 --tag 客户A` | Schema 5 returns ordered `tags`. Repeated filters match any complete, case-sensitive name before pagination; combine with status or priority. |
| Change tags | `task-add-tags`, `task-remove-tags` | Use the common write fields, `task_id`, `expected_revision`, and a nonempty `tags` array, e.g. `["售前", "客户A"]`. Accepts a leading # or ＃. Retry the same operation with the original request and revision. |
| Create on request | `task-create` | Reads common write fields, `title` and optional `priority` and schema 5 `tags` (a list of separate names). Returns the new task in `result.task`. |
| Start on request | `task-start` | Reads common write fields, `task_id` and `expected_revision`. Starts a `TODO` task without opening a run. |
| Complete on request | `task-complete` | Reads the start fields plus `completed_scope`, `evidence` and optional `todo_dispositions`. Returns `result.task` with completion details. |
| Pause or resume | `task-pause`, `task-resume` | Same guards as `task-start`. On schema 5, pause accepts `TODO` or `IN_PROGRESS`. Resume restores the saved base status and preserves any active run. Resume a task paused from `TODO` before starting or claiming it. |
| Cancel | `task-cancel` | Same guards plus nonempty `reason`. Closes the active run. |
| Archive or unarchive | `task-archive`, `task-unarchive` | Same guards. Applies to `DONE` or `CANCELLED`; preserves the base status. |
| Reopen | `task-reopen` | Same guards plus a nonempty `reason` and at least one `evidence` reference. Returns `TODO` and lists candidates in `result.lifecycle.reopen_candidates`. |
| Set or clear priority | `task-set-priority` | Same guards plus `priority` set to `p0`, `p1`, `p2`, `p3` or JSON `null`. |
| Claim | `claim` | Reads common write fields, `task_id`, `expected_revision`, `client` and `session_id`. When the user confirms replacing an active run, also pass `replaces_run_id` from the latest task. |
| Save progress | `checkpoint` | Reads common write fields, `task_id`, `expected_revision`, `run_id`, `summary`, `body_md` and `next_step`. |
| Hand off | `handoff` | Reads the same fields as `checkpoint`. Returns a new handoff entry and clears the active run. |

`release-version` and `check-update` can run without a project. Both are read-only. The release version comes from `release-version.json` next to the CLI script. The `--version` flag returns the protocol version as plain text. The update check matches stable `vX.Y.Z` tags for the CLI／Skill and excludes drafts and prereleases. Its comparison codes are `update_available`, `up_to_date`, `ahead` and `unknown`. On remote failure, the comparison is `unknown` and the local release is still included when known.

Common write fields are `operation_id`, `project_id` and `data_generation`. Use a newly generated UUID for each new operation. For the original task and handoff writes, `result.seq` and `result.change_id` identify the receipt, `result.task.revision` is the new task revision, and `result.task.active_run.run_id` identifies the run when it is still open.

For `task-start` and `task-complete`, take the latest `expected_revision` from `context --task` and pass the task UUID or display number as `task_id`. Both commands require schema 3 or newer and a CLI compatible with the project's schema. The start command accepts `TODO`. The completion command accepts `TODO`, `IN_PROGRESS` or `PAUSED` and requires a nonempty `completed_scope` and at least one saved evidence reference.

Pause, resume, cancel, archive, reopen and priority writes support schemas 4 and 5. On schema 4 only IN_PROGRESS tasks can be paused, and they resume to IN_PROGRESS. Schema 5 also allows pausing TODO and restores the saved status. Reopen evidence may be a saved work record or `{"type":"USER_CONFIRMATION","note":"<confirmed instruction>"}`. To bring back an available historical TODO or BLOCKER, send a new task-scoped `OPEN` item of the same kind to `record` with `carry_forward_id` set to the selected original record ID. Its original reference is stored automatically.

The public read commands use protocol 2.0 on schemas 4 and 5. A schema 4 to 5 upgrade preserves existing 2.0 cursors. You can explicitly pass `--protocol-version 2.0` before a public read command. A request for 1.0 returns `invalid_input`. Run local commands without the protocol option. Start synchronization with a 2.0 `snapshot` and pass its `watermark` to `changes --after`. Clients moving from 1.0 start from this new snapshot. Keep the read and applied positions for each protocol version, project and data generation. If a public cursor predates the migration boundary, `cursor_stale` gives the earliest position in `details.min_after`. Read a new snapshot to resume.

An evidence item is `{"type":"RECORD","target_record_id":"<record_id>"}` for current task progress or current project progress linked to this task. An item can also be `{"type":"ENTRY","target_entry_id":"<entry_id>"}` for a saved progress or handoff entry from this task. With open task TODOs, pass `todo_dispositions` as a JSON object keyed by each current TODO's record ID, with a nonempty explanation as the value. Resolve open task blockers through `record` before completing. The `completion` result includes `completed_at`, `completed_scope`, `evidence` with `command` and `id` on each item, and `todo_dispositions`. Completion closes an active run in the same write.

If the user authorizes upgrading an older project, first run `backup --output <new-absolute-backup-path>` with the bundled CLI, then run `upgrade --backup <same-absolute-backup-path>` against that same project. Inspect both results, then retry the operation with the current CLI or Skill. To verify recovery, use the corresponding old CLI on an isolated copy of the backup. Check the saved task, original records, references and receipts before upgrading the copy. For a schema 3 `DONE` task, review completion details locally with `context --task T001`, using the task's actual number.

## Shared project registry

| Intent | Command |
| --- | --- |
| List registered projects | `projects list` reports which paths are available, unavailable, or have a different project ID. |
| Register an existing project | `--project <root> projects register` reads the database identity before adding the path. |
| Update a moved project | `--project <new-root> projects move --from <old-root> --project-id <project-id>` checks the ID at the new path. |
| Remove a registration | `--project <root> projects remove --project-id <project-id>` removes the matching registry item and keeps the database. |

The registry is `~/.local/share/worklog/projects.json` for both clients. A new database is registered automatically. If `init` returns `project_registration_failed`, the database has been created. Check the registry failure and retry with `--project <root> projects register`. An existing database requires explicit registration.

When upgrading from the registry, confirm a single project from the list, then pass its root as `--project` and its ID as `--project-id` to both `backup` and `upgrade`. Each command verifies that ID against the actual database inside its transaction.

## Local follow-up setup

Use this sequence for an existing project. Replace the shell variables with the confirmed paths and the actual IDs from preview.

```sh
python3 -B "$CLI" --project "$PROJECT" followup preview --work-dir "$WORK_DIR"
python3 -B "$CLI" --project "$PROJECT" followup apply --work-dir "$WORK_DIR" \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION" --write-instructions --enable
python3 -B "$CLI" followup status --work-dir "$WORK_DIR"
```

To revoke permission when requested, use the confirmed project identity and read status again.

```sh
python3 -B "$CLI" --project "$PROJECT" followup disable \
  --project-id "$PROJECT_ID" --data-generation "$DATA_GENERATION"
python3 -B "$CLI" followup status --work-dir "$WORK_DIR"
```

`preview` reads the canonical paths, target identity and instructions state. It reports an unsafe file in `instructions_error`. A separate work directory requires a registered management project. `apply` takes either or both flags according to the user's confirmation. `--write-instructions` adds one managed section to the existing regular `AGENTS.md` and saves the directory binding. `--enable` grants permission for this user and data generation. For a separate work directory it works independently of the binding. When the work directory is the management project, `--enable` can bind it if the shared instructions are already present and valid.

`status` is read-only. `result.project` holds the effective project path, name and identity when the binding resolves. An explicit `--project` verifies that the binding resolves to that management project. `enabled` reports that identity's grant, and `can_write` also requires a valid exact-directory binding and ready instructions. Check `result.reason` for a missing or invalid binding, missing or invalid instructions, or disabled permission. Grant and binding data is shared across the installed clients in `~/.local/share/worklog/followup.sqlite3`. A different user's configuration starts disabled. `disable` revokes the confirmed identity's permission across its bound directories and preserves the files and bindings.

For `followup_setup_failed`, check `error.details.failed_step`, `reason`, and `steps` before retrying. The file and local configuration are written separately. The step values show whether the file was written, was already present, or still needs setup. Binding and authorization commit together when both are requested. A retry leaves a completed instruction file untouched. `init` keeps its usual success response and existing database, including when a setup error calls for a retry.

## Record automatically

```sh
python3 -B "$CLI" --project "$PROJECT" record --automatic --work-dir "$WORK_DIR" < request.json
```

Use `followup status` to obtain the bound `$PROJECT` and current permission. Use the exact chat work root as `$WORK_DIR`. Send the normal `record` JSON with `scope: "TASK"`, the task UUID, identity and context guards, and its current `run_id` when this session owns the run. Automatic writes require schema 4 or 5 and an open task (`TODO`, `IN_PROGRESS` or `PAUSED`). The allowed record kinds are `PROGRESS`, `TODO` and `BLOCKER`. The base state and run stay as they are.

| `client` | Native `session_id` environment variable |
| --- | --- |
| `codex` | `CODEX_THREAD_ID` |
| `opencode` | `OPENCODE_SESSION_ID` |
| `dsh` | `DSH_SESSION_ID` |

Send exactly the `client` and `session_id` from the single native value inherited by the CLI. An absent, ambiguous or mismatched source returns `invalid_followup_source`. `followup_not_authorized` includes `error.details.reason` when permission, binding or instructions prevent a write. Check status again after either error. The CLI rechecks permission for every attempt, including retries. An identical automatic request with current permission and the same operation ID returns its original receipt. A changed request or a manual operation with the same ID returns `operation_conflict`. After an authorized write, use `record-get` to read the saved source and Markdown.

## Requests and original records

A checkpoint request can be passed as a single JSON object on stdin. Use a quoted heredoc when preparing JSON in a shell. Substitute IDs and the number for the selected project's current values. Keep newlines in JSON string fields escaped as `\n`.

```sh
python3 -B "<skill directory>/scripts/worklog.py" --project "<project directory>" checkpoint <<'JSON'
{"operation_id":"<new UUID>","project_id":"<project ID>","data_generation":"<data generation>","task_id":"<task ID>","expected_revision":2,"run_id":"<active run ID>","summary":"普通样例通过","body_md":"# 进展\n\n已核对样例。\n","next_step":"核对零金额边界。"}
JSON
```

For `record`, send the common write fields, `scope` and `records`. With `scope: "TASK"`, include `task_id`, `expected_revision` and `expected_context_position` from the current context, plus `run_id` when there is an active run owned by this session. With `scope: "PROJECT"`, omit all task guard fields and optionally set `related_task_id` on individual records. An optional `client` and `session_id` must be supplied together.

Each item needs `kind`, `summary`, `body_md` and `details`, and may have `replaces_id` and `refs`. For a progress, provide `details.processed_scope` (string array) and `details.impacts` (array, empty when the work has no recorded impacts). An impact has `target_type` (`FILE` or `SCOPE`), `target`, `effect` and optional `note`. To close a TODO, QUESTION or BLOCKER, replace its current record with the same kind and scope. Supply `details.status: "RESOLVED"` or `"CANCELLED"`, `details.outcome_md` and evidence. A BLOCKER also needs the original `blocked_work` and `unblock_condition` in `details`. To cite an earlier item in the same request, use `{"type":"RECORD","batch_index":0}` for the first item. To cite a saved record use `{"type":"RECORD","target_record_id":"<...>"}`. File references use `{"type":"FILE","path":"project/relative/path"}` and optional `locator`, old entries use `{"type":"ENTRY","target_entry_id":"<...>"}`.

For files that should open from a panel, include the link in `body_md`. Pair a project-relative link such as `[Report](docs/report.md)` with `{"type":"FILE","path":"docs/report.md"}` in the same record's `refs`. A matching reference supplies the management project root as the base when the original text has no base-directory declaration. Use an absolute link target for a file outside the management project. The same rule applies to automatic records.

### Terminal task TODOs

`DONE` and `CANCELLED` tasks can receive progress records and explicit corrections to that history. Both states reject a task TODO with `details.status: "OPEN"`. For a `DONE` task, use `context --task` to find the original current TODO and read its original text with `record-get`. Set `replaces_id` to that TODO's record ID and include `refs` that support the outcome.

- For a verified resolution use `"details": {"status":"RESOLVED","outcome_md":"<verified result>"}`.
- For a disposition such as a transfer use `"details": {"status":"RESOLVED","outcome_kind":"DISPOSED","outcome_md":"<agreed disposition>"}`.

`record-get` can read both records after the update. The original's `details.status` preserves its historical state and `superseded_by` identifies the outcome record. The task's original `completion` and its evidence stay available. When a cancelled task is reopened, use `carry_forward_id` only on the items the user chooses to resume. When a finished task is reopened, its still-current open TODOs resume applying.

The CLI returns one UTF-8 JSON object. Read `error.code` when `ok` is false. `not_initialized`, `task_not_found`, `record_not_found` and `entry_not_found` mean that the requested data is unavailable at that path. Refresh state before acting on a conflict or a stale cursor. With `database_busy` or an uncertain receipt, keep the original command and request for a safe retry. If a command reports `upgrade_required`, use local `context --task` or `summaries` to review an older project. Upgrade through the backup and upgrade workflow with the project's authorization. For `task_state_conflict`, refresh the task. For `invalid_evidence`, `task_blocked` or `todo_disposition_required`, refresh the relevant task context and address the reported issue.
