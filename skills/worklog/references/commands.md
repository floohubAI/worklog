# workLog chat commands

Use `python3 -B "<loaded Skill directory>/scripts/worklog.py" --chat [--project "<explicit path>"] <command>` from the actual chat directory. JSON goes on stdin or in `--request-json '{...}'`. For an empty request redirect stdin from `/dev/null`. Read `result` and verify the returned project, authorization and any receipt.

| Command | Request |
|---|---|
| `project_create` | `name`, explicit `--project` directory and `authorization: "explicit_request"`. Initializes and registers. |
| `project_list`, `project_get`, `followup_get` | Empty request. Report the available scope, identity and directory. |
| `memory_locate` | Optional `query` for a name, project ID or directory keyword. Returns the effective global overview and registration hints. `clarify` means confirm the target before reading. |
| `memory_context` | Optional `topic`, `task`, `project_id` and `limit` (1–50, applied separately to each record scope). `project_id` checks the current binding. Returns effective original records and available memory. |
| `entry_get` | `entry_id` of a historical entry in the current binding. |
| `project_registry` | `action: "add"/"move"/"remove"`, `authorization`, and an explicit directory. For move supply `previous_path` and `project_id`; for remove supply `project_id`. |
| `followup_configure` | `project_id`, `data_generation`, explicit management directory and `authorization: "confirmed"`. Show effects on the actual directory, AGENTS.md and permissions first. |
| `followup_set` | `enabled` boolean and `authorization`. Confirmation required to enable. |
| `task_list` | Empty for browse or filters `status`, `display_status`, `view`, `priority`, `tag`, `blocked`, `cursor`, `limit`. For attribution supply `purpose: "attribution"`. |
| `task_get` | `task` display number or UUID. Returns definition, context and current guards. |
| `task_create` | `title`, structured `goal` including `objective`, complete `snapshot_digest`, `read_token`, `authorization: "confirmed"`; optional `priority`, `tags`, `records`. |
| `task_define` | `task`, `expected_revision`, `expected_context_position`, `goal_record_id` (null for first definition), `goal_patch`, `definition_basis`, `read_token` and confirmation. Include related `decisions` in this request. |
| `task_status` | `task`, `expected_revision`, `read_token`, `authorization` and `action` from start, pause, resume, complete, cancel, reopen. Complete requires `completed_scope`, saved `evidence` and applicable `todo_dispositions`. Cancel needs `reason` and confirmed effect on open blockers and TODOs. Reopen needs `reason` and `evidence`. |
| `task_archive` | `task`, `expected_revision`, `read_token`, `authorization`, `archived` boolean. |
| `task_classify` | `task`, `expected_revision`, `read_token`, `authorization`, `action` set_priority, add_tags, remove_tags. Supply the `priority` or `tags`. |
| `record_write` | `scope`, `read_token`, `authorization` and either task items `tasks` or project `records`. See SKILL.md. Use `history: true` on the task item only for clearly requested historical additions. |
| `record_list`, `record_get` | List supports task, kind, scope, status, cursor, limit and `recorded_from` inclusive / `recorded_before` exclusive with timezone. These refer to when the record was saved. For the original supply `record_id`. |
| `work_overview` | Empty request for overview of the authorized project. |
| `report_get`, `report_configure` | Use `type: "daily"/"weekly"` and optional `period` for existing snapshots. Settings access requires global configuration permission. |
| `operation_get` | `operation_id`, or search by source, task, record type, time and request digest. Historical exact lookup uses `legacy_command` and `original_request`. |

Set `action` on a record to add, resolve, cancel, correct or carry_forward. Use `target` for the actual original record ID. New blockers need `blocked_work` and `unblock_condition` in details. Closing an item requires an outcome and actual evidence. Evidence is a prior local alias in the same task item or an explicit reference object, for example `{"type":"RECORD","target_record_id":"<id>"}`. A decision uses `decision_basis: "explicit_decision"` only when the user actually made that decision. Save supporting project facts as evidence. Keep the confirmation reply text out of the request.

For file evidence, include `files` with an array of relative project paths in `task_get`. Read the referenced file, then include its returned `file_versions[path]` as `file_version` in the `FILE` reference. Reread and recheck an item if the file changed. Set `repeat_confirmed: true` only after showing the existing result and obtaining the user's explicit confirmation to save it again.

## Memory outside chat

A user running the CLI outside a host chat can call `python3 -B "<loaded Skill directory>/scripts/worklog.py" --project "<management directory>" memory-context` with the same JSON on stdin. To read older and superseded material supplied as evidence, use the original `record-get` and `entry-get` commands. In a host chat, use the underscore commands with the actual directory binding.

The stored global overview allows 4,096 workLog storage tokens. Project memory and its overview share an 8,192-token limit. Across each stored text, a continuous ASCII letter or digit sequence uses one token per group of up to four characters. Every other Unicode code point uses one token, including whitespace and Markdown punctuation. This is a deterministic storage measure. The background model enforces its own separate input context limit.
