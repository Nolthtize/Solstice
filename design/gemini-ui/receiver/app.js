/* Receiver only. Task content is data; only the host can start an executor. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const copy = window.OneShotReceiverCopy;
  const extra = window.OneShotReceiverExtra.values;
  const text = (key, values = {}) => String(copy[key] ?? extra[key] ?? key).replace(/\{([a-z]+)\}/g, (match, name) => String(values[name] ?? match));
  const terminal = new Set(["done", "failed", "cancelled"]);
  const previewMode = new URLSearchParams(location.search).get("preview");
  const isPreview = new Set(["consent", "idle", "question", "running", "paused", "done", "failed", "cancelled", "report-error"]).has(previewMode);
  const host = window.chrome?.webview;
  const requests = new Map();
  let nextId = 0;
  const state = {
    metadata: null, authorized: false, starting: false, stopping: false, result: null,
    snapshot: { state: "idle", rounds: 0, elapsedSeconds: 0, pendingQuestion: null },
    questionId: null, submitted: false, sendingAnswer: false, mouseHintShown: false,
    closeAfterStop: false, closeWhenDone: false, logCount: 0, noticeTimer: null,
    sequence: 0, connectionLost: false
  };

  function setText(id, value) { $(id).textContent = value == null ? "" : String(value); }
  function setGoalTitle(value) {
    setText("consent-title", value); $("consent-title").title = value;
    $("consent-title").classList.remove("long-title");
    $("consent-title").classList.toggle("long-title", $("consent-title").scrollHeight > 30);
  }
  function clock(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  }
  function failure(error) {
    return [error?.code, error?.message].filter(item => typeof item === "string" && item.length).join(" · ") || text("consent.err_connect");
  }
  function showNotice(message) {
    clearTimeout(state.noticeTimer);
    setText("notice", message); $("notice").hidden = false;
    state.noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 8000);
  }

  function call(method, params = {}) {
    if (isPreview) return previewCall(method, params);
    if (!host) return Promise.reject({ code: "E_CONNECTION", message: text("consent.err_connect") });
    const id = String(++nextId);
    return new Promise((resolve, reject) => {
      // Save dialogs are controlled by a person and have no artificial timeout.
      const timer = ["start", "chooseReport", "close", "shutdown"].includes(method) ? null : setTimeout(() => {
        requests.delete(id); reject({ code: "E_CONNECTION", message: text("consent.err_connect") });
      }, 120000);
      requests.set(id, { resolve, reject, timer });
      try { host.postMessage({ id, method, params }); }
      catch (_) {
        clearTimeout(timer); requests.delete(id);
        reject({ code: "E_CONNECTION", message: text("consent.err_connect") });
      }
    });
  }

  function receive(message) {
    if (!message || typeof message !== "object") return;
    if (message.id != null) {
      const request = requests.get(String(message.id));
      if (!request) return;
      clearTimeout(request.timer); requests.delete(String(message.id));
      if (message.ok) request.resolve(message.data);
      else request.reject(message.error || { code: "E_CONNECTION", message: text("consent.err_connect") });
      return;
    }
    if (message.event === "status") updateStatus(message.data);
    else if (message.event === "session") sessionEvent(message.data);
    else if (message.event === "complete") complete(message.data);
    else if (message.event === "emergency") emergency();
    else if (message.event === "closeRequested") requestClose();
    else if (message.event === "disconnected" || message.event === "error") disconnected(message.data);
  }

  function appendLog(message, timestamp) {
    if (typeof message !== "string" || !message.trim()) return;
    $("empty-log").hidden = true;
    const row = document.createElement("div"); row.className = "row";
    const time = document.createElement("span"); time.className = "t";
    const date = new Date(timestamp || Date.now());
    time.textContent = Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString("zh-CN", { hour12: false });
    const content = document.createElement("span"); content.className = "s"; content.textContent = message;
    row.append(time, content);
    const nearBottom = $("logs").scrollHeight - $("logs").scrollTop - $("logs").clientHeight < 50;
    $("logs").append(row); state.logCount += 1;
    if (state.logCount > 500) { $("logs").querySelector(".row")?.remove(); state.logCount -= 1; }
    if (nearBottom) $("logs").scrollTop = $("logs").scrollHeight;
  }

  function sessionEvent(event) {
    if (!event || typeof event !== "object") return;
    if (Number.isInteger(event.seq) && event.seq <= state.sequence) return;
    if (Number.isInteger(event.seq)) state.sequence = event.seq;
    const data = event.data || {};
    if (event.kind === "state") {
      if (data.state === "running" && !state.mouseHintShown) {
        appendLog(text("main.hint.mouse"), event.time); state.mouseHintShown = true;
      }
      updateStatus({ ...state.snapshot, state: data.state });
      return;
    }
    if (event.kind === "question") {
      updateStatus({ ...state.snapshot, state: "waiting_user", pendingQuestion: data });
      appendLog(data.text, event.time);
    } else if (event.kind === "answer") {
      // Answers can contain passwords. Never echo their text to the UI log.
      appendLog(text("ask.pending"), event.time);
      state.submitted = true;
    } else if (event.kind === "thought") appendLog(data.text, event.time);
    else if (event.kind === "tool") {
      // Tool output may include a private answer or file contents. Display its
      // action name/status; the report owns complete, redacted evidence.
      appendLog([data.name || data.tool || data.toolName, data.status].filter(item => typeof item === "string").join(" · "), event.time);
    } else if (event.kind === "done") appendLog(data.summary, event.time);
    else if (event.kind === "pause" || event.kind === "resumed") {
      updateStatus({ ...state.snapshot, paused: Boolean(data.paused), pauseRequested: Boolean(data.pauseRequested) });
    }
  }

  function updateStatus(snapshot) {
    if (!snapshot || typeof snapshot !== "object" || state.result) return;
    state.snapshot = { ...state.snapshot, ...snapshot };
    renderStatus();
  }

  function renderStatus() {
    const s = state.snapshot;
    document.body.dataset.state = s.state;
    document.body.dataset.paused = String(Boolean(s.paused));
    const active = state.authorized && !terminal.has(s.state) && s.state !== "idle" && s.state !== "finishing";
    let status = text("idle.status");
    if (state.stopping) status = text("ui.stopping");
    else if (s.state === "finishing") status = text("ui.finishing");
    else if (s.paused) status = text("main.status.paused");
    else if (s.pauseRequested) status = text("ui.pause_requested");
    else if (s.state === "waiting_user") status = text("main.status.waiting");
    else if (s.state === "running") status = text("main.status.running");
    else if (s.state === "preparing") status = text("ui.preparing");
    else if (s.state === "done") status = text("main.status.done");
    else if (s.state === "failed") status = text("ui.failed");
    else if (s.state === "cancelled") status = text("ui.cancelled");
    setText("status", status);
    const max = Number(s.maxRounds ?? state.metadata?.maxRounds) || "—";
    setText("rounds", text("main.meta.rounds", { n: Number(s.rounds) || 0 }));
    setText("elapsed", text("main.meta.elapsed", { time: clock(s.elapsedSeconds) }));
    setText("pause", s.paused || s.pauseRequested ? text("ui.resume") : text("main.btn.pause"));
    $("pause").disabled = !active || state.stopping || !["running", "waiting_user"].includes(s.state);
    $("stop").disabled = !active || state.stopping;
    $("goal").disabled = !state.metadata;
    setText("shots", text("main.link.shots", { n: 0 }));
    $("shots").title = text("ui.shots_unavailable");
    $("shots").hidden = true;
    // Round limits are budgets, not a completion percentage or an ETA.
    $("track").classList.toggle("indeterminate", active && !s.paused && s.state !== "waiting_user");
    $("track").title = text("ui.progress_limit");
    $("track").removeAttribute("aria-valuenow");
    $("track").setAttribute("aria-valuetext", $("rounds").textContent);
    $("fill").style.width = "";
    if (!isPreview) $("eta").hidden = true;
    if (!state.result) {
      setText("current-title", s.state === "idle" ? text("idle.title") : s.state === "finishing" ? text("ui.finishing") : text("progress.title"));
      $("idle-note").hidden = s.state !== "idle";
      renderQuestion(s.state === "waiting_user" ? s.pendingQuestion : null);
    }
  }

  function renderQuestion(question) {
    const valid = question && typeof question.id === "string" && typeof question.text === "string";
    $("question").hidden = !valid || Boolean(state.result);
    if (!valid) {
      state.questionId = null; state.submitted = false; state.sendingAnswer = false;
      $("answer").disabled = true; $("submit-answer").disabled = true; $("answer").value = "";
      return;
    }
    if (state.questionId !== question.id) {
      state.questionId = question.id; state.submitted = false; state.sendingAnswer = false;
      $("answer").value = "";
      $("answer-hint").classList.remove("error"); setText("answer-hint", text("ask.hint"));
      setText("question-text", question.text);
      $("answer").placeholder = question.placeholder || text("ask.placeholder");
      if (state.authorized && $("stop-dialog").hidden && $("goal-dialog").hidden) $("answer").focus();
    }
    $("answer").disabled = !state.authorized || state.submitted || state.sendingAnswer || state.stopping;
    $("submit-answer").disabled = $("answer").disabled;
  }

  function consentError(error) {
    $("accept").disabled = true; $("consent-warning").hidden = true;
    setText("consent-error", failure(error)); $("consent-error").hidden = false;
  }

  async function loadPreview() {
    try {
      const metadata = await call("preview");
      if (!metadata || typeof metadata.objective !== "string" || !metadata.objective.trim()) throw { code: "E_PACK_INVALID", message: text("consent.err_connect") };
      state.metadata = metadata;
      document.body.dataset.engine = metadata.engine || "";
      const permissions = metadata.permissions || {};
      if (permissions.systemWrite)
        $("warn-line2").textContent = "本次任务允许下载并运行经验证的安装程序，并调整完成目标所需的设置。";
      else if (permissions.computerUse)
        $("warn-line2").textContent = "本次任务允许操作本次任务打开的窗口；不会下载或安装其它软件。";
      if (metadata.engine === "fake") { setText("preview-label", text("ui.fake_engine")); $("preview-label").hidden = false; }
      setGoalTitle(metadata.objective);
      setText("task-id", "Task #" + String(metadata.taskId || "").replace(/^T-/, ""));
      $("accept").disabled = false; $("accept").focus();
      renderStatus();
    } catch (error) { consentError(error); }
  }

  async function accept() {
    if (!state.metadata || state.starting || state.authorized) return;
    state.starting = true; $("accept").disabled = true; $("reject").disabled = true;
    try {
      const result = await call("start");
      if (result?.cancelled) return;
      state.authorized = true;
      $("surface").inert = false; $("surface").classList.remove("consent-background");
      $("consent").classList.add("leaving");
      setTimeout(() => { $("consent").hidden = true; }, 200);
      renderStatus();
      if (state.result) renderOutcome();
      else {
        if (result && typeof result.state === "string") updateStatus(result);
        call("status").then(updateStatus).catch(error => showNotice(failure(error)));
      }
    } catch (error) {
      $("consent-warning").hidden = true;
      setText("consent-error", failure(error)); $("consent-error").hidden = false;
    } finally {
      state.starting = false; $("accept").disabled = !state.metadata || state.authorized; $("reject").disabled = false;
    }
  }

  async function submitAnswer(event) {
    event.preventDefault();
    if (!state.questionId || state.sendingAnswer || state.submitted || state.stopping) return;
    const answer = $("answer").value;
    if (!answer.trim()) { setText("answer-hint", text("ask.err_no_answer")); $("answer-hint").classList.add("error"); $("answer").focus(); return; }
    const questionId = state.questionId;
    state.sendingAnswer = true; renderQuestion(state.snapshot.pendingQuestion);
    try {
      await call("answer", { questionId, text: answer });
      if (state.questionId === questionId) {
        state.submitted = true; $("answer").value = "";
        $("answer-hint").classList.remove("error"); setText("answer-hint", text("ask.pending"));
      }
    } catch (error) {
      if (state.questionId === questionId) {
        setText("answer-hint", failure(error)); $("answer-hint").classList.add("error"); $("answer-hint").title = failure(error);
      }
    } finally { state.sendingAnswer = false; renderQuestion(state.snapshot.pendingQuestion); }
  }

  async function togglePause() {
    $("pause").disabled = true;
    try {
      const result = await call(state.snapshot.paused || state.snapshot.pauseRequested ? "resume" : "pause");
      if (result && typeof result === "object") updateStatus(result);
    } catch (error) { showNotice(failure(error)); }
    finally { renderStatus(); }
  }

  function dialogVisibility(id, visible) {
    $(id).hidden = !visible;
    $("surface").inert = visible || !state.authorized;
    if (visible) $(id).querySelector("button:last-of-type")?.focus();
    else if (state.questionId && !state.submitted) $("answer").focus();
  }
  function showStop(closeAfter = false) {
    if (state.stopping || state.result) return;
    state.closeAfterStop = closeAfter;
    dialogVisibility("goal-dialog", false); dialogVisibility("stop-dialog", true);
    $("continue").focus();
  }
  function continueTask() { state.closeAfterStop = false; dialogVisibility("stop-dialog", false); }

  async function stopNow(closeAfter = false) {
    if (!state.authorized) { await close("reject"); return; }
    if (state.result) { if (closeAfter) await close("finished"); return; }
    if (state.stopping) { state.closeWhenDone ||= closeAfter; return; }
    state.closeWhenDone ||= closeAfter; state.stopping = true;
    dialogVisibility("stop-dialog", false); renderStatus();
    try { await call("cancel"); }
    catch (error) { state.stopping = false; showNotice(failure(error)); renderStatus(); }
  }

  async function emergency() {
    if (!$("goal-dialog").hidden) dialogVisibility("goal-dialog", false);
    if (!$("stop-dialog").hidden) dialogVisibility("stop-dialog", false);
    await stopNow(false);
  }
  async function close(reason) {
    try { await call("close", { reason }); }
    catch (error) { showNotice(failure(error)); }
  }
  function requestClose() {
    if (state.connectionLost) { close("disconnected"); return; }
    if (!state.authorized && !state.starting) { close("reject"); return; }
    if (state.starting) return;
    if (state.result) { close("finished"); return; }
    if (state.snapshot.state === "finishing" || state.stopping) { state.closeWhenDone = true; return; }
    showStop(true);
  }

  function complete(result) {
    if (!result || !terminal.has(result.state) || state.result) return;
    state.result = result; state.stopping = false;
    state.snapshot = { ...state.snapshot, ...result, pendingQuestion: null, complete: true, paused: false, pauseRequested: false };
    if (result.startedAt && result.finishedAt) state.snapshot.elapsedSeconds = Math.max(0, (Date.parse(result.finishedAt) - Date.parse(result.startedAt)) / 1000);
    $("answer").value = "";
    dialogVisibility("stop-dialog", false); dialogVisibility("goal-dialog", false);
    renderStatus(); renderOutcome();
    if (state.closeWhenDone) close("finished");
  }

  function renderOutcome() {
    const result = state.result;
    if (!result) return;
    $("question").hidden = true; $("idle-note").hidden = true; $("outcome").hidden = false;
    $("logs-title").hidden = true; $("logs").hidden = true;
    $("track").classList.remove("indeterminate"); $("track").classList.toggle("complete", result.state === "done");
    $("track").setAttribute("aria-valuetext", text(result.state === "done" ? "main.status.done" : result.state === "cancelled" ? "ui.cancelled" : "ui.failed"));
    setText("current-title", text(result.state === "done" ? "done.title" : result.state === "cancelled" ? "ui.cancelled" : "ui.failed"));
    setText("outcome-title", text(result.state === "done" ? "done.title" : result.state === "cancelled" ? "ui.cancelled" : "ui.failed"));
    const hasReport = Boolean(result.reportPath && !result.reportError);
    const step = String(result.rounds ?? state.snapshot.rounds ?? 0);
    let body;
    if (result.state === "done") body = text("done.summary", { what: typeof result.summary === "string" && result.summary ? result.summary : state.metadata?.objective || "" });
    else if (result.state === "cancelled") body = hasReport ? text("stop.done") : text("ui.cancelled");
    else if (result.reason === "TIMEOUT" && hasReport) body = text("err.timeout", { step });
    else if (result.reason === "MAX_ROUNDS" && hasReport) body = text("err.max_rounds", { step });
    else body = text("ui.failed_step", { step });
    setText("outcome-body", body);
    setText("outcome-detail", result.state === "failed" ? failure(result.error || { code: result.reason }) : "");
    $("report-card").hidden = !hasReport;
    setText("report-label", text("done.file_label")); setText("report-hint", text("done.file_hint")); setText("report-path", result.reportPath || "");
    $("report-error").hidden = !result.reportError;
    if (result.reportError) {
      const path = result.reportError.diagnosticsPath || result.reportError.path || result.reportPath || "";
      setText("report-error", (result.state === "done" ? text("err.report_failed") : text("ui.report_failed")) + "\n" + text("err.report_failed_note") + (path ? "\n" + path : ""));
    }
    setText("finish", text(result.state === "done" ? "done.finish" : "done.quiet"));
    setText("outcome-note", hasReport ? text("done.note") : "");
  }

  function disconnected(data) {
    if (state.result || state.connectionLost) return;
    state.connectionLost = true;
    if (!state.authorized) consentError(data?.error || data);
    else { showNotice(text("ui.connection_lost")); state.stopping = true; renderStatus(); }
  }

  function showGoal() {
    if (!state.metadata) return;
    setText("goal-objective", state.metadata.objective);
    $("goal-criteria").replaceChildren();
    for (const criterion of state.metadata.successCriteria || []) {
      const item = document.createElement("li"); item.textContent = String(criterion); $("goal-criteria").append(item);
    }
    dialogVisibility("goal-dialog", true); $("close-goal").focus();
  }

  function focusTrap(event) {
    const dialog = !$("stop-dialog").hidden ? $("stop-dialog") : !$("goal-dialog").hidden ? $("goal-dialog") : !$("consent").hidden ? $("consent") : null;
    if (!dialog || event.key !== "Tab") return;
    const elements = Array.from(dialog.querySelectorAll("button:not(:disabled),input:not(:disabled)"));
    if (!elements.length) { event.preventDefault(); return; }
    const first = elements[0], last = elements[elements.length - 1];
    if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
  }

  function initializeCopy() {
    document.title = text("main.window_title");
    const bindings = { "consent-eyebrow": "consent.eyebrow", "consent-title": "ui.loading", "warn-heading": "consent.warning.heading", "warn-line1": "consent.warning.line1", "warn-line2": "consent.warning.line2", accept: "consent.accept", reject: "consent.reject", stop: "main.btn.stop", goal: "main.link.goal", "ask-eyebrow": "ask.eyebrow", "answer-hint": "ask.hint", "submit-answer": "ask.submit", footer: "main.footer.input_hint", "idle-note": "idle.note", "empty-log": "idle.logs", "logs-title": "ui.logs", "stop-title": "stop.confirm_title", "stop-body": "stop.confirm_body", "confirm-stop": "stop.confirm_yes", continue: "stop.confirm_no", "goal-title": "consent.goal_label", "close-goal": "ui.close", "open-report": "done.open", "preview-label": "ui.preview" };
    for (const [id, key] of Object.entries(bindings)) setText(id, text(key));
    $("stop").title = text("main.btn.stop") + "（Ctrl+Alt+Q）";
    $("answer").placeholder = text("ask.placeholder");
    for (const [id, key] of [["minimize", "ui.minimize"], ["maximize", "ui.maximize"], ["close", "ui.close"]]) $(id).setAttribute("aria-label", text(key));
    $("track").setAttribute("aria-label", text("ui.progress_limit"));
  }

  function setupPreview() {
    document.body.dataset.preview = previewMode;
    $("preview-label").hidden = false;
    state.metadata = { taskId: "T-20261029-001", objective: "把「项目资料」压缩包解压到桌面", successCriteria: ["项目资料已解压到桌面"], maxRounds: 20, deadlineMinutes: 45, engine: "fake", edition: "lite" };
    setGoalTitle(state.metadata.objective); setText("task-id", "Task #20261029-001");
    $("accept").disabled = false;
    if (!["consent", "idle"].includes(previewMode)) {
      state.authorized = true; $("consent").hidden = true; $("surface").inert = false; $("surface").classList.remove("consent-background");
    } else if (previewMode === "idle") { $("consent").hidden = true; $("surface").classList.remove("consent-background"); }
    updateStatus({ state: state.authorized ? "running" : "idle", rounds: state.authorized ? 3 : 0, elapsedSeconds: state.authorized ? 372 : 0, maxRounds: 20 });
    if (previewMode === "question") {
      updateStatus({ state: "waiting_user", pendingQuestion: { id: "preview-question", text: copy["ask.examples"][1].question, placeholder: copy["ask.examples"][1].placeholder } });
      setText("current-title", "正在解压「项目资料」…");
      setText("eta", text("progress.eta", { time: "1 分钟" })); $("eta").hidden = false;
      $("fill").style.width = "38%";
      for (const [time, message] of [["12:41:03", "已找到「项目资料」的三个分卷"], ["12:41:20", "确认三个分卷都在同一个目录"], ["12:42:05", "准备解压到桌面上的「项目资料」"], ["12:43:11", "开始解压，已记录第 1 步"], ["12:44:02", "已解压 62%，还剩 48 个文件"], ["12:44:31", "解压完成，正在逐个检查文件是否完整"], ["12:45:02", "需要你确认一项信息，已暂停等待"]]) appendLog(message, "2026-10-29T" + time);
      $("answer").blur();
    } else if (previewMode === "paused") updateStatus({ paused: true, pauseRequested: true });
    else if (["done", "failed", "cancelled", "report-error"].includes(previewMode)) {
      const finalState = previewMode === "report-error" ? "done" : previewMode;
      complete({ state: finalState, reason: finalState === "done" ? "COMPLETED" : finalState === "cancelled" ? "USER_CANCELLED" : "TIMEOUT", rounds: 4, summary: state.metadata.objective, reportPath: "C:\\OneShot\\OneShot-report-T-20261029-001.zip", reportError: previewMode === "report-error" ? { path: "C:\\OneShot\\OneShot-report-T-20261029-001.zip" } : null });
    }
    if (previewMode === "consent") $("accept").focus();
  }

  async function previewCall(method, params) {
    if (method === "preview") return state.metadata;
    if (method === "start") {
      setTimeout(() => updateStatus({ state: "waiting_user", rounds: 3, elapsedSeconds: 12, pendingQuestion: { id: "preview-question", text: copy["ask.examples"][1].question } }), 250);
      return { state: "running" };
    }
    if (method === "status") return state.snapshot;
    if (method === "pause" || method === "resume") return { ...state.snapshot, paused: method === "pause", pauseRequested: method === "pause" };
    if (method === "answer") {
      setTimeout(() => complete({ state: "done", reason: "COMPLETED", rounds: 4, summary: state.metadata.objective, reportPath: "preview", reportError: null }), 200);
      return { accepted: true };
    }
    if (method === "cancel") { setTimeout(() => complete({ state: "cancelled", reason: "USER_CANCELLED", rounds: state.snapshot.rounds, reportPath: "preview", reportError: null }), 200); return { accepted: true }; }
    if (method === "close") { document.body.dataset.closed = "true"; return {}; }
    if (method === "openReport") { showNotice(text("ui.preview")); return {}; }
    return {};
  }

  initializeCopy();
  if (host) host.addEventListener("message", event => receive(event.data));
  $("accept").addEventListener("click", accept);
  $("reject").addEventListener("click", () => close("reject"));
  $("close").addEventListener("click", requestClose);
  $("minimize").addEventListener("click", () => call("minimize").catch(error => showNotice(failure(error))));
  $("maximize").addEventListener("click", () => call("maximize").catch(error => showNotice(failure(error))));
  $("titlebar").addEventListener("mousedown", event => {
    if (event.button === 0 && !event.target.closest("button")) call("beginDrag").catch(() => {});
  });
  $("question").addEventListener("submit", submitAnswer);
  $("pause").addEventListener("click", togglePause);
  $("stop").addEventListener("click", () => showStop(false));
  $("continue").addEventListener("click", continueTask);
  $("confirm-stop").addEventListener("click", () => stopNow(state.closeAfterStop));
  $("goal").addEventListener("click", showGoal);
  $("close-goal").addEventListener("click", () => dialogVisibility("goal-dialog", false));
  $("finish").addEventListener("click", () => close("finished"));
  $("open-report").addEventListener("click", () => call("openReport").catch(error => showNotice(failure(error))));
  document.addEventListener("keydown", event => {
    focusTrap(event);
    if (event.ctrlKey && event.altKey && event.key.toLowerCase() === "q") { event.preventDefault(); emergency(); }
    else if (event.key === "Escape") {
      if (!$("stop-dialog").hidden) continueTask();
      else if (!$("goal-dialog").hidden) dialogVisibility("goal-dialog", false);
    }
  });
  if (isPreview) setupPreview();
  else { renderStatus(); loadPreview(); }
  document.documentElement.dataset.ready = "true";
})();
