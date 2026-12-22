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

function setup(assetReply, onBridgeProcess, useBackend = false, directoryState = {}, parentEnvironment = process.env) {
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
  const guiSource = fs.readFileSync(`${__dirname}/gui-experimental.cjs`, "utf8");
  vm.runInNewContext(`${guiSource}\nmodule.runtime = { adapterEnvironment, runtimeBatch, skillRoot };`, {
    require: (id) => {
      if (id === "@opencode/plugin/gui") return sdk;
      if (id === "node:process") return { env: parentEnvironment };
      if (id === "node:path" && !assetReply) return {};
      if (assetReply && id === "node:fs/promises") return {
        ...require(id), readFile: async () => JSON.stringify({ runtimeBatch: "worklog-schema5-v11" }),
        realpath: async path => directoryState[path]?.canonical ?? path,
        stat: async path => ({ dev: 1n, ino: directoryState[path]?.deviceFile ?? 2n, isDirectory: () => true }),
      };
      if (id === "effect") return { Schema: {} };
      if (assetReply && id === "node:child_process") {
        return { execFile: (_command, args, options, callback) => {
          if (args[1].endsWith("/panel_bridge.py")) {
            return { stdin: { on() {}, end(input) {
              const request = JSON.parse(input);
              const lifecycle = request.name.startsWith("worklog_panel_");
              const result = lifecycle ? { structuredContent: { state: "ready" } } : onBridgeProcess?.(request, options);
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
  const snapshots = new Map();
  const closed = [];
  let viewSequence = 0;
  const bridge = {
    load: async (payload) => {
      const { surface, sessionId, directory } = JSON.parse(payload);
      const hostViewId = surface === "project" ? `view-${viewSequence++}` : undefined;
      if (hostViewId) snapshots.set(hostViewId, { sessionId, directory });
      return JSON.stringify({ html: "<head></head>", config: { version: 2 }, hostViewId });
    },
    close: async (id) => { closed.push(id); snapshots.delete(id); return "{}"; },
    call: (payload) => new Promise((resolve) => {
      const { hostViewId, ...request } = JSON.parse(payload);
      calls.push({ ...request, ...(snapshots.get(hostViewId) ?? { sessionId: null, directory: null }),
        settle: (data = {}) => resolve(JSON.stringify({ content: [], structuredContent: data })) });
    }),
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
    backend, calls, closed, registered, runtime: module.runtime, get session() { return session; },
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
const opening = (surface, active = null) => JSON.stringify({ surface,
  sessionId: active?.id ?? null, directory: active?.directory ?? null });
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
  assert.deepEqual(JSON.parse(await setup(oldAssets).backend.load(opening("dashboard"))),
    { code: "shared_resources_incompatible" });
  const { reportSettingsViewId, hostViewId, ...dashboard } = JSON.parse(await setup(current).backend.load(opening("dashboard")));
  assert.ok(reportSettingsViewId);
  assert.ok(hostViewId);
  assert.deepEqual(dashboard, current);
});

test("报表设置在 OpenCode 宿主校验 Dashboard 绑定", async () => {
  const name = "read_worklog_report_settings";
  const calls = [];
  const assets = { html: "<head></head>", config: { version: 2 } };
  const { backend } = setup(assets, request => calls.push(request));
  const dashboard = JSON.parse(await backend.load(opening("dashboard")));
  const project = JSON.parse(await backend.load(opening("project", fixture("a"))));
  assert.equal(project.reportSettingsViewId, undefined);
  const request = { surface: "dashboard", sessionId: null, directory: null, name, arguments: { group: "dailySnapshot" } };
  const call = async payload => JSON.parse(await backend.call(JSON.stringify(payload)));
  assert.equal((await call(request)).structuredContent.code, "stale_view");
  const authorized = { ...request, hostViewId: dashboard.hostViewId, reportSettingsViewId: dashboard.reportSettingsViewId };
  assert.equal((await call({ ...authorized, surface: "project", sessionId: "project-thread" }))
    .structuredContent.code, "dashboard_required");
  assert.equal(calls.length, 0);
  await call(authorized);
  assert.deepEqual(calls, [{ runtimeBatch: "worklog-schema5-v11", client: "opencode",
    surface: "dashboard", directory: null, panelViewId: dashboard.hostViewId, name, arguments: request.arguments }]);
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

test("两个面板公开相同的更新工具，聊天切换仍使用原面板", async () => {
  const operations = [
    ["read_worklog_update_status", {}], ["run_worklog_update_check", { trigger: "auto" }],
    ["run_worklog_update_check", { trigger: "manual" }], ["set_worklog_update_auto", { enabled: false }],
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
        assert.equal(host.calls.at(-1).directory, "/projects/a");
        host.calls.at(-1).settle({ state: "ready" });
      }
      assert.equal(host.calls.length, operations.length * 2 + 1);
    }
  }
});

test("更新检查及合成测试各自使用较长的 Python 调用时限", async () => {
  const observed = [];
  const { backend } = setup({ html: "<head></head>", config: { version: 2 } },
    (request, { timeout }) => observed.push([request.name, timeout]));
  const { hostViewId } = JSON.parse(await backend.load(opening("dashboard")));
  for (const [name, args] of [
    ["run_worklog_update_check", { trigger: "auto" }],
    ["run_worklog_update_check", { trigger: "manual" }],
    ["test_worklog_memory_backend", { selection: { backend: "codex", model: null } }],
    ["read_worklog_update_status", {}], ["open_worklog_dashboard", {}], ["check_worklog_update", { component: "cli" }],
  ]) {
    await backend.call(JSON.stringify({ surface: "dashboard", hostViewId, name, arguments: args }));
  }
  assert.deepEqual(observed, [
    ["run_worklog_update_check", 120_000], ["run_worklog_update_check", 120_000],
    ["test_worklog_memory_backend", 330_000], ["read_worklog_update_status", 30_000], ["open_worklog_dashboard", 30_000], ["check_worklog_update", 30_000],
  ]);
});

test("聊天目录变化后，已打开侧栏的保存与读取仍使用原目录", async () => {
  const host = setup();
  const session = fixture("a");
  host.setSession(session);
  const view = host.registered.get("panel").render({ get session() { return session; } });
  await tick();
  const frame = view.children[1];
  host.send(frame, initialize, "https://unexpected.test");
  assert.equal(frame.contentWindow.messages.length, 0);
  host.send(frame, initialize);
  session.directory = "/projects/b";
  host.setSession(fixture("b"));
  host.send(frame, taskWrite(2, "saved-in-a"));
  host.send(frame, materialAction(4));
  assert.deepEqual(host.calls.map(call => call.directory), ["/projects/a", "/projects/a"]);
  host.calls[0].settle({ project: "a" });
  host.calls[1].settle({ state: "opened" });
  await tick();
  assert.equal(frame.contentWindow.messages[1].result.structuredContent.project, "a");
});

test("主进程把固定目录和视图交给共享桥，并清除继承的聊天标识", async () => {
  const calls = [];
  const parent = { PATH: "/isolated/bin", DSH_PTY_SESSION_ID: "terminal-session", DSH_SESSION_ID: "dsh-session",
    DSH_SHELL: "1", CODEX_THREAD_ID: "codex-session", OPENCODE_SESSION_ID: "other-opencode",
    ANTIGRAVITY_CONVERSATION_ID: "agy" };
  const { backend } = setup({ html: "<head></head>", config: { version: 2 } },
    (request, options) => calls.push({ request, env: options.env }), false,
    { "/projects/a": { canonical: "/physical/a" } }, parent);
  const project = JSON.parse(await backend.load(opening("project", fixture("a"))));
  const fakeInput = { surface: "project", name: "mutate_worklog_task", hostViewId: project.hostViewId,
    sessionId: "fake-session", directory: "/projects/b", panelViewId: "forged", arguments: {} };
  await backend.call(JSON.stringify(fakeInput));
  assert.equal(calls[0].request.directory, "/physical/a");
  assert.equal(calls[0].request.panelViewId, project.hostViewId);
  assert.equal(calls[0].request.sessionId, undefined);
  assert.deepEqual({ ...calls[0].env }, { PATH: "/isolated/bin" });
});
test("项目侧栏 renderer 无需 Node.js 路径模块即可开启原生会话", async () => {
  const host = setup();
  host.change(fixture("a"));
  const view = host.registered.get("panel").render({ get session() { return host.session; } });
  await tick();
  const frame = view.children[1];
  host.send(frame, initialize);
  host.send(frame, { method: "ui/notifications/initialized" });
  assert.equal(host.calls[0].name, "open_worklog_codex_panel");
  assert.equal(host.calls[0].directory, "/projects/a");
});


test("关闭侧栏后立即撤销视图，不等已经发出的请求完成", async () => {
  const host = setup();
  host.change(fixture("a"));
  const view = host.registered.get("panel").render({ get session() { return host.session; } });
  await tick();
  const a = view.children[1];
  host.send(a, initialize);
  host.send(a, taskWrite(2, "issued-in-a"));
  host.send(a, materialAction(3));
  assert.equal(host.calls.length, 2);
  host.change(fixture("b"));
  await tick();
  const b = view.children[1];
  host.send(a, taskWrite(4, "after-leaving-a"));
  assert.equal(host.calls.length, 2);
  assert.deepEqual(host.closed, ["view-0"]);
  host.calls[0].settle({ project: "a" });
  await tick();
  assert.deepEqual(host.closed, ["view-0"]);
  host.calls[1].settle({ project: "a" });
  await tick();
  assert.deepEqual(host.closed, ["view-0"]);
  assert.deepEqual(b.contentWindow.messages, []);
});
