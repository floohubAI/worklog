  const filterTrigger = byId("hash-trigger");
  const tagPicker = byId("hash-picker");
  const tagSearch = byId("hash-search");
  const tagOptions = byId("hash-options");
  let scopedTags = [];
  const tagWord = /^[#＃]?([\p{L}\p{M}\p{N}_-]+)$/u;

  function tagNames(task) {
    return task.tags || [];
  }

  function matchesTags(task) {
    return listState.tags.size === 0 || tagNames(task).some((name) => listState.tags.has(name));
  }

  function tagChip(name, label = "#" + name) {
    const chip = button("", "hash-chip");
    chip.title = label;
    chip.append(element("span", "#" + name));
    return chip;
  }

  function splitTaggedTitle(input) {
    const value = input.trim();
    const tail = /(?:^|\s+)(?:[#＃][\p{L}\p{M}\p{N}_-]+)(?:\s+[#＃][\p{L}\p{M}\p{N}_-]+)*$/u.exec(value);
    if (!tail) return {title: value, tags: []};
    const tags = tail[0].trim().split(/\s+/u).map((word) => word.slice(1));
    return {title: value.slice(0, tail.index).trimEnd(), tags: [...new Set(tags)]};
  }

  function toggleTagFilter(name) {
    if (listState.tags.has(name)) listState.tags.delete(name);
    else listState.tags.add(name);
    renderFirstPage();
  }

  function filterByTag(name) {
    listState.tags.clear();
    listState.tags.add(name);
    renderFirstPage();
    filterTrigger.focus();
  }

  function renderTagOptions() {
    const query = tagSearch.value.trim().replace(/^[#＃]/u, "").toLowerCase();
    const names = scopedTags.filter((name) => name.toLowerCase().includes(query));
    tagOptions.replaceChildren();
    for (const name of names) {
      const chip = tagChip(name);
      chip.dataset.tagFilter = name;
      chip.setAttribute("aria-pressed", String(listState.tags.has(name)));
      chip.addEventListener("click", () => {
        toggleTagFilter(name);
        tagOptions.querySelector('[data-tag-filter="' + CSS.escape(name) + '"]')?.focus();
      });
      tagOptions.append(chip);
    }
    if (!names.length) tagOptions.append(element("p", query ? t("没有匹配的标签。") : t("当前项目范围还没有标签。"), "empty"));
  }

  function renderTagFilters(available) {
    scopedTags = [...new Set(available.flatMap(tagNames))].sort((a, b) => a.localeCompare(b, "zh-Hans"));
    const selections = byId("hash-selections");
    selections.replaceChildren();
    for (const name of listState.tags) {
      const chip = tagChip(name, t("移除筛选") + " #" + name);
      chip.setAttribute("aria-label", t("移除筛选") + " #" + name);
      chip.setAttribute("aria-pressed", "true");
      chip.append(element("span", "×"));
      chip.addEventListener("click", () => {
        toggleTagFilter(name);
        filterTrigger.focus();
      });
      selections.append(chip);
    }
    byId("hash-clear").hidden = listState.tags.size === 0;
    renderTagOptions();
  }

  function positionTagPicker() {
    const rect = filterTrigger.getBoundingClientRect();
    const measure = tagPicker.getBoundingClientRect();
    tagPicker.style.left = Math.max(8, Math.min(rect.left, innerWidth - measure.width - 8)) + "px";
    const top = rect.bottom + measure.height < innerHeight - 8 ? rect.bottom + 4 : Math.max(8, rect.top - measure.height - 4);
    tagPicker.style.top = top + "px";
  }

  function bindTagFilters() {
    tagPicker.addEventListener("beforetoggle", event => {
      if (event.newState === "open") {
        tagSearch.value = "";
        renderTagOptions();
      }
    });
    tagPicker.addEventListener("toggle", () => {
      const open = tagPicker.matches(":popover-open");
      filterTrigger.setAttribute("aria-expanded", String(open));
      if (open) {
        positionTagPicker();
        tagSearch.focus();
      }
    });
    tagSearch.addEventListener("input", renderTagOptions);
    byId("hash-clear").addEventListener("click", () => {
      listState.tags.clear();
      renderFirstPage();
      filterTrigger.focus();
    });
  }

  function openTagEditor(project, task, trigger) {
    if (isWriting || refreshInProgress) return;
    const wasOpen = menuTrigger === trigger && menu.matches(":popover-open");
    closeStatusMenu();
    if (wasOpen) return;
    const assigned = tagNames(task);
    const canEdit = project.writable && !task.archived;
    menu.classList.remove("priority-menu");
    menu.classList.add("hash-edit-menu");
    menu.setAttribute("aria-label", canEdit ? t("编辑任务标签") : t("任务标签"));
    menu.removeAttribute("role");
    menu.replaceChildren(element("p", task.number + " · " + t("标签"), "hash-editor-title"));
    const current = element("div", "", "hash-options");
    const commit = (command, tags) => {
      closeStatusMenu();
      void mutate(project, task, command, {tags});
    };
    for (const name of assigned) {
      const chip = tagChip(name, t("筛选标签") + " #" + name);
      chip.setAttribute("aria-label", t("筛选标签") + " #" + name);
      chip.addEventListener("click", () => filterByTag(name));
      chip.setAttribute("aria-pressed", String(listState.tags.has(name)));
      const control = element("span", "", "hash-assigned");
      control.append(chip);
      if (canEdit) {
        const remove = button("×", "hash-remove");
        remove.setAttribute("aria-label", t("移除标签") + " #" + name);
        remove.title = t("移除标签") + " #" + name;
        remove.addEventListener("click", () => commit("task-remove-tags", [name]));
        control.append(remove);
      }
      current.append(control);
    }
    if (assigned.length) menu.append(current);
    if (!canEdit) {
      showTaskMenu(trigger, current.querySelector("button"));
      return;
    }
    const tagForm = element("div", "", "hash-editor-form");
    const input = element("input");
    input.type = "text";
    input.placeholder = t("搜索或输入 #标签");
    input.setAttribute("aria-label", input.placeholder);
    const add = button(t("添加"), "action-button");
    const feedback = element("p", "", "error-text");
    feedback.setAttribute("role", "status");
    tagForm.append(input, add);
    function addTags() {
      const words = input.value.trim().split(/\s+/u);
      const parsed = words.map((word) => tagWord.exec(word)?.[1]);
      if (parsed.some((name) => !name)) {
        feedback.textContent = t("用空格分隔标签，支持文字、数字、连字符和下划线。");
        input.focus();
        return;
      }
      const added = [...new Set(parsed)].filter(name => !assigned.includes(name));
      if (!added.length) {
        feedback.textContent = t("这些标签已在任务上。");
        input.focus();
        return;
      }
      commit("task-add-tags", added);
    }
    add.addEventListener("click", addTags);
    const suggested = [...new Set(project.tasks.flatMap(tagNames))]
      .filter((name) => !assigned.includes(name));
    const options = element("div", "", "hash-options hash-suggestions");
    options.setAttribute("role", "group");
    options.setAttribute("aria-label", t("可选标签"));
    function renderSuggestions() {
      const query = input.value.trim().replace(/^[#＃]/u, "").toLowerCase();
      options.replaceChildren();
      for (const name of suggested) {
        if (!name.toLowerCase().includes(query)) continue;
        const label = t("添加标签") + " #" + name;
        const chip = tagChip(name, label);
        chip.setAttribute("aria-label", label);
        chip.addEventListener("click", () => commit("task-add-tags", [name]));
        options.append(chip);
      }
      options.hidden = !options.childElementCount;
    }
    menu.append(tagForm, feedback, options);
    input.addEventListener("input", renderSuggestions);
    input.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "Enter") {
        event.preventDefault();
        addTags();
      } else if (event.key === "ArrowDown" && options.firstElementChild) {
        event.preventDefault();
        options.firstElementChild.focus();
      }
    });
    renderSuggestions();
    showTaskMenu(trigger, input);
  }

  function renderTaskTags(row, project, task) {
    const tags = tagNames(task);
    const editable = project.writable && !task.archived;
    const controls = element("div", "", "hash-task-tags");
    for (const name of tags.slice(0, 2)) {
      const chip = tagChip(name, t("筛选标签") + " #" + name);
      chip.dataset.tag = name;
      chip.setAttribute("aria-pressed", String(listState.tags.has(name)));
      chip.addEventListener("click", () => filterByTag(name));
      controls.append(chip);
    }
    if (tags.length > 2) {
      const more = button("+" + (tags.length - 2), "hash-edit");
      more.setAttribute("aria-label", t("查看全部标签"));
      more.setAttribute("aria-expanded", "false");
      more.addEventListener("click", () => openTagEditor(project, task, more));
      controls.append(more);
    }
    if (editable) {
      const edit = button(tags.length ? "#" : t("＋ 标签"), "hash-edit hash-task-edit");
      edit.title = t("编辑任务标签");
      edit.setAttribute("aria-label", task.number + " " + t("编辑任务标签"));
      edit.setAttribute("aria-expanded", "false");
      edit.setAttribute("aria-controls", "status-menu");
      edit.addEventListener("click", () => openTagEditor(project, task, edit));
      controls.append(edit);
    }
    if (controls.children.length) row.querySelector(".task-heading").append(controls);
  }
