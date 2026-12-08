# 便携发布构建

本目录包含制作端便携包，以及精简执行端 CLI 打包原型。制作端包含真实 UI、C# WinForms/WebView2 壳和 PyInstaller 后端。它不复制本机配置、订单、模型密钥、签名私钥、Python 开发环境或已有基座，不自动更新或覆盖 bases。

## V2.1 运行库随包

V2.1 使用 `builder/release/vc_runtime.py` 把锁版本的 `vcruntime140.dll` 与 `vcruntime140_1.dll` 放到制作端后端、接收端后端和精简版 worker 旁边。源文件来自官方 CPython 3.14.7 Windows x64 安装包，构建时核对 SHA256、x64 架构和 `memcpy` 导出；发布 smoke 还会读取实际进程模块路径，确认没有回退到系统旧版 `VCRUNTIME140.dll`。

接收方无需安装 Visual C++ 2015–2022 运行库。微软许可原文保存在 `builder/release/licenses/Microsoft-VC-Runtime-LICENSE.rtf`，并随发布包保留。

在仓库根目录准备独立环境，避免修改 `.runtime/py313`：

```powershell
.\tests\.venv\Scripts\python.exe -m venv .runtime\build-env
.\.runtime\build-env\Scripts\python.exe -m pip install -r builder\release\requirements-build.txt
.\builder\release\build-release.cmd
```

也可用 `--name OneShot-Builder-portable-custom` 指定全新目录名称（仅 ASCII 字母数字、点、横线和下划线）。发布脚本先调用原有 csc 编译脚本更新开发壳 bin，再把明确的五项产物复制到暂存区。发布目录、同名 ZIP、`dist/_build/<名称>/` 中的 PyInstaller 中间文件和 `backend-smoke.json` 自检证据均位于 `dist/`。已有目标一律拒绝，不删除或合并旧内容。

构建使用独立 staging，未完成目录带 `INCOMPLETE`；正式目录通过 SHA256/大小/文件集合校验后才写 `READY`。只分发带 `READY` 的目录或其同名 ZIP；不要把 `_build` 或 `INCOMPLETE` 目录当作产品。

发布目录结构：

```text
OneShot.cmd
README.txt
release-manifest.json
READY
.runtime/OneShotBackend.exe
builder/ui/{index.html,app.js,mock.js,style.css}
builder/shell/bin/{OneShotShell.exe,OneShotShell.exe.config,三个 WebView2 DLL}
```

壳优先启动 `.runtime/OneShotBackend.exe`，源码开发时仍可回退到 `.runtime/py313/python.exe`。冻结后端用 exe 所在目录定位发布根；默认状态为 `.runtime/state`，基座为 `bases`，订单产物为 `orders`。壳给后端设置可写的 `.runtime/tmp` 临时目录，Python onefile 的临时解压目录不承载持久数据。

构建自动执行真实后端 exe 的 JSONL 子进程自检：中文设置往返、发布目录路径、基座缺失错误、未知订单错误、标准输入关闭后退出。自检状态保存在构建工作目录，不进入发布 ZIP。构建不会打开 GUI。

本包要求 Windows x64、.NET Framework 4.8 和 WebView2 Evergreen Runtime x64；不捆绑浏览器运行时或执行引擎。这是便携目录包，不是完整单文件产品。本机 JSONL 自检不代表干净机器验收。

2026-11-01 本机产物：`dist/OneShot-Builder-portable-20261101-e/` 与同名 ZIP。ZIP 为 13,015,197 bytes，SHA256 为 `9b3e8fedcb43d1f6cc3305cd68f38109152d35255bbd2b3bad15ef449ec10d6a`。正式目录带 READY，真实后端 JSONL smoke 和清单校验已通过。DeepSeek 已确认订单/新建页、中文、真实桥接、摘要卡、F12 无错、设置三种触发和退出清理；原设置点击问题系坐标误判，已撤回。真实构建和干净机器仍未验收。`dist/` 中制作端较早 a–d 目录是 INCOMPLETE 的失败中间产物，不能分发。

交给桌面检查人员：解压 ZIP 到新的可写目录，运行 `OneShot.cmd`。检查真实模式下四页切换、中文设置持久化、未配置基座时清晰提示、选择有效基座后真实构建/取消、F12 控制台错误、关窗后壳与后端均退出。不要把开发机本地状态或密钥复制进发布目录。干净 Windows 用户/机器、WebView2 缺失、标准权限安装目录、签名信誉与防病毒提示仍需单独验收。

## 精简执行端 CLI 原型

```powershell
.\.runtime\build-env\Scripts\python.exe -B -m builder.release.build_executor --name OneShot-Lite-prototype-custom
```

