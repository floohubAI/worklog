const { Command, Ipc, MenuItem, Panel, Plugin, TitlebarItem } = require("@opencode/plugin/gui");
const { Schema } = require("effect");
const { createEffect, onCleanup } = require("solid-js");
const { execFile } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { readFile, realpath } = require("node:fs/promises");
const { isAbsolute, join } = require("node:path");
const { homedir } = require("node:os");
const { env: processEnvironment } = require("node:process");

const guiResourceVersion = 2;
const runtimeBatch = "worklog-schema5-v11";
const deliveryIdentity = {"sourceCommit":"d38e029629c3eb547c991d1986a802d9e13c3e1e","deliveryBatch":"worklog-v1.1.0-d38e029-release"};
const batchError = "workLog 插件与 CLI／Skill 批次不匹配，请同步更新后重新打开。";

async function compatibleSkill(skill) {
  try {
    const manifest = JSON.parse(await readFile(join(skill, "scripts", "release-version.json"), "utf8"));
    return manifest.runtimeBatch === runtimeBatch;
  } catch {
    return false;
  }
}
const updateCheckTool = "run_worklog_update_check";
const memoryTestTool = "test_worklog_memory_backend";
const reportTools = new Set(["read_worklog_report_settings", "save_worklog_report_settings"]);
const tools = new Set([
  "read_worklog_codex_handoff", "read_worklog_task_sections", "read_worklog_history", "access_worklog_material",
  "read_worklog_completion_options", "read_worklog_blocker_options", "mutate_worklog_task", "worklog_panel_select",
  "check_worklog_update",
  "read_worklog_update_status", updateCheckTool, "set_worklog_update_auto",
  "read_worklog_memory_settings", "save_worklog_memory_settings",
  "read_worklog_global_overview", "read_worklog_project_overview",
]);
const entryTool = { dashboard: "open_worklog_dashboard", project: "open_worklog_codex_panel" };
const copy = {
  en: {
    dashboard: "workLog Dashboard", project: "workLog Project", close: "Close",
    loading: "Loading workLog…",
    batchMismatch: "Update the workLog plugin and CLI/Skill together, then reopen this panel.",
    install: "Install or update the workLog Skill, then reopen this panel.",
    failure: "OpenCode could not complete the workLog request. Try again.",
  },
  zh: {
    dashboard: "workLog Dashboard", project: "workLog 项目侧栏", close: "关闭",
    loading: "正在加载 workLog…",
    batchMismatch: "请同步更新 workLog 插件和 CLI／Skill，然后重新打开面板。",
    install: "请安装或更新 workLog Skill，再重新打开面板。",
    failure: "OpenCode 未能完成 workLog 请求，请重试。",
  },
};

function contract(ctx) {
  return Ipc.define({
    id: `${ctx.id}.worklog`,
    methods: {
      load: { input: Schema.String, output: Schema.String },
      call: { input: Schema.String, output: Schema.String },
      close: { input: Schema.String, output: Schema.String },
    },
  });
}

// The desktop loader evaluates a single bundle.
function skillRoot() {
  return join(homedir(), ".agents", "skills", "worklog");
}

function adapterEnvironment(parent = processEnvironment) {
  const env = { ...parent };
  for (const marker of ["CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "WORKLOG_CODEX_SKILL",
    "DSH_SESSION_ID", "DSH_PTY_SESSION_ID", "DSH_SHELL", "WORKLOG_CHAT_HOST", "OPENCODE_SESSION_ID", "OPENCODE", "AI_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_ROOT_CONVERSATION_ID"]) {
    delete env[marker];
  }
  return env;
}

function python(script, args, request, { timeout = 30_000 } = {}) {
  return new Promise((resolve, reject) => {
    const child = execFile("python3", ["-B", script, ...args], {
      timeout,
      maxBuffer: 16 * 1024 * 1024,
      env: adapterEnvironment(),
    }, (error, stdout) => {
      try {
        resolve(JSON.parse(stdout));
      } catch {
        reject(error || new Error("Invalid JSON from workLog"));
      }
    });
    child.stdin.on("error", () => {});
    child.stdin.end(request === undefined ? undefined : JSON.stringify(request));
  });
}

