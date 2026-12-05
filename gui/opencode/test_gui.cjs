const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { test } = require("node:test");

function element(tag) {
  const node = {
    tag, style: {}, dataset: {}, children: [],
    setAttribute() {}, addEventListener() {},
    append(...children) { this.children.push(...children); for (const child of children) child.parent = this; },
    remove() { this.parent.children = this.parent.children.filter((child) => child !== this); },
  };
  if (tag === "iframe") node.contentWindow = { messages: [], postMessage(message) { this.messages.push(message); } };
  return node;
}

function setup(assetReply, onBridgeProcess, useBackend = false) {
  let session;
  let updateSession;
  let cleanup;
  let insideEffect = false;
  const listeners = new Set();
  const registered = new Map();
  const sdk = {
    Command: "command", MenuItem: "menu", Panel: "panel", TitlebarItem: "titlebar",
    Ipc: { define: (value) => value }, Plugin: { define: (value) => value },
  };
  const module = { exports: {} };
  vm.runInNewContext(fs.readFileSync(`${__dirname}/gui-experimental.cjs`, "utf8"), {
    require: (id) => {
      if (id === "@opencode/plugin/gui") return sdk;
      if (assetReply && id === "node:fs/promises") return {
        ...require(id), readFile: async () => JSON.stringify({ runtimeBatch: "worklog-schema5-v10" }),
      };
      if (id === "effect") return { Schema: {} };
      if (assetReply && id === "node:child_process") {
        return { execFile: (_command, args, options, callback) => {
          if (onBridgeProcess && args[1].endsWith("/panel_bridge.py")) {
            return { stdin: { on() {}, end(input) {
              const result = onBridgeProcess(JSON.parse(input), options);
              queueMicrotask(() => callback(null, JSON.stringify(result ?? {})));
            } } };
          }
          assert.match(args[1], /\/\.agents\/skills\/worklog\/scripts\/panel_assets\.py$/);
          queueMicrotask(() => callback(null, JSON.stringify(assetReply)));
          return { stdin: { on() {}, end() {} } };
        } };
      }
      if (id !== "solid-js") return require(id);
      return {
        createEffect: (run) => {
          if (insideEffect) return run();
          updateSession = () => {
            cleanup?.();
            cleanup = undefined;
            insideEffect = true;
            try { run(); } finally { insideEffect = false; }
          };
          updateSession();
        },
        onCleanup: (dispose) => { cleanup = dispose; },
      };
    },
    module, navigator: { languages: ["en-US"] }, document: { createElement: element },
    window: {
      addEventListener: (_, listener) => listeners.add(listener),
      removeEventListener: (_, listener) => listeners.delete(listener),
    },
  });
  let dashboard;
  const calls = [];
  const bridge = {
    load: async () => JSON.stringify({ html: "<head></head>", config: { version: 2 } }),
    call: (payload) => new Promise((resolve) => calls.push({
      ...JSON.parse(payload), settle: (data = {}) => resolve(JSON.stringify({ content: [], structuredContent: data })),
    })),
  };
  let backend;
  if (assetReply) {
    module.exports.default.main({
      id: "worklog-opencode-gui", provide: (_contract, handlers) => { backend = handlers; },
    });
  }
  module.exports.default.setup({
    id: "worklog-opencode-gui", app: { platform: "desktop", version: "2.4.1" },
    main: () => useBackend ? backend : bridge, add: (registry, definition) => registered.set(registry, definition),
    t: (key) => key, appearance: { mode: () => "dark" }, locale: { locale: () => "zh-Hans" },
    dialogs: { open: (render) => { dashboard = render({ close: () => {} }); } },
    sessions: { current: () => session },
  });
  return {
    backend, calls, registered, get session() { return session; },
    get dashboard() { return dashboard; },
    change: (next) => { session = next; updateSession?.(); },
    setSession: (next) => { session = next; },
    send: (frame, message, origin = "null") => {
      for (const listener of listeners) listener({
        source: frame.contentWindow, origin, data: { jsonrpc: "2.0", ...message },
      });
    },
  };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
const initialize = { id: 1, method: "ui/initialize" };
const taskWrite = (id, operation) => ({
  id, method: "tools/call", params: {
    name: "mutate_worklog_task", arguments: { command: "task-set-priority", request: { operation_id: operation } },
  },
});
const fixture = (suffix) => ({ id: `session-${suffix}`, directory: `/projects/${suffix}`, server: { builtin: true } });
const materialAction = (id, args = {}) => ({
  id, method: "tools/call", params: {
    name: "access_worklog_material", arguments: { action: "open", dataGeneration: "generation-A", taskId: "uuid-A",
      source: "record", recordId: "record-A", field: "body", start: 2, end: 22, ...args },
  },
});

test("Dashboard 启动无需聊天，向 iframe 传递会话无关的全局工具调用", async () => {
  const host = setup();
  assert.equal(host.session, undefined);
  host.registered.get("titlebar")().run();
  await tick();
  const frame = host.dashboard.children[1].children[1];
  host.send(frame, initialize);
  host.send(frame, { method: "ui/notifications/initialized" });
  assert.equal(frame.contentWindow.messages[0].result.hostContext.locale, "zh-Hans");
  assert.ok(frame.contentWindow.messages[0].result.hostContext.worklogTools.includes("access_worklog_material"));
  assert.equal(host.calls[0].name, "open_worklog_dashboard");
  assert.equal(host.calls[0].directory, null);
  assert.equal(host.calls[0].sessionId, null);
  host.calls[0].settle({ state: "ready" });
  await tick();
  assert.equal(frame.contentWindow.messages[1].method, "ui/notifications/tool-result");
  const material = materialAction(2, { projectId: "project-A" });
  host.send(frame, material);
  assert.deepEqual(host.calls[1].arguments, material.params.arguments);
  assert.equal(host.calls[1].sessionId, null);
  host.calls[1].settle({ state: "unavailable", code: "material_file_unavailable" });
  await tick();
  assert.equal(frame.contentWindow.messages[2].result.structuredContent.code, "material_file_unavailable");
  const copy = materialAction(3, { projectId: "project-A", action: "copy-path" });
  host.send(frame, copy);
  assert.deepEqual(host.calls[2].arguments, copy.params.arguments);
  host.calls[2].settle({ state: "copied" });
  await tick();
  assert.equal(frame.contentWindow.messages[3].result.structuredContent.state, "copied");
});

test("旧版公共 Skill 的 GUI 资源不能被新版插件当作本期 Dashboard 加载", async () => {
  const oldAssets = { html: "<head></head>", config: { version: 1 } };
  const current = { html: "<head></head>", config: { version: 2 } };
  assert.deepEqual(JSON.parse(await setup(oldAssets).backend.load("dashboard")),
    { code: "shared_resources_incompatible" });
  const { reportSettingsViewId, ...dashboard } = JSON.parse(await setup(current).backend.load("dashboard"));
  assert.ok(reportSettingsViewId);
  assert.deepEqual(dashboard, current);
});

test("报表设置在 OpenCode 宿主校验 Dashboard 绑定", async () => {
  const name = "read_worklog_report_settings";
  const calls = [];
  const assets = { html: "<head></head>", config: { version: 2 } };
  const { backend } = setup(assets, request => calls.push(request));
  const dashboard = JSON.parse(await backend.load("dashboard"));
  const project = JSON.parse(await backend.load("project"));
  assert.equal(project.reportSettingsViewId, undefined);
  const request = { surface: "dashboard", sessionId: null, directory: null, name, arguments: { group: "dailySnapshot" } };
  const call = async payload => JSON.parse(await backend.call(JSON.stringify(payload)));
  assert.equal((await call(request)).structuredContent.code, "stale_view");
  const authorized = { ...request, reportSettingsViewId: dashboard.reportSettingsViewId };
  assert.equal((await call({ ...authorized, surface: "project", sessionId: "project-thread" }))
    .structuredContent.code, "dashboard_required");
  assert.equal(calls.length, 0);
  await call(authorized);
  assert.deepEqual(calls, [{ runtimeBatch: "worklog-schema5-v10", client: "opencode", ...request }]);
});

test("Dashboard iframe 的设置请求携带主进程签发的绑定", async () => {
  const assets = { html: "<head></head>", config: { version: 2 } };
  const name = "read_worklog_report_settings";
  const expected = { state: "ready", group: "dailySnapshot", settings: { hour: 0, minute: 0, timezone: "system" } };
  const calls = [];
  const host = setup(assets, request => {
    calls.push(request);
    return { content: [], structuredContent: expected };
  }, true);
  host.registered.get("titlebar")().run();
  await tick();
  const frame = host.dashboard.children[1].children[1];
  const request = { id: 2, method: "tools/call", params: { name, arguments: { group: "dailySnapshot" } } };
  host.send(frame, initialize);
  host.send(frame, request);
  await tick();
  assert.equal(calls.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(frame.contentWindow.messages.at(-1).result.structuredContent)), expected);

  host.change(fixture("a"));
  const project = host.registered.get("panel").render({ get session() { return host.session; } });
  await tick();
  const projectFrame = project.children[1];
  host.send(projectFrame, initialize);
  host.send(projectFrame, request);
  await tick();
  assert.equal(projectFrame.contentWindow.messages.at(-1).result.structuredContent.code, "dashboard_required");
  assert.equal(calls.length, 1);
});

