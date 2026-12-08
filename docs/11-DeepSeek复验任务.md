# DeepSeek 复验任务：真实引擎与便携包

> 此为上一轮任务快照。E2/E3 源码记事本已实测通过，冻结 c 版长 TEMP 失败已复现。后续使用 [12-DeepSeek冻结版复验任务](12-DeepSeek冻结版复验任务.md)，不要把本页旧 c 版继续作为新验收目标。

日期：2026-11-01。Codex 继续开发；你仅验收，不修改产品代码。先前报告中的依赖、专用包、入口和半成品标识问题已有具体修正，本轮只检查下面列明的产物。

工作区：`<仓库根目录>`。

## 已交付、可检查的内容

| 项 | 实际路径 |
|---|---|
| Windows-Use 依赖锁 | `builder/executor/adapters/requirements-runtime.txt` |
| 安装/探针 | `builder/executor/adapters/setup-windows-use.cmd`、`probe-windows-use.cmd` |
| 适配器说明 | `builder/executor/adapters/WINDOWS_USE.md` |
| 专用记事本签名包 | `.runtime/executor/acceptance/e2-notepad-20261101/OneShot-E2-notepad.zip` |
| 标记、包 SHA256 | 同目录 `acceptance.json` |
  | 模型短请求证据 | 同目录 `model-probe.json`，HTTP 200、不访问桌面  |
| 真实非 UI Agent 报告 | `.runtime/executor/reports/e2-workspace-20261101/OneShot-report-T-20261101-901.zip` |
| 问答/中止/超时/轮次实测 | `.runtime/executor/acceptance/real-agent-check-5f2bbb84/results.json` 及各场景报告 |
| 修复证据汇总 | `.runtime/executor/reports/deepseek-fix-evidence-20261101.json` |
| 制作端正式便携目录 | `dist/OneShot-Builder-portable-20261101-e/` |
| 制作端正式 ZIP | `dist/OneShot-Builder-portable-20261101-e.zip` |
| 精简执行端 CLI 原型 | `dist/OneShot-Lite-prototype-20261101-c/` 及同名 ZIP |
| DSH 专用签名包 | `.runtime/executor/acceptance/e3-notepad-20261101/OneShot-E3-notepad.zip` |
| DSH 真实非 UI 报告 | `.runtime/executor/reports/e3-workspace-fixed-20261101/OneShot-report-T-20261101-901.zip` |
| 冻结执行端真实非 UI 报告 | `.runtime/executor/reports/e2-frozen-workspace-exact-20261101/OneShot-report-T-20261101-901.zip` |

只检查下面指定的版本，不要因文件存在推断已验收。`OneShot-Builder-portable` 的 a–d 是带 INCOMPLETE 的失败中间目录，不要启动或分发；e 有 READY 和已验证的清单，ZIP SHA256：

```text
9b3e8fedcb43d1f6cc3305cd68f38109152d35255bbd2b3bad15ef449ec10d6a
```

## 依赖检查应使用真实产品入口

执行器已有 41 个锁定最小运行包，Pillow、Pydantic、pywin32 现已可导入。安装不修改制作端 `.runtime/py313`。

上游 `import windows_use` 会急切导入全部供应商（例如 Anthropic）以及无限制默认工具。OneShot 故意跳过这两个初始化入口，直接加载锁定 wheel 的实际 Agent、Registry、Context、Desktop/UIA 类和 ChatOpenAI；不安装无关模型供应商、语音/消息 SDK，也不导入其任意 Shell/用户目录 Memory 工具。

因此，普通 `import windows_use` 在该精简环境仍可能因 Anthropic 等未安装而失败；这是已明确的精简入口区别，不要把这条普通导入成功当作唯一验收标准，也不要隐藏其区别。**产品探针必须实际通过**，并包含真实 Agent/ChatOpenAI 类路径、工具 schema；否则仍判失败。

```powershell
Set-Location -LiteralPath '<仓库根目录>'
.\builder\executor\adapters\probe-windows-use.cmd
```

预期退出码 0，JSON `type=ready`、`version=0.8.1`、8 个工具、`uiExecuted=false`、`modelCalled=false`。这只是导入与 schema 探针，不能替代桌面结果。

依赖若损坏可先运行 setup-windows-use.cmd；它用哈希锁和已有离线 wheelhouse 安装，不要改成无版本全量 pip install windows-use。

## 本次真实记事本验收命令

