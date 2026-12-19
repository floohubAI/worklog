  const actions = {
    start: ["开始", "task-start"],
    pause: ["暂停", "task-pause"],
    resume: ["恢复", "task-resume"],
    complete: ["完成", "task-complete"],
    cancel: ["取消任务", "task-cancel"],
    reopen: ["重新打开", "task-reopen"],
    archive: ["归档", "task-archive"],
    unarchive: ["取消归档", "task-unarchive"],
    setBlocker: ["设为受阻", "blocker-set"],
    resolveBlocker: ["解除阻塞", "blocker-resolve"],
  };
  const allowed = {
    TODO: ["start", "pause", "setBlocker", "complete", "cancel"],
    IN_PROGRESS: ["pause", "setBlocker", "complete", "cancel"],
    PAUSED: ["resume", "setBlocker", "complete", "cancel"],
    DONE: ["reopen", "archive"],
    CANCELLED: ["reopen", "archive"],
  };
  const menu = byId("status-menu");
  const dialog = byId("task-dialog");
  const dialogFields = byId("dialog-fields");
  const form = byId("task-form");
  const submitButton = byId("dialog-submit");
  const closeButton = byId("dialog-close");
  const dialogError = byId("dialog-error");
  let menuTrigger;
  let confirmAction;
  let pendingWrite;
  let isWriting = false;

  function dismissWhenOutside(event) {
    if (menuTrigger && !menu.contains(event.target) && !menuTrigger.contains(event.target)) closeStatusMenu();
  }
  function closeStatusMenu() {
    if (menu.matches(":popover-open")) menu.hidePopover();
    menuTrigger?.setAttribute("aria-expanded", "false");
    menuTrigger = undefined;
    menu.classList.remove("hash-edit-menu");
  }

  function openPriorityMenu(project, task, trigger) {
    if (isWriting || refreshInProgress) return;
    const wasOpen = menuTrigger === trigger && menu.matches(":popover-open");
    closeStatusMenu();
    if (wasOpen) return;
    menu.classList.add("priority-menu");
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", t("选择任务优先级"));
    menu.replaceChildren();
    const current = taskPriority(task);
    for (const [priority, label] of priorityLabels) {
      const option = button("", "");
      option.dataset.priority = priority ?? "unset";
      option.setAttribute("role", "menuitemradio");
      option.setAttribute("aria-label", t(label));
      option.setAttribute("aria-checked", String(current === priority));
      option.tabIndex = -1;
      option.append(priorityMark(priority));
      if (current === priority) option.append(icon("check"));
      option.addEventListener("click", () => {
        closeStatusMenu();
        trigger.focus();
        if (current !== priority) void mutate(project, task, "task-set-priority", {priority});
      });
      menu.append(option);
    }
    showTaskMenu(trigger, menu.querySelector('[aria-checked="true"]'));
  }

  function openStatusMenu(project, task, trigger) {
    if (isWriting || refreshInProgress) return;
    const wasOpen = menuTrigger === trigger && menu.matches(":popover-open");
    closeStatusMenu();
    if (wasOpen) return;
    const choices = task.archived ? ["reopen", "unarchive"] : [...(allowed[task.lifecycle] || [])];
    if (task.status === "BLOCKED" || (task.lifecycle === "PAUSED" && task.blocked)) {
      choices.splice(choices.indexOf("complete"), 0, "resolveBlocker");
    }
    if (!choices.length) return;
    menu.classList.remove("priority-menu");
    menu.removeAttribute("role");
    menu.removeAttribute("aria-label");
    menu.replaceChildren();
    for (const action of choices) {
      const item = button(t(actions[action][0]), "");
      item.dataset.action = action;
      item.addEventListener("click", () => {
        closeStatusMenu();
        trigger.focus();
        if (action === "complete") void openCompletion(project, task);
        else if (action === "setBlocker" || action === "resolveBlocker") void openBlocker(project, task, action);
        else if (action === "cancel" || action === "reopen") openReason(project, task, action);
        else void mutate(project, task, actions[action][1], {});
      });
      menu.append(item);
    }
    showTaskMenu(trigger, menu.querySelector("button"));
  }

  function showTaskMenu(trigger, initial) {
    menuTrigger = trigger;
    trigger.setAttribute("aria-expanded", "true");
    const anchor = trigger.getBoundingClientRect();
    menu.showPopover();
    const margin = 6;
    const x = Math.min(anchor.left, window.innerWidth - menu.offsetWidth - margin);
    const y = anchor.bottom + menu.offsetHeight + margin > window.innerHeight
      ? Math.max(margin, anchor.top - menu.offsetHeight - 3) : anchor.bottom + 3;
    menu.style.left = Math.max(margin, x) + "px";
    menu.style.top = y + "px";
    initial?.focus();
  }

  function resetDialog(title, submission, target = "") {
    confirmAction = undefined;
    pendingWrite = undefined;
    dialogFields.replaceChildren();
    dialogError.textContent = "";
    byId("dialog-heading").textContent = title;
    byId("dialog-target").textContent = target;
    submitButton.textContent = submission;
    submitButton.disabled = false;
    closeButton.disabled = false;
    dialog.showModal();
  }

  function labeled(label, control) {
    const field = element("label", label);
    field.append(control);
    return field;
  }

  function addDialog() {
    if (isWriting || refreshInProgress) return;
    const writable = allProjects.filter((project) => project.writable);
    if (!writable.length) return;
    resetDialog(t("添加任务"), t("添加"));
    const select = element("select");
    const selected = dashboard
      ? writable.find((project) => projectViewKey(project) === listState.project)
      : writable[0];
    if (!selected) {
      projectOptions(select, writable, t("请选择项目"), "");
      dialogFields.append(labeled(t("所属项目"), select));
    }
    const title = element("input");
    title.type = "text";
    title.placeholder = t("例如：整理报价单 #售前 #客户A");
    dialogFields.append(labeled(t("任务标题"), title));
    (selected ? title : select).focus();
    confirmAction = () => {
      const project = selected || writable.find((item) => projectViewKey(item) === select.value);
      if (!project) return invalid(t("请选择所属项目。"), select);
      const parsed = splitTaggedTitle(title.value);
      if (!parsed.title) return invalid(t("请填写任务标题。"), title);
      const fields = parsed.tags.length ? parsed : {title: parsed.title};
      return mutate(project, null, "task-create", fields);
    };
  }

  function taskLabel(project, task) {
    return projectLabel(project) + " · " + task.number + " " + task.title;
  }

  function openReason(project, task, action) {
    const [label, command] = actions[action];
    resetDialog(t(label), action === "cancel" ? t("确认取消任务") : t("确认重新打开"), taskLabel(project, task));
    const input = element("textarea");
    input.rows = 3;
    dialogFields.append(labeled(t("原因"), input));
    input.focus();
    confirmAction = () => {
      const reason = input.value.trim();
      if (!reason) return invalid(t("请填写原因。"), input);
      return mutate(project, task, command, {reason});
    };
  }

  async function openBlocker(project, task, action) {
    const [label, command] = actions[action];
    const resolving = action === "resolveBlocker";
    resetDialog(t(label), resolving ? t("确认解除") : t("确认设置"), taskLabel(project, task));
    submitButton.disabled = true;
    const loading = element("p", t("正在核对任务和生效阻塞…"), "meta");
    dialogFields.append(loading);
    closeButton.focus();
    const result = await callTool("read_worklog_blocker_options", {
      ...taskTarget(project, task), expectedRevision: task.revision,
    });
    if (!dialog.open || !loading.isConnected) return;
    loading.remove();
    if (result.state !== "ready") {
      dialogError.textContent = result.message;
      const reload = button(t("刷新任务"));
      reload.addEventListener("click", async () => {
        dialog.close();
        await refreshProject();
        focusAfterWrite(project, task.id);
      });
      dialogFields.append(reload);
      return;
    }
    const guards = {expected_context_position: result.contextPosition};
    const primary = element(resolving ? "select" : "textarea");
    const explanation = element("textarea");
    explanation.rows = 3;
    if (resolving) {
      if (!result.blockers.length) {
        dialogError.textContent = t("任务已没有生效阻塞。请刷新列表。");
        return;
      }
      for (const blocker of result.blockers) {
        const caption = [blocker.summary, metadata(blocker)].filter(Boolean).join(" · ");
        primary.add(new Option(caption, blocker.id));
      }
      const affected = element("p", "", "meta");
      const condition = element("p", "", "meta");
      const showCondition = () => {
        const selected = result.blockers.find((item) => item.id === primary.value);
        affected.textContent = selected && selected.blockedWork !== selected.summary ? t("受阻事项：") + selected.blockedWork : "";
        affected.hidden = !affected.textContent;
        condition.textContent = selected ? t("解除条件：") + selected.unblockCondition : "";
      };
      primary.addEventListener("change", showCondition);
      showCondition();
      dialogFields.append(labeled(t("要解除的阻塞"), primary), affected, condition, labeled(t("解除说明"), explanation));
    } else {
      primary.rows = 3;
      dialogFields.append(labeled(t("受阻事项及原因"), primary), labeled(t("解除条件"), explanation));
    }
    submitButton.disabled = false;
    primary.focus();
    confirmAction = () => {
      const work = primary.value.trim();
      const reason = explanation.value.trim();
      if (!work) return invalid(resolving ? t("请选择要解除的阻塞。") : t("请填写受阻事项及原因。"), primary);
      if (!reason) return invalid(resolving ? t("请填写解除说明。") : t("请填写解除条件。"), explanation);
      const fields = resolving ? {blocker_id: work, outcome_md: reason} : {blocked_work: work, unblock_condition: reason};
      return mutate(project, task, command, {...guards, ...fields});
    };
  }

  async function openCompletion(project, task) {
    resetDialog(t("完成任务"), t("确认完成"), taskLabel(project, task));
    submitButton.disabled = true;
    const loading = element("p", t("正在读取完成依据和待办…"), "meta");
    dialogFields.append(loading);
    closeButton.focus();
    const result = await callTool("read_worklog_completion_options", {
      ...taskTarget(project, task), expectedRevision: task.revision,
    });
    if (!dialog.open || !loading.isConnected) return;
    if (result.state !== "ready") {
      if (result.retryable) {
        const retry = button(t("重试读取完成依据"));
        retry.addEventListener("click", () => {
          dialog.close();
          void openCompletion(project, task);
        });
        loading.replaceChildren(retry);
        dialogError.textContent = result.message;
        retry.focus();
      } else {
        dialog.close();
        await refreshProject(result.message);
        focusAfterWrite(project, task.id);
      }
      return;
    }
    loading.remove();
    const scope = element("textarea");
    scope.rows = 2;
    scope.value = result.completedScope;
    const evidence = element("select");
    if (!result.evidence.length) evidence.add(new Option(t("暂无符合规则的已保存进展或交接"), ""));
    for (const [index, record] of result.evidence.entries()) {
      const caption = [t(record.label), record.summary, metadata(record)].filter(Boolean).join(" · ");
      evidence.add(new Option(caption, String(index)));
    }
    dialogFields.append(labeled(t("完成范围"), scope), labeled(t("完成依据"), evidence));
    const inputs = new Map();
    if (result.todos.length) {
      const todos = element("fieldset", "", "modal-todos");
      todos.append(element("legend", t("开放待办及处置")));
      for (const todo of result.todos) {
        const input = element("textarea");
        input.rows = 2;
        todos.append(labeled(todo.summary, input));
        inputs.set(todo.id, input);
      }
      if (inputs.size > 1) {
        const fill = button(t("将首条说明填入其他空项"));
        fill.addEventListener("click", () => {
          const [first, ...rest] = inputs.values();
          const description = first.value.trim();
          if (description) for (const field of rest) {
            if (!field.value.trim()) field.value = description;
          }
        });
        todos.append(fill);
      }
      dialogFields.append(todos);
    }
    if (result.blockers.length) {
      dialogError.textContent = t("未解除的任务级阻塞：") + result.blockers.map((item) => item.summary).join(t("、"));
    } else if (!result.evidence.length) {
      dialogError.textContent = t("请先保存至少一条符合完成规则的进展或交接。");
    } else {
      submitButton.disabled = false;
    }
    scope.focus();
    confirmAction = () => {
      const completedScope = scope.value.trim();
      if (!completedScope) return invalid(t("请填写完成范围。"), scope);
      const record = evidence.value !== "" && result.evidence[Number(evidence.value)];
      if (!record) return invalid(t("请选择有效的完成依据。"), evidence);
      const dispositions = {};
      for (const [id, input] of inputs) {
        const text = input.value.trim();
        if (!text) return invalid(t("请填写每条开放待办的处置说明。"), input);
        dispositions[id] = text;
      }
      return mutate(project, task, "task-complete", {
        completed_scope: completedScope, evidence: [record.ref], todo_dispositions: dispositions,
      });
    };
  }

  function invalid(message, control) {
    dialogError.textContent = message;
    control.focus();
  }

  function operationId() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
  }

  function mutate(project, task, command, fields) {
    const viewId = currentTaskViewId();
    const request = {
      operation_id: operationId(),
      ...(viewId ? {} : {project_id: project.id, data_generation: project.generation}),
      ...fields,
    };
    if (task) {
      request.task_id = task.id;
      request.expected_revision = task.revision;
    }
    return sendWrite({project, task, command, request, viewId, epoch: viewEpoch});
  }

  function focusAfterWrite(project, id, command) {
    const row = tasks.querySelector('.task[data-key="' + CSS.escape(project.id + "/" + id) + '"]');
    const tagEdit = command === "task-add-tags" || command === "task-remove-tags";
    const selector = tagEdit ? ".hash-task-edit" : command === "task-set-priority" ? ".task-priority" : ".task-status";
    const control = row?.querySelector(selector);
    if (control && !control.disabled && control.offsetParent) control.focus();
    else if (tasksView.hidden) refresh.focus();
    else if (tagEdit) filterTrigger.focus();
    else focusFilter(command === "task-set-priority" ? priorityFilters : filters);
  }

  async function sendWrite(write) {
    if (isWriting || refreshInProgress || write.epoch !== viewEpoch || panelClosed) return;
    isWriting = true;
    refresh.disabled = true;
    const {project, task, command, request, viewId, lookup} = write;
    if (dialog.open) {
      submitButton.disabled = true;
      closeButton.disabled = true;
      dialogError.textContent = "";
    } else {
      refreshStatus.textContent = t("正在保存任务…");
    }
    const args = {...projectTarget(project), command, request};
    if (viewId) args.taskViewId = viewId;
    if (lookup) {
      args.mode = "lookup";
      if (currentTaskViewId() !== viewId) {
        args.originalTaskViewId = viewId;
        args.taskViewId = currentTaskViewId();
      }
    }
    const result = await callTool("mutate_worklog_task", args, 15000);
    if (write.epoch !== viewEpoch || panelClosed) return;
    isWriting = false;
    refresh.disabled = false;
    if (result.state !== "ready" && result.retryable) {
      const uncertainCreate = viewId && command === "task-create" &&
        (lookup || result.code !== "database_busy");
      const nextAttempt = uncertainCreate ? {...write, lookup: true} : write;
      if (dialog.open) {
        pendingWrite = nextAttempt;
        dialogError.textContent = result.message;
        for (const control of dialogFields.querySelectorAll("input, textarea, select, button")) control.disabled = true;
        submitButton.disabled = false;
        submitButton.textContent = uncertainCreate ? t("查证原结果") : t("重试原请求");
        closeButton.disabled = false;
        submitButton.focus();
      } else {
        refreshStatus.textContent = result.message + " ";
        const retry = button(t("重试原请求"));
        retry.addEventListener("click", () => { void sendWrite(nextAttempt); });
        refreshStatus.append(retry);
        retry.focus();
      }
      return;
    }
    pendingWrite = undefined;
    if (dialog.open) dialog.close();
    const newTask = result.task;
    if (result.state === "ready" && command === "task-create" && newTask) {
      if (!matchesTags(newTask)) listState.tags.clear();
      if (!matchesPriority(newTask)) listState.priority = "all";
      if (!["all", "active", "TODO"].includes(listState.status)) listState.status = dashboard ? "active" : "TODO";
      if (listState.project) listState.project = projectViewKey(project);
      closedProjects.delete(projectViewKey(project));
    }
    const feedback = result.state === "ready"
      ? command === "task-create" && newTask ? t("已添加 ") + newTask.number + t("。")
        : ["task-add-tags", "task-remove-tags"].includes(command) ? t("已保存任务标签。")
        : command === "task-set-priority" ? t("已保存任务优先级。")
        : command === "blocker-set" ? t("已设置阻塞。")
        : command === "blocker-resolve" ? t("已解除所选阻塞。") : t("已保存任务状态。")
      : result.message || t("任务写入失败。");
    const updatedTask = newTask || task;
    const targetTask = result.state === "ready" && updatedTask ? taskKey(project, updatedTask) : null;
    await refreshProject(feedback, targetTask);
    focusAfterWrite(project, updatedTask?.id, command);
  }

  function submitDialog() {
    if (isWriting || submitButton.disabled) return;
    if (pendingWrite) void sendWrite(pendingWrite);
    else void confirmAction?.();
  }
  function bindTaskActions() {
    document.addEventListener("pointerdown", dismissWhenOutside);
    document.addEventListener("focusin", dismissWhenOutside);
    window.addEventListener("resize", closeStatusMenu);
    menu.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        const trigger = menuTrigger;
        closeStatusMenu();
        trigger?.focus();
        event.preventDefault();
        return;
      }
      if (menu.classList.contains("hash-edit-menu")) return;
      if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const choices = [...menu.querySelectorAll("button")];
      const current = choices.indexOf(document.activeElement);
      const step = event.key === "ArrowUp" ? -1 : 1;
      const index = event.key === "Home" ? 0 : event.key === "End" ? choices.length - 1
        : (current + step + choices.length) % choices.length;
      choices[index]?.focus();
    });

    addTask.addEventListener("click", addDialog);
    closeButton.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", (event) => {
      if (isWriting) event.preventDefault();
    });
    dialog.addEventListener("close", () => {
      if (dialog.open) return;
      confirmAction = undefined;
      if (!pendingWrite) return;
      pendingWrite = undefined;
      void refreshProject();
    });
    submitButton.addEventListener("click", submitDialog);
    form.addEventListener("submit", (event) => event.preventDefault());
    form.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing && event.target === dialogFields.querySelector("input")) {
        event.preventDefault();
        submitDialog();
      }
    });
  }