test("两个面板公开相同的更新工具，旧侧栏拒绝新请求", async () => {
  const operations = [
    ["read_worklog_update_status", {}], ["run_worklog_update_check", { trigger: "auto" }],
    ["run_worklog_update_check", { trigger: "manual" }], ["set_worklog_update_auto", { enabled: false }],
    ["open_worklog_update_detail", {}],
  ];
  for (const surface of ["dashboard", "project"]) {
    const host = setup();
    let frame;
    if (surface === "dashboard") {
      host.registered.get("titlebar")().run();
      await tick();
      frame = host.dashboard.children[1].children[1];
    } else {
      host.change(fixture("a"));
      const view = host.registered.get("panel").render({ get session() { return host.session; } });
      await tick();
      frame = view.children[1];
    }
    host.send(frame, initialize);
    const tools = frame.contentWindow.messages[0].result.hostContext.worklogTools;
    for (const [index, [name, args]] of operations.entries()) {
      assert.ok(tools.includes(name));
      host.send(frame, { id: index + 2, method: "tools/call", params: { name, arguments: args } });
      const { settle, ...payload } = host.calls.at(-1);
      assert.deepEqual(payload, { surface, name, arguments: args,
        sessionId: host.session?.id ?? null, directory: host.session?.directory ?? null });
      settle({ state: "ready" });
    }
    await tick();
    assert.equal(host.calls.length, operations.length);
    const statusName = operations[0][0];
    host.send(frame, { id: 10, method: "tools/call", params: { name: statusName, arguments: null } });
    assert.equal(frame.contentWindow.messages.at(-1).error.code, -32602);
    assert.equal(host.calls.length, operations.length);
    host.send(frame, { id: 11, method: "tools/call", params: { name: statusName } });
    const statusCall = host.calls.at(-1);
    assert.deepEqual(statusCall.arguments, {});
    statusCall.settle({ state: "ready" });
    await tick();
    if (surface === "project") {
      host.setSession(fixture("b"));
      for (const [index, [name, args]] of operations.entries()) {
        host.send(frame, { id: index + 6, method: "tools/call", params: { name, arguments: args } });
        assert.equal(frame.contentWindow.messages.at(-1).result.structuredContent.code, "stale_view");
      }
      assert.equal(host.calls.length, operations.length + 1);
    }
  }
});

