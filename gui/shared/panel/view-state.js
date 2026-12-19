  const byId = (id) => document.getElementById(id);
  const dashboard = document.documentElement.dataset.surface === "dashboard";
  const openTool = dashboard ? "open_worklog_dashboard" : "open_worklog_codex_panel";
  const panelStatus = byId("panel-status");
  const projectName = byId("project-name");
  const sidebarProjectPicker = byId("sidebar-project-picker");
  const sidebarProject = byId("sidebar-project");
  const tasksView = byId("tasks-view");
  const refresh = byId("refresh");
  const retryProject = byId("retry-project");
  const workspace = byId("workspace");
  const refreshStatus = byId("refresh-status");
  const filters = byId("filters");
  const priorityFilters = byId("priority-filters");
  const tasks = byId("tasks");
  const tasksEmpty = byId("tasks-empty");
  const taskListViewport = byId("task-list-viewport");
  const pagination = byId("pagination");
  const previousPage = byId("previous-page");
  const nextPage = byId("next-page");
  const pageSize = dashboard ? 20 : 12;
  const taskTemplate = byId("task-template");
  const projectFilter = byId("project-filter");
  const addTask = byId("add-task");
  const emptyWorklog = byId("empty-worklog");
  const statuses = new Map([
    ["active", ["未完成", "list"]],
    ["pending", ["待完成", "list"]],
    ["all", ["全部", "all"]],
    ["TODO", ["待开始", "todo"]],
    ["IN_PROGRESS", ["进行中", "play"]],
    ["BLOCKED", ["受阻", "blocked"]],
    ["PAUSED", ["已暂停", "paused"]],
    ["DONE", ["已完成", "done"]],
    ["CANCELLED", ["已取消", "cancelled"]],
  ]);
  const terminal = new Set(["DONE", "CANCELLED"]);
  // Each iframe owns its filters, page and expansion independently of other visits.
  const listState = {
    project: "", status: dashboard ? "active" : "all", priority: "all",
    page: 1, expanded: null, tags: new Set(),
  };
  const closedProjects = new Set();
  let allProjects = [];
  let refreshInProgress = false;
  let initializedData = false;
  let viewEpoch = 0;

  const projectTarget = (project) => dashboard ? { projectId: project.id } : {};
  const currentTaskViewId = () => (dashboard ? dashboardData : allProjects[0])?.taskViewId;
  const taskTarget = (project, task) => {
    const taskViewId = currentTaskViewId();
    return {...projectTarget(project), taskId: task.id, ...(taskViewId ? {taskViewId} : {})};
  };
  const taskKey = (project, task) => project.id + "/" + task.id;
  function matchesStatus(task, status = listState.status) {
    if (status === "all") return true;
    if (status === "pending") return dashboardCategory(task) === "pending";
    if (status === "active") return !terminal.has(task.lifecycle || task.status);
    if (status === "BLOCKED") return dashboardCategory(task) === "blocked";
    return task.status === status;
  }
  const matchesPriority = (task) => listState.priority === "all" || taskPriority(task) === listState.priority;
  const visible = (task) => matchesStatus(task) && matchesPriority(task) && matchesTags(task);
  const projectViewKey = (project) => project.state === "ready" ? project.id : "path:" + project.path;
  const scopedProjects = () => allProjects.filter((project) => !listState.project || projectViewKey(project) === listState.project);
  const compactTime = new Intl.DateTimeFormat("en", {hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
  function icon(name) {
    const namespace = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(namespace, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(namespace, "use");
    use.setAttribute("href", "#icon-" + name);
    svg.append(use);
    return svg;
  }

  function formatTime(value) {
    if (!value || !Number.isFinite(Date.parse(value))) return value || "";
    const date = new Date(value);
    const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
    return new Intl.DateTimeFormat(panelLanguage, {
      year, month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).format(date);
  }

  function metadata(record) {
    return record ? [formatTime(record.at), record.client].filter(Boolean).join(" · ") : "";
  }


  function element(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function button(text, className = "text-button") {
    const node = element("button", text, className);
    node.type = "button";
    return node;
  }

  function showGuide() {
    if (emptyWorklog.hidden) emptyWorklog.querySelector(".guide-feedback")?.replaceChildren();
    emptyWorklog.hidden = false;
    if (emptyWorklog.childElementCount) return;
    const introIcon = element("div", "", "guide-icon");
    introIcon.setAttribute("aria-hidden", "true");
    introIcon.append(icon("folder"));
    const heading = element("h1", dashboard ? t("添加第一个项目") : t("当前聊天未找到 workLog 项目"));
    const instruction = element("p", dashboard
      ? t("在项目根目录打开 Codex 本地聊天，选中 ")
      : t("在项目管理目录的 Codex 本地聊天中，选中 "),
      "guide-instruction");
    instruction.append(element("strong", "worklog Skill"), t(" 后发送提示词。"));
    const prompt = element("p", t("请为本项目初始化worklog。"), "guide-prompt");
    const copy = button(t("复制启用提示词"), "guide-copy");
    copy.prepend(icon("copy"));
    const feedback = element("p", "", "meta guide-feedback");
    feedback.setAttribute("role", "status");
    const next = dashboard
      ? t("启用后回到这里点「刷新」。")
      : t("启用后在该聊天打开项目侧栏，或点「重试读取任务」。");
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(prompt.textContent);
        feedback.textContent = t("已复制。") + next;
      } catch {
        window.getSelection().selectAllChildren(prompt);
        feedback.textContent = t("已选中提示词，请手动复制。") + next;
      }
    });
    emptyWorklog.append(introIcon, heading, instruction, prompt, copy, feedback);
  }

  function captureListState() {
    return {filters: {...listState, tags: new Set(listState.tags)}, collapsed: new Set(closedProjects)};
  }

  function restoreListState(saved) {
    Object.assign(listState, saved.filters);
    if (!allProjects.some(project => projectViewKey(project) === listState.project)) listState.project = "";
    closedProjects.clear();
    for (const project of saved.collapsed) closedProjects.add(project);
  }