function allowedTool(surface, name, args) {
  if (reportTools.has(name) || name === memoryTestTool) return surface === "dashboard";
  if (name === "worklog_panel_select") return surface === "project";
  return name === entryTool[surface] || (tools.has(name)
    && (name !== "check_worklog_update" || args.component === "cli"));
}

function resultError(code, message, retryable = false) {
  return { content: [], structuredContent: { state: "unavailable", code, message, retryable } };
}

function sessionBinding(session) {
  if (session?.server?.builtin && !session.pending && typeof session.id === "string" && session.id
    && typeof session.directory === "string" && session.directory) {
    return { sessionId: session.id, directory: session.directory };
  }
  return null;
}

function main(ctx) {
  const hostViews = new Map();
  const reportSettingsViewId = randomUUID();
  const skill = skillRoot();
  const script = (name) => join(skill, "scripts", `${name}.py`);
  const bridge = (target, name, args = {}) => python(script("panel_bridge"), [], {
    runtimeBatch, client: "opencode", surface: target.surface, directory: target.directory,
    panelViewId: target.panelViewId, name, arguments: args,
  }, { timeout: name === memoryTestTool ? 330_000 : name === updateCheckTool ? 120_000 : undefined });
  ctx.provide(contract(ctx), {
    load: async (payload) => {
      const { surface, sessionId, directory } = JSON.parse(payload);
      if (!Object.hasOwn(entryTool, surface)) throw new Error("Unknown workLog surface");
      try {
        if (!await compatibleSkill(skill)) return JSON.stringify({ code: "runtime_batch_mismatch", message: batchError });
        const assets = await python(script("panel_assets"), ["--skill", skill, "--surface", surface]);
        if (assets?.code) return JSON.stringify(assets);
        if (typeof assets?.html !== "string" || assets.config?.version !== guiResourceVersion) {
          return JSON.stringify({ code: "shared_resources_incompatible" });
        }
        if (surface === "dashboard" && (sessionId !== null || directory !== null)) {
          throw new Error("Invalid Dashboard session");
        }
        const hostViewId = randomUUID();
        const target = { surface, panelViewId: hostViewId,
          directory: surface === "project" && typeof directory === "string" && isAbsolute(directory)
            ? await realpath(directory).catch(() => null) : null };
        const opened = await bridge(target, "worklog_panel_open");
        if (opened.structuredContent?.state !== "ready") return JSON.stringify(opened.structuredContent);
        hostViews.set(hostViewId, target);
        return JSON.stringify({ ...assets, hostViewId, ...(deliveryIdentity ? { delivery: deliveryIdentity } : {}),
          ...(surface === "dashboard" ? { reportSettingsViewId } : {}) });
      } catch {
        return JSON.stringify({ code: "shared_resources_unavailable" });
      }
    },
    close: async (viewId) => {
      const target = hostViews.get(viewId);
      hostViews.delete(viewId);
      if (target) await bridge(target, "worklog_panel_close");
      return "{}";
    },
    call: async (payload) => {
      const { surface, hostViewId, name, arguments: args, reportSettingsViewId: binding } = JSON.parse(payload);
      if (reportTools.has(name)) {
        if (surface !== "dashboard") {
          return JSON.stringify(resultError("dashboard_required", "请从 Dashboard 打开报表设置。"));
        }
        if (binding !== reportSettingsViewId) {
          return JSON.stringify(resultError("stale_view", "请重新打开 Dashboard 后再修改报表设置。"));
        }
      }
      if (!Object.hasOwn(entryTool, surface) || !args || Array.isArray(args) || typeof args !== "object"
        || !allowedTool(surface, name, args)) {
        throw new Error("Unsupported workLog operation");
      }
      const hostView = hostViews.get(hostViewId);
      if (hostView?.surface !== surface || hostView.switching) {
        return JSON.stringify(resultError("stale_view", "请重新打开 workLog 面板。"));
      }
      if (!await compatibleSkill(skill)) return JSON.stringify(resultError("runtime_batch_mismatch", batchError));
      if (hostViews.get(hostViewId) !== hostView) {
        return JSON.stringify(resultError("stale_view", "请重新打开 workLog 面板。"));
      }
      if (name === "worklog_panel_select") {
        if (typeof args.projectId !== "string" || Object.keys(args).length !== 1) {
          return JSON.stringify(resultError("invalid_input", "请选择项目。"));
        }
        const next = { ...hostView, panelViewId: randomUUID(), directory: null, switching: true };
        hostViews.set(hostViewId, next);
        await bridge(hostView, "worklog_panel_close");
        if (hostViews.get(hostViewId) !== next) return JSON.stringify(resultError("stale_view", "请重新打开 workLog 面板。"));
        const opened = await bridge(next, "worklog_panel_open");
        if (hostViews.get(hostViewId) !== next) {
          await bridge(next, "worklog_panel_close");
          return JSON.stringify(resultError("stale_view", "请重新打开 workLog 面板。"));
        }
        next.switching = false;
        if (opened.structuredContent?.state !== "ready") return JSON.stringify(opened);
        return JSON.stringify(await bridge(next, entryTool.project, args));
      }
      return JSON.stringify(await bridge(hostView, name, args));
    },
  });
}

