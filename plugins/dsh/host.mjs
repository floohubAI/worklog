import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { readFile, realpath, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const name = "worklog-dsh";
export const inject = ["connection", "sessions", "workingDirectory"];

const bundledRoot = fileURLToPath(new URL("./skills/worklog", import.meta.url));
const guiResourceVersion = 2;
const runtimeBatch = "worklog-schema5-v11";
const batchError = "workLog 插件与 CLI／Skill 批次不匹配，请同步更新后重新打开。";
const api = "/api/worklog-dsh";
const updateCheckTool = "run_worklog_update_check";
const memoryTestTool = "test_worklog_memory_backend";
const reportTools = new Set(["read_worklog_report_settings", "save_worklog_report_settings"]);
const toolNames = new Set([
  "open_worklog_dashboard", "open_worklog_codex_panel", "read_worklog_codex_handoff",
  "read_worklog_task_sections", "read_worklog_history", "access_worklog_material", "check_worklog_update",
  "read_worklog_update_status", updateCheckTool, "set_worklog_update_auto",
  "read_worklog_completion_options", "read_worklog_blocker_options", "mutate_worklog_task",
  "worklog_panel_select", ...reportTools,
  "read_worklog_memory_settings", "save_worklog_memory_settings", memoryTestTool,
  "read_worklog_global_overview", "read_worklog_project_overview",
]);
const assetErrors = new Set(["shared_resources_unavailable", "shared_resources_incompatible"]);
const maxOutput = 16 * 1024 * 1024;
const maxRequest = 256 * 1024;
const unavailable = (code, message) => ({ state: "unavailable", code, message });
const stale = () => unavailable("stale_view", "面板已关闭或切换项目，请重新打开 workLog 面板。");
const invalid = () => unavailable("invalid_input", "workLog 面板请求无效。");

function panelEnvironment() {
  const env = { ...process.env };
  for (const marker of ["CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "WORKLOG_CODEX_SKILL",
    "OPENCODE_SESSION_ID", "OPENCODE", "AI_AGENT", "WORKLOG_CHAT_HOST",
    "DSH_SESSION_ID", "DSH_PTY_SESSION_ID", "DSH_SHELL",
    "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_ROOT_CONVERSATION_ID"]) {
    delete env[marker];
  }
  return env;
}

function runPython(skillRoot, script, args, payload, { timeout = 30_000, commit = false } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn("python3", ["-B", join(skillRoot, "scripts", script), ...args], {
      env: panelEnvironment(), ...(commit ? {} : { timeout }),
    });
    const chunks = [];
    let size = 0;
    child.stdout.on("data", chunk => {
      size += chunk.length;
      if (size > maxOutput) {
        if (!commit) child.kill();
      }
      else chunks.push(chunk);
    });
    child.stderr.resume();
    child.on("error", reject);
    child.stdin.on("error", reject);
    child.on("close", code => {
      if (size > maxOutput || code === null) {
        reject(new Error("workLog Python bridge stopped or exceeded its output limit."));
        return;
      }
      try {
        const result = JSON.parse(Buffer.concat(chunks).toString("utf8"));
        resolve({ code, result });
      } catch (error) {
        reject(error);
      }
    });
    child.stdin.end(payload === undefined ? undefined : JSON.stringify(payload));
  });
}

const digest = bytes => createHash("sha256").update(bytes).digest("hex");
async function loadSkill(root, source) {
  const directory = await realpath(root);
  const path = join(directory, "SKILL.md");
  const cliPath = join(directory, "scripts", "worklog.py");
  const bridgePath = join(directory, "scripts", "panel_bridge.py");
  const panelPath = join(directory, "gui", "panel.html");
  const manifestPath = join(directory, "scripts", "release-version.json");
  const paths = [path, cliPath, bridgePath, panelPath, manifestPath];
  if ((await Promise.all(paths.map(file => realpath(file)))).some((real, i) => real !== paths[i])) {
    throw new Error("workLog Skill 包含外部运行资源链接。");
  }
  const [skillContents, cli, bridge, panel, manifest] = await Promise.all(paths.map(file => readFile(file)));
  const document = skillContents.toString("utf8");
  const frontmatter = /^---\r?\n([\s\S]+?)\r?\n---\r?\n/.exec(document);
  const description = frontmatter?.[1].match(/^description: (.+)$/m)?.[1].trim();
  const { version, runtimeBatch: batch } = JSON.parse(manifest);
  if (!description || typeof version !== "string" || !/^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(version)) {
    throw new Error("workLog Skill 缺少有效的说明或发布版本。");
  }
  return {
    version, batch, cliPath, bridgePath, panelPath,
    skillSha256: digest(skillContents), cliSha256: digest(cli), bridgeSha256: digest(bridge), panelSha256: digest(panel),
    definition: {
      name: "worklog", description, source, path, resourceBase: { kind: "directory", path: directory },
      content: document.slice(frontmatter[0].length).trim(),
    },
  };
}

