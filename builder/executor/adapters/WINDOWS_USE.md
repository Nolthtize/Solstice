# Windows-Use 适配器与验收交接

审查版本：PyPI `windows-use==0.8.1`，wheel SHA256 `378d189adb52ea3af572bde662c6e7cea8669b6dd34153bdd63f2316ae60a347`。源 wheel 与 PyPI 元数据保存在 `.runtime/executor-research/windows-use/`。PyPI 指向的 CursorTouch 仓库现重定向到 [Jeomon/Windows-Use](https://github.com/Jeomon/Windows-Use)，不跟随其 main 自动升级。

## 安装与无 UI 探针

在仓库根执行：

```powershell
builder\executor\adapters\setup-windows-use.cmd
builder\executor\adapters\probe-windows-use.cmd
```

默认使用 `C:\Python314\python.exe` 创建独立 `.runtime/executor-env`；可用环境变量 `ONESHOT_PYTHON`、`ONESHOT_EXECUTOR_ENV` 指定其他位置。`requirements-runtime.txt` 锁定已验证的完整最小依赖闭包与官方 wheel 哈希，安装使用 `--no-deps --require-hashes`。源码 wheel 原始依赖含语音、消息平台、数据集与所有模型供应商，精简运行时有意不安装这些无关 SDK，因此不以完整发行版 `pip check` 为验收标准。

`--probe` 真正导入 `windows_use.agent.service.Agent`、Registry、Context、Desktop、UIA 与 `windows_use.providers.openai.llm.ChatOpenAI`，构建全部工具 Pydantic schema 并验证严格布尔参数。它不构造 Agent、不访问桌面、不调用模型，也不读取任何任务/API 密钥。成功 JSON 包含 `type=ready`、真实类路径、8 个工具名、`uiExecuted=false` 与 `modelCalled=false`。

## 实际运行

核心使用：

```python
WindowsUseEngine(python_executable=Path(".runtime/executor-env/Scripts/python.exe"))
```

通过制作端生成并签名的专用验收包运行；必须包含用户授权的模型 HTTPS 地址、模型名称和独立 `config/model.key`。不要使用 demo 假密钥包验证真实 Agent，不要把密钥放到命令行、环境变量、报告或提交文件。

当前与默认上游行为的区别：

- 真正调用上游 `Agent.invoke()` 和 `ChatOpenAI`，没有用固定动作脚本代替模型。
- 跳过 `providers/__init__.py` 的全部供应商预加载，以及 `agent.tools/__init__.py` 的无限制默认工具和用户目录 memory 初始化；其他实际类从锁定 wheel 加载。
- 关闭遥测与 dotenv 自动加载，只通过私有 stdin 管道接收已验签任务密钥。stdout 专供脱敏协议。
- 每轮 thought/tool_call/tool_result 聚合在一次 step 的 `engineEvents` 中；上游 tool_result 后等待下一个 step，maxRounds 等于真实 Agent 轮数。ask_tool 同步调用会话核心，不额外消耗轮数。
- 工作者在 Windows Kill-on-close Job 中，中止会终止自有进程树并等待退出；与用户既有应用无关。成功也关闭本次新建测试应用。无任意 Shell 工具；不提供全局 SendKeys 或全局鼠标。

## E2 UI 限制与外部实测

首个 UI 白名单仅经典 Windows Notepad：`computerUse=true` 才能启动固定系统 `notepad.exe`，只能绑定本次启动 PID 的唯一 `Edit` 控件。Store/既有记事本复用无法绑定时明确失败，不接管用户窗口。type/click/选择/撤销使用定向控件消息；菜单、标题栏、按钮、Save/Open 对话框、任意应用与 Shell 都拒绝。文本换行仍是文档内容，不转换成系统 Enter。窗口文本和坐标只来自绑定编辑框，不枚举其他应用，也不截取全屏。

运行前提：桌面解锁且可交互，执行期间不要让其他窗口覆盖会话记事本。app_tool 绑定后仅对已验证的本次根窗口调用 ShowWindow(SW_RESTORE)+SetForegroundWindow，最多 3 次请求，以 GetForegroundWindow 的 GA_ROOT 等于绑定根为成功标准；setter 返回/抛异常均不能替代实际验证。恢复后才取得编辑区矩形和点位，不在上下文读取时反复抢焦点。系统拒绝置前时明确报 NOTEPAD_FOREGROUND_FAILED，不使用 AttachThreadInput、模拟热键或置顶其他窗口绕过。

后续 type/click 保留 WindowFromPoint 校验；命中其他进程或无有效命中时为 NOTEPAD_POINT_OCCLUDED，命中本进程非绑定编辑控件（含另一根菜单/对话框）为 NOTEPAD_NON_DOCUMENT_TARGET；绑定失效为 NOTEPAD_BINDING_INVALID。全部仍拒绝操作。detail.uiTarget 含 boundEditor/boundRoot/boundProcessId 和 hitWindow（hwnd/rootHwnd/processId/进程 basename；查询失败记类型），无其他标题或完整路径。worker 私存详情以跨过 Registry 的字符串异常转换，在 round 与最终 error 帧传给父执行器；父端保留在证据并单独合并 uiTarget，不允许覆盖 worker phase/exitCode/stderr。

DeepSeek 文档 14 第十二节的 f×3/e×1 同环境 A/B 均被 DSH 遮挡，不认定为 f 回归。第十三节已确认 h 在同样桌面环境下置前修复有效：4 轮 done、中文和回答精确、报告及自有进程/TEMP 清理通过。报告的 notepadForeground 显示第一次请求已验证 foregroundRoot=boundRoot；工作路径 198、私有 TEMP 88 UTF-16 单元。文档 16 的实际冻结 UI 任务已完成，保留为历史要求；未触发的错误分类仍只由自动化替身覆盖，不冒称实机逐类验证。

无 computerUse 仅开放 done、ask、受限 output 文件、短 wait。output 文件读写限会话工作目录；无任意路径、链接、ADS、设备路径，单次文本上限 1 MiB。`systemWrite`、`irreversible` 双重拒绝。

DeepSeek 的实际 UI 验收条件：专用签名包目标应为打开一个新记事本、在空白文档写入指定中文、读回并核对；电脑保持已解锁可交互，不要用用户既有文档。验证 report `engine=windows-use`、`simulated=false`、实际工具调用、4类上游事件、取消后无自有子进程、报告保留。Codex 已完成真实 SDK 导入探针，并用实际模型和 Agent 在无桌面权限下验证文件写入/读回/完成、问答继续、中止、deadline 与 maxRounds。deadline 使用受控时钟；这些均不能替代实际桌面任务。可直接使用 `docs/11-DeepSeek复验任务.md` 中的指定签名包和命令。

2026-11-01 DeepSeek 已实测源码 E2 记事本中文输入、问答、完成与清理通过（4 轮，marker 逐字一致）。冻结 c 版在其长运行目录内 prepare 失败，已独立定位为长 TEMP 的 bootloader 解压失败，不能用源码桌面通过替代冻结版验收。新版探针和冻结包将单独复验。

d 已修复长 TEMP；其外部实测完成记事本中文输入后在问答恢复失败。根因是冻结核心按 GBK/surrogateescape 错解驱动发来的 UTF-8，坏回答的本地编码异常被误报成管道关闭。e 核心严格 UTF-8、Session/adapter/worker 均拒绝孤立 surrogate 回答；双向 JSONL 用 ASCII Unicode 转义，不把诊断文本的编码异常误归为管道退出。真实 stdout 解码错误记录 stdoutReadError；已有传输错误在 stop 后补齐最终 exitCode/stderr，并保留最初 phase。

e 已通过真实冻结模型、stdin 中文+emoji 的非 UI 4 轮问答及报告/清理；DeepSeek 的外部记事本验收也已通过，见 `docs/14-DeepSeek-e版中文问答复验报告.md`。旧驱动器正确发送 UTF-8，不把产品 stdin 错配归咎于验收方。

f 合入核心 workDirectory/UTF-16 长度及临时目录诊断。`_create_worker_temp()` 在父执行器内、worker spawn 之前调用，`workerTemporaryAllocator` 记录这一实际调用者的角色/PID与有效令牌，不能误称 worker 的分配失败。候选失败增加 `operation`（checkAncestors/createRoot/verifyRoot/createPrivateDirectory/verifyPrivateDirectory）和 `failurePath`，保留 errno/winerror；令牌只查询不修改，查询失败不阻断回退。

适配器自身 evidence.rounds 是已收到完整 round 结果的数量；提问在 step 内同步等待，取消时最后一轮可能尚未返回。核心保存报告时统一 `rounds` 为已开始 step 数，并将原适配器值保留为 `engineCompletedRounds`，不会修改 maxRounds 的计数位置。CLI 等待回答时 stdin EOF 按 USER_CANCELLED 中止，不产生回答事件；不能从该原因断言用户主动操作。

本次父执行器及实际协议 worker 的 user SID 相同，均为 Low integrity（S-1-16-4096）、mandatoryPolicy=3、restricted=false、无线程模拟；AppData 默认 Medium、工作区有 Low 标签。本次 createRoot WinError 5 与 MIC 禁止向上写入一致，不等于同账户普通进程不可写。旧 e 的历史调用未记录 token，原因仍待复查；候选顺序不变、ACL 和全局环境不改。证据在 `.runtime/executor/reports/appdata-context-20261101/`。f 冻结非桌面真实模型 4 轮通过，新字段进入报告，独立复查入口为 `docs/15-DeepSeek临时目录上下文复查.md`。

冻结运行时可由主程序传入 `WindowsUseEngine(worker_command=(绝对worker路径,))`，继续使用相同私有管道和 Windows Job。任务包不能指定这条命令；源码模式仍用专用 Python。

许可范围：Windows-Use 本体为 MIT，闭包中的 fuzzywuzzy 为 GPLv2，Levenshtein 为 GPL-2.0-or-later。打包原型保留各组件原始许可证；不能把整个依赖闭包统称为 MIT，正式分发方案仍需结合这些许可确认。
