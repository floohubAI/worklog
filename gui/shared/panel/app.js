  function showUnavailable(result) {
    closeMemoryOverview();
    tasksView.hidden = true;
    hideReportSettings();
    dashboardNav.hidden = workbench.hidden = true;
    if (dashboard) syncGlobalOverviewButton();
    for (const kind of reportTabs.values()) byId("dashboard-" + kind).hidden = true;
    if (!dashboard) projectName.hidden = true;
    retryProject.hidden = dashboard;
    if (!dashboard && result?.code === "not_initialized") {
      panelStatus.hidden = true;
      showGuide();
      return;
    }
    emptyWorklog.hidden = true;
    panelStatus.textContent = result?.state === "project_required"
      ? t("请选择项目") : panelMessage(result) || t("无法读取 workLog 任务，请重试。");
    panelStatus.hidden = false;
  }

  function renderSidebarPicker(result) {
    if (dashboard || localeSource.client === "agy") return;
    const choices = result?.projectChoices || (result?.state === "project_required" ? result.projects : null) || [];
    const current = result?.state === "ready" ? result.id : null;
    const options = choices.map(item => new Option(item.name + " · " + item.path, item.id));
    if (!current) options.unshift(new Option(t("请选择项目"), ""));
    if (current && !choices.some(item => item.id === current)) {
      options.unshift(new Option(result.projectName + " · " + result.path, current));
    }
    sidebarProject.replaceChildren(...options);
    sidebarProject.value = current || "";
    sidebarProjectPicker.hidden = !options.length;
  }

  async function switchSidebarProject() {
    if (!sidebarProject.value) return;
    const selected = sidebarProject.value;
    const epoch = ++viewEpoch;
    clearMemoryViews();
    isWriting = false;
    pendingWrite = undefined;
    if (dialog.open) dialog.close();
    closeStatusMenu();
    allProjects = [];
    tasksView.hidden = true;
    projectName.hidden = true;
    sidebarProject.disabled = true;
    refresh.disabled = true;
    refreshInProgress = true;
    retryProject.disabled = true;
    listState.page = 1;
    listState.expanded = null;
    listState.project = "";
    listState.tags.clear();
    const result = await callTool("worklog_panel_select", {projectId: selected});
    if (epoch !== viewEpoch) return;
    acceptView(result);
    refreshInProgress = false;
    sidebarProject.disabled = false;
    refresh.disabled = false;
    retryProject.disabled = false;
  }

  function acceptView(result, targetTask) {
    window.clearTimeout(timeout);
    initializedData = true;
    renderSidebarPicker(result);
    if (result?.state !== "ready") {
      showUnavailable(result);
      return false;
    }
    if (dashboard ? !Array.isArray(result.projects) : !Array.isArray(result.tasks)) {
      showUnavailable({message: t("Codex 返回的任务数据格式不正确。请尝试重新打开面板。")});
      return false;
    }
    allProjects = dashboard ? result.projects : [result];
    dashboardData = dashboard ? result : null;
    panelStatus.hidden = true;
    retryProject.hidden = true;
    if (allProjects.length === 0) {
      tasksView.hidden = true;
      showGuide();
      if (!dashboard) return true;
    }
    if (allProjects.length) emptyWorklog.hidden = true;
    if (dashboard) {
      if (listState.project && !allProjects.some((project) => projectViewKey(project) === listState.project)) {
        listState.project = "";
        listState.page = 1;
        taskListViewport.scrollTop = 0;
      }
      projectOptions(projectFilter, allProjects, t("全部项目"), listState.project);
    } else {
      if (overviewTarget && !sameOverviewProject(overviewTarget.project, result)) closeMemoryOverview();
      projectName.textContent = result.path ? result.projectName + " · " + result.path : result.projectName;
      projectName.title = result.path || "";
      projectName.hidden = false;
    }
    if (dashboard) {
      dashboardNav.hidden = false;
      changeDashboardTab(activeDashboardTab, targetTask);
    } else {
      tasksView.hidden = false;
      renderList(targetTask);
    }
    return true;
  }

  async function refreshProject(feedback = t("已刷新任务。"), targetTask) {
    if (refreshInProgress) return false;
    const epoch = viewEpoch;
    const fromGuide = !emptyWorklog.hidden;
    refreshInProgress = true;
    refresh.disabled = true;
    retryProject.disabled = true;
    if (tasksView.hidden) panelStatus.hidden = true;
    refreshStatus.textContent = t("正在刷新任务…");
    const result = await callTool(openTool, {});
    if (epoch !== viewEpoch) return false;
    const ok = acceptView(result, targetTask);
    refreshInProgress = false;
    refresh.disabled = false;
    retryProject.disabled = false;
    if (feedback === t("已刷新任务。")) {
      if (!ok || allProjects.length === 0) feedback = "";
      else if (fromGuide && allProjects.length === 1) feedback = t("读取到「") + projectLabel(allProjects[0]) + t("」。");
    }
    refreshStatus.textContent = feedback;
    return ok;
  }

  function applyHostContext(context) {
    applyTheme(context?.theme);
    const previousMaterialSupport = hostAllowsMaterialActions();
    const changed = localize(context);
    configureUpdates();
    if (!changed && previousMaterialSupport === hostAllowsMaterialActions()) return;
    if (dashboard) projectName.textContent = t("项目总览");
    if (!emptyWorklog.hidden) {
      emptyWorklog.replaceChildren();
      showGuide();
    }
    if (initializedData && !dialog.open && !isWriting) {
      if (dashboard && !dashboardNav.hidden) {
        projectOptions(projectFilter, allProjects, t("全部项目"), listState.project);
        changeDashboardTab(activeDashboardTab);
      } else if (!dashboard) renderList();
    }
  }

  function startPanel() {
    localize();
    if (dashboard) {
      projectName.textContent = t("项目总览");
      projectName.hidden = false;
      bindNavigation();
      bindReports();
    }
    sidebarProject.addEventListener("change", () => { void switchSidebarProject(); });
    bindTaskList();
    bindTagFilters();
    bindTaskActions();
    bindUpdates();
    bindMemory();
    refresh.addEventListener("click", () => {
      void refreshProject();
      refreshUpdates();
    });
    retryProject.addEventListener("click", async () => {
      if (await refreshProject() && !projectName.hidden) projectName.focus();
    });
    connectHost();
  }

  startPanel();
