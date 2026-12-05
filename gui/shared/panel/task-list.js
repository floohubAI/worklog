  const priorityLabels = new Map([
    ["p0", "P0 最高"], ["p1", "P1 高"], ["p2", "P2 常规"], ["p3", "P3 低"], [null, "未设置"],
  ]);
  const taskPriority = task => priorityLabels.has(task.priority) ? task.priority : null;

  function priorityMark(priority) {
    const mark = element("span", "", "priority-mark");
    mark.dataset.priority = priority ?? "unset";
    mark.setAttribute("aria-hidden", "true");
    mark.append(priority === null ? icon("unset-priority") : priority.toUpperCase());
    return mark;
  }

  function renderTask(project, task, index) {
    const row = taskTemplate.content.firstElementChild.cloneNode(true);
    const find = (selector) => row.querySelector(selector);
    const toggle = find(".task-toggle");
    const status = find(".task-status");
    const [statusLabel, statusIcon] = statuses.get(task.status) || ["未知状态", "todo"];
    const label = t(statusLabel);
    const key = taskKey(project, task);
    const writable = project.writable && !task.archived;
    row.dataset.status = task.status;
    row.dataset.key = key;
    find(".task-title").textContent = task.archived ? task.title + " · " + t("已归档") : task.title;
    find(".task-number").textContent = task.number;
    const priority = taskPriority(task);
    const priorityName = t(priorityLabels.get(priority));
    const priorityButton = find(".task-priority");
    priorityButton.append(priorityMark(priority));
    priorityButton.disabled = !writable;
    priorityButton.setAttribute("aria-label", task.number + t(" 优先级：") + priorityName);
    priorityButton.title = priorityName;
    find(".priority-value").textContent = priorityName;
    if (writable) priorityButton.addEventListener("click", () => openPriorityMenu(project, task, priorityButton));
    status.append(icon(statusIcon));
    status.disabled = !writable;
    status.setAttribute("aria-label", task.number + " " + label + (writable ? t("，切换状态") : ""));
    status.title = label;
    if (writable) {
      status.append(element("span", "", "caret"));
      status.addEventListener("click", () => openStatusMenu(project, task, status));
    }
    if (task.updatedAt && Number.isFinite(Date.parse(task.updatedAt))) {
      const date = new Date(task.updatedAt);
      const time = find(".task-updated");
      time.hidden = false;
      time.dateTime = task.updatedAt;
      time.title = formatTime(task.updatedAt);
      find(".task-day").textContent = new Intl.DateTimeFormat(panelLanguage, {
        month: "numeric", day: "numeric",
      }).format(date);
      find(".task-clock").textContent = " " + compactTime.format(date);
    }

    const detail = find(".task-detail");
    const loadSections = taskSectionsLoader(row, project, task);
    detail.id = "task-detail-" + index;
    toggle.setAttribute("aria-controls", detail.id);
    const setOpen = (open) => {
      detail.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      if (open) void loadSections();
    };
    toggle.addEventListener("click", () => {
      if (listState.expanded === key) {
        listState.expanded = null;
        setOpen(false);
        return;
      }
      const previous = tasks.querySelector(".task-toggle[aria-expanded='true']");
      if (previous) {
        previous.setAttribute("aria-expanded", "false");
        byId(previous.getAttribute("aria-controls")).hidden = true;
      }
      listState.expanded = key;
      setOpen(true);
    });

    const progressValue = find(".progress-value");
    progressValue.textContent = task.progress?.summary || t("暂无进展");
    progressValue.toggleAttribute("data-empty", !task.progress);
    const progressMeta = find(".progress-meta");
    progressMeta.textContent = metadata(task.progress);
    progressMeta.hidden = !progressMeta.textContent;
    if (task.progress?.sessionId) progressMeta.title = t("来源会话 ") + task.progress.sessionId;
    const next = terminal.has(task.status) ? null : task.nextStep;
    find(".next").toggleAttribute("data-empty", !next);
    find(".next-value").textContent = next || t("暂无下一步");
    const continueTask = find(".continue-task");
    continueTask.hidden = !supportsContinue || terminal.has(task.status);
    continueTask.setAttribute("aria-label", t("继续任务 ") + task.number);
    continueTask.title = t("继续任务 ") + task.number;
    const continueFeedback = find(".continue-feedback");
    continueTask.addEventListener("click", async () => {
      continueTask.disabled = true;
      continueFeedback.hidden = true;
      const result = await callTool("prepare_worklog_continue", {...taskTarget(project, task), locale: panelLanguage});
      if (result?.state === "ready" && typeof result.url === "string" && result.url.startsWith("codex://threads/new?")) {
        const response = await callHost("ui/open-link", {url: result.url});
        if (!openedLink(response)) {
          continueFeedback.textContent = t("Codex 未能打开新聊天。请重新读取任务后重试。");
          continueFeedback.hidden = false;
        }
      } else {
        continueFeedback.textContent = result?.message || t("无法准备新聊天，请重试。");
        continueFeedback.hidden = false;
      }
      continueTask.disabled = false;
    });

    const handoffEntry = task.handoff;
    const originalToggle = find(".original-toggle");
    const handoffMetadata = metadata(handoffEntry);
    find(".handoff-meta").textContent = handoffMetadata;
    find(".handoff-meta").hidden = !handoffMetadata;
    if (handoffEntry?.sessionId) find(".handoff-meta").title = t("来源会话 ") + handoffEntry.sessionId;
    find(".handoff-summary").textContent = handoffEntry ? handoffEntry.summary || t("暂无交接摘要") : t("暂无交接记录");
    originalToggle.hidden = !handoffEntry;
    if (handoffEntry) {
      const original = find(".handoff .original");
      original.id = "handoff-original-" + index;
      originalToggle.setAttribute("aria-controls", original.id);
      const loadOriginal = originalLoader(original, project, task, { source: "entry", recordId: handoffEntry.id }, () =>
        callTool("read_worklog_codex_handoff", { ...taskTarget(project, task), entryId: handoffEntry.id }),
        t("这条交接没有记录原文。"));
      originalToggle.addEventListener("click", () => {
        original.hidden = !original.hidden;
        originalToggle.setAttribute("aria-expanded", String(!original.hidden));
        const action = original.hidden ? t("查看交接原文") : t("收起交接原文");
        originalToggle.setAttribute("aria-label", action);
        originalToggle.title = action;
        if (!original.hidden) void loadOriginal();
      });
    }
    renderTaskTags(row, project, task);
    setOpen(listState.expanded === key);
    return row;
  }

  function renderList(targetTask = null) {
    closeStatusMenu();
    const scopes = scopedProjects();
    const available = scopes.flatMap(boardTasks);
    renderTagFilters(available);
    const statusCounts = new Map([["all", 0], ["active", 0]]);
    const priorityCounts = new Map([["all", 0]]);
    for (const task of available.filter(matchesTags)) {
      if (matchesPriority(task)) {
        statusCounts.set("all", statusCounts.get("all") + 1);
        const status = dashboard ? dashboardStatus(task) : task.status;
        statusCounts.set(status, (statusCounts.get(status) || 0) + 1);
        if (dashboard && dashboardCategory(task) === "pending") {
          statusCounts.set("pending", (statusCounts.get("pending") || 0) + 1);
        }
        if (!terminal.has(task.status)) statusCounts.set("active", statusCounts.get("active") + 1);
      }
      if (matchesStatus(task)) {
        priorityCounts.set("all", priorityCounts.get("all") + 1);
        const priority = taskPriority(task);
        priorityCounts.set(priority, (priorityCounts.get(priority) || 0) + 1);
      }
    }
    if (!scopes.some((project) => boardTasks(project).some((task) => visible(task) && taskKey(project, task) === listState.expanded))) {
      listState.expanded = null;
    }
    filters.replaceChildren();
    for (const [key, [label, statusIcon]] of statuses) {
      if (!dashboard && ["active", "pending"].includes(key)) continue;
      const filter = button("", "filter");
      filter.dataset.status = key;
      filter.setAttribute("aria-pressed", String(key === listState.status));
      filter.setAttribute("aria-controls", "tasks");
      filter.append(icon(statusIcon), t(label), element("span", String(statusCounts.get(key) || 0), "count"));
      filter.addEventListener("click", () => {
        if (listState.status !== key) {
          listState.status = key;
          if (key !== "DONE") listState.archived = false;
          renderFirstPage();
        }
        focusFilter();
      });
      filters.append(filter);
    }
    priorityFilters.replaceChildren();
    for (const [priority, label] of [["all", t("全部优先级")], ...priorityLabels]) {
      const filter = button("", "filter");
      filter.dataset.priority = priority ?? "unset";
      filter.setAttribute("aria-pressed", String(listState.priority === priority));
      filter.setAttribute("aria-controls", "tasks");
      const count = String(priorityCounts.get(priority) || 0);
      filter.setAttribute("aria-label", t(label) + " " + count);
      filter.append(priority === "all" ? t(label) : priorityMark(priority), element("span", count, "count"));
      filter.addEventListener("click", () => {
        if (listState.priority !== priority) {
          listState.priority = priority;
          renderFirstPage();
        }
        focusFilter(priorityFilters);
      });
      priorityFilters.append(filter);
    }

    const statusOrder = ["IN_PROGRESS", "BLOCKED", "TODO", "PAUSED", "DONE", "CANCELLED"];
    const groups = dashboard
      ? scopes.map((project) => ({project, status: null, list: boardTasks(project).filter(visible)}))
      : statusOrder.map((status) => ({
        project: scopes[0], status, list: available.filter((task) => task.status === status && visible(task)),
      })).filter(({list}) => list.length > 0);
    const total = groups.reduce((count, {list}) => count + list.length, 0);
    const pageCount = Math.max(1, Math.ceil(total / pageSize));
    const oldPage = listState.page;
    if (targetTask) {
      const targetIndex = groups.flatMap(({project, list}) => list.map((task) => taskKey(project, task))).indexOf(targetTask);
      if (targetIndex !== -1) listState.page = Math.floor(targetIndex / pageSize) + 1;
    }
    listState.page = Math.max(1, Math.min(listState.page, pageCount));
    const pageStart = (listState.page - 1) * pageSize;
    const pageEnd = Math.min(pageStart + pageSize, total);

    tasks.replaceChildren();
    const idLength = available.reduce((longest, task) => Math.max(longest, task.number.length), 0);
    tasks.style.setProperty("--task-number-width", idLength * 7 + "px");
    let index = 0;
    function group(status, project, list, groupCount) {
      const name = dashboard ? projectLabel(project) : t(statuses.get(status)[0]);
      const key = projectViewKey(project);
      const mark = dashboard ? "folder" : statuses.get(status)[1];
      const wrapper = element(dashboard ? "details" : "section", "", "group");
      const heading = element(dashboard ? "summary" : "h2", "", "group-heading");
      if (dashboard) heading.append(chevron());
      else wrapper.dataset.status = status;
      heading.append(icon(mark), element("span", name), element("span", groupCount + (dashboard ? "" : t(" 项")), "count"));
      wrapper.append(heading);
      if (dashboard) {
        wrapper.open = !closedProjects.has(key);
        wrapper.addEventListener("toggle", () => {
          if (!wrapper.isConnected) return;
          if (wrapper.open) closedProjects.delete(key);
          else closedProjects.add(key);
        });
      }
      const rows = element("div", "", "task-rows");
      if (project.state !== "ready") rows.append(element("p", panelMessage(project) || t("无法读取此项目。请检查登记后刷新。"), "group-note empty"));
      else if (list.length === 0) rows.append(element("p",
        boardTasks(project).length ? t("该筛选范围内暂无任务。") : t("此项目还没有任务。"), "group-note empty"));
      else for (const task of list) rows.append(renderTask(project, task, index++));
      wrapper.append(rows);
      return wrapper;
    }
    let groupStart = 0;
    for (const {status, project, list} of groups) {
      const rows = list.slice(Math.max(0, pageStart - groupStart), Math.max(0, pageEnd - groupStart));
      // 保留空项目或无法读取项目的提示，不占任务名额。
      const emptyGroupPage = Math.min(pageCount, Math.floor(groupStart / pageSize) + 1);
      if (rows.length || (!list.length && listState.page === emptyGroupPage)) {
        tasks.append(group(status, project, rows, list.length));
      }
      groupStart += list.length;
    }
    pagination.hidden = total === 0;
    previousPage.disabled = listState.page <= 1;
    nextPage.disabled = listState.page >= pageCount;
    byId("page-range").textContent = total ? (pageStart + 1) + "–" + pageEnd : "";
    byId("page-task-count").textContent = total;
    byId("page-number").textContent = listState.page;
    byId("page-count").textContent = pageCount;
    if (listState.page !== oldPage) taskListViewport.scrollTop = 0;
    const hasReadableProjects = scopes.some((project) => project.state === "ready");
    const filterEmpty = hasReadableProjects && total === 0 && available.length > 0;
    tasksEmpty.hidden = !filterEmpty && (dashboard || available.length > 0);
    byId("empty-tasks-message").textContent = filterEmpty ? t("当前筛选下暂无任务。") : t("此项目还没有任务。");
    byId("show-all").hidden = !filterEmpty || (listState.status === "all" && listState.priority === "all" && !listState.tags.size);
    addTask.disabled = !allProjects.some((project) => project.writable);
  }

  function renderFirstPage() {
    listState.page = 1;
    renderList();
    taskListViewport.scrollTop = 0;
  }

  function turnPage(delta, origin, other) {
    listState.page += delta;
    renderList();
    taskListViewport.scrollTop = 0;
    if (origin.disabled) other.focus({preventScroll: true});
  }

  function chevron() {
    const mark = icon("chevron");
    mark.classList.add("icon-chevron");
    return mark;
  }

  function focusFilter(group = filters) {
    group.querySelector('[aria-pressed="true"]')?.focus();
  }

  function projectLabel(project) {
    const name = project.projectName || project.path;
    const sharedName = allProjects.some((other) => other !== project && (other.projectName || other.path) === name);
    return dashboard && sharedName ? name + " · " + project.path : name;
  }

  function projectOptions(select, projects, placeholder, selected = "") {
    const list = [new Option(placeholder, "")];
    for (const project of projects) list.push(new Option(projectLabel(project), projectViewKey(project)));
    select.replaceChildren(...list);
    select.value = selected;
  }

  function bindTaskList() {
    previousPage.addEventListener("click", () => turnPage(-1, previousPage, nextPage));
    nextPage.addEventListener("click", () => turnPage(1, nextPage, previousPage));
    taskListViewport.addEventListener("scroll", closeStatusMenu);
    projectFilter.addEventListener("change", () => {
      if (listState.project === projectFilter.value) return;
      listState.project = projectFilter.value;
      listState.archived = false;
      const report = reportTabs.get(activeDashboardTab);
      if (dashboard && report) renderReport(report);
      else renderFirstPage();
    });
    byId("show-all").addEventListener("click", () => {
      listState.tags.clear();
      listState.status = "all";
      listState.priority = "all";
      listState.archived = false;
      renderFirstPage();
      focusFilter();
    });
  }
