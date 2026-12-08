/* Supplementary keys absent from docs/17. Design copy stays in generated copy.js.
 * Sources are explicit so future copy revisions can incorporate these keys.
 */
window.OneShotReceiverExtra = Object.freeze({
  sources: {
    "consent.warning.*": "docs/mockups/29号-文案修订/consent.html; docs/18 section 7",
    "idle.*": "docs/mockups/29号-文案修订/main.html; docs/18 section 6",
    "ui.*": "Implementation states and accessible controls missing from docs/17"
  },
  values: {
    "consent.warning.heading": "安全警告",
    "consent.warning.line1": "本工具会在这台电脑上操作鼠标键盘，只做上面这一件事。",
    "consent.warning.line2": "结束后生成一份记录，发不发由你决定。按 Ctrl+Alt+Q 可立即停止。",
    "idle.status": "准备中",
    "idle.title": "等待授权…",
    "idle.note": "同意后，这里会显示当前正在做的事。",
    "idle.logs": "— 尚无记录 —",
    "ui.logs": "日志",
    "ui.loading": "正在读取任务…",
    "ui.resume": "继续",
    "ui.pause_requested": "正在暂停",
    "ui.finishing": "正在收尾",
    "ui.failed": "未完成",
    "ui.failed_step": "这一步没做成，停在「{step}」。",
    "ui.cancelled": "已停止",
    "ui.stopping": "正在停止",
    "ui.close": "关闭",
    "ui.minimize": "最小化",
    "ui.maximize": "最大化或还原",
    "ui.preview": "界面预览",
    "ui.fake_engine": "假引擎验证",
    "ui.report_failed": "记录没能生成，请查看下面的保存路径。",
    "ui.preparing": "正在准备",
    "ui.answer_pending": "正在提交",
    "ui.connection_lost": "执行连接已断开，正在停止本次任务。",
    "ui.progress_limit": "步骤数上限，不代表任务完成百分比",
    "ui.shots_unavailable": "本次执行尚未采集截图",
    "ui.no_report": "没有可打开的记录文件。"
  }
});
