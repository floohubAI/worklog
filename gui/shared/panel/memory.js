  const memoryOverview = byId("memory-overview");
  const memorySettings = byId("memory-settings");
  const memoryBody = byId("memory-overview-body");
  const memoryTime = byId("memory-overview-time");
  const memoryStatus = byId("memory-overview-status");
  const memoryForm = byId("memory-settings-form");
  const memorySwitch = byId("memory-enabled");
  const memoryInterval = byId("memory-interval");
  const memoryConfirm = byId("memory-confirm");
  const memoryConfirmation = byId("memory-confirmation");
  const memorySettingsStatus = byId("memory-settings-state");
  const memorySettingsError = byId("memory-settings-error");
  const memoryNextCheck = byId("memory-next-check");
  const memorySave = byId("memory-settings-save");

  const memoryBackendStatus = {
    disabled: "记忆已关闭",
    not_confirmed: "尚未启用 Codex CLI 后台",
    unavailable: "Codex CLI 后台不可用",
    ready: "Codex CLI 后台已就绪",
    running: "正在整理",
  };
  const memoryViewMessages = {
    missing: "尚未生成概览",
    invalid: "概览已失效，等待重新整理",
    recovering: "概览待恢复",
    upgrade_required: "请先备份项目并升级到 schema 5。",
  };
  const memoryPollMs = 2000;
  let overviewTarget = null;
  let overviewClock;
  let overviewRequests = 0;
  let overviewApplied = 0;
  let settingsVersion = 0;
  let savedMemorySettings = null;
  let savingMemory = false;

  function replaceMemoryText(node, value) {
    if (node.textContent !== value) node.textContent = value;
  }

  function showMemoryBody(body, updatedAt) {
    replaceMemoryText(memoryBody, body || "");
    memoryBody.hidden = !body;
    replaceMemoryText(memoryTime, updatedAt ? formatTime(updatedAt) : "");
    memoryTime.hidden = !updatedAt;
  }

  function clearMemoryViews() {
    overviewTarget = null;
    window.clearInterval(overviewClock);
    showMemoryBody();
    if (memoryOverview.open) memoryOverview.close();
    if (memorySettings.open) memorySettings.close();
  }

  async function refreshMemoryOverview() {
    const target = overviewTarget;
    if (!target || !memoryOverview.open || document.hidden || savingMemory || target.unreadable) return;
    const request = ++overviewRequests;
    const currentView = viewEpoch;
    const result = await callTool(target.global ? "read_worklog_global_overview" : "read_worklog_project_overview",
      target.global ? {} : projectTarget(target.project), 4000);
    if (request <= overviewApplied || target !== overviewTarget || currentView !== viewEpoch || !memoryOverview.open) return;
    overviewApplied = request;
    const currentIdentity = result.project;
    if (result.state !== "ready" || (!target.global && (
      currentIdentity?.project_id !== target.project.id || currentIdentity?.data_generation !== target.project.generation
    ))) {
      showMemoryBody();
      replaceMemoryText(memoryStatus, result.message || t("无法读取概览，请核对项目登记与读取权限。"));
      return;
    }

    const hasBody = result.memoryStatus === "available" && typeof result.overview === "string";
    showMemoryBody(hasBody ? result.overview : "", hasBody ? result.updatedAt : null);
    let label = memoryViewMessages[result.memoryStatus] || "无法读取概览，请核对项目登记与读取权限。";
    if (result.memoryStatus === "disabled") label = memoryBackendStatus.disabled;
    else if (result.backendStatus === "running") label = memoryBackendStatus.running;
    else if (result.failed) label = "上次整理失败";
    else if (result.memoryStatus === "missing" && result.backendStatus === "not_confirmed") label = memoryBackendStatus.not_confirmed;
    else if (result.memoryStatus === "missing" && result.backendStatus === "unavailable") label = memoryBackendStatus.unavailable;
    else if (hasBody) label = result.kind === "first" ? "首次整理 · 根据任务标题归纳" : "已整理 · 包含核实后的内容";
    replaceMemoryText(memoryStatus, t(label));
  }

  function openMemoryOverview(project, global = false) {
    const unreadable = !global && project?.state !== "ready";
    overviewTarget = {project, global, unreadable};
    window.clearInterval(overviewClock);
    showMemoryBody();
    const heading = byId("memory-overview-title");
    const target = byId("memory-target");
    heading.textContent = t(global ? "全局概览" : "项目概览");
    target.textContent = project ? projectLabel(project) : "";
    target.hidden = !project;
    memoryStatus.textContent = unreadable
      ? (project ? panelMessage(project) || t("无法读取概览，请核对项目登记与读取权限。") : t("先选择项目，再查看概览。"))
      : t("正在读取概览…");
    if (!memoryOverview.open) memoryOverview.showModal();
    if (!unreadable) {
      void refreshMemoryOverview();
      overviewClock = window.setInterval(() => { void refreshMemoryOverview(); }, memoryPollMs);
    }
  }

  function projectOverviewButton(project) {
    const label = t("项目概览");
    const action = button("", "icon-button project-overview-action");
    action.setAttribute("aria-label", label);
    action.title = label;
    action.setAttribute("aria-haspopup", "dialog");
    action.append(icon("memory-overview"));
    action.addEventListener("click", () => openMemoryOverview(project));
    return action;
  }

  function showMemorySettings(result) {
    savedMemorySettings = result.state === "ready" ? result.settings : null;
    memoryForm.hidden = !savedMemorySettings;
    memorySettingsError.hidden = !!savedMemorySettings;
    memorySettingsError.textContent = savedMemorySettings ? "" : result.message || t("无法读取概览，请核对项目登记与读取权限。");
    if (!savedMemorySettings) return;
    const settings = savedMemorySettings;
    memorySwitch.checked = settings.enabled;
    memoryInterval.value = settings.interval_hours;
    memoryConfirm.checked = false;
    memoryConfirmation.hidden = settings.confirmed;
    memorySettingsStatus.textContent = [
      t(memoryBackendStatus[settings.status] || memoryBackendStatus.unavailable), settings.reason,
    ].filter(Boolean).join(" · ");
    const nextCheck = settings.automatic_schedule && settings.enabled &&
      ["ready", "running"].includes(settings.status) ? settings.next_check_at : null;
    memoryNextCheck.hidden = !nextCheck;
    memoryNextCheck.textContent = nextCheck ? t("下次检查") + " · " + formatTime(nextCheck) : "";
  }

  async function openMemorySettings() {
    if (memorySettings.open || savingMemory) return;
    const version = ++settingsVersion;
    const currentView = viewEpoch;
    savedMemorySettings = null;
    memoryForm.hidden = memoryNextCheck.hidden = memorySettingsError.hidden = true;
    memorySettingsStatus.textContent = t("正在读取记忆设置…");
    memorySettings.showModal();
    const result = await callTool("read_worklog_memory_settings", {});
    if (version === settingsVersion && memorySettings.open && currentView === viewEpoch) showMemorySettings(result);
  }

  async function saveMemoryFromPanel(event) {
    event.preventDefault();
    if (savingMemory || !savedMemorySettings) return;
    const enabled = memorySwitch.checked;
    const hours = memoryInterval.valueAsNumber;
    const intervalValid = Number.isInteger(hours) && hours >= 1 && hours <= 24;
    if (!intervalValid && enabled) {
      memorySettingsError.textContent = t("维护间隔须为 1 至 24 的整数小时。");
      memorySettingsError.hidden = false;
      memoryInterval.focus();
      return;
    }
    const values = {};
    if (enabled !== savedMemorySettings.enabled) values.enabled = enabled;
    if (intervalValid && hours !== savedMemorySettings.interval_hours) values.interval_hours = hours;
    if (!savedMemorySettings.confirmed && memoryConfirm.checked) values.confirm_backend = true;
    if (!Object.keys(values).length) {
      memorySettings.close();
      return;
    }
    const currentView = viewEpoch;
    const version = settingsVersion;
    savingMemory = memorySave.disabled = true;
    memorySettingsError.hidden = true;
    overviewApplied = ++overviewRequests;
    const result = await callTool("save_worklog_memory_settings", {settings: values});
    savingMemory = memorySave.disabled = false;
    if (result.state === "ready" && !result.settings.enabled) {
      overviewApplied = ++overviewRequests;
      showMemoryBody();
      replaceMemoryText(memoryStatus, t("记忆已关闭"));
    }
    if (!memorySettings.open || version !== settingsVersion || currentView !== viewEpoch) return;
    if (result.state === "ready") {
      showMemorySettings(result);
      memorySettings.close();
      if (result.settings.enabled) void refreshMemoryOverview();
      return;
    }
    memorySettingsError.textContent = result.message;
    memorySettingsError.hidden = false;
    void refreshMemoryOverview();
  }

  function bindMemory() {
    const globalButton = byId("open-global-overview");
    const projectButton = byId("open-project-overview");
    globalButton.hidden = !dashboard;
    projectButton.hidden = dashboard;
    globalButton.addEventListener("click", () => openMemoryOverview(null, true));
    projectButton.addEventListener("click", () => openMemoryOverview(allProjects[0]));
    byId("open-memory-settings").addEventListener("click", () => { void openMemorySettings(); });
    byId("memory-overview-settings").addEventListener("click", () => { void openMemorySettings(); });
    byId("memory-overview-close").addEventListener("click", () => memoryOverview.close());
    memoryOverview.addEventListener("close", () => {
      if (memoryOverview.open) return;
      window.clearInterval(overviewClock);
      overviewTarget = null;
      showMemoryBody();
    });
    byId("memory-settings-cancel").addEventListener("click", () => memorySettings.close());
    memorySettings.addEventListener("close", () => { if (!memorySettings.open) settingsVersion++; });
    const saveMemory = event => { void saveMemoryFromPanel(event); };
    memorySave.addEventListener("click", saveMemory);
    memoryForm.addEventListener("submit", saveMemory);
    document.addEventListener("visibilitychange", () => { void refreshMemoryOverview(); });
  }
