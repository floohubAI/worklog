import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, realpath, rm, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { pathToFileURL } from "node:url";
import { runInNewContext } from "node:vm";

async function writeSkill(skill, version, contract, runtimeBatch = "worklog-schema5-v11") {
  await mkdir(join(skill, "scripts"), { recursive: true });
  await mkdir(join(skill, "gui"));
  const panel = "fixture panel";
  const panelSha256 = createHash("sha256").update(panel).digest("hex");
  await writeFile(join(skill, "gui", "panel.html"), panel);
  await writeFile(join(skill, "SKILL.md"), "---\nname: worklog\ndescription: Synthetic test.\n---\n\nWorklog.\n");
  await writeFile(join(skill, "gui-resource.json"), JSON.stringify({ version: contract, panelSha256 }));
  await writeFile(join(skill, "scripts", "release-version.json"), JSON.stringify({ version, runtimeBatch }));
  await writeFile(join(skill, "scripts", "worklog.py"), "print('fixture')\n");
  await writeFile(join(skill, "scripts", "panel_assets.py"), `
import json, os, sys
from pathlib import Path
assert sys.argv[1] == "--skill"
assert sys.argv[3] == "--surface"
config = json.loads((Path(sys.argv[2]) / "gui-resource.json").read_text())
print(json.dumps({"html": sys.argv[4], "config": config}))
`);
  await writeFile(join(skill, "scripts", "panel_bridge.py"), `
import json, os, sys
from pathlib import Path
request = json.load(sys.stdin)
assert "DSH_SESSION_ID" not in os.environ and "DSH_SHELL" not in os.environ and "OPENCODE_SESSION_ID" not in os.environ
receipt = {"state": "ready", "payload": request, "skillRoot": str(Path(__file__).parent.parent)}
print(json.dumps({"content": [], "structuredContent": receipt}))
`);
}

async function hostWithSkill(t, publicContract, publicMissingAssetReader = false, publicBatch) {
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
  if (publicContract !== null) await writeSkill(shared, "v0.7.1", publicContract, publicBatch);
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
  const handles = new Map([...sessions.keys()].map(id => [id, { id }]));
  const { apply } = await import(pathToFileURL(join(temporary, "host.mjs")));
  const context = {
    sessions: { get(id) { return sessions.has(id) ? handles.get(id) : undefined; } },
    workingDirectory: { get(session) { return sessions.get(session.id); } },
    connection: { fetch: { register(route) { routes.set(route.path, route); } } },
  };
  await apply(context);
  async function call(leaf, data) {
    const path = "/api/worklog-dsh/" + leaf;
    const response = await routes.get(path).fetch(new Request("https://test.invalid" + path, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data),
    }));
    return response.json();
  }
  return { bundled, shared, sessions, call, processes };
}

