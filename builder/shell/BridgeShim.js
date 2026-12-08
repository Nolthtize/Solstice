/* Compatibility API injected into the trusted app document. */
(() => {
  "use strict";
  if (window !== window.top || location.origin !== "https://app.local") return;
  const methods = ["bootstrap", "validate", "build", "status", "cancel", "orders",
    "reveal", "openFolder", "pickFile", "pickFolder", "bases", "refreshBases",
    "getSettings", "saveSettings", "listModels"];
  const session = crypto.randomUUID();
  const pending = new Map();
  let sequence = 0;
  let connected = true;
  const failure = message => ({ ok: false, error: { code: "E_IO", message, detail: {} } });
  const finish = (id, result) => {
    const call = pending.get(id);
    if (!call) return;
    clearTimeout(call.timer);
    pending.delete(id);
    call.resolve(result);
  };
  chrome.webview.addEventListener("message", event => {
    const message = event.data;
    if (message?.type === "oneshot:response") finish(message.id, message.result);
    else if (message?.type === "oneshot:disconnected") {
      connected = false;
      for (const id of pending.keys()) finish(id, failure("本地服务已断开，请重新启动程序"));
      const update = () => {
        const label = document.getElementById("environment-label");
        if (label) label.textContent = "本地服务已断开";
      };
      update();
      document.addEventListener("DOMContentLoaded", update, { once: true });
    }
  });
  const api = Object.fromEntries(methods.map(method => [method, (...args) => {
    if (!connected) return Promise.resolve(failure("本地服务已断开，请重新启动程序"));
    if (pending.size >= 64) return Promise.resolve(failure("请求过多，请稍后重试"));
    const id = `${session}:${++sequence}`;
    return new Promise(resolve => {
      const timeout = method === "pickFile" || method === "pickFolder" ? 600000 : 35000;
      const timer = setTimeout(() => finish(id, failure("本地服务响应超时，请稍后重试")), timeout);
      pending.set(id, { resolve, timer });
      try { chrome.webview.postMessage(JSON.stringify({ type: "oneshot:request", id, method, args })); }
      catch { finish(id, failure("无法发送本地服务请求")); }
    });
  }]));
  window.pywebview = Object.freeze({ api: Object.freeze(api) });
  window.addEventListener("pagehide", () => {
    connected = false;
    for (const id of pending.keys()) finish(id, failure("页面已关闭"));
  }, { once: true });
  const announce = () => window.dispatchEvent(new Event("pywebviewready"));
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", announce, { once: true });
  else
    announce();
})();
