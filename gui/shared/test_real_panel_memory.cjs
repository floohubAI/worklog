const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { mkdirSync, readFileSync, renameSync, writeFileSync } = require("node:fs");
const { join } = require("node:path");
const { withRealPanel } = require("./real_panel_harness.cjs");

const chromium = process.argv[2];
if (!chromium) throw new Error("Usage: node gui/shared/test_real_panel_memory.cjs <Chromium executable>");

const seed = (h, alpha, beta) => h.python(["-c", `
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
import sqlite3
import sys
sys.path.insert(0, sys.argv[1])
from worklog_memory import memory_projects, prepare_project, publish_memory, read_project_memory

with sqlite3.connect(Path(sys.argv[3]) / ".worklog/worklog.sqlite3") as db:
    db.execute("UPDATE project SET name = 'Alpha'")
projects = {item["path"]: item for item in memory_projects()}
sources = []
with patch("worklog_memory_runtime.publication_guard", return_value=nullcontext()):
    for root, overview in zip(sys.argv[2:], ("Alpha verified themes", "Beta verified themes")):
        project = projects[str(Path(root).resolve())]
        publish_memory(prepare_project(project), {"memory": overview, "overview": overview}, run="fixture")
        sources.append(read_project_memory(project)["source"])
    publish_memory({"scope": "global", "mode": "global", "sources": sources, "compared": {},
                    "base_version": None}, {"memory": "## Recent projects" + chr(10) + "Verified cross-project overview",
                                             "sources": [source["project_id"] for source in sources]}, run="fixture")
`, h.scripts, alpha.path, beta.path]);

function heldRead(h, tool) {
  let capture;
  let release;
  let armed = true;
  const captured = new Promise(resolve => { capture = resolve; });
  const hold = new Promise(resolve => { release = resolve; });
  h.intercept(async (request, dispatch) => {
    if (request.name !== tool || !armed) return dispatch();
    armed = false;
    const previous = await dispatch();
    capture();
    await hold;
    return previous;
  });
  return {captured, release};
}

const status = frame => frame.locator("#memory-overview-status");
const body = frame => frame.locator("#memory-overview-body");
const overview = frame => frame.locator("#memory-overview");
const waitText = (element, value, options) => element.getByText(value, {exact: true}).waitFor(options);
const sha = path => createHash("sha256").update(readFileSync(path)).digest("hex");

async function assertMemoryIcon(button, label, symbol) {
  await button.waitFor();
  assert.equal((await button.textContent()).trim(), "");
  assert.equal(await button.getAttribute("aria-label"), label);
  assert.equal(await button.getAttribute("title"), label);
  assert.equal(await button.locator('svg[aria-hidden="true"] use').getAttribute("href"), "#icon-" + symbol);
}

