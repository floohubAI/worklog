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

  function request(method, params, wait = 20000) {
    const current = ++id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(current);
        reject(new Error("Agy 请求超时，请重新打开视图。"));
      }, wait);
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
  const call = (name, args, wait) => request("tools/call", { name, arguments: args }, wait);
  const closeView = viewId => viewId ? call("worklog_agy_close", { viewId }).catch(() => {}) : Promise.resolve();

  function invalidate() {
    chooser.hidden = true;
    select.value = "";
    clearFrame();
    const retired = view;
    view = undefined;
    showStatus("正在读取 workLog 项目…");
    return closeView(retired);
  }

  async function begin() {
    if (closed) return;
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
      for (const project of data.projects) select.add(new Option(`${project.name} · ${project.path}`, project.id));
      chooser.hidden = data.projects.length === 0;
      select.value = data.suggestedProjectId || "";
      if (select.value) {
        await selectProject();
      } else {
        showStatus(data.projects.length ? "尚未识别当前项目。" : "尚无已登记的 workLog 项目。");
      }
    } catch (error) {
      if (current === generation) showStatus(error.message);
    }
  }

  async function selectProject() {
    if (!view || closed || !sidebar) return;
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
  }
  select.addEventListener("change", selectProject);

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
      const wait = name === "test_worklog_memory_backend" ? 340_000 : undefined;
      result = await call("worklog_agy_call", { viewId: view, epoch, name, arguments: first ? {} : params.arguments }, wait);
    } catch (error) {
      result = { isError: true, structuredContent: { state: "unavailable", message: error.message } };
    }
    if (current !== generation) return;
    toFrame(first ? { method: "ui/notifications/tool-result", params: result } : { id, result });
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
      void invalidate().then(() => send({ id: message.id, result: {} }));
    } else if (message.method === "ping") {
      send({ id: message.id, result: {} });
    } else if (!closed && message.method === "ui/notifications/host-context-changed") {
      hostContext = { ...hostContext, ...message.params };
      if (frameReady) toFrame({ method: message.method, params: context() });
    }
  });
  request("ui/initialize", { appInfo: { name: "worklog-agy", version: "1.0.0" },
    appCapabilities: {}, protocolVersion: "2026-01-26" }).then(result => {
    if (closed) return;
    connection = result;
    hostContext = { ...result.hostContext, ...hostContext };
    send({ method: "ui/notifications/initialized" });
    void begin();
  }).catch(error => showStatus(error.message));
})();
