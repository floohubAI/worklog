// Test SDK lifecycle and IPC transport. Both halves of the panel adapter are production code.
const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const { randomUUID } = require("node:crypto");
const { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const vm = require("node:vm");
const { chromium } = require("playwright");

const root = resolve(__dirname, "../..");
const adapterFile = join(root, "gui/opencode/gui-experimental.cjs");
const adapter = readFileSync(adapterFile, "utf8");

const traceProjectLock = `
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]).parent))
from panel_bridge import call
import task_actions

request = json.load(sys.stdin)
if request.get("name") == "mutate_worklog_task":
    original = task_actions.connect
    def tracked_connect(*args):
        db = original(*args)
        def trace(statement):
            if statement == "BEGIN IMMEDIATE":
                Path(sys.argv[2]).touch()
        db.set_trace_callback(trace)
        return db
    task_actions.connect = tracked_connect
print(json.dumps(call(request)))
`;

function backend(home, env, lockTrace) {
  let handlers;
  const mod = { exports: {} };
  function dependency(name) {
    if (name === "@opencode/plugin/gui") return { Plugin: { define: x => x }, Ipc: { define: x => x } };
    if (name === "effect") return { Schema: {} };
    if (name === "solid-js") return {};
    if (name === "node:os") return { homedir: () => home };
    if (name === "node:child_process") return {
      execFile(file, args, options, callback) {
        if (lockTrace.active && args[1]?.endsWith("/panel_bridge.py")) {
          args = ["-B", "-c", traceProjectLock, args[1], lockTrace.path];
        }
        const native = {};
        for (const key of ["OPENCODE_SESSION_ID", "OPENCODE", "AI_AGENT"]) {
          if (options.env?.[key]) native[key] = options.env[key];
        }
        return require(name).execFile(file, args, {...options, env: {...env, ...native}}, callback);
      },
    };
    return require(name);
  }
  vm.runInNewContext(adapter, { module: mod, require: dependency, process: { env } }, { filename: adapterFile });
  mod.exports.default.main({ id: "worklog", provide: (_, impl) => { handlers = impl; } });
  return handlers;
}

async function mount(page, surface, projects, bridge, locale = "zh-Hans", theme = "light") {
  await page.exposeFunction("loadResource", bridge.load);
  await page.exposeFunction("callBackend", bridge.call);
  await page.exposeFunction("closeBackend", bridge.close);
  await page.setContent('<!doctype html><style>html,body,main{margin:0;height:100%;width:100%}</style><main></main>');
  await page.evaluate(({adapter, surface, projects, locale, theme}) => {
    const registrations = new Map();
    let rerender, dispose, insideEffect = false;
    const sdk = { Command: "command", Panel: "panel", TitlebarItem: "titlebar", MenuItem: "menu",
      Ipc: {define: x => x}, Plugin: {define: x => x} };
    const solid = {
      createEffect(fn) {
        if (insideEffect) return fn();
        rerender = () => {
          dispose?.();
          insideEffect = true;
          try { fn(); } finally { insideEffect = false; }
        };
        rerender();
      },
      onCleanup(fn) { dispose = fn; },
    };
    const mod = {};
    new Function("module", "require", adapter)(mod, name => {
      if (name === "@opencode/plugin/gui") return sdk;
      if (name === "solid-js") return solid;
      if (name === "effect") return {Schema: {}};
      return {};
    });
    const main = document.querySelector("main");
    const sessions = projects.map(p => ({ id: p.name, directory: p.path, server: { builtin: true } }));
    let current = sessions[0];
    window.closePanel = () => dispose?.();
    window.selectSession = (index, render = true) => {
      current = sessions[index];
      if (render) rerender();
    };
    mod.exports.default.setup({
      id: "worklog", app: {platform: "desktop", version: "test"},
      add: (key, registration) => registrations.set(key, registration),
      main: () => ({load: window.loadResource, call: window.callBackend, close: window.closeBackend}),
      appearance: { mode: () => theme }, locale: { locale: () => locale },
      t: key => mod.exports.default.i18n[locale.startsWith("zh") ? "zh" : "en"][key] || key,
      sessions: {current: () => current}, dialogs: {open: fn => main.append(fn({close() {}}))},
    });
    if (surface === "dashboard") registrations.get("titlebar")().run();
    else main.append(registrations.get("panel").render({get session() { return current; }}));
  }, {adapter, surface, projects, locale, theme});
  return page.frameLocator("iframe");
}

async function withRealPanel(executablePath, run) {
  const home = mkdtempSync(join(tmpdir(), "worklog-real-panel-"));
  let browser;
  try {
    const env = { PATH: process.env.PATH, TMPDIR: home, HOME: home, LANG: "en_US.UTF-8",
      CODEX_HOME: join(home, ".codex"), XDG_CONFIG_HOME: join(home, ".config"),
      XDG_DATA_HOME: join(home, ".local/share"), XDG_CACHE_HOME: join(home, ".cache"),
      https_proxy: "http://127.0.0.1:1", http_proxy: "http://127.0.0.1:1" };
    const python = (args, input) => execFileSync("python3", ["-B", ...args], {
      cwd: home, encoding: "utf8", env, input: input === undefined ? undefined : JSON.stringify(input),
    });
    const archive = process.env.WORKLOG_TEST_SKILL_ZIP
      ? resolve(process.env.WORKLOG_TEST_SKILL_ZIP)
      : python([join(root, "scripts/package_skill.py"), "--output-dir", home]).trim();
    const skills = join(home, ".agents/skills");
    python(["-m", "zipfile", "-e", archive, skills]);
    const scripts = join(skills, "worklog/scripts");
    const cli = (project, args, input) => JSON.parse(python([join(scripts, "worklog.py"), "--project", project.path, ...args], input));
    const projects = ["Alpha", "Beta"].map(name => {
      const project = {name, path: join(home, name)};
      mkdirSync(project.path);
      const {project_id, data_generation} = cli(project, ["init"], {name});
      project.identity = {project_id, data_generation};
      return project;
    });
    const write = (project, command, fields) => cli(project, [command], {
      ...project.identity, operation_id: randomUUID(), ...fields,
    }).result;
    python([join(scripts, "worklog_update.py"), "set-auto", "off", "--home", home]);
    const lockTrace = {active:false, path:join(home, "project-lock-attempt")};
    const handlers = backend(home, env, lockTrace);
    async function holdProjectLock(project) {
      const script = 'import sqlite3, sys\ndb = sqlite3.connect(sys.argv[1])\ndb.execute("BEGIN IMMEDIATE")\nprint("ready", flush=True)\nsys.stdin.read()\ndb.rollback()';
      const locker = spawn("python3", ["-B", "-c", script, join(project.path, ".worklog", "worklog.sqlite3")],
        {env, stdio:["pipe", "pipe", "inherit"]});
      const done = once(locker, "exit");
      const [armed] = await Promise.race([once(locker.stdout, "data"), done]);
      if (String(armed).trim() !== "ready") throw new Error("Could not acquire the fixture project write lock");
      rmSync(lockTrace.path, {force:true});
      lockTrace.active = true;
      return {
        async entered() {
          const end = Date.now() + 4000;
          while (!existsSync(lockTrace.path) && Date.now() < end) await delay(20);
          if (!existsSync(lockTrace.path)) throw new Error("The real write did not enter the SQLite lock wait");
        },
        async release() {
          lockTrace.active = false;
          locker.stdin.end();
          const [code] = await done;
          if (code !== 0) throw new Error("Fixture lock helper failed");
        },
      };
    }
    async function waitRevoked(viewId) {
      const path = join(home, ".local", "share", "worklog", "panel-task-views", viewId);
      const end = Date.now() + 4000;
      while (Date.now() < end) {
        try {
          if (JSON.parse(readFileSync(path, "utf8")).closed === true) return;
        } catch (error) {
          if (!(error instanceof SyntaxError) && error.code !== "ENOENT") throw error;
        }
        await delay(20);
      }
      throw new Error("The adapter did not revoke the panel view during the project write lock");
    }
    const calls = [];
    let intercept;
    const bridge = {
      load: handlers.load,
      close: async payload => handlers.close?.(payload),
      call: async payload => {
        const req = JSON.parse(payload);
        calls.push(req);
        const dispatch = () => handlers.call(payload);
        return intercept ? intercept(req, dispatch) : dispatch();
      },
    };
    browser = await chromium.launch({executablePath, env, args: ["--disable-background-networking"]});
    const open = async (surface, options = {}) => {
      const page = await browser.newPage({viewport: options.viewport || {width: 1120, height: 780}});
      page.setDefaultTimeout(9000);
      const frame = await mount(page, surface, projects, bridge, options.locale, options.theme);
      if (options.waitForReady !== false) {
        await frame.locator(surface === "dashboard" ? "#dashboard-workbench" : "#tasks-view").waitFor();
      }
      return {page, frame};
    };
    await run({projects, write, cli, open, calls, home, scripts, python, holdProjectLock, waitRevoked,
      intercept(fn) { intercept = fn; }});
  } finally {
    try { await browser?.close(); } finally { rmSync(home, { recursive: true, force: true }); }
  }
}

module.exports = { withRealPanel };