function panelView(ctx, bridge, surface, currentSession) {
  const container = document.createElement("div");
  container.style.cssText = "height:100%;min-height:0;width:100%;position:relative";
  const status = document.createElement("div");
  status.setAttribute("role", "status");
  status.style.cssText = "padding:1rem";
  container.append(status);
  const context = (config) => ({
    client: "opencode", theme: ctx.appearance.mode(), locale: ctx.locale.locale(),
    systemLocale: navigator.languages[0] || navigator.language,
    config, supportsContinue: false, updateComponents: ["cli"],
    worklogTools: surface === "dashboard" ? [...tools, ...reportTools, memoryTestTool] : [...tools],
  });
  const session = sessionBinding(currentSession?.());
  createEffect(() => {
    const label = () => ctx.t(surface);
    status.hidden = false;
    status.textContent = ctx.t("loading");
    let frame;
    let disposed = false;
    let initialized = false;
    let config;
    let reportSettingsViewId;
    let hostViewId;
    const close = (viewId) => { if (viewId) void bridge.close(viewId).catch(() => {}); };
    const toFrame = (message) => {
      if (!disposed) frame?.contentWindow?.postMessage({ jsonrpc: "2.0", ...message }, "*");
    };
    const call = async (name, args) => {
      try {
        return JSON.parse(await bridge.call(JSON.stringify({
          surface, ...(hostViewId ? { hostViewId } : {}),
          name, arguments: args, ...(reportTools.has(name) ? { reportSettingsViewId } : {}),
        })));
      } catch {
        return resultError("host_unavailable", ctx.t("failure"), true);

      }
    };
    const receive = (event) => {
      const message = event.data;
      if (disposed || !frame || event.source !== frame.contentWindow || event.origin !== "null"
        || message?.jsonrpc !== "2.0") return;
      const { id, method, params } = message;
      if (method === "ui/notifications/initialized" && initialized) {
        call(entryTool[surface], {}).then((result) => toFrame({ method: "ui/notifications/tool-result", params: result }));
        return;
      }
      if (!Number.isSafeInteger(id)) return;
      if (method === "ui/initialize" && !initialized) {
        initialized = true;
        toFrame({ id, result: {
          protocolVersion: "2026-01-26", hostInfo: { name: "OpenCode", version: ctx.app.version },
          hostCapabilities: { serverTools: {}, openLinks: {} }, hostContext: context(config),
        } });
        return;
      }
      if (!initialized) return;
      if (method === "ui/open-link" && typeof params?.url === "string"
        && /^https:\/\/github\.com\/(?:LaudasMe|floohubAI)\/worklog\/releases\/tag\/[A-Za-z0-9.-]+$/i.test(params.url)) {
        ctx.system.openExternal(params.url);
        toFrame({ id, result: {} });
        return;
      }
      const name = params?.name;
      const args = params?.arguments === undefined ? {} : params.arguments;
      if (method === "tools/call" && name === memoryTestTool && surface !== "dashboard") {
        toFrame({ id, result: resultError("dashboard_required", "请从 Dashboard 配置及测试记忆后台。") });
        return;
      }
      if (method === "tools/call" && reportTools.has(name) && surface !== "dashboard") {
        toFrame({ id, result: resultError("dashboard_required", "请从 Dashboard 打开报表设置。") });
        return;
      }
      if (method !== "tools/call" || !args || typeof args !== "object" || Array.isArray(args) || !allowedTool(surface, name, args)) {
        toFrame({ id, error: { code: -32602, message: ctx.t("failure") } });
        return;
      }
      call(name, args).then((result) => toFrame({ id, result }));
    };
    window.addEventListener("message", receive);
    onCleanup(() => {
      disposed = true;
      window.removeEventListener("message", receive);
      frame?.remove();
      close(hostViewId);
      hostViewId = undefined;
    });
    const opening = { surface, sessionId: session?.sessionId ?? null, directory: session?.directory ?? null };
    bridge.load(JSON.stringify(opening)).then((payload) => {
      const asset = JSON.parse(payload);
      if (disposed) {
        close(asset.hostViewId);
        return;
      }
      hostViewId = asset.hostViewId;
      if (!asset.html || !asset.config) {
        status.textContent = ctx.t(asset.code === "runtime_batch_mismatch" ? "batchMismatch" : "install");
        status.dataset.error = asset.code || "shared_resources_unavailable";
        return;
      }
      config = asset.config;
      reportSettingsViewId = asset.reportSettingsViewId;
      frame = document.createElement("iframe");
      frame.title = label();
      frame.setAttribute("sandbox", "allow-scripts");
      const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'";
      frame.srcdoc = asset.html.replace(/<head>/i, `<head><meta http-equiv="Content-Security-Policy" content="${policy}">`);
      frame.style.cssText = "display:block;height:100%;width:100%;border:0";
      container.append(frame);
      status.hidden = true;
    }).catch(() => {
      if (!disposed) status.textContent = ctx.t("install");
    });
    createEffect(() => {
      const hostContext = context(config);
      if (initialized) toFrame({ method: "ui/notifications/host-context-changed", params: hostContext });
    });
  });
  return container;
}

