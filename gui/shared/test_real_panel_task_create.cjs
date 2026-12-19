const assert = require("node:assert/strict");
const { existsSync, renameSync } = require("node:fs");
const { join } = require("node:path");
const { withRealPanel } = require("./real_panel_harness.cjs");

const chromium = process.argv[2];
if (!chromium) throw new Error("Usage: node gui/shared/test_real_panel_task_create.cjs <Chromium executable>");

withRealPanel(chromium, async h => {
  const [alpha, beta] = h.projects;
  const board = await h.open("dashboard");
  const frame = board.frame;
  await frame.locator("#tab-board").click();
  const dialog = frame.locator("#task-dialog");
  const submit = dialog.locator("#dialog-submit");
  const title = dialog.locator('input[type="text"]');
  const projectPick = dialog.locator("select");
  const feedback = frame.locator("#refresh-status");
  const counts = (a = alpha) => [a, beta].map(project =>
    h.cli(project, ["summaries", "--type", "task"]).result.items.length);
  const open = () => frame.locator("#add-task").click();
  const writes = () => h.calls.filter(request => request.name === "mutate_worklog_task");
  await open();
  await title.fill("没有选项目");
  await submit.click();
  assert.match(await dialog.locator("#dialog-error").innerText(), /请选择所属项目/);
  await projectPick.selectOption(alpha.identity.project_id);
  await title.fill("   ");
  await submit.click();
  assert.match(await dialog.locator("#dialog-error").innerText(), /请填写任务标题/);
  assert.equal(writes().length, 0);
  await dialog.locator("#dialog-close").click();
  assert.deepEqual(counts(), [0, 0]);

  await frame.locator("#project-filter").selectOption(alpha.identity.project_id);
  await open();
  assert.equal(await projectPick.count(), 0);
  await title.fill("确认后丢失回复");
  let receipt;
  h.intercept(async (request, dispatch) => {
    const result = await dispatch();
    if (request.name === "mutate_worklog_task" && !request.arguments.mode) {
      receipt = JSON.parse(result).structuredContent;
      throw new Error("Simulated transport interruption after commit");
    }
    return result;
  });
  await submit.click();
  await dialog.getByRole("button", {name: "查证原结果"}).click();
  await feedback.getByText("已添加 T001。").waitFor();
  assert.equal(receipt.state, "ready");
  const [first, lookup] = writes().map(call => call.arguments);
  assert.equal(lookup.mode, "lookup");
  assert.deepEqual(lookup.request, first.request);
  assert.equal(lookup.taskViewId, first.taskViewId);
  assert.deepEqual(Object.keys(first.request).sort(), ["operation_id", "title"]);
  const saved = h.cli(alpha, ["context", "--task", receipt.task.id]).result;
  assert.equal(saved.task.status, "TODO");
  assert.equal(saved.goal, null);
  const createdRow = frame.locator('.task[data-key="' + alpha.identity.project_id + '/' + receipt.task.id + '"]');
  const createdToggle = createdRow.locator(".task-toggle");
  if (await createdToggle.getAttribute("aria-expanded") !== "true") await createdToggle.click();
  await createdRow.locator(".task-definition").getByText("尚未填写任务定义", {exact:true}).waitFor();
  assert.equal(await createdRow.locator(".sessions-section").isVisible(), false);
  assert.deepEqual(counts(), [1, 0]);
  h.intercept();

  await open();
  await title.fill("旧视图迁址样本");
  const moved = {...alpha, path: join(h.home, "AlphaMoved")};
  renameSync(alpha.path, moved.path);
  const identity = h.cli(moved, ["identity"]);
  assert.equal(identity.project_id, alpha.identity.project_id);
  assert.equal(identity.data_generation, alpha.identity.data_generation);
  h.cli(moved, ["projects", "move", "--from", alpha.path, "--project-id", alpha.identity.project_id]);
  await submit.click();
  await feedback.getByText(/项目或视图已变化/).waitFor();
  assert.equal(existsSync(alpha.path), false);
  assert.deepEqual(counts(moved), [1, 0]);
  await frame.locator("#refresh").click();
  await frame.locator("#refresh:enabled").waitFor();
  assert.deepEqual(counts(moved), [1, 0]);

  const reopened = (await h.open("dashboard")).frame;
  await reopened.locator("#tab-board").click();
  await reopened.locator("#project-filter").selectOption(alpha.identity.project_id);
  await reopened.locator("#add-task").click();
  await reopened.locator('#task-dialog input[type="text"]').fill("重新打开后正确创建");
  await reopened.locator("#dialog-submit").click();
  await reopened.locator("#refresh-status").getByText("已添加 T002。").waitFor();
  assert.deepEqual(counts(moved), [2, 0]);
  console.log("PASS: project selection and blank title, original read-only receipt, relocated view stays stale, reopened create");
}).catch(error => { console.error(error); process.exitCode = 1; });
