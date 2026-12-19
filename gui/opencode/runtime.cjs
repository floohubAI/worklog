const { homedir } = require("node:os");
const { join } = require("node:path");
const { env: processEnvironment } = require("node:process");

const runtimeBatch = "worklog-schema5-v11";
function skillRoot() {
  return join(homedir(), ".agents", "skills", "worklog");
}

function adapterEnvironment(sessionId, parent = processEnvironment) {
  const env = { ...parent };
  for (const marker of ["CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "WORKLOG_CODEX_SKILL",
    "DSH_SESSION_ID", "DSH_PTY_SESSION_ID", "DSH_SHELL", "WORKLOG_CHAT_HOST", "OPENCODE_SESSION_ID", "OPENCODE", "AI_AGENT"]) {
    delete env[marker];
  }
  if (sessionId) Object.assign(env, { OPENCODE_SESSION_ID: sessionId, OPENCODE: "1", AI_AGENT: "opencode" });
  return env;
}

module.exports = { adapterEnvironment, runtimeBatch, skillRoot };
