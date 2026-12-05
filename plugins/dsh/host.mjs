import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFile, realpath, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const name = "worklog-dsh";
export const inject = ["connection", "sessions", "workingDirectory", "skills"];

const bundledRoot = fileURLToPath(new URL("./skills/worklog", import.meta.url));
const guiResourceVersion = 2;
const runtimeBatch = "worklog-schema5-v10";
const batchError = "workLog 插件与 CLI／Skill 批次不匹配，请同步更新后重新打开。";
const api = "/api/worklog-dsh";
const updateCheckTool = "run_worklog_update_check";
const reportTools = new Set(["read_worklog_report_settings", "save_worklog_report_settings"]);
const toolNames = new Set([
  "open_worklog_dashboard", "open_worklog_codex_panel", "read_worklog_codex_handoff",
  "read_worklog_task_sections", "read_worklog_history", "access_worklog_material", "check_worklog_update",
  "read_worklog_update_status", updateCheckTool, "set_worklog_update_auto", "open_worklog_update_detail",
  "read_worklog_completion_options", "read_worklog_blocker_options", "mutate_worklog_task", ...reportTools,
]);
const assetErrors = new Set(["shared_resources_unavailable", "shared_resources_incompatible"]);
const maxOutput = 16 * 1024 * 1024;
const maxRequest = 256 * 1024;
const unavailable = (code, message) => ({ state: "unavailable", code, message });
const stale = () => unavailable("stale_view", "会话或工作目录已变化，请重新打开 workLog 面板。");
const invalid = () => unavailable("invalid_input", "workLog 面板请求无效。");

