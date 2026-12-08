# 接收端页面

此目录实现 29 号接收端设计，独立于制作端 `builder/ui`。`index.html` 的实际视口是 856×700 逻辑像素；设计画布的 372/130 桌面偏移不进入原生窗口。授权卡在这个视口内居中，遮罩和背景模糊均裁在窗口圆角内。

文案来源：

- `copy.json`、`copy.js` 从 `docs/17-UI文案定稿.md` 的 JSON 自动生成（67 个顶层键）。运行 `python -B builder/receiver/ui/sync_copy.py --check` 核对，去掉 `--check` 可同步。
- `copy-extra.js` 标明缺失键的来源：授权警告保留 29 号授权 HTML 的三条原文；准备中、等待授权、尚无记录来自 18 号说明和 HTML。恢复、收尾、连接断开、无截图、辅助控件名称等必要状态补充单独列出，未改动定稿源。
- HTML 的旧“中止”“目标”等字样已替换为 17 号键。快捷键依据 17 第四节和 18 第六节：授权警告告知一次，停止按钮提供 tooltip，主界面无常驻快捷键。

只有显式 `?preview=consent|idle|question|running|paused|done|failed|cancelled|report-error` 才展示设计示例，并标识“界面预览”。无预览参数且无原生桥时禁止启动，显示连接错误；不会自动降为演示引擎。真实桥显式选择 FakeEngine 时标识“假引擎验证”。示例百分比、预计时间和日志只存在于预览模式。

运行态使用真实状态、轮数、耗时、问题和已脱敏事件。轮数上限不冒充完成百分比；没有真实估算时隐藏 ETA，执行过程用不定进度条。尚无产品内截图采集，截图数显示 0 且入口禁用。答案不回显到日志，动态文本均用 `textContent`，没有跳过入口或自由指令输入。

原生宿主消息协议使用 `window.chrome.webview`：请求 `{id,method,params}`，响应 `{id,ok,data}` / `{id,ok:false,error}`，推送 `{event,data}`。`session/status/complete` 来自会话核心；`closeRequested` 进入停止确认，`emergency` 直接中止。终态的 `complete` 必须在报告和清理收尾完毕后发送。

页面检查点：`html[data-ready=true]` 表示脚本初始化完成；`body[data-state]`、`data-paused`、`data-engine` 是实际渲染状态。`#accept`、`#question`、`#answer`、`#submit-answer`、`#pause`、`#stop`、`#confirm-stop`、`#finish` 是实际交互控件。2026-11-02 已完成真实 WebView2 + 冻结后端的六分支假引擎联调，控制台零错误；2x 叠图关键框几何偏差 0 逻辑像素，不作全 PNG 像素相同承诺。多档原生 DPI 仍待独立复验，详见文档 19、20。
