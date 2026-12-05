  function showUnavailable(result) {
    tasksView.hidden = true;
    hideReportSettings();
    dashboardNav.hidden = workbench.hidden = true;
    for (const kind of reportTabs.values()) byId("dashboard-" + kind).hidden = true;
    if (!dashboard) projectName.hidden = true;
    retryProject.hidden = dashboard;
    if (!dashboard && result?.code === "not_initialized") {
      panelStatus.hidden = true;
      showGuide();
      return;
    }
    emptyWorklog.hidden = true;
    panelStatus.textContent = panelMessage(result) || t("无法读取 workLog 任务，请重试。");
    panelStatus.hidden = false;
  }

  function acceptView(result, targetTask) {
    window.clearTimeout(timeout);
    initializedData = true;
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
      projectName.textContent = result.projectName;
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
    const fromGuide = !emptyWorklog.hidden;
    refreshInProgress = true;
    refresh.disabled = true;
    retryProject.disabled = true;
    if (tasksView.hidden) panelStatus.hidden = true;
    refreshStatus.textContent = t("正在刷新任务…");
    const result = await callTool(openTool, {});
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
    bindTaskList();
    bindTagFilters();
    bindTaskActions();
    bindUpdates();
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
