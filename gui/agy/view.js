// Each Agy entry has its own MCP Apps connection and disposable shared panel.
(() => {
  "use strict";
  const surface = document.documentElement.dataset.surface;
  const sidebar = surface === "project";
  const chooser = document.querySelector("#chooser");
  const projectAction = document.querySelector("#project-action");
  const select = document.querySelector("#project");
  const status = document.querySelector("#status");
  const packed = document.querySelector("#shared-panel").textContent.trim();
  const sharedPanel = new TextDecoder().decode(Uint8Array.from(atob(packed), c => c.charCodeAt(0)));
  const pending = new Map();
  let id = 0;
  let generation = 0;
  let frame;
  let connection;
  let view;
  let frameReady = false;
  let hostContext = {};

  function send(message) {
    window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
  }

  function request(method, params) {
    const current = ++id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(current);
        reject(new Error("Agy 请求超时，请重新打开视图。"));
      }, 20000);
      pending.set(current, message => {
        clearTimeout(timer);
        if (message.error) reject(new Error(message.error.message));
        else resolve(message.result);
      });
      send({ id: current, method, params });
    });
  }

  function showStatus(text) {
    status.textContent = text;
    status.hidden = !text;
  }

  function clearFrame() {
    ++generation;
    frameReady = false;
    frame?.remove();
    frame = undefined;
  }

  function toFrame(message) {
    frame?.contentWindow.postMessage({ jsonrpc: "2.0", ...message }, "*");
  }

  function context() {
    return { ...hostContext, supportsContinue: false, client: "agy" };
  }

  function mount() {
    frame = document.createElement("iframe");
    frame.title = sidebar ? "workLog 项目侧栏" : "workLog Dashboard";
    frame.setAttribute("sandbox", "allow-scripts");
    const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'";
    const html = sharedPanel.replace(/(<html\s[^>]*?)data-surface="project"/i, '$1data-surface="' + surface + '"');
    frame.srcdoc = html.replace("<head>", '<head><meta http-equiv="Content-Security-Policy" content="' + policy + '">');
    chooser.before(frame);
    chooser.open = false;
    projectAction.textContent = "切换项目";
    showStatus("");
  }

  let epoch = 0;
  let closed = false;
  let pageHidden = false;
  let outsideViewport = false;
  let suspended = document.visibilityState === "hidden";
  const call = (name, args) => request("tools/call", { name, arguments: args });
  const closeView = viewId => {
    if (viewId) void call("worklog_agy_close", { viewId }).catch(() => {});
  };

  function waitForProject(current) {
    setTimeout(async () => {
      if (closed || suspended || generation !== current || select.value) return;
      try {
        const result = await call("worklog_agy_autoselect", { viewId: view });
        if (closed || suspended || generation !== current || select.value) return;
        const projectId = result?.structuredContent?.autoProjectId;
        if (projectId && !chooser.open) {
          select.value = projectId;
          mount();
          return;
        }
        if (result?.structuredContent?.state === "ready") waitForProject(current);
      } catch {
        // The next open will establish a fresh view if the host connection is gone.
      }
    }, 3000);
  }

  function invalidate() {
    chooser.hidden = true;
    select.value = "";
    clearFrame();
    closeView(view);
    view = undefined;
    showStatus("正在读取 workLog 项目…");
  }

  function updateVisibility() {
    const hidden = pageHidden || outsideViewport || document.visibilityState === "hidden";
    if (closed || suspended === hidden) return;
    suspended = hidden;
    if (hidden) invalidate();
    else if (connection) void begin();
  }

  async function begin() {
    if (closed || suspended) return;
    clearFrame();
    const current = generation;
    const previousViewId = view;
    view = undefined;
    epoch = 0;
    chooser.hidden = true;
    chooser.open = false;
    projectAction.textContent = "选择项目";
    select.replaceChildren(new Option("请选择项目", ""));
    showStatus("正在读取 workLog 项目…");
    try {
      const result = await call("worklog_agy_view", { surface, ...(previousViewId ? {previousViewId} : {}) });
      const data = result?.structuredContent;
      if (current !== generation) {
        closeView(data?.viewId);
        return;
      }
      if (data?.state !== "ready" || !data.viewId) throw new Error(data?.message || "无法读取 workLog 项目。");
      view = data.viewId;
      if (!sidebar) {
        mount();
        return;
      }
      for (const project of data.projects) select.add(new Option(project.name, project.id));
      chooser.hidden = data.projects.length === 0;
      if (data.autoProjectId) {
        select.value = data.autoProjectId;
        mount();
        return;
      }
      showStatus(data.projects.length ? "尚未识别当前项目。" : "尚无已登记的 workLog 项目。");
      if (data.projects.length) waitForProject(current);
    } catch (error) {
      if (current === generation) showStatus(error.message);
    }
  }

  select.addEventListener("change", async () => {
    if (!view || closed || suspended || !sidebar) return;
    if (!select.value) return begin();
    clearFrame();
    if (document.activeElement === select) projectAction.focus();
    chooser.open = false;
    const current = generation;
    showStatus("正在读取项目…");
    try {
      const result = await call("worklog_agy_select", { viewId: view, projectId: select.value, epoch: ++epoch });
      if (current !== generation) return;
      if (result?.structuredContent?.state !== "ready") {
        throw new Error(result?.structuredContent?.message || "无法选择当前项目。");
      }
      mount();
    } catch (error) {
      if (current === generation) {
        select.value = "";
        projectAction.textContent = "选择项目";
        showStatus(error.message);
      }
    }
  });

  async function handlePanel(message) {
    const { id, method, params } = message;
    if (method === "ui/initialize" && !frameReady) {
      frameReady = true;
      toFrame({ id, result: { protocolVersion: connection.protocolVersion, hostInfo: connection.hostInfo,
        hostCapabilities: { serverTools: {} }, hostContext: context() } });
      return;
    }
    if (!frameReady || !view) return;
    const first = method === "ui/notifications/initialized";
    if (!first && (method !== "tools/call" || !Number.isSafeInteger(id))) return;
    const name = first ? (sidebar ? "open_worklog_codex_panel" : "open_worklog_dashboard") : params?.name;
    const current = generation;
    let result;
    try {
      result = await call("worklog_agy_call", { viewId: view, epoch, name, arguments: first ? {} : params.arguments });
    } catch (error) {
      result = { isError: true, structuredContent: { state: "unavailable", message: error.message } };
    }
    if (current !== generation) return;
    if (result?.structuredContent?.code === "project_context_changed") {
      void begin();
      return;
    }
    toFrame(first ? { method: "ui/notifications/tool-result", params: result } : { id, result });
  }

  function changedSession(next) {
    return ["conversationId", "sessionId", "workspacePaths", "cwd"].some(key =>
      Object.hasOwn(next, key) && JSON.stringify(next[key]) !== JSON.stringify(hostContext[key]));
  }

  window.addEventListener("message", event => {
    const message = event.data;
    if (message?.jsonrpc !== "2.0") return;
    if (frame && event.source === frame.contentWindow && event.origin === "null") {
      void handlePanel(message);
      return;
    }
    if (event.source !== window.parent) return;
    if (!message.method && pending.has(message.id)) {
      const resolve = pending.get(message.id);
      pending.delete(message.id);
      resolve(message);
      return;
    }
    if (message.method === "ui/resource-teardown") {
      closed = true;
      invalidate();
      send({ id: message.id, result: {} });
    } else if (message.method === "ping") {
      send({ id: message.id, result: {} });
    } else if (!closed && message.method === "ui/notifications/tool-input") {
      if (connection) void begin();
    } else if (!closed && message.method === "ui/notifications/host-context-changed") {
      const next = message.params || {};
      const changed = changedSession(next);
      hostContext = { ...hostContext, ...next };
      if (changed && connection) void begin();
      else if (frameReady) toFrame({ method: message.method, params: context() });
    }
  });
  document.addEventListener("visibilitychange", updateVisibility);
  window.addEventListener("pagehide", () => { pageHidden = true; updateVisibility(); });
  window.addEventListener("pageshow", () => { pageHidden = false; updateVisibility(); });
  // Agy can retain a plugin iframe after hiding its pane without tearing the resource down.
  const visibility = new IntersectionObserver(entries => {
    outsideViewport = !entries[entries.length - 1].isIntersecting;
    updateVisibility();
  });
  visibility.observe(document.documentElement);
  request("ui/initialize", { appInfo: { name: "worklog-agy", version: "1.0.0" },
    appCapabilities: {}, protocolVersion: "2026-01-26" }).then(result => {
    if (closed) return;
    connection = result;
    hostContext = { ...result.hostContext, ...hostContext };
    send({ method: "ui/notifications/initialized" });
    void begin();
  }).catch(error => showStatus(error.message));
})();
