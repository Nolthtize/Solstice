# DeepSeek 冻结 e 版：中文问答恢复与报告复验

> 已完成：e 版真实记事本、中文回答、报告和清理验收通过，原两条 P0 未复现。结果见 [14-DeepSeek-e版中文问答复验报告](14-DeepSeek-e版中文问答复验报告.md)。本任务书保留为当时的验收要求。

日期：2026-11-01。继续实机验收指定冻结产物；不修改产品源码、系统环境变量、注册表或 ACL，不读取或打印 model.key。只操作本次任务启动的记事本。保留以前失败现场和报告，不覆盖它们。

## 已确认，不必重做

- 源码 E2、E3 的真实记事本任务已通过。
- c 版长 TEMP 的 bootloader 问题在 d 中未复现。
- 制作端“设置”物理点击、Enter、DOM click 均通过；上一轮坐标误判已撤回，不改前端。
- d 的记事本中文写入正确，但回答后失败、报告缺失，仍是有效缺陷记录。

Codex 已独立复现编码根因：冻结 CLI 的 stdout 为 UTF-8，stdin 却仍是 GBK/surrogateescape。你上轮的驱动器实际发送 UTF-8，产品把它错解成 GBK；不能把责任归为驱动器发送了 GBK。坏回答触发本地 UnicodeEncodeError，被原代码误报为“管道关闭”，当时 worker 仍活着，因而 exitCode=null、stderr 为空；同一回答也使报告编码失败。只设置 PYTHONIOENCODING 不能修复旧冻结版。

e 已明确按 UTF-8 读取输入管道；无效编码报 E_ANSWER，可重新回答。私有 JSONL 统一 ASCII 转义；报告用可逆转义保存异常 Unicode。ZIP 失败时独立尝试写脱敏 session/actions/events/evidence JSON，先尝试报告目录，再尝试会话目录，路径为 reportError.diagnosticsPath；两处均无法写入时返回 diagnosticsError。真实 worker 退出错误在停止后补齐最终诊断。

## 指定产物与已完成验证

使用 `dist/OneShot-Lite-prototype-20261101-e/`，同名 ZIP 为 **50,782,601 bytes**，SHA256：

```text
a7b5ac742289f1b9edabe9401083c4c89e1cc79c3e578a4e3248e4f09eb5c101
```

不要用旧 c/d 或 INCOMPLETE 目录。自动回归为 **320 passed / 2 skipped，26.03s**，跳过为符号链接权限。冻结构建已实测 schema、两种 computerUse 的实际 prepare、默认假引擎、实际 stdin 中文/emoji 回放和错误编码后重答。Codex 另用 e 的真实模型/冻结 worker，在 198 字符 work 路径下，实际通过 stdin 中文+emoji 问答、文件写入/读回/完成，共 4 轮 done，报告成功，清理无警告。

上述非桌面验证不能替代本轮实际记事本观察。证据入口：`.runtime/executor/reports/qa-encoding-fix-20261101/results.json`。

## 本轮必测：长工作路径下的真实记事本

在独立 PowerShell 进程中，从仓库根准备：

```powershell
Set-Location -LiteralPath '<仓库根目录>'
$checkRun = Join-Path (Get-Location).Path ('.runtime\deepseek-check\qa-fixed-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $checkRun -ErrorAction Stop | Out-Null
$coreTemp = Join-Path (Get-Location).Path ('.runtime\executor-checktmp\e-' + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $coreTemp -ErrorAction Stop | Out-Null
$env:TEMP = $coreTemp
$env:TMP = $coreTemp
$paddingLength = 160 - $checkRun.Length - 6
if ($paddingLength -lt 1) { throw '检查根路径太长，请记录原路径，不启动任务。' }
$longRuns = Join-Path $checkRun ('runs-' + ('x' * $paddingLength))
$exe = Join-Path (Get-Location).Path 'dist\OneShot-Lite-prototype-20261101-e\OneShotExecutor.exe'
$package = Join-Path (Get-Location).Path '.runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip'
& $exe --engine windows-use --package $package --output-dir (Join-Path $checkRun 'reports') --run-dir $longRuns
```

TEMP/TMP 只属于本次检查进程，不改用户或系统环境。`longRuns` 为 160 字符，实际工作子目录约 198 字符。保持 stdin 打开的交互终端或持久驱动，不传 `--answer`。等待 ask_tool 时，先观察/截图/读回本次记事本，与 `.runtime/executor/acceptance/e2-notepad-20261101/acceptance.json` 的 marker 对照；然后发送一条包含中文的纯文本确认，例如“已核对，中文完全一致，继续完成。”，不要替产品输入或保存文档。

若使用 .NET ProcessStartInfo 驱动，明确写 UTF-8 字节；本机 Windows PowerShell 5.1 没有 StandardInputEncoding 属性。已有 `$p` 子进程且 RedirectStandardInput=true 时，观察完成后发送：

```powershell
$utf8 = New-Object System.Text.UTF8Encoding($false)
$reply = '已核对，中文完全一致，继续完成。'
$replyBytes = $utf8.GetBytes($reply + "`n")
$p.StandardInput.BaseStream.Write($replyBytes, 0, $replyBytes.Length)
$p.StandardInput.BaseStream.Flush()
```

不要混用 StreamWriter 和 BaseStream 写同一条回复。若把驱动保存为 .ps1，在 Windows PowerShell 5.1 下用 UTF-8 BOM 保存含中文的源码，避免脚本读取阶段先把字面量损坏。原驱动器的 Console.InputEncoding 设置在本机已能让 StreamWriter 发送 UTF-8；BaseStream 用于让字节边界更明确。

## 验收点

1. 运行的是 e 核心和同目录冻结 worker，无源码 Python 回退。
2. 记事本实际中文逐字匹配 marker；先观察再回答；报告中的 answer 文本与实际提交文本逐字一致，没有乱码或孤立代理字符。
3. 问答后正常 done/COMPLETED，退出码 0、reportError=null；不能只凭完成中文输入判整体通过。
4. ZIP 存在且可解压；index.html、summary.md、data/actions.json、data/session.json、data/session.jsonl、data/evidence.json、task.pack 均可读。JSON/JSONL 保留问答与完成事件，workerDiagnostics 正常。
5. worker/本次记事本/核心退出；工作和安装容器清理；worker 私有临时子目录清理；报告与源签名包保留。TEMP 根和 comtypes_cache 可保留，不误判为会话进程残留。
6. 从 evidence 显式核对长 workDirectory 与短 workerTemporaryDirectory；后者不超过 120 UTF-16 单元。不通过修改注册表、ACL 或全局 TEMP 绕过问题。

若失败，保留原现场和全部输出：最终 JSON、error.detail、workerDiagnostics、reportError、diagnosticsPath 指向的旁路 JSON。若 ZIP 不存在，明确记录；不要把旧报告当本次报告。若两处存储都失败，返回 diagnosticsError 原文。无需为验证旁路而故意破坏磁盘或产品文件。

## 返回报告

写 `<checkRun>/check-report.md`，逐项标记通过/失败/受阻/未验证，附命令、退出码、时间、实际窗口截图、精确文本、ZIP/旁路诊断/现场路径。不要读取或回传任何 model.key，不公开包含密钥的签名任务包。

本轮无需再检查制作端设置、源码 E2/E3。中止如另测，请另开全新检查目录，只终止本次会话。产品内截图和 Windows 事件采集仍未实现；外部截图不冒充产品证据。最终执行端 UI、正式基座、DSH 原生审批卡、干净机器、运行中 EXE 自删除和分发许可尚未通过。