test("DSH 固定面板目录，并为切换或关闭撤销原视图", async t => {
  const { sessions, call, processes } = await hostWithSkill(t, null);
  const a = await call("assets", { surface: "project", sessionId: "a" });
  const unresolved = await call("assets", { surface: "project", sessionId: "unknown" });
  const dashboard = await call("assets", { surface: "dashboard", sessionId: null });
  assert.equal(a.html, "project");
  assert.equal(dashboard.runtime.reason, "public_missing");
  const tool = (binding, name, args = {}) => call("tool", { binding, name, arguments: args });
  for (const view of [a, dashboard]) {
    const name = "run_worklog_update_check";
    const args = { trigger: "manual" };
    assert.ok(view.worklogTools.includes("read_worklog_update_status"));
    assert.ok(view.worklogTools.includes(name));
    assert.ok(!view.worklogTools.includes("set_worklog_update_auto"));
    assert.equal((await tool(view.binding, "set_worklog_update_auto", { enabled: true })).structuredContent.code,
      "invalid_input");
    assert.deepEqual((await tool(view.binding, name, args)).structuredContent.payload.arguments, args);
    assert.equal(processes.at(-1).timeout, 120_000);
  }
  const unbound = (await tool(unresolved.binding, "open_worklog_codex_panel")).structuredContent;
  assert.equal(unbound.payload.directory, null);
  const save = { command: "task-set-priority", request: { priority: "p1" } };
  const before = (await tool(a.binding, "mutate_worklog_task", save)).structuredContent.payload;
  assert.match(before.directory, /\/A$/);
  assert.equal(before.panelViewId, a.binding.viewId);
  assert.equal(processes.at(-1).timeout, undefined);
  sessions.set("a", sessions.get("b"));
  const stillA = (await tool(a.binding, "mutate_worklog_task", save)).structuredContent.payload;
  assert.deepEqual(stillA, before);
  const moved = (await tool(a.binding, "worklog_panel_select", { projectId: "B" })).structuredContent.payload;
  assert.notEqual(moved.panelViewId, before.panelViewId);
  assert.equal(moved.arguments.projectId, "B");
  assert.equal((await tool(a.binding, "save_worklog_report_settings")).structuredContent.code, "dashboard_required");
  assert.equal((await tool(dashboard.binding, "read_worklog_report_settings", { group: "dailySnapshot" }))
    .structuredContent.payload.panelViewId, dashboard.binding.viewId);
  const memoryTest = "test_worklog_memory_backend";
  const choices = { selection: { backend: "codex", model: null } };
  assert.ok(dashboard.worklogTools.includes(memoryTest));
  assert.ok(!a.worklogTools.includes(memoryTest));
  assert.equal((await tool(a.binding, memoryTest, choices)).structuredContent.code, "dashboard_required");
  assert.deepEqual((await tool(dashboard.binding, memoryTest, choices)).structuredContent.payload.arguments, choices);
  assert.equal(processes.at(-1).timeout, 330_000);
  assert.equal((await tool({ ...a.binding, directory: sessions.get("b") }, "mutate_worklog_task", save))
    .structuredContent.code, "stale_view");
  await call("close", { binding: a.binding });
  assert.equal((await tool(a.binding, "open_worklog_codex_panel")).structuredContent.code, "stale_view");
});

test("DSH 公共安装缺少页面读取脚本时聊天和两个面板一起使用随包资源", async t => {
  const { bundled, call } = await hostWithSkill(t, 2, true);
  const skillPath = join(await realpath(bundled), "SKILL.md");
  for (const [surface, sessionId] of [["dashboard", null], ["project", "a"]]) {
    const assets = await call("assets", { surface, sessionId });
    assert.equal(assets.html, surface);
    assert.equal(assets.runtime.skillPath, skillPath);
    assert.equal(assets.runtime.reason, "public_incompatible");
  }
});

test("DSH 公共安装批次不符时仅回退同批包，核对真实资源摘要", async t => {
  const { bundled, shared, call } = await hostWithSkill(t, 2, false, "other-batch");
  const assets = await call("assets", { surface: "dashboard", sessionId: null });
  assert.equal(assets.runtime.reason, "public_batch_mismatch");
  assert.equal(assets.runtime.batch, "worklog-schema5-v11");
  assert.equal(assets.runtime.cliPath, join(await realpath(bundled), "scripts", "worklog.py"));
  const actual = async path => createHash("sha256").update(await readFile(path)).digest("hex");
  for (const resource of ["skill", "cli", "bridge", "panel"]) {
    assert.equal(assets.runtime[resource + "Sha256"], await actual(assets.runtime[resource + "Path"]));
  }
  assert.equal(JSON.parse(await readFile(join(shared, "scripts", "release-version.json"))).runtimeBatch, "other-batch");
  await writeFile(join(bundled, "gui", "panel.html"), "changed while open");
  const changed = await call("tool", { name: "open_worklog_dashboard", arguments: {}, binding: assets.binding });
  assert.equal(changed.structuredContent.code, "runtime_batch_mismatch");
});

