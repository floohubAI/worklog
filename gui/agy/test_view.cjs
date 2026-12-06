// Exercise the packaged MCP server and shared HTML inside a Chromium MCP Apps host.
const assert = require("node:assert/strict");
const {spawn, execFileSync} = require("node:child_process");
const {randomUUID} = require("node:crypto");
const {mkdirSync, mkdtempSync, realpathSync, rmSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join, resolve} = require("node:path");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright");

const [executablePath, bundle] = process.argv.slice(2);
if (!bundle) throw new Error("Usage: node test_view.cjs CHROMIUM LOCAL_AGY_ZIP");
const home = mkdtempSync(join(tmpdir(), "worklog-agy-view-"));
const env = {PATH:process.env.PATH, LANG:"en_US.UTF-8", HOME:home, TMPDIR:home,
  CFFIXED_USER_HOME:home, XDG_CONFIG_HOME:join(home,".config"), XDG_DATA_HOME:join(home,".local/share"),
  XDG_CACHE_HOME:join(home,".cache"), CODEX_HOME:join(home,".codex"), PLUGIN_DATA:join(home,"plugin-data"),
  https_proxy:"http://127.0.0.1:1", http_proxy:"http://127.0.0.1:1"};
const python = (args, input) => execFileSync("python3", ["-B", ...args], { env, cwd:home,
  encoding:"utf8", input:input && JSON.stringify(input) });
const later = () => { let resolve; const promise = new Promise(r => {resolve=r;}); return {promise,resolve}; };
async function waitForRequest(promise, message) {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(message)), 8000);
    })]);
  } finally {
    clearTimeout(timer);
  }
}

function server(file) {
  const child = spawn("python3", ["-B", file], { env, cwd:home, stdio:["pipe","pipe","inherit"] });
  const pending = new Map();
  let seq = 0;
  createInterface({input:child.stdout}).on("line", line => {
    const {id,result,error} = JSON.parse(line);
    const done = pending.get(id);
    if (!done) return;
    pending.delete(id);
    done(result,error);
  });
  child.on("exit", () => {
    for (const done of pending.values()) done(null,{message:"MCP server exited"});
  });
  return {child, request: (method, params={}) => new Promise((ok,fail) => {
    const id = ++seq;
    pending.set(id, (result,error) => error ? fail(new Error(error.message)) : ok(result));
    child.stdin.write(JSON.stringify({jsonrpc:"2.0",id,method,params}) + "\n");
  })};
}

