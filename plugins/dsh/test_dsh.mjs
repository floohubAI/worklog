import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, realpath, rm, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { pathToFileURL } from "node:url";
import { runInNewContext } from "node:vm";

async function writeSkill(skill, version, contract) {
  await mkdir(join(skill, "scripts"), { recursive: true });
  await writeFile(join(skill, "SKILL.md"), "---\nname: worklog\ndescription: Synthetic test.\n---\n\nWorklog.\n");
  await writeFile(join(skill, "gui-resource.json"), JSON.stringify({ version: contract }));
  await writeFile(join(skill, "scripts", "release-version.json"), JSON.stringify({ version, runtimeBatch: "worklog-schema5-v10" }));
  await writeFile(join(skill, "scripts", "worklog.py"), "# fixture\n");
  await writeFile(join(skill, "scripts", "panel_assets.py"), `
import json, sys
from pathlib import Path
assert sys.argv[1] == "--skill"
assert sys.argv[3] == "--surface"
config = json.loads((Path(sys.argv[2]) / "gui-resource.json").read_text())
print(json.dumps({"html": sys.argv[4], "config": config}))
`);
  await writeFile(join(skill, "scripts", "panel_bridge.py"), `
import json, sys
from pathlib import Path
request = json.load(sys.stdin)
receipt = {"state": "ready", "payload": request, "skillRoot": str(Path(__file__).parent.parent)}
print(json.dumps({"content": [], "structuredContent": receipt}))
`);
}

async function hostWithSkill(t, publicContract, publicMissingAssetReader = false) {
  const temporary = await mkdtemp(join(tmpdir(), "worklog-dsh-test-"));
  t.after(() => rm(temporary, { recursive: true, force: true }));
  const previousHome = process.env.HOME;
  process.env.HOME = temporary;
  t.after(() => {
    if (previousHome === undefined) delete process.env.HOME;
    else process.env.HOME = previousHome;
  });
  const bundled = join(temporary, "skills", "worklog");
  const shared = join(temporary, ".agents", "skills", "worklog");
  await writeSkill(bundled, "v0.7.0", 2);
  if (publicContract !== null) await writeSkill(shared, "v0.7.1", publicContract);
  if (publicMissingAssetReader) await unlink(join(shared, "scripts", "panel_assets.py"));
  const host = await readFile(new URL("./host.mjs", import.meta.url), "utf8");
  await writeFile(join(temporary, "host.mjs"), host.replace('"node:child_process"', '"./observed-spawn.mjs"'));
  await writeFile(join(temporary, "observed-spawn.mjs"), `
import { spawn as childSpawn } from "node:child_process";
export const processes = [];
export function spawn(command, args, options) {
  processes.push({ args, timeout: options.timeout });
  return childSpawn(command, args, options);
}
`);
  const { processes } = await import(pathToFileURL(join(temporary, "observed-spawn.mjs")));
  await mkdir(join(temporary, "A"));
  await mkdir(join(temporary, "B"));
  const routes = new Map();
  const sessions = new Map([["a", join(temporary, "A")], ["b", join(temporary, "B")]]);
  const { apply } = await import(pathToFileURL(join(temporary, "host.mjs")));
  let registeredSkill;
  let winningSkill;
  let cleanup;
  const events = new Map();
  await apply({
    skills: {
      register(entry) { registeredSkill = entry; },
      async list() { return winningSkill ? [winningSkill] : []; },
    },
    on(name, callback) { events.set(name, callback); },
    effect(setup) { cleanup = setup(); },
    sessions: { get(id) { return sessions.has(id) ? { id } : undefined; } },
    workingDirectory: { get(session) { return sessions.get(session.id); } },
    connection: { fetch: { register(route) { routes.set(route.path, route); } } },
  });
  async function call(leaf, data) {
    const path = "/api/worklog-dsh/" + leaf;
    const response = await routes.get(path).fetch(new Request("https://test.invalid" + path, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data),
    }));
    return response.json();
  }
  return { bundled, shared, sessions, call, registeredSkill, events, cleanup, processes,
    setWinningSkill(skill) { winningSkill = skill; },
  };
}

