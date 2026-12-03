const { Ipc, Plugin } = require("@opencode/plugin/gui");
const { Schema } = require("effect");
const { appendFileSync, existsSync, readFileSync } = require("node:fs");
const { createHash, randomUUID } = require("node:crypto");
const { join } = require("node:path");
const { execFileSync, spawn, spawnSync } = require("node:child_process");
const token = (ctx) => Ipc.define({ id: `${ctx.id}.probe`, methods: {
  event: { input: Schema.String }, fixtures: { output: Schema.String },
  schedule: { output: Schema.String },
  evaluate: { input: Schema.String, output: Schema.String },
  pointer: { input: Schema.String },
  materialReceipt: { input: Schema.String, output: Schema.String },
  task: { input: Schema.String, output: Schema.String },
  lock: {}, unlock: {},
  asset: { input: Schema.String, output: Schema.String },
} });
function main(ctx) {
  const root = ctx.options.workspace;
  if (typeof root !== "string" || process.env.OPENCODE_DESKTOP_TEST_ROOT !== join(root, "desktop-profile")) {
    throw new Error("Test instance required");
  }
  // OpenCode Desktop requires the original HOME during startup. Only the isolated main process adopts the fixture HOME.
  process.env.HOME = join(root, "home");
  const skill = join(process.env.HOME, ".agents/skills/worklog");
  const cli = join(skill, "scripts/worklog.py");
  const record = (event) => appendFileSync(join(root, "probe.jsonl"), event + "\n");
  const fixtures = JSON.parse(readFileSync(join(root,"fixtures.json"),"utf8"));
  let lock;
  ctx.provide(token(ctx), {
    event: record,
    schedule() {
      const label = ctx.options.scheduleLabel;
      if (!label) return "null";
      if (!label.startsWith("ai.floohub.worklog.weekly.isolated.")) throw Error("隔离验收后台任务标签无效");
      const status = spawnSync("/bin/launchctl", ["print", `gui/${process.getuid()}/${label}`]);
      if (status.error || status.signal) throw Error("无法检查隔离验收后台任务");
      return JSON.stringify({
        label, registered: status.status === 0,
        plist: existsSync(join(process.env.HOME, "Library/LaunchAgents", `${label}.plist`)),
      });
    },
    async fixtures() {
      const endpoint = ctx.serverEndpoints.get("sidecar");
      if (!endpoint?.sameMachine) throw new Error("Expected isolated local sidecar");
      for (const [index, item] of fixtures.entries()) {
        const result = await fetch(new URL("/api/session",endpoint.url),{
          method:"POST",headers:{...endpoint.headers,"content-type":"application/json"},
          body:JSON.stringify({location:{directory:item.directory},title:`Fixture ${index+1}`}),
        });
        if (!result.ok) throw Error("Synthetic session HTTP " + result.status);
        const {data}=await result.json();
        item.sessionId=data.id;
      }
      return JSON.stringify(fixtures);
    },
    async evaluate(payload, caller) {
      const { surface, script } = JSON.parse(payload);
      const frames = ctx.windows.get(caller.window)?.webContents.mainFrame.framesInSubtree || [];
      for (const frame of frames) {
        if (frame.url === "about:srcdoc"
          && await frame.executeJavaScript("document.documentElement.dataset.surface") === surface) {
          return JSON.stringify(await frame.executeJavaScript(script, true) ?? null);
        }
      }
      return "null";
    },
    async pointer(payload, caller) {
      const { selector, host, surface } = JSON.parse(payload);
      const window = ctx.windows.get(caller.window);
      const web = window?.webContents;
      if (!web) throw new Error("验收窗口不可用");
      if (ctx.options.materials) web.setBackgroundThrottling?.(false);
      let target = web.mainFrame;
      if (!host) {
        for (const item of web.mainFrame.framesInSubtree) {
          if (item.url === "about:srcdoc"
            && await item.executeJavaScript("document.documentElement.dataset.surface") === surface) {
            target = item;
            break;
          }
        }
        if (target === web.mainFrame) throw new Error("验收资料所在 iframe 不可用");
      }
      const inner = await target.executeJavaScript(`(() => {
        const element = document.querySelector(${JSON.stringify(selector)});
        if (!element) return null;
        element.scrollIntoView({ block: "nearest", inline: "nearest" });
        const box = element.getBoundingClientRect();
        return { x: box.left + box.width / 2, y: box.top + box.height / 2, width: innerWidth, height: innerHeight };
      })()`);
      if (!inner) throw new Error(`找不到鼠标测试目标 ${selector}`);
      let point = { x: inner.x, y: inner.y };
      if (!host) {
        const outer = await web.mainFrame.executeJavaScript(`(() => {
          const frame = [...document.querySelectorAll('iframe')].find(frame =>
            frame.srcdoc.includes(${JSON.stringify(`data-surface="${surface}"`)}) && frame.getBoundingClientRect().width);
          if (!frame) return null;
          const box = frame.getBoundingClientRect();
          return { left: box.left, top: box.top, width: box.width, height: box.height };
        })()`);
        if (!outer) throw new Error("Dashboard iframe 不可见");
        point = {
          x: outer.left + inner.x * outer.width / inner.width,
          y: outer.top + inner.y * outer.height / inner.height,
        };
      }
      const hit = await web.mainFrame.executeJavaScript(
        `document.elementFromPoint(${point.x}, ${point.y})?.tagName`,
      );
      record(JSON.stringify({ phase: "pointer-target", surface, selector, hit }));
      web.debugger.attach("1.3");
      try {
        await web.debugger.sendCommand("Input.dispatchMouseEvent", { type: "mouseMoved", ...point });
        await web.debugger.sendCommand("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", buttons: 1, clickCount: 1, ...point });
        await web.debugger.sendCommand("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", buttons: 0, clickCount: 1, ...point });
      } finally {
        web.debugger.detach();
      }
    },
    materialReceipt(payload) {
      if (!ctx.options.materials) throw new Error("资料验收未启用");
      const { kind, clipboardBefore, expected } = JSON.parse(payload);
      if (kind === "clipboard") {
        const executable = join(root, "clipboard");
        const state = join(root, "clipboard-state.json");
        const options = { encoding: "utf8", timeout: 5000 };
        if (clipboardBefore === undefined) return execFileSync(executable, ["guard", state], options);
        if (!fixtures.some(({ material }) => [material.missing, material.noBase].includes(expected))) {
          throw new Error("剪贴板回读只允许合成失败路径");
        }
        return execFileSync(executable, ["confirm", state, String(clipboardBefore), expected], options);
      }
      const name = kind === "file" ? "file-receipts.jsonl" : "browser-receipts.jsonl";
      const text = readFileSync(join(root, name), "utf8");
      return JSON.stringify(text.slice(0, text.lastIndexOf("\n") + 1).trim().split("\n").filter(Boolean).map(JSON.parse));
    },
    lock() {
      return new Promise((resolve, reject) => {
        const file=join(fixtures[0].directory,".worklog/worklog.sqlite3");
        lock=spawn("python3",["-B","-u","-c", "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); db.execute('BEGIN IMMEDIATE'); print('locked'); sys.stdin.readline(); db.rollback()",file]);
        lock.once("error",reject);
        lock.once("exit",(code)=>{if(code)reject(new Error(`SQLite guard exit ${code}`));});
        lock.stdout.once("data",()=>resolve());
      });
    },
    unlock() { lock?.stdin.end("release\n"); },
    asset(payload) {
      const { surface, html } = JSON.parse(payload);
      const rendered = JSON.parse(execFileSync("python3", ["-B", join(skill, "scripts/panel_assets.py"),
        "--skill", skill, "--surface", surface], { encoding: "utf8" }));
      if (html.replace(/<meta http-equiv="Content-Security-Policy"[^>]*>/i, "") !== rendered.html) {
        throw new Error("Frame differs from the installed shared page");
      }
      const sha = (path) => createHash("sha256").update(readFileSync(path)).digest("hex");
      const release = JSON.parse(execFileSync("python3", ["-B", cli, "release-version"], { encoding: "utf8" }));
      return JSON.stringify({ surface, skill, cli, release: release.result.release_version,
        html: sha(join(skill, "gui/panel.html")), config: sha(join(skill, "gui-resource.json")) });
    },
    task(payload) {
      const { index, number, priority } = JSON.parse(payload);
      const item = fixtures[index];
      const run = (command, args, input) => JSON.parse(execFileSync("python3",["-B",cli,"--project",item.directory,command,...args],{input,encoding:"utf8"}));
      const task = run("task-get",[number]).result;
      if (priority === undefined) return JSON.stringify(task);
      const input = JSON.stringify({ operation_id:randomUUID(),project_id:item.project_id,data_generation:item.data_generation,
        task_id:task.task_id,expected_revision:task.revision,priority });
      return JSON.stringify(run("task-set-priority",[],input).result.task);
    },
  });
  record(JSON.stringify({ phase:"main",version:ctx.app.version }));
}
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(fn,name) {
  for (let i=0;i<100;i++) { const value=await fn(); if(value) return value; await pause(100); }
  throw new Error(`Timeout: ${name}`);
}
function setup(ctx) {
  const probe=ctx.main(token(ctx));
  const observe=(phase,detail={})=>probe.event(JSON.stringify({phase,...detail}));
  let surface = "dashboard";
  const frame = async (code) => JSON.parse(await probe.evaluate(JSON.stringify({ surface,
    script: `(()=>{const q=(s)=>document.querySelector(s);return (${code});})()`,
  })));
  const mouse = (selector, host = false) => probe.pointer(JSON.stringify({ selector, host, surface }));
  const click = async (selector) => {
    if (surface === "dashboard") {
      await until(() => frame(`!!q(${JSON.stringify(selector)})`), selector);
      await mouse(selector);
      return;
    }
    await until(() => frame(`q(${JSON.stringify(selector)})?.click() === undefined && !!q(${JSON.stringify(selector)})`), selector);
  };
  const task=async (index,number,priority)=>JSON.parse(await probe.task(JSON.stringify({index,number,priority})));
  const sharedSource=async (surface)=>JSON.parse(await probe.asset(JSON.stringify({ surface,
    html: [...document.querySelectorAll("iframe")].find((frame) => frame.title.startsWith("workLog ")
      && (frame.title === "workLog Dashboard") === (surface === "dashboard")).srcdoc,
  })));
  const showLabel=(label)=>[...document.querySelectorAll('button,[role="button"]')].find((button)=>
    [button.getAttribute("aria-label"),button.getAttribute("title"),button.textContent.trim()].includes(label)
      && button.getBoundingClientRect().width>0 && button.getBoundingClientRect().height>0);
  async function openSidebar(selected, index) {
    surface = "project";
    ctx.tabs.open({server:"sidecar",id:selected.sessionId},{focus:true});
    const session=await until(()=>ctx.sessions.current()?.id===selected.sessionId && ctx.sessions.current(),"session route");
    await observe("session",{directory:session.directory,id:session.id});
    const menu=await until(()=>ctx.layout.side.menu().find((item)=>item.title==="workLog Project"||item.title==="workLog 项目侧栏"),"workLog menu contribution");
    if (ctx.layout.state("worklog-opencode-gui:project",session)==="closed") {
      if (!ctx.layout.side.opened(session)) ctx.layout.side.toggle(session);
      const entry=await until(()=>showLabel(menu.title),"visible side entry");
      entry.click();
    }
    await until(()=>frame(`document.documentElement.dataset.surface === "project" && document.body.innerText.includes('Fixture ${index===0?'A':'B'} T001')`),"actual sidebar data");
    await observe("sidebar-data",{directory:session.directory,asset:await sharedSource("project"),text:await frame('document.body.innerText.slice(0,200)')});
  }
  async function materialActions(fixture) {
    const { material, project_id: projectId, task } = fixture;
    const row = `.task[data-key="${projectId}/${task.task_id}"]`;
    const label = (address) => `${row} .material-label[title=${JSON.stringify(address)}]`;
    const item = (address) => `${row} .material-item:has(.material-label[title=${JSON.stringify(address)}])`;
    const origin = `${row} .history-section .material-reference[data-current]`;
    const read = async (kind, clipboardBefore, expected) =>
      JSON.parse(await probe.materialReceipt(JSON.stringify({ kind, clipboardBefore, expected })));
    await click(`${row} .task-toggle`);
    await until(() => frame(`!!q(${JSON.stringify(label(material.file))})`), "合成资料汇总");
    await frame(`(() => {
      window.materialReplies ||= [];
      if (!window.materialObserver) {
        window.materialObserver = true;
        document.addEventListener("click", (event) => {
          if (event.target.closest(".material-open,.material-copy")) window.materialTrusted = event.isTrusted;
        }, true);
        window.addEventListener("message", (event) => {
          const response = event.data?.result?.structuredContent;
          if (event.source === parent && ["opened", "copied", "unavailable"].includes(response?.state)) window.materialReplies.push({
            state: response.state, code: response.code, trusted: window.materialTrusted,
          });
        });
      }
      return true;
    })()`);
    async function act(entry, selector, state, kind, expected) {
      const replyIndex = await frame("window.materialReplies.length");
      const baseline = kind && kind !== "clipboard" ? (await read(kind)).length : 0;
      await until(() => frame(`Boolean(q(${JSON.stringify(selector)})?.getClientRects().length)`), selector);
      const clipboardBefore = kind === "clipboard" ? await read(kind) : undefined;
      await mouse(selector);
      const reply = await until(() => frame(`window.materialReplies[${replyIndex}]`), `${entry} ${selector}`);
      if (!reply.trusted || reply.state !== state) throw Error(JSON.stringify(reply));
      let received;
      if (kind === "clipboard") {
        received = await read(kind, clipboardBefore, expected);
      } else if (kind) {
        received = await until(async () => {
          const value = await read(kind);
          const newest = value[baseline];
          if (kind === "file") {
            return newest?.body === expected.body && [newest.path, "/private" + newest.path].includes(expected.path) && newest;
          }
          return JSON.stringify(newest) === JSON.stringify(expected) && newest;
        }, `${entry} 系统接收 ${kind}`);
      }
      await observe("material-action", { surface, projectId, taskId: task.task_id, entry, messageState: reply.state,
        code: reply.code, trusted: reply.trusted, received, clipboardBefore,
        clipboardValue: kind === "clipboard" ? received : undefined });
      return reply;
    }
    const file = { path: material.file, body: material.body };
    if (await frame(`q(${JSON.stringify(label(material.file))}).textContent`) !== material.file.split("/").pop()) {
      throw Error("资料名称应只显示文件名及扩展名");
    }
    await act("汇总绝对路径", label(material.file), "opened", "file", file);
    await act("汇总网页", label(material.url), "opened", "browser", material.receivedUrl);
    await act("汇总文件 URL", label(material.fileUrl), "opened", "file", file);
    for (const [address, source, caption] of [[material.file, ":first-child", "合成交接"],
      [material.file, ":last-child", "Fixture验收依据"], [material.relative, "", "合成交接"]]) {
      await click(`${item(address)} .material-source${source}`);
      await until(() => frame(`q(${JSON.stringify(origin)})?.title === ${JSON.stringify(address)}
        && q(${JSON.stringify(origin)})?.closest('.history-entry').querySelector('.history-caption').textContent === ${JSON.stringify(caption)}`), "资料回源");
      await act(`原文文件 ${caption}`, origin, "opened", "file", file);
    }
    const originalUrl = `${row} .history-entry[open] .material-reference[title=${JSON.stringify(material.url)}]`;
    await act("原文网页", originalUrl, "opened", "browser", material.receivedUrl);
    for (const [address, name, expectedCode] of [[material.missing, "失效路径", "material_file_unavailable"],
      [material.noBase, "无基准路径", "material_base_missing"]]) {
      const summary = await act(`汇总${name}`, label(address), "unavailable");
      if (summary.code !== expectedCode) throw Error(summary.code);
      await act(`汇总复制${name}`, `${item(address)} .material-copy`, "copied", "clipboard", address);
      await click(`${item(address)} .material-source`);
      await until(() => frame(`q(${JSON.stringify(origin)})?.title === ${JSON.stringify(address)}`), `${name}回源`);
      const history = await act(`原文${name}`, origin, "unavailable");
      if (history.code !== expectedCode) throw Error(history.code);
      await act(`原文复制${name}`, `${row} .history-entry[open] .material-copy:not([hidden])`, "copied", "clipboard", address);
    }
  }
  void (async()=>{
    await observe("setup",{version:ctx.app.version});
    await until(()=>ctx.layout.ready() && ctx.servers.get("sidecar")?.connected,"ui ready");
    for(const tab of ctx.tabs.list()) ctx.tabs.close(tab.key);
    await until(()=>ctx.router.path()==="/" && !ctx.sessions.current() && !ctx.tabs.list().length,"home route");
    const title=await until(()=>showLabel("workLog Dashboard"),"visible dashboard button");
    await observe("visible-dashboard",{tag:title.tagName,path:ctx.router.path(),tabs:ctx.tabs.list().length});
    const oldSchedule = JSON.parse(await probe.schedule());
    if (oldSchedule?.registered || oldSchedule?.plist) throw Error("打开 Dashboard 前已注册后台任务");
    if (oldSchedule) await observe("schedule-before-dashboard", oldSchedule);
    title.click();
    await until(() => frame(`document.documentElement.dataset.surface === "dashboard"
      && !q("#dashboard-workbench").hidden && q("#tab-workbench").ariaSelected === "true"
      && q("#tasks-view").hidden && q("#dashboard-weekly").hidden
      && q("#dashboard-project-rows").innerText.includes("Fixture A")
      && q("#dashboard-project-rows").innerText.includes("Fixture B")
      && q("#dashboard-totals").innerText.length > 0`), "default Dashboard workbench");
    await observe("dashboard-data", {
      asset: await sharedSource("dashboard"), visible: await frame("document.body.innerText.slice(0,300)"),
      current: await frame('q("#dashboard-read-at time").dateTime'),
    });
    if (oldSchedule) {
      const schedule = await until(async () => {
        const state = JSON.parse(await probe.schedule());
        return state.registered && state.plist && state;
      }, "首次打开 Dashboard 注册后台任务");
      await observe("schedule-after-dashboard", schedule);
    }
    if (ctx.options.materials) {
      const fixtures = JSON.parse(await probe.fixtures());
      await click("#tab-board");
      await until(() => frame('!q("#tasks-view").hidden'), "Dashboard 任务列表");
      for (const fixture of fixtures) await materialActions(fixture);
      await mouse('[aria-label="workLog Dashboard"] > button', true);
      await until(() => !document.querySelector('iframe[title="workLog Dashboard"]'), "Dashboard 鼠标关闭");
      for (const [index, fixture] of fixtures.entries()) {
        await openSidebar(fixture, index);
        await materialActions(fixture);
      }
      await observe("done", { surfaces: 2, projects: 2 });
      return;
    }
    await click("#tab-weekly");
    await until(() => frame(`!q("#dashboard-weekly").hidden && q("#tab-weekly").ariaSelected === "true"`
      + ` && q("#weekly-period").innerText.length > 0`), "Dashboard weekly report");
    await observe("dashboard-weekly", { period: await frame('q("#weekly-period").innerText') });
    await click("#tab-board");
    await until(() => frame(`!q("#tasks-view").hidden && q("#tab-board").ariaSelected === "true"`), "Dashboard task board");
    const todoFilter = '#filters [data-status="TODO"]';
    await frame(`(() => {
      document.addEventListener("pointerdown", (event) => {
        document.body.dataset.dashboardPointer = String(event.isTrusted);
      }, { once: true });
      return true;
    })()`);
    await mouse(todoFilter);
    await until(async () => {
      const state = await frame(`({ pointer: document.body.dataset.dashboardPointer,
        selected: q(${JSON.stringify(todoFilter)})?.getAttribute("aria-pressed") })`);
      if (!state) throw new Error("Dashboard 在首次真实鼠标点击后关闭");
      return state.pointer === "true" && state.selected === "true";
    }, "Dashboard 鼠标点击筛选");
    await observe("dashboard-trusted-pointer", { filter: "TODO", stayedOpen: true });
    await click('#filters [data-status="all"]');
    const fixtures=JSON.parse(await probe.fixtures());
    const add=async (index,surface)=>{
      await click("#add-task");
      await until(()=>frame(`!!q('#task-dialog[open] #dialog-fields input')`),"new task form");
      const project=fixtures[index].project_id;
      await frame(`(()=>{const select=q('#dialog-fields select');if(select)select.value=${JSON.stringify(project)};q('#dialog-fields input').value='Added from ${surface}';q('#dialog-submit').click();return true;})()`);
      await until(()=>frame(`document.body.innerText.includes('Added from ${surface}')`),"added task loaded");
      await observe("create",{surface,task:await task(index,"T002")});
    };
    await add(0,"dashboard");
    await mouse('[aria-label="workLog Dashboard"] > button', true);
    await until(() => !document.querySelector('iframe[title="workLog Dashboard"]'), "Dashboard 鼠标关闭");
    await openSidebar(fixtures[0], 0);
    let index=0;
    const control=(kind)=>`.task[data-key="${fixtures[index].project_id}/${fixtures[index].task.task_id}"] .task-${kind}`;
    async function status(action,expected,dialogValues) {
      await click(control("status"));
      await click(`#status-menu [data-action="${action}"]`);
      if(dialogValues) {
        await until(()=>frame(`!!q('#task-dialog[open] #dialog-fields textarea') && !q('#dialog-submit').disabled`),`${action} dialog`);
        await frame(`(()=>{const fields=[...document.querySelectorAll('#dialog-fields textarea')];${JSON.stringify(dialogValues)}.forEach((value,index)=>fields[index].value=value);q('#dialog-submit').click();return true;})()`);
      }
      const resulting=await until(async()=>{const t=await task(index,"T001");return t.display_status===expected && t;},`saved ${action}`);
      await until(()=>frame(`!q('#refresh').disabled`),"read-back complete");
      await observe("status",{surface,action,status:resulting.display_status,revision:resulting.revision});
    }
    const priority=async (name,expected)=>{
      await click(control("priority"));
      await click(`#status-menu [data-priority="${name}"]`);
      const rv=await until(async()=>{const t=await task(index,"T001");return t.priority===expected && t;},`saved priority ${name}`);
      await until(()=>frame(`!q('#refresh').disabled`),"priority read-back");
      await observe("priority",{surface,expected,readback:rv.priority,revision:rv.revision});
    };
    async function statusTransitions() {
      await status("start","IN_PROGRESS");
      await status("pause","PAUSED");
      await status("resume","IN_PROGRESS");
      await status("setBlocker","BLOCKED",["Fixture blocker","Fixture solution"]);
      await status("resolveBlocker","IN_PROGRESS",["Fixture resolved"]);
      await status("cancel","CANCELLED",["Fixture cancellation"]);
      await status("reopen","TODO",["Fixture reopened"]);
    }
    await statusTransitions();
    await priority("p1","p1");
    await priority("unset",null);
    await task(0,"T001","p3");
    await click(control("priority"));
    await click('#status-menu [data-priority="p1"]');
    await until(()=>frame(`q('#refresh-status').textContent.includes('变化') || q('#refresh-status').textContent.includes('changed')`),"revision conflict feedback");
    await observe("conflict",{readback:(await task(0,"T001")).priority});
    await until(()=>frame(`!q('#refresh').disabled`),"conflict refresh");
    await probe.lock();
    try {
      await click(control("priority"));
      await click('#status-menu [data-priority="p2"]');
      await until(()=>frame(`q('#refresh').disabled && /保存|saving/i.test(q('#refresh-status').textContent)`),"A write submitted");
      const beforeA=await task(0,"T001");
      const beforeB=await task(1,"T001");
      if(beforeA.priority!=="p3" || beforeB.priority!==null) throw new Error("Bad in-flight fixture");
      await openSidebar(fixtures[1], 1);
      await observe("switched-in-flight",{aBefore:beforeA.priority,bBefore:beforeB.priority,bTask:beforeB.task_id});
    } finally { await probe.unlock(); }
    const afterA=await until(async()=>{const t=await task(0,"T001");return t.priority==="p2" && t;},"original project committed");
    const afterB=await task(1,"T001");
    if(afterB.priority!==null || afterB.revision!==1) throw new Error("In-flight request leaked into B");
    const bNotice=await frame(`q('#refresh-status').textContent`);
    if(/已保存|priority saved/i.test(bNotice)) throw new Error("In-flight receipt leaked into B");
    await observe("inflight-readback",{aPriority:afterA.priority,aTask:afterA.task_id,bPriority:afterB.priority,bRevision:afterB.revision,bNotice});
    await openSidebar(fixtures[0], 0);
    await status("complete","DONE",["Fixture completed"]);
    await openSidebar(fixtures[1], 1);
    await add(1,"project");
    surface = "dashboard";
    (await until(() => showLabel("workLog Dashboard"), "Dashboard button with a chat")).click();
    await until(() => frame(`document.documentElement.dataset.surface === "dashboard"
      && !q("#dashboard-workbench").hidden
      && q("#dashboard-project-rows").innerText.includes("Fixture B")`), "Dashboard workbench re-opened");
    await click("#tab-board");
    await until(() => frame(`!q("#tasks-view").hidden && q("#tasks").innerText.includes("Fixture B T001")`),
      "Dashboard task board re-opened");
    await click('#filters [data-status="all"]');
    index=1;
    await statusTransitions();
    await priority("p1","p1");
    await priority("unset",null);
    await status("complete","DONE",["Fixture completed from Dashboard"]);
    await observe("done",{a:await task(0,"T001"),b:await task(1,"T001")});
  })().catch(async (error)=>observe("error",{message:String(error), frames:[...document.querySelectorAll("iframe")].map(f=>f.title), dialog:document.querySelector('[aria-label="workLog Dashboard"]')?.innerText, panel:await frame("document.body.innerText.slice(0,350)").catch(()=>null)}));
}
module.exports={default:Plugin.define({main,setup})};