function setup(ctx) {
  if (ctx.app.platform !== "desktop") return;
  const bridge = ctx.main(contract(ctx));
  const projectPanel = `${ctx.id}:project`;
  function openDashboard() {
    ctx.dialogs.open((dialog) => {
      const container = document.createElement("section");
      container.setAttribute("aria-label", ctx.t("dashboard"));
      // OpenCode's dialog layer is click-through until its content opts in to pointer events.
      container.style.cssText = "width:min(76rem,94vw);height:min(52rem,84vh);display:flex;flex-direction:column;background:var(--background-base);border-radius:.75rem;overflow:hidden;pointer-events:auto";
      const close = document.createElement("button");
      close.type = "button";
      close.textContent = ctx.t("close");
      close.style.cssText = "align-self:end;padding:.6rem 1rem;cursor:pointer";
      close.addEventListener("click", () => dialog.close());
      const view = panelView(ctx, bridge, "dashboard");
      view.style.flex = "1";
      container.append(close, view);
      return container;
    });
  }
  ctx.add(TitlebarItem, () => ({ id: "dashboard", label: ctx.t("dashboard"), icon: "file-tree", run: openDashboard }));
  ctx.add(Command, () => ({ id: "dashboard", title: ctx.t("dashboard"), run: openDashboard }));
  const tab = { id: "project", get title() { return ctx.t("project"); }, closable: "compact" };
  ctx.add(Panel, {
    id: "project", region: "side", width: 420,
    list: (input) => input.open.includes(tab.id) ? [tab] : [],
    render: (props) => panelView(ctx, bridge, "project", () => props.session),
  });
  ctx.add(MenuItem, () => {
    const session = ctx.sessions.current();
    if (!session?.server?.builtin || session.pending) return undefined;
    return {
      id: "project", menu: "session.panel", title: ctx.t("project"), icon: "file-tree",
      opened: ctx.layout.state(projectPanel, session) !== "closed",
      run: () => ctx.layout.open(projectPanel, session),
    };
  });
}

module.exports = { default: Plugin.define({ i18n: copy, main, setup }) };
