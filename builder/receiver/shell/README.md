# 接收端原生壳

系统 .NET Framework `csc.exe` 直接编译，不需要 NuGet/MSBuild：

```powershell
.\builder\receiver\shell\build-shell.cmd
.\builder\receiver\shell\bin\OneShot.exe
```

输出 `builder/receiver/shell/bin/OneShot.exe`，同目录保留 `.config` 和三份 WebView2 DLL。开发版向上查找项目根及 `builder/receiver/ui`，使用已有 `tests/.venv`（后备 `.runtime/build-env`）运行 Python 接收桥。发布目录使用 `ui/` 与 `runtime/OneShotReceiverBackend.exe`，不要求开发环境。

双击后选择任务 ZIP；如果 exe 同目录有 `config/task.pack.json`，直接使用本目录的签名任务。也可明确指定：

```powershell
.\builder\receiver\shell\bin\OneShot.exe --package tests\demo\orders\OneShot-standard-T-20261029-001.zip --engine fake
```

默认引擎 `auto`，由验签后的任务版本选择实际引擎，缺少依赖会明确报错，不自动降级为假引擎。`--run-dir`、`--output-dir` 用于指定工作根与报告选择对话框初始位置。运行期间收到全局 `Ctrl+Alt+Q`，原生宿主直接请求核心取消；快捷键注册失败时阻止启动，并显示步骤、异常类型及 HRESULT。

界面为 856×700 逻辑像素、无边框、DPI aware 原生窗口。仅在屏幕容纳不了时整体等比缩小，保留设计稿的 CSS 坐标；授权卡由窗口内部 DOM 覆盖。标题栏拖动、最小化、最大化与退出均由可信 WebView 消息转发。只允许 `https://receiver.local/`，禁止外部导航、新窗口、iframe 导航、网页权限与下载。F12 可打开控制台；刷新被拦截，避免界面在已运行的会话上重新出现授权。

传输为 UTF-8 JSONL，请求 `{id,method,params}`，应答 `{id,ok,data}` 或 `{id,ok:false,error}`；推送 `{event,data}`。Python 方法 `preview/start/answer/pause/resume/cancel/status/shutdown`；原生方法 `beginDrag/minimize/maximize/close/chooseReport/openReport/revealReport`。`start` 先弹原生保存对话框，再将选中的报告路径交核心。打开/定位报告只接受核心完成消息里的路径，不接受网页指定任意路径。

授权前只执行验签预览，不启动引擎。拒绝或关闭会让桥收到 EOF；已运行会话先取消、等待报告及 worker 清理。原生 Alt+F4 发 `closeRequested` 复用页面的停止确认。浏览器缓存和冻结程序临时解压使用本次新建、带所有权标记的 `os-rx-*` 私有目录；关闭浏览器/桥后删除，不落请求、答案、密钥或 stderr 日志。报告与失败现场按核心策略保留。已下载/解压的原始任务包和本壳安装目录仍保留，运行中 EXE 自删除属于后续发布工作，当前不声称已实现。

原生宿主只把自己创建的 backend 及其后代放入 kill-on-close Job；正常退出先 EOF 等待最多 30 秒，Job 只作崩溃兜底，不触碰外部进程。
