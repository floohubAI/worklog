const assert = require("node:assert/strict");
const { withRealPanel } = require("./real_panel_harness.cjs");

const chromium = process.argv[2];
if (!chromium) throw new Error("Usage: node gui/shared/test_real_panel.cjs <Chromium executable>");

function latch() {
  const {promise, resolve, reject} = Promise.withResolvers();
  const timer = setTimeout(() => reject(new Error("Timed out waiting for a panel request or reply")), 30000);
  timer.unref();
  return {promise, resolve(value) { clearTimeout(timer); resolve(value); }};
}

async function waitForReplies(frame) {
  // A host IPC call passes through two processes and postMessage before the panel handles it.
  const handle = await frame.locator("body").elementHandle();
  const documentFrame = await handle.ownerFrame();
  await documentFrame.waitForFunction(() => pendingTools.size === 0);
}

const key = (project, task) => project.identity.project_id + "/" + task.task_id;
const row = (frame, project, task) => frame.locator('.task[data-key="' + key(project, task) + '"]');
async function priority(frame, project, task, value) {
  await row(frame, project, task).locator(".task-priority").click();
  await frame.locator('#status-menu button[data-priority="' + value + '"]').click();
}

withRealPanel(chromium, async h => {
  const [alpha, beta] = h.projects;
  const a = h.write(alpha, "task-create", {title: "Alpha T001"}).task;
  const b = h.write(beta, "task-create", {title: "Beta T001"}).task;
  const task = (project, number = "T001") => h.cli(project, ["task-get", number]).result;
  // The public CLI uses task_id; the rendered row uses the project UUID + task UUID.
  assert.equal(a.task_id, task(alpha).task_id);
  assert.notEqual(a.task_id, b.task_id);
  const start = h.write(alpha, "task-start", {task_id: a.task_id, expected_revision: a.revision}).task;
  const context = h.cli(alpha, ["context", "--task", "T001"]).result.task;
  h.write(alpha, "record", {scope: "TASK", task_id: a.task_id, expected_revision: start.revision,
    expected_context_position: context.context_position, records: [{kind: "PROGRESS", summary: "Real progress",
      body_md: "Source https://example.test/alpha", details: {processed_scope: ["alpha"], impacts: []}}]});
  h.write(alpha, "task-set-priority", {task_id: a.task_id, expected_revision: task(alpha).revision, priority: "p0"});
  const board = await h.open("dashboard");
  await board.frame.locator("#tab-board").click();
  await row(board.frame, alpha, a).waitFor();
  await row(board.frame, beta, b).waitFor();
  await board.frame.locator("#project-filter").selectOption(alpha.identity.project_id);
  await row(board.frame, alpha, a).locator(".task-toggle").click();
  await row(board.frame, alpha, a).locator(".history-section summary").first().click();
  await row(board.frame, alpha, a).locator(".history-entries").getByText("Real progress").first().waitFor();
  await row(board.frame, alpha, a).locator(".material-list").getByText("https://example.test/alpha", {exact:true}).first().waitFor();
  await board.frame.locator("#tab-workbench").click();
  await board.frame.locator(".attention-task").first().click();
  await board.frame.locator("#return-workbench").click();
  assert.equal(await board.frame.locator(".attention-task").first().evaluate(el => el === document.activeElement), true);
  await board.frame.locator("#tab-board").click();
  assert.equal(await board.frame.locator("#project-filter").inputValue(), alpha.identity.project_id);
  assert.equal(await row(board.frame, alpha, a).locator(".task-toggle").getAttribute("aria-expanded"), "true");

  // Keep a full second page so scroll and expansion restoration have observable values.
  const primedTasks = Array.from({length:40}, (_, n) =>
    h.write(alpha, "task-create", {title: "Pagination " + n}).task);
  const archived = h.write(alpha, "task-create", {title: "Archived release", tags: ["发布归档"]}).task;
  const archivedContext = h.cli(alpha, ["context", "--task", archived.task_id]).result.task;
  const evidence = h.write(alpha, "record", {scope: "TASK", task_id: archived.task_id,
    expected_revision: archived.revision, expected_context_position: archivedContext.context_position,
    records: [{kind: "PROGRESS", summary: "Archive evidence", body_md: "Test evidence",
      details: {processed_scope: ["archive"], impacts: []}}]});
  const done = h.write(alpha, "task-complete", {task_id: archived.task_id, expected_revision: task(alpha, archived.task_id).revision,
    completed_scope: "Archive", evidence: [{type: "RECORD", target_record_id: evidence.records[0].record_id}]}).task;
  h.write(alpha, "task-archive", {task_id: done.task_id, expected_revision: done.revision});
  await board.frame.locator("#refresh").click();
  await board.frame.locator("#next-page:enabled").waitFor();
  await board.frame.locator('#filters [data-status="TODO"]').click();
  await board.frame.locator('#priority-filters [data-priority="unset"]').first().click();
  const firstPage = await board.frame.locator("#tasks .task").evaluateAll(rows => rows.map(row => row.dataset.key));
  await board.frame.locator("#next-page").click();
  const secondPage = await board.frame.locator("#tasks .task").evaluateAll(rows => rows.map(row => row.dataset.key));
  assert.deepEqual([...firstPage, ...secondPage], primedTasks.map(task => key(alpha, task)));
  const expanded = board.frame.locator(".task-toggle").last();
  await expanded.click();
  const expandedKey = await expanded.evaluate(el => el.closest(".task").dataset.key);
  const offset = await board.frame.locator("#task-list-viewport").evaluate(el => (el.scrollTop = 48, el.scrollTop));
  assert.ok(offset > 0);
  await board.frame.locator("#tab-workbench").click();
  await board.frame.locator(".attention-task").first().click();
  await board.frame.locator("#return-workbench").click();
  await board.frame.locator("#tab-board").click();
  assert.equal(await board.frame.locator("#page-number").innerText(), "2");
  assert.equal(await board.frame.locator('#filters [aria-pressed="true"]').getAttribute("data-status"), "TODO");
  assert.equal(await board.frame.locator('#priority-filters [aria-pressed="true"]').getAttribute("data-priority"), "unset");
  assert.equal(await board.frame.locator('.task-toggle[aria-expanded="true"]').evaluate(el => el.closest(".task").dataset.key), expandedKey);
  assert.equal(await board.frame.locator("#task-list-viewport").evaluate(el => el.scrollTop), offset);
  await board.frame.locator("#tab-workbench").click();
  await board.frame.locator("#dashboard-project-rows tr").filter({hasText:"Alpha"}).locator('[data-category="done"]').click();
  await row(board.frame, alpha, archived).waitFor();
  assert.equal(task(alpha, archived.task_id).archived, true);
  const archivedTagTrigger = row(board.frame, alpha, archived).getByRole("button", {name:archived.number + " 编辑任务标签"});
  await archivedTagTrigger.click();
  const archivedTagMenu = board.frame.locator("#status-menu:popover-open");
  await archivedTagMenu.getByRole("button", {name:"筛选标签 #发布归档", exact:true}).waitFor();
  assert.ok(await archivedTagMenu.locator(".hash-remove").count() > 0);
  await archivedTagMenu.getByRole("button", {name:"筛选标签 #发布归档", exact:true}).click();
  await row(board.frame, alpha, archived).waitFor();
  assert.equal(await board.frame.locator("#page-task-count").textContent(), "1");
  await board.frame.locator("#hash-clear").click();

  const reportReceived = latch(), deliverReport = latch();
  h.intercept(async (request, dispatch) => {
    const result = await dispatch();
    if (request.name === "read_worklog_report_settings") {
      reportReceived.resolve();
      await deliverReport.promise;
    }
    return result;
  });
  await board.frame.locator("#tab-daily").click();
  await board.frame.locator("#open-daily-settings").click();
  await reportReceived.promise;
  await board.frame.locator("#back-from-daily-settings").click();
  deliverReport.resolve();
  await waitForReplies(board.frame);
  await board.frame.locator("#daily-report").waitFor();
  assert.equal(await board.frame.locator("#daily-settings").isVisible(), false);
  h.intercept();
  await board.frame.locator("#tab-weekly").click();
  await board.frame.locator("#open-weekly-settings").click();
  await board.frame.locator("#weekly-settings-form").waitFor();
  await board.frame.locator("#weekly-update-time").fill("21:34");
  await board.frame.locator("#save-weekly-settings").click();
  await board.frame.locator("#weekly-settings-receipt").waitFor();
  await board.frame.locator("#open-weekly-settings").click();
  await board.frame.locator("#weekly-settings-form").waitFor();
  assert.equal(await board.frame.locator("#weekly-update-time").inputValue(), "21:34");
  await board.frame.locator("#back-from-weekly-settings").click();
  // Deliver the earlier, real status read only after a newer manual check has completed.
  const olderUpdate = latch(), deliverUpdate = latch();
  let held = false;
  const updateChecks = [];
  h.intercept(async (request, dispatch) => {
    if (request.name === "run_worklog_update_check") updateChecks.push(request.arguments);
    const result = await dispatch();
    if (!held && request.name === "read_worklog_update_status") {
      held = true;
      olderUpdate.resolve();
      await deliverUpdate.promise;
    }
    return result;
  });
  await board.frame.locator("#refresh").click();
  await olderUpdate.promise;
  await board.frame.locator("#check-updates").click();
  assert.deepEqual(updateChecks, []);
  await board.frame.locator("#run-update-check").click();
  await board.frame.locator("#run-update-check:enabled").waitFor();
  assert.deepEqual(updateChecks, [{ trigger: "manual" }]);
  const feedback = await board.frame.locator("#update-feedback").innerText();
  assert.ok(feedback);
  deliverUpdate.resolve();
  await waitForReplies(board.frame);
  assert.equal(await board.frame.locator("#update-feedback").innerText(), feedback);
  h.intercept();
  await board.frame.locator("#return-from-updates").click();
  assert.equal(await board.frame.locator("#tab-weekly").getAttribute("aria-selected"), "true");
  assert.equal(await board.page.locator("iframe").getAttribute("sandbox"), "allow-scripts");
  assert.match(await board.frame.locator('meta[http-equiv="Content-Security-Policy"]').getAttribute("content"), /form-action 'none'/);
  console.log("PASS Dashboard: two SQLite projects, task UUIDs, history/materials, filters/page/scroll/focus restoration, archived drilldown, reports, late settings and update replies");

  const sidebar = await h.open("project", {viewport: {width: 340, height: 640}, locale: "en-US", theme: "dark"});
  await row(sidebar.frame, alpha, a).waitFor();
  assert.equal(await sidebar.frame.locator("html").getAttribute("lang"), "en");
  assert.equal(await sidebar.frame.locator("html").getAttribute("data-theme"), "dark");
  assert.equal(await sidebar.frame.locator("html").evaluate(el => el.scrollWidth <= innerWidth + 1), true);
  const accepted = latch(), execute = latch(), completed = latch();
  h.intercept(async (request, dispatch) => {
    if (request.name !== "mutate_worklog_task") return dispatch();
    accepted.resolve();
    await execute.promise;
    const result = await dispatch();
    completed.resolve(JSON.parse(result).structuredContent);
    return result;
  });
  await priority(sidebar.frame, alpha, a, "p1");
  await accepted.promise;
  await sidebar.page.evaluate(() => selectSession(1, false));
  const oldFrame = sidebar.page.frames().find(frame => frame.parentFrame());
  const stillAlpha = await oldFrame.evaluate(() => callTool("open_worklog_codex_panel", {}));
  assert.equal(stillAlpha.id, alpha.identity.project_id);
  execute.resolve();
  assert.equal((await completed.promise).state, "ready");
  await row(sidebar.frame, alpha, a).locator('.task-priority [data-priority="p1"]').waitFor();
  assert.equal(task(alpha).priority, "p1");
  assert.equal(task(beta).priority, null);
  assert.match(await sidebar.frame.locator("#project-name").innerText(), /Alpha/);

  const lock = await h.holdProjectLock(alpha);
  const rejected = latch();
  h.intercept(async (request, dispatch) => {
    const reply = await dispatch();
    if (request.name === "mutate_worklog_task") rejected.resolve(JSON.parse(reply).structuredContent);
    return reply;
  });
  try {
    await priority(sidebar.frame, alpha, a, "p0");
    await lock.entered();
    await sidebar.frame.locator("#sidebar-project").selectOption(beta.identity.project_id);
    await row(sidebar.frame, beta, b).waitFor();
    assert.match(await sidebar.frame.locator("#project-name").innerText(), /Beta/);
  } finally {
    await lock.release();
  }
  assert.equal((await rejected.promise).code, "stale_view");
  await waitForReplies(sidebar.frame);
  assert.equal(task(alpha).priority, "p1");
  assert.equal(task(beta).priority, null);
  assert.equal(await row(sidebar.frame, alpha, a).count(), 0);
  assert.match(await row(sidebar.frame, beta, b).innerText(), /Beta T001/);

  let lost = false;
  const writes = [], previous = task(beta).revision;
  h.intercept(async (request, dispatch) => {
    const result = await dispatch();
    if (request.name === "mutate_worklog_task") {
      writes.push(request.arguments.request);
      if (!lost) { lost = true; throw new Error("Simulated lost reply after commit"); }
    }
    return result;
  });
  await priority(sidebar.frame, beta, b, "p2");
  await sidebar.frame.locator("#refresh-status button").click();
  await row(sidebar.frame, beta, b).locator('.task-priority [data-priority="p2"]').waitFor();
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[1], writes[0]);
  assert.equal(task(beta).revision, previous + 1);
  assert.equal(task(alpha).priority, "p1");
  const closingLock = await h.holdProjectLock(beta);
  const waitingView = latch(), rejectedByClose = latch();
  h.intercept(async (request, dispatch) => {
    if (request.name !== "mutate_worklog_task") return dispatch();
    waitingView.resolve(request.arguments.taskViewId);
    const reply = await dispatch();
    rejectedByClose.resolve(JSON.parse(reply).structuredContent);
    return reply;
  });
  try {
    await priority(sidebar.frame, beta, b, "p3");
    const viewId = await waitingView.promise;
    await closingLock.entered();
    await sidebar.page.evaluate(() => closePanel());
    await h.waitRevoked(viewId);
  } finally {
    await closingLock.release();
  }
  assert.equal((await rejectedByClose.promise).code, "stale_view");
  assert.equal(task(beta).priority, "p2");
  assert.equal(task(alpha).priority, "p1");
  console.log("PASS Sidebar: chat switch keeps Alpha, selection and close revoke actual SQLite waits, old replies do not replace the new view, retry increments revision once");
}).catch(error => { console.error(error); process.exitCode = 1; });
