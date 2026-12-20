---
name: worklog
description: Use workLog in Codex, OpenCode, DeepSeek Harness and Antigravity for project and task lookup, on-demand memory, work records, blockers, follow-up authorization and saved-result verification. Applies to 查询任务、继续任务、记录进展、待办、解除阻塞、新建任务 and workLog configuration.
---

# workLog

Use this Skill's bundled CLI from the actual chat working directory. Resolve the absolute directory containing the loaded SKILL.md. Every call includes `--chat`. Keep the host session environment inherited and unchanged.

```sh
python3 -B "<skill directory>/scripts/worklog.py" --chat followup_get </dev/null
```

Use the JSON envelope's `result`. For a requested version or update check, call `--chat release-version` or `--chat check-update` separately. Keep the installed version and protocol 2.0 distinct. For an installation, upgrade, or reinstall request, read [UPGRADE.md](references/UPGRADE.md) and the target delivery's instructions. Treat a panel request as preparation. Explain the target, full installed scope, impact and hosts to quit, then wait for explicit confirmation of the whole software upgrade. Project database migration and recovery require separate confirmation.

## Find earlier work on demand

When the user asks to continue earlier work or recover a prior decision, use `--chat memory_locate` with a focused `{"query":"<project name or keyword>"}` if the project is unclear. The global overview gives project-level location hints. Ask if several projects fit. When the selected project differs from the current binding, give the verified work directory and ask the user to reopen the chat there before reading its records. Keep the actual working directory throughout each chat.

In the bound project, use `--chat memory_context` with `{"topic":"<focused keyword>"}`, a `task` number or both. Read the original `project_records` and `task_records` before stating a current decision, reason, constraint or status. Treat the memory body as a navigation aid. A newer effective record takes precedence, and insufficient evidence calls for clarification. If a focused query misses the relevant source, try another keyword or use `--chat record_list` to find the current record. Use `--chat record_get` or `--chat entry_get` to retrieve a cited original. When memory is closed, missing or stale, the same original-record queries still work. Use the public CLI for these checks. Ordinary follow-up continues to use the focused reads below and does not load the full memory.

## Decide whether to save

- Answer discussion, advice, hypothetical work and unchanged updates in chat. When automatic follow-up is off, a report such as “联调已经通过” by itself stays in chat.
- A clear request to save a known outcome, task update, question or action uses `authorization: "explicit_request"`. It applies to this request only. An ordinary explicit save needs no second question, including when follow-up is off. A reliable current session ID and a valid local binding are required.
- Use `authorization: "automatic"` only if the project has enabled follow-up and a new concrete fact has one clear task and has not already been recorded. For a user who makes a definite decision while follow-up is enabled, pass `decision_basis: "explicit_decision"` with `authorization: "explicit_request"`. “倾向” or a question in discussion supplies no permission to save.
- Use `authorization: "confirmed"` after showing the full target, contents and effects and receiving clear agreement. Required for a new task, a definition change, cancellation, a synthesized or corrected decision, an important project constraint, binding changes, enabling follow-up or a requested duplicate save. Submit only agreed items whose dependencies are also agreed. Keep proposed content in this conversation until approved. If the content changes, show the changed part and confirm it.
- Explicitly closing automatic follow-up takes effect when the CLI confirms it. Neither recording once nor selecting a GUI project turns follow-up on.

## Read before writing

Read `followup_get`, then `task_get` with `{"task":"T008"}` or the UUID. It returns `read_token`, `task.revision`, `task.context_position`, task context and current blocker references. Use the actual underlying record ID from the result. Reuse the token from a fresh read in this same session. A token never grants authority. For uncertain attribution or creation, use `task_list` with `{"purpose":"attribution"}` and check the complete candidate set, not just a filtered browse page. Ask if the target is still unclear.

For a single or multi-task save, use `record_write` once for the authorized task batch. Use the current revision and context position for each task. Put related actions in the same task item. Explicit project facts require a separate `scope: "PROJECT"` request.

Example for “记录 T008 联调通过，解除原阻塞 B001，再给 T009 添加准备测试环境的待办” (fill in actual read token, revisions, positions and record ID):

```json
{
  "scope": "TASK",
  "read_token": "<read_token>",
  "authorization": "explicit_request",
  "tasks": [
    {
      "task": "T008",
      "expected_revision": 4,
      "expected_context_position": 17,
      "records": [
        {"ref":"p1","type":"PROGRESS","action":"add","content":"接口联调通过","details":{"processed_scope":["接口联调"],"impacts":[]}},
        {"type":"BLOCKER","action":"resolve","target":"B001","outcome":"联调通过，阻塞解除","evidence":["p1"]}
      ]
    },
    {
      "task": "T009",
      "expected_revision": 2,
      "expected_context_position": 12,
      "records": [{"type":"TODO","action":"add","content":"准备测试环境"}]
    }
  ]
}
```

Send the JSON on stdin to `python3 -B "<skill directory>/scripts/worklog.py" --chat record_write`. Read each item's status and report saved records, failures and unknown results separately. Retain its operation ID in the conversation. If the response is missing, call `operation_get` with the operation ID if known, or with available criteria such as task, time, record type and source session. Ask about an ambiguous result or report it as unknown. A missing receipt is insufficient to submit again. A confirmed rollback may be retried only when the same permission, request and facts still apply. Resolve a version conflict with fresh reads.

For task creation, lifecycle, definitions, reports and detailed field formats, read [the command reference](references/commands.md).
