// The SDK shell supplies the project binding. All adapter and Python code runs from the tested packages.
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import vm from "node:vm";

const [client, plugin, project, mutation] = process.argv.slice(2);
const read = { name: "open_worklog_codex_panel", arguments: {} };
const write = { name: "mutate_worklog_task", arguments: JSON.parse(mutation) };
const binding = { surface: "project", sessionId: "s4-check", directory: project };
let replies;
if (client === "dsh") {
  const { apply } = await import(pathToFileURL(join(plugin, "host.mjs")));
  const routes = new Map();
  await apply({
    skills: { register() {} }, sessions: { get: id => ({ id }) },
    workingDirectory: { get: () => project }, on() {}, effect(fn) { fn(); },
    connection: { fetch: { register: route => routes.set(route.path, route) } },
  });
  async function call(payload) {
    const path = "/api/worklog-dsh/tool";
    const request = new Request("https://test.invalid" + path, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ binding, ...payload }),
    });
    return (await (await routes.get(path).fetch(request)).json()).structuredContent;
  }
  replies = [await call(read), await call(write)];
} else {
  const filename = join(plugin, "gui-experimental.cjs");
  const require = createRequire(filename);
  const module = { exports: {} };
  vm.runInNewContext(await readFile(filename, "utf8"), { module, require: id => {
    if (id === "@opencode/plugin/gui") return { Ipc: { define: v => v }, Plugin: { define: v => v } };
    if (id === "effect") return { Schema: {} };
    if (id === "solid-js") return {};
    return require(id);
  } });
  let handlers;
  module.exports.default.main({ id: "worklog", provide: (_, value) => { handlers = value; } });
  async function call(payload) {
    return JSON.parse(await handlers.call(JSON.stringify({ ...binding, ...payload }))).structuredContent;
  }
  replies = [await call(read), await call(write)];
}
console.log(JSON.stringify(replies));
