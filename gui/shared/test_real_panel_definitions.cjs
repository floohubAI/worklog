const assert = require("node:assert/strict");
const { withRealPanel } = require("./real_panel_harness.cjs");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");

const legacyBody = "# 合成任务定义\n\n## 自定义段落\n保留原始格式。\n";
const currentBody = "# 派生文字\n\n这里的旧目标不应覆盖结构化目标。\n";
const objective = "完成核心页面的无障碍评审";
const criterion = "交付可复核的检查结果";
const decisionBody = "采用键盘导航检查，因为鼠标操作不能覆盖焦点顺序。";
const brokenBody = "后续查证时应能恢复此异常定义原文。";

function seedDefinitionPanel(h, project) {
  const create = title => h.write(project, "task-create", {title}).task;
  const record = (task, records) => {
    const current = h.cli(project, ["context", "--task", task.task_id]).result.task;
    return h.write(project, "record", {
      scope: "TASK", task_id: task.task_id, expected_revision: current.revision,
      expected_context_position: current.context_position, records,
    }).records;
  };
  const confirmation = {type: "USER_CONFIRMATION", note: "合成的历史确认依据"};
  const noGoal = create("无任务定义");
  const definitionOnly = create("仅有任务定义");
  const [legacy] = record(definitionOnly, [{
    kind: "GOAL", summary: "检查核心页面", body_md: legacyBody,
    details: {completion_criteria: [criterion]}, refs: [confirmation],
  }]);
  const [current] = record(definitionOnly, [{
    kind: "GOAL", summary: objective, body_md: currentBody,
    replaces_id: legacy.record_id, refs: [{type: "RECORD", target_record_id: legacy.record_id}],
    details: {completion_criteria: [criterion]},
  }]);
  const legacyOnly = create("仍采用旧格式的任务");
  record(legacyOnly, [{
    kind: "GOAL", summary: "历史评审目标", body_md: legacyBody,
    details: {completion_criteria: [criterion]}, refs: [confirmation],
  }]);
  const archivedDraft = create("有定义和决定的归档任务");
  const [archivedGoal, archivedDecision, evidence] = record(archivedDraft, [
    {kind: "GOAL", summary: objective, body_md: currentBody, details: {completion_criteria: [criterion]}},
    {kind: "DECISION", summary: "采用键盘导航检查", body_md: decisionBody,
      details: {}, refs: [{type: "RECORD", batch_index: 0}, confirmation]},
    {kind: "PROGRESS", summary: "归档用证据", body_md: "已记录合成检查结果。",
      details: {processed_scope: ["核心页面"], impacts: []}},
  ]);
  const archivedCompleted = h.write(project, "task-complete", {
    task_id: archivedDraft.task_id, expected_revision: archivedDraft.revision,
    completed_scope: "核心页面", evidence: [{type: "RECORD", target_record_id: evidence.record_id}],
  }).task;
  const archived = h.write(project, "task-archive", {
    task_id: archivedCompleted.task_id, expected_revision: archivedCompleted.revision,
  }).task;
  const cancelledDraft = create("已取消的归档任务");
  record(cancelledDraft, [{kind: "GOAL", summary: "取消前目标", body_md: legacyBody, details: {}}]);
  const cancelled = h.write(project, "task-cancel", {
    task_id: cancelledDraft.task_id, expected_revision: cancelledDraft.revision, reason: "合成任务取消",
  }).task;
  const archivedCancelled = h.write(project, "task-archive", {
    task_id: cancelled.task_id, expected_revision: cancelled.revision,
  }).task;
  const broken = create("无法识别的任务定义");
  const [earlierGoal] = record(broken, [{
    kind: "GOAL", summary: "先前的可读定义", body_md: legacyBody, details: {completion_criteria: [criterion]},
  }]);
  const [brokenGoal, workFirst, workSecond] = record(broken, [
    {kind: "GOAL", summary: "异常代码", body_md: brokenBody, details: {}, replaces_id: earlierGoal.record_id},
    ...["较早进展", "较晚进展"].map(summary => ({kind: "PROGRESS", summary, body_md: summary,
      details: {processed_scope: ["合成记录"], impacts: []}})),
  ]);

  // Seed structured and unknown historical formats independently of candidate write validation.
  // Use an explicit empty list, an absent scope, and deliberately conflicting derived text.
  const details = {version: 1, objective, deliverables: [], completion_criteria: [criterion]};
  h.python(["-c", `
import json
import sqlite3
import sys

with sqlite3.connect(sys.argv[1]) as db:
    sample = json.load(sys.stdin)
    db.executemany("UPDATE context_records SET details_json = ? WHERE record_id = ?", sample["definitions"])
    db.executemany("UPDATE context_records SET client = ?, session_id = ? WHERE record_id = ?", sample["sources"])
    db.executemany("UPDATE context_records SET recorded_at = '2026-12-17T10:00:00+00:00' WHERE record_id = ?",
                   [(key,) for key in sample["sameTime"]])
`, join(project.path, ".worklog", "worklog.sqlite3")], {
    definitions: [
      [JSON.stringify(details), current.record_id],
      [JSON.stringify(details), archivedGoal.record_id],
      [JSON.stringify({...details, version: 999}), brokenGoal.record_id],
    ],
    sameTime: [legacy.record_id, current.record_id, earlierGoal.record_id, brokenGoal.record_id,
      workFirst.record_id, workSecond.record_id],
    sources: [
      ["codex", "fixture-codex-legacy", legacy.record_id],
      ["codex", "fixture-codex-current", current.record_id],
      ["opencode", "fixture-opencode-archived", archivedGoal.record_id],
      ["opencode", "fixture-opencode-archived", archivedDecision.record_id],
      ["codex", "fixture-codex-earlier-version", earlierGoal.record_id],
      ["opencode", "fixture-opencode-invalid-version", brokenGoal.record_id],
    ],
  });
  return {noGoal, definitionOnly, legacy, current, legacyOnly, archived, archivedGoal, archivedDecision,
    archivedCancelled, broken, brokenGoal, earlierGoal};
}

