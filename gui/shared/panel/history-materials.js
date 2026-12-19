  const historyTemplate = byId("history-template");
  const historyKinds = {
    PROGRESS: ["进展", "progress"],
    HANDOFF: ["交接", "handoff"],
    DECISION: ["决策", "file"],
    GOAL: ["任务定义", "file"],
    BLOCKER: ["阻塞", "blocked"],
    STATUS: ["状态变更", "play"],
  };
  const todoStates = {
    OPEN: ["待处理", "todo"],
    RESOLVED: ["已解决", "done"],
    CANCELLED: ["已取消", "cancelled"],
    DISPOSED: ["已处置", "done"],
    INACTIVE: ["已失效", "paused"],
  };

  function hostAllowsMaterialActions() {
    return !["dsh", "opencode"].includes(localeSource.client)
      || (Array.isArray(localeSource.worklogTools) && localeSource.worklogTools.includes("access_worklog_material"));
  }

  function supportsMaterialActions(project, task) {
    return project.materialActions === true && hostAllowsMaterialActions()
      && (!task.archived || (dashboard && task.status === "DONE"));
  }

  function materialActions(project, task, container) {
    const feedback = element("div", "", "material-feedback");
    const selectedName = element("strong", "", "material-selected");
    const status = element("p", "", "meta material-status");
    status.setAttribute("role", "status");
    const copy = button(t("复制原路径"), "text-button material-copy");
    const path = element("input", "", "material-original-path");
    path.type = "text";
    path.readOnly = true;
    path.setAttribute("aria-label", t("原路径"));
    feedback.append(selectedName, status, copy, path);
    feedback.hidden = true;
    container.prepend(feedback);
    const controls = [copy];
    let pending = false;
    let selected;

    async function run(action) {
      if (pending || !selected) return;
      const { reference, material, origin: { source, recordId, field, start, end } } = selected;
      pending = true;
      feedback.hidden = false;
      selectedName.textContent = material.label;
      copy.setAttribute("aria-label", t("复制原路径") + " · " + material.label);
      path.hidden = true;
      const copying = action === "copy-path";
      if (!copying) copy.hidden = true;
      for (const control of controls) control.setAttribute("aria-disabled", "true");
      status.textContent = t(copying ? "正在复制原路径…" : "正在打开资料…");
      try {
        const result = await callTool("access_worklog_material", {
          ...taskTarget(project, task), dataGeneration: project.generation,
          action, source, recordId, field, start, end,
        }, 35_000);
        const succeeded = result.state === (copying ? "copied" : "opened");
        if (succeeded) status.textContent = t(copying ? "已复制原路径。" : "已发送打开请求。");
        else if (["request_timeout", "missing_result"].includes(result.code)) {
          status.textContent = t("未收到资料操作回执。请核对系统中的操作结果后重试。");
        } else status.textContent = result.message || t(copying ? "无法复制原路径，可以手动选中并复制。" : "系统未能打开这条资料，请重试。");
        copy.hidden = !copying && (succeeded || material.kind === "web");
        if (!succeeded && copying) {
          path.value = material.address;
          path.hidden = false;
          if (document.activeElement === copy) {
            path.focus();
            path.select();
          }
        } else if (!succeeded && document.activeElement === reference) {
          if (copy.hidden) feedback.scrollIntoView({ block: "nearest" });
          else copy.focus();
        }
      } finally {
        for (const control of controls) control.removeAttribute("aria-disabled");
        pending = false;
      }
    }

    copy.addEventListener("click", () => { void run("copy-path"); });
    return (material, origin, className) => {
      const reference = button(material.label, className + " material-open");
      reference.title = material.address;
      controls.push(reference);
      reference.addEventListener("click", () => {
        if (pending) return;
        selected = { reference, material, origin };
        void run("open");
      });
      return reference;
    };
  }

  function renderOriginalText(container, value, refs, field, materialButton, origin) {
    const positions = refs.filter(ref => ref.field === field);
    if (!positions.length) {
      container.textContent = value;
      return;
    }
    const chars = Array.from(value);
    const fragment = document.createDocumentFragment();
    let offset = 0;
    for (const ref of positions) {
      const { start, end } = ref;
      if (!Number.isInteger(start) || !Number.isInteger(end) || start < offset || end <= start || end > chars.length) continue;
      const reference = materialButton ? materialButton(ref, { ...origin, field, start, end }, "material-reference")
        : element("span", ref.label, "material-reference");
      reference.title = ref.address;
      if (!materialButton) reference.tabIndex = -1;
      Object.assign(reference.dataset, { field, start, end });
      fragment.append(chars.slice(offset, start).join(""), reference);
      offset = end;
    }
    fragment.append(chars.slice(offset).join(""));
    container.replaceChildren(fragment);
  }

  function originalLoader(original, project, task, origin, request, emptyMessage, onReady) {
    const status = original.querySelector(".original-state");
    const text = original.querySelector(".original-text");
    const next = original.querySelector(".original-next");
    const retry = original.querySelector(".original-retry");
    let pending;
    let loaded = false;
    async function read() {
      status.hidden = false;
      status.textContent = t("正在读取原文…");
      retry.hidden = true;
      const result = await request();
      if (result?.state !== "ready" || typeof result.body !== "string") {
        status.textContent = result?.message || t("无法读取原文。");
        retry.hidden = false;
        return;
      }
      loaded = true;
      status.hidden = true;
      const refs = Array.isArray(result.materials) ? result.materials : [];
      const materialButton = refs.length && supportsMaterialActions(project, task) ? materialActions(project, task, original) : null;
      renderOriginalText(text, result.body || emptyMessage, refs, "body", materialButton, origin);
      text.hidden = false;
      renderOriginalText(next.querySelector("p"), result.nextStep || "", refs, "nextStep", materialButton, origin);
      next.hidden = !result.nextStep;
      onReady?.();
    }
    function load() {
      if (loaded) onReady?.();
      else if (!pending) pending = read().finally(() => { pending = null; });
    }
    retry.addEventListener("click", () => { void load(); });
    return load;
  }

  function renderTodo(item) {
    const entry = document.createElement("li");
    const content = document.createElement("span");
    const state = document.createElement("span");
    const [label, mark] = todoStates[item.status] || [t("状态未知"), "todo"];
    state.className = "meta todo-status";
    state.textContent = t(label);
    content.append(state, item.summary);
    if (item.outcome) {
      const outcome = document.createElement("span");
      outcome.className = "meta todo-outcome";
      outcome.textContent = item.outcome;
      content.append(outcome);
    }
    entry.append(icon(mark), content);
    return entry;
  }

  const historyKey = (source, id) => source + "/" + id;

  function renderMaterial(project, task, material, history, showSource) {
    const item = element("li", "", "material-item");
    if (material.address !== material.label) item.append(element("span", material.address, "meta material-address"));
    if (material.baseDirectory) {
      item.append(element("span", t("基准目录") + " · " + material.baseDirectory, "meta material-address"));
    }
    const sources = element("div", "", "material-sources");
    const seen = new Set();
    let firstOrigin;
    for (const origin of material.sources) {
      const key = historyKey(origin.source, origin.recordId);
      const target = history.get(key);
      if (!target || seen.has(key)) continue;
      seen.add(key);
      firstOrigin ??= origin;
      const { record } = target;
      const kind = historyKinds[record.kind]?.[0] || record.kind;
      const source = button(t(kind) + " · " + formatTime(record.at), "text-button material-source");
      source.title = t("查看原文 ") + record.summary;
      source.setAttribute("aria-label", source.title);
      source.addEventListener("click", () => showSource(target, origin));
      sources.append(source);
    }
    item.append(sources);
    const label = firstOrigin && supportsMaterialActions(project, task) ? materialActions(project, task, item)(material, firstOrigin, "material-label")
      : element("span", material.label, "material-label");
    label.title = material.address;
    item.prepend(label);
    return item;
  }

  const definitionLabels = {
    objective: "目标",
    background: "背景",
    scope: "工作范围",
    exclusions: "范围限制",
    deliverables: "交付物",
    completion_criteria: "完成条件",
  };

  function definitionValue(value) {
    if (Array.isArray(value)) {
      if (!value.length) return element("span", t("明确无此项"), "meta");
      const list = element("ul", "", "definition-values");
      for (const item of value) list.append(element("li", item));
      return list;
    }
    return element("span", value == null ? t("尚未填写") : value);
  }

  function definitionSource(record) {
    const source = element("p", record.client || t("任务记录"), "meta definition-source");
    if (record.session_id) source.append(element("code", " · " + record.session_id, "source-session"));
    const at = formatTime(record.recorded_at);
    if (at) source.append(" · ", at);
    return source;
  }

  function appendEvidence(container, refs, openReference) {
    if (!refs?.length) return;
    const list = element("ul", "", "definition-evidence");
    for (const ref of refs) {
      const item = element("li");
      if (ref.type === "USER_CONFIRMATION") item.textContent = ref.note;
      else if (ref.type === "FILE") item.textContent = t("文件引用") + " · " + ref.path + (ref.locator ? " · " + ref.locator : "");
      else if (ref.type === "COMMIT") item.textContent = t("提交引用") + " · " + ref.commit_hash;
      else {
        const record = ref.type === "RECORD";
        const origin = { source: record ? "record" : "entry", recordId: record ? ref.target_record_id : ref.target_entry_id };
        const reference = openReference(origin);
        const label = t(record ? "记录引用" : "交接条目") + " · " + (reference?.record.summary || origin.recordId);
        if (reference) {
          const link = button(label);
          link.addEventListener("click", () => openReference(origin, true));
          item.append(link);
        } else item.textContent = label;
      }
      list.append(item);
    }
    container.append(element("h4", t("确认依据")), list);
  }

  function renderTaskDefinition(section, definition, openReference) {
    if (!definition) return;
    const content = section.querySelector(".definition-content");
    section.hidden = false;
    if (definition.state === "invalid") {
      content.append(element("p", t("任务定义或相关决定的数据异常。")));
      if (definition.original) content.append(element("p", definition.original, "definition-original"));
      return;
    }
    if (definition.state === "missing") content.append(element("p", t("尚未填写任务定义"), "empty"));
    if (definition.state === "legacy") {
      content.append(element("p", t("旧格式任务定义"), "meta"),
        element("p", definition.body_md, "definition-original"));
    }
    if (definition.fields) {
      const fields = element("dl", "", "definition-fields");
      for (const [key, label] of Object.entries(definitionLabels)) {
        if (!Object.hasOwn(definition.fields, key)) continue;
        const value = element("dd");
        value.append(definitionValue(definition.fields[key]));
        fields.append(element("dt", t(label)), value);
      }
      if (fields.childElementCount) content.append(fields);
    }
    if (definition.source) {
      content.append(definitionSource(definition.source));
      appendEvidence(content, definition.source.refs, openReference);
    }
    if (definition.decisions?.length) {
      const decisions = element("ul", "", "definition-decisions");
      for (const decision of definition.decisions) {
        const item = element("li");
        const read = button(decision.summary, "text-button definition-decision");
        const origin = {source: "record", recordId: decision.record_id};
        read.addEventListener("click", () => openReference(origin, true));
        read.setAttribute("aria-label", t("查看决定原文") + " · " + decision.summary);
        item.append(read, definitionSource(decision));
        decisions.append(item);
      }
      content.append(element("h4", t("关键决定")), decisions);
    }
  }

  function appendDefinitionChanges(container, changes) {
    const fields = element("dl", "", "definition-changes");
    for (const [key, label] of Object.entries(definitionLabels)) {
      if (!Object.hasOwn(changes || {}, key)) continue;
      const change = changes[key];
      const value = element("dd");
      for (const [title, side] of [["变更前", "before"], ["变更后", "after"]]) {
        const line = element("div");
        line.append(element("span", t(title) + " · ", "meta"), definitionValue(change[side]));
        value.append(line);
      }
      fields.append(element("dt", t(label)), value);
    }
    if (fields.childElementCount) container.append(element("h4", t("字段变化")), fields);
  }

  function renderHistory(project, task, record, onReady, openReference) {
    const entry = historyTemplate.content.firstElementChild.cloneNode(true);
    const details = entry.querySelector("details");
    const [label, mark] = historyKinds[record.kind] || [record.kind, "file"];
    entry.querySelector(".history-icon").append(icon(mark));
    entry.querySelector(".history-caption").textContent = record.source === "change"
      ? record.summary.split(" → ").map(t).join(" → ") : record.summary;
    entry.querySelector(".history-kind").textContent = t(label);
    const time = entry.querySelector("time");
    time.dateTime = record.at;
    time.textContent = formatTime(record.at);
    let source = record.client || (record.source === "change" ? "workLog CLI" : t("任务记录"));
    if (record.projectRecord) source = record.client ? record.client + t(" · 项目关联记录") : t("项目关联记录");
    const sourceNode = entry.querySelector(".history-source");
    sourceNode.textContent = source;
    if (record.sessionId) sourceNode.append(element("code", " · " + record.sessionId, "source-session"));
    entry.querySelector(".history-superseded").hidden = !record.superseded;
    const origin = { source: record.source, recordId: record.id };
    const original = entry.querySelector(".original");
    const load = originalLoader(original, project, task, origin,
      () => typeof record.original === "string" ? Promise.resolve({state: "ready", body: record.original})
        : callTool("read_worklog_history", { ...taskTarget(project, task), ...origin }),
      t("这条历史记录没有原文。"), () => onReady(details));
    const evidence = element("div", "", "definition-history");
    appendDefinitionChanges(evidence, record.changes);
    if (evidence.childElementCount) original.append(evidence);
    details.addEventListener("toggle", () => { if (details.open) void load(); });
    return { entry, details, load, record, addReferences() {
      appendEvidence(evidence, record.refs, openReference);
      if (evidence.childElementCount && !evidence.isConnected) original.append(evidence);
    }};
  }

  function renderItems(container, items, render) {
    const fragment = document.createDocumentFragment();
    for (const item of items) fragment.append(render(item));
    container.replaceChildren(fragment);
  }

  function taskSectionsLoader(row, project, task) {
    const state = row.querySelector(".details-state");
    const retry = row.querySelector(".details-retry");
    const sections = row.querySelector(".task-sections");
    let loading = false;
    let loaded = false;
    async function load() {
      if (loaded || loading) return;
      loading = true;
      state.hidden = false;
      state.textContent = t("正在读取任务详情…");
      retry.hidden = true;
      const result = await callTool("read_worklog_task_sections", taskTarget(project, task));
      loading = false;
      if (!row.isConnected || row.querySelector(".task-detail").hidden || listState.expanded !== taskKey(project, task)) return;
      if (result?.state !== "ready" || !result.todos || !Array.isArray(result.history)) {
        state.textContent = result?.message || t("无法读取任务详情。");
        retry.hidden = false;
        return;
      }
      const reasons = row.querySelector(".blocker-reason");
      const blockers = Array.isArray(result.blockers) ? result.blockers : [];
      reasons.hidden = !blockers.length;
      renderItems(row.querySelector(".blocker-reasons"), blockers, blocker => {
        const item = element("div");
        item.append(element("p", blocker.blockedWork || blocker.summary));
        if (blocker.unblockCondition) {
          item.append(element("p", t("解除条件") + " · " + blocker.unblockCondition, "meta"));
        }
        return item;
      });
      const { open, processed } = result.todos;
      row.querySelector(".todo-count").textContent = t("未完成 ") + open.length + t(" 项");
      row.querySelector(".history-count").textContent = result.history.length + t(" 条");
      row.querySelector(".processed-count").textContent = t("已处理 · ") + processed.length + t(" 项");
      row.querySelector(".todos-empty").hidden = open.length > 0;
      row.querySelector(".history-empty").hidden = result.history.length > 0;
      row.querySelector(".processed-section").hidden = processed.length === 0;
      renderItems(row.querySelector(".open-todos"), open, renderTodo);
      renderItems(row.querySelector(".processed-todos"), processed, renderTodo);
      const history = new Map();
      const historySection = row.querySelector(".history-section");
      let selectedSource;
      function focusSource(details) {
        if (selectedSource?.details !== details) return;
        const { origin } = selectedSource;
        selectedSource = null;
        if (!details.isConnected || row.querySelector(".task-detail").hidden || !historySection.open || !details.open) return;
        const reference = [...details.querySelectorAll(".material-reference")].find(({dataset}) =>
          dataset.field === origin.field && Number(dataset.start) === origin.start && Number(dataset.end) === origin.end);
        historySection.querySelector(".material-reference[data-current]")?.removeAttribute("data-current");
        reference?.setAttribute("data-current", "");
        const destination = reference || details.querySelector("summary");
        destination.focus({ preventScroll: true });
        destination.scrollIntoView({ block: "nearest" });
      }
      function openReference(origin, select = false) {
        const record = history.get(historyKey(origin.source, origin.recordId));
        if (record && select) {
          historySection.open = true;
          record.details.open = true;
          record.details.querySelector("summary").focus();
          record.load();
        }
        return record;
      }
      renderItems(row.querySelector(".history-entries"), result.history, record => {
        const rendered = renderHistory(project, task, record, focusSource, openReference);
        history.set(historyKey(record.source, record.id), rendered);
        return rendered.entry;
      });
      for (const record of history.values()) record.addReferences();
      renderTaskDefinition(row.querySelector(".task-definition"), result.definition, openReference);
      const materials = Array.isArray(result.materials) ? result.materials : [];
      const materialsSection = row.querySelector(".materials-section");
      materialsSection.hidden = !materials.length;
      materialsSection.open = Boolean(materials.length);
      row.querySelector(".materials-count").textContent = materials.length + t(" 项");
      renderItems(row.querySelector(".material-list"), materials, material => renderMaterial(project, task, material, history,
        ({ details, load }, origin) => {
          selectedSource = { details, origin };
          historySection.open = true;
          if (details.open) load();
          else details.open = true;
        }));
      const sessions = result.sessions || [];
      row.querySelector(".sessions-section").hidden = sessions.length === 0;
      row.querySelector(".sessions-count").textContent = sessions.length + t(" 条");
      renderItems(row.querySelector(".session-items"), sessions, (session) => {
        const item = element("li", session.client + " · ");
        item.append(element("code", session.sessionId, "source-session"));
        return item;
      });
      loaded = true;
      state.hidden = true;
      sections.hidden = false;
    }
    retry.addEventListener("click", () => { void load(); });
    return load;
  }