function runPython(skillRoot, script, args, payload, timeout = 30_000) {
  return new Promise((resolve, reject) => {
    const child = spawn("python3", ["-B", join(skillRoot, "scripts", script), ...args], { timeout });
    const chunks = [];
    let size = 0;
    child.stdout.on("data", chunk => {
      size += chunk.length;
      if (size > maxOutput) child.kill();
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

async function loadSkill(root, source) {
  const directory = await realpath(root);
  const path = join(directory, "SKILL.md");
  const [document, manifest] = await Promise.all([
    readFile(path, "utf8"),
    readFile(join(directory, "scripts", "release-version.json"), "utf8"),
  ]);
  const frontmatter = /^---\r?\n([\s\S]+?)\r?\n---\r?\n/.exec(document);
  const description = frontmatter?.[1].match(/^description: (.+)$/m)?.[1].trim();
  const { version, runtimeBatch: batch } = JSON.parse(manifest);
  if (!description || typeof version !== "string" || !/^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(version)) {
    throw new Error("workLog Skill 缺少有效的说明或发布版本。");
  }
  return {
    version, batch,
    cliPath: join(directory, "scripts", "worklog.py"),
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

async function chooseSkill() {
  const bundled = await loadSkill(bundledRoot, "bundled");
  const publicRoot = join(homedir(), ".agents", "skills", "worklog");
  try {
    await stat(publicRoot);
  } catch (error) {
    return { skill: bundled, reason: error.code === "ENOENT" ? "public_missing" : "public_incompatible" };
  }
  try {
    const shared = await loadSkill(publicRoot, "user-agents");
    if (shared.batch !== runtimeBatch) return { skill: shared, reason: "runtime_batch_mismatch" };
    const root = shared.definition.resourceBase.path;
    const required = [shared.cliPath, join(root, "scripts", "panel_assets.py"),
      join(root, "scripts", "panel_bridge.py")];
    const scripts = await Promise.all(required.map(path => stat(path)));
    if (!supportsRevision(shared.version, bundled.version) || scripts.some(file => !file.isFile())) {
      return { skill: bundled, reason: "public_incompatible" };
    }
    // The installed bundle validates the public assets against its own supported contract.
    const { code, result } = await runPython(bundledRoot, "panel_assets.py",
      ["--skill", root, "--surface", "dashboard"]);
    if (code === 0 && result?.config?.version === guiResourceVersion && typeof result.html === "string") {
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

function registerWorklogSkill(ctx, definition) {
  ctx.skills.register(definition);
  const mounted = new Map();
  let active = true;

  // Desktop presets discover filesystem skills in their own scope, ahead of
  // host-global registrations. Select the same runtime in a new agent's
  // scope when that discovery would otherwise pick a different user copy.
  const scopedSkill = {
    name: "worklog-dsh-agent-skill",
    inject: ["skills"],
    apply(agentContext) {
      agentContext.skills.register(definition);
    },
  };
  ctx.on("agent/created", async ({ agent, signal }) => {
    try {
      const cwd = ctx.workingDirectory.get(agent.session);
      const current = (await ctx.skills.list({ scope: agent, cwd, signal }))
        .find(skill => skill.name === definition.name);
      if (!active || signal?.aborted || current?.source === "project-dsh"
          || current?.source === "project-agents" || current?.path === definition.path) return;
      const fiber = agent.ctx.plugin(scopedSkill);
      mounted.set(agent, fiber);
      await fiber;
    } catch (error) {
      if (active && !signal?.aborted) ctx.logger.warn("无法为当前会话注册 workLog Skill。", error);
    }
  });
  ctx.on("agent/disposed", ({ agent }) => {
    const fiber = mounted.get(agent);
    mounted.delete(agent);
    return fiber?.dispose();
  });
  ctx.effect(() => () => {
    active = false;
    const fibers = [...mounted.values()];
    mounted.clear();
    return Promise.all(fibers.map(fiber => fiber.dispose()));
  }, "workLog scoped skills");
}

export async function apply(ctx) {
  const { skill, reason } = await chooseSkill();
  const { definition, version, cliPath } = skill;
  const skillRoot = definition.resourceBase.path;
  const runtime = { source: definition.source, skillPath: definition.path, version, cliPath, reason };
  registerWorklogSkill(ctx, definition);
  const reportSettingsViewId = randomUUID();

  async function binding(surface, sessionId) {
    if (surface === "dashboard" && sessionId === null) {
      return { surface, sessionId, directory: null, reportSettingsViewId };
    }
    if (surface !== "project" || typeof sessionId !== "string" || !sessionId || sessionId.length > 128) {
      return undefined;
    }
    const session = ctx.sessions.get(sessionId);
    if (!session) return undefined;
    const workingDirectory = ctx.workingDirectory.get(session);
    try {
      return { surface, sessionId, directory: await realpath(workingDirectory) };
    } catch {
      return undefined;
    }
  }

  function route(leaf, action, fail) {
    ctx.connection.fetch.register({
      path: api + leaf,
      methods: ["POST"],
      requestBody: "streaming",
      async fetch(request) {
        try {
          // The public Skill can be replaced while the plugin process is open.
          const manifest = JSON.parse(await readFile(join(skillRoot, "scripts", "release-version.json"), "utf8"));
          if (skill.batch !== runtimeBatch || manifest.runtimeBatch !== runtimeBatch) {
            const mismatch = unavailable("runtime_batch_mismatch", batchError);
            return Response.json(leaf === "/tool" ? { content: [], structuredContent: mismatch } : mismatch);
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
    const target = await binding(body.surface, body.sessionId);
    if (!target) return stale();
    const { code, result } = await runPython(skillRoot, "panel_assets.py",
      ["--skill", skillRoot, "--surface", target.surface]);
    if (code !== 0 || typeof result?.html !== "string" || result.config?.version !== guiResourceVersion) {
      return unavailable(
        assetErrors.has(result?.code) ? result.code : "shared_resources_unavailable",
        "无法加载兼容的 workLog 页面，请重新安装 workLog 插件。",
      );
    }
    const worklogTools = [...toolNames].filter(name => target.surface === "dashboard" || !reportTools.has(name));
    return { ...result, binding: target, runtime, worklogTools };
  }, unavailable("shared_resources_unavailable", "无法加载 workLog 页面，请检查 Python 3 并重新安装插件。"));

  route("/tool", async body => {
    if (!body || !toolNames.has(body.name) || !body.arguments || typeof body.arguments !== "object"
        || Array.isArray(body.arguments)) return { content: [], structuredContent: invalid() };
    const target = await binding(body.binding?.surface, body.binding?.sessionId);
    if (!target || target.directory !== body.binding.directory) {
      return { content: [], structuredContent: stale() };
    }
    if (reportTools.has(body.name)) {
      if (target.surface !== "dashboard") {
        return { content: [], structuredContent: unavailable("dashboard_required", "请从 Dashboard 打开报表设置。") };
      }
      if (body.binding.reportSettingsViewId !== reportSettingsViewId) {
        return { content: [], structuredContent: stale() };
      }
    }
    const { result } = await runPython(skillRoot, "panel_bridge.py", [], {
      runtimeBatch, client: "dsh", ...target, name: body.name, arguments: body.arguments,
    }, body.name === updateCheckTool ? 120_000 : undefined);
    if (body.name === "open_worklog_dashboard" && result.structuredContent?.state === "ready") {
      result.structuredContent.runtime = runtime;
    }
    return result;
  }, { content: [], structuredContent: unavailable("bridge_unavailable", "无法调用 workLog，请检查 Python 3 后重试。") });
}
