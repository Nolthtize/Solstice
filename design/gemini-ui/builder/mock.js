/* Contract v0.2 mock. In-memory only; no file access, network or real packaging. */
"use strict";

const mockApi = (() => {
  const clone = value => JSON.parse(JSON.stringify(value));
  const success = data => ({ ok: true, data: clone(data) });
  const failure = (code, message, detail = {}) => ({ ok: false, error: { code, message, detail } });
  const jobs = new Map();
  const identities = new Map();
  const terminal = new Set(["done", "failed", "cancelled"]);
  let sequence = 0;
  let lastOrderTime = 0;
  let fileSequence = 0;
  const settings = {
    defaultModel: { baseUrl: "https://api.deepseek.com/v1", model: "deepseek-chat" },
    defaultRecipient: "演示接收人",
    outputDir: "C:\\OneShot\\orders",
    basesDir: "C:\\OneShot\\bases",
    signKeyStatus: "ready",
    signKeyFingerprint: "abcd 1234 ef56 7890"
  };
  const baseList = [
    { edition: "lite", name: "精简版", version: "0.2.1", path: "C:\\OneShot\\bases\\lite",
      sizeBytes: 83886080, ok: true, capabilities: ["shell", "fs_read", "ask_user", "approval", "audit"] },
    { edition: "standard", name: "标准版", version: "0.2.1-rc.3", path: "C:\\OneShot\\bases\\standard",
      sizeBytes: 367001600, ok: true, capabilities: ["shell", "fs_read", "ask_user", "approval", "audit", "computer_ui"] },
    { edition: "full", name: "全能版", version: "", path: "C:\\OneShot\\bases\\full",
      sizeBytes: 0, ok: false, capabilities: [] }
  ];
  const steps = ["validating", "copying_base", "writing_config", "generating_manifest", "signing", "packing", "verifying"];
  const modelCatalog = [
    { id: "deepseek-chat" },
    { id: "deepseek-reasoner" },
    { id: "qwen3-coder" }
  ];
  const pad = n => String(n).padStart(2, "0");
  const datePart = date => `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}`;
  const timePart = date => `${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}`;
  const clock = date => `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;

  function seedOrders() {
    // Preview jobs remain visible and do not occupy the single-build slot.
    return [
      [1, "standard", "清理系统临时缓存并修复默认浏览器文件关联", "done"],
      [2, "lite", "把「项目资料」压缩包解压到桌面并校验完整性", "done"],
      [3, "standard", "排查网络连接重置与 DNS 解析异常", "building"]
    ].map(([index, edition, goal, status]) => {
      const created = new Date(Date.now() - (4 - index) * 20 * 60 * 1000);
      const orderId = `b_${datePart(created)}_${timePart(created)}`;
      const taskId = `T-${datePart(created)}-${900 + index}`;
      const base = baseList.find(item => item.edition === edition);
      const result = status === "done" ? {
        zipPath: `${settings.outputDir}\\Solstice-${edition}-${taskId}.zip`,
        sha256: (index === 1 ? "0123456789abcdef" : "abcdef0123456789").repeat(4),
        sizeBytes: base.sizeBytes + 2048
      } : null;
      const record = { orderId, taskId, edition, goal, createdAt: created.toISOString(),
        zipPath: result?.zipPath || "", sha256: result?.sha256 || "", sizeBytes: result?.sizeBytes || 0, status };
      jobs.set(orderId, { preview: true, record, status: {
        orderId, state: status === "done" ? "done" : "assembling", stepCode: status === "done" ? "verifying" : "copying_base",
        percent: status === "done" ? 100 : 42,
        logs: [{ ts: clock(created), level: "info", text: "mock: example order" }], result, error: null
      } });
      return record;
    }).reverse();
  }

  // Runs at script startup, before bootstrap(), orders(), or build() can be called.
  const records = seedOrders();

  function normalize(input) {
    const data = clone(input);
    data.edition ??= "standard";
    data.goal = { objective: "", successCriteria: [], deadlineMinutes: 30, ...data.goal };
    data.context = { note: "", attachments: [], ...data.context };
    data.model = { ...settings.defaultModel, apiKey: "", vision: false, ...data.model };
    data.allow = { computerUse: false, irreversible: false, systemWrite: false, ...data.allow };
    data.diagnostics = { enabled: true, recipient: settings.defaultRecipient, ...data.diagnostics };
    return data;
  }

  function validateDraft(input) {
    if (!input || typeof input !== "object" || Array.isArray(input)) {
      return failure("E_SCHEMA", "任务必须是对象");
    }
    const data = normalize(input);
    const issues = [];
    const issue = (field, message, code = "E_SCHEMA", severity = "error") =>
      issues.push({ field, code, message, severity });
    const text = value => typeof value === "string" && value.trim().length > 0;
    if (!text(data.goal.objective)) issue("goal.objective", "目标不能为空", "REQUIRED");
    else if (data.goal.objective.length > 200) issue("goal.objective", "目标不能超过 200 字");
    if (!Array.isArray(data.goal.successCriteria) || !data.goal.successCriteria.length ||
        data.goal.successCriteria.some(value => !text(value) || value.length > 100)) {
      issue("goal.successCriteria", "至少填写一条成功标准，每条不超过 100 字");
    }
    if (Object.hasOwn(data.goal, "maxRounds") &&
        (!Number.isInteger(data.goal.maxRounds) || data.goal.maxRounds < 1 || data.goal.maxRounds > 1000)) {
      issue("goal.maxRounds", "invalid maxRounds");
    }
    for (const [field, min, max] of [["deadlineMinutes", 5, 240]]) {
      if (!Number.isInteger(data.goal[field]) || data.goal[field] < min || data.goal[field] > max) {
        issue(`goal.${field}`, `请输入 ${min}–${max} 之间的整数`);
      }
    }
    if (!text(data.model.baseUrl) || !data.model.baseUrl.startsWith("https://")) {
      issue("model.baseUrl", "API 地址必须以 https:// 开头");
    }
    for (const field of ["apiKey", "model"]) {
      if (!text(data.model[field])) issue(`model.${field}`, "此项不能为空", "REQUIRED");
    }
    for (const [section, fields] of [["allow", ["computerUse", "irreversible", "systemWrite"]],
      ["model", ["vision"]], ["diagnostics", ["enabled"]]]) {
      for (const field of fields) {
        if (typeof data[section][field] !== "boolean") issue(`${section}.${field}`, "请选择布尔值");
      }
    }
    if (data.diagnostics.enabled && !text(data.diagnostics.recipient)) {
      issue("diagnostics.recipient", "开启诊断时请填写接收方式", "REQUIRED");
    }
    if (typeof data.context.note !== "string") issue("context.note", "备注必须为文本");
    const base = baseList.find(item => item.edition === data.edition);
    if (!base) issue("edition", "未知版本");
    else if (!base.ok) issue("edition", "基座缺失或损坏", "E_BASE_MISSING");
    if (base) {
      if (data.allow.irreversible && data.edition !== "full") {
        issue("allow.irreversible", "此版本不支持不可逆操作，请更换版本", "E_CAPABILITY");
      }
      if (data.allow.computerUse && !base.capabilities.includes("computer_ui")) {
        issue("allow.computerUse", "此基座不支持电脑操作", "E_CAPABILITY");
      }
      if (data.allow.systemWrite && data.edition === "lite") {
        issue("allow.systemWrite", "精简版不支持系统写入", "E_CAPABILITY");
      }
    }
    const safeName = value => text(value) && !/[<>:"/\\|?*\x00-\x1f]/.test(value) &&
      !/[. ]$/.test(value) && !/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(value);
    if (data.outputName !== undefined && !safeName(data.outputName)) issue("outputName", "文件名不能包含路径或非法字符");
    if (!Array.isArray(data.context.attachments)) issue("context.attachments", "附件必须为列表");
    else {
      if (data.context.attachments.length > 5) issue("context.attachments", "附件数量超过 5 个", "E_SCHEMA", "warning");
      const names = new Set();
      data.context.attachments.forEach((item, index) => {
        if (!item || !safeName(item.name)) issue(`context.attachments.${index}.name`, "附件名称无效");
        else {
          if (names.has(item.name.toLowerCase())) issue(`context.attachments.${index}.name`, "附件名称重复");
          names.add(item.name.toLowerCase());
        }
        if (!item || !text(item.path)) issue(`context.attachments.${index}.path`, "附件路径不能为空");
      });
    }
    if (typeof data.goal.objective === "string" && /驱动|系统|分区|格式化/.test(data.goal.objective) && !data.allow.irreversible) {
      issue("goal.objective", "目标可能涉及不可逆操作，请确认权限范围", "E_SCHEMA", "warning");
    }
    if (!issues.some(item => item.severity === "error")) {
      const identityInput = clone(data);
      delete identityInput.model.apiKey;
      delete identityInput.outputName;
      const identityKey = JSON.stringify(identityInput);
      if (!identities.has(identityKey)) {
        const now = new Date();
        identities.set(identityKey, { taskId: data.taskId || `T-${datePart(now)}-${String(++sequence).padStart(3, "0")}`,
          createdAt: data.createdAt || now.toISOString() });
      }
      Object.assign(data, identities.get(identityKey));
      data.outputName ??= `Solstice-${data.edition}-${data.taskId}`;
    }
    return success({ issues, normalized: data });
  }

  function snapshot(job) {
    if (job.preview || terminal.has(job.status.state)) return job.status;
    const elapsed = Date.now() - job.start;
    const index = Math.min(6, Math.floor(elapsed / 700));
    const state = elapsed < 150 ? "queued" : index === 0 ? "validating" : index < 4 ? "assembling" : index === 4 ? "signing" : "packing";
    const logs = steps.slice(0, index + 1).map((step, i) => ({ ts: clock(new Date(job.start + i * 700)), level: "info", text: `mock: ${step}` }));
    job.status = { orderId: job.status.orderId, state, stepCode: steps[index],
      percent: Math.min(99, Math.floor(elapsed / 50)), logs, result: null, error: null };
    if (elapsed >= 5000) {
      // Deliberately synthetic: never presented as the digest of an actual file.
      const result = { zipPath: `${job.outputDir}\\${job.outputName}.zip`,
        sha256: "0123456789abcdef".repeat(4), sizeBytes: job.base.sizeBytes + 2048 };
      Object.assign(job.status, { state: "done", percent: 100, result });
      Object.assign(job.record, result, { status: "done" });
    } else job.record.status = state;
    return job.status;
  }

  const methods = {
    bootstrap() {
      for (const job of jobs.values()) snapshot(job);
      return success({ app: { version: "2.1.0" }, bases: baseList, settings, orders: records.slice(0, 20) });
    },
    validate(draft) { return validateDraft(draft); },
    build(draft) {
      if ([...jobs.values()].some(job => !job.preview && !terminal.has(snapshot(job).state))) return failure("E_BUSY", "已有构建正在进行");
      const checked = validateDraft(draft);
      if (!checked.ok) return checked;
      const errors = checked.data.issues.filter(item => item.severity === "error");
      if (errors.length) {
        const code = errors.some(item => item.code === "E_CAPABILITY") ? "E_CAPABILITY" :
          errors.some(item => item.code === "E_BASE_MISSING") ? "E_BASE_MISSING" : "E_SCHEMA";
        return failure(code, "请先修正表单中的错误", { issues: errors });
      }
      const normalized = checked.data.normalized;
      lastOrderTime = Math.max(Date.now(), lastOrderTime + 1000);
      const now = new Date(lastOrderTime);
      const orderId = `b_${datePart(now)}_${timePart(now)}`;
      const record = { orderId, taskId: normalized.taskId, edition: normalized.edition,
        goal: normalized.goal.objective, createdAt: normalized.createdAt, zipPath: "", sha256: "", sizeBytes: 0, status: "queued" };
      const status = { orderId, state: "queued", stepCode: "validating", percent: 0, logs: [], result: null, error: null };
      jobs.set(orderId, { start: Date.now(), status, record, outputDir: settings.outputDir,
        outputName: normalized.outputName, base: baseList.find(item => item.edition === normalized.edition) });
      records.unshift(record);
      return success({ orderId });
    },
    status(orderId) {
      const job = jobs.get(orderId);
      return job ? success(snapshot(job)) : failure("E_SCHEMA", "未知任务", { field: "orderId" });
    },
    cancel(orderId) {
      const job = jobs.get(orderId);
      if (!job) return failure("E_SCHEMA", "未知任务", { field: "orderId" });
      if (terminal.has(snapshot(job).state)) return success({ cancelled: false });
      Object.assign(job.status, { state: "cancelled", result: null,
        error: { code: "E_CANCELLED", message: "构建已取消", detail: {} } });
      job.record.status = "cancelled";
      return success({ cancelled: true });
    },
    orders(limit = 20) {
      for (const job of jobs.values()) snapshot(job);
      return success(records.slice(0, Math.max(0, limit)));
    },
    reveal(path) { return typeof path === "string" && path ? success({ ok: true }) : failure("E_IO", "路径不能为空"); },
    openFolder(path) { return typeof path === "string" && path ? success({ ok: true }) : failure("E_IO", "路径不能为空"); },
    pickFile(kind) {
      if (!["image", "text", "any"].includes(kind)) return failure("E_SCHEMA", "未知文件类型");
      fileSequence += 1;
      return success({ path: `C:\\OneShot\\examples\\attachment-${fileSequence}.${kind === "image" ? "png" : "txt"}` });
    },
    pickFolder() { return success({ path: "C:\\OneShot\\deliveries" }); },
    bases() { return success(baseList); },
    refreshBases() { return success(baseList); },
    async listModels({ baseUrl, apiKey } = {}) {
      await new Promise(resolve => setTimeout(resolve, 420));
      if (typeof baseUrl !== "string" || !/^https:\/\//i.test(baseUrl)) {
        return failure("E_MODEL_URL", "API 地址需要以 https:// 开头");
      }
      if (/fail|invalid|offline/i.test(baseUrl)) {
        return failure("E_MODEL_CONNECT", "无法连接，请检查网络或地址");
      }
      if (apiKey && !/^[a-z0-9\-_]{8,}$/i.test(apiKey)) {
        return failure("E_MODEL_AUTH", "API Key 格式不正确");
      }
      return success({ models: clone(modelCatalog) });
    },
    getSettings() { return success(settings); },
    saveSettings(patch) {
      if (!patch || typeof patch !== "object" || Array.isArray(patch)) return failure("E_SCHEMA", "设置必须是对象");
      for (const field of Object.keys(patch)) {
        if (!["defaultModel", "defaultRecipient", "outputDir", "basesDir", "signKeyStatus", "signKeyFingerprint"].includes(field)) {
          return failure("E_SCHEMA", "未知设置字段", { field });
        }
      }
      if (patch.defaultModel !== undefined && (!patch.defaultModel || typeof patch.defaultModel !== "object" ||
        Object.keys(patch.defaultModel).some(key => !["baseUrl", "model"].includes(key) || typeof patch.defaultModel[key] !== "string"))) {
        return failure("E_SCHEMA", "默认模型配置无效");
      }
      for (const field of ["defaultRecipient", "outputDir", "basesDir"]) {
        if (patch[field] !== undefined && typeof patch[field] !== "string") return failure("E_SCHEMA", "设置字段必须是字符串", { field });
      }
      if (patch.defaultModel) Object.assign(settings.defaultModel, patch.defaultModel);
      for (const field of ["defaultRecipient", "outputDir", "basesDir"]) {
        if (patch[field] !== undefined) settings[field] = patch[field];
      }
      return success(settings);
    }
  };
  // All methods are promise-based and use the same envelope, including mock exceptions.
  return Object.fromEntries(Object.entries(methods).map(([name, method]) => [name, async (...args) => {
    try { return method(...args); }
    catch { return failure("E_INTERNAL", "模拟接口调用失败", { method: name }); }
  }]));
})();