test("DSH 会话切换不会转移已提交的请求或回执", async () => {
  const client = await readFile(new URL("./client.js", import.meta.url), "utf8");
  const listeners = new Set();
  const registeredSlots = new Map();
  const submitted = [];
  const activeViews = new Set();
  const closed = [];
  let render;
  let plugin;
  const react = {
    createElement: (component, props) => ({ component, props }),
    useRef(initial) { return { current: initial ?? { contentWindow: render.frame } }; },
    useState(initial) {
      const mounted = render;
      return initial === null ? [mounted.assets, value => { mounted.assets = value; }] : [initial, () => {}];
    },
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
      const payload = JSON.parse(options.body);
      if (path.endsWith("/assets")) {
        const assets = render.fixture;
        activeViews.add(assets.binding.viewId);
        return Promise.resolve({ json: async () => assets });
      }
      if (path.endsWith("/close")) {
        activeViews.delete(payload.binding.viewId);
        closed.push(payload.binding.viewId);
        return Promise.resolve({ json: async () => ({}) });
      }
      return new Promise(resolve => {
        submitted.push({
          payload,
          enterHost() { assert.ok(activeViews.has(payload.binding.viewId), "host read an already closed view"); },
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
  });
  assert.deepEqual([...registeredSlots.keys()].sort(), ["main", "sidebar.panellist", "sidebar.right.pane.tab"]);

  async function mount(sessionId, worklogTools) {
    const replies = [];
    const frame = { postMessage: message => replies.push(message) };
    const assets = { html: "test", config: { version: 2 }, worklogTools, binding: { viewId: "view-" + sessionId } };
    render = { effects: [], assets: null, fixture: assets, frame };
    const { component, props } = registeredSlots.get("sidebar.right.pane.tab")({
      sessionId, useTabInfo: () => ({ tab: { visible: true, signal: new AbortController().signal } }),
    });
    component(props);
    const cleanup = [render.effects[0]()];
    await new Promise(resolve => setImmediate(resolve));
    render.effects = [];
    component(props);
    cleanup.push(render.effects[1]());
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

  const a = await mount("a", ["access_worklog_material"]);
  assert.deepEqual((await initializedContext(a)).worklogTools, ["access_worklog_material"]);
  const args = { command: "task-set-priority", request: { task_id: "uuid-A", expected_revision: 2 } };
  await dispatch({}, 10, args);
  assert.equal(submitted.length, 0);
  const aWrite = dispatch(a.frame, 11, args);
  assert.deepEqual(submitted[0].payload.binding, { viewId: "view-a" });
  assert.equal(submitted[0].payload.arguments.request.expected_revision, 2);

  const b = await mount("b");
  assert.equal((await initializedContext(b)).worklogTools, undefined);
  const additional = dispatch(a.frame, 12, args);
  assert.deepEqual(submitted[1].payload.binding, { viewId: "view-a" });
  submitted[0].enterHost();
  submitted[1].enterHost();
  a.cleanup();
  assert.deepEqual(closed, ["view-a"]);
  const bWrite = dispatch(b.frame, 11, { ...args, request: { task_id: "uuid-B", expected_revision: 1 } });
  submitted[2].enterHost();
  assert.deepEqual(submitted[2].payload.binding, { viewId: "view-b" });
  submitted[0].deliver({ content: [], structuredContent: { state: "unavailable", code: "stale_view" } });
  submitted[1].deliver({ content: [], structuredContent: { state: "unavailable", code: "stale_view" } });
  submitted[2].deliver({ content: [], structuredContent: { state: "ready", task: { id: "uuid-B" } } });
  await Promise.all([aWrite, additional, bWrite]);
  assert.equal(a.replies.length, 0);
  assert.deepEqual(closed, ["view-a"]);
  assert.equal(b.replies.length, 1);
  assert.equal(b.replies[0].id, 11);
  assert.equal(b.replies[0].result.structuredContent.task.id, "uuid-B");
  const statusTool = "read_worklog_update_status";
  await dispatch(b.frame, 13, null, statusTool);
  assert.equal(b.replies.at(-1).result.structuredContent.code, "invalid_input");
  assert.equal(submitted.length, 3);
  const bStatus = dispatch(b.frame, 14, undefined, statusTool);
  assert.equal(submitted.at(-1).payload.name, statusTool);
  assert.deepEqual(submitted.at(-1).payload.arguments, {});
  submitted.at(-1).deliver({ content: [], structuredContent: { state: "ready" } });
  await bStatus;
  assert.equal(b.replies.at(-1).id, 14);
  b.cleanup();
});