function supportsRevision(version, minimum) {
  const parts = version.slice(1).split(".").map(Number);
  const baseline = minimum.slice(1).split(".").map(Number);
  if (parts[0] !== baseline[0]) return false;
  return parts[1] === baseline[1] ? parts[2] >= baseline[2] : parts[1] > baseline[1];
}

async function validatedPanel(skill, surface) {
  const { code, result } = await runPython(bundledRoot, "panel_assets.py",
    ["--skill", skill.definition.resourceBase.path, "--surface", surface]);
  if (code !== 0 || typeof result?.html !== "string" || result.config?.version !== guiResourceVersion
      || result.config?.panelSha256 !== skill.panelSha256) {
    return unavailable(assetErrors.has(result?.code) ? result.code : "shared_resources_unavailable",
      "无法加载兼容的 workLog 页面，请重新安装 workLog 插件。");
  }
  return result;
}

async function chooseSkill() {
  const bundled = await loadSkill(bundledRoot, "bundled");
  if (bundled.batch !== runtimeBatch || !(await validatedPanel(bundled, "dashboard")).html) {
    throw new Error(batchError);
  }
  const publicRoot = join(homedir(), ".agents", "skills", "worklog");
  try {
    await stat(publicRoot);
  } catch (error) {
    return { skill: bundled, reason: error.code === "ENOENT" ? "public_missing" : "public_incompatible" };
  }
  try {
    const shared = await loadSkill(publicRoot, "user-agents");
    if (shared.batch !== runtimeBatch) return { skill: bundled, reason: "public_batch_mismatch" };
    const root = shared.definition.resourceBase.path;
    const required = [shared.cliPath, join(root, "scripts", "panel_assets.py"),
      join(root, "scripts", "panel_bridge.py")];
    const scripts = await Promise.all(required.map(path => stat(path)));
    if (!supportsRevision(shared.version, bundled.version) || scripts.some(file => !file.isFile())
        || (shared.version === bundled.version
          && (shared.cliSha256 !== bundled.cliSha256 || shared.bridgeSha256 !== bundled.bridgeSha256))) {
      return { skill: bundled, reason: "public_incompatible" };
    }
    // The installed bundle validates the public assets against its own supported contract.
    if ((await validatedPanel(shared, "dashboard")).html) {
      return { skill: shared, reason: null };
    }
  } catch {
    // Leave the existing public Skill in place when it cannot be used.
  }
  return { skill: bundled, reason: "public_incompatible" };
}

async function readJson(request) {
  if (request.headers.get("content-type")?.split(";", 1)[0] !== "application/json" || !request.body) {
    return undefined;
  }
  let size = 0;
  const chunks = [];
  for await (const chunk of request.body) {
    size += chunk.length;
    if (size > maxRequest) return undefined;
    chunks.push(chunk);
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    return value && typeof value === "object" && !Array.isArray(value) ? value : undefined;
  } catch {
    return undefined;
  }
}

