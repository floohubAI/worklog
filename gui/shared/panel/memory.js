  const memoryOverview = byId("memory-overview");
  const memorySettings = byId("memory-settings");
  const memoryHeading = byId("memory-overview-title");
  const memoryTarget = byId("memory-target");
  const memoryBody = byId("memory-overview-body");
  const memoryMore = byId("memory-overview-more");
  const memoryTime = byId("memory-overview-time");
  const memoryStatus = byId("memory-overview-status");
  const memoryOverviewBackend = byId("memory-overview-backend");
  const memoryOverviewFailure = byId("memory-overview-failure");
  const memoryOverviewReceipt = byId("memory-overview-receipt");
  const memorySaveReceipt = byId("memory-save-receipt");
  const memoryForm = byId("memory-settings-form");
  const memorySwitch = byId("memory-enabled");
  const memoryInterval = byId("memory-interval");
  const memoryConfirm = byId("memory-confirm");
  const memoryConfirmation = byId("memory-confirmation");
  const memorySettingsBackend = byId("memory-settings-backend");
  const memorySettingsStatus = byId("memory-settings-state");
  const memorySettingsReason = byId("memory-settings-reason");
  const memorySettingsError = byId("memory-settings-error");
  const memorySettingsRetry = byId("memory-settings-retry");
  const memorySettingsCancel = byId("memory-settings-cancel");
  const memorySettingsReadiness = byId("memory-settings-readiness");
  const memoryNextCheck = byId("memory-next-check");
  const memorySave = byId("memory-settings-save");
  const memorySelectionFields = byId("memory-selection");
  const memoryAgent = byId("memory-agent");
  const memoryModel = byId("memory-model");
  const memoryReasoning = byId("memory-reasoning");
  const memoryOptionsStatus = byId("memory-options-status");
  const memoryTest = byId("memory-test");
  const memoryTestStatus = byId("memory-test-status");
  const globalOverviewButton = byId("open-global-overview");
  const sidebarOverviewButton = byId("open-project-overview");

  const memoryBackendStatus = {
    disabled: "记忆已关闭",
    not_confirmed: "尚未启用记忆整理后台",
    unavailable: "记忆整理后台不可用",
    ready: "记忆整理后台已就绪",
    running: "后台正在整理",
  };
  const memoryViewMessages = {
    disabled: "记忆已关闭",
    missing: "尚未生成概览",
    invalid: "概览已失效，等待重新整理",
    recovering: "概览待恢复",
    upgrade_required: "请先备份项目并升级到 schema 5。",
  };
  const memoryFailureHints = {
    memory_auth_failed: "请重新登录所选 Agent。",
    memory_backend_timeout: "整理超时，请核对后台后重试。",
    memory_context_too_large: "整理材料超出后台上下文容量，请核对所选模型。",
    memory_backend_config: "请核对所选 Agent 的本机配置。",
    memory_capacity_exceeded: "整理结果超出存储容量。",
  };
  const memoryReadinessHints = {
    upgrade_required: "项目库版本较旧，请先备份并单独升级到 schema 5。",
    duplicate_project: "项目身份重复，请核对登记并处理重复项。",
    identity_mismatch: "登记的项目身份与数据库不符，请核对项目登记。",
    unavailable: "项目不可读取，请核对登记目录和访问权限。",
  };
  const memorySectionIcons = [
    [/^(?:当前阶段|当前状态|项目阶段|current (?:stage|status)|phase)/i, "progress"],
    [/^(?:近期进展|工作进展|最近进展|recent progress)/i, "history"],
    [/^(?:关键决定|关键决策|主要决定|key decisions?)/i, "check"],
    [/^(?:下一步|后续计划|next steps?)/i, "next"],
    [/^(?:未解决|待解决|待确认|风险|阻塞|open issues?|risks?|blockers?)/i, "blocked"],
    [/^(?:结果回顾|成果|验收|outcomes?|results?|verification)/i, "done"],
    [/^(?:项目关系|项目关联|关系|跨项目|connections?|relationships?)/i, "handoff"],
    [/^(?:近期项目|活跃项目|recent projects|active projects)/i, "folder"],
    [/^(?:近期主题|工作主题|recent themes|topics?)/i, "all"],
  ];
  const memoryPollMs = 2000;
  let overviewTarget = null;
  let overviewRow = null;
  let overviewText = "";
  let overviewClock;
  let overviewRequests = 0;
  let overviewApplied = 0;
  let settingsVersion = 0;
  let savedMemorySettings = null;
  let savingMemory = false;
  let memoryOptions = null;
  let optionsVersion = 0;
  let testVersion = 0;

  const backendNames = {codex: "Codex", dsh: "DeepSeek Harness (DSH)", opencode: "OpenCode"};

  function replaceMemoryText(node, value) {
    if (node.textContent !== value) node.textContent = value;
  }

  function setMemoryDetail(node, message = "") {
    replaceMemoryText(node, message);
    node.hidden = !message;
  }

  function showMemoryReadiness(section, readiness, message = t("暂时无法核对项目就绪情况。")) {
    section.hidden = false;
    const list = section.querySelector("ul");
    if (!readiness) {
      section.querySelector("p").textContent = message;
      list.replaceChildren();
      return;
    }
    section.querySelector("p").textContent = t("{ready} 个项目就绪，{skipped} 个项目跳过。")
      .replace("{ready}", readiness.ready).replace("{skipped}", readiness.skipped.length);
    list.replaceChildren(...readiness.skipped.map(project => {
      const item = element("li");
      item.append(element("strong", project.name),
        element("span", t(memoryReadinessHints[project.status] || memoryReadinessHints.unavailable)));
      return item;
    }));
  }

  function showMemoryOverviewDetails(result) {
    const backend = result?.backendStatus;
    const active = result && result.memoryStatus !== "disabled";
    const failureHint = result?.failed ? memoryFailureHints[result.failureCode] : "";
    const backendReason = result?.backendReason === failureHint ? "" : result?.backendReason;
    setMemoryDetail(memoryOverviewBackend, active && backend !== "ready"
      ? [t(memoryBackendStatus[backend] || ""), t(backendReason || "")].filter(Boolean).join(" · ")
      : "");
    setMemoryDetail(memoryOverviewFailure, active && result.failed
      ? [t("上次整理失败"), t(failureHint || "")].filter(Boolean).join(" · ")
      : "");
  }

  function updateMemoryOverflow() {
    const scrollable = !memoryBody.hidden && memoryBody.scrollHeight > memoryBody.clientHeight + 1;
    memoryBody.tabIndex = scrollable ? 0 : -1;
    memoryMore.hidden = !scrollable || memoryBody.scrollTop + memoryBody.clientHeight >= memoryBody.scrollHeight - 1;
  }

  function memorySection(title, text) {
    const section = element("section");
    const label = title.trim();
    const symbol = memorySectionIcons.find(([pattern]) => pattern.test(label))?.[1] || "file";
    const heading = element("h3");
    const mark = element("span", "", "memory-section-mark");
    mark.append(icon(symbol));
    heading.append(mark, element("span", label));
    section.append(heading, element("p", text.trim()));
    return section;
  }

  function showMemoryBody(body, updatedAt) {
    const text = body || "";
    if (text !== overviewText) {
      overviewText = text;
      const blocks = text ? text.split(/(?=^#{1,6}[ \t]+\S)/m).flatMap(block => {
        const heading = /^#{1,6}[ \t]+(.+)(?:\r?\n|$)/.exec(block);
        if (heading) return memorySection(heading[1], block.slice(heading[0].length));
        return block.trim().split(/\r?\n[ \t]*\r?\n/).map(paragraph => {
          const label = /^([^：:。！？!?\r\n]{1,20})(?:：|:[ \t]+)\s*(\S[\s\S]*)$/.exec(paragraph);
          return label ? memorySection(label[1], label[2]) : element("p", paragraph);
        });
      }) : [];
      memoryBody.replaceChildren(...blocks);
    }
    memoryBody.hidden = !body;
    replaceMemoryText(memoryTime, updatedAt ? t("概览更新于 {time}").replace("{time}", formatTime(updatedAt)) : "");
    memoryTime.hidden = !updatedAt;
    updateMemoryOverflow();
  }

  function closeMemoryOverview(restoreFocus = false) {
    if (!overviewTarget) return;
    const trigger = overviewTarget.trigger;
    overviewTarget = null;
    trigger.setAttribute("aria-expanded", "false");
    window.clearInterval(overviewClock);
    memoryOverview.hidden = true;
    if (overviewRow) {
      tasksView.before(memoryOverview);
      overviewRow.remove();
      overviewRow = null;
    }
    showMemoryBody();
    showMemoryOverviewDetails();
    memoryOverviewReceipt.textContent = "";
    if (restoreFocus && trigger.isConnected) trigger.focus({preventScroll: true});
  }

  function clearMemoryViews() {
    closeMemoryOverview();
    memorySaveReceipt.textContent = "";
    if (memorySettings.open) memorySettings.close();
  }

  async function refreshMemoryOverview() {
    const target = overviewTarget;
    if (!target || document.hidden || savingMemory || target.unreadable) return;
    const request = ++overviewRequests;
    const currentView = viewEpoch;
    const result = await callTool(target.global ? "read_worklog_global_overview" : "read_worklog_project_overview",
      target.global ? {} : projectTarget(target.project), 4000);
    if (request <= overviewApplied || target !== overviewTarget || currentView !== viewEpoch) return;
    overviewApplied = request;
    const currentIdentity = result.project;
    if (result.state !== "ready" || (!target.global && (
      currentIdentity?.project_id !== target.project.id || currentIdentity?.data_generation !== target.project.generation
    ))) {
      showMemoryBody();
      showMemoryOverviewDetails();
      replaceMemoryText(memoryStatus, result.message || t("无法读取概览，请核对项目登记与读取权限。"));
      return;
    }

    const hasBody = result.memoryStatus === "available" && typeof result.overview === "string" && !!result.overview;
    showMemoryBody(hasBody ? result.overview : "", hasBody ? result.updatedAt : null);
    const label = hasBody
      ? (result.kind === "first" ? "首次整理 · 根据任务标题归纳" : "已整理 · 包含核实后的内容")
      : memoryViewMessages[result.memoryStatus] || "无法读取概览，请核对项目登记与读取权限。";
    const previous = hasBody && (result.failed || result.backendStatus !== "ready");
    replaceMemoryText(memoryStatus, previous ? [t("当前显示上次有效概览"), t(label)].join(" · ") : t(label));
    showMemoryOverviewDetails(result);
  }

  function attachMemoryOverview(trigger) {
    const row = trigger.closest("tr");
    if (row) {
      const cell = element("td");
      cell.colSpan = statistics.length + 1;
      overviewRow?.remove();
      overviewRow = element("tr", "", "memory-overview-row");
      cell.append(memoryOverview);
      overviewRow.append(cell);
      row.after(overviewRow);
    } else if (trigger.parentElement.id === "dashboard-progress-header") {
      trigger.parentElement.after(memoryOverview);
    } else {
      tasksView.before(memoryOverview);
    }
    trigger.setAttribute("aria-expanded", "true");
  }

  function syncGlobalOverviewButton() {
    const anchor = workbench.hidden ? byId("workspace-actions") : byId("dashboard-progress-header");
    const hidden = !dashboardNav.hidden && activeDashboardTab !== dashboardTabs[0];
    if (overviewTarget?.trigger === globalOverviewButton && (hidden || globalOverviewButton.parentElement !== anchor)) {
      closeMemoryOverview();
    }
    if (globalOverviewButton.parentElement !== anchor) {
      if (workbench.hidden) anchor.prepend(globalOverviewButton);
      else byId("dashboard-progress-heading").after(globalOverviewButton);
    }
    globalOverviewButton.hidden = hidden;
  }

  function sameOverviewProject(first, second) {
    return first && second && projectViewKey(first) === projectViewKey(second) && first.generation === second.generation;
  }

  function restoreWorkbenchOverview(rows, triggerHadFocus) {
    if (!overviewRow) return;
    const index = allProjects.findIndex(project => sameOverviewProject(project, overviewTarget.project));
    if (index === -1) {
      closeMemoryOverview();
      return;
    }
    const trigger = rows[index].querySelector(".project-overview-action");
    overviewTarget.trigger = trigger;
    attachMemoryOverview(trigger);
    if (triggerHadFocus) trigger.focus({preventScroll: true});
  }

  function toggleMemoryOverview(trigger, project, global = false) {
    if (overviewTarget?.trigger === trigger) {
      closeMemoryOverview(true);
      return;
    }
    closeMemoryOverview();
    const unreadable = !global && project?.state !== "ready";
    overviewTarget = {trigger, project, global, unreadable};
    memoryHeading.textContent = t(global ? "全局概览" : "项目概览");
    memoryTarget.textContent = project ? projectLabel(project) : "";
    memoryTarget.hidden = !project;
    memoryStatus.textContent = unreadable
      ? (project ? panelMessage(project) || t("无法读取概览，请核对项目登记与读取权限。") : t("先选择项目，再查看概览。"))
      : t("正在读取概览…");
    attachMemoryOverview(trigger);
    memoryOverview.hidden = false;
    if (!unreadable) {
      void refreshMemoryOverview();
      overviewClock = window.setInterval(() => { void refreshMemoryOverview(); }, memoryPollMs);
    }
  }

  function projectOverviewButton(project) {
    const label = t("项目概览");
    const action = button("", "memory-trigger project-overview-action");
    action.setAttribute("aria-label", label);
    action.title = label;
    action.setAttribute("aria-expanded", "false");
    action.setAttribute("aria-controls", "memory-overview");
    action.append(icon("memory-overview"));
    action.addEventListener("click", () => toggleMemoryOverview(action, project));
    return action;
  }

  function showMemorySettingsBackend(state, message, reason = "") {
    const symbol = {
      ready: "check", running: "progress", disabled: "paused", unavailable: "blocked",
      not_confirmed: "todo", failed: "blocked", loading: "progress",
    }[state] || "blocked";
    memorySettingsBackend.dataset.state = state;
    byId("memory-settings-backend-icon").setAttribute("href", "#icon-" + symbol);
    memorySettingsStatus.textContent = message;
    setMemoryDetail(memorySettingsReason, reason);
  }

  function readMemorySelection() {
    return {backend: memoryAgent.value, model: memoryModel.value || null, reasoning: memoryReasoning.value || null};
  }

  function clearMemoryTest() {
    testVersion++;
    memoryTest.disabled = !memoryOptions || savingMemory;
    setMemoryDetail(memoryTestStatus);
  }

  function fillMemoryOptions(select, options, current, defaultValue) {
    const followDefault = t("跟随默认值");
    const defaultOption = new Option(defaultValue ? followDefault + " (" + defaultValue + ")" : followDefault, "");
    const entries = options.map(value => new Option(value, value));
    if (current && !options.includes(current)) {
      entries.push(new Option(t("{value}（原已保存）").replace("{value}", current), current));
    }
    select.replaceChildren(defaultOption, ...entries);
    select.value = current || "";
  }

  function showReasoningOptions(current) {
    const model = memoryModel.value || memoryOptions.default_model;
    const found = memoryOptions.models.find(entry => entry.id === model);
    fillMemoryOptions(memoryReasoning, found?.reasoning || [], current,
      model === memoryOptions.default_model ? memoryOptions.default_reasoning : null);
  }

  async function loadMemoryOptions(selection) {
    const version = ++optionsVersion;
    const currentSettings = settingsVersion;
    const currentView = viewEpoch;
    memoryOptions = null;
    clearMemoryTest();
    memoryModel.disabled = memoryReasoning.disabled = true;
    fillMemoryOptions(memoryModel, [], selection.model, null);
    fillMemoryOptions(memoryReasoning, [], selection.reasoning, null);
    setMemoryDetail(memoryOptionsStatus, t("正在读取所选 Agent 的本机配置…"));
    const result = await callTool("read_worklog_memory_settings", {backend: selection.backend});
    if (!memorySettings.open || settingsVersion !== currentSettings || viewEpoch !== currentView ||
        version !== optionsVersion || memoryAgent.value !== selection.backend) return;
    if (result.state !== "ready" || !result.options) {
      setMemoryDetail(memoryOptionsStatus, result.message || t("无法读取所选后台的本机配置。"));
      return;
    }
    memoryOptions = result.options;
    const {models, default_model, available, reason, backend_config} = memoryOptions;
    fillMemoryOptions(memoryModel, models.map(entry => entry.id), selection.model, default_model);
    showReasoningOptions(selection.reasoning);
    memoryModel.disabled = memoryReasoning.disabled = savingMemory;
    setMemoryDetail(memoryOptionsStatus, !available && reason ? t(reason) : backend_config);
    clearMemoryTest();
  }

  async function testMemoryFromPanel() {
    if (!dashboard || !memoryOptions || memoryTest.disabled) return;
    const selection = readMemorySelection();
    const version = ++testVersion;
    const currentSettings = settingsVersion;
    const currentView = viewEpoch;
    memoryTest.disabled = true;
    setMemoryDetail(memoryTestStatus, t("正在测试当前选择…"));
    const result = await callTool("test_worklog_memory_backend", {selection}, 345_000);
    if (!memorySettings.open || settingsVersion !== currentSettings || viewEpoch !== currentView ||
        version !== testVersion) return;
    memoryTest.disabled = false;
    const message = result.state === "ready" && result.diagnosis?.status === "passed"
      ? t("合成草稿已通过校验。") : result.message || t("测试失败，请检查所选 Agent 的本机配置。");
    setMemoryDetail(memoryTestStatus, message);
  }

  function showMemorySettings(result) {
    savedMemorySettings = result.state === "ready" ? result.settings : null;
    memoryForm.hidden = memorySave.hidden = !savedMemorySettings;
    memorySettingsRetry.hidden = !!savedMemorySettings;
    memorySettingsError.hidden = !!savedMemorySettings;
    memorySettingsError.textContent = savedMemorySettings ? "" : result.message || t("无法读取记忆设置，请重试。");
    if (!savedMemorySettings) {
      showMemorySettingsBackend("failed", t("记忆设置读取失败。"));
      return;
    }
    const settings = savedMemorySettings;
    memorySwitch.checked = settings.enabled;
    memoryInterval.value = settings.interval_hours;
    memoryConfirm.checked = false;
    memoryConfirmation.hidden = settings.confirmed;
    memoryForm.querySelector(".memory-scope").open = !settings.confirmed;
    showMemorySettingsBackend(settings.status, t(memoryBackendStatus[settings.status] || memoryBackendStatus.unavailable),
      t(settings.reason || ""));
    const nextCheck = settings.automatic_schedule && settings.enabled &&
      ["ready", "running"].includes(settings.status) ? settings.next_check_at : null;
    setMemoryDetail(memoryNextCheck, nextCheck ? t("下次检查") + " · " + formatTime(nextCheck) :
      settings.enabled && settings.confirmed && settings.automatic_schedule === false ? t("自动检查尚未登记。") : "");
    if ("readiness" in result) showMemoryReadiness(memorySettingsReadiness, result.readiness);
  }

  async function loadMemorySettings() {
    const version = ++settingsVersion;
    const currentView = viewEpoch;
    savedMemorySettings = null;
    memoryOptions = null;
    memorySelectionFields.hidden = true;
    clearMemoryTest();
    memoryForm.hidden = memoryNextCheck.hidden = memorySettingsError.hidden = memorySave.hidden = true;
    memorySettingsRetry.hidden = memorySettingsReadiness.hidden = true;
    showMemorySettingsBackend("loading", t("正在读取记忆设置…"));
    if (!memorySettings.open) memorySettings.showModal();
    const result = await callTool("read_worklog_memory_settings", {});
    if (version !== settingsVersion || !memorySettings.open || currentView !== viewEpoch) return;
    showMemorySettings(result);
    if (!dashboard || !savedMemorySettings) return;
    const {backend, model, reasoning, backends} = savedMemorySettings;
    if (!Array.isArray(backends)) return;
    memoryAgent.replaceChildren(...backends.map(({backend: value, available}) => {
      const name = backendNames[value] || value;
      return new Option(available ? name : t("{agent}（未就绪）").replace("{agent}", name), value);
    }));
    memoryAgent.value = backend;
    memoryAgent.disabled = false;
    memorySelectionFields.hidden = false;
    void loadMemoryOptions({backend, model, reasoning});
  }

  function openMemorySettings() {
    if (memorySettings.open || savingMemory) return;
    memorySaveReceipt.textContent = memoryOverviewReceipt.textContent = "";
    void loadMemorySettings();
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
    if (dashboard && !memorySelectionFields.hidden) {
      const selection = readMemorySelection();
      const changedBackend = selection.backend !== savedMemorySettings.backend;
      for (const [key, value] of Object.entries(selection)) {
        if (changedBackend || value !== savedMemorySettings[key]) values[key] = value;
      }
    }
    if (!Object.keys(values).length) {
      memorySettings.close();
      return;
    }
    const currentView = viewEpoch;
    const version = settingsVersion;
    savingMemory = memorySave.disabled = memorySettingsCancel.disabled = true;
    memoryAgent.disabled = memoryModel.disabled = memoryReasoning.disabled = true;
    clearMemoryTest();
    memorySave.textContent = t("正在保存记忆设置…");
    memorySettingsError.hidden = true;
    overviewApplied = ++overviewRequests;
    const result = await callTool("save_worklog_memory_settings", {settings: values});
    savingMemory = memorySave.disabled = memorySettingsCancel.disabled = false;
    memorySave.textContent = t("保存设置");
    if (result.state === "ready" && !result.settings.enabled) {
      overviewApplied = ++overviewRequests;
      showMemoryBody();
      showMemoryOverviewDetails();
      replaceMemoryText(memoryStatus, t("记忆已关闭"));
    }
    if (!memorySettings.open || version !== settingsVersion || currentView !== viewEpoch) return;
    memoryAgent.disabled = false;
    memoryModel.disabled = memoryReasoning.disabled = !memoryOptions;
    clearMemoryTest();
    if (result.state === "ready") {
      showMemorySettings(result);
      memorySettings.close();
      const receipt = overviewTarget ? memoryOverviewReceipt : memorySaveReceipt;
      receipt.textContent = t("记忆设置已保存。");
      if (result.settings.enabled) void refreshMemoryOverview();
      return;
    }
    memorySettingsError.textContent = result.message;
    memorySettingsError.hidden = false;
    void refreshMemoryOverview();
  }

  function bindMemory() {
    if (dashboard) syncGlobalOverviewButton();
    sidebarOverviewButton.hidden = dashboard;
    globalOverviewButton.addEventListener("click", () => toggleMemoryOverview(globalOverviewButton, null, true));
    sidebarOverviewButton.addEventListener("click", () => {
      toggleMemoryOverview(sidebarOverviewButton, projectName.hidden ? null : allProjects[0]);
    });
    byId("open-memory-settings").addEventListener("click", () => { void openMemorySettings(); });
    byId("memory-overview-settings").addEventListener("click", () => { void openMemorySettings(); });
    byId("memory-overview-close").addEventListener("click", () => closeMemoryOverview(true));
    document.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !overviewTarget || event.defaultPrevented ||
          document.querySelector("dialog[open], :popover-open")) return;
      event.preventDefault();
      closeMemoryOverview(true);
    });
    memoryBody.addEventListener("scroll", updateMemoryOverflow, {passive: true});
    new ResizeObserver(updateMemoryOverflow).observe(memoryBody);
    memoryAgent.addEventListener("change", () => {
      if (!savedMemorySettings.confirmed) memoryConfirm.checked = false;
      void loadMemoryOptions({backend: memoryAgent.value, model: null, reasoning: null});
    });
    memoryModel.addEventListener("change", () => {
      showReasoningOptions(null);
      clearMemoryTest();
    });
    memoryReasoning.addEventListener("change", clearMemoryTest);
    memoryTest.addEventListener("click", () => { void testMemoryFromPanel(); });
    memorySettingsRetry.addEventListener("click", () => { void loadMemorySettings(); });
    memorySettingsCancel.addEventListener("click", () => memorySettings.close());
    memorySettings.addEventListener("cancel", event => { if (savingMemory) event.preventDefault(); });
    memorySettings.addEventListener("close", () => {
      if (!memorySettings.open) {
        settingsVersion++;
        memoryOptions = null;
        clearMemoryTest();
      }
    });
    const saveMemory = event => { void saveMemoryFromPanel(event); };
    // Some hosts sandbox the panel without allow-forms.
    memorySave.addEventListener("click", saveMemory);
    memoryForm.addEventListener("submit", saveMemory);
    document.addEventListener("visibilitychange", () => { void refreshMemoryOverview(); });
  }
