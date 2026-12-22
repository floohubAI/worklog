  const dashboardNav = byId("dashboard-nav");
  const workbench = byId("dashboard-workbench");
  const projectPicker = byId("project-picker");
  const dashboardTabs = [...byId("dashboard-tabs").querySelectorAll('[role="tab"]')];
  const attentionList = byId("dashboard-attention-list");
  const attentionPrevious = byId("attention-prev");
  const attentionNext = byId("attention-next");
  const returnWorkbench = byId("return-workbench");
  const narrowAttention = window.matchMedia("(max-width: 620px)");
  const statistics = [
    ["done", "已完成", "DONE"],
    ["pending", "待完成", "pending"],
    ["blocked", "受阻", "BLOCKED"],
  ];
  let activeDashboardTab = dashboardTabs[0];
  let attentionPage = 1;
  let attentionReturn = null;
  let boardScroll = 0;
  let dashboardData = null;
  function dashboardStatus(task) {
    return task.blocked && !terminal.has(task.lifecycle || task.status) ? "BLOCKED" : task.status;
  }

  function dashboardCategory(task) {
    const state = task.lifecycle || task.status;
    if (state === "CANCELLED") return null;
    if (state === "DONE") return "done";
    return dashboardStatus(task) === "BLOCKED" ? "blocked" : "pending";
  }

  function boardTasks(project, status = listState.status) {
    if (!terminal.has(status)) return project.tasks || [];
    const archived = status === "DONE" ? project.archivedCompleted : project.archivedCancelled;
    return [...(project.tasks || []), ...(archived || [])]
      .sort((a, b) => a.number.localeCompare(b.number, undefined, {numeric: true}));
  }

  function changeDashboardTab(tab, targetTask = null) {
    const leavingBoard = activeDashboardTab === dashboardTabs[1] && tab !== activeDashboardTab;
    const enteringBoard = tab === dashboardTabs[1] && tab !== activeDashboardTab;
    if (leavingBoard) boardScroll = taskListViewport.scrollTop;
    activeDashboardTab = tab;
    for (const item of dashboardTabs) {
      const selected = item === tab;
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
      byId(item.getAttribute("aria-controls")).hidden = !selected;
    }
    const report = reportTabs.get(tab);
    if (reportSettings && report !== reportSettings.kind) hideReportSettings();
    projectPicker.hidden = tab === dashboardTabs[0] || Boolean(reportSettings);
    returnWorkbench.hidden = !attentionReturn || tab !== dashboardTabs[1];
    const empty = allProjects.length === 0;
    workbench.hidden = workbench.hidden || empty;
    emptyWorklog.hidden = !empty || Boolean(report);
    if (tab !== dashboardTabs[0] || (empty && overviewRow)) closeMemoryOverview();
    syncGlobalOverviewButton();
    if (tab === dashboardTabs[0] && !empty) renderWorkbench();
    else if (tab === dashboardTabs[1]) {
      renderList(targetTask);
      if (enteringBoard && !targetTask) taskListViewport.scrollTop = boardScroll;
    }
    else if (report && !reportSettings) renderReport(report);
  }

  function openDashboardProject(project, status, target = null) {
    listState.project = projectViewKey(project);
    projectFilter.value = listState.project;
    listState.tags.clear();
    listState.status = status;
    listState.priority = "all";
    listState.page = 1;
    listState.expanded = target;
    closedProjects.delete(listState.project);
    boardScroll = 0;
    changeDashboardTab(dashboardTabs[1], target);
    taskListViewport.scrollTop = 0;
    if (target) {
      [...tasks.querySelectorAll(".task")].find(row => row.dataset.key === target)?.querySelector(".task-toggle")?.focus();
    } else {
      dashboardTabs[1].focus({preventScroll: true});
    }
  }

  function renderWorkbench() {
    const readAt = dashboardData?.readAt;
    const time = byId("dashboard-read-at");
    time.hidden = !readAt;
    if (readAt) {
      const stamp = time.querySelector("time");
      stamp.dateTime = readAt;
      stamp.textContent = formatTime(readAt);
    }
    const totals = Object.fromEntries(statistics.map(([key]) => [key, 0]));
    const rows = allProjects.map(project => {
      const row = element("tr");
      const name = element("th");
      const label = element("span", "", "dashboard-project-label");
      name.scope = "row";
      name.append(label);
      row.append(name);
      if (project.state !== "ready") {
        label.append(element("span", projectLabel(project)), projectOverviewButton(project));
        const note = element("td", panelMessage(project) || "—", "dashboard-unavailable meta");
        note.colSpan = statistics.length;
        row.append(note);
        return row;
      }
      const link = button(projectLabel(project));
      link.addEventListener("click", () => openDashboardProject(project, "active"));
      label.append(link, projectOverviewButton(project));
      const counts = project.counts || Object.fromEntries(statistics.map(([key]) => [
        key, [...project.tasks, ...(project.archivedCompleted || [])].filter(task => dashboardCategory(task) === key).length,
      ]));
      for (const [key, label, status] of statistics) {
        totals[key] += counts[key];
        const cell = element("td");
        const action = button(String(counts[key]));
        action.dataset.category = key;
        action.setAttribute("aria-label", projectLabel(project) + " · " + t(label) + " " + counts[key]);
        action.addEventListener("click", () => openDashboardProject(project, status));
        cell.append(action);
        row.append(cell);
      }
      return row;
    });
    const triggerHadFocus = overviewTarget?.trigger === document.activeElement;
    byId("dashboard-project-rows").replaceChildren(...rows);
    restoreWorkbenchOverview(rows, triggerHadFocus);
    const footer = element("tr", "", "dashboard-total");
    const all = element("th", t("所有项目合计"));
    all.scope = "row";
    footer.append(all, ...statistics.map(([key]) => element("td", String((dashboardData?.totals || totals)[key]))));
    byId("dashboard-totals").replaceChildren(footer);
    renderAttention();
  }

  function attentionEntries() {
    const rank = {p0: 0, p1: 1, p2: 2, p3: 3};
    return allProjects.flatMap(project => (project.tasks || []).flatMap(task => {
      const category = dashboardCategory(task);
      return category === "blocked" || (category === "pending" && ["p0", "p1"].includes(taskPriority(task)))
        ? [{project, task, blocked: category === "blocked"}] : [];
    })).sort((a, b) => (rank[a.task.priority] ?? 4) - (rank[b.task.priority] ?? 4)
      || Number(b.blocked) - Number(a.blocked)
      || (Date.parse(a.task.updatedAt) || 0) - (Date.parse(b.task.updatedAt) || 0)
      || taskKey(a.project, a.task).localeCompare(taskKey(b.project, b.task)));
  }

  function renderAttention(focusedKey = null) {
    const entries = attentionEntries();
    const pageLength = narrowAttention.matches ? 5 : 8;
    if (focusedKey) {
      const index = entries.findIndex(({project, task}) => taskKey(project, task) === focusedKey);
      if (index >= 0) attentionPage = Math.floor(index / pageLength) + 1;
    }
    const pages = Math.max(1, Math.ceil(entries.length / pageLength));
    attentionPage = Math.min(attentionPage, pages);
    const page = entries.slice((attentionPage - 1) * pageLength, attentionPage * pageLength);
    attentionList.replaceChildren(...page.map(({project, task}) => {
      const item = element("li");
      const key = taskKey(project, task);
      const action = button("", "attention-task");
      const priority = taskPriority(task);
      const current = t((statuses.get(task.status) || ["未知状态"])[0]);
      const taskStatus = task.status === "PAUSED" && task.blocked ? current + " · " + t("受阻") : current;
      const description = [projectLabel(project), task.number, taskStatus].join(" · ");
      action.dataset.key = key;
      action.setAttribute("aria-label", [task.title, description, t(priorityLabels.get(priority)), formatTime(task.updatedAt)]
        .filter(Boolean).join(" · "));
      const name = element("strong", task.title, "attention-title");
      name.title = task.title;
      const meta = element("span", description, "attention-meta meta");
      meta.title = description;
      const time = element("time", formatTime(task.updatedAt), "attention-time meta");
      if (task.updatedAt) time.dateTime = task.updatedAt;
      action.append(priorityMark(priority), name, meta, time);
      action.addEventListener("click", () => {
        attentionReturn = {key, scroll: window.scrollY, boardScroll, list: captureListState()};
        openDashboardProject(project, "active", key);
      });
      item.append(action);
      return item;
    }));
    byId("dashboard-attention-empty").hidden = entries.length > 0;
    attentionList.hidden = entries.length === 0;
    byId("dashboard-attention-nav").hidden = pages === 1;
    attentionPrevious.disabled = attentionPage === 1;
    attentionNext.disabled = attentionPage === pages;
    byId("attention-page").textContent = attentionPage + " / " + pages;
  }

  function restoreWorkbench() {
    if (!attentionReturn) return;
    const saved = attentionReturn;
    attentionReturn = null;
    restoreListState(saved.list);
    projectFilter.value = listState.project;
    changeDashboardTab(dashboardTabs[0]);
    boardScroll = saved.boardScroll;
    renderAttention(saved.key);
    const focused = [...attentionList.querySelectorAll("button")].find(item => item.dataset.key === saved.key);
    (focused || dashboardTabs[0]).focus({preventScroll: true});
    window.scrollTo(0, saved.scroll);
  }

  function bindNavigation() {
    dashboardNav.append(projectPicker);
    tasksView.setAttribute("role", "tabpanel");
    tasksView.setAttribute("aria-labelledby", "tab-board");
    for (const tab of dashboardTabs) {
      tab.addEventListener("click", () => {
        if (reportSettings?.saving) return;
        if (tab === dashboardTabs[0] && attentionReturn) restoreWorkbench();
        else changeDashboardTab(tab);
      });
      tab.addEventListener("keydown", (event) => {
        const index = dashboardTabs.indexOf(tab);
        const length = dashboardTabs.length;
        const targets = {ArrowLeft: (index + length - 1) % length, ArrowRight: (index + 1) % length, Home: 0, End: length - 1};
        if (!Object.hasOwn(targets, event.key)) return;
        event.preventDefault();
        if (reportSettings?.saving) return;
        const next = dashboardTabs[targets[event.key]];
        next.click();
        next.focus({preventScroll: true});
      });
    }
    for (const [control, other, delta] of [[attentionPrevious, attentionNext, -1], [attentionNext, attentionPrevious, 1]]) {
      control.addEventListener("click", () => {
        attentionPage += delta;
        renderAttention();
        if (control.disabled) other.focus();
      });
    }
    narrowAttention.addEventListener("change", () => {
      if (workbench.hidden) return;
      const key = document.activeElement?.dataset.key;
      renderAttention(key);
      if (key) [...attentionList.querySelectorAll("button")].find(item => item.dataset.key === key)?.focus();
    });
    returnWorkbench.addEventListener("click", restoreWorkbench);
  }