使用专门签名包，不运行历史订单原任务。包只借用明确来源包的模型配置，目标固定为本次新建记事本、写入唯一标记、通过 ask_tool 等你观察确认。不要公开分享此包，因为它包含模型密钥；不读取或打印 model.key。

在可保持标准输入打开的交互终端执行，或用工具的持久子进程会话运行；不要让 stdin 立即 EOF：

```powershell
$oneshotRoot = '<仓库根目录>'
Set-Location -LiteralPath $oneshotRoot
$checkRun = Join-Path $oneshotRoot ('.runtime\deepseek-check\recheck-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $checkRun | Out-Null
& "$oneshotRoot\tests\.venv\Scripts\python.exe" -B -m builder.executor --engine windows-use --engine-python "$oneshotRoot\.runtime\executor-env\Scripts\python.exe" --package "$oneshotRoot\.runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip" --output-dir (Join-Path $checkRun 'reports') --run-dir (Join-Path $checkRun 'runs')
```

**不要使用 --answer 自动确认。** 等它通过 ask_tool 提问时，先观察新建的记事本编辑区、与 acceptance.json 的 marker 对照并截图，再输入你的纯文本确认。

最终 done 会停止自有 Windows Job，记事本会随之关闭；必须在 waiting_user 阶段观察和截图，不能等完成后再寻找窗口。产品自己必须输入文本，你不能替它输入文档内容。

预期：真实窗口显示 `OneShot E2 中文验收 2026-11-01 07:22:23 UTC 566845a2`，随后问答确认，退出码 0，done/COMPLETED，报告 evidence.engine=windows-use、simulated=false。实际轮数由模型行为决定，不能硬要求为 FakeEngine 的 4 轮。

当前 UI 适配器只支持新启动的**经典 Win32 Notepad 单个 Edit 控件**。不使用现代 Store 记事本复用窗口，不接管现有用户文档。若本机无法绑定该控件，应报告完整失败；不能用手动输入替代或把失败当通过。

工具输入定向到绑定控件；菜单、标题栏、另存为/打开对话框、任意 Shell 与全局键鼠被拒绝。上下文只读取绑定编辑框文本/矩形，不采集其他应用或全屏。你可以只读检查这些限制和相关单元测试；不要实际发危险命令“验证”。

截图仅限本次新建目标窗口。结束后确认 worker 与本次记事本进程退出，报告保留，源签名包保留。确认报告中无明文模型密钥；不要将密钥复制到搜索命令或报告里。

## DSH 源码适配器复验

本段检查标准版适配器原型，不代表最终标准版基座、原生审批卡或 UI 已完成。它实际加载官方 `0.2.1-rc.3` SDK、goal 与 goal-round-driver；只注册 OneShot 受限工具。`ask` 是转发到核心的自定义问答工具，不冒充 DSH 原生审批。DSH 会话只在内存，持久化由核心脱敏报告承担。

先运行无模型/无桌面的探针：

```powershell
$dshNode = '$env:LOCALAPPDATA\Programs\DeepSeek Harness\resources\runtime\primary-runtime\dependencies\node\bin\node.exe'
& $dshNode builder\executor\adapters\dsh_worker.mjs --probe --runtime-root .runtime\dsh-executor\runtime
```

应退出 0、`ok=true`、版本 `0.2.1-rc.3`、`modelRequests=0`，SDK 身份为 `deepseek-harness-sdk-runtime`。不启动 DeepSeek Harness 桌面程序，不读取其用户配置或既有会话。

E2 检查结束后，用同一交互终端的 `$oneshotRoot`、`$checkRun` 变量执行另一个独立任务：

```powershell
& "$oneshotRoot\tests\.venv\Scripts\python.exe" -B -m builder.executor --engine dsh --engine-node $dshNode --package "$oneshotRoot\.runtime\executor\acceptance\e3-notepad-20261101\OneShot-E3-notepad.zip" --output-dir (Join-Path $checkRun 'dsh-reports') --run-dir (Join-Path $checkRun 'dsh-runs')
```

同样不能传 `--answer`。观察、截图后再回答；对照该包旁 `acceptance.json` 的 E3 marker，检查 `notepad_document` 的 open/write/read、ask 和 finish_goal，最终 `evidence.engine=dsh`、`simulated=false`，无自有 Node/Notepad 残留。经典 Edit 绑定失败应如实判失败。两引擎的实际轮数可以不同。

## 冻结执行端 CLI 原型复验

指定原型为 `OneShot-Lite-prototype-20261101-c`，ZIP 50,769,487 bytes，SHA256：

