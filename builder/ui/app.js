/* Native UI only. Validation, identities and build decisions belong to api. */
"use strict";

(() => {
  const STEP_LABELS = Object.freeze({
    validating: "校验任务", copying_base: "复制基座", writing_config: "写入配置",
    generating_manifest: "生成清单", signing: "签名", packing: "压缩", verifying: "校验产物"
  });
  const PAGE_LABELS = { orders: "任务列表", new: "新建任务", build: "构建任务", settings: "设置" };
  const STATE_LABELS = { queued: "排队中", building: "构建中", validating: "构建中", assembling: "构建中", signing: "构建中",
    packing: "构建中", done: "已完成", failed: "失败", cancelled: "已取消" };
  const EDITION_LABELS = { lite: "精简版", standard: "标准版", full: "全能版" };
  const KEY_LABELS = { ready: "签名已就绪", missing: "尚未生成密钥", locked: "密钥不可用" };
  const OFFICIAL_ENDPOINTS = Object.freeze([
    { name: "DeepSeek", url: "https://api.deepseek.com/v1" },
    { name: "OpenAI", url: "https://api.openai.com/v1" },
    { name: "Moonshot Kimi", url: "https://api.moonshot.cn/v1" },
    { name: "智谱", url: "https://open.bigmodel.cn/api/paas/v4" },
    { name: "通义千问", url: "https://dashscope.aliyuncs.com/compatible-mode/v1" },
    { name: "豆包，不建议使用", url: "https://ark.cn-beijing.volces.com/api/v3" },
    { name: "混元", url: "https://api.hunyuan.cloud.tencent.com/v1" },
    { name: "千帆", url: "https://qianfan.baidubce.com/v2" }
  ]);
  const TERMINAL = new Set(["done", "failed", "cancelled"]);
  const $ = id => document.getElementById(id);
  const clone = value => JSON.parse(JSON.stringify(value));
  const stepLabel = code => Object.hasOwn(STEP_LABELS, code) ? STEP_LABELS[code] : "处理中";
  const state = { api: null, page: "orders", settings: null, bases: [], orders: [], draft: {},
    attachments: [], orderId: null, statuses: new Map(), drafts: new Map(), poll: null, epoch: 0,
    submitting: false, warningDraft: null, autoOutputName: null, cancelling: false, ready: false,
    settingsEdited: false, modelCatalog: [], modelRequestId: 0 };

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function button(text, action, className = "button") {
    const node = element("button", className, text);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }
  function getPath(source, path) { return path.split(".").reduce((value, part) => value?.[part], source); }
  function setPath(target, path, value) {
    const parts = path.split(".");
    let parent = target;
    for (const part of parts.slice(0, -1)) parent = parent[part] ??= {};
    parent[parts.at(-1)] = value;
  }
  function toast(message, error = null) {
    const item = element("div", `toast${error ? " error" : ""}`);
    const body = element("div", "", message);
    if (error) body.append(element("small", "", error.code || "E_INTERNAL"));
    item.append(body, button("×", () => item.remove(), ""));
    item.lastChild.setAttribute("aria-label", "关闭提示");
    $("toast-region").append(item);
    while ($("toast-region").children.length > 4) $("toast-region").firstChild.remove();
    window.setTimeout(() => item.remove(), error ? 12000 : 5000);
  }
  async function call(method, ...args) {
    try {
      if (!state.api || typeof state.api[method] !== "function") throw new Error("接口尚未就绪");
      const response = await state.api[method](...args);
      if (!response || typeof response.ok !== "boolean") throw new Error("接口返回格式无效");
      if (!response.ok) {
        const error = response.error || { code: "E_INTERNAL", message: "操作失败", detail: {} };
        toast(error.message, error);
        if (Array.isArray(error.detail?.issues)) showIssues(error.detail.issues);
        if (error.code === "E_BASE_MISSING" && Array.isArray(error.detail?.bases)) {
          state.bases = error.detail.bases;
          renderBases();
        }
        return { ok: false, error };
      }
      return response;
    } catch {
      // Never reflect raw bridge exceptions: they could contain draft credentials.
      const error = { code: "E_INTERNAL", message: "请求失败，请检查本地服务后重试", detail: { method } };
      toast(error.message, error);
      return { ok: false, error };
    }
  }
  function sizeLabel(bytes) {
    if (!bytes) return "—";
    return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${(bytes / 1024).toFixed(1)} KB`;
  }
  function dateLabel(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
  }
  function badge(status) {
    return element("span", `badge ${status === "done" ? "done" : status === "failed" ? "failed" : TERMINAL.has(status) ? "" : "active"}`,
      STATE_LABELS[status] || "处理中");
  }
  function modelId(model) {
    return typeof model === "string" ? model : String(model?.id || model?.name || "").trim();
  }
  function setConnectionStatus(status, message) {
    $("model-connection-status").dataset.status = status;
    $("model-connection-text").textContent = message;
    $("test-connection").disabled = status === "checking";
    $("test-connection").textContent = status === "checking" ? "检测中…" : "测试连接";
  }
  function closeModelList() {
    $("model-options").hidden = true;
    $("model-name").setAttribute("aria-expanded", "false");
  }
  function openModelList() {
    if (!state.modelCatalog.length) return;
    closeUrlList();
    $("model-options").hidden = false;
    $("model-name").setAttribute("aria-expanded", "true");
  }
  function renderModelOptions(models) {
    state.modelCatalog = models;
    $("model-options").replaceChildren(...models.map(model => {
      const id = modelId(model);
      const option = button(id, () => {
        $("model-name").value = id;
        state.draft = collectDraft();
        state.warningDraft = null;
        clearIssues();
        closeModelList();
        updateSummary();
        $("model-name").focus();
      }, "model-option");
      option.setAttribute("role", "option");
      option.dataset.model = id;
      return option;
    }));
    if (!models.length) closeModelList();
  }
  function resetModelProbe(message = "输入地址后自动检测") {
    state.modelCatalog = [];
    state.modelRequestId += 1;
    renderModelOptions([]);
    setConnectionStatus("idle", message);
    updateUrlOptionActive();
  }
  function closeUrlList() {
    $("url-options").hidden = true;
    $("base-url").setAttribute("aria-expanded", "false");
  }
  function openUrlList() {
    closeModelList();
    $("url-options").hidden = false;
    $("base-url").setAttribute("aria-expanded", "true");
  }
  function updateUrlOptionActive() {
    const current = $("base-url").value.trim().replace(/\/+$/, "");
    for (const option of $("url-options").querySelectorAll(".url-option")) {
      const active = option.dataset.url === current;
      option.classList.toggle("active", active);
      option.setAttribute("aria-selected", String(active));
    }
  }
  function renderUrlOptions() {
    $("url-options").replaceChildren(...OFFICIAL_ENDPOINTS.map(endpoint => {
      const option = element("button", "model-option url-option");
      option.type = "button";
      option.setAttribute("role", "option");
      option.dataset.url = endpoint.url;
      option.title = `${endpoint.url} (${endpoint.name})`;
      option.append(
        element("span", "url-option-url", endpoint.url),
        element("span", "url-option-vendor", `(${endpoint.name})`)
      );
      option.addEventListener("click", () => {
        $("base-url").value = endpoint.url;
        formChanged();
        closeUrlList();
        updateUrlOptionActive();
        void testModelConnection({ openList: true });
      });
      return option;
    }));
    updateUrlOptionActive();
  }
  async function fetchModelsDirect(baseUrl, apiKey) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(`${baseUrl.replace(/\/+$/, "")}/models`, {
        headers: apiKey ? { Authorization: `Bearer ${apiKey}` } : {},
        signal: controller.signal
      });
      if (!response.ok) {
        return { ok: false, error: { message: response.status === 401 || response.status === 403 ? "API Key 无效" : `服务返回 ${response.status}` } };
      }
      const payload = await response.json();
      return { ok: true, data: { models: Array.isArray(payload?.data) ? payload.data : [] } };
    } catch (error) {
      return { ok: false, error: { message: error?.name === "AbortError" ? "连接超时" : "无法连接到这个地址" } };
    } finally {
      window.clearTimeout(timer);
    }
  }
  async function requestModelList(baseUrl, apiKey) {
    if (state.api && typeof state.api.listModels === "function") {
      try { return await state.api.listModels({ baseUrl, apiKey }); }
      catch { return { ok: false, error: { message: "无法连接到这个地址" } }; }
    }
    return fetchModelsDirect(baseUrl, apiKey);
  }
  async function testModelConnection({ openList = false } = {}) {
    const rawUrl = $("base-url").value.trim();
    if (!rawUrl) {
      resetModelProbe("请先填写 API 地址");
      setConnectionStatus("error", "请先填写 API 地址");
      return false;
    }
    if (!/^https:\/\//i.test(rawUrl)) {
      resetModelProbe();
      setConnectionStatus("error", "地址需要以 https:// 开头");
      return false;
    }
    const requestId = ++state.modelRequestId;
    closeModelList();
    setConnectionStatus("checking", "正在检查地址与模型列表…");
    const result = await requestModelList(rawUrl, $("api-key").value.trim());
    if (requestId !== state.modelRequestId) return false;
    if (!result?.ok) {
      renderModelOptions([]);
      setConnectionStatus("error", result?.error?.message || "连接失败");
      return false;
    }
    const models = (Array.isArray(result.data?.models) ? result.data.models : [])
      .map(model => typeof model === "string" ? { id: model } : model)
      .filter(model => modelId(model));
    if (!models.length) {
      renderModelOptions([]);
      setConnectionStatus("error", "已连接，但没有可用模型");
      return false;
    }
    renderModelOptions(models);
    setConnectionStatus("success", `已连接 · ${models.length} 个模型`);
    if (openList) openModelList();
    return true;
  }

  function stopPolling() {
    window.clearTimeout(state.poll);
    state.poll = null;
    state.epoch += 1;
  }
  async function navigate(page) {
    if (!Object.hasOwn(PAGE_LABELS, page)) page = "orders";
    if (page === "build" && !state.orderId) { toast("请先创建一个构建任务"); return; }
    stopPolling();
    state.page = page;
    document.querySelectorAll(".page").forEach(node => { node.hidden = node.id !== `page-${page}`; });
    document.querySelectorAll("[data-page]").forEach(node => {
      const active = node.dataset.page === page;
      node.classList.toggle("active", active);
      if (active) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current");
    });
    $("page-label").textContent = PAGE_LABELS[page];
    $("main").scrollTo(0, 0);
    const epoch = state.epoch;
    if (page === "orders") {
      await refreshOrders();
      if (epoch !== state.epoch) return;
      const active = state.orders.find(record => !TERMINAL.has(record.status));
      if (active) { state.orderId = active.orderId; $("nav-build").hidden = false; startPolling(); }
    } else if (page === "build") {
      if (state.statuses.has(state.orderId)) renderBuild(state.statuses.get(state.orderId));
      startPolling();
    } else if (page === "settings") {
      const [settings, bases] = await Promise.all([call("getSettings"), call("bases")]);
      if (epoch !== state.epoch) return;
      if (settings.ok) state.settings = settings.data;
      if (bases.ok) state.bases = bases.data;
      renderSettings(); renderBases();
    } else if (page === "new" && USE_MOCK && /^https:\/\//i.test($("base-url").value)) {
      window.setTimeout(() => {
        if (state.page === "new") void testModelConnection();
      }, 250);
    }
  }
  function startPolling() {
    stopPolling();
    const epoch = state.epoch;
    const orderId = state.orderId;
    async function tick() {
      if (epoch !== state.epoch || !["orders", "build"].includes(state.page)) return;
      const response = await call("status", orderId);
      if (epoch !== state.epoch || !response.ok) return;
      const status = response.data;
      state.statuses.set(orderId, status);
      const record = state.orders.find(item => item.orderId === orderId);
      if (record) Object.assign(record, { status: status.state }, status.result || {});
      if (state.page === "build") renderBuild(status); else renderOrders();
      if (TERMINAL.has(status.state)) {
        state.poll = null;
        if (status.state === "failed") toast(status.error?.message || "构建失败", status.error || { code: "E_INTERNAL" });
        if (status.state === "cancelled" && state.cancelling) {
          state.cancelling = false;
          toast("构建已取消，表单内容已保留");
          await navigate("new");
        }
        await refreshOrders();
        return;
      }
      state.poll = window.setTimeout(tick, 300);
    }
    void tick();
  }
  async function refreshOrders() {
    const response = await call("orders", 20);
    if (response.ok) { state.orders = response.data; renderOrders(); }
  }
  function renderOrders() {
    $("order-count").textContent = state.orders.length;
    $("list-count").textContent = state.orders.length;
    const container = $("orders-content");
    container.replaceChildren();
    if (!state.orders.length) {
      const empty = element("div", "empty-state");
      empty.append(element("div", "empty-symbol", "▱"), element("h2", "", "还没有任务"),
        element("p", "", ""),
        button("＋ 新建任务", newOrder, "button primary"));
      container.append(empty);
      return;
    }
    const table = element("table", "orders-table");
    table.setAttribute("aria-label", "任务列表");
    const head = element("thead"), row = element("tr"), body = element("tbody");
    for (const name of ["单号 / 操作", "版本", "任务目标", "创建时间", "大小", "状态"]) row.append(element("th", "", name));
    head.append(row);
    for (const record of state.orders) {
      const tr = element("tr");
      const id = element("td");
      id.append(element("div", "order-id mono", record.orderId));
      const actions = element("div", "row-actions");
      const active = !TERMINAL.has(record.status);
      if (active) actions.append(button("查看进度", () => openBuild(record.orderId), "link-button"));
      else {
        const open = button("打开文件夹", () => openFolder(record.zipPath), "link-button");
        const copy = button("复制哈希", () => copyHash(record.sha256), "link-button");
        open.disabled = !record.zipPath; copy.disabled = !record.sha256;
        const rebuild = button("重新生成", () => rebuildOrder(record.orderId), "link-button");
        rebuild.disabled = !state.drafts.has(record.orderId);
        rebuild.title = rebuild.disabled ? "当前会话中没有该任务的原始草稿，请新建任务" : "将原始草稿填回表单";
        actions.append(open, copy, rebuild);
      }
      id.append(actions);
      const goal = element("td", "", record.goal);
      goal.title = record.goal;
      const statusCell = element("td");
      statusCell.append(badge(record.status));
      if (active) {
        const progress = element("progress"); progress.max = 100;
        progress.value = state.statuses.get(record.orderId)?.percent || 0;
        progress.setAttribute("aria-label", "任务构建进度");
        statusCell.append(progress);
        tr.classList.add("row-clickable");
        tr.addEventListener("click", event => { if (!event.target.closest("button")) openBuild(record.orderId); });
      }
      tr.append(id, element("td", "", EDITION_LABELS[record.edition] || record.edition), goal,
        element("td", "subtle", dateLabel(record.createdAt)), element("td", "", sizeLabel(record.sizeBytes)), statusCell);
      body.append(tr);
    }
    table.append(head, body); container.append(table);
  }
  function openBuild(orderId) {
    state.orderId = orderId; $("nav-build").hidden = false; void navigate("build");
  }
  function newOrder() {
    // Opening an editable form must not wait for a backend scan. Build stays
    // disabled until settings and an available base have actually arrived.
    const settings = state.settings || { defaultModel: { baseUrl: "", model: "" }, defaultRecipient: "" };
    state.draft = { edition: state.bases.find(item => item.edition === "standard" && item.ok)?.edition || state.bases.find(item => item.ok)?.edition || "standard",
      goal: { objective: "", successCriteria: [], deadlineMinutes: 30 },
      context: { note: "", attachments: [] }, model: { ...settings.defaultModel, apiKey: "", vision: true },
      allow: { computerUse: false, irreversible: false, systemWrite: false },
      diagnostics: { enabled: true, recipient: settings.defaultRecipient } };
    fillDraft(state.draft); void navigate("new");
  }
  function rebuildOrder(orderId) {
    const draft = state.drafts.get(orderId);
    if (!draft) { toast("此会话没有该任务的原始表单，请新建任务"); return; }
    fillDraft(draft); void navigate("new");
  }
  function fillDraft(draft) {
    state.draft = clone(draft);
    const generatedName = draft.taskId ? `Solstice-${draft.edition}-${draft.taskId}` : null;
    state.autoOutputName = draft.outputName === generatedName ? generatedName : null;
    state.attachments = clone(draft.context?.attachments || []);
    for (const input of $("draft-form").querySelectorAll("[data-field]")) {
      const path = input.dataset.field;
      if (path.startsWith("context.attachments.")) continue;
      const value = getPath(draft, path);
      if (input.type === "radio") input.checked = value === input.value;
      else if (input.type === "checkbox") input.checked = value === true;
      else input.value = Array.isArray(value) ? value.join("\n") : value ?? "";
    }
    state.warningDraft = null;
    clearIssues(); renderAttachments(); resetModelProbe(); updateSummary();
  }
  function collectDraft() {
    const data = clone(state.draft);
    for (const input of $("draft-form").querySelectorAll("[data-field]")) {
      if (input.type === "radio" && !input.checked) continue;
      let value = input.type === "checkbox" ? input.checked : input.type === "number" ?
        (input.value === "" ? null : Number(input.value)) : input.value;
      if (input.dataset.field === "goal.successCriteria") value = input.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      setPath(data, input.dataset.field, value);
    }
    data.context.attachments = clone(state.attachments);
    if (data.outputName === "") delete data.outputName;
    return data;
  }
  function renderBases() {
    const container = $("edition-cards"); container.replaceChildren();
    for (const base of state.bases) {
      const card = element("div", "edition-card");
      const label = element("label");
      const radio = element("input");
      radio.type = "radio"; radio.name = "edition"; radio.dataset.field = "edition";
      radio.value = base.edition; radio.disabled = !base.ok; radio.checked = state.draft.edition === base.edition;
      label.append(radio, element("strong", "", EDITION_LABELS[base.edition] || base.name),
        element("small", "", base.ok ? sizeLabel(base.sizeBytes) : "暂不可用"));
      card.append(label); container.append(card);
    }
    $("settings-bases").replaceChildren(...state.bases.map(base => {
      const item = element("div", "settings-base");
      const heading = element("div", "label-row");
      heading.append(element("strong", "", EDITION_LABELS[base.edition] || base.name),
        element("span", `badge ${base.ok ? "done" : ""}`, base.ok ? "可用" : "暂不可用"));
      item.title = base.path;
      item.append(heading, element("p", "", base.ok ? `${base.version} · ${sizeLabel(base.sizeBytes)}` : "基座缺失或损坏"));
      return item;
    }));
    updateSummary();
  }
  function updateSummary() {
    const selected = $("draft-form").querySelector('[data-field="edition"]:checked');
    const base = state.bases.find(item => item.edition === (selected?.value || state.draft.edition));
    const output = $("output-name");
    const date = new Date();
    const day = `${date.getFullYear()}${String(date.getMonth() + 1).padStart(2, "0")}${String(date.getDate()).padStart(2, "0")}`;
    const taskId = state.draft.taskId || `T-${day}-…`;
    const defaultName = `Solstice-${base?.edition || state.draft.edition || "standard"}-${taskId}`;
    output.placeholder = defaultName;
    // Refresh backend-generated defaults, while preserving user-entered names.
    if (state.autoOutputName && output.value === state.autoOutputName) {
      output.value = defaultName;
      state.autoOutputName = defaultName;
      state.draft.outputName = defaultName;
    } else state.autoOutputName = null;
    $("objective-count").textContent = `${$("objective").value.length} / 200`;
    $("summary-edition").textContent = base ? EDITION_LABELS[base.edition] || base.name : "尚无可用基座";
    $("summary-version").textContent = base?.ok ? base.version : "暂不可用";
    $("summary-size").textContent = sizeLabel(base?.sizeBytes);
    $("summary-files").textContent = `${state.attachments.length} 个`;
    $("summary-sign").textContent = KEY_LABELS[state.settings?.signKeyStatus] || "未知";
    $("start-build").disabled = state.submitting || !state.ready || !base?.ok;
    $("start-build").textContent = state.submitting ? "正在提交…" : state.warningDraft ? "已知晓提醒，继续生成" : "生成安装包";
  }
  function renderAttachments() {
    $("attachments").replaceChildren(...state.attachments.map((attachment, index) => {
      const row = element("div", "attachment field");
      row.dataset.issueField = `context.attachments.${index}`;
      const name = element("input", "attachment-name");
      name.readOnly = true; name.value = attachment.name;
      name.title = attachment.path; name.dataset.field = `context.attachments.${index}.name`;
      name.setAttribute("aria-label", `附件 ${index + 1} 名称`);
      const path = element("input"); path.type = "hidden"; path.value = attachment.path;
      path.dataset.field = `context.attachments.${index}.path`;
      const message = element("p", "field-message"); message.hidden = true;
      row.append(name, path, button("移除", () => {
        state.attachments.splice(index, 1); formChanged(); renderAttachments(); updateSummary();
      }, "link-button"), message);
      return row;
    }));
  }
  function clearIssues() {
    $("draft-form").querySelectorAll(".has-error,.has-warning").forEach(node => node.classList.remove("has-error", "has-warning"));
    $("draft-form").querySelectorAll(".field-message").forEach(node => { node.hidden = true; node.textContent = ""; });
    $("draft-form").querySelectorAll('[aria-invalid="true"]').forEach(node => node.removeAttribute("aria-invalid"));
    $("issue-summary").hidden = true;
  }
  function showIssues(issues) {
    clearIssues();
    for (const issue of issues) {
      const controls = [...$("draft-form").querySelectorAll("[data-field]")];
      const exact = controls.find(node => node.dataset.field === issue.field);
      let group = exact?.closest(".field");
      if (!group) group = [...$("draft-form").querySelectorAll("[data-issue-field]")]
        .filter(node => issue.field === node.dataset.issueField || issue.field.startsWith(`${node.dataset.issueField}.`))
        .sort((a, b) => b.dataset.issueField.length - a.dataset.issueField.length)[0];
      if (!group) continue;
      const isError = issue.severity === "error";
      group.classList.add(isError ? "has-error" : "has-warning");
      if (isError && exact) exact.setAttribute("aria-invalid", "true");
      const message = group.querySelector(".field-message");
      if (message) { message.hidden = false; message.textContent += `${message.textContent ? "；" : ""}${issue.message}`; }
    }
    if (issues.length) {
      const errors = issues.filter(item => item.severity === "error").length;
      $("issue-summary").hidden = false;
      $("issue-summary").textContent = errors ? `请检查必填信息是否遗漏，错误` :
        `有 ${issues.length} 项提醒，确认无误后请再次点击构建。`;
    }
  }
  function formChanged() {
    state.draft = collectDraft();
    state.warningDraft = null; clearIssues(); updateSummary();
  }
  async function submitDraft(event) {
    event.preventDefault();
    if (state.submitting) return;
    state.submitting = true; updateSummary();
    try {
      const response = await call("validate", collectDraft());
      if (!response.ok) return;
      const { issues, normalized } = response.data;
      const acknowledged = state.warningDraft === JSON.stringify(normalized);
      fillDraft(normalized); showIssues(issues);
      if (issues.some(issue => issue.severity === "error")) {
        const field = $("draft-form").querySelector(".has-error");
        field?.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
      if (issues.some(issue => issue.severity === "warning") && !acknowledged) {
        state.warningDraft = JSON.stringify(normalized); return;
      }
      const submitted = await call("build", normalized);
      if (!submitted.ok) return;
      state.orderId = submitted.data.orderId;
      state.drafts.set(state.orderId, clone(normalized));
      state.cancelling = false;
      state.statuses.delete(state.orderId);
      $("nav-build").hidden = false;
      $("build-result").hidden = true; $("build-logs").replaceChildren();
      $("build-order-id").textContent = state.orderId;
      $("build-progress").value = 0; $("build-percent").textContent = "0%";
      $("build-step").textContent = stepLabel("validating");
      await navigate("build");
    } finally { state.submitting = false; updateSummary(); }
  }
  function renderBuild(status) {
    const done = TERMINAL.has(status.state);
    $("build-order-id").textContent = status.orderId;
    $("build-step").textContent = stepLabel(status.stepCode);
    $("build-state").replaceWith(Object.assign(badge(status.state), { id: "build-state" }));
    $("build-percent").textContent = `${status.percent}%`;
    $("build-progress").value = status.percent;
    const current = Object.keys(STEP_LABELS).indexOf(status.stepCode);
    $("build-steps").replaceChildren(...Object.keys(STEP_LABELS).map((code, index) => {
      const complete = status.state === "done" || index < current;
      const li = element("li", complete ? "complete" : index === current ? "current" : "");
      li.append(element("span", "step-dot", complete ? "✓" : String(index + 1)), element("span", "", stepLabel(code)));
      return li;
    }));
    $("build-logs").replaceChildren(...status.logs.map(log => {
      const row = element("div", "log-row");
      row.append(element("span", "log-time", log.ts), element("span", "log-level", log.level), element("span", "log-text", log.text));
      return row;
    }));
    $("build-logs").scrollTop = $("build-logs").scrollHeight;
    $("cancel-build").hidden = done;
    $("cancel-build").disabled = state.cancelling;
    $("cancel-build").textContent = state.cancelling ? "正在取消…" : "取消构建";
    $("build-hint").textContent = USE_MOCK ? "演示模式：路径与哈希为模拟数据，不会创建文件。" : done ? "任务已结束。" : "任务正在后台运行，您可离开此页。";
    const result = $("build-result"); result.hidden = !done; result.replaceChildren();
    result.classList.toggle("failed", status.state === "failed");
    if (status.state === "done" && status.result) {
      result.append(element("strong", "", "构建完成"), element("p", "mono", status.result.zipPath),
        element("p", "mono", `SHA-256  ${status.result.sha256}`), element("p", "", sizeLabel(status.result.sizeBytes)));
      const actions = element("div", "result-actions");
      actions.append(button("打开文件夹", () => openFolder(status.result.zipPath), "button primary"),
        button("选中文件", async () => { const response = await call("reveal", status.result.zipPath); if (response.ok && USE_MOCK) toast("演示模式：已模拟选中文件"); }),
        button("复制哈希", () => copyHash(status.result.sha256)), button("返回任务列表", () => navigate("orders")));
      result.append(actions);
    } else if (done) {
      result.append(element("strong", "", status.error?.message || STATE_LABELS[status.state]),
        button("返回表单", () => { const draft = state.drafts.get(status.orderId); if (draft) fillDraft(draft); void navigate("new"); }));
    }
  }
  async function cancelBuild() {
    if (state.cancelling || !state.orderId) return;
    state.cancelling = true;
    $("cancel-build").disabled = true; $("cancel-build").textContent = "正在取消…";
    const response = await call("cancel", state.orderId);
    if (!response.ok) {
      state.cancelling = false; $("cancel-build").disabled = false; $("cancel-build").textContent = "取消构建";
    } else if (!response.data.cancelled) { state.cancelling = false; toast("任务已结束"); }
    startPolling();
  }
  function renderSettings() {
    if (!state.settings) return;
    for (const input of $("settings-form").querySelectorAll("[data-setting]")) input.value = getPath(state.settings, input.dataset.setting) ?? "";
    $("key-status").textContent = KEY_LABELS[state.settings.signKeyStatus] || "未知签名状态";
    $("key-fingerprint").textContent = state.settings.signKeyFingerprint || "—";
  }
  async function saveSettings(event) {
    event?.preventDefault();
    const patch = {};
    $("settings-form").querySelectorAll("[data-setting]").forEach(input => setPath(patch, input.dataset.setting, input.value));
    $("save-settings").disabled = true;
    try {
      const response = await call("saveSettings", patch);
      if (response.ok) { state.settings = response.data; renderSettings(); updateSummary(); toast("设置已保存"); }
    } finally { $("save-settings").disabled = false; }
  }
  async function openFolder(path) {
    const folder = path.replace(/[\\/][^\\/]*$/, "");
    const response = await call("openFolder", folder || path);
    if (response.ok && USE_MOCK) toast("演示模式：已模拟打开文件夹");
  }
  async function copyHash(hash) {
    if (!hash) return;
    try { await navigator.clipboard.writeText(hash); toast("SHA-256 已复制"); }
    catch { $("copy-value").value = hash; $("copy-dialog").showModal(); $("copy-value").select(); }
  }
  async function initialize() {
    if (state.api) return;
    state.api = USE_MOCK ? mockApi : window.pywebview?.api;
    if (!state.api) return;
    // Settings are small and immediately useful; do not queue them behind base
    // inspection. A new-order form opened meanwhile keeps all entered values.
    const initialSettings = await call("getSettings");
    if (initialSettings.ok) {
      state.settings = initialSettings.data;
      state.ready = true;
      if (!state.settingsEdited) renderSettings();
      updateSummary();
    }
    const response = await call("bootstrap");
    if (response.ok) {
      state.settings = response.data.settings; state.bases = response.data.bases; state.orders = response.data.orders;
    } else {
      const [settings, bases] = await Promise.all([call("getSettings"), call("bases")]);
      if (settings.ok) state.settings = settings.data;
      if (bases.ok) state.bases = bases.data;
    }
    state.ready = Boolean(state.settings);
    $("environment-label").textContent = USE_MOCK ? "模拟模式" : state.ready ? "本地服务已连接" : "服务不可用";
    renderBases(); renderOrders();
    if (!state.settingsEdited) renderSettings();
    const initialPage = new URLSearchParams(location.search).get("page");
    if (initialPage === "new") newOrder();
    else if (USE_MOCK && initialPage === "build") { state.orderId = state.orders.find(item => item.status === "building")?.orderId; $("nav-build").hidden = false; void navigate("build"); }
    else if (initialPage && Object.hasOwn(PAGE_LABELS, initialPage)) void navigate(initialPage);
    // Initialization only supplies data. Never navigate or refill an in-flight
    // draft when a delayed startup response arrives after the user's click.
  }

  document.querySelectorAll("[data-page]").forEach(node => node.addEventListener("click", () => {
    if (node.dataset.page === "new" && !Object.keys(state.draft).length) newOrder();
    else void navigate(node.dataset.page);
  }));
  document.querySelector(".brand").addEventListener("click", event => { event.preventDefault(); void navigate("orders"); });
  $("new-order").addEventListener("click", newOrder);
  $("refresh-orders").addEventListener("click", () => navigate("orders"));
  $("draft-form").addEventListener("submit", submitDraft);
  $("draft-form").addEventListener("input", formChanged);
  $("draft-form").addEventListener("change", formChanged);
  $("test-connection").addEventListener("click", () => testModelConnection({ openList: true }));
  renderUrlOptions();
  $("base-url").addEventListener("click", () => {
    if ($("url-options").hidden) openUrlList();
    else closeUrlList();
  });
  $("base-url").addEventListener("change", () => {
    if (/^https:\/\//i.test($("base-url").value.trim())) void testModelConnection({ openList: true });
    else resetModelProbe("输入地址后自动检测");
  });
  $("base-url").addEventListener("input", updateUrlOptionActive);
  $("base-url").addEventListener("keydown", event => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      openUrlList();
      $("url-options").querySelector(".url-option")?.focus();
    } else if (event.key === "Escape") closeUrlList();
  });
  $("url-options").addEventListener("keydown", event => {
    const options = [...$("url-options").querySelectorAll(".url-option")];
    const current = options.indexOf(document.activeElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      options[Math.min(options.length - 1, current + 1)]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (current <= 0) $("base-url").focus();
      else options[current - 1].focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeUrlList();
      $("base-url").focus();
    }
  });
  $("api-key").addEventListener("change", () => {
    if (/^https:\/\//i.test($("base-url").value.trim())) void testModelConnection({ openList: true });
  });
  $("model-name").addEventListener("click", openModelList);
  $("model-name").addEventListener("keydown", event => {
    if (event.key === "ArrowDown" && state.modelCatalog.length) {
      event.preventDefault();
      openModelList();
      $("model-options").querySelector(".model-option")?.focus();
    } else if (event.key === "Escape") closeModelList();
  });
  $("model-options").addEventListener("keydown", event => {
    const options = [...$("model-options").querySelectorAll(".model-option")];
    const current = options.indexOf(document.activeElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      options[Math.min(options.length - 1, current + 1)]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (current <= 0) $("model-name").focus();
      else options[current - 1].focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeModelList();
      $("model-name").focus();
    }
  });
  document.addEventListener("click", event => {
    if (!event.target.closest(".model-combobox")) closeModelList();
    if (!event.target.closest(".url-combobox")) closeUrlList();
  });
  $("add-attachment").addEventListener("click", async () => {
    const response = await call("pickFile", "any");
    if (response.ok && response.data.path) {
      const path = response.data.path;
      state.attachments.push({ name: path.split(/[\\/]/).at(-1), path });
      formChanged(); renderAttachments(); updateSummary();
    }
  });
  $("cancel-build").addEventListener("click", cancelBuild);
  $("save-settings").addEventListener("click", saveSettings);
  $("settings-form").addEventListener("input", () => { state.settingsEdited = true; });
  $("settings-form").addEventListener("submit", saveSettings);
  $("change-output").addEventListener("click", async () => {
    const response = await call("pickFolder");
    if (response.ok && response.data.path) $("output-dir").value = response.data.path;
  });
  $("refresh-bases").addEventListener("click", async () => {
    $("refresh-bases").disabled = true;
    try {
      const response = await call("refreshBases");
      if (response.ok) { state.bases = response.data; renderBases(); toast("基座列表已更新"); }
    } finally { $("refresh-bases").disabled = false; }
  });
  $("close-copy").addEventListener("click", () => $("copy-dialog").close());
  window.addEventListener("pagehide", stopPolling);
  window.addEventListener("beforeunload", stopPolling);
  window.addEventListener("pageshow", event => { if (event.persisted) void navigate(state.page); });
  if (USE_MOCK) void initialize();
  else {
    $("environment-label").textContent = "等待本地服务";
    window.addEventListener("pywebviewready", initialize, { once: true });
    if (window.pywebview?.api) void initialize();
  }
})();
