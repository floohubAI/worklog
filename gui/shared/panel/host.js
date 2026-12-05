  function applyTheme(theme) {
    if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  }

  function openedLink(response) {
    return !!response?.result && !response.result.isError;
  }
  const host = window.parent;
  const initializeId = 1;
  let requestId = initializeId;
  const pendingTools = new Map();
  const post = (message) => host.postMessage({ jsonrpc: "2.0", ...message }, "*");
  const timeout = window.setTimeout(() => {
    showUnavailable({message: t("尚未收到 workLog 数据。请尝试重新打开面板。")});
  }, 8000);

  function callHost(method, params, wait = 8000) {
    const id = ++requestId;
    return new Promise((resolve) => {
      const timer = window.setTimeout(() => {
        pendingTools.delete(id);
        resolve(null);
      }, wait);
      pendingTools.set(id, (result) => {
        window.clearTimeout(timer);
        resolve(result);
      });
      post({ id, method, params });
    });
  }

  async function callTool(name, args, wait) {
    const response = await callHost("tools/call", { name, arguments: args }, wait);
    if (response?.result?.structuredContent) {
      const data = response.result.structuredContent;
      return data.message ? {...data, message: panelMessage(data)} : data;
    }
    return { state: "unavailable", retryable: true, code: response ? "missing_result" : "request_timeout",
      message: response ? t("Codex 未能返回此项结果，请重试。") : t("请求超时，请重试。") };
  }

  function receiveHostMessage(event) {
    const message = event.data;
    if (event.source !== host || message?.jsonrpc !== "2.0") return;

    if (message.id === initializeId && !message.method) {
      if (message.result) {
        post({ method: "ui/notifications/initialized" });
        refresh.disabled = false;
        applyHostContext(message.result.hostContext);
      } else if (message.error) {
        window.clearTimeout(timeout);
        showUnavailable({message: t("无法连接 Codex 面板。请尝试重新打开面板。")});
      }
      return;
    }

    if (message.id !== undefined && ["ping", "ui/resource-teardown"].includes(message.method)) {
      post({ id: message.id, result: {} });
      return;
    }

    if (message.method === "ui/notifications/tool-result") {
      window.clearTimeout(timeout);
      if (!refreshInProgress && !initializedData) acceptView(message.params?.structuredContent);
      return;
    }

    if (message.method === "ui/notifications/host-context-changed") {
      applyHostContext(message.params);
      return;
    }

    if (!message.method && pendingTools.has(message.id)) {
      const finish = pendingTools.get(message.id);
      pendingTools.delete(message.id);
      finish(message);
    }
  }

  function connectHost() {
    window.addEventListener("message", receiveHostMessage);
    post({
      id: initializeId,
      method: "ui/initialize",
      params: {
        appInfo: { name: "worklog-codex-panel", version: "1.0.0" },
        appCapabilities: {},
        protocolVersion: "2026-01-26",
      },
    });
  }