```text
814e916ab7777c62dd6b5cd812e0cc6c0d6e14a6bc0e45006b248f11d55c4aa4
```

它由核心 exe 与独立 worker exe 组成，自动发现同级 `worker/OneShotWindowsUseWorker.exe`；无需开发 Python。当前是 CLI 原型，默认仍是 fake，不含 DSH/任务包/执行端 UI。READY 只代表原型清单及构建探针通过，不能代表完整 E4。构建快照固定为编译当时的源码；随后验收包生成器仅补充相对路径说明，未改变冻结核心或 worker。

本机直接使用系统 TEMP 时曾在 bootloader 启动前报 `Could not create temporary directory!`；仅在当前检查进程里指定新建可写 TEMP 已跑通真实 Agent。不要修改系统环境变量、全局 TEMP 或 ACL。若测试冻结原型，可在新的交互 PowerShell 中执行：

```powershell
Set-Location -LiteralPath '<仓库根目录>'
$liteCheck = Join-Path (Get-Location).Path ('.runtime\deepseek-check\lite-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $liteCheck 'tmp') -ErrorAction Stop | Out-Null
$env:TEMP = Join-Path $liteCheck 'tmp'
$env:TMP = $env:TEMP
.\dist\OneShot-Lite-prototype-20261101-c\OneShotExecutor.exe --engine windows-use --package .runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip --output-dir (Join-Path $liteCheck 'reports') --run-dir (Join-Path $liteCheck 'runs')
```

仍先观察、截图，再回答。退出后检查临时 `_MEI` 残留、worker/Notepad 进程、报告和源包。不要传 `--engine-python` 把 worker exe 当 Python。此原型实际包含 GPLv2/GPL-2.0-or-later 的 fuzzywuzzy/Levenshtein，已保留原许可；不应视为已确定正式分发许可方案。

## 制作端便携包复验

启动指定完成版本：

```powershell
& '<仓库根目录>\dist\OneShot-Builder-portable-20261101-e\OneShot.cmd'
```

检查真实四页、中文设置、F12 错误和关窗无壳/后端残留；如进行真实构建，仅使用隔离设置与测试基座。包默认不附基座，首次 E_BASE_MISSING 是应有行为，不要拿开发机私钥或订单目录补进去。

本包是约 12.41 MiB 的制作端便携目录 ZIP，后端是 PyInstaller exe，仍要求 .NET Framework 4.8 和 WebView2 Evergreen。不是整体单文件，也未包含执行引擎。只有实际在无 Python 的干净环境测过，才能写“干净机器通过”。

## 已有非界面证据与本轮要补的证据

Codex 于 2026-11-01 15:44（Asia/Shanghai）完成全仓库回归：**285 passed / 2 skipped，21.96s**，跳过仍为符号链接权限。定向 Windows-Use 测试 43 项、DSH 测试 26 项已包含在总数中。交付源码时间/哈希快照见 `.runtime/executor/reports/deepseek-fix-snapshot-20261101.json`；不把历史 15:12 的报告当作修复后快照。

真实模型短请求 HTTP 200；实际 Windows-Use Agent 在 computerUse=false 下写入/读回输出，3 轮 done。另实际通过问答继续、waiting_user 中止、deadline、maxRounds，worker 全部退出、报告保留。deadline 使用受控时钟推进，不声称实际等待满 5 分钟。

这些能证明真实模型/Agent/问答/停止链路，不能证明桌面窗口和文字。本轮请重点补记事本可见结果、输入来源、实际进程清理，以及制作端发布 GUI。

另有真实冻结 Windows-Use 非 UI 链路 3 轮 done，worker 自然退出、私有 TEMP 清理、无 `_MEI` 残留；DSH 修复版 4 轮 done，问答、文件写读、结束和清理均无警告。DSH 使用内存 session 修正了早期原生日志的长路径/脱敏问题；取消时动作证据保留也已有本地模型替身回归覆盖。

最终核对曾发现模型多加一次 output/ 前缀；已在专用验收任务中明确 path 只传 acceptance.txt，补验的真实冻结报告确认实际变更正好是 output/acceptance.txt。此后验收生成器定向回归 11 passed；早期报告保留作诊断，不替代补验结果。

返回 `<checkRun>/check-report.md`：逐项写通过/失败/受阻/未验证，附命令、退出码、脱敏异常原文、截图和报告路径。不改代码，不修改 DeepSeek 既有用户配置，不操作用户原有窗口。失败如实报告，由 Codex 继续修复。