test("只有共用检查领取较长的 Python 调用时限", async () => {
  const observed = [];
  const { backend } = setup({}, (request, { timeout }) => observed.push([request.name, timeout]));
  for (const [name, args] of [
    ["run_worklog_update_check", { trigger: "auto" }],
    ["run_worklog_update_check", { trigger: "manual" }],
    ["read_worklog_update_status", {}], ["open_worklog_dashboard", {}], ["check_worklog_update", { component: "cli" }],
  ]) {
    await backend.call(JSON.stringify({ surface: "dashboard", name, arguments: args }));
  }
  assert.deepEqual(observed, [
    ["run_worklog_update_check", 120_000], ["run_worklog_update_check", 120_000],
    ["read_worklog_update_status", 30_000], ["open_worklog_dashboard", 30_000], ["check_worklog_update", 30_000],
  ]);
});

test("项目操作在提交时绑定，旧面板拒绝新请求且结果不会传给新面板", async () => {
  const host = setup();
  host.change(fixture("a"));
  const view = host.registered.get("panel").render({ get session() { return host.session; } });
  await tick();
  const frameA = view.children[1];
  host.send(frameA, initialize, "https://unexpected.test");
  assert.equal(frameA.contentWindow.messages.length, 0);
  host.send(frameA, initialize);
  host.send(frameA, taskWrite(2, "a"));
  assert.equal(host.calls[0].directory, "/projects/a");
  assert.equal(host.calls[0].sessionId, "session-a");
  host.send(frameA, materialAction(4));
  assert.equal(host.calls[1].directory, "/projects/a");
  assert.equal(host.calls[1].sessionId, "session-a");
  host.setSession(fixture("b"));
  host.send(frameA, taskWrite(3, "too-late"));
  assert.equal(frameA.contentWindow.messages[1].result.structuredContent.code, "stale_view");
  host.send(frameA, materialAction(5, { action: "copy-path" }));
  assert.equal(frameA.contentWindow.messages[2].result.structuredContent.code, "stale_view");
  host.change(host.session);
  await tick();
  const frameB = view.children[1];
  host.send(frameB, initialize);
  host.send(frameB, taskWrite(2, "b"));
  assert.equal(host.calls[2].directory, "/projects/b");
  assert.equal(host.calls[2].sessionId, "session-b");
  host.calls[0].settle({ project: "a" });
  host.calls[1].settle({ state: "opened" });
  await tick();
  assert.equal(frameB.contentWindow.messages.length, 1);
  host.calls[2].settle({ project: "b" });
  await tick();
  assert.equal(frameB.contentWindow.messages[1].result.structuredContent.project, "b");
});