test("DSH 宿主注册包内 Skill，并冻结会话的项目目录", async t => {
  const { bundled, sessions, call, registeredSkill, processes } = await hostWithSkill(t, null);
  assert.equal(registeredSkill.name, "worklog");
  assert.deepEqual(registeredSkill.resourceBase, { kind: "directory", path: await realpath(bundled) });

  const a = await call("assets", { surface: "project", sessionId: "a" });
  const b = await call("assets", { surface: "project", sessionId: "b" });
  const dashboard = await call("assets", { surface: "dashboard", sessionId: null });
  assert.equal(a.html, "project");
  assert.equal(dashboard.html, "dashboard");
  assert.equal(dashboard.runtime.reason, "public_missing");
  assert.equal(dashboard.binding.directory, null);
  for (const assets of [a, dashboard]) assert.ok(assets.worklogTools.includes("access_worklog_material"));
  assert.match(a.binding.directory, /\/A$/);
  assert.match(b.binding.directory, /\/B$/);
  assert.equal((await call("assets", { surface: "project", sessionId: "unknown" })).code, "stale_view");

  const request = { name: "mutate_worklog_task", arguments: { command: "task-set-priority",
    request: { expected_revision: 1, task_id: "uuid-A" } } };
  const saved = await call("tool", { ...request, binding: a.binding });
  assert.deepEqual(saved.structuredContent.payload, { runtimeBatch: "worklog-schema5-v10", client: "dsh", ...a.binding, ...request });
  const unsafeTool = await call("tool", { ...request, binding: a.binding, name: "shell" });
  assert.equal(unsafeTool.structuredContent.code, "invalid_input");

  const material = { name: "access_worklog_material", arguments: {
    action: "open", dataGeneration: "generation-A", taskId: "uuid-A",
    source: "record", recordId: "record-A", field: "body", start: 2, end: 22,
  } };
  for (const binding of [a.binding, dashboard.binding]) {
    const args = binding.surface === "dashboard" ? { ...material.arguments, projectId: "project-A" } : material.arguments;
    const received = await call("tool", { ...material, arguments: args, binding });
    assert.deepEqual(received.structuredContent.payload, { runtimeBatch: "worklog-schema5-v10", client: "dsh", ...binding, name: material.name, arguments: args });
  }
  const report = { name: "save_worklog_report_settings", arguments: { group: "dailySnapshot",
    settings: { hour: 0, minute: 0, timezone: "system" } } };
  assert.ok(dashboard.worklogTools.includes(report.name));
  assert.ok(!a.worklogTools.includes(report.name));
  const beforeReport = processes.length;
  const sidebarReport = await call("tool", { ...report, binding: a.binding });
  assert.equal(sidebarReport.structuredContent.code, "dashboard_required");
  const { reportSettingsViewId, ...unbound } = dashboard.binding;
  assert.ok(reportSettingsViewId);
  assert.equal((await call("tool", { ...report, binding: unbound })).structuredContent.code, "stale_view");
  assert.equal(processes.length, beforeReport);
  const reportResult = await call("tool", { ...report, binding: dashboard.binding });
  assert.deepEqual(reportResult.structuredContent.payload, { runtimeBatch: "worklog-schema5-v10", client: "dsh", ...dashboard.binding, ...report });

  const updateTools = [
    ["read_worklog_update_status", {}], ["run_worklog_update_check", { trigger: "auto" }],
    ["run_worklog_update_check", { trigger: "manual" }], ["set_worklog_update_auto", { enabled: false }],
    ["open_worklog_update_detail", {}],
  ];
  for (const { binding, worklogTools } of [a, dashboard]) {
    for (const [name, args] of updateTools) {
      assert.ok(worklogTools.includes(name));
      const received = await call("tool", { name, arguments: args, binding });
      assert.deepEqual(received.structuredContent.payload, { runtimeBatch: "worklog-schema5-v10", client: "dsh", ...binding, name, arguments: args });
      assert.equal(processes.at(-1).timeout, name === "run_worklog_update_check" ? 120_000 : 30_000);
    }
    await call("tool", { name: "check_worklog_update", arguments: { component: "cli" }, binding });
    assert.equal(processes.at(-1).timeout, 30_000);
  }
  sessions.set("a", sessions.get("b"));
  const moved = await call("tool", { ...request, binding: a.binding });
  assert.equal(moved.structuredContent.code, "stale_view");
  const movedMaterial = await call("tool", { ...material, binding: a.binding });
  assert.equal(movedMaterial.structuredContent.code, "stale_view");
  for (const [name, args] of updateTools) {
    const movedUpdate = await call("tool", { name, arguments: args, binding: a.binding });
    assert.equal(movedUpdate.structuredContent.code, "stale_view");
  }
  const readB = await call("tool", { name: "open_worklog_codex_panel", arguments: {}, binding: b.binding });
  assert.equal(readB.structuredContent.payload.directory, b.binding.directory);
});