withRealPanel(chromium, async h => {
  const [alpha, beta] = h.projects;
  for (const project of h.projects) h.write(project, "task-create", {title: "Bound project sample"});
  const {frame: board} = await h.open("dashboard");
  const globalTrigger = board.locator("#dashboard-progress-header #open-global-overview");
  await assertMemoryIcon(globalTrigger, "全局概览", "memory-overview");
  await assertMemoryIcon(board.locator("#open-memory-settings"), "记忆设置", "memory-settings");
  assert.equal(await globalTrigger.getAttribute("aria-expanded"), "false");
  assert.equal(await overview(board).isVisible(), false);
  await globalTrigger.click();
  assert.equal(await globalTrigger.getAttribute("aria-expanded"), "true");
  await board.locator("#dashboard-progress-header + #memory-overview").waitFor();
  await overview(board).getByText("尚未启用记忆整理后台").waitFor();
  await assertMemoryIcon(board.locator("#memory-overview-settings"), "记忆设置", "memory-settings");
  await globalTrigger.click();
  assert.equal(await overview(board).isVisible(), false);

  seed(h, alpha, beta);
  const databases = h.projects.map(project => join(project.path, ".worklog/worklog.sqlite3"));
  const before = databases.map(sha);
  await board.locator("#refresh").click();
  await board.locator("#refresh:enabled").waitFor();
  const {page: sidebarPage, frame: side} = await h.open("project");
  const alphaRow = board.locator("#dashboard-project-rows tr").filter({
    has: board.locator(".project-overview-action"), hasText: alpha.path,
  });
  await assertMemoryIcon(alphaRow.locator(".project-overview-action"), "项目概览", "memory-overview");
  const sideTrigger = side.locator("#project-name + #open-project-overview");
  await assertMemoryIcon(sideTrigger, "项目概览", "memory-overview");
  await assertMemoryIcon(side.locator("#open-memory-settings"), "记忆设置", "memory-settings");
  assert.equal(await overview(side).isVisible(), false);
  const globalRead = heldRead(h, "read_worklog_global_overview");
  await globalTrigger.click();
  await globalRead.captured;
  await alphaRow.getByRole("button", {name: "项目概览", exact: true}).click();
  globalRead.release();
  h.intercept(null);
  await waitText(overview(board), "Alpha verified themes");
  await overview(board).getByText("首次整理 · 根据任务标题归纳").waitFor();
  assert.equal(await globalTrigger.getAttribute("aria-expanded"), "false");
  assert.equal(await alphaRow.evaluate(row => row.nextElementSibling.firstElementChild.colSpan), 4);
  assert.equal(await alphaRow.evaluate(row => row.nextElementSibling.querySelector("#memory-overview")?.id), "memory-overview");
  await board.locator("#refresh").click();
  await board.locator("#refresh:enabled").waitFor();
  assert.equal(await alphaRow.locator(".project-overview-action").getAttribute("aria-expanded"), "true");
  await waitText(overview(board), "Alpha verified themes");
  await board.locator("#tab-board").click();
  await overview(board).waitFor({state: "hidden"});
  await board.locator("#tab-workbench").click();
  assert.equal(await alphaRow.locator(".project-overview-action").getAttribute("aria-expanded"), "false");
  await sideTrigger.click();
  await side.locator("#memory-overview:not([hidden]) + #tasks-view").waitFor();
  await waitText(overview(side), "Alpha verified themes");
  await sidebarPage.keyboard.press("Escape");
  assert.equal(await overview(side).isVisible(), false);
  assert.ok(await sideTrigger.evaluate(node => node === node.ownerDocument.activeElement));

  const switched = heldRead(h, "read_worklog_project_overview");
  await side.locator("#open-project-overview").click();
  await switched.captured;
  await side.locator("#memory-overview-close").click();
  await side.locator("#sidebar-project").selectOption(beta.identity.project_id);
  await side.locator("#sidebar-project:enabled").waitFor();
  assert.ok((await side.locator("#project-name").textContent()).includes(beta.path));
  await side.locator("#open-project-overview").click();
  await waitText(overview(side), "Beta verified themes");
  switched.release();
  await sidebarPage.waitForTimeout(100);
  assert.equal(await body(side).textContent(), "Beta verified themes");
  await side.locator("#memory-overview-close").click();

  for (const [fields, expected] of [
    [{backendStatus: "running", backendReason: null, failed: false}, "后台正在整理"],
    [{backendStatus: "ready", backendReason: null, failed: true}, "上次整理失败"],
    [{backendStatus: "unavailable", backendReason: "请在原 Codex CLI 中重新登录。",
      failed: true, failureCode: "memory_auth_failed"},
      "上次整理失败 · 请重新登录所选 Agent。"],
  ]) {
    h.intercept(async (request, dispatch) => {
      const response = JSON.parse(await dispatch());
      if (request.name === "read_worklog_project_overview") {
        Object.assign(response.structuredContent, fields);
      }
      return JSON.stringify(response);
    });
    await side.locator("#open-project-overview").click();
    await waitText(overview(side), expected);
    assert.match(await status(side).textContent(), /^当前显示上次有效概览/);
    assert.equal(await body(side).textContent(), "Beta verified themes");
    assert.ok(await side.locator("#memory-overview-time").isVisible());
    await side.locator("#memory-overview-close").click();
  }
  h.intercept(async (request, dispatch) => {
    const response = JSON.parse(await dispatch());
    if (request.name === "read_worklog_project_overview") {
      Object.assign(response.structuredContent, {memoryStatus: "recovering", failed: true,
        backendStatus: "running", backendReason: null, overview: null, updatedAt: null});
    }
    return JSON.stringify(response);
  });
  await side.locator("#open-project-overview").click();
  await waitText(overview(side), "后台正在整理");
  assert.equal(await status(side).textContent(), "概览待恢复");
  assert.equal(await body(side).isVisible(), false);
  await side.locator("#memory-overview-close").click();
  h.intercept(null);

  await side.locator("#open-project-overview").click();
  await waitText(overview(side), "Beta verified themes");
  const betaDatabase = databases[1];
  const unavailableDatabase = betaDatabase + ".fixture-held";
  renameSync(betaDatabase, unavailableDatabase);
  try {
    await body(side).waitFor({state: "hidden", timeout: 6000});
    assert.equal(await body(side).textContent(), "");
    await board.locator("#open-memory-settings").click();
    const settingsReadiness = board.locator("#memory-settings-readiness");
    await waitText(settingsReadiness, "1 个项目就绪，1 个项目跳过。");
    await waitText(settingsReadiness, "Beta");
    await board.locator("#memory-settings-cancel").click();
    await board.locator("#check-updates").click();
    await waitText(board.locator("#update-memory-readiness"), "1 个项目就绪，1 个项目跳过。");
    await board.locator("#return-from-updates").click();
  } finally {
    renameSync(unavailableDatabase, betaDatabase);
  }
  await side.locator("#memory-overview-close").click();

  const {page: otherPage, frame: other} = await h.open("dashboard");
  const {page: stalePage, frame: staleSettings} = await h.open("dashboard");
  let failOnce = true;
  h.intercept(async (request, dispatch) => {
    if (request.name === "read_worklog_memory_settings" && failOnce) {
      failOnce = false;
      return JSON.stringify({structuredContent: {state: "unavailable", message: "隔离测试：读取失败"}});
    }
    return dispatch();
  });
  await staleSettings.locator("#open-memory-settings").click();
  await waitText(staleSettings.locator("#memory-settings"), "记忆设置读取失败。");
  assert.equal(await staleSettings.locator("#memory-settings-error").textContent(), "隔离测试：读取失败");
  assert.equal(await staleSettings.locator("#memory-settings-save").isVisible(), false);
  await staleSettings.locator("#memory-settings-retry").click();
  await staleSettings.locator("#memory-interval").waitFor();
  assert.equal(await staleSettings.locator("#memory-settings-retry").isVisible(), false);
  h.intercept(null);
  assert.equal(await staleSettings.locator("#memory-enabled").isChecked(), true);
  for (const frame of [board, other]) {
    await frame.locator("#open-global-overview").click();
    await waitText(overview(frame), "Verified cross-project overview");
    await body(frame).getByRole("heading", {name: "Recent projects"}).waitFor();
  }
  await board.locator("#memory-overview-settings").click();
  await board.locator("#memory-interval").waitFor();
  await board.locator("#memory-interval").fill("8");
  await board.locator("#memory-settings-cancel").click();
  await board.locator("#memory-overview-settings").click();
  await board.locator("#memory-interval").waitFor();
  assert.equal(await board.locator("#memory-interval").inputValue(), "4");
  assert.equal(await other.locator("#memory-overview").evaluate(node => node.ownerDocument.hidden), false);
  const delayed = heldRead(h, "read_worklog_global_overview");
  await delayed.captured;
  await board.locator("#memory-enabled").uncheck();
  await board.locator("#memory-settings-save").click();
  await board.locator("#memory-settings").waitFor({state: "hidden"}).catch(async error => {
    console.error(await board.locator("#memory-settings-error").textContent(), h.calls.slice(-8));
    throw error;
  });
  const local = Date.now();
  assert.equal(await board.locator("#memory-overview-receipt").textContent(), "记忆设置已保存。");
  assert.equal(await status(board).textContent(), "记忆已关闭");
  assert.equal(await body(board).textContent(), "");
  await waitText(overview(other), "记忆已关闭", {timeout: 6000});
  assert.ok(Date.now() - local <= 6000);
  delayed.release();
  await otherPage.waitForTimeout(100);
  assert.equal(await body(other).textContent(), "");
  await other.locator("#memory-overview-close").click();
  await other.locator("#open-global-overview").click();
  await waitText(overview(other), "记忆已关闭");
  assert.equal(await body(other).textContent(), "");
  assert.deepEqual(databases.map(sha), before);
  await staleSettings.locator("#memory-interval").fill("8");
  await staleSettings.locator("#memory-settings-save").click();
  await staleSettings.locator("#memory-settings").waitFor({state: "hidden"});
  await staleSettings.locator("#open-memory-settings").click();
  await staleSettings.locator("#memory-interval").waitFor();
  assert.equal(await staleSettings.locator("#memory-enabled").isChecked(), false);
  assert.equal(await staleSettings.locator("#memory-interval").inputValue(), "8");
  assert.equal(h.calls.filter(call => call.name === "save_worklog_memory_settings").length, 2);
  await staleSettings.locator("#memory-confirm").check();
  await staleSettings.locator("#memory-settings-save").click();
  await staleSettings.locator("#memory-settings").waitFor({state: "hidden"});
  await staleSettings.locator("#open-memory-settings").click();
  await staleSettings.locator("#memory-interval").waitFor();
  assert.equal(await staleSettings.locator("#memory-confirmation").isVisible(), false);
  assert.equal(await staleSettings.locator("#memory-enabled").isChecked(), false);
  assert.equal(h.calls.filter(call => call.name === "save_worklog_memory_settings").length, 3);
  const profile = join(h.home, ".codex");
  mkdirSync(profile, {recursive: true});
  writeFileSync(join(profile, "config.toml"), 'model = "fixture-model"\nmodel_reasoning_effort = "low"\n');
  writeFileSync(join(profile, "models_cache.json"), JSON.stringify({ models: [
    {slug: "fixture-model", supported_reasoning_levels: [{effort: "low"}, {effort: "high"}]},
    {slug: "other-model", supported_reasoning_levels: [{effort: "high"}]},
  ]}));
  await staleSettings.locator("#memory-settings-cancel").click();
  await staleSettings.locator("#open-memory-settings").click();
  const model = staleSettings.locator("#memory-model");
  const reasoning = staleSettings.locator("#memory-reasoning");
  const testButton = staleSettings.locator("#memory-test");
  const testStatus = staleSettings.locator("#memory-test-status");
  const tool = "test_worklog_memory_backend";
  const memoryCLI = (command, input) => JSON.parse(h.python([join(h.scripts, "worklog.py"), command], input));
  const runtimePath = join(h.home, ".local/share/worklog/memory-runtime.json");
  const beforeProbe = sha(runtimePath);
  await staleSettings.locator("#memory-model:enabled").waitFor();
  assert.equal(await model.inputValue(), "");
  assert.match(await model.locator('option[value=""]').textContent(), /fixture-model/);
  await model.selectOption("fixture-model");
  await reasoning.selectOption("high");

  let received;
  let release;
  const waiting = new Promise(resolve => { received = resolve; });
  const held = new Promise(resolve => { release = resolve; });
  h.intercept(async (request, dispatch) => {
    if (request.name !== tool) return dispatch();
    received(request.arguments);
    await held;
    return JSON.stringify({structuredContent: {state: "ready", diagnosis: {status: "passed"}}});
  });
  await testButton.click();
  assert.deepEqual(await waiting, {selection: {backend: "codex", model: "fixture-model", reasoning: "high"}});
  await waitText(testStatus, "正在测试当前选择…");
  await model.selectOption("other-model");
  release();
  await stalePage.waitForTimeout(100);
  assert.equal(await testStatus.isVisible(), false);
  assert.equal(await reasoning.inputValue(), "");
  assert.equal(memoryCLI("memory-settings").result.model, null);

  h.intercept(async (request, dispatch) => {
    if (request.name !== tool) return dispatch();
    return JSON.stringify({structuredContent: {state: "unavailable", message: "隔离测试：模型调用失败"}});
  });
  await testButton.click();
  await waitText(testStatus, "隔离测试：模型调用失败");
  h.intercept(async (request, dispatch) => {
    if (request.name !== tool) return dispatch();
    return JSON.stringify({structuredContent: {state: "ready", diagnosis: {status: "passed"}}});
  });
  await testButton.click();
  await waitText(testStatus, "合成草稿已通过校验。");
  h.intercept(null);
  assert.equal(memoryCLI("memory-settings").result.model, null);
  assert.equal(sha(runtimePath), beforeProbe);

  let capturedClose;
  let releaseClose;
  const closeStarted = new Promise(resolve => { capturedClose = resolve; });
  const closeWait = new Promise(resolve => { releaseClose = resolve; });
  h.intercept(async (request, dispatch) => {
    if (request.name !== tool) return dispatch();
    capturedClose();
    await closeWait;
    return JSON.stringify({structuredContent: {state: "ready", diagnosis: {status: "passed"}}});
  });
  await testButton.click();
  await closeStarted;
  await staleSettings.locator("#memory-settings-cancel").click();
  await staleSettings.locator("#open-memory-settings").click();
  await staleSettings.locator("#memory-model:enabled").waitFor();
  releaseClose();
  h.intercept(null);
  await stalePage.waitForTimeout(100);
  assert.equal(await testStatus.isVisible(), false);
  assert.equal(await model.inputValue(), "");

  await model.selectOption("other-model");
  await reasoning.selectOption("high");
  await staleSettings.locator("#memory-settings-save").click();
  await staleSettings.locator("#memory-settings").waitFor({state: "hidden"});
  const saved = memoryCLI("memory-settings").result;
  assert.equal(saved.model, "other-model");
  assert.equal(saved.reasoning, "high");
  memoryCLI("memory-configure", {model: null, reasoning: null});
  await staleSettings.locator("#open-memory-settings").click();
  await staleSettings.locator("#memory-model:enabled").waitFor();
  assert.equal(await model.inputValue(), "");
  assert.equal(await reasoning.inputValue(), "");
  assert.deepEqual(databases.map(sha), before);

  console.log("PASS AT-15: real panel settings, CLI cross-read, test responses, stale selection, and preserved project data");
}).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
