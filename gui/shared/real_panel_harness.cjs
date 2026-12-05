// Test SDK lifecycle and IPC transport. Both halves of the panel adapter are production code.
const { execFileSync } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { mkdirSync, mkdtempSync, readFileSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const vm = require("node:vm");
const { chromium } = require("playwright");

const root = resolve(__dirname, "../..");
const adapterFile = join(root, "gui/opencode/gui-experimental.cjs");
const adapter = readFileSync(adapterFile, "utf8");

function backend(home, env) {
  let handlers;
  const mod = { exports: {} };
  function dependency(name) {
    if (name === "@opencode/plugin/gui") return { Plugin: { define: x => x }, Ipc: { define: x => x } };
    if (name === "effect") return { Schema: {} };
    if (name === "solid-js") return {};
    if (name === "node:os") return { homedir: () => home };
    if (name === "node:child_process") return {
      execFile: (file, args, options, callback) => require(name).execFile(file, args, {...options, env}, callback),
    };
    return require(name);
  }
  vm.runInNewContext(adapter, { module: mod, require: dependency }, { filename: adapterFile });
  mod.exports.default.main({ id: "worklog", provide: (_, impl) => { handlers = impl; } });
  return handlers;
}

async function mount(page, surface, projects, bridge, locale = "zh-Hans", theme = "light") {
  await page.exposeFunction("loadResource", bridge.load);
  await page.exposeFunction("callBackend", bridge.call);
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
    window.selectSession = (index, render = true) => {
      current = sessions[index];
      if (render) rerender();
    };
    mod.exports.default.setup({
      id: "worklog", app: {platform: "desktop", version: "test"},
      add: (key, registration) => registrations.set(key, registration),
      main: () => ({load: window.loadResource, call: window.callBackend}),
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
    const handlers = backend(home, env);
    const calls = [];
    let intercept;
    const bridge = {
      load: handlers.load,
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
    await run({projects, write, cli, open, calls, home, scripts, python,
      intercept(fn) { intercept = fn; }});
  } finally {
    try { await browser?.close(); } finally { rmSync(home, { recursive: true, force: true }); }
  }
}

module.exports = { withRealPanel };