export async function apply(ctx) {
  if (typeof ctx.connection?.fetch?.register !== "function") {
    throw new Error("DSH 桌面缺少 workLog 所需的请求路由接口。");
  }

  const { skill, reason } = await chooseSkill();
  const { definition, version, cliPath } = skill;
  const skillRoot = definition.resourceBase.path;
  const runtime = { source: definition.source, skillPath: definition.path, version, cliPath, reason,
    batch: skill.batch, bridgePath: skill.bridgePath, panelPath: skill.panelPath,
    skillSha256: skill.skillSha256, cliSha256: skill.cliSha256, bridgeSha256: skill.bridgeSha256,
    panelSha256: skill.panelSha256 };
  const views = new Map();

  async function bridge(target, name, args = {}) {
    const { surface, directory, panelViewId } = target;
    const { result } = await runPython(skillRoot, "panel_bridge.py", [], {
      runtimeBatch, client: "dsh", surface, directory, panelViewId, name, arguments: args,
    }, {
      timeout: name === memoryTestTool ? 330_000 : name === updateCheckTool ? 120_000 : 30_000,
      commit: name === "mutate_worklog_task",
    });
    return result;
  }

  function route(leaf, action, fail) {
    ctx.connection.fetch.register({
      path: api + leaf,
      methods: ["POST"],
      requestBody: "streaming",
      async fetch(request) {
        try {
          // The public Skill can be replaced while the plugin process is open.
          if (leaf !== "/close") {
            const current = await loadSkill(skillRoot, definition.source).catch(() => undefined);
            if (!current || current.batch !== runtimeBatch || current.version !== version
                || current.definition.path !== definition.path || current.cliSha256 !== skill.cliSha256
                || current.skillSha256 !== skill.skillSha256 || current.bridgeSha256 !== skill.bridgeSha256
                || current.panelSha256 !== skill.panelSha256) {
              const mismatch = unavailable("runtime_batch_mismatch", batchError);
              return Response.json(leaf === "/tool" ? { content: [], structuredContent: mismatch } : mismatch);
            }
          }
          const response = await action(await readJson(request));
          return Response.json(response, { headers: { "cache-control": "no-store" } });
        } catch {
          return Response.json(fail, { status: 500, headers: { "cache-control": "no-store" } });
        }
      },
    });
  }

  route("/assets", async body => {
    if (!body) return invalid();
    const { surface, sessionId } = body;
    if (surface === "dashboard" ? sessionId !== null : surface !== "project") return invalid();
    if (surface === "project" && (typeof ctx.sessions?.get !== "function"
        || typeof ctx.workingDirectory?.get !== "function")) {
      return unavailable("dsh_host_unsupported", "DSH 桌面缺少 workLog 项目侧栏所需的会话或工作目录接口。");
    }
    const session = typeof sessionId === "string" ? ctx.sessions.get(sessionId) : undefined;
    const cwd = session && ctx.workingDirectory.get(session);
    const directory = cwd ? await realpath(cwd).catch(() => null) : null;
    const assets = await validatedPanel(skill, surface);
    if (!assets.html) return assets;
    const viewId = randomUUID();
    const target = { surface, directory, panelViewId: viewId };
    const opened = await bridge(target, "worklog_panel_open");
    if (opened.structuredContent?.state !== "ready") return opened.structuredContent;
    views.set(viewId, target);
    const worklogTools = [...toolNames].filter(name => surface === "dashboard" || (!reportTools.has(name) && name !== memoryTestTool));
    return { ...assets, binding: { viewId }, runtime, worklogTools };
  }, unavailable("shared_resources_unavailable", "无法加载 workLog 页面，请检查 Python 3 并重新安装插件。"));

  route("/close", async body => {
    const key = body?.binding?.viewId;
    const target = views.get(key);
    views.delete(key);
    if (target) await bridge(target, "worklog_panel_close");
    return {};
  }, unavailable("stale_view", "当前 workLog 面板视图已经失效。"));

  route("/tool", async body => {
    if (!body || !toolNames.has(body.name) || !body.arguments || typeof body.arguments !== "object"
        || Array.isArray(body.arguments)) return { content: [], structuredContent: invalid() };
    const key = body.binding?.viewId;
    const target = views.get(key);
    if (!target || target.switching || Object.keys(body.binding).length !== 1) return { content: [], structuredContent: stale() };
    if (body.name === memoryTestTool && target.surface !== "dashboard") {
      return { content: [], structuredContent: unavailable("dashboard_required", "请从 Dashboard 配置及测试记忆后台。") };
    }
    if (reportTools.has(body.name) && target.surface !== "dashboard") {
      return { content: [], structuredContent: unavailable("dashboard_required", "请从 Dashboard 打开报表设置。") };
    }
    if (body.name === "worklog_panel_select") {
      if (target.surface !== "project" || typeof body.arguments.projectId !== "string"
          || Object.keys(body.arguments).length !== 1) return { content: [], structuredContent: invalid() };
      const next = { ...target, panelViewId: randomUUID(), directory: null, switching: true };
      views.set(key, next);
      await bridge(target, "worklog_panel_close");
      if (views.get(key) !== next) return { content: [], structuredContent: stale() };
      const opened = await bridge(next, "worklog_panel_open");
      if (views.get(key) !== next) {
        await bridge(next, "worklog_panel_close");
        return { content: [], structuredContent: stale() };
      }
      next.switching = false;
      if (opened.structuredContent?.state !== "ready") return opened;
      return bridge(next, "open_worklog_codex_panel", body.arguments);
    }
    const result = await bridge(target, body.name, body.arguments);
    if (body.name === "open_worklog_dashboard" && result.structuredContent?.state === "ready") {
      result.structuredContent.runtime = runtime;
    }
    return result;
  }, { content: [], structuredContent: unavailable("bridge_unavailable", "无法调用 workLog，请检查 Python 3 后重试。") });
}