test("DSH 聊天和两个面板共享兼容 Skill，公共资源不兼容时一起回退", async t => {
  for (const contract of [2, 1]) {
    await t.test(`公共资源版本 ${contract}`, async subtest => {
      const { bundled, shared, call, registeredSkill } = await hostWithSkill(subtest, contract);
      const root = await realpath(contract === 2 ? shared : bundled);
      assert.equal(registeredSkill.path, join(root, "SKILL.md"));
      assert.equal(registeredSkill.source, contract === 2 ? "user-agents" : "bundled");
      for (const [surface, sessionId, name] of [
        ["dashboard", null, "open_worklog_dashboard"], ["project", "a", "open_worklog_codex_panel"],
      ]) {
        const assets = await call("assets", { surface, sessionId });
        assert.equal(assets.runtime.skillPath, registeredSkill.path);
        assert.equal(assets.runtime.cliPath, join(root, "scripts", "worklog.py"));
        assert.equal(assets.runtime.version, contract === 2 ? "v0.7.1" : "v0.7.0");
        assert.equal(assets.runtime.reason, contract === 2 ? null : "public_incompatible");
        const result = await call("tool", { name, arguments: {}, binding: assets.binding });
        assert.equal(result.structuredContent.skillRoot, root);
      }
    });
  }
});

test("DSH 公共安装缺少页面读取脚本时聊天和两个面板一起使用随包 Skill", async t => {
  const { bundled, call, registeredSkill } = await hostWithSkill(t, 2, true);
  const skillPath = join(await realpath(bundled), "SKILL.md");
  assert.equal(registeredSkill.path, skillPath);
  for (const [surface, sessionId] of [["dashboard", null], ["project", "a"]]) {
    const assets = await call("assets", { surface, sessionId });
    assert.equal(assets.html, surface);
    assert.equal(assets.runtime.skillPath, skillPath);
    assert.equal(assets.runtime.reason, "public_incompatible");
  }
});

test("DSH 会话的 Skill 与适配器一致，保留项目中的同名 Skill", async t => {
  const { events, cleanup, shared, bundled, setWinningSkill } = await hostWithSkill(t, 1);
  const registerInAgent = [];
  const disposed = [];
  const agent = label => ({ session: { id: "a" }, ctx: {
    plugin(plugin) {
      plugin.apply({ skills: { register(skill) { registerInAgent.push([label, skill.path]); } } });
      return { dispose() { disposed.push(label); } };
    },
  } });
  const projectAgent = agent("project");
  setWinningSkill({ name: "worklog", source: "project-agents", path: "/fixture/project/.agents/skills/worklog/SKILL.md" });
  await events.get("agent/created")({ agent: projectAgent });
  assert.deepEqual(registerInAgent, []);

  const fallbackAgent = agent("fallback");
  setWinningSkill({ name: "worklog", source: "user-agents", path: join(shared, "SKILL.md") });
  await events.get("agent/created")({ agent: fallbackAgent });
  assert.deepEqual(registerInAgent, [["fallback", join(await realpath(bundled), "SKILL.md")]]);
  await events.get("agent/disposed")({ agent: fallbackAgent });
  assert.deepEqual(disposed, ["fallback"]);

  const liveAgent = agent("live");
  await events.get("agent/created")({ agent: liveAgent });
  await cleanup();
  assert.deepEqual(disposed, ["fallback", "live"]);
});

