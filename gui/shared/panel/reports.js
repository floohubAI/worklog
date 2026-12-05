  const reportMetrics = [["created", "新增"], ["advanced", "推进"], ["completed", "完成数"], ["records", "会话记录"]];
  const chartColors = ["#4f78c0", "#a66cc3", "#298f80", "#c17b35", "#bd5474", "#74824c", "#597a97", "#907a55"];
  const reportTabs = new Map([[byId("tab-weekly"), "weekly"], [byId("tab-daily"), "daily"]]);
  const reportChoices = {
    weekly: {grouping: "summary", metric: "created"},
    daily: {grouping: "summary", metric: "created"},
  };
  let reportSettings = null;
  function reportTime(value, timezone, short = false) {
    if (!value || !Number.isFinite(Date.parse(value))) return "—";
    const date = new Date(value);
    const options = short ? {month: "numeric", day: "numeric"} : {
      year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
    };
    try {
      return new Intl.DateTimeFormat(panelLanguage, {...options, timeZone: timezone}).format(date);
    } catch {
      return new Intl.DateTimeFormat(panelLanguage, options).format(date);
    }
  }

  function intervalLabel(period) {
    const {start, end, timezone} = period.snapshot || period;
    return reportTime(start, timezone) + " – " + reportTime(end, timezone) + (timezone ? " · " + timezone : "");
  }

  function snapshotProjects(snapshot) {
    return Object.values(snapshot?.projects || {});
  }

  function projectSnapshot(snapshot, projectId) {
    return snapshotProjects(snapshot).find(project => project.id === projectId);
  }

  function metricCount(data, metric) {
    if (!data) return null;
    if (metric === "records") return Number(data.records || 0);
    return Object.values(data[metric] || {}).reduce((sum, count) => sum + Number(count), 0);
  }

  function unavailableProjects(snapshot) {
    return (snapshot?.missingProjects || []).map(project =>
      typeof project === "string" ? allProjects.find(item => item.id === project)?.projectName || project
        : project.name || project.id).filter(Boolean);
  }

  function reportChart(container, periods, series, valueFor, lines = false) {
    const rows = periods.map(({snapshot}) => series.map(item => snapshot ? valueFor(snapshot, item.key) : null));
    const sums = rows.map(row => row.some(value => value !== null) ? row.reduce((sum, value) => sum + (value || 0), 0) : null);
    const maximum = Math.max(4, ...(lines ? rows.flat() : sums).filter(value => value !== null));
    const interval = Math.ceil(maximum / 4);
    const high = interval * 4;
    const chart = element("div", "", "report-chart");
    const scale = element("div", "", "report-chart-scale");
    scale.setAttribute("aria-hidden", "true");
    const plot = element("div", "", "report-chart-plot");
    const grid = element("div", "", "report-chart-grid");
    grid.setAttribute("aria-hidden", "true");
    for (let level = 4; level >= 0; level--) {
      scale.append(element("span", String(level * interval)));
      grid.append(element("span"));
    }
    plot.append(grid);
    const canvas = lines ? element("canvas", "", "report-line-layer") : null;
    if (canvas) {
      canvas.setAttribute("aria-hidden", "true");
      plot.append(canvas);
    }
    for (const [index, period] of periods.entries()) {
      const row = rows[index];
      const column = button("", "report-week");
      const marks = element("span", "", "report-week-stacks");
      marks.setAttribute("aria-hidden", "true");
      if (!lines) {
        for (const [key, value] of row.entries()) {
          if (!value) continue;
          const mark = element("i");
          mark.style.height = (value / high * 100) + "%";
          mark.style.setProperty("--series", series[key].color);
          marks.append(mark);
        }
      }
      // The day key is a calendar date. UTC here prevents the viewer's time zone from shifting the date label.
      const dateLabel = period.date ? reportTime(period.date, "UTC", true)
        : reportTime(period.end, period.timezone || period.snapshot?.timezone, true);
      column.append(marks, element("span", dateLabel, "report-week-label"));
      const absence = t(period.snapshot ? "未统计" : "无快照");
      if (sums[index] === 0) column.append(element("span", "0", "report-zero"));
      if (sums[index] === null) column.append(element("span", absence, "report-missing"));
      const breakdown = series.map((item, key) => item.label + " · " + (row[key] ?? absence));
      const missing = unavailableProjects(period.snapshot);
      const descriptions = period.date ? [period.date, intervalLabel(period)] : [intervalLabel(period)];
      if (sums[index] === null) descriptions.push(absence);
      else descriptions.push(String(sums[index]), ...breakdown);
      if (missing.length) descriptions.push(t("未统计项目") + " · " + missing.join("、"));
      column.setAttribute("aria-label", descriptions.join(". "));
      const tip = element("span", descriptions.join("\n"), "report-week-tip");
      tip.setAttribute("aria-hidden", "true");
      column.append(tip);
      plot.append(column);
    }
    chart.append(scale, plot);
    container.replaceChildren(chart);
    if (canvas) drawReportLines(canvas, rows, series, high);
  }

  function drawReportLines(canvas, rows, series, high) {
    const context = canvas.getContext("2d");
    if (!context || !rows.length) return;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const pixelRatio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * pixelRatio);
    canvas.height = Math.round(height * pixelRatio);
    context.scale(pixelRatio, pixelRatio);
    for (const [key, item] of series.entries()) {
      context.lineWidth = 2;
      context.strokeStyle = context.fillStyle = item.color;
      let previous = null;
      for (const [index, row] of rows.entries()) {
        const value = row[key];
        if (value === null) {
          previous = null;
          continue;
        }
        const x = (index + .5) * width / rows.length;
        const y = 4 + (height - 8) * (1 - value / high);
        if (previous) {
          context.beginPath();
          context.moveTo(...previous);
          context.lineTo(x, y);
          context.stroke();
        }
        context.beginPath();
        context.arc(x, y, 3, 0, Math.PI * 2);
        context.fill();
        previous = [x, y];
      }
    }
  }

  function reportLegend(target, series) {
    target.replaceChildren(...series.map(({label, color}) => {
      const item = element("li");
      const swatch = element("i");
      swatch.setAttribute("aria-hidden", "true");
      swatch.style.setProperty("--series", color);
      item.append(swatch, label);
      return item;
    }));
  }

  function renderReport(kind) {
    const report = dashboardData?.[kind] || {};
    const {grouping, metric} = reportChoices[kind];
    const slots = kind === "weekly" ? report.weeks : report.days;
    const periods = Array.isArray(slots) ? (kind === "weekly" ? slots.slice(-6) : slots) : [];
    const latest = report.latest;
    const project = listState.project ? scopedProjects()[0] : null;
    const reportNode = suffix => byId(kind + "-" + suffix);
    const aggregate = snapshot => {
      if (listState.project) return project?.id ? projectSnapshot(snapshot, project.id) : null;
      if (!snapshotProjects(snapshot).length && snapshot.missingProjects?.length) return null;
      return snapshot.totals;
    };
    const latestCounts = latest && aggregate(latest);
    reportNode("period").textContent = latest ? intervalLabel(latest) : t("无快照");
    reportNode("metrics").replaceChildren(...reportMetrics.map(([key, label]) => {
      const item = element("div");
      item.append(element("dt", t(label)), element("dd", String(metricCount(latestCounts, key) ?? "—")));
      return item;
    }));
    const warning = reportNode("warning");
    warning.hidden = !report.warning;
    warning.textContent = report.warning || "";
    const missing = reportNode("missing");
    const missingProjects = listState.project && project
      ? (latest && !latestCounts ? [projectLabel(project)] : []) : unavailableProjects(latest);
    missing.hidden = !missingProjects.length;
    missing.textContent = t("未统计项目") + " · " + missingProjects.join("、");
    reportNode("grouping").hidden = Boolean(listState.project);

    const comparing = !listState.project && grouping === "projects";
    const projects = new Map();
    if (comparing) {
      for (const {snapshot} of periods) {
        for (const project of snapshotProjects(snapshot)) projects.set(project.id, project.name);
      }
    }
    const projectSeries = [...projects].sort(([a], [b]) => a.localeCompare(b))
      .map(([key, label], index) => ({
        key, label: label || key,
        color: chartColors[index] || "hsl(" + (index * 137.5 % 360) + " 48% 48%)",
      }));
    const taskSeries = comparing ? projectSeries : [...priorityLabels].map(([priority, label], index) =>
      ({key: priority || "unset", label: t(label), color: chartColors[index]}));
    const recordSeries = comparing ? projectSeries : [{key: "records", label: t("会话记录"), color: chartColors[0]}];
    const taskLegend = reportNode("tasks-legend");
    const recordsLegend = reportNode("records-legend");
    const taskChart = reportNode("tasks-chart");
    const recordsChart = reportNode("records-chart");
    if (!periods.length) {
      taskChart.replaceChildren(element("p", t("无快照"), "empty"));
      recordsChart.replaceChildren(element("p", t("无快照"), "empty"));
      taskLegend.replaceChildren();
      recordsLegend.replaceChildren();
      return;
    }
    reportChart(taskChart, periods, taskSeries, (snapshot, key) => {
      if (comparing) return metricCount(projectSnapshot(snapshot, key), metric);
      const data = aggregate(snapshot);
      return data ? Number(data[metric]?.[key] || 0) : null;
    });
    reportChart(recordsChart, periods, recordSeries, (snapshot, key) =>
      metricCount(comparing ? projectSnapshot(snapshot, key) : aggregate(snapshot), "records"), true);
    reportLegend(taskLegend, taskSeries);
    reportLegend(recordsLegend, comparing ? recordSeries : []);
  }

  function hideReportSettings() {
    if (!reportSettings) return;
    const {kind} = reportSettings;
    reportSettings = null;
    byId(kind + "-settings").hidden = true;
    byId(kind + "-report").hidden = false;
    byId("open-" + kind + "-settings").setAttribute("aria-expanded", "false");
  }

  function returnFromReportSettings() {
    if (!reportSettings || reportSettings.saving) return;
    const {kind} = reportSettings;
    hideReportSettings();
    changeDashboardTab(activeDashboardTab);
    byId("open-" + kind + "-settings").focus();
  }

  function reportSettingsFeedback(kind, type, message = "") {
    const feedback = byId(kind + "-settings-" + type);
    feedback.hidden = !message;
    feedback.textContent = message;
  }

  function reportSettingsArgs(kind) {
    const viewId = dashboardData?.reportSettingsViewId;
    return {group: kind + "Snapshot", ...(viewId ? {reportSettingsViewId: viewId} : {})};
  }

  function effectiveReportSettings(result, kind) {
    const settings = result?.settings;
    if (result?.state !== "ready" || result.group !== kind + "Snapshot" || !settings
        || !Number.isInteger(settings.hour) || settings.hour < 0 || settings.hour > 23
        || !Number.isInteger(settings.minute) || settings.minute < 0 || settings.minute > 59
        || typeof settings.timezone !== "string" || !settings.timezone) return null;
    if (kind === "weekly" && (typeof settings.enabled !== "boolean"
        || !Number.isInteger(settings.weekday) || settings.weekday < 1 || settings.weekday > 7)) return null;
    return settings;
  }

  function populateReportSettings(kind, settings) {
    const {hour, minute, timezone} = settings;
    byId(kind + "-update-time").value = [hour, minute].map(value => String(value).padStart(2, "0")).join(":");
    const zones = new Set(["UTC", ...(Intl.supportedValuesOf?.("timeZone") || []), timezone]);
    zones.delete("system");
    const field = byId(kind + "-timezone");
    field.replaceChildren(new Option(t("跟随系统"), "system"),
      ...[...zones].sort().map(zone => new Option(zone, zone)));
    field.value = timezone;
    if (kind === "weekly") {
      byId("weekly-enabled").checked = settings.enabled;
      byId("weekly-weekday").value = String(settings.weekday);
    }
  }

  async function readReportSettings(session) {
    const {kind} = session;
    const form = byId(kind + "-settings-form");
    const retry = byId("retry-" + kind + "-settings");
    const retryFocused = document.activeElement === retry;
    retry.hidden = true;
    reportSettingsFeedback(kind, "error");
    reportSettingsFeedback(kind, "status", t("正在读取报表设置…"));
    const result = await callTool("read_worklog_report_settings", reportSettingsArgs(kind));
    if (reportSettings !== session) return;
    reportSettingsFeedback(kind, "status");
    const settings = effectiveReportSettings(result, kind);
    if (!settings) {
      reportSettingsFeedback(kind, "error", result.message || t("无法读取报表设置，请重试。"));
      retry.hidden = false;
      if (retryFocused) retry.focus();
      return;
    }
    populateReportSettings(kind, settings);
    form.hidden = false;
    if (retryFocused) form.querySelector("input").focus();
  }

  function openReportSettings(kind) {
    reportSettings = {kind, saving: false};
    byId(kind + "-report").hidden = true;
    byId("open-" + kind + "-settings").setAttribute("aria-expanded", "true");
    byId(kind + "-settings-receipt").hidden = true;
    byId(kind + "-settings-form").hidden = true;
    projectPicker.hidden = true;
    byId(kind + "-settings").hidden = false;
    byId(kind + "-settings-heading").focus();
    void readReportSettings(reportSettings);
  }

  async function saveReportSettings(kind, form, submit) {
    const session = reportSettings;
    if (session?.kind !== kind || session.saving || form.hidden || !form.reportValidity()) return;
    const [hour, minute] = byId(kind + "-update-time").value.split(":").map(Number);
    const settings = {hour, minute, timezone: byId(kind + "-timezone").value};
    if (kind === "weekly") {
      settings.enabled = byId("weekly-enabled").checked;
      settings.weekday = Number(byId("weekly-weekday").value);
    }
    const controls = [
      form.querySelector(".report-settings-fields"), submit,
      byId("cancel-" + kind + "-settings"), byId("back-from-" + kind + "-settings"),
    ];
    session.saving = true;
    controls.forEach(control => { control.disabled = true; });
    reportSettingsFeedback(kind, "error");
    reportSettingsFeedback(kind, "status", t("正在保存报表设置…"));
    const result = await callTool("save_worklog_report_settings", {...reportSettingsArgs(kind), settings});
    controls.forEach(control => { control.disabled = false; });
    if (reportSettings !== session) return;
    session.saving = false;
    reportSettingsFeedback(kind, "status");
    if (!effectiveReportSettings(result, kind)) {
      reportSettingsFeedback(kind, "error", result.message || t("无法保存报表设置，请重试。"));
      submit.focus();
      return;
    }
    returnFromReportSettings();
    reportSettingsFeedback(kind, "receipt", t("报表设置已保存。"));
  }

  function bindReports() {
    for (const kind of reportTabs.values()) {
      for (const field of ["grouping", "metric"]) {
        const attribute = "data-" + kind + "-" + field;
        const controls = document.querySelectorAll("[" + attribute + "]");
        for (const control of controls) {
          control.addEventListener("click", () => {
            reportChoices[kind][field] = control.getAttribute(attribute);
            for (const item of controls) item.setAttribute("aria-pressed", String(item === control));
            renderReport(kind);
          });
        }
      }
      byId("open-" + kind + "-settings").addEventListener("click", () => openReportSettings(kind));
      byId("back-from-" + kind + "-settings").addEventListener("click", returnFromReportSettings);
      byId("cancel-" + kind + "-settings").addEventListener("click", returnFromReportSettings);
      byId("retry-" + kind + "-settings").addEventListener("click", () => readReportSettings(reportSettings));
      const form = byId(kind + "-settings-form");
      const submit = byId("save-" + kind + "-settings");
      const save = (event) => {
        // DeepSeek Harness and OpenCode block native form submission in their sandboxed panels.
        event.preventDefault();
        void saveReportSettings(kind, form, submit);
      };
      submit.addEventListener("click", save);
      form.addEventListener("submit", save);
      byId(kind + "-update-time").addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) save(event);
      });
    }
    window.addEventListener("resize", () => {
      const report = reportTabs.get(activeDashboardTab);
      if (report && !reportSettings && !byId("dashboard-" + report).hidden) renderReport(report);
    });
  }
