// 在临时 Chromium 用户目录中验证 HTML 分页。面板宿主和任务数据使用合成样本。
import { strict as assert } from "node:assert";
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const [chromium, panelPath, screenshotDir] = process.argv.slice(2);
if (!chromium) {
  throw new Error("Usage: node gui/codex/test_pagination.mjs <Chromium> [panel.html] [existing screenshot directory]");
}

const task = (project, number, status) => ({
  id: project + number, number: "T" + String(number).padStart(3, "0"),
  title: project + " task " + number, status, lifecycle: status, revision: 1,
  updatedAt: "2026-11-25T05:00:00Z",
  priority: ["p0","p1","p2","p3",null][(number - 1) % 5],
});
const series = (id, first, count, status) => Array.from({ length: count }, (_, i) => task(id, first + i, status));
const project = (id, projectName, tasks) => ({
  state: "ready", id, projectName, tasks, writable: true, path: "/fixtures/" + id,
  generation: "generation-" + id, materialActions: true,
});
const projectA = project("A", "甲项目", [
  task("A", 26, "TODO"), ...series("A", 1, 25, "IN_PROGRESS"),
  ...series("A", 43, 3, "DONE"), ...series("A", 27, 16, "TODO"),
]);
const projectB = project("B", "乙项目", [
  ...series("B", 1, 12, "IN_PROGRESS"), ...series("B", 13, 9, "TODO"), ...series("B", 22, 2, "DONE"),
]);
const unreadable = { state: "error", path: "/fixtures/missing", projectName: "不可读项目", message: "合成读取失败" };
projectA.archivedCompleted = [{...task("A", 56, "DONE"), archived: true}];
const fixture = [projectA, unreadable, projectB];
const weeklyCounts = (count) => ({created: {p0: count, p1: 0}, advanced: {p1: count}, completed: {unset: count}, records: count});
const weekBounds = Array.from({length: 6}, (_, i) => ({
  start: new Date(Date.UTC(2026, 9, 17 + i * 7, 1)).toISOString(),
  end: new Date(Date.UTC(2026, 9, 24 + i * 7, 1)).toISOString(),
  timezone: "UTC",
}));
const weeks = weekBounds.map((period, index) => ({
  ...period, snapshot: index === 1 || index === 3 ? null : {
    ...period,
    totals: weeklyCounts(index),
    projects: [
      {id: "A", name: "甲项目", ...weeklyCounts(index)},
      ...(index === 5 ? [] : [{id: "B", name: "乙项目", ...weeklyCounts(0)}]),
    ],
    missingProjects: index === 5 ? [{id: "B", name: "乙项目"}] : [],
  },
}));
const weekly = {latest: weeks[5].snapshot, weeks};
const dailyCounts = count => ({
  created: {p0: count, p1: count, p2: 0, p3: count, unset: 0},
  advanced: {p2: count}, completed: {unset: count * 2}, records: count * 3,
});
const days = Array.from({length: 7}, (_, index) => {
  const date = new Date(Date.UTC(2026, 10, 26 + index)).toISOString().slice(0, 10);
  const timezone = index === 6 ? "America/Los_Angeles" : "Asia/Singapore";
  const midnight = day => new Date(Date.UTC(2026, 10, 26 + day, index === 6 ? 8 : -8)).toISOString();
  const period = {date, start: midnight(index), end: midnight(index + 1), timezone};
  const count = index === 0 ? 0 : index + 1;
  const snapshot = {
    ...period, savedAt: period.end,
    totals: dailyCounts(count),
    projects: [
      {id: "A", name: "甲项目", ...dailyCounts(count)},
      ...(index === 6 ? [] : [{id: "B", name: "乙项目", ...dailyCounts(0)}]),
    ],
    missingProjects: index === 6 ? [{id: "B", name: "乙项目"}] : [],
  };
  return {...period, snapshot: index === 1 || index === 4 ? null : snapshot};
});
const daily = {latest: days[6].snapshot, days};
const reportSettings = {
  weeklySnapshot: {enabled: true, weekday: 6, hour: 1, minute: 0, timezone: "system"},
  dailySnapshot: {hour: 0, minute: 0, timezone: "system"},
};

const materialFixture = prefix => {
  const recordId = "same-origin-id";
  const path = `/合成 ${prefix}/报告 ${prefix}.pdf`;
  const fileUrl = `file:///合成%20${prefix}/副本%20${prefix}.pdf`;
  const web = `https://example.test/${prefix}?a=1#原值`;
  const relative = "../报告/说明.md";
  const base = `/合成 ${prefix}`;
  const excluded = `/临时 ${prefix}/草稿  版.pdf`;
  const body = `🧪 原文 \`${path}\`\n[参考网页](${web})\n${fileUrl}\n${"合成原文\n".repeat(25)}基准目录：${base}\n[相对说明](${relative})\n临时草稿：\`${excluded}\`\n<img src=x>`;
  const handoff = "交接原文\n" + path;
  const nextStep = "交接时的下一步\n" + relative;
  const record = (source, kind, summary) => ({id: recordId, source, kind, summary: `${prefix} ${summary}`, at: "2026-11-24T05:00:00Z"});
  const history = [record("record", "PROGRESS", "进展"), record("entry", "HANDOFF", "交接")];
  const ref = (text, raw, address, label, kind, baseDirectory = null, excluded = false) => {
    const start = Array.from(text.slice(0, text.indexOf(raw))).length;
    return {field: "body", start, end: start + Array.from(raw).length, address, label, kind, baseDirectory, excluded};
  };
  const entryRef = ref(handoff, path, path, `报告 ${prefix}.pdf`, "absolute-path");
  const nextRef = { ...ref(nextStep, relative, relative, "说明.md", "relative-path", base), field: "nextStep" };
  const recordRefs = [
    ref(body, `\`${path}\``, path, entryRef.label, "absolute-path"),
    ref(body, `[参考网页](${web})`, web, "参考网页", "web"),
    ref(body, fileUrl, fileUrl, `副本 ${prefix}.pdf`, "file-url"),
    ref(body, `[相对说明](${relative})`, relative, "说明.md", "relative-path", base),
    ref(body, `\`${excluded}\``, excluded, "草稿  版.pdf", "absolute-path", null, true),
  ];
  const origin = (source, {field, start, end}) => ({source, recordId, field, start, end});
  const materials = recordRefs.filter(ref => !ref.excluded).map(({address, label, kind, baseDirectory, ...position}, index) => ({
    address, label, kind, baseDirectory,
    sources: [origin("record", position), ...(index === 0 ? [origin("entry", entryRef)] : [])],
  }));
  return {history, materials, handoff: {id: recordId, summary: `${prefix} 交接`, at: history[1].at}, originals: {
    ["record/" + recordId]: {state: "ready", body, materials: recordRefs},
    ["entry/" + recordId]: {state: "ready", body: handoff, nextStep, materials: [entryRef, nextRef]},
  }};
};
const materialFixtures = {A1: materialFixture("A"), B1: materialFixture("B"), A56: materialFixture("A"), A2: {
  history: [{id: "old", source: "entry", kind: "PROGRESS", summary: "旧宿主历史"}],
  originals: {"entry/old": {state: "ready", body: "旧宿主返回 `原始路径` <strong>纯文本</strong>"}},
}};
const updateFixture = [
  {component: "codex", installed_version: "gui-codex-v0.1.0", target_version: "gui-codex-v0.2.0",
    status: "update_available", last_success_at: "2026-12-01T12:00:00Z", last_success_status: "update_available",
    next_auto_check_at: "2000-01-01T00:00:00Z"},
  {component: "dsh", installed_version: "1.0.0", status: "locked",
    message: "当前安装固定在指定版本或 Git 引用。", last_success_at: "2026-11-30T06:00:00Z", last_success_status: "locked"},
  {component: "opencode", installed_version: "<strong>0.2.1</strong>", status: "manual"},
  {component: "cli", installed_version: "v0.6.0", status: "pending"},
];

