window.__ModuleLoader__.load({
  id: "worklog-dsh",
  factory(require) {
    const { createElement: h, useEffect, useRef, useState } = require("react");
    const id = "worklog-dsh";
    const title = "workLog Dashboard";
    const sidebarTitle = "workLog 项目侧栏";
    const api = "api/worklog-dsh";
    const releaseUrl = /^https:\/\/github\.com\/(?:floohubAI|LaudasMe)\/worklog\/releases\/tag\/[A-Za-z0-9.-]+$/i;
    const frameStyle = { border: 0, width: "100%", height: "100%", display: "block" };
    const fallbackReasons = {
      public_missing: "公共 Skill 未安装，已使用随包版本",
      public_incompatible: "公共 Skill 与插件要求不符，已使用随包版本",
      public_batch_mismatch: "公共 Skill 批次不同，已使用同批随包版本",
    };

    async function send(leaf, data) {
      const response = await fetch(api + leaf, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify(data), cache: "no-store",
      });
      return response.json();
    }

    function hostContext({ config, worklogTools }) {
      return {
        client: "dsh",
        locale: document.documentElement.lang || undefined,
        systemLocale: navigator.languages?.[0],
        theme: document.body.hasAttribute("data-ds-dark-theme") ? "dark" : "light",
        config,
        supportsContinue: false,
        updateComponents: ["cli"],
        worklogTools,
      };
    }

    function unavailable(code, message) {
      return { content: [], structuredContent: { state: "unavailable", code, message } };
    }

    function staleView() {
      return unavailable("stale_view", "会话已切换，请重新打开 workLog 面板。");
    }

    function Icon({ size = 20 }) {
      return h("svg", { "aria-hidden": true, width: size, height: size, viewBox: "0 0 20 20" },
        h("path", { d: "M4 4h12v12H4z M7 8h6 M7 12h6", fill: "none", stroke: "currentColor", strokeWidth: 1.5 }));
    }

    function RuntimeDetails({ runtime }) {
      if (!runtime) return null;
      const fallback = fallbackReasons[runtime.reason];
      return h("details", { style: { margin: "4px 12px", overflowWrap: "anywhere" } },
        h("summary", null, fallback || "workLog 运行组件"),
        h("p", null, [runtime.version, runtime.batch].filter(Boolean).join(" · ")),
        h("dl", null, ...[
          ["Skill", runtime.skillPath, runtime.skillSha256],
          ["CLI", runtime.cliPath, runtime.cliSha256],
          ["面板", runtime.panelPath, runtime.panelSha256],
        ].flatMap(([label, path, sha]) => [
          h("dt", { key: label }, label),
          h("dd", { key: label + "-value" }, h("code", null, path), h("br"), h("code", null, sha)),
        ])));
    }

    function SharedPanel({ surface, sessionId, lifetime, visible = true }) {
      const frame = useRef(null);
      const openingSession = useRef(sessionId).current;
      const [assets, setAssets] = useState(null);
      const [error, setError] = useState("");
      useEffect(() => {
        let retired = false;
        let binding;
        const release = () => {
          if (binding) {
            void send("/close", { binding }).catch(() => {});
            binding = undefined;
          }
        };
        async function call(name, args) {
          if (retired || !binding) return staleView();
          return send("/tool", { binding, name, arguments: args });
        }
        const close = () => {
          retired = true;
          release();
        };
        if (lifetime?.aborted) return;
        lifetime?.addEventListener("abort", close, { once: true });
        send("/assets", { surface, sessionId: openingSession }).then(result => {
          if (typeof result?.html === "string" && result.config && result.binding?.viewId) {
            binding = result.binding;
            if (retired) release();
            else setAssets({ ...result, call });
          }
          else if (!retired) setError(result?.message || "无法加载 workLog 页面。");
        }).catch(() => {
          if (!retired) setError("无法连接 workLog 插件，请重新打开面板。");
        });
        return () => {
          lifetime?.removeEventListener("abort", close);
          close();
        };
      }, [surface, openingSession, lifetime]);

      useEffect(() => {
        if (!assets) return;
        let live = true;
        const currentWindow = () => frame.current?.contentWindow;
        const post = (target, message) => {
          if (live && target === currentWindow()) target.postMessage({ jsonrpc: "2.0", ...message }, "*");
        };
        const openTool = surface === "dashboard" ? "open_worklog_dashboard" : "open_worklog_codex_panel";

        async function tool(name, args) {
          if (!args || typeof args !== "object" || Array.isArray(args)) {
            return unavailable("invalid_input", "workLog 面板请求无效。");
          }
          try {
            return await assets.call(name, args);
          } catch {
            return unavailable("bridge_unavailable", "无法读取 workLog 的回执，请重试。");
          }
        }

        async function onMessage(event) {
          const target = currentWindow();
          const message = event.data;
          if (!target || event.source !== target || event.origin !== "null" || message?.jsonrpc !== "2.0") return;

          if (message.method === "ui/notifications/initialized") {
            const result = await tool(openTool, {});
            post(target, { method: "ui/notifications/tool-result", params: result });
            return;
          }
          if (!Number.isSafeInteger(message.id)) return;
          const reply = result => post(target, { id: message.id, result });
          if (message.method === "ui/initialize") {
            reply({
              protocolVersion: "2026-01-26",
              hostInfo: { name: "workLog runtime for DeepSeek Harness", version: assets.runtime?.version ?? "unknown" },
              hostCapabilities: { openLinks: {} }, hostContext: hostContext(assets),
            });
          } else if (message.method === "tools/call") {
            const result = await tool(message.params?.name,
              message.params?.arguments === undefined ? {} : message.params.arguments);
            reply(result);
          } else if (message.method === "ui/open-link") {
            const url = message.params?.url;
            if (typeof url === "string" && releaseUrl.test(url)) {
              window.open(url, "_blank", "noopener,noreferrer");
              reply({});
            } else {
              reply({ isError: true });
            }
          } else {
            post(target, { id: message.id, error: { code: -32601, message: "Method not available." } });
          }
        }

        const observer = new MutationObserver(() => {
          const target = currentWindow();
          if (target) post(target, {
            method: "ui/notifications/host-context-changed", params: hostContext(assets),
          });
        });
        observer.observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
        observer.observe(document.body, { attributes: true, attributeFilter: ["data-ds-dark-theme"] });
        window.addEventListener("message", onMessage);
        return () => {
          live = false;
          observer.disconnect();
          window.removeEventListener("message", onMessage);
        };
      }, [assets, surface]);

      if (!assets) return h("p", { role: error ? "alert" : "status", style: { padding: 16 } },
        error || "正在加载 workLog…");
      return h("div", { hidden: !visible, style: { height: "100%", display: visible ? "flex" : "none", flexDirection: "column" } },
        h(RuntimeDetails, { runtime: assets.runtime }),
        h("iframe", {
          ref: frame, title: surface === "dashboard" ? title : sidebarTitle,
          sandbox: "allow-scripts", srcDoc: assets.html, style: { ...frameStyle, flex: "1 1 0", minHeight: 0 },
        }));
    }

    function apply(ctx) {
      if (typeof ctx.effect !== "function" || typeof ctx.slots?.inject !== "function"
          || typeof ctx.slots?.register !== "function" || typeof ctx.sidebarRightTabs?.register !== "function") {
        throw new Error("DSH 桌面缺少 workLog 所需的 Dashboard 或项目侧栏接口。");
      }

      function Dashboard() {
        return h("section", {
          style: { height: "100%", paddingTop: "var(--dsh-frame-top-clearance, 0px)", boxSizing: "border-box" },
        }, h(SharedPanel, { surface: "dashboard", sessionId: null }));
      }
      function ProjectPane(props) {
        const { tab } = props.useTabInfo();
        const sessionId = props.sessionId;
        return h(SharedPanel, {
          surface: "project", sessionId, visible: tab.visible, lifetime: tab.signal,
        });
      }
      ctx.effect(() => ctx.slots.inject("main",
        () => ctx.slots.register({ name: "main", key: id }, Dashboard)));
      ctx.effect(() => ctx.slots.inject("sidebar.panellist",
        () => ctx.slots.register({ name: "sidebar.panellist", id, order: 120, label: title }, Icon)));
      ctx.effect(() => ctx.sidebarRightTabs.register({
        id, kind: id, title: () => sidebarTitle,
        guide: [{ id, order: 120, title: () => sidebarTitle, icon: Icon }],
      }));
      ctx.effect(() => ctx.slots.inject("sidebar.right.pane.tab",
        () => ctx.slots.register({ name: "sidebar.right.pane.tab", key: id }, ProjectPane)));
    }

    return { inject: ["slots", "sidebarRightTabs", "sidebarRight"], apply };
  },
});