该构建只读 `.runtime/executor-env`，核对 41 个发行版和哈希依赖锁、Windows-Use 官方 wheel 固定 SHA256 与 107 项源文件清单，从已验证 wheel 提取原始数据；不安装或升级运行环境。打包前后对实际输入源码做 SHA256 快照，变化则拒绝发布。真实 worker 探针和默认假引擎 demo 都通过后才写 READY。

历史 c 产物 `dist/OneShot-Lite-prototype-20261101-c/` 与同名 ZIP：目录 51,652,804 bytes，ZIP 50,769,487 bytes，低于 80,000,000 bytes。ZIP SHA256 为 `814e916ab7777c62dd6b5cd812e0cc6c0d6e14a6bc0e45006b248f11d55c4aa4`。它包含 `OneShotExecutor.exe` 和 `worker/OneShotWindowsUseWorker.exe`，默认 fake，显式 `--engine windows-use` 使用冻结 worker；DSH 明确拒绝。没有执行端 UI、任务包或密钥，属于 CLI 原型。c/d 均保留诊断，不再作为新验收目标。

构建时没有调用模型或 UI。后续已单独用真实模型通过非 UI 文件写入/读回/完成，最终精确路径报告在 `.runtime/executor/reports/e2-frozen-workspace-exact-20261101/`；使用新建可写 TEMP，未验证干净机器。具体桌面/临时目录复验命令见 `docs/11-DeepSeek复验任务.md`。不能把原型 READY 当成完整 E4 通过。

c 版长 TEMP 失败已在 d 修复；d 的外部实测进一步发现问答输入和报告的编码缺陷。独立复现确认产品冻结 stdin 是 GBK/surrogateescape，驱动实际发送 UTF-8；仅配置 stdout 或给冻结进程设置 PYTHONIOENCODING 不能解决。e 在代码中明确 UTF-8 输入，构建 smoke 新增真实 stdin 的中文/emoji 和错误编码后重答，避免只用 `--answer` 绕过该路径。ZIP 报告失败后另尝试独立脱敏 JSON。

**已验收 e 基线**：`dist/OneShot-Lite-prototype-20261101-e.zip`，50,782,601 bytes，目录 51,667,210 bytes；SHA256 `a7b5ac742289f1b9edabe9401083c4c89e1cc79c3e578a4e3248e4f09eb5c101`。schema、长 cwd 两项实际 prepare、假引擎参数和真实 stdin 回放均通过，65 文件清单与 34 源码哈希一致。独立 PS5 StreamWriter/BaseStream 中文+emoji 回放也均通过；另在 198 字符 work 路径用真实冻结模型完成 4 轮 ask/写入/读回/done，报告答案精确、清理无警告。普通回归 320 passed / 2 skipped，26.03s。主机探针 `--prepare-probe --computer-use true|false` 构造真实 Agent 后立即退出，不 step/模型/UI。

DeepSeek 的冻结 e 真实记事本验收已通过：中文与回答精确、4 轮 done、报告和全部自有进程/内容目录清理通过，见 `docs/14-DeepSeek-e版中文问答复验报告.md`；独立核对证据在 `.runtime/executor/reports/e-acceptance-20261101.json`。e 仍是 CLI 原型；最终执行 UI/基座、干净机器和运行中 EXE 自删除尚未验收。

**f 修订快照**：`dist/OneShot-Lite-prototype-20261101-f.zip`，50,787,416 bytes，目录 51,671,762 bytes。已合入 evidence 的核心工作路径与 UTF-16 长度，以及父执行器的有效令牌和逐候选失败操作诊断；保持每用户 AppData 优先和安全回退。冻结模型非 UI 验证 4 轮完成，work=198、worker TEMP=88 UTF-16 单元，回答、报告和清理正确，见 `.runtime/executor/reports/appdata-context-20261101/frozen-f-qa/results.json`。深/短 basetemp 全仓库回归分别 321 passed / 2 skipped，27.83s/27.61s。新增字段的独立复查见 `docs/15-DeepSeek临时目录上下文复查.md`。

f ZIP SHA256：`543411afb66db437e5e83706c9c6d23842d757658e0acadad7e697c70a635eb9`。独立复核通过 READY、65 发布文件及 35 源码哈希，包含新增的 `adapters/security_context.py`；ZIP 与发布目录文件逐字节一致。

**g 修订快照**：`dist/OneShot-Lite-prototype-20261101-g.zip`，50,787,872 bytes，目录 51,672,381 bytes；SHA256 `79f8ac363cf556df04dee161fd6ad75c0e041278fbdc40995b65d9eeb5eca9b2`。g 保留 f 字段，报告 rounds 统一为核心已开始 step 数，原引擎完整返回轮数单列 engineCompletedRounds。构建 smoke 新增冻结 stdin EOF：cancelled/USER_CANCELLED、exit 1、无 answer、final/session/evidence 轮数一致、保留现场；真实冻结 worker+模型非 UI 中止也通过。源码回归 323 passed / 2 skipped，36.67s。