const builder = fileURLToPath(new URL("../shared/build_panel.py", import.meta.url));
const source = panelPath ? readFileSync(panelPath, "utf8") : execFileSync("python3", ["-B", builder], {encoding: "utf8"});
const directory = mkdtempSync(join(tmpdir(), "worklog-pagination-"));
writeFileSync(join(directory, "project.html"), source);
writeFileSync(join(directory, "dashboard.html"), source.replace('data-surface="project"', 'data-surface="dashboard"'));
writeFileSync(join(directory, "host.html"), [
  '<!doctype html><meta charset="utf-8"><style>body{margin:0}iframe{display:block;width:100vw;height:100vh;border:0}</style>',
  '<iframe id="frame"></iframe><script>',
  'const dashboard = location.search.includes("dashboard");',
  'const language = new URLSearchParams(location.search);',
  'const hostContext = {theme: dashboard ? "light" : "dark", locale: language.get("host") ?? (language.has("system") ? undefined : "zh-CN"), systemLocale: language.get("system")};',
  'const projects = ' + JSON.stringify(fixture) + ';',
  'const weekly = ' + JSON.stringify(weekly) + ';',
  'const daily = ' + JSON.stringify(daily) + ';',
  'const reportSettings = ' + JSON.stringify(reportSettings) + ';',
  'const reportCalls = [];',
  'const reportSettingsViewId = language.has("reportWithoutViewId") ? undefined : "fixture-dashboard-view";',
  'if (language.has("noDailySnapshots")) { daily.latest = null; daily.days.forEach(day => day.snapshot = null); }',
  'let reportReadFailure, reportReadHold, resumeReportRead, reportSaveFailure, reportSaveHold, resumeReportSave;',
  'const materialFixtures = ' + JSON.stringify(materialFixtures) + ';',
  'hostContext.client = language.get("materialClient");',
  'if (language.has("materialTool")) hostContext.worklogTools = ["access_worklog_material"];',
  'const updateScenario = language.get("updates");',
  'const updateTools = ["read_worklog_update_status", "run_worklog_update_check", "set_worklog_update_auto", "open_worklog_update_detail"];',
  'if (updateScenario) hostContext.worklogTools = updateScenario === "legacy" ? ["check_worklog_update"] : updateTools;',
  'let updateEnabled = updateScenario !== "disabled";',
  'let updateRows = ' + JSON.stringify(updateFixture) + ';',
  'if (updateScenario === "empty") updateRows = [];',
  'if (updateScenario === "first") updateRows = [{...updateRows[3], next_auto_check_at: updateRows[0].next_auto_check_at}];',
  'if (updateScenario === "fresh") updateRows[0].next_auto_check_at = "2099-01-01T00:00:00Z";',
  'let updateCheckMode, updateSettingFailure, updateStatusHold, updateSettingHold;',
  'let updateDetailAvailable = !language.has("nativeUnavailable");',
  'let updateDetailLaunchFails = language.has("nativeLaunchFailure");',
  'let resumeUpdateAuto, resumeUpdateStatus, resumeUpdateSetting;',
  'const updateCalls = [];',
  'const updateSnapshot = (state) => ({state, auto_enabled: updateEnabled, detail_available: updateDetailAvailable, installations: structuredClone(updateRows)});',
  'for (const project of projects) {',
  '  if (language.has("oldMaterialBackend")) delete project.materialActions;',
  '  if (language.has("materials")) for (const task of project.tasks || []) task.handoff = materialFixtures[task.id]?.handoff;',
  '}',
  'const historyCalls = [];',
  'const materialCalls = [];',
  'let historyMode, resumeHistory;',
  'let materialFailure, materialHold, resumeMaterial;',
  'const frame = document.getElementById("frame");',
  'const currentProject = () => projects[language.get("projectId") === "B" ? 2 : 0];',
  'const view = () => dashboard ? {state: "ready", projects, readAt:"2026-11-30T06:00:00Z", weekly, daily, reportSettingsViewId} : currentProject();',
  'const post = (message) => frame.contentWindow.postMessage({jsonrpc: "2.0", ...message}, "*");',
  'window.addEventListener("message", ({data: message}) => {',
  '  if (message.method === "ui/initialize") {',
  '    post({id: message.id, result: {hostContext}});',
  '  } else if (message.method === "ui/notifications/initialized") {',
  '    post({method: "ui/notifications/tool-result", params: {structuredContent: view()}});',
  '  } else if (message.method === "tools/call") {',
  '    const {name, arguments: args} = message.params;',
  '    let result;',
  '    if (name === "open_worklog_dashboard" || name === "open_worklog_codex_panel") result = view();',
  '    else if (["read_worklog_report_settings", "save_worklog_report_settings"].includes(name)) {',
  '      const {group, settings} = args;',
  '      if (!dashboard || args.reportSettingsViewId !== reportSettingsViewId || !Object.hasOwn(reportSettings, group)) throw new Error("Wrong report settings scope");',
  '      reportCalls.push([name, args]);',
  '      const saving = name === "save_worklog_report_settings";',
  '      const failure = saving ? reportSaveFailure : reportReadFailure;',
  '      if (failure) result = {state: "unavailable", code: "fixture_error", message: failure};',
  '      else {',
  '        if (saving) reportSettings[group] = structuredClone(settings);',
  '        result = {state: "ready", group, settings: structuredClone(reportSettings[group])};',
  '      }',
  '      if (saving ? reportSaveHold : reportReadHold) {',
  '        const resume = () => post({id: message.id, result: {structuredContent: result}});',
  '        if (saving) { reportSaveHold = false; resumeReportSave = resume; }',
  '        else { reportReadHold = false; resumeReportRead = resume; }',
  '        return;',
  '      }',
  '    } else if (name === "mutate_worklog_task" && args.command === "task-create") {',
  '      const project = dashboard ? projects.find((item) => item.id === args.projectId) : currentProject();',
  '      if (args.request.project_id !== project.id || args.request.data_generation !== project.generation) throw new Error("Wrong project identity");',
  '      const task = {id: "new", number: "T999", title: args.request.title, status: "TODO", lifecycle: "TODO", revision: 1};',
  '      project.tasks.push(task);',
  '      result = {state: "ready", task};',
  '    } else if (name === "mutate_worklog_task" && args.command === "task-set-priority") {',
  '      const project = dashboard ? projects.find((item) => item.id === args.projectId) : currentProject();',
  '      const task = project.tasks.find((item) => item.id === args.request.task_id);',
  '      if (args.request.project_id !== project.id || args.request.data_generation !== project.generation || task.revision !== args.request.expected_revision) throw new Error("Wrong write guards");',
  '      task.priority = args.request.priority;',
  '      task.revision += 1;',
  '      result = {state: "ready", task};',
  '    } else if (name === "read_worklog_task_sections") {',
  '      const project = dashboard ? projects.find((item) => item.id === args.projectId) : currentProject();',
  '      const task = [...project.tasks,...(project.archivedCompleted || [])].find(item => item.id === args.taskId);',
  '      result = {state:"ready", todos:{open:[],processed:[]},history:[],sessions:[],blockers:task?.blocked ? [{summary:"阻塞样本",blockedWork:"待联验",unblockCondition:"真实输出"}] : []};',
  '      const materials = language.has("materials") && materialFixtures[task?.id];',
  '      if (materials) { result.history = materials.history; result.materials = materials.materials; }',
    '    } else if (name === "read_worklog_codex_handoff") {',
    '      result = materialFixtures[args.taskId]?.originals["entry/" + args.entryId];',
    '    } else if (name === "read_worklog_history") {',
  '      const project = dashboard ? projects.find(item => item.id === args.projectId) : currentProject();',
  '      if ((!dashboard && args.projectId) || !project.tasks.some(task => task.id === args.taskId)) throw new Error("Wrong history task identity");',
  '      historyCalls.push([project.id, args.taskId, args.source, args.recordId]);',
  '      result = materialFixtures[args.taskId].originals[args.source + "/" + args.recordId];',
  '      if (historyMode === "hold") {',
  '        historyMode = null;',
  '        resumeHistory = () => post({id: message.id, result: {structuredContent: result}});',
  '        return;',
  '      }',
  '      if (historyMode === "fail") {',
  '        historyMode = null;',
  '        result = {state: "unavailable", message: "合成原文读取失败"};',
  '      }',
  '    } else if (name === "access_worklog_material") {',
  '      const project = dashboard ? projects.find(item => item.id === args.projectId) : currentProject();',
  '      const original = materialFixtures[args.taskId]?.originals[args.source + "/" + args.recordId];',
  '      const ref = original?.materials.find(ref => ref.field === args.field && ref.start === args.start && ref.end === args.end);',
    '      if ((!dashboard && args.projectId) || ![...project.tasks, ...(dashboard ? project.archivedCompleted || [] : [])].some(task => task.id === args.taskId) ||',
  '          project.generation !== args.dataGeneration || !ref || Object.hasOwn(args, "address")) throw new Error("Wrong material identity");',
  '      materialCalls.push([project.id, args.action, args.source, args.field, ref.address]);',
  '      result = materialFailure ? {state: "unavailable", message: materialFailure} : {state: args.action === "open" ? "opened" : "copied"};',
  '      materialFailure = null;',
    '      if (materialHold) {',
    '        materialHold = false;',
    '        resumeMaterial = () => post({id: message.id, result: {structuredContent: result}});',
    '        return;',
    '      }',
    '    } else if (updateTools.includes(name) || name === "check_worklog_update") {',
    '      updateCalls.push([name, args]);',
    '      const reply = (value) => post({id: message.id, result: {structuredContent: value}});',
    '      if (name === "check_worklog_update") {',
    '        result = {state: "ready", installed_version: "v0.6.0", latest_version: "v0.7.0", status: "update_available",',
    '          release_url: "https://github.com/floohubAI/worklog/releases/tag/v0.7.0"};',
    '      } else if (name === updateTools[0]) {',
    '        result = updateSnapshot("ready");',
    '        if (updateScenario === "recover" && updateCalls.length === 1) {',
    '          result = {state: "unavailable", message: "无法读取更新状态，请重试。"};',
    '        }',
    '        if (updateStatusHold || (updateScenario === "hold" && !resumeUpdateStatus)) {',
    '          updateStatusHold = false;',
    '          resumeUpdateStatus = () => reply(result);',
    '          return;',
    '        }',
    '      } else if (name === updateTools[3]) {',
    '        result = {state: updateDetailAvailable && !updateDetailLaunchFails ? "opened" : "unavailable"};',
    '      } else if (name === updateTools[2]) {',
    '        if (updateSettingFailure) result = {state: "unavailable", message: "无法保存自动检查设置，请重试。"};',
    '        else { updateEnabled = args.enabled; result = {state: "ready", auto_enabled: updateEnabled}; }',
    '        if (updateSettingHold) {',
    '          updateSettingHold = false;',
    '          resumeUpdateSetting = () => reply(result);',
    '          return;',
    '        }',
    '      } else if (args.trigger === "auto") {',
    '        result = updateSnapshot("checked");',
    '        result.installations[0].target_version = "gui-codex-v9.0.0";',
    '        resumeUpdateAuto = (override) => reply(override || result);',
    '        return;',
    '      } else if (updateCheckMode === "error") {',
    '        result = {state: "unavailable", message: "检查更新失败，请重试。"};',
    '      } else {',
    '        if (updateCheckMode === "failed") {',
    '          updateRows[0].status = "failed";',
    '          updateRows[0].message = "查询安装渠道失败（HTTP 503）。";',
    '        } else if (updateCheckMode === "allFailed") {',
    '          for (const row of updateRows) { row.status = "failed"; row.message = "无法读取安装渠道的更新信息。"; }',
    '        } else {',
    '          updateRows[0].target_version = "gui-codex-v0.3.0";',
    '          updateRows[0].last_success_at = "2026-12-02T12:00:00Z";',
    '        }',
    '        result = updateSnapshot("checked");',
    '      }',
    '    } else throw new Error("Unexpected tool: " + name);',
  '    post({id: message.id, result: {structuredContent: result}});',
  '  }',
  '});',
  'if (language.has("sandboxReports")) frame.setAttribute("sandbox", "allow-scripts");',
  'frame.src = dashboard ? "dashboard.html" : "project.html";',
  '</script>',
].join("\n"));

const browser = spawn(chromium, [
  "--headless", "--disable-gpu", "--allow-file-access-from-files", "--disable-background-networking",
  "--user-data-dir=" + join(directory, "profile"), "--remote-debugging-pipe", "about:blank",
], { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] });
const pending = new Map();
const exceptions = [];
let sequence = 0;
let buffer = "";
let stderr = "";
browser.stderr.on("data", (chunk) => { stderr += chunk; });
browser.stdio[4].setEncoding("utf8");
browser.stdio[4].on("data", (chunk) => {
  const packets = (buffer + chunk).split("\0");
  buffer = packets.pop();
  for (const packet of packets) {
    const response = JSON.parse(packet);
    const waiting = pending.get(response.id);
    if (waiting) {
      pending.delete(response.id);
      if (response.error) waiting.reject(new Error(JSON.stringify(response.error)));
      else waiting.resolve(response.result);
    } else if (response.method === "Runtime.exceptionThrown") {
      exceptions.push(response.params.exceptionDetails);
    }
  }
});
const browserExited = new Promise((resolve) => {
  browser.once("error", (error) => {
    for (const { reject } of pending.values()) reject(error);
  });
  browser.once("close", (code, signal) => {
    for (const { reject } of pending.values()) reject(new Error("Chromium exited: " + code + "/" + signal + "\n" + stderr));
    resolve();
  });
});
const timeout = setTimeout(() => browser.kill(), 45000);
const send = (method, params, sessionId) => new Promise((resolve, reject) => {
  const id = ++sequence;
  pending.set(id, { resolve, reject });
  browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + "\0", (error) => {
    if (error) reject(error);
  });
});

