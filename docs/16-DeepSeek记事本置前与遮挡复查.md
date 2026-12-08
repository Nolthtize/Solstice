# DeepSeek：冻结 h 版记事本置前与遮挡复查

> 已完成：DeepSeek 在与 f 遮挡失败相同的桌面环境下确认 h 置前、中文问答、报告及清理通过，4 轮 done/COMPLETED、exit 0。结果见 [文档 14 第十三节](14-DeepSeek-e版中文问答复验报告.md#十三2055-终验h-版通过置前修复生效)。本任务书以下内容保留为当时的验收要求，不再要求重复本轮。

日期：2026-11-01。请以独立验收员身份，在可交互的 Windows 桌面上执行一次真实记事本任务。Codex 本机不操作桌面；本任务书不是已经通过的验收结果。

只测指定 h 冻结执行器及其同目录冻结 worker。保留 e/f/g 目录、ZIP、原报告、截图和失败现场；不覆盖 `docs/14-DeepSeek-e版中文问答复验报告.md`。不改产品源码、制作端 UI、DSH、ACL、注册表、全局环境变量或临时根候选顺序。不读取、打印或回传 `model.key`，不公开分享含密钥的签名任务包。

## 已确认的历史边界

文档 14 第十二节记录：f 连续三次、已验收 e 同环境一次，都在记事本编辑区坐标被 DSH 窗口遮挡时拒绝 `type_tool`。命中测试实际落在 DSH，而非绑定的 Edit。该证据不支持“f 引入回归”；也不构成 f 的完整通过结论，f 在可保持记事本前台的环境下尚待判定。

e 早先前台任务的中文、问答、报告和清理通过仍有效，不重跑源码 E2/E3 或制作端设置。h 本轮验证的是产品绑定后置前及明确诊断，不能通过关闭命中校验、给干扰窗口输入，或人工替产品执行记事本任务来通过。

## 指定产物与待验行为

h 已冻结，`READY` 存在，schema、实际 prepare、smoke 与 EOF 回放通过；真实桌面 UI 验收仍待本轮完成。启动前核对以下指定产物，不自行改用 e/f/g 或 `INCOMPLETE` 产物。

- 核心：`dist/OneShot-Lite-prototype-20261101-h/OneShotExecutor.exe`。
- worker：`dist/OneShot-Lite-prototype-20261101-h/worker/OneShotWindowsUseWorker.exe`；禁止源码 Python worker 回退。
- ZIP：`dist/OneShot-Lite-prototype-20261101-h.zip`。
- ZIP 字节数：**50,790,462 bytes**；发布目录 **51,675,550 bytes**。
- ZIP SHA256：`b2b698413c428f6b7422cf366bd5878f6d1151f478e3d44f57d258f9b6b72825`。

h 在绑定本次新建的经典记事本 Edit 后，调用 `ShowWindow(SW_RESTORE)`、`SetForegroundWindow`，最多尝试 3 次并核对前景根窗口确为该绑定记事本。成功后重新读取编辑区矩形和中心坐标；不能使用恢复窗口前的旧坐标。源码回归已通过 **342 passed / 2 skipped，27.46s**；这不替代本轮真实桌面验收。

成功证据为 `evidence.notepadForeground={verified:true,attempts,foregroundRoot,boundRoot}`；`app_tool` 结果尾部的 editor state JSON 中，`foregroundVerification` 保存相同内容（结果本身有说明文字前缀，没有额外的 `editorState` 包装键）。`attempts` 是成功所用次数，范围 1–3，两个 root 应相等。该快照证明绑定时已验证前台；运行中其他窗口后来抢焦点，仍可能被命中校验拒绝。

失败的外层错误码仍为 `E_ENGINE`，具体原因在 `error.detail.uiTarget.reason`，按下表核对：

| reason | 含义 |
|---|---|
| `NOTEPAD_FOREGROUND_FAILED` | 3 次尝试后仍未验证前景根为绑定记事本。 |
| `NOTEPAD_POINT_OCCLUDED` | 点位命中其他 PID 的窗口，或没有命中窗口。 |
| `NOTEPAD_NON_DOCUMENT_TARGET` | 点位在本记事本进程内，但不是绑定的 Edit；包括菜单、标题栏、按钮、对话框，以及本进程的其他根窗口。 |
| `NOTEPAD_BINDING_INVALID` | 绑定不存在、失效，或文档根/PID/进程/控件类型不再符合绑定。 |

`uiTarget` 包含 `boundEditor`、`boundRoot`、`boundProcessId`。点位错误的 `hitWindow` 含 `hwnd`、`rootHwnd`、`processId`、`processName`；`processName` 只允许脱敏 basename，查询失败则记录异常类型 `queryError`，无命中时可仅有 `hwnd=0`。置前失败的 `attempts[]` 保存各次 `foregroundWindow`，以及实际发生的 `activationError`/`verificationError`。不收集无关窗口标题、完整进程路径或文档内容。

原有 `error.detail.phase`、`exitCode`、`stderr` 继续保留；`evidence.uiTargetError` 保存相同的目标错误结构，防止上游将工具异常压成字符串后丢失分类。

## 运行一次真实任务

桌面保持解锁、可交互；开始前记录 Harness 是否最大化、显示器和缩放情况。运行后不要主动抢焦点、切出覆盖记事本或人为创建干扰窗口。由 h 自己完成首次置前；不要在首次输入前手工点击/置顶记事本来替代这个验证。若自然发生遮挡或系统拒绝前台切换，保留当次结果，不反复切窗口直到任务恰好成功。

在独立 PowerShell 进程中，从仓库根准备独立证据目录、与之分离的短 core TEMP，以及 160 UTF-16 单元的 run 根。TEMP/TMP 只设置在这个检查进程及其子进程内：

```powershell
Set-Location -LiteralPath '<仓库根目录>'
$checkRun = Join-Path (Get-Location).Path ('.runtime\deepseek-check\fg-h-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $checkRun -ErrorAction Stop | Out-Null
$coreTemp = Join-Path (Get-Location).Path ('.runtime\executor-checktmp\h-' + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $coreTemp -ErrorAction Stop | Out-Null
$env:TEMP = $coreTemp
$env:TMP = $coreTemp
$paddingLength = 160 - $checkRun.Length - 6
if ($paddingLength -lt 1) { throw '检查根路径太长；保留原路径，不启动任务。' }
$longRuns = Join-Path $checkRun ('runs-' + ('x' * $paddingLength))
$exe = Join-Path (Get-Location).Path 'dist\OneShot-Lite-prototype-20261101-h\OneShotExecutor.exe'
$package = Join-Path (Get-Location).Path '.runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip'
if (-not (Test-Path -LiteralPath (Join-Path (Split-Path $exe) 'READY'))) { throw 'h 产物没有 READY；停止验收。' }
& $exe --engine windows-use --package $package --output-dir (Join-Path $checkRun 'reports') --run-dir $longRuns
```

启动前核对 h ZIP 的实际 SHA256 和字节数与本节填写值一致，记录命令、核心 PID、启动时间、`$longRuns.Length`。run 根应为 160、会话 work 应为 198 UTF-16 单元；报告以实际路径重新计算，不能只抄预期值。

保持 stdin 打开，不传 `--answer`。可以用持久后台驱动运行同一命令并收集输出，避免切换到终端抢焦点。收到 `waiting_user`/`ask_tool` 后，先观察并截图本次会话记事本，再只读核对编辑区与 `.runtime/executor/acceptance/e2-notepad-20261101/acceptance.json` 的 marker 逐字一致。不要替产品输入、修正或保存文档；截图只包含本次目标，外部截图不冒充产品自动采集证据。

只有核对成功后才回复“已核对，中文完全一致，继续完成。”；不一致则如实记录，不发送肯定回答。后台驱动通过 stdin 发回答即可，不为回答把终端窗口盖到目标上。若使用 .NET `ProcessStartInfo`，设置 `UseShellExecute=false`、`RedirectStandardInput=true`，不要假设 Windows PowerShell 5.1 有 `StandardInputEncoding` 属性。已有 `$p` 进程时，明确写 UTF-8 字节：

```powershell
$utf8 = New-Object System.Text.UTF8Encoding($false)
$reply = '已核对，中文完全一致，继续完成。'
$bytes = $utf8.GetBytes($reply + "`n")
$p.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
$p.StandardInput.BaseStream.Flush()
```

不要混用 StreamWriter 和 BaseStream 写同一条回复；含中文的 `.ps1` 以 UTF-8 BOM 保存。后台驱动不得自动答复，必须留出真实观察和截图后再由验收员提交回答。

## 核对成功、失败与清理

1. 确认 h 核心使用同目录冻结 worker，`engine=windows-use`、`simulated=false`。核对 `evidence.notepadForeground.verified=true`、`attempts` 为 1–3、`foregroundRoot=boundRoot`，并与 `app_tool` 结果尾部 editor state JSON 的 `foregroundVerification` 对照。记录本次绑定记事本 PID、恢复后的 `editorRectangle` 和 `editorPoint`，确认实际输入使用恢复后坐标。不能仅凭“API 已调用”或桌面上有一个记事本判置前通过。
2. 实际中文逐字匹配 marker，先观察/截图再回答；报告里的 answer 与实际回复精确一致，无乱码或孤立代理字符。问答后 exit 0、`done/COMPLETED`、`reportError=null`，记录实测轮数。
3. 若失败，按上表核对 `error.detail.uiTarget.reason`、绑定信息、`hitWindow` 或 `attempts[]`，并保存 `evidence.uiTargetError`。没有命中窗口、查询失败或 verification 异常时，按实际可得字段及 `queryError`/`verificationError` 记录。不得关闭目标校验、给 DSH/其他窗口输入，或通过管理员权限/改 ACL 绕过失败。本进程其他根菜单/对话框属于 `NOTEPAD_NON_DOCUMENT_TARGET`，不能因为 root 不同就统一写成其他进程遮挡。无需为凑齐错误类别故意制造干扰。
4. 确认结构化目标诊断进入最终 JSON 的 `error.detail.uiTarget` 与本次报告的 `evidence.uiTargetError`，原有 `phase`/`exitCode`/`stderr` 仍可读；只出现在一行模型错误文本时如实标记。诊断不得带无关标题、其他文档文本、完整进程路径或模型密钥。区分外层 `E_ENGINE` 与内层 reason，不把 worker 正常退出 0 当作任务成功。
5. ZIP 存在且可解压，至少包含 `index.html`、`summary.md`、`data/actions.json`、`data/session.json`、`data/session.jsonl`、`data/evidence.json`、`task.pack`；记录实际全部条目。`evidence.workDirectory` 与 `session.cleanup.workDirectory` 一致，UTF-16 长度正确；worker 私有 TEMP 与 work 分离，长度不超过 120。
6. 任务结束后核心、worker、本次新建记事本退出；work/install 和 worker 私有临时子目录清理，报告与源签名包保留。空 `runs/<sessionId>/` 容器、TEMP 根和 comtypes_cache 按既有设计可保留。只检查本次 PID/路径，不终止用户既有进程或删除旧验收现场。

若失败，保留完整最终 JSON、`error.detail`、`workerDiagnostics`、`reportError`、原 ZIP 与现场路径。ZIP 失败则返回 `reportError.diagnosticsPath` 的脱敏旁路 JSON；旁路也失败时返回 `diagnosticsError` 原文。不要拿旧 e/f 报告或外部探针补齐本次缺失字段，也不因报告生成成功就判实际任务完成。

## 返回报告

新写 `<checkRun>/check-report.md`，每项标记通过/失败/受阻/未验证，附 h 产物哈希、命令、时间、退出码、核心/worker/本次记事本 PID、前台与命中证据、准确中文、截图、ZIP/旁路路径和清理结果。未实际触发的错误分类标记未验证，不凭源码阅读宣称已实测。

本轮只做这一次 h 冻结真实 UI 复查，不重做源码 E2/E3、设置页、普通用户令牌对照或全套回归。若前台环境受阻，报告受阻原因并保留现场，等待下一步；不更改 DSH/制作端 UI、不修改权限或系统配置来反复尝试。最终执行 UI/基座、干净机器、自删除、DSH 发布和许可仍属于后续工作。