等待回答时 EOF 包含输入管道意外断开，因此 USER_CANCELLED 不证明用户主动操作；程序不能从 EOF 推断意图。该策略保持不变，写入包内 README。DeepSeek 的 e 记事本 EOF 中止验收另见文档 14 第十一节，原 e/f 不覆盖；g 中止证据在 `.runtime/executor/reports/abort-rounds-20261101/`。

**当前 h 验收基线**：`dist/OneShot-Lite-prototype-20261101-h.zip`，50,790,462 bytes，目录 51,675,550 bytes；SHA256 `b2b698413c428f6b7422cf366bd5878f6d1151f478e3d44f57d258f9b6b72825`。新增绑定后 ShowWindow/SetForegroundWindow 有界请求及实际前台根验证，恢复后取得坐标；后续 WindowFromPoint 校验保留，置前失败、其他窗口遮挡、本进程非文档区域分别报告。结构化 uiTarget 跨过上游工具异常字符串化，进入最终 error.detail 和报告，并保留可信 worker 诊断。运行前提写入包内 README：不要让其他窗口覆盖会话记事本。

源码回归 342 passed / 2 skipped，27.46s；h 的 schema、两种权限实际 prepare、UTF-8 重答、EOF smoke 通过。DeepSeek 的 h 真实桌面复验已通过，在 f 被遮挡的相同环境下完成记事本中文/问答/报告/清理，共 4 轮，报告 12,993 bytes。详见文档 14 第十三节和 `.runtime/executor/reports/h-acceptance-20261101.json`；文档 16 任务已完成。e→f 遮挡 A/B→h 修复的链条闭合，e/f/g/h 和全部旧现场保持原样。本次只更新外部验收状态，不重编译已验收 h；最终执行 UI/正式基座、DSH 原生审批与裁剪、干净机器、EXE 自删除及正式分发仍未验收。

当前 Low integrity 调用者创建默认 Medium AppData 目录时的 WinError 5，与 MIC 禁止向上写入一致；不能据此倒推没有令牌快照的旧 e，历史原因仍待复查。已验收 e 目录与 ZIP 不覆盖、不改哈希。CLI 成功后保留空的 `runs/<sessionId>/` 容器，不向上清理用户指定的目录。

Windows-Use 本体 MIT；实际冻结闭包含 fuzzywuzzy GPLv2、Levenshtein GPL-2.0-or-later，已保留并核对原始许可字节，分发方案仍需确认。构建输入排除凭据文件不等于完成所有源文件内容的凭据审计，manifest 如实标注此边界。

## 接收端 UI 整合预览（2026-11-02）

```powershell
.\builder\receiver\build-receiver.cmd --name OneShot-Receiver-preview-custom
```

使用固定 `.runtime/build-env`，直接 csc 编译 `builder/receiver/shell`，冻结 `builder.executor.receiver`，验证并复制已验收 h 的 worker 与许可证原字节；不重编 worker，不修改旧包或制作端 UI。发布包括 `OneShot.exe`、配置、三个 WebView2 DLL、`ui/`、`runtime/OneShotReceiverBackend.exe`、`runtime/worker/`、许可证和清单，不带任务或用户状态。默认引擎按已验签任务选择，fake 只能显式开启；不捆绑 DSH。

初次整合交付 `dist/OneShot-Receiver-preview-20261102-f/OneShot.exe` 与同名 ZIP，**51,108,794 bytes**，SHA256 `e9294b995236e613ae35a98a258cbf97e13732fc4f20c58f219b4be19b25d4ed`。78 个归档文件逐字节匹配目录、54 个源码哈希匹配；worker/许可证等于 h，h ZIP 原哈希不变。

用户文案更新后的当前包为 `dist/OneShot-Receiver-preview-20261102-g/OneShot.exe` 及同名 ZIP，**51,108,192 bytes**，SHA256 `e6ad254c930f9d775d4e28bcd5e3b02874746bdc81be097adb7790b29ccf5439`。仅改定稿 JSON 和生成文案资产，20 处逐字同步，保持版式与引擎逻辑；上方 f 记录作为历史保留。独立 GUI 验收请使用文档 20 的当前 g。

真实 WebView2 + 冻结后端 + 显式 FakeEngine 六分支通过：完成、停止、急停、断线、启动失败、拒绝；控制台零错误，六次后台退出及私有缓存清理通过。冻结桥中文/emoji 回答、4 轮报告 smoke 通过。源码回归 356 passed / 2 skipped。此包为 UI 整合预览，READY 不代表真实模型 GUI、正式基座、干净机或完整 E4 通过。

构建会拒绝已有输出；早期接收端 a–e 是本轮中间快照，最终测试针对 f。具体启动、叠图与独立复验见 `docs/19-接收端UI实现与验证.md`、`docs/20-DeepSeek接收端UI复验任务.md`。
