const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const { join } = require("node:path");
const { withRealPanel } = require("./real_panel_harness.cjs");

const chromium = process.argv[2];
if (!chromium) throw new Error("Usage: node gui/shared/test_real_panel_tags.cjs <Chromium executable>");

const row = (frame, project, task) => frame.locator('.task[data-key="' + project.identity.project_id + "/" + task.task_id + '"]');
const num = frame => frame.locator("#page-task-count").textContent();
const visibleRows = frame => frame.locator("#tasks .task").allTextContents();
async function refresh(frame) {
  await frame.locator("#refresh").click();
  await frame.locator("#refresh:enabled").waitFor();
}
async function changeState(frame, project, task, action) {
  await row(frame, project, task).locator(".task-status").click();
  await frame.locator('#status-menu button[data-action="' + action + '"]').click();
  await frame.locator("#refresh:enabled").waitFor();
}
async function createQuote(frame, project, dashboard) {
  await frame.locator("#add-task").click();
  if (dashboard) await frame.locator("#dialog-fields select").selectOption(project.identity.project_id);
  await frame.locator("#dialog-fields input").fill("整理报价单 #售前 ＃客户A #售前");
  await frame.locator("#dialog-submit").click();
  await frame.locator("#task-dialog").waitFor({state:"hidden"});
  await frame.locator(".task-title").filter({hasText:/^整理报价单$/}).first().waitFor();
}
async function tagSelection(frame, search, tags) {
  await frame.locator("#hash-trigger").click();
  await frame.locator("#hash-search").fill(search);
  for (const tag of tags) await frame.locator('[data-tag-filter="' + tag + '"]').click();
  await frame.locator("#hash-search").press("Escape");
}
async function setPriority(frame, project, task, priority) {
  await row(frame, project, task).locator(".task-priority").click();
  await frame.locator('#status-menu button[data-priority="' + priority + '"]').click();
  await frame.locator("#refresh:enabled").waitFor();
}