const chromium = process.argv[2];
if (!chromium) throw new Error("Usage: node gui/shared/test_real_panel_definitions.cjs <Chromium executable>");

withRealPanel(chromium, async h => {
  const [alpha, beta] = h.projects;
  const samples = seedDefinitionPanel(h, alpha);
  const read = record => h.cli(alpha, ["record-get", record.record_id]).result;
  const context = task => h.cli(alpha, ["context", "--task", task.task_id]).result;
  assert.equal(context(samples.noGoal).goal, null);
  assert.equal(context(samples.definitionOnly).goal.record_id, samples.current.record_id);
  assert.equal(read(samples.legacy).body_md, legacyBody);
  assert.equal(read(samples.legacy).superseded_by, samples.current.record_id);
  assert.equal(read(samples.current).details.objective, objective);
  assert.deepEqual(read(samples.current).details.deliverables, []);
  assert.deepEqual(read(samples.current).details.completion_criteria, [criterion]);
  assert.equal(Object.hasOwn(read(samples.current).details, "scope"), false);
  assert.equal(read(samples.current).body_md, currentBody);
  assert.equal(read(samples.archivedDecision).body_md, decisionBody);
  assert.equal(read(samples.archivedDecision).refs[0].target_record_id, samples.archivedGoal.record_id);
  assert.equal(read(samples.archivedDecision).client, "opencode");
  assert.equal(h.cli(alpha, ["task-get", samples.archived.task_id]).result.archived, true);
  const inspect = task => h.cli(alpha, ["inspect", "--task", task.task_id]).result;
  const raw = inspect(samples.definitionOnly);
  assert.deepEqual(raw.history.map(version => version.record_id), [samples.current.record_id, samples.legacy.record_id]);
  assert.equal(raw.history[0].recorded_at, raw.history[1].recorded_at);
  assert.equal(raw.history[0].body_md, currentBody);
  assert.equal(raw.definition.fields.objective, objective);
  assert.deepEqual(raw.definition_history[0].changes.deliverables, {before: null, after: []});
  assert.throws(() => inspect(samples.broken), error => {
    const failure = JSON.parse(error.stdout).error;
    return failure.code === "invalid_database" && failure.details.body_md === brokenBody;
  });
  const betaTask = h.write(beta, "task-create", {title: "Beta 单独任务"}).task;
  const databaseBytes = () => h.projects.map(project => readFileSync(join(project.path, ".worklog", "worklog.sqlite3")));
  const before = databaseBytes();

  const board = await h.open("dashboard");
  const sidebar = await h.open("project", {viewport: {width: 340, height: 640}});
  const row = (frame, sample, project = alpha) =>
    frame.locator('.task[data-key="' + project.identity.project_id + '/' + sample.task_id + '"]');
  const select = async (view, task, project = alpha) => {
    const current = row(view.frame, task, project);
    await current.locator(".task-toggle").click();
    return current;
  };
  await board.frame.locator("#tab-board").click();

  for (const view of [board, sidebar]) {
    const missing = await select(view, samples.noGoal);
    await missing.locator(".task-definition[open]").getByText("尚未填写任务定义", {exact:true}).waitFor();
    const current = await select(view, samples.definitionOnly);
    const definition = current.locator(".task-definition[open]");
    await definition.getByText(objective, {exact:true}).waitFor();
    await definition.getByText("明确无此项", {exact:true}).waitFor();
    await definition.getByText(criterion, {exact:true}).waitFor();
    await definition.getByText("fixture-codex-current").waitFor();
    assert.equal(await definition.getByText("工作范围", {exact:true}).count(), 0);
    assert.equal(await definition.locator("input, textarea, [contenteditable]").count(), 0);
    assert.equal(await definition.getByText(/派生文字/).count(), 0);
    assert.equal(await current.locator(".sessions-section").isVisible(), false);
    await definition.locator("summary").click();
    assert.equal(await current.locator(".task-definition[open]").count(), 0);
    const history = current.locator(".history-section");
    await history.locator(":scope > summary").click();
    const timeline = history.locator(".history-entries > li");
    assert.deepEqual(await timeline.locator(".history-caption").allTextContents(), [objective, "检查核心页面"]);
    await timeline.first().locator("summary").click();
    await timeline.first().locator(".original-text").waitFor();
    assert.equal(await timeline.first().locator(".original-text").textContent(), currentBody);
    await timeline.first().getByText("字段变化", {exact:true}).waitFor();
    await timeline.first().getByText("明确无此项", {exact:true}).waitFor();
    await timeline.first().getByRole("button", {name: /记录引用.*检查核心页面/}).click();
    await timeline.nth(1).locator(".original-text").waitFor();
    assert.equal(await timeline.nth(1).locator(".original-text").textContent(), legacyBody);
    await timeline.nth(1).getByText("合成的历史确认依据", {exact:true}).waitFor();

    const legacy = await select(view, samples.legacyOnly);
    await legacy.locator(".task-definition").getByText("旧格式任务定义", {exact:true}).waitFor();
    assert.equal(await legacy.locator(".task-definition .definition-original").textContent(), legacyBody);
    await legacy.locator(".task-definition").getByText(criterion, {exact:true}).waitFor();
    await legacy.locator(".task-definition").getByText("合成的历史确认依据", {exact:true}).waitFor();
    const broken = await select(view, samples.broken);
    await broken.locator(".task-definition").getByText("任务定义或相关决定的数据异常。", {exact:true}).waitFor();
    assert.equal(await broken.locator(".task-definition .definition-original").textContent(), brokenBody);
    assert.equal(await broken.getByText("尚未填写任务定义", {exact:true}).count(), 0);
    await broken.locator(".history-section > summary").click();
    assert.deepEqual(await broken.locator(".history-caption").allTextContents(),
      ["较晚进展", "较早进展", "异常代码", "先前的可读定义"]);
    for (const [name, source, body, id] of [
      ["先前的可读定义", "fixture-codex-earlier-version", legacyBody, samples.earlierGoal.record_id],
      ["异常代码", "fixture-opencode-invalid-version", brokenBody, samples.brokenGoal.record_id],
    ]) {
      const entry = broken.locator(".history-entry").filter({hasText: name});
      await entry.locator("summary").click();
      await entry.getByText(source).waitFor();
      await entry.locator(".original-text").waitFor();
      assert.equal(await entry.locator(".original-text").textContent(), body);
      assert.equal(await entry.getByText("字段变化", {exact:true}).count(), 0);
      const frame = await (await view.frame.locator("body").elementHandle()).ownerFrame();
      const result = await frame.evaluate(args => callTool("read_worklog_history", args), {
        taskId: samples.broken.task_id, source: "record", recordId: id,
        ...(view === board ? {projectId: alpha.identity.project_id} : {}),
      });
      assert.equal(result.body, body);
    }

    await view.frame.locator('#filters [data-status="DONE"]').click();
    const archived = await select(view, samples.archived);
    assert.match(await archived.locator(".task-title").textContent(), /已归档/);
    assert.match(await archived.locator(".task-status").getAttribute("aria-label"), /^T[0-9]+ 已完成/);
    await archived.locator(".task-definition").getByText("关键决定", {exact:true}).waitFor();
    await archived.locator(".definition-decisions").getByText("fixture-opencode-archived").waitFor();
    assert.equal(await archived.locator(".task-priority").isEnabled(), true);
    await archived.getByRole("button", {name:"查看决定原文 · 采用键盘导航检查"}).click();
    const decision = archived.locator(".history-entry").filter({hasText:"采用键盘导航检查"});
    await decision.locator(".original-text").waitFor();
    assert.equal(await decision.locator(".original-text").textContent(), decisionBody);
    await decision.getByText("合成的历史确认依据", {exact:true}).waitFor();

    await view.frame.locator('#filters [data-status="CANCELLED"]').click();
    const cancelled = await select(view, samples.archivedCancelled);
    assert.match(await cancelled.locator(".task-title").textContent(), /已归档/);
    assert.equal(await cancelled.locator(".task-status").getAttribute("aria-label"),
      samples.archivedCancelled.number + " 已取消，切换状态");
    await cancelled.locator(".task-definition").getByText("旧格式任务定义", {exact:true}).waitFor();
  }

  await board.frame.locator('#filters [data-status="all"]').click();
  let failed = false;
  h.intercept((request, dispatch) => {
    if (!failed && request.name === "read_worklog_task_sections" && request.arguments.taskId === samples.noGoal.task_id) {
      failed = true;
      return JSON.stringify({content:[], structuredContent:{state:"unavailable"}});
    }
    return dispatch();
  });
  const retried = await select(board, samples.noGoal);
  await retried.getByText("无法读取任务详情。", {exact:true}).waitFor();
  assert.equal(await retried.locator(".task-definition").isVisible(), false);
  await retried.locator(".details-retry").click();
  await retried.getByText("尚未填写任务定义", {exact:true}).waitFor();

  async function checkDelayedDetails(view, selectNext, assertOldResponseIgnored) {
    const held = Promise.withResolvers();
    const release = Promise.withResolvers();
    h.intercept(async (request, dispatch) => {
      const response = await dispatch();
      if (request.name === "read_worklog_task_sections" && request.arguments.taskId === samples.definitionOnly.task_id) {
        held.resolve();
        await release.promise;
      }
      return response;
    });
    const deadline = setTimeout(() => held.reject(new Error("The delayed task details request was not observed.")), 15000);
    deadline.unref();
    try {
      await select(view, samples.definitionOnly);
      await held.promise;
      const selected = await selectNext();
      await selected.getByText("尚未填写任务定义", {exact:true}).waitFor();
      release.resolve();
      const handle = await view.frame.locator("body").elementHandle();
      await (await handle.ownerFrame()).waitForFunction(() => pendingTools.size === 0);
      assert.equal(await selected.getByText(objective, {exact:true}).count(), 0);
      await assertOldResponseIgnored();
    } finally {
      clearTimeout(deadline);
      release.resolve();
    }
  }
  await checkDelayedDetails(board, async () => {
    await board.frame.locator("#project-filter").selectOption(beta.identity.project_id);
    return select(board, betaTask, beta);
  }, async () => assert.equal(await row(board.frame, samples.definitionOnly).count(), 0));
  await sidebar.frame.locator('#filters [data-status="all"]').click();
  await checkDelayedDetails(sidebar, () => select(sidebar, samples.noGoal),
    async () => assert.equal(await row(sidebar.frame, samples.definitionOnly).locator(".definition-content")
      .textContent(), ""));
  assert.deepEqual(databaseBytes(), before);
  console.log("PASS Dashboard and sidebar definitions, legacy and invalid formats, original history and references, terminal archives, retry and delayed response; both SQLite files unchanged");
}).catch(error => { console.error(error); process.exitCode = 1; });
