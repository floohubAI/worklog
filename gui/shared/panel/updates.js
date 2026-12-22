  const workspaceActions = byId("workspace-actions");
  const checkUpdates = byId("check-updates");
  const updatesView = byId("updates-view");
  const backFromUpdates = byId("return-from-updates");
  const runUpdateCheck = byId("run-update-check");
  const updateAuto = byId("update-auto");
  const updateAutoControl = byId("update-auto-control");
  const updateFeedback = byId("update-feedback");
  const prepareUpgradeRequest = byId("prepare-upgrade-request");
  const upgradeRequest = byId("upgrade-request");
  const upgradeRequestText = byId("upgrade-request-text");
  const upgradeRequestFeedback = byId("upgrade-request-feedback");
  const upgradeRequestInstructions = "请按 workLog 的 UPGRADE.md 核对已安装的组件，并读取目标发布包的升级说明。请先向我说明目标版本、版本变化、影响、全量安装范围和需要退出的宿主，再等我明确确认。仅同意部分组件时请停止。项目数据库如需迁移，请逐项目另行说明并取得确认。";
  const updateEmpty = byId("update-empty");
  const updateResults = byId("update-results");
  const updateTemplate = byId("update-template");
  const updateStatuses = {
    update_available: "有可用更新",
    up_to_date: "当前渠道暂无新版",
    locked: "固定版本或 Git 引用",
    manual: "需要手动核对",
    pending: "等待首次检查",
    managed_component: "随产品整体更新",
    failed: "上次检查失败",
    legacy_latest: "已是最新正式版",
    ahead: "高于最新正式版",
  };
  const updateTools = {
    status: "read_worklog_update_status",
    check: "run_worklog_update_check",
    auto: "set_worklog_update_auto",
  };
  const legacyUpdateTool = "check_worklog_update";
  const updateNames = { product: "workLog 产品", codex: "Codex GUI", cli: "CLI／Skill", dsh: "DSH", opencode: "OpenCode" };
  let updateMode = "";
  let updateRevision = 0;
  let updateBusy = false;
  let updateAutoEnabled = null;
  let pendingUpdateAuto = null;
  let updateRows = null;
  let updateMessage = "";
  let updateLookupFailed = false;
  let updateReturn = null;
  let updateMemoryRequest = 0;

  function createUpdateRow(installation) {
    const row = updateTemplate.content.firstElementChild.cloneNode(true);
    row.dataset.updateStatus = installation.status;
    const find = (selector) => row.querySelector(selector);
    find(".update-name").textContent = t(updateNames[installation.component] || installation.component);
    find(".installed-version").textContent = installation.installed_version || t("无法确认版本");
    find(".target-version").textContent = installation.target_version || t("暂无目标");
    find(".update-status").textContent = t(updateStatuses[installation.status] || "无法判断");
    const success = find(".update-success");
    success.textContent = formatTime(installation.last_success_at) || t("尚未成功检查");
    if (installation.last_success_at) success.dateTime = installation.last_success_at;
    success.closest("div").hidden = updateMode === "legacy";
    const previous = find(".update-previous");
    if (installation.status === "failed" && Object.hasOwn(updateStatuses, installation.last_success_status)) {
      previous.querySelector("dd").textContent = t(updateStatuses[installation.last_success_status]);
      previous.hidden = false;
    }
    const error = find(".update-error");
    const reason = installation.message || "";
    const httpStatus = /^查询安装渠道失败（HTTP (\d{3})）。$/.exec(reason);
    error.textContent = panelLanguage === "en" && httpStatus
      ? "Installation channel request failed (HTTP " + httpStatus[1] + ")." : t(reason);
    error.hidden = !reason;
    return row;
  }

  function availableUpdates() {
    return updateLookupFailed ? 0 : updateRows?.filter(row => row.status === "update_available").length ?? 0;
  }

  function renderUpdateStatus() {
    const rows = updateRows || [];
    const ready = availableUpdates();
    const failed = updateLookupFailed || rows.some(row => row.status === "failed");
    const needsReview = rows.some(row => row.status === "manual" || row.status === "locked");
    const pending = rows.some(row => row.status === "pending");
    const latestSuccess = Math.max(0, ...rows.map(row => Date.parse(row.last_success_at) || 0));
    const tone = ready ? "available" : failed ? "failed" : "quiet";
    const label = ready ? "更新" : "检查版本";
    checkUpdates.dataset.tone = tone;
    checkUpdates.querySelector("span").textContent = t(label);
    checkUpdates.querySelector("use").setAttribute("href", ready ? "#icon-version-update" : "#icon-version-check");
    checkUpdates.setAttribute("aria-label", t(failed && !ready ? "检查版本，上次检查失败" : label));
    runUpdateCheck.disabled = updateBusy;
    byId("update-summary").dataset.tone = tone;
    const summarySymbol = {available: "version-update", failed: "blocked", quiet: "version-check"}[tone];
    byId("update-summary-icon").setAttribute("href", "#icon-" + summarySymbol);
    byId("update-summary-label").textContent = ready ? t("{count} 项可更新").replace("{count}", ready)
      : t(failed ? "检查失败" : needsReview ? "部分安装需要核对" : pending ? "等待首次检查"
        : rows.length ? "暂无可更新项" : updateRows ? "未识别到安装" : "尚未成功检查");
    const time = byId("update-summary-time");
    time.hidden = !latestSuccess;
    time.textContent = latestSuccess ? t("上次成功检查 {time}").replace("{time}", formatTime(new Date(latestSuccess).toISOString())) : "";
    updateAuto.checked = (pendingUpdateAuto ?? updateAutoEnabled) === true;
    updateAuto.disabled = updateBusy || updateAutoEnabled === null;
    const feedback = updateMessage || (ready && failed ? "部分组件的最近一次检查失败。" : "");
    updateFeedback.textContent = t(feedback);
    updateFeedback.hidden = !feedback;
    updateEmpty.hidden = updateRows?.length !== 0;
    updateResults.replaceChildren(...rows.map(createUpdateRow));
    prepareUpgradeRequest.hidden = !updateMode;
    prepareUpgradeRequest.classList.toggle("primary-button", ready > 0);
    if (!updateMode) showUpgradeRequest(false);
  }

  function acceptUpdateResult(result) {
    if (typeof result.auto_enabled === "boolean") updateAutoEnabled = result.auto_enabled;
    if (result.state !== "disabled" && Array.isArray(result.installations)) updateRows = result.installations;
  }

  async function checkForUpdates(trigger, revision) {
    updateMessage = "正在检查更新…";
    renderUpdateStatus();
    const legacy = updateMode === "legacy";
    const result = legacy ? await callTool(legacyUpdateTool, {component: "cli"}, 25_000)
      : await callTool(updateTools.check, { trigger }, 125_000);
    // Automatic results may arrive after a user has checked or changed the setting.
    if (revision !== updateRevision) return;
    updateLookupFailed = result.state === "unavailable";
    if (legacy && result.state === "ready") {
      updateRows = [{
        component: "cli", installed_version: result.installed_version, target_version: result.latest_version,
        status: result.error ? "failed" : result.status === "up_to_date" ? "legacy_latest" : result.status,
        message: result.error,
      }];
    } else acceptUpdateResult(result);
    updateBusy = false;
    const failed = result.state !== "disabled" && updateRows?.filter(row => row.status === "failed").length;
    updateMessage = result.state === "unavailable" ? result.message || "检查更新失败，请重试。"
      : failed ? (failed === updateRows.length ? "所有组件的最近一次检查失败。" : "部分组件的最近一次检查失败。")
        : trigger === "manual" ? "已检查更新。" : "";
    renderUpdateStatus();
  }

  async function readUpdateStatus(revision, checkDue = false) {
    // A refresh during a user action may read the cache but must not supersede that action.
    if (revision !== null) {
      updateMessage = "正在读取更新状态…";
      renderUpdateStatus();
    }
    const result = await callTool(updateTools.status, {}, 25000);
    if (revision !== updateRevision) return;
    updateLookupFailed = result.state === "unavailable";
    acceptUpdateResult(result);
    updateBusy = false;
    updateMessage = result.state === "unavailable" ? result.message || "无法读取更新状态，请重试。" : "";
    renderUpdateStatus();
    if (checkDue && result.state === "ready" && updateAutoEnabled
        && updateRows?.some(row => Date.parse(row.next_auto_check_at) <= Date.now())) {
      void checkForUpdates("auto", revision);
    }
  }

  function runManualUpdateCheck() {
    if (!updateMode || updateBusy) return;
    updateBusy = true;
    void checkForUpdates("manual", ++updateRevision);
  }

  function returnFromUpdates() {
    if (!updateReturn) return;
    const { windowY, workspaceY, taskListY } = updateReturn;
    updateReturn = null;
    showUpgradeRequest(false);
    updatesView.hidden = true;
    updateMemoryRequest += 1;
    workspace.hidden = workspaceActions.hidden = false;
    workspace.scrollTop = workspaceY;
    taskListViewport.scrollTop = taskListY;
    window.scrollTo(0, windowY);
    if (!checkUpdates.hidden) checkUpdates.focus({ preventScroll: true });
  }

  async function readUpdateMemoryReadiness() {
    const section = byId("update-memory-readiness");
    section.hidden = true;
    if (updateMode !== "shared") return;
    const request = ++updateMemoryRequest;
    showMemoryReadiness(section, null, t("正在核对登记项目…"));
    const result = await callTool("read_worklog_memory_settings", {});
    if (request !== updateMemoryRequest || updatesView.hidden) return;
    // Earlier bridges do not attach project readiness to the settings response.
    if ("readiness" in result || result.state !== "ready") showMemoryReadiness(section, result.readiness);
    else section.hidden = true;
  }

  function showUpgradeRequest(show) {
    upgradeRequest.hidden = !show;
    prepareUpgradeRequest.setAttribute("aria-expanded", String(show));
    upgradeRequestFeedback.textContent = "";
    if (show) {
      upgradeRequestText.value = t(upgradeRequestInstructions);
      upgradeRequestText.focus();
    }
  }

  function bindUpdates() {
    checkUpdates.addEventListener("click", () => {
      if (!updateMode || updateReturn) return;
      closeMemoryOverview();
      updateReturn = { windowY: window.scrollY, workspaceY: workspace.scrollTop, taskListY: taskListViewport.scrollTop };
      workspace.hidden = workspaceActions.hidden = true;
      updatesView.hidden = false;
      updatesView.scrollTop = 0;
      byId("update-heading").focus({ preventScroll: true });
      void readUpdateMemoryReadiness();
      if (!availableUpdates()) runManualUpdateCheck();
    });
    backFromUpdates.addEventListener("click", returnFromUpdates);
    runUpdateCheck.addEventListener("click", () => {
      runManualUpdateCheck();
      void readUpdateMemoryReadiness();
    });

    prepareUpgradeRequest.addEventListener("click", () => showUpgradeRequest(upgradeRequest.hidden));
    byId("copy-upgrade-request").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(upgradeRequestText.value);
        upgradeRequestFeedback.textContent = t("已复制。");
      } catch {
        upgradeRequestText.focus();
        upgradeRequestText.select();
        upgradeRequestFeedback.textContent = t("已选中提示词，请手动复制。");
      }
    });

    updateAuto.addEventListener("change", async () => {
      if (updateMode !== "shared" || updateBusy) return;
      const enabled = updateAuto.checked;
      const revision = ++updateRevision;
      updateBusy = true;
      pendingUpdateAuto = enabled;
      updateMessage = "正在保存自动检查设置…";
      renderUpdateStatus();
      const result = await callTool(updateTools.auto, { enabled });
      if (revision !== updateRevision) return;
      pendingUpdateAuto = null;
      if (result.state === "ready") {
        acceptUpdateResult(result);
        await readUpdateStatus(revision, true);
      } else {
        acceptUpdateResult(result);
        updateBusy = false;
        updateMessage = result.message || "无法保存自动检查设置，请重试。";
        renderUpdateStatus();
      }
    });
  }
  function configureUpdates() {
    const tools = Array.isArray(localeSource.worklogTools) ? localeSource.worklogTools : [];
    const sharedUpdates = document.documentElement.dataset.updateTools === "true"
      || Object.values(updateTools).every(tool => tools.includes(tool));
    const mode = sharedUpdates ? "shared" : tools.includes(legacyUpdateTool) ? "legacy" : "";
    checkUpdates.hidden = !mode;
    if (!mode) returnFromUpdates();
    updateAutoControl.hidden = mode !== "shared";
    byId("update-settings").hidden = mode !== "shared";
    if (mode !== updateMode) {
      updateMode = mode;
      updateRevision += 1;
      updateBusy = false;
      pendingUpdateAuto = updateAutoEnabled = null;
      updateRows = null;
      updateMessage = "";
      updateLookupFailed = false;
      showUpgradeRequest(false);
      if (mode === "shared") void readUpdateStatus(updateRevision, true);
      else renderUpdateStatus();
    } else if (mode) {
      renderUpdateStatus();
    }
  }

  function refreshUpdates() {
    if (updateMode === "shared") void readUpdateStatus(updateBusy ? null : ++updateRevision);
  }