test("DSH 会话切换不会转移已提交的请求或回执", async () => {
  const client = await readFile(new URL("./client.js", import.meta.url), "utf8");
  const listeners = new Set();
  const registeredSlots = new Map();
  const submitted = [];
  let render;
  let plugin;
  let activeSession = "a";
  const react = {
    createElement: (component, props) => ({ component, props }),
    useRef() { return { current: { contentWindow: render.frame } }; },
    useState(initial) { return [initial === null ? render.assets : initial, () => {}]; },
    useEffect(effect) { render.effects.push(effect); },
  };
  runInNewContext(client, {
    window: {
      __ModuleLoader__: { load({ factory }) { plugin = factory(() => react); } },
      addEventListener(_, handler) { listeners.add(handler); },
      removeEventListener(_, handler) { listeners.delete(handler); },
    },
    document: { documentElement: {}, body: { hasAttribute: () => false } },
    navigator: { languages: ["zh-CN"] },
    MutationObserver: class { observe() {} disconnect() {} },
    AbortController,
    fetch(path, options) {
      if (path.endsWith("/assets")) return Promise.resolve({ json: async () => ({}) });
      return new Promise(resolve => {
        submitted.push({
          payload: JSON.parse(options.body),
          deliver: receipt => resolve({ json: async () => receipt }),
        });
      });
    },
  });
  plugin.apply({
    effect: setup => setup(),
    slots: {
      inject: (_, setup) => setup(),
      register({ name }, component) { registeredSlots.set(name, component); },
    },
    sidebarRightTabs: { register(definition) { assert.equal(definition.guide[0].id, "worklog-dsh"); } },
    sidebarRight: { mounted: { getSnapshot: () => activeSession } },
  });
  assert.deepEqual([...registeredSlots.keys()].sort(), ["main", "sidebar.panellist", "sidebar.right.pane.tab"]);

  function mount(sessionId, worklogTools) {
    const replies = [];
    const frame = { postMessage: message => replies.push(message) };
    const assets = { html: "test", config: { version: 2 }, worklogTools,
      binding: { surface: "project", sessionId, directory: "/synthetic/" + sessionId } };
    render = { effects: [], assets, frame };
    const { component, props } = registeredSlots.get("sidebar.right.pane.tab")({
      sessionId, useTabInfo: () => ({ tab: { visible: true, signal: new AbortController().signal } }),
    });
    component(props);
    const cleanup = render.effects.map(effect => effect()).filter(Boolean);
    return { frame, replies, cleanup: () => cleanup.forEach(dispose => dispose()) };
  }

  function dispatch(source, id, args, name = "mutate_worklog_task") {
    return Promise.all([...listeners].map(handler => handler({
      source, origin: "null",
      data: { jsonrpc: "2.0", id, method: "tools/call", params: { name, arguments: args } },
    })));
  }

  async function initializedContext(panel) {
    await Promise.all([...listeners].map(handler => handler({ source: panel.frame, origin: "null",
      data: { jsonrpc: "2.0", id: 1, method: "ui/initialize" },
    })));
    return panel.replies.pop().result.hostContext;
  }

  const a = mount("a", ["access_worklog_material"]);
  assert.deepEqual((await initializedContext(a)).worklogTools, ["access_worklog_material"]);
  const args = { command: "task-set-priority", request: { task_id: "uuid-A", expected_revision: 2 } };
  await dispatch({}, 10, args);
  assert.equal(submitted.length, 0);
  const aWrite = dispatch(a.frame, 11, args);
  assert.equal(submitted[0].payload.binding.sessionId, "a");
  assert.equal(submitted[0].payload.arguments.request.expected_revision, 2);

  activeSession = "b";
  const b = mount("b");
  assert.equal((await initializedContext(b)).worklogTools, undefined);
  await dispatch(a.frame, 12, args);
  assert.equal(submitted.length, 1);
  assert.equal(a.replies[0].result.structuredContent.code, "stale_view");

  const bWrite = dispatch(b.frame, 11, { ...args, request: { task_id: "uuid-B", expected_revision: 1 } });
  assert.equal(submitted[1].payload.binding.sessionId, "b");
  submitted[0].deliver({ content: [], structuredContent: { state: "ready", task: { id: "uuid-A" } } });
  submitted[1].deliver({ content: [], structuredContent: { state: "ready", task: { id: "uuid-B" } } });
  await Promise.all([aWrite, bWrite]);
  assert.equal(a.replies.length, 1);
  assert.equal(b.replies.length, 1);
  assert.equal(b.replies[0].id, 11);
  assert.equal(b.replies[0].result.structuredContent.task.id, "uuid-B");
  const statusTool = "read_worklog_update_status";
  await dispatch(b.frame, 13, null, statusTool);
  assert.equal(b.replies.at(-1).result.structuredContent.code, "invalid_input");
  assert.equal(submitted.length, 2);
  const bStatus = dispatch(b.frame, 14, undefined, statusTool);
  assert.equal(submitted.at(-1).payload.name, statusTool);
  assert.deepEqual(submitted.at(-1).payload.arguments, {});
  submitted.at(-1).deliver({ content: [], structuredContent: { state: "ready" } });
  await bStatus;
  assert.equal(b.replies.at(-1).id, 14);
  a.cleanup();
  b.cleanup();
});