try {
  const { targetInfos } = await send("Target.getTargets");
  const target = targetInfos.find(({ type }) => type === "page");
  const { sessionId } = await send("Target.attachToTarget", { targetId: target.targetId, flatten: true });
  const call = (method, params) => send(method, params, sessionId);
  await call("Runtime.enable");
  await call("Emulation.setFocusEmulationEnabled", { enabled: true });
  const evaluate = async (expression, contextId) => {
    const reply = await call("Runtime.evaluate", { expression, contextId, returnByValue: true, awaitPromise: true });
    if (reply.exceptionDetails) throw new Error(reply.exceptionDetails.exception?.description || reply.exceptionDetails.text);
    return reply.result.value;
  };
  let sandboxContext;
  const inside = (script) => sandboxContext ? evaluate(script, sandboxContext)
    : evaluate("document.querySelector('iframe').contentWindow.eval(" + JSON.stringify(script) + ")");
  const wait = async (check, label) => {
    for (let attempt = 0; attempt < 100; attempt++) {
      if (await check()) return;
      await new Promise((resolve) => setTimeout(resolve, 30));
    }
    throw new Error("Timed out waiting for " + label);
  };
  const query = (selector) => "document.querySelector(" + JSON.stringify(selector) + ")";
  const click = (selector) => inside(query(selector) + ".click()");
  const text = (selector) => inside(query(selector) + ".textContent");
  const moveTo = async (selector) => {
    const position = await inside(`(() => {
      const button = ${query(selector)};
      button.scrollIntoView({block: "nearest"});
      const box = button.getBoundingClientRect();
      return {x: box.left + box.width / 2, y: box.top + box.height / 2};
    })()`);
    await call("Input.dispatchMouseEvent", {type: "mouseMoved", ...position});
    await wait(() => inside(query(selector) + ".matches(':hover')"), selector + " hover");
    return position;
  };
  const rowKeys = () => inside("[...document.querySelectorAll('#tasks .task')].map((row) => row.dataset.key)");
  const groupLabels = () => inside("[...document.querySelectorAll('.group-heading')].map((group) => [group.querySelector('span').textContent, group.querySelector('.count').textContent])");
  const selectProject = (value) => inside("{ const select = document.getElementById('project-filter'); select.value = " +
    JSON.stringify(value) + "; select.dispatchEvent(new Event('change', {bubbles:true})); }");
  const filter = (key) => click('.filter[data-status="' + key + '"]');
  const priorityFilter = (key) => click('#priority-filters .filter[data-priority="' + key + '"]');
  const pageState = async (page, pages, range, total) => {
    assert.deepEqual(await Promise.all([
      text("#page-number"), text("#page-count"), text("#page-range"), text("#page-task-count"),
      inside("document.querySelector('#previous-page').disabled"), inside("document.querySelector('#next-page').disabled"),
    ]), [String(page), String(pages), range, String(total), page === 1, page === pages]);
  };
  const load = async (surface, width, height, openTasks = true) => {
    await call("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
    sandboxContext = undefined;
    await call("Page.navigate", { url: pathToFileURL(join(directory, "host.html")).href + "?" + surface });
    const dashboard = surface.startsWith("dashboard");
    const view = dashboard ? "#dashboard-workbench" : "#tasks-view";
    if (surface.includes("sandboxReports")) {
      let frameId;
      await wait(async () => {
        const {frameTree} = await call("Page.getFrameTree");
        if (!frameTree.frame.url.endsWith("?" + surface)) return false;
        frameId = frameTree.childFrames?.find(({frame}) => frame.url.endsWith("/dashboard.html"))?.frame.id;
        return Boolean(frameId);
      }, "sandboxed Dashboard frame");
      const world = await call("Page.createIsolatedWorld", {frameId, worldName: "worklog-test"});
      sandboxContext = world.executionContextId;
      await wait(() => inside("Boolean(" + query(view + ":not([hidden])") + ")"), surface);
    } else {
      await wait(() => evaluate("location.search === " + JSON.stringify("?" + surface)
        + " && Boolean(document.querySelector('iframe')?.contentDocument?.querySelector("
        + JSON.stringify(view + ":not([hidden])") + "))"), surface);
    }
    if (dashboard && openTasks) await click("#tab-board");
  };
  const verifyAttentionLayout = async () => {
    const clipped = await inside(`[...document.querySelectorAll('.attention-task')].flatMap(card =>
      [...card.querySelectorAll('.attention-title, .attention-meta, .attention-time')].flatMap(line =>
        line.clientHeight < line.scrollHeight || line.getBoundingClientRect().bottom > card.getBoundingClientRect().bottom
          ? [card.dataset.key + ' ' + line.classList[0] + ' (' + line.clientHeight + '/' + line.scrollHeight + 'px)']
          : []
      )
    )`);
    assert.deepEqual(clipped, [], "attention card text fits vertically");
    const offsets = await inside(`[...document.querySelectorAll('.attention-task')].map(card => {
      const top = selector => card.querySelector(selector).getBoundingClientRect().top;
      return top('.priority-mark') - top('.attention-title');
    })`);
    assert.ok(offsets.every(offset => Math.abs(offset) < 0.5), "attention priority marks align with title tops");
  };
  const verifyLayout = async (surface) => {
    const layout = () => inside("(() => { const list = document.querySelector('#task-list-viewport'); " +
      "const bar = document.querySelector('#pagination').getBoundingClientRect(); " +
      "const [left,right] = ['#previous-page','#next-page'].map((s) => document.querySelector(s).getBoundingClientRect()); " +
      "const range = document.querySelector('#page-range').getBoundingClientRect(); " +
      "return {top:bar.top,bottom:bar.bottom,left:bar.left,right:bar.right," +
      "listBottom:list.getBoundingClientRect().bottom,scroll:list.scrollTop," +
      "contained:range.right < left.left && right.right <= bar.right," +
      "viewport:bar.bottom <= window.innerHeight && bar.right <= window.innerWidth}; })()");
    const before = await layout();
    assert.ok(before.viewport && before.contained, surface + " pager is visible and fits in the viewport");
    assert.equal(before.listBottom, before.top);
    for (const [id, label] of [["#previous-page", "上一页"], ["#next-page", "下一页"]]) {
      assert.equal((await text(id)).trim(), "");
      assert.equal(await inside(query(id) + ".getAttribute('aria-label')"), label);
    }
    await call("Input.dispatchMouseEvent", {
      type: "mouseWheel", x: before.left + 100, y: before.top - 25, deltaX: 0, deltaY: 200,
    });
    await wait(async () => (await layout()).scroll > 0, surface + " list wheel scroll");
    const after = await layout();
    assert.deepEqual([after.top, after.bottom], [before.top, before.bottom], surface + " pager stays fixed");
    if (screenshotDir) {
      const { data } = await call("Page.captureScreenshot", { format: "png" });
      writeFileSync(join(screenshotDir, surface + "-pagination.png"), Buffer.from(data, "base64"));
    }
  };
  const keypress = async (key, code, keyCode, character) => {
    const event = { key, code, windowsVirtualKeyCode: keyCode };
    await call("Input.dispatchKeyEvent", { ...event, type: "keyDown", ...(character ? {text: character} : {}) });
    await call("Input.dispatchKeyEvent", { ...event, type: "keyUp" });
  };
  const verifyPriority = async () => {
    const priority = '.task[data-key="A/A1"] .task-priority';
    const details = '.task[data-key="A/A1"] .priority-value';
    assert.equal(await text(details), "P0 最高");
    assert.deepEqual(await inside(
      "[...new Set([...document.querySelectorAll('.task-priority .priority-mark')].map(mark => mark.dataset.priority))].sort()"
    ), ["p0", "p1", "p2", "p3", "unset"]);
    assert.equal(await inside(query(priority) + ".getAttribute('aria-label')"), "T001 优先级：P0 最高");
    assert.equal(await inside(`(() => {
      const control = ${query(priority)};
      const row = control.closest(".task");
      const number = row.querySelector(".task-number").getBoundingClientRect();
      const badge = control.getBoundingClientRect();
      return number.right < badge.left && badge.right < window.innerWidth && badge.width > 20;
    })()`), true);
    const checkPriorityCenter = async (state) => {
      const offset = await inside(`(() => {
        const button = ${query(priority)};
        const box = button.getBoundingClientRect();
        const mark = button.querySelector(".priority-mark").getBoundingClientRect();
        return [(mark.left + mark.right - box.left - box.right) / 2,
          (mark.top + mark.bottom - box.top - box.bottom) / 2];
      })()`);
      assert.ok(offset.every((shift) => Math.abs(shift) < 0.5),
        `priority mark is centered ${state}: ${offset}`);
    };
    const press = async (position) => {
      for (const type of ["mousePressed", "mouseReleased"]) {
        await call("Input.dispatchMouseEvent", {type, ...position, button: "left", clickCount: 1});
      }
    };
    const pointer = await moveTo(priority);
    await checkPriorityCenter("on hover");
    await press(pointer);
    assert.equal(await inside(query(priority) + ".getAttribute('aria-expanded')"), "true");
    assert.equal(await inside("document.querySelectorAll('#status-menu [role=menuitemradio]').length"), 5);
    assert.equal(await inside("document.activeElement.dataset.priority"), "p0");
    assert.equal(await inside("document.activeElement.querySelector('svg:last-child use')?.getAttribute('href')"), "#icon-check");
    await keypress("ArrowDown", "ArrowDown", 40);
    await keypress("Enter", "Enter", 13, "\r");
    await wait(async () => (await text(details)) === "P1 高", "priority saved");
    assert.equal(await inside("document.activeElement.className"), "task-priority");
    await press(await moveTo(priority));
    const unsetPoint = await moveTo('#status-menu [data-priority="unset"]');
    assert.equal(await inside(query(priority) + ".matches(':hover')"), false);
    await checkPriorityCenter("with the menu open");
    await press(unsetPoint);
    await wait(async () => (await text(details)) === "未设置", "priority cleared");
    assert.equal(await inside(query(priority) + ".getAttribute('aria-label')"), "T001 优先级：未设置");
    await moveTo(priority);
    await checkPriorityCenter("on hover with no priority set");
  };
  const checkFullOrder = async (expected, size) => {
    const seen = [];
    for (let start = 0; start < expected.length; start += size) {
      if (start) await click("#next-page");
      const keys = await rowKeys();
      assert.deepEqual(keys, expected.slice(start, start + size));
      seen.push(...keys);
      if (start) assert.equal(await inside("document.querySelector('#task-list-viewport').scrollTop"), 0);
    }
    assert.deepEqual(seen, expected);
    assert.equal(new Set(seen).size, expected.length);
  };
  const add = async (key) => {
    await click("#add-task");
    await inside("document.querySelector('#dialog-fields input').value = '新增分页任务';");
    await click("#dialog-submit");
    await wait(async () => (await text("#refresh-status")) === "已添加 T999。", "create confirmed");
    assert.equal(await inside("document.activeElement.closest('.task')?.dataset.key"), key);
  };
  const refresh = async () => {
    await click("#refresh");
    await wait(async () => (await text("#refresh-status")) === "已刷新任务。", "refresh confirmed");
  };

  await load("dashboard", 1080, 550, false);
  assert.deepEqual(await inside("[...document.querySelectorAll('[role=tab]')].map(tab => tab.textContent)"),
    ["工作台", "任务", "周报", "日报"]);
  assert.equal(await inside("document.querySelector('[aria-selected=true]').id"), "tab-workbench");
  assert.equal(await inside(query("#dashboard-read-at time") + ".dateTime"), "2026-11-30T06:00:00Z");
  assert.equal(await text('#dashboard-project-rows tr:first-child [data-category="done"]'), "4");
  assert.deepEqual(await inside("[...document.querySelectorAll('#dashboard-totals td')].map(cell => cell.textContent)"),
    ["6", "63", "0"]);
  await click("#dashboard-project-rows tr:first-child th button");
  assert.equal(await inside(query("#project-filter") + ".value"), "A");
  await pageState(1, 3, "1–20", 42);
  await click("#tab-workbench");
  await click('#dashboard-project-rows tr:first-child [data-category="done"]');
  assert.deepEqual(await rowKeys(), ["A/A43", "A/A44", "A/A45", "A/A56"]);
  assert.equal(await inside(query('.task[data-key="A/A56"] .task-status') + ".disabled"), true);
  await click('.task[data-key="A/A56"] .task-toggle');
  await wait(() => inside("!document.querySelector('.task[data-key=\"A/A56\"] .task-sections').hidden"), "archived detail");
  await click("#tab-weekly");
  assert.equal(await inside(query("#project-filter") + ".value"), "A");
  assert.deepEqual(await inside("[...document.querySelectorAll('#weekly-metrics dd')].map(cell => cell.textContent)"),
    ["5", "5", "5", "5"]);
  assert.match(await text("#weekly-period"), /2026.*11.*21.*01:00.*2026.*11.*28.*01:00.*UTC/);
  assert.equal(await inside("document.querySelectorAll('#weekly-tasks-chart .report-week').length"), 6);
  for (const missing of [2, 4]) {
    assert.match(await inside(query("#weekly-tasks-chart .report-week:nth-of-type(" + missing + ")") + ".ariaLabel"),
      /无快照/);
  }
  assert.match(await inside(query("#weekly-tasks-chart .report-week:last-of-type") + ".ariaLabel"), /P0 最高 · 5/);
  await click('[data-weekly-metric="advanced"]');
  assert.match(await inside(query("#weekly-tasks-chart .report-week:last-of-type") + ".ariaLabel"), /P1 高 · 5/);
  await click('[data-weekly-metric="completed"]');
  assert.match(await inside(query("#weekly-tasks-chart .report-week:last-of-type") + ".ariaLabel"), /未设置 · 5/);
  await selectProject("B");
  assert.equal(await text("#weekly-metrics dd"), "—");
  assert.equal(await text("#weekly-tasks-chart .report-week:first-of-type .report-zero"), "0");
  assert.equal(await text("#weekly-tasks-chart .report-week:last-of-type .report-missing"), "未统计");
  assert.equal(await inside(query("#weekly-grouping") + ".hidden"), true);
  await selectProject("");
  await click('[data-weekly-grouping="projects"]');
  assert.deepEqual(await inside("[...document.querySelectorAll('#weekly-tasks-legend li')].map(item => item.textContent).sort()"),
    ["乙项目", "甲项目"].sort());
  const legend = chart => inside("[...document.querySelectorAll('#weekly-" + chart + "-legend li')].map(item => "
    + "[item.textContent, item.querySelector('i').style.getPropertyValue('--series')])");
  assert.deepEqual(await legend("tasks"), await legend("records"));
  const lastWeek = "#weekly-records-chart .report-week:last-of-type";
  assert.match(await inside(query(lastWeek) + ".ariaLabel"), /未统计项目.*乙项目/);
  const dayPoint = await inside("(() => { const day = " + query(lastWeek) + "; day.scrollIntoView({block:'center'}); "
    + "const box = day.getBoundingClientRect(); return {x: box.left + box.width / 2, y: box.top + box.height / 2}; })()");
  await call("Input.dispatchMouseEvent", {type: "mouseMoved", ...dayPoint});
  await wait(() => inside(query(lastWeek) + ".matches(':hover')"), "mouse period tooltip");
  const tip = lastWeek + " .report-week-tip";
  assert.match(await text(tip), /2026.*11.*21.*01:00.*2026.*11.*28.*01:00.*UTC[\s\S]*甲项目 · 5/);
  await call("Input.dispatchMouseEvent", {type: "mouseMoved", x: 1, y: 1});
  await inside(query(lastWeek) + ".focus()");
  await wait(() => inside("getComputedStyle(" + query(tip) + ").display === 'block'"), "keyboard period tooltip");
  await click(lastWeek);
  assert.equal(await inside("document.querySelector('[aria-selected=true]').id"), "tab-weekly");

  const chartColumns = (kind, chart) => "#" + kind + "-" + chart + "-chart .report-week";
  const reportReadings = kind => inside(
    "[...document.querySelectorAll('#" + kind + "-metrics dd')].map(cell => cell.textContent)");
  const ariaLabel = selector => inside(query(selector) + ".ariaLabel");
  const selectedTab = () => inside("document.querySelector('[aria-selected=true]').id");
  const hidden = selector => inside(query(selector) + ".hidden");
  const field = (selector, property = "value") => inside(query(selector) + "." + property);
  const setField = (selector, value, property = "value") =>
    inside(query(selector) + "." + property + " = " + JSON.stringify(value));
  const settingsForm = kind => "#" + kind + "-settings-form";
  const submitSettings = kind => click(settingsForm(kind) + " [type=submit]");
  const waitForForm = kind => wait(async () => !await hidden(settingsForm(kind)), kind + " settings read back");
  const openSettings = async kind => {
    await click("#open-" + kind + "-settings");
    await waitForForm(kind);
  };
  const keyOn = (selector, key) => inside(query(selector)
    + ".dispatchEvent(new KeyboardEvent('keydown', {key:" + JSON.stringify(key) + ",bubbles:true}))");

  await keyOn("#tab-weekly", "ArrowRight");
  assert.equal(await selectedTab(), "tab-daily");
  assert.equal(await inside("document.activeElement.id"), "tab-daily");
  await keyOn("#tab-daily", "ArrowRight");
  assert.equal(await selectedTab(), "tab-workbench");
  await keyOn("#tab-workbench", "End");
  assert.equal(await selectedTab(), "tab-daily");
  assert.deepEqual(await reportReadings("daily"), ["21", "7", "14", "21"]);
  assert.match(await text("#daily-period"), /2026.*12.*2.*00:00.*2026.*12.*3.*00:00.*America\/Los_Angeles/);
  const dailyTasks = chartColumns("daily", "tasks");
  const dailyRecords = chartColumns("daily", "records");
  for (const chart of [dailyTasks, dailyRecords]) {
    assert.deepEqual(await inside("[...document.querySelectorAll(" + JSON.stringify(chart)
      + ")].map(point => point.ariaLabel.split('. ')[0])"), days.map(({date}) => date));
    assert.deepEqual(await inside("[...document.querySelectorAll(" + JSON.stringify(chart)
      + ")].map(point => point.querySelector('.report-week-label').textContent)"),
    ["11/26", "11/27", "11/28", "11/29", "11/30", "12/1", "12/2"]);
    assert.match(await ariaLabel(chart + ":nth-of-type(2)"), /11.*27.*00:00.*11.*28.*00:00.*Asia\/Singapore.*无快照/);
    assert.equal(await text(chart + ":first-of-type .report-zero"), "0");
  }
  assert.match(await ariaLabel(dailyTasks + ":last-of-type"), /P0 最高 · 7.*P3 低 · 7/);
  await click('[data-daily-metric="advanced"]');
  assert.match(await ariaLabel(dailyTasks + ":last-of-type"), /P2 常规 · 7/);
  await click('[data-daily-metric="completed"]');
  assert.match(await ariaLabel(dailyTasks + ":last-of-type"), /未设置 · 14/);
  await selectProject("B");
  assert.deepEqual(await reportReadings("daily"), ["—", "—", "—", "—"]);
  assert.match(await text("#daily-missing"), /未统计项目.*乙项目/);
  assert.equal(await text(dailyTasks + ":last-of-type .report-missing"), "未统计");
  assert.equal(await hidden("#daily-grouping"), true);
  await click("#tab-board");
  assert.equal(await field("#project-filter"), "B");
  await click("#tab-weekly");
  assert.equal(await field("#project-filter"), "B");
  await click("#tab-daily");
  assert.equal(await field("#project-filter"), "B");
  await selectProject("path:/fixtures/missing");
  assert.match(await text("#daily-missing"), /未统计项目.*不可读项目/);
  assert.deepEqual(await reportReadings("daily"), ["—", "—", "—", "—"]);
  await selectProject("");
  await click('[data-daily-grouping="projects"]');
  const dailyLegend = chart => inside("[...document.querySelectorAll('#daily-" + chart + "-legend li')].map(item => "
    + "[item.textContent, item.querySelector('i').style.getPropertyValue('--series')])");
  assert.deepEqual((await dailyLegend("tasks")).map(([project]) => project), ["甲项目", "乙项目"]);
  assert.deepEqual(await dailyLegend("tasks"), await dailyLegend("records"));
  const lastDay = dailyRecords + ":last-of-type";
  assert.match(await ariaLabel(lastDay), /2026-12-02.*America\/Los_Angeles.*甲项目 · 21.*乙项目 · 未统计/);
  const lastDayPoint = await moveTo(lastDay);
  await wait(() => inside(query(lastDay) + ".matches(':hover')"), "daily mouse period tooltip");
  const dailyTip = lastDay + " .report-week-tip";
  assert.match(await text(dailyTip), /2026-12-02[\s\S]*America\/Los_Angeles[\s\S]*乙项目 · 未统计/);
  await call("Input.dispatchMouseEvent", {type: "mouseMoved", x: lastDayPoint.x, y: 1});
  await inside(query(lastDay) + ".focus()");
  await wait(() => inside("getComputedStyle(" + query(dailyTip) + ").display === 'block'"), "daily keyboard period tooltip");

  await selectProject("A");
  await evaluate("reportReadFailure = '合成设置读取失败';");
  await click("#open-daily-settings");
  assert.equal(await inside("document.activeElement.id"), "daily-settings-heading");
  await wait(async () => (await text("#daily-settings-error")) === "合成设置读取失败", "settings read failure");
  assert.equal(await hidden(settingsForm("daily")), true);
  assert.equal(await hidden("#weekly-settings"), true);
  await evaluate("reportReadFailure = null;");
  await click("#retry-daily-settings");
  await waitForForm("daily");
  assert.equal(await hidden("#project-picker"), true);
  assert.equal(await field("#daily-update-time"), "00:00");
  assert.equal(await field("#daily-timezone"), "system");
  assert.equal(await inside(query(settingsForm("daily")) + ".querySelectorAll('input, select').length"), 2);
  await setField("#daily-update-time", "08:30");
  await click("#cancel-daily-settings");
  assert.equal(await selectedTab(), "tab-daily");
  assert.equal(await field("#project-filter"), "A");
  assert.equal(await inside("document.activeElement.id"), "open-daily-settings");
  await openSettings("daily");
  assert.equal(await field("#daily-update-time"), "00:00");
  await click("#back-from-daily-settings");
  assert.equal(await hidden("#daily-settings"), true);

  await click("#tab-weekly");
  await openSettings("weekly");
  assert.equal(await field("#weekly-enabled", "checked"), true);
  assert.equal(await field("#weekly-weekday"), "6");
  assert.equal(await field("#weekly-update-time"), "01:00");
  assert.equal(await field("#weekly-timezone"), "system");
  await setField("#weekly-enabled", false, "checked");
  await setField("#weekly-weekday", "7");
  await setField("#weekly-update-time", "02:45");
  await setField("#weekly-timezone", "Asia/Singapore");
  await evaluate("reportSaveFailure = '合成设置保存失败'; reportSaveHold = true;");
  await submitSettings("weekly");
  await wait(() => evaluate("Boolean(resumeReportSave)"), "settings save in flight");
  assert.equal(await field(settingsForm("weekly") + " button[type=submit]", "disabled"), true);
  await click("#tab-daily");
  assert.equal(await selectedTab(), "tab-weekly");
  await submitSettings("weekly");
  assert.equal(await evaluate("reportCalls.filter(([tool]) => tool.startsWith('save_')).length"), 1);
  await evaluate("resumeReportSave();");
  await wait(async () => (await text("#weekly-settings-error")) === "合成设置保存失败", "settings save failure");
  assert.equal(await field("#weekly-update-time"), "02:45");
  assert.equal(await field("#weekly-weekday"), "7");
  assert.equal(await field("#weekly-timezone"), "Asia/Singapore");
  assert.equal(await field("#weekly-enabled", "checked"), false);
  assert.deepEqual(await evaluate("reportSettings"), reportSettings);
  await evaluate("reportSaveFailure = null;");
  await submitSettings("weekly");
  await wait(async () => !await hidden("#weekly-settings-receipt"), "weekly save receipt");
  assert.equal(await inside("document.activeElement.id"), "open-weekly-settings");
  assert.deepEqual(await evaluate("reportCalls.at(-1)"), ["save_worklog_report_settings", {
    group: "weeklySnapshot", reportSettingsViewId: "fixture-dashboard-view",
    settings: {enabled: false, weekday: 7, hour: 2, minute: 45, timezone: "Asia/Singapore"},
  }]);
  await click("#tab-daily");
  await openSettings("daily");
  assert.equal(await field("#daily-update-time"), "00:00");
  await setField("#daily-update-time", "08:30");
  await setField("#daily-timezone", "UTC");
  await submitSettings("daily");
  await wait(async () => !await hidden("#daily-settings-receipt"), "daily save receipt");
  assert.deepEqual(await evaluate("reportCalls.at(-1)"), ["save_worklog_report_settings", {
    group: "dailySnapshot", reportSettingsViewId: "fixture-dashboard-view",
    settings: {hour: 8, minute: 30, timezone: "UTC"},
  }]);
  await openSettings("daily");
  assert.equal(await field("#daily-update-time"), "08:30");
  assert.equal(await field("#daily-timezone"), "UTC");
  await click("#tab-weekly");
  await openSettings("weekly");
  assert.equal(await field("#weekly-update-time"), "02:45");
  assert.equal(await field("#weekly-enabled", "checked"), false);
  await click("#back-from-weekly-settings");

  await evaluate("reportReadHold = true; reportReadFailure = '旧请求失败';");
  await click("#open-weekly-settings");
  await wait(() => evaluate("Boolean(resumeReportRead)"), "settings read in flight");
  await click("#back-from-weekly-settings");
  await evaluate("reportReadFailure = null;");
  await openSettings("weekly");
  await evaluate("resumeReportRead();");
  assert.equal(await hidden("#weekly-settings-error"), true);
  assert.equal(await field("#weekly-update-time"), "02:45");
  await click("#cancel-weekly-settings");

  await evaluate("Object.assign(projects[2].tasks[0], {status:'PAUSED', lifecycle:'PAUSED', blocked:true, priority:'p2'});"
    + "Object.assign(projects[2].tasks[1], {status:'PAUSED', lifecycle:'PAUSED'});"
    + "projects[2].tasks.push({ ...projects[2].tasks[0], id:'B24', number:'T024', status:'CANCELLED', lifecycle:'CANCELLED' });");
  await refresh();
  await click("#tab-workbench");
  assert.equal(await text('#dashboard-project-rows tr:last-child [data-category="blocked"]'), "1");
  assert.equal(await text('#dashboard-project-rows tr:last-child [data-category="pending"]'), "20");
  await click('#dashboard-project-rows tr:last-child [data-category="pending"]');
  assert.deepEqual(await rowKeys(), Array.from({length: 20}, (_, i) => "B/B" + (i + 2)));
  await click("#tab-workbench");
  await click('#dashboard-project-rows tr:last-child [data-category="blocked"]');
  assert.deepEqual(await rowKeys(), ["B/B1"]);
  await click("#tab-workbench");
  const attention = (key) => '.attention-task[data-key="' + key + '"]';
  assert.equal(await inside("document.querySelectorAll('.attention-task').length"), 8);
  const pager = "#dashboard-attention-nav";
  const pagerTop = () => inside(query(pager) + ".offsetTop");
  const firstPagerTop = await pagerTop();
  while (!(await inside("Boolean(" + query(attention("B/B1")) + ")"))) {
    assert.equal(await inside(query("#attention-next") + ".disabled"), false);
    await click("#attention-next");
  }
  assert.equal(await pagerTop(), firstPagerTop);
  const attentionPage = await text("#attention-page");
  const attentionScroll = await inside("(window.scrollTo(0, 100), window.scrollY)");
  await click(attention("B/B1"));
  const paused = '.task[data-key="B/B1"]';
  assert.equal(await inside(query(paused + " .task-toggle") + ".ariaExpanded"), "true");
  await wait(() => inside("!" + query(paused + " .blocker-reason") + ".hidden"), "blocker details");
  assert.match(await text(paused + " .blocker-reason"), /待联验/);
  assert.equal(await inside(query("#project-filter") + ".value"), "B");
  await click("#return-workbench");
  assert.equal(await text("#attention-page"), attentionPage);
  assert.deepEqual(await inside("[document.activeElement.dataset.key,window.scrollY]"), ["B/B1", attentionScroll]);

  await evaluate(`const [a,,b] = projects;
    Object.assign(a.tasks.find(t => t.id === "A3"), {blocked:true, updatedAt:"2026-11-24T05:00:00Z"});
    Object.assign(b.tasks[3], {blocked:true});
    Object.assign(b.tasks[4], {blocked:true});
    Object.assign(b.tasks[5], {blocked:true, updatedAt:"2026-11-27T05:00:00Z"});
    Object.assign(b.tasks[10], {updatedAt:"2026-11-24T05:00:00Z"});`);
  await refresh();
  while (!(await inside(query("#attention-prev") + ".disabled"))) await click("#attention-prev");
  const attentionKeys = () => inside("[...document.querySelectorAll('.attention-task')].map(item => item.dataset.key)");
  assert.deepEqual((await attentionKeys()).slice(0, 2), ["B/B6", "B/B11"]);
  assert.match(await inside(query(attention("B/B6")) + ".ariaLabel"), /B task 6.*乙项目.*T006.*P0 最高/);
  assert.equal(await inside(query(attention("B/B6") + " time") + ".dateTime"), "2026-11-27T05:00:00Z");
  const gridPositions = await inside("[...document.querySelectorAll('.attention-task')].slice(0, 3)"
    + ".map(item => [item.offsetLeft, item.offsetTop])");
  assert.equal(gridPositions[0][1], gridPositions[1][1]);
  assert.ok(gridPositions[0][0] < gridPositions[1][0] && gridPositions[0][1] < gridPositions[2][1]);
  await verifyAttentionLayout();
  const allAttention = [...await attentionKeys()];
  while (!(await inside(query("#attention-next") + ".disabled"))) {
    await click("#attention-next");
    allAttention.push(...await attentionKeys());
    assert.equal(await pagerTop(), firstPagerTop);
  }
  assert.deepEqual(allAttention.slice(-4), ["A/A3", "B/B1", "B/B4", "B/B5"]);
  assert.equal(new Set(allAttention).size, allAttention.length);
  assert.equal((await attentionKeys()).length, allAttention.length % 8);
  const unsetCard = attention("B/B5");
  const unsetMark = (selector) => inside(`(() => {
    const mark = document.querySelector(${JSON.stringify(selector)});
    const { width, height } = mark.getBoundingClientRect();
    const style = getComputedStyle(mark);
    return [mark.dataset.priority, mark.querySelector("use").getAttribute("href"),
      width, height, style.backgroundColor, style.borderColor];
  })()`);
  assert.match(await inside(query(unsetCard) + ".ariaLabel"), /未设置/);
  const unsetCardMark = await unsetMark(unsetCard + " .priority-mark");
  assert.deepEqual(unsetCardMark.slice(0, 2), ["unset", "#icon-unset-priority"]);
  await click(unsetCard);
  assert.deepEqual(await unsetMark('.task[data-key="B/B5"] .task-priority .priority-mark'), unsetCardMark);

  await load("dashboard", 420, 650, false);
  assert.equal(await inside("document.querySelectorAll('.attention-task').length"), 5);
  await verifyAttentionLayout();
  await click(attention("A/A1"));
  assert.equal(await inside(query('.task[data-key="A/A1"] .task-toggle') + ".ariaExpanded"), "true");
  await click("#return-workbench");
  assert.equal(await inside("document.activeElement.dataset.key"), "A/A1");

  await load("dashboard", 1080, 720);
  assert.equal(await inside("document.documentElement.dataset.theme"), "light");
  await pageState(1, 4, "1–20", 63);
  assert.deepEqual(await groupLabels(), [["甲项目", "42"]]);
  await verifyLayout("dashboard");
  await verifyPriority();
  const dashboardOrder = [projectA, projectB].flatMap(({ id, tasks }) =>
    tasks.filter(({ status }) => status !== "DONE").map((item) => id + "/" + item.id));
  await checkFullOrder(dashboardOrder, 20);
  await pageState(4, 4, "61–63", 63);
  await click("#next-page");
  assert.deepEqual(await rowKeys(), dashboardOrder.slice(-3));
  await click("#previous-page");
  assert.deepEqual(await groupLabels(), [["甲项目", "42"], ["不可读项目", "0"], ["乙项目", "21"]]);
  assert.equal(await text(".group-note"), "合成读取失败");
  await click("#previous-page");
  assert.deepEqual(await groupLabels(), [["甲项目", "42"]]);
  await filter("IN_PROGRESS");
  await pageState(1, 2, "1–20", 37);
  await click("#next-page");
  await selectProject("A");
  await pageState(1, 2, "1–20", 25);
  await filter("DONE");
  await pageState(1, 1, "1–3", 3);
  await filter("PAUSED");
  assert.equal(await inside("document.querySelector('#pagination').hidden"), true);
  assert.equal(await text("#empty-tasks-message"), "当前筛选下暂无任务。");
  assert.equal(await inside("document.querySelector('#show-all').hidden"), false);
  await click("#show-all");
  await pageState(1, 3, "1–20", 45);
  await selectProject("B");
  await filter("DONE");
  await add("B/new");
  assert.equal(await inside("document.querySelector('#project-filter').value"), "B");
  await pageState(2, 2, "21–22", 22);
  await refresh();
  await pageState(2, 2, "21–22", 22);
  await selectProject("");
  await click("#next-page");
  await click("#next-page");
  await click("#next-page");
  await evaluate("projects[0].tasks = projects[0].tasks.slice(0, 3);");
  await refresh();
  await pageState(2, 2, "21–25", 25);

  await load("project", 320, 610);
  assert.equal(await inside("document.documentElement.dataset.theme"), "dark");
  await pageState(1, 4, "1–12", 45);
  assert.deepEqual(await groupLabels(), [["进行中", "25 项"]]);
  await verifyLayout("sidebar");
  await verifyPriority();
  const sidebarOrder = ["IN_PROGRESS", "TODO", "DONE"].flatMap((status) =>
    projectA.tasks.filter((item) => item.status === status).map((item) => "A/" + item.id));
  await checkFullOrder(sidebarOrder, 12);
  await pageState(4, 4, "37–45", 45);
  await click("#previous-page");
  assert.deepEqual(await groupLabels(), [["进行中", "25 项"], ["待开始", "17 项"]]);
  await click("#previous-page");
  assert.deepEqual(await groupLabels(), [["进行中", "25 项"]]);
  await filter("IN_PROGRESS");
  await pageState(1, 3, "1–12", 25);
  await inside("document.querySelector('#next-page').focus()");
  assert.equal(await inside("document.activeElement.id"), "next-page");
  const enter = { key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 };
  await call("Input.dispatchKeyEvent", { ...enter, type: "keyDown", text: "\r" });
  await call("Input.dispatchKeyEvent", { ...enter, type: "keyUp" });
  await wait(async () => (await text("#page-number")) === "2", "keyboard pagination");
  await pageState(2, 3, "13–24", 25);
  await filter("DONE");
  await pageState(1, 1, "1–3", 3);
  await add("A/new");
  await pageState(2, 2, "13–18", 18);
  await refresh();
  await pageState(2, 2, "13–18", 18);
  await evaluate("projects[0].tasks = projects[0].tasks.filter((task) => task.status !== 'TODO');");
  await refresh();
  assert.equal(await inside("document.querySelector('#pagination').hidden"), true);
  assert.equal(await text("#empty-tasks-message"), "当前筛选下暂无任务。");
  await evaluate("projects[0].tasks = [];");
  await refresh();
  assert.equal(await inside("document.querySelector('#pagination').hidden"), true);
  assert.equal(await text("#empty-tasks-message"), "此项目还没有任务。");

  for (const dashboard of [true, false]) {
    await load(dashboard ? "dashboard" : "project", dashboard ? 1080 : 320, 650);
    await filter("IN_PROGRESS");
    await click("#next-page");
    await priorityFilter("p1");
    let count = dashboard ? 8 : 5;
    await pageState(1, 1, "1–" + count, count);
    assert.equal(await text('#priority-filters [data-priority="p1"] .count'), String(count));
    assert.equal(await text('#priority-filters [data-priority="all"] .count'), dashboard ? "37" : "25");
    assert.equal(await text('#filters [data-status="DONE"] .count'), dashboard ? "1" : "0");
    assert.equal(await inside("[...document.querySelectorAll('.task-priority .priority-mark')].every(mark => mark.dataset.priority === 'p1')"), true);
    const first = '.task[data-key="' + (await rowKeys())[0] + '"] .task-priority';
    await click(first);
    await click('#status-menu [data-priority="unset"]');
    await wait(async () => (await rowKeys()).length === count - 1, "edited task leaves the priority filter");
    await priorityFilter("unset");
    count = dashboard ? 8 : 6;
    await pageState(1, 1, "1–" + count, count);
    assert.equal(await text('#filters [data-status="IN_PROGRESS"] .count'), String(count));
    await filter("CANCELLED");
    assert.equal(await text("#empty-tasks-message"), "当前筛选下暂无任务。");
    await click("#show-all");
    if (dashboard) await selectProject("B");
    await filter("IN_PROGRESS");
    await priorityFilter("p1");
    await add(dashboard ? "B/new" : "A/new");
    assert.equal(await inside("document.querySelector('#priority-filters [aria-pressed=true]').dataset.priority"), "all");
    await pageState(2, 2, dashboard ? "21–22" : "13–18", dashboard ? 22 : 18);
  }
  for (const surface of ["dashboard", "project"]) {
    for (const [parameters, expected] of [
      ["host=en-US&system=zh-CN", "en"],
      ["host=zh-Hans&system=en-US", "zh-Hans"],
      ["system=zh-CN", "zh-Hans"],
      ["host=ja-JP&system=zh-CN", "en"],
    ]) {
      await load(surface + "&" + parameters, 320, 650);
      assert.equal(await inside("document.documentElement.lang"), expected);
      assert.equal((await text("#refresh")).trim(), expected === "en" ? "Refresh" : "刷新");
      assert.equal(await text('#filters [data-status="IN_PROGRESS"]'), expected === "en"
        ? "In progress" + (surface === "dashboard" ? 37 : 25) : "进行中" + (surface === "dashboard" ? 37 : 25));
      assert.equal(await text(".task-title"), surface === "dashboard" ? "A task 26" : "A task 1");
      if (surface === "dashboard") assert.equal(await groupLabels().then(groups => groups[0][0]), "甲项目");
      await evaluate('post({method:"ui/notifications/host-context-changed",params:{locale:"en"}})');
      await wait(async () => (await text("#refresh")).trim() === "Refresh", "host locale update");
      assert.equal(await inside(query("#previous-page") + ".getAttribute('aria-label')"), "Previous page");
      await click("#add-task");
      assert.equal(await text("#dialog-heading"), "Add task");
      await click("#dialog-close");
      await evaluate('projects[0].tasks.find(task => task.id === (dashboard ? "A26" : "A1")).title = "任务原文";');
      await click("#refresh");
      await wait(async () => (await text("#refresh-status")) === "Tasks refreshed.", "English refresh feedback");
      assert.ok((await inside("[...document.querySelectorAll('.task-title')].map(node => node.textContent)")).includes("任务原文"));
    }
  }
  for (const width of [1060, 420]) {
    await load("dashboard", width, 650, false);
    await evaluate(`projects[0].projectName = "较长的项目名称".repeat(12);
      projects[0].tasks.find(task => task.id === "A1").title = "较长的任务标题".repeat(12);`);
    await refresh();
    await verifyAttentionLayout();
    const card = query(attention("A/A1"));
    for (const line of [".attention-title", ".attention-meta"]) {
      assert.equal(await inside(`(() => {
        const node = ${card}.querySelector('${line}');
        const style = getComputedStyle(node);
        return node.scrollWidth > node.clientWidth && style.whiteSpace === "nowrap" &&
          style.textOverflow === "ellipsis" && node.title === node.textContent;
      })()`), true, line + " retains access to horizontally truncated text");
    }
    if (width === 420) {
      const positions = await inside(`[...document.querySelectorAll('.attention-task')]
        .map(card => [card.offsetLeft, card.offsetTop])`);
      assert.ok(positions.slice(1).every(([left, top], i) =>
        left === positions[0][0] && top > positions[i][1]), "narrow attention cards use one column");
    }
  }
  for (const surface of ["dashboard", "project"]) {
    for (const project of ["A", "B"]) {
      if (surface === "project" || project === "A") {
        await load(surface + "&materials=1&projectId=" + project, surface === "dashboard" ? 1060 : 320, 650);
      }
      if (surface === "dashboard") await selectProject(project);
      const row = `.task[data-key="${project}/${project}1"]`;
      const material = row + " .material-item";
      const source = material + ":first-child .material-source";
      const current = row + " .material-reference[data-current]";
      const previousActions = await evaluate("materialCalls.length");
      await wait(() => inside("Boolean(" + query(row) + ")"), surface + " " + project + " T001");
      assert.equal(await text(row + " .task-number"), "T001");
      await click(row + " .task-toggle");
      await wait(() => inside("!" + query(row + " .materials-section") + ".hidden"), project + " materials");
      assert.deepEqual(await inside(`[...document.querySelectorAll('${material} .material-label')].map(node => node.textContent)`),
        [`报告 ${project}.pdf`, "参考网页", `副本 ${project}.pdf`, "说明.md"]);
      assert.equal(await inside(query(row + " .materials-section") + ".nextElementSibling.classList.contains('history-section')"), true);
      assert.equal(await inside(query(row + " .history-section") + ".open"), false);
      const previousReads = await evaluate("historyCalls.length");
      await click(source + ":first-child");
      await wait(() => inside("document.activeElement === " + query(current)), "progress material focus");
      assert.equal(await text(current), `报告 ${project}.pdf`);
      assert.equal(await inside(query(current) + ".title"), `/合成 ${project}/报告 ${project}.pdf`);
      const progress = row + " .history-entries > li:first-child .history-entry";
      const original = row + " .history-entries > li:first-child .original-text";
      assert.match(await text(original), /^🧪 原文 报告 [AB]\.pdf\n参考网页\n副本 [AB]\.pdf/);
      assert.match(await text(original), /临时草稿：草稿  版\.pdf\n<img src=x>$/);
      assert.equal(await inside(`Boolean(${query(original)}.querySelector('img'))`), false);
      assert.equal(await inside(`Boolean(${query(progress)}?.open)`), true);
      await click(material + ":nth-child(3) .material-source");
      await wait(async () => (await text(current)) === `副本 ${project}.pdf`, "file URL material focus");
      assert.equal(await inside(query(current) + ".title"), `file:///合成%20${project}/副本%20${project}.pdf`);
      await click(material + ":nth-child(4) .material-source");
      await wait(async () => (await text(current)) === "说明.md", "relative material focus");
      assert.equal(await inside(query(current) + ".title"), "../报告/说明.md");
      await click(source + ":last-child");
      const handoff = row + " .history-entries > li:nth-child(2) .history-entry";
      await wait(() => inside(query(handoff) + ".contains(document.activeElement)"), "handoff material focus");
      assert.equal(await text(handoff + " .original-text"), `交接原文\n报告 ${project}.pdf`);
      assert.deepEqual(await evaluate(`historyCalls.slice(${previousReads})`), [
        [project, project + "1", "record", "same-origin-id"], [project, project + "1", "entry", "same-origin-id"],
      ]);
      assert.equal(await evaluate("materialCalls.length"), previousActions, "viewing materials never opens them");
      await click(handoff + " .material-reference");
      await wait(async () => (await text(handoff + " .material-status")) === "已发送打开请求。", "open handoff material");
      await click(original + " .material-reference:nth-of-type(2)");
      await wait(async () => (await text(progress + " .material-status")) === "已发送打开请求。", "open history URL");
      const firstMaterial = material + ":first-child";
      await evaluate('materialFailure = "此文件已移动、缺失或无法访问。"');
      await click(firstMaterial + " .material-label");
      const copy = firstMaterial + " .material-copy";
      await wait(() => inside("!" + query(copy) + ".hidden"), "unavailable file offers original path");
      const summaryStatus = firstMaterial + " .material-status";
      assert.equal(await text(summaryStatus), "此文件已移动、缺失或无法访问。");
      assert.equal(await inside("Boolean(" + query(source) + ")"), true);
      await evaluate('materialFailure = "无法复制原路径，可以手动选中并复制。"');
      await click(copy);
      const originalPath = firstMaterial + " .material-original-path";
      await wait(() => inside("!" + query(originalPath) + ".hidden"), "manual copy fallback");
      const path = `/合成 ${project}/报告 ${project}.pdf`;
      assert.equal(await inside(query(originalPath) + ".value"), path);
      await click(copy);
      await wait(async () => (await text(summaryStatus)) === "已复制原路径。", "copy retry");
      assert.equal(await inside(query(originalPath) + ".hidden"), true);
      await click(firstMaterial + " .material-label");
      await wait(async () => (await text(summaryStatus)) === "已发送打开请求。", "open retry");
      assert.deepEqual(await evaluate(`materialCalls.slice(${previousActions})`), [
        [project, "open", "entry", "body", path],
        [project, "open", "record", "body", `https://example.test/${project}?a=1#原值`],
        [project, "open", "record", "body", path],
        [project, "copy-path", "record", "body", path],
        [project, "copy-path", "record", "body", path],
        [project, "open", "record", "body", path],
      ]);
    }
  }

  const materialTask = '.task[data-key="A/A1"]';
  const progressHistory = materialTask + " .history-entries > li:first-child .history-entry";
  const materialSource = materialTask + " .material-item:first-child .material-source:first-child";
  const focusedReference = progressHistory + " .material-reference[data-current]";
  for (const [capability, enabled] of [["oldMaterialBackend", false], ["materialClient=dsh", false],
    ["materialClient=opencode", false], ["materialClient=dsh&materialTool&oldMaterialBackend", false],
    ["materialClient=dsh&materialTool", true], ["materialClient=opencode&materialTool", true]]) {
    await load("project&materials=1&" + capability, 320, 650);
    await click(materialTask + " .task-toggle");
    await wait(() => inside("Boolean(" + query(materialSource) + ")"), capability + " material sources");
    assert.equal(await inside(query(materialTask + " .material-label") + ".tagName"), enabled ? "BUTTON" : "SPAN", capability);
    await click(materialSource);
    await wait(() => inside("document.activeElement === " + query(focusedReference)), capability + " source remains focusable");
    assert.equal(await inside(query(focusedReference) + ".tagName"), enabled ? "BUTTON" : "SPAN", capability);
    assert.equal(await evaluate("materialCalls.length"), 0);
  }

  const directHandoff = materialTask + " .handoff";
  await click(directHandoff + " .original-toggle");
  const handoffBody = directHandoff + ' .material-reference[data-field="body"]';
  const handoffNext = directHandoff + ' .material-reference[data-field="nextStep"]';
  await wait(() => inside("Boolean(" + query(handoffNext) + ")"), "direct handoff body and next step");
  await click(handoffBody);
  await wait(async () => (await text(directHandoff + " .material-status")) === "已发送打开请求。", "direct handoff body opens");
  await click(handoffNext);
  await wait(() => evaluate("materialCalls.length === 2"), "direct handoff next step opens");
  assert.deepEqual(await evaluate("materialCalls"), [
    ["A", "open", "entry", "body", "/合成 A/报告 A.pdf"],
    ["A", "open", "entry", "nextStep", "../报告/说明.md"],
  ]);

  const historyPath = "/临时 A/草稿  版.pdf";
  const longRef = progressHistory + " .material-reference[title=" + JSON.stringify(historyPath) + "]";
  const historyCopy = progressHistory + " .material-copy";
  const historyInput = progressHistory + " .material-original-path";
  const historyStatus = progressHistory + " .material-status";
  assert.equal(await text(longRef), "草稿  版.pdf");
  assert.equal(await inside("getComputedStyle(" + query(longRef) + ").whiteSpace"), "pre-wrap");
  await inside(`(() => {
    const setTimer = window.setTimeout.bind(window);
    window.setTimeout = (callback, delay, ...args) => {
      window.materialDelay = delay;
      return setTimer(callback, delay, ...args);
    };
  })()`);
  await evaluate('materialHold = true; materialFailure = "此文件已移动、缺失或无法访问。"');
  await inside(query(longRef) + ".focus()");
  await click(longRef);
  await wait(() => evaluate("Boolean(resumeMaterial)"), "held material response");
  assert.equal(await inside("window.materialDelay"), 35_000);
  assert.equal(await inside("document.activeElement === " + query(longRef)), true);
  assert.equal(await inside(query(focusedReference) + '.getAttribute("aria-disabled")'), "true");
  await click(focusedReference);
  assert.equal(await evaluate("materialCalls.length"), 3);
  await evaluate("resumeMaterial()");
  await wait(() => inside("document.activeElement === " + query(historyCopy)), "failure copy reachable from long original");
  assert.equal(await text(historyStatus), "此文件已移动、缺失或无法访问。");
  assert.equal(await text(progressHistory + " .material-selected"), "草稿  版.pdf");
  assert.equal(await inside(query(focusedReference) + '.hasAttribute("aria-disabled")'), false);
  await evaluate('materialFailure = "无法复制原路径，可以手动选中并复制。"');
  await click(historyCopy);
  await wait(() => inside("document.activeElement === " + query(historyInput)), "manual history copy is focused");
  assert.deepEqual(await inside(`(() => { const input = ${query(historyInput)}; return [input.value, input.selectionStart, input.selectionEnd]; })()`),
    [historyPath, 0, historyPath.length]);
  assert.deepEqual(await evaluate("materialCalls.slice(2)"), [
    ["A", "open", "record", "body", historyPath], ["A", "copy-path", "record", "body", historyPath],
  ]);

  await load("dashboard&materials=1", 1060, 650, false);
  await click('#dashboard-project-rows tr:first-child [data-category="done"]');
  const archivedMaterial = '.task[data-key="A/A56"]';
  await click(archivedMaterial + " .task-toggle");
  await wait(() => inside("Boolean(" + query(archivedMaterial + " .material-label") + ")"), "archived material actions");
  await click(archivedMaterial + " .material-label");
  await wait(async () => (await text(archivedMaterial + " .material-status")) === "已发送打开请求。", "archived Dashboard opens material");

  async function selectDelayedSource(mode, scenario) {
    await load("project&materials=1&scenario=" + scenario, 320, 650);
    await click(materialTask + " .task-toggle");
    await wait(() => inside("Boolean(" + query(materialSource) + ")"), "materials for " + scenario);
    await evaluate("historyMode = " + JSON.stringify(mode));
    await click(materialSource);
  }
  for (const [scenario, toggle] of [
    ["close-task", materialTask + " .task-toggle"],
    ["close-history", materialTask + " .history-section > summary"],
    ["close-record", progressHistory + " > summary"],
  ]) {
    await selectDelayedSource("hold", scenario);
    await wait(() => evaluate("Boolean(resumeHistory)"), "held history response");
    await click(toggle);
    await evaluate("resumeHistory()");
    await wait(() => inside("!" + query(progressHistory + " .original-text") + ".hidden"), "delayed original text");
    assert.equal(await inside("Boolean(" + query(focusedReference) + ")"), false, scenario);
    assert.equal(await inside(query(progressHistory) + ".contains(document.activeElement)"), false, scenario);
  }
  await selectDelayedSource("fail", "retry");
  const retryHistory = progressHistory + " .original-retry";
  await wait(() => inside("!" + query(retryHistory) + ".hidden"), "failed original text");
  await click(retryHistory);
  await wait(() => inside("document.activeElement === " + query(focusedReference)), "source focus after retry");
  assert.equal(await text(focusedReference), "报告 A.pdf");

  await load("project&materials=1", 320, 650);
  const legacy = '.task[data-key="A/A2"]';
  await click(legacy + " .task-toggle");
  await wait(() => inside("!" + query(legacy + " .task-sections") + ".hidden"), "old host task details");
  assert.equal(await inside(query(legacy + " .materials-section") + ".hidden"), true);
  await click(legacy + " .history-section summary");
  await click(legacy + " .history-entry summary");
  const legacyOriginal = legacy + " .history-entry .original-text";
  await wait(() => inside("!" + query(legacyOriginal) + ".hidden"), "old host history text");
  assert.equal(await text(legacyOriginal), "旧宿主返回 `原始路径` <strong>纯文本</strong>");
  assert.equal(await inside(query("#check-updates") + ".hidden"), true);

  const targetVersion = "#update-results .target-version";
  const firstUpdateStatus = "#update-results .update-status";
  const lastSuccess = "#update-results .update-success";
  const waitForAuto = () => wait(() => evaluate("Boolean(resumeUpdateAuto)"), "pending automatic update check");
  const waitForFeedback = (message) => wait(async () => (await text("#update-feedback")) === message, message);
  const checked = () => inside(query("#update-auto") + ".checked");
  const updatePage = "#updates-view";
  const updateEntry = "#check-updates";
  const runUpdateCheck = "#run-update-check";
  await load("dashboard&updates=due", 1060, 650, false);
  await waitForAuto();
  assert.equal(await inside(query(updatePage) + ".hidden"), true);
  assert.equal(await text(updateEntry), "更新");
  await click("#tab-board");
  await click(updateEntry);
  assert.equal(await inside(query("#workspace") + ".hidden"), true);
  assert.equal(await inside("document.activeElement.id"), "update-heading");
  assert.equal(await text("#update-results .installed-version"), "gui-codex-v0.1.0");
  assert.equal(await text(targetVersion), "gui-codex-v0.2.0");
  assert.equal(await text(firstUpdateStatus), "有可用更新");
  assert.deepEqual(await inside("[...document.querySelectorAll('#update-results .update-status')].map(el => el.textContent)"),
    ["有可用更新", "固定版本或 Git 引用", "需要手动核对", "等待首次检查"]);
  assert.equal(await text("#update-results .update-component:nth-child(2) .update-error"), "当前安装固定在指定版本或 Git 引用。");
  assert.deepEqual(await inside("[...document.querySelectorAll('#update-results .update-success')].slice(0, 2).map(el => el.dateTime)"),
    ["2026-12-01T12:00:00Z", "2026-11-30T06:00:00Z"]);
  assert.equal(await text(lastSuccess), await inside('formatTime("2026-12-01T12:00:00Z")'));
  assert.equal(await inside("document.querySelectorAll('#updates-view a, #updates-view strong').length"), 0);
  assert.deepEqual(await evaluate("updateCalls"), [
    ["read_worklog_update_status", {}], ["run_worklog_update_check", {trigger: "auto"}],
  ]);
  await inside(`(() => {
    const setTimer = window.setTimeout.bind(window);
    window.setTimeout = (callback, delay, ...args) => {
      window.updateDelay = delay;
      return setTimer(callback, delay, ...args);
    };
  })()`);
  await click(runUpdateCheck);
  await waitForFeedback("已检查更新。");
  assert.equal(await inside("window.updateDelay"), 125_000);
  const previousSuccess = await text(lastSuccess);
  assert.equal(await inside(query(lastSuccess) + ".dateTime"), "2026-12-02T12:00:00Z");
  await evaluate("resumeUpdateAuto()");
  await evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))");
  assert.equal(await text(targetVersion), "gui-codex-v0.3.0");
  await evaluate('updateCheckMode = "failed"');
  await click(runUpdateCheck);
  await waitForFeedback("部分组件的最近一次检查失败。");
  assert.equal(await text(firstUpdateStatus), "上次检查失败");
  assert.equal(await text("#update-results .update-error"), "查询安装渠道失败（HTTP 503）。");
  assert.equal(await text(targetVersion), "gui-codex-v0.3.0");
  assert.equal(await text(lastSuccess), previousSuccess);
  assert.equal(await text("#update-results .update-previous dd"), "有可用更新");
  await evaluate('updateCheckMode = "allFailed"');
  await click(runUpdateCheck);
  await waitForFeedback("所有组件的最近一次检查失败。");
  await evaluate('updateCheckMode = "error"');
  await click(runUpdateCheck);
  await waitForFeedback("检查更新失败，请重试。");
  assert.equal(await text(targetVersion), "gui-codex-v0.3.0");
  await click("#return-from-updates");
  assert.equal(await text(updateEntry), "检查版本");
  assert.equal(await inside("document.activeElement.id"), "check-updates");
  assert.equal(await inside(query("#workspace") + ".hidden"), false);
  assert.equal(await inside(query("#tab-board") + '.getAttribute("aria-selected")'), "true");

  await load("project&updates=hold", 320, 650);
  assert.ok((await rowKeys()).length);
  await waitForFeedback("正在读取更新状态…");
  await evaluate("resumeUpdateStatus()");
  await waitForAuto();
  assert.equal(await text(targetVersion), "gui-codex-v0.2.0");
  assert.equal(await checked(), true);
  const firstTaskToggle = "#tasks .task:first-child .task-toggle";
  await click(firstTaskToggle);
  assert.equal(await inside(query(firstTaskToggle) + '.getAttribute("aria-expanded")'), "true");
  const viewport = query("#task-list-viewport");
  const scrollBeforeUpdates = await inside(`(${viewport}.scrollTop = 65, ${viewport}.scrollTop)`);
  assert.ok(scrollBeforeUpdates > 0);
  await click(updateEntry);
  await click("#updates-view .update-disclosure:first-of-type summary");
  assert.equal(await inside(query("#updates-view .update-disclosure:first-of-type") + ".open"), true);
  assert.equal(await inside("document.documentElement.scrollWidth"), 320);
  await click("#update-settings summary");
  await evaluate("updateSettingHold = true");
  await click("#update-auto");
  await waitForFeedback("正在保存自动检查设置…");
  assert.equal(await checked(), false);
  assert.equal(await inside(query("#update-auto") + ".disabled"), true);
  await wait(() => evaluate("Boolean(resumeUpdateSetting)"), "pending automatic setting save");
  await evaluate("resumeUpdateSetting()");
  await wait(() => inside("!" + query("#update-auto") + ".disabled"), "automatic setting updated");
  assert.deepEqual(await evaluate("updateCalls.slice(2)"), [
    ["set_worklog_update_auto", {enabled: false}], ["read_worklog_update_status", {}],
  ]);
  assert.equal(await checked(), false);
  await evaluate("resumeUpdateAuto()");
  await evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))");
  assert.equal(await checked(), false);
  assert.equal(await text(targetVersion), "gui-codex-v0.2.0");
  await click("#return-from-updates");
  assert.equal(await inside(query(firstTaskToggle) + '.getAttribute("aria-expanded")'), "true");
  assert.equal(await inside(viewport + ".scrollTop"), scrollBeforeUpdates);
  await evaluate("updateStatusHold = true");
  await click("#refresh");
  await wait(() => evaluate("updateCalls.length === 5"), "refresh read status");
  await wait(() => inside("!" + query("#refresh") + ".disabled"), "tasks refresh while status is suspended");
  await click(updateEntry);
  await click(runUpdateCheck);
  await waitForFeedback("已检查更新。");
  assert.equal(await checked(), false);
  assert.equal(await text(targetVersion), "gui-codex-v0.3.0");
  await evaluate("resumeUpdateStatus()");
  await evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))");
  assert.equal(await text(targetVersion), "gui-codex-v0.3.0");
  await evaluate("updateSettingFailure = true");
  await click("#update-auto");
  await waitForFeedback("无法保存自动检查设置，请重试。");
  assert.equal(await checked(), false);

  for (const scenario of ["empty", "disabled", "fresh"]) {
    await load("dashboard&updates=" + scenario, 1060, 650, false);
    await wait(() => inside("!" + query("#update-auto") + ".disabled"), "loaded update setting");
    assert.equal(await inside(query("#update-empty") + ".hidden"), scenario !== "empty");
    if (scenario === "empty") assert.equal(await text("#update-summary-label"), "未识别到安装");
    assert.deepEqual(await evaluate("updateCalls"), [["read_worklog_update_status", {}]]);
  }
  await load("project&updates=first", 320, 650);
  await waitForAuto();
  assert.equal(await text(firstUpdateStatus), "等待首次检查");
  assert.equal(await text("#update-summary-label"), "等待首次检查");
  await evaluate(`resumeUpdateAuto({state: "checked", auto_enabled: true, installations: [{
    component: "cli", installed_version: "v0.6.0", target_version: "v0.7.0",
    status: "update_available", last_success_at: "2026-12-02T12:00:00Z"
  }, {component: "dsh", installed_version: "0.2.1", status: "failed"}]})`);
  await wait(async () => (await text(firstUpdateStatus)) === "有可用更新", "automatic first result displayed");
  assert.equal(await text(targetVersion), "v0.7.0");
  assert.equal(await text("#update-summary-label"), "1 项可更新");
  assert.equal(await text("#update-feedback"), "部分组件的最近一次检查失败。");

  await load("dashboard&updates=due&receipt=disabled", 1060, 650, false);
  await waitForAuto();
  await evaluate('resumeUpdateAuto({state: "disabled", auto_enabled: false, installations: []})');
  await wait(async () => !(await checked()), "setting from disabled automatic receipt");
  assert.equal(await text(targetVersion), "gui-codex-v0.2.0");

  await load("dashboard&updates=recover", 1060, 650, false);
  await waitForFeedback("无法读取更新状态，请重试。");
  await click("#refresh");
  await wait(() => inside(query(targetVersion) + '?.textContent === "gui-codex-v0.2.0"'), "status recovery after refresh");
  assert.deepEqual(await evaluate("updateCalls"), [
    ["read_worklog_update_status", {}], ["read_worklog_update_status", {}],
  ]);

  for (const surface of ["dashboard", "project"]) {
    const detail = "#open-update-detail";
    const feedback = "#update-detail-feedback";
    await load(surface + "&updates=fresh&nativeUnavailable", 650, 650, false);
    await wait(() => inside("!" + query(feedback) + ".hidden"), "native component unavailable");
    assert.equal(await inside(query(detail) + ".hidden"), false);
    assert.equal(await text(firstUpdateStatus), "有可用更新");
    await load(surface + "&updates=fresh&nativeLaunchFailure", 650, 650, false);
    const versions = ".installed-version, .target-version";
    const shownVersions = () => inside(`Array.from(document.querySelectorAll("${versions}"), el => el.textContent)`);
    await wait(async () => (await shownVersions()).length > 0, "native component present and versions loaded");
    assert.equal(await inside(query(feedback) + ".hidden"), true);
    const expectedVersions = await shownVersions();
    await click(updateEntry);
    await click(detail);
    const detailCalls = 'updateCalls.filter(([name]) => name === "open_worklog_update_detail")';
    await wait(() => inside("!" + query(feedback) + ".hidden"), "installed native component failed to open");
    assert.equal(await text(feedback), "本机的 workLog 更新详情不可用。");
    assert.deepEqual(await shownVersions(), expectedVersions);
    await evaluate("updateDetailLaunchFails = false");
    await click(detail);
    await wait(() => inside(query(feedback) + ".hidden"), "native detail opens");
    assert.deepEqual(await evaluate(detailCalls), [
      ["open_worklog_update_detail", {}], ["open_worklog_update_detail", {}],
    ]);
    assert.deepEqual(await shownVersions(), expectedVersions);
    assert.equal(await text(firstUpdateStatus), "有可用更新");
  }

  for (const [surface, client] of [["dashboard", "dsh"], ["project", "opencode"]]) {
    await load(surface + "&updates=legacy&materialClient=" + client, 1060, 650, false);
    assert.deepEqual(await evaluate("updateCalls"), []);
    assert.equal(await inside(query("#update-auto-control") + ".hidden"), true);
    assert.equal(await inside(query("#open-update-detail") + ".hidden"), true);
    assert.equal(await text(updateEntry), "检查版本");
    await click(updateEntry);
    await waitForFeedback("已检查更新。");
    assert.deepEqual(await evaluate("updateCalls"), [["check_worklog_update", {component: "cli"}]]);
    assert.equal(await text("#update-results .installed-version"), "v0.6.0");
    assert.equal(await text(targetVersion), "v0.7.0");
    assert.equal(await text(firstUpdateStatus), "有可用更新");
    assert.equal(await inside("document.querySelectorAll('#updates-view a').length"), 0);
    await click("#return-from-updates");
    await click("#refresh");
    await wait(() => inside("!" + query("#refresh") + ".disabled"), "legacy task refresh");
    assert.deepEqual(await evaluate("updateCalls"), [["check_worklog_update", {component: "cli"}]]);
  }
  assert.deepEqual(exceptions, []);
  await load("dashboard&host=en-US&reportWithoutViewId&noDailySnapshots", 320, 550, false);
  assert.deepEqual(await inside("[...document.querySelectorAll('[role=tab]')].map(tab => tab.textContent)"),
    ["Overview", "Tasks", "Weekly report", "Daily report"]);
  await click("#tab-daily");
  assert.equal(await text("#daily-period"), "No snapshot");
  assert.deepEqual(await reportReadings("daily"), ["—", "—", "—", "—"]);
  assert.equal(await inside("document.querySelectorAll(" + JSON.stringify(dailyTasks + " .report-missing") + ").length"), 7);
  assert.equal(await text(dailyTasks + ":first-of-type .report-missing"), "No snapshot");
  const fitsNarrowPanel = () => inside("document.documentElement.scrollWidth <= window.innerWidth");
  assert.equal(await fitsNarrowPanel(), true);
  await inside(query(dailyTasks + ":nth-of-type(2)") + ".focus()");
  const narrowTip = query(dailyTasks + ":nth-of-type(2) .report-week-tip");
  assert.equal(await inside(`(() => {
    const tip = ${narrowTip};
    const bounds = tip.getBoundingClientRect();
    return getComputedStyle(tip).display === "block" && bounds.left >= 0 && bounds.right <= window.innerWidth;
  })()`), true);
  await openSettings("daily");
  assert.equal(await text("#daily-settings-heading"), "Daily report settings");
  assert.equal(await text("#daily-timezone option:first-child"), "Follow system");
  assert.equal(await text(settingsForm("daily") + " [type=submit]"), "Save settings");
  assert.equal(await fitsNarrowPanel(), true);
  assert.deepEqual(await evaluate("reportCalls.at(-1)"), ["read_worklog_report_settings", {group: "dailySnapshot"}]);
  await evaluate("reportSaveFailure = '无法保存日快照配置。请核对 config.json。';");
  await submitSettings("daily");
  await wait(async () => (await text("#daily-settings-error")) === "Could not save the daily snapshot settings. Check config.json.",
    "localized settings error");
  await evaluate("reportSaveFailure = null;");
  await submitSettings("daily");
  await wait(async () => !await hidden("#daily-settings-receipt"), "daily save without a Codex view ID");
  assert.deepEqual(await evaluate("reportCalls.at(-1)"), ["save_worklog_report_settings", {
    group: "dailySnapshot", settings: {hour: 0, minute: 0, timezone: "system"},
  }]);
  await load("dashboard&sandboxReports&reportWithoutViewId", 550, 650, false);
  assert.equal(await evaluate("document.querySelector('iframe').getAttribute('sandbox')"), "allow-scripts");
  assert.equal(await evaluate("document.querySelector('iframe').contentDocument === null"), true);
  await click("#tab-weekly");
  await openSettings("weekly");
  const sandboxWeeklySave = settingsForm("weekly") + " button[type=submit]";
  const mouseClick = async selector => {
    const point = await moveTo(selector);
    for (const type of ["mousePressed", "mouseReleased"]) {
      await call("Input.dispatchMouseEvent", {type, ...point, button: "left", clickCount: 1});
    }
  };
  await setField("#weekly-update-time", "");
  await mouseClick(sandboxWeeklySave);
  assert.equal(await field("#weekly-update-time", "validity.valueMissing"), true);
  assert.equal(await evaluate("reportCalls.filter(([tool]) => tool.startsWith('save_')).length"), 0);
  const weeklySaveReceipt = () => wait(async () => !await hidden("#weekly-settings-receipt"), "sandboxed weekly save with a pointer");
  await setField("#weekly-update-time", "23:05");
  await mouseClick(sandboxWeeklySave);
  await weeklySaveReceipt();
  assert.deepEqual(await evaluate("reportCalls.at(-1)"), ["save_worklog_report_settings", {
    group: "weeklySnapshot", settings: {enabled: true, weekday: 6, hour: 23, minute: 5, timezone: "system"},
  }]);
  await click("#tab-daily");
  await openSettings("daily");
  await setField("#daily-update-time", "06:14");
  await inside(query("#daily-update-time") + ".focus()");
  await call("Input.dispatchKeyEvent", { ...enter, type: "keyDown", text: "\r" });
  await call("Input.dispatchKeyEvent", { ...enter, type: "keyUp" });
  await wait(async () => !await hidden("#daily-settings-receipt"), "sandboxed daily save with Enter");
  assert.deepEqual(await evaluate("reportCalls.at(-1)"), ["save_worklog_report_settings", {
    group: "dailySnapshot", settings: {hour: 6, minute: 14, timezone: "system"},
  }]);

  await load("project", 320, 550);
  assert.equal(await hidden("#dashboard-nav"), true);
  assert.deepEqual(await evaluate("reportCalls"), []);

  console.log("PASS Dashboard 与项目侧栏 Chromium 更新检查、资料打开、原路径复制、回源、工作台、日报、周报及统计设置、归档和阻塞下钻、分页与筛选。");
} finally {
  clearTimeout(timeout);
  browser.kill();
  await browserExited;
  rmSync(directory, { recursive: true, force: true });
}