let browser, mcp;
async function run() {
  const staging = join(home,"candidate"), skills = join(home,".agents/skills");
  python(["-m","zipfile","-e",resolve(bundle),staging]);
  let plugin = join(staging, "plugin");
  if (process.env.WORKLOG_TEST_AGY) {
    const agy = process.env.WORKLOG_TEST_AGY;
    python([join(staging, "install.py"), "install", "--home", home, "--agy", agy]);
    const installed = JSON.parse(execFileSync(agy, ["plugin", "list", "--json"], {env, cwd:home, encoding:"utf8"}));
    const entry = installed.find(item => item.name === "worklog");
    assert.equal(entry?.enabled, true);
    assert.equal(realpathSync(entry.path), join(realpathSync(home), ".gemini/config/plugins/worklog"));
    plugin = entry.path;
    console.log("PASS Official Agy CLI installed and registered the candidate in an isolated HOME.");
  } else {
    python(["-m","zipfile","-e",join(staging,"skill.zip"),skills]);
  }
  const cliFile = join(skills,"worklog/scripts/worklog.py");
  const cli = (project,args,input) => JSON.parse(python([cliFile,"--project",project,...args],input));
  const projects = ["Alpha","Beta"].map(name => {
    const path = join(home,name);
    mkdirSync(path);
    const {project_id,data_generation} = cli(path,["init"],{name});
    const create = title => cli(path,["task-create"],{project_id,data_generation,operation_id:randomUUID(),title}).result.task;
    return {path,id:project_id,task:create(name+" T001"),create};
  });
  const [alpha,beta] = projects, extra = alpha.create("CLI only Alpha");
  mcp = server(join(plugin,"server.py"));
  await mcp.request("initialize",{protocolVersion:"2025-06-18",capabilities:{},clientInfo:{name:"worklog-test",version:"1"}});
  mcp.child.stdin.write(JSON.stringify({jsonrpc:"2.0",method:"notifications/initialized"})+"\n");
  const {tools} = await mcp.request("tools/list");
  const call = (name,args={},session) => mcp.request("tools/call",{
    name, arguments:args, ...(session ? {_meta:{"antigravity.google/conversation_id":session}} : {}),
  });
  browser = await chromium.launch({executablePath, env, args:["--disable-background-networking"]});
  const seen = [];
  let intercept;
  async function open(type, session) {
    const entry = tools.find(t => t._meta?.["com.google.antigravity/ui"]?.entrypoints?.some(e => e.type===type));
    assert.ok(entry,"Missing entry "+type);
    await call(entry.name, {}, session);
    const uri = entry._meta.ui.resourceUri;
    const {contents} = await mcp.request("resources/read",{uri});
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    await page.exposeFunction("invoke", async params => {
      const value = await call(params.name, params.arguments, session);
      seen.push({params,value});
      if (intercept) await intercept(params,value);
      return value;
    });
    await page.setContent('<style>html,body,iframe{margin:0;width:100%;height:100%;border:0}</style>');
    await page.evaluate(html => {
      const frame = document.createElement("iframe");
      frame.setAttribute("sandbox","allow-scripts");
      window.notify = (method,params={}) => frame.contentWindow.postMessage({jsonrpc:"2.0",method,params},"*");
      window.addEventListener("message", async ({source,data:m}) => {
        if (source!==frame.contentWindow || m?.jsonrpc!=="2.0" || m.id===undefined || !m.method) return;
        const result = m.method==="ui/initialize" ? {protocolVersion:"2026-01-26",
          hostInfo:{name:"Agy test",version:"1"},hostCapabilities:{serverTools:{}},hostContext:{locale:"zh-CN"}} : await window.invoke(m.params);
        source.postMessage({jsonrpc:"2.0",id:m.id,result},"*");
      });
      frame.srcdoc=html;
      document.body.append(frame);
    },contents[0].text);
    const outer=page.frameLocator("iframe");
    return {page,outer,inner:outer.frameLocator("iframe"),choose:outer.locator("#project"),
            projectAction:outer.locator("#project-action")};
  }
  async function selectProject(ui, project) {
    await ui.projectAction.click();
    await ui.choose.selectOption(project.id);
    await ui.choose.waitFor({state:"hidden"});
  }
  async function assertChooserAtBottom(ui) {
    const remaining = await ui.outer.locator("#chooser").evaluate(chooser =>
      document.documentElement.clientHeight - chooser.getBoundingClientRect().bottom);
    assert.ok(Math.abs(remaining) <= 1, "Project selection must stay at the bottom of the sidebar");
  }
  const types=tools.flatMap(t=>t._meta?.["com.google.antigravity/ui"]?.entrypoints?.map(e=>e.type)||[]);
  const board=await open(types.find(t=>t!=="aux_pane"));
  const row=(ui,p,task)=>ui.inner.locator('.task[data-key="'+p.id+'/'+task.task_id+'"]');
  await board.inner.locator("#tab-board").click();
  for (const [p,t] of [[alpha,alpha.task],[alpha,extra],[beta,beta.task]]) await row(board,p,t).waitFor();
  assert.equal(await board.inner.locator("#tasks .task").count(),3);
  assert.equal(await board.inner.locator(".continue-task:visible").count(),0);
  const side=await open("aux_pane");
  await side.projectAction.waitFor();
  await assertChooserAtBottom(side);
  assert.equal(await side.choose.isVisible(),false);
  assert.equal(await side.choose.inputValue(),"");
  assert.equal(await side.outer.locator("iframe").count(),0);
  await selectProject(side,alpha);
  await row(side,alpha,extra).waitFor();
  await side.outer.locator("iframe + #chooser").waitFor();
  assert.equal(await side.projectAction.textContent(),"切换项目");
  assert.equal(await side.inner.locator("#tasks .task").count(),2);
  assert.equal(await side.inner.locator(".continue-task:visible").count(),0);
  const accepted=later(), release=later(), selectedBeta=later(), showBeta=later();
  intercept=async p=>{
    if(p.name==="worklog_agy_call" && p.arguments.name==="mutate_worklog_task"){
      accepted.resolve(p.arguments); await release.promise;
    }
    if (p.name === "worklog_agy_select" && p.arguments.projectId === beta.id) {
      selectedBeta.resolve();
      await showBeta.promise;
    }
  };
  await row(side,alpha,alpha.task).locator(".task-priority").click();
  await side.inner.locator('#status-menu button[data-priority="p1"]').click();
  const old=await waitForRequest(accepted.promise, "Missing accepted write");
  const switching = selectProject(side,beta);
  await waitForRequest(selectedBeta.promise, "Missing Beta selection");
  await assertChooserAtBottom(side);
  showBeta.resolve();
  await switching;
  await row(side,beta,beta.task).waitFor();
  assert.equal(await side.inner.locator("#tasks .task").count(),1);
  const denied=async args=>{
    const response=await call("worklog_agy_call",args);
    assert.equal(response.structuredContent?.code,"stale_view",JSON.stringify(response));
  };
  await denied(old);
  release.resolve();
  const readTask=p=>cli(p.path,["task-get",p.task.task_id]).result;
  assert.equal(readTask(alpha).priority,"p1");
  assert.equal(readTask(beta).priority,null);
  assert.equal(await row(side,alpha,extra).count(),0);
  const selected=seen.filter(c=>c.params.name==="worklog_agy_select").at(-1).params.arguments;
  const read={viewId:selected.viewId,epoch:selected.epoch,name:"open_worklog_codex_panel",arguments:{}};
  await side.page.evaluate(()=>notify("ui/notifications/tool-input",{arguments:{}}));
  await side.outer.locator("iframe").waitFor({state:"detached"});
  await side.projectAction.waitFor();
  assert.equal(await side.choose.inputValue(),"");
  await denied(read);
  await selectProject(side,beta);
  await row(side,beta,beta.task).waitFor();
  const lastSelection=()=>seen.filter(c=>c.params.name==="worklog_agy_select").at(-1).params.arguments;
  const previous=lastSelection();
  await side.page.evaluate(()=>notify("ui/notifications/host-context-changed",{theme:"dark"}));
  await side.inner.locator('html[data-theme="dark"]').waitFor({state:"attached"});
  assert.equal(await side.choose.inputValue(),beta.id);

  // Agy caches aux panes. Hiding the outer iframe is distinct from tab visibility or teardown.
  await side.page.locator("iframe").evaluate(el=>{el.style.display="none";});
  await side.outer.locator("iframe").waitFor({state:"detached"});
  await denied({...read,viewId:previous.viewId,epoch:previous.epoch});
  await side.page.locator("iframe").evaluate(el=>{el.style.display="";});
  await side.projectAction.waitFor();
  assert.equal(await side.choose.inputValue(),"");
  await selectProject(side,alpha);
  await row(side,alpha,extra).waitFor();

  const current=lastSelection();
  await side.page.evaluate(()=>notify("ui/resource-teardown"));
  await side.outer.locator("iframe").waitFor({state:"detached"});
  await denied({...read,viewId:current.viewId,epoch:current.epoch});
  const session = randomUUID();
  const automatic = await open("aux_pane", session);
  await automatic.projectAction.waitFor();
  assert.equal(await automatic.choose.isVisible(),false);
  await automatic.projectAction.click();
  await automatic.choose.waitFor();
  const receivedAssociation = later();
  intercept = (params, value) => {
    if (params.name === "worklog_agy_autoselect" && value.structuredContent?.autoProjectId === alpha.id) {
      receivedAssociation.resolve();
    }
  };
  python([join(plugin,"session.py")], {
    hookEventName:"PreInvocation", conversationId:session, cwd:alpha.path, workspacePaths:[alpha.path],
  });
  await waitForRequest(receivedAssociation.promise, "Missing automatic project assignment");
  assert.equal(await automatic.choose.isVisible(),true);
  await automatic.projectAction.click();
  await row(automatic,alpha,extra).waitFor();
  assert.equal(await automatic.choose.isVisible(),false);
  assert.equal(await automatic.choose.inputValue(),alpha.id);
  assert.equal(await automatic.projectAction.textContent(),"切换项目");
  await automatic.outer.locator("iframe + #chooser").waitFor();
  console.log("PASS Packaged MCP Dashboard/sidebar: 3/2/1 rows, distinct T001 UUIDs, Alpha-only CLI task, Continue hidden on both.");
  console.log("PASS Project picker stays closed on manual and automatic selection; switching is available below tasks.");
  console.log("PASS Empty sidebar, Alpha→Beta, delayed write acknowledgement, new and cached views reselect, theme preserves selection, real server rejects stale epoch and closed views.");
}
run().catch(error=>{ console.error(error); process.exitCode=1; }).finally(async()=>{
  await browser?.close();
  mcp?.child.stdin.end();
  rmSync(home,{recursive:true,force:true});
});