withRealPanel(chromium, async h => {
  const [alpha,beta] = h.projects;
  const read = (project, task) => h.cli(project, ["task-get", task.task_id]).result;
  const act = (project, task, action, fields = {}) => h.write(project, action, {
    task_id:task.task_id, expected_revision:read(project, task).revision, ...fields,
  }).task;
  const seed = (project, title, tags = [], priority = null) => h.write(project, "task-create", {title, tags, priority}).task;
  const old = seed(alpha, "Alpha T001");
  const active = seed(beta, "Beta T001");
  const suggested = seed(alpha, "Alpha suggestions", ["计划","客户"], "p1");
  const other = seed(beta, "Beta suggestions", ["计划","客户"], "p2");
  const side = (await h.open("project", {viewport:{width:360,height:650}})).frame;
  const board = (await h.open("dashboard")).frame;
  await board.locator("#tab-board").click();
  await changeState(side, alpha, old, "pause");
  assert.equal(read(alpha, old).status, "PAUSED");
  assert.equal(act(alpha, old, "task-resume").status, "TODO");
  await refresh(side);
  await refresh(board);
  for (const frame of [side, board]) {
    assert.match(await row(frame, alpha, old).locator(".task-status").getAttribute("aria-label"), /待开始/);
  }
  const statusName = (frame, task, state) => row(frame, alpha, task).locator('.task-status[title="' + state + '"]');
  await row(side,alpha,old).locator(".task-status").click();
  await side.locator('[data-action="setBlocker"]').click();
  await side.locator("#dialog-fields textarea").nth(0).fill("等待批准");
  await side.locator("#dialog-fields textarea").nth(1).fill("收到批准");
  await side.locator("#dialog-submit").click();
  await statusName(side,old,"受阻").waitFor();
  await changeState(side,alpha,old,"pause");
  assert.equal(read(alpha,old).status,"PAUSED");
  act(alpha,old,"task-resume");
  for (const frame of [side,board]) {
    await refresh(frame);
    await statusName(frame,old,"受阻").waitFor();
  }
  assert.equal(read(alpha,old).status,"TODO");
  await row(board,alpha,old).locator(".task-status").click();
  await board.locator('[data-action="resolveBlocker"]').click();
  await board.locator("#dialog-fields textarea").fill("已批准");
  await board.locator("#dialog-submit").click();
  await statusName(board,old,"待开始").waitFor();
  await refresh(side);
  await statusName(side,old,"待开始").waitFor();
  const claimed = act(beta, active, "claim", {client:"test", session_id:"fixture-beta"});
  act(beta, active, "task-pause");
  await refresh(board);
  await changeState(board, beta, active, "resume");
  assert.equal(read(beta, active).status, "IN_PROGRESS");
  assert.equal(read(beta, active).active_run.run_id, claimed.active_run.run_id);
  console.log("PASS Both pause origins: GUI/CLI round trips, task UUID and original claim preserved");

  await createQuote(side, alpha, false);
  await createQuote(board, beta, true);
  const quote = p => h.cli(p, ["summaries", "--type", "task", "--tag", "客户A"]).result.items
    .find(task => task.title === "整理报价单");
  const a = quote(alpha), b = quote(beta);
  assert.ok(a && b);
  assert.deepEqual(read(alpha,a).tags, ["售前","客户A"]);
  assert.deepEqual(read(beta,b).tags, ["售前","客户A"]);
  await refresh(board);
  const work = [[side,alpha,a], [board,beta,b]];
  for (const [frame,project,item] of work) {
    const card = row(frame, project, item);
    await card.locator(".hash-task-edit").click();
    const input = frame.locator("#status-menu input");
    await input.fill("＃报价-1 #r_2 报价-1");
    await input.press("Enter");
    await card.getByRole("button", {name:"查看全部标签"}).waitFor();
    await card.getByRole("button", {name:"查看全部标签"}).click();
    await frame.locator("#status-menu").getByRole("button", {name:"添加标签 #计划",exact:true}).click();
    await frame.locator("#refresh:enabled").waitFor();
    assert.deepEqual(read(project,item).tags, ["售前","客户A","报价-1","r_2","计划"]);
    assert.equal(await card.locator(".hash-chip").count(), 2);
    assert.equal(await card.getByRole("button",{name:"查看全部标签"}).innerText(), "+3");
    await card.locator(".hash-task-edit").click();
    await frame.locator("#status-menu").getByRole("button",{name:"筛选标签 #客户A",exact:true}).click();
    assert.ok(read(project,item).tags.includes("客户A"));
    await frame.locator("#hash-clear").click();
    await card.locator('[data-tag="客户A"]').click();
    assert.ok(read(project,item).tags.includes("客户A"));
    await frame.locator("#hash-clear").click();
    await setPriority(frame, project, item, "p1");
  }
  assert.deepEqual(read(alpha,old).tags, []);
  assert.equal(await row(side,alpha,old).locator(".hash-task-edit").innerText(), "＋ 标签");
  await board.locator("#project-filter").selectOption("");
  await refresh(board);
  await board.locator("#hash-trigger").click();
  await board.locator("#hash-search").fill("客户");
  assert.deepEqual((await board.locator("#hash-options button").allTextContents()).sort(), ["#客户","#客户A"].sort());
  await board.locator('[data-tag-filter="客户A"]').click();
  await board.locator("#hash-search").press("Escape");
  assert.equal(await num(board), "2");
  for (const [project, t] of [[alpha,a],[beta,b]]) await row(board,project,t).waitFor();
  await board.locator("#project-filter").selectOption(alpha.identity.project_id);
  assert.equal(await num(board), "1");
  await board.locator("#hash-clear").click();
  for (const [frame,project,item] of work) {
    if (frame === board) await frame.locator("#project-filter").selectOption(beta.identity.project_id);
    await tagSelection(frame,"客户", ["客户","客户A"]);
    assert.equal(await num(frame),"2");
    await frame.locator('#filters button[data-status="TODO"]').click();
    await frame.locator('#priority-filters button[data-priority="p1"]').click();
    assert.equal(await num(frame), project === alpha ? "2" : "1");
    await frame.locator('#hash-selections button[aria-label="移除筛选 #客户"]').click();
    assert.equal(await num(frame),"1");
    await row(frame,project,item).waitFor();
    await frame.locator("#hash-clear").click();
    assert.equal(await frame.locator('#filters [aria-pressed="true"]').getAttribute("data-status"),"TODO");
    assert.equal(await frame.locator('#priority-filters [aria-pressed="true"]').getAttribute("data-priority"),"p1");
    if (frame === board) assert.equal(await frame.locator("#project-filter").inputValue(),beta.identity.project_id);
    await frame.locator('#priority-filters button[data-priority="all"]').click();
  }

  await row(side,alpha,a).getByRole("button",{name:"查看全部标签"}).click();
  await side.locator("#status-menu").getByRole("button",{name:"移除标签 #计划",exact:true}).click();
  await side.locator("#refresh:enabled").waitFor();
  assert.equal(read(alpha,a).tags.includes("计划"),false);
  for (const [p,t] of [[alpha,suggested],[beta,b],[beta,other]]) assert.ok(read(p,t).tags.includes("计划"));
  act(alpha,a,"task-add-tags",{tags:["CLI标签"]});
  act(alpha,a,"task-remove-tags",{tags:["客户A"]});
  await refresh(side);
  await row(side,alpha,a).locator(".hash-task-edit").click();
  await side.locator("#status-menu").getByRole("button",{name:"筛选标签 #CLI标签",exact:true}).click();
  assert.equal(await num(side),"1");
  await side.locator("#hash-clear").click();
  const projectTags = Array.from({length:8}, (_, i) => "候选-" + (i + 1));
  const lateTag = "很长的项目跟进标签";
  seed(alpha, "Alpha tag catalog", [...projectTags, lateTag]);
  seed(beta, "Beta tag catalog", [...projectTags, lateTag, "其他项目跟进"]);
  const first = "一个很长的侧栏标签";
  const second = "另一个很长的侧栏标签";
  const sideTask = seed(alpha, "用于核对窄侧栏的长标题和第二行标签", [first, second]);
  const boardTask = seed(beta, "Verify reusable tag search", [first, second]);
  await refresh(side);
  await refresh(board);
  for (const [frame,project,item] of [[side,alpha,sideTask], [board,beta,boardTask]]) {
    const card = row(frame, project, item);
    const menu = frame.locator("#status-menu");
    const candidate = menu.getByRole("button", {name:"添加标签 #" + lateTag, exact:true});
    await card.locator(".hash-task-edit").click();
    await menu.locator("input").fill("＃项目跟进");
    const betaOnly = menu.getByRole("button", {name:"添加标签 #其他项目跟进", exact:true});
    assert.equal(await betaOnly.count(), project === beta ? 1 : 0);
    if (frame === side) {
      await menu.locator("input").press("ArrowDown");
      assert.ok(await candidate.evaluate(chip => chip === document.activeElement));
      await candidate.press("Enter");
    } else {
      await candidate.click();
    }
    await frame.locator("#refresh:enabled").waitFor();
    assert.deepEqual(read(project,item).tags, [first, second, lateTag]);
    await card.getByRole("button", {name:"查看全部标签"}).click();
    await menu.locator("input").fill("项目跟进");
    assert.equal(await candidate.count(), 0);
    await menu.locator("input").press("Escape");
  }

  assert.equal(await row(side,alpha,sideTask).locator(".hash-task-tags")
    .evaluate(tags => getComputedStyle(tags).gridRowStart), "2");
  console.log("PASS Both views search past the first seven reusable tags; sidebar keeps its second tag row");

  for (let n=0; n<22; n++) seed(alpha,"Filler "+n);
  const last = seed(alpha,"Last matching task",["末页"]);
  await board.locator("#project-filter").selectOption("");
  await refresh(board);
  await tagSelection(board, "末页", ["末页"]);
  assert.equal(await num(board), "1");
  await row(board,alpha,last).waitFor();
  assert.equal((await visibleRows(board)).length,1);
  console.log("PASS Two surfaces: trailing tags, add/suggest/remove, +N, click targets, search/multiselect, exact AND/OR filters and pre-pagination, CLI readback");

  h.intercept((req, dispatch) => req.name === "open_worklog_codex_panel"
    ? JSON.stringify({structuredContent:{state:"unavailable",code:"unsupported_schema",schemaVersion:5,supportedSchemas:[4],message:"请核对数据库版本。"}})
    : dispatch());
  await refresh(side);
  assert.match(await side.locator("#panel-status").innerText(), /同步更新.*插件.*CLI／Skill/);
  h.intercept();
  // Replace the manifest only inside this temporary installation to exercise the actual host error UI.
  const manifest = join(h.scripts,"release-version.json");
  const version = JSON.parse(readFileSync(manifest,"utf8"));
  delete version.runtimeBatch;
  writeFileSync(manifest,JSON.stringify(version));
  const {page} = await h.open("dashboard",{waitForReady:false,locale:"en-US"});
  const status = page.locator('[data-error="runtime_batch_mismatch"]');
  await status.waitFor();
  assert.match(await status.innerText(),/plugin and CLI\/Skill together/);
  assert.equal(await page.locator("iframe").count(),0);
  console.log("PASS Upgrade guidance in old Codex error shape and actual mixed OpenCode/Skill initialization");
}).catch(error=>{console.error(error); process.exitCode=1;});
