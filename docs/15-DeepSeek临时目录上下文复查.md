# DeepSeek：冻结 f 版临时目录上下文复查

日期：2026-11-01。本轮只核对新增工作路径证据、临时目录分配上下文和安全回退，不重做记事本 UI、源码 E2/E3 或制作端设置验收。不修改产品源码、UI、ACL、注册表、全局环境变量或候选顺序；不覆盖 e 版产物、旧验收报告或现场。不读取、打印或回传 model.key，不公开分享带密钥的签名验收包。

## 已确认的边界

e 版真实记事本、中文问答、报告和清理已经通过，原两条 P0 关闭。e 的 ZIP SHA256 仍为 `a7b5ac742289f1b9edabe9401083c4c89e1cc79c3e578a4e3248e4f09eb5c101`，不覆盖它。

当前源码和 f 冻结版都已实际记录：临时目录由父执行器在 `_spawn_owned()` 之前选择和创建，因此 `workerTemporaryAllocator` 的正确归属是父 executor，当时 `workerStarted=false`。同一 Windows 账户的两个进程也可能有不同完整性级别或模拟令牌，不能仅凭账户名推断访问权限相同。

Codex 当前执行上下文已独立复现：父 Python、父 PowerShell 和实际协议 worker 为 Low integrity（`S-1-16-4096`），`mandatoryPolicy=3` 包含 NO_WRITE_UP；AppData/OneShot 无显式标签，默认 Medium，而工作区明确为 Low。当前 `createRoot` 的 WinError 5 与 MIC 禁止向上写入一致；用户 FullControl DACL 不会覆盖此规则。普通同账号上下文能创建 probe 与这个结果并不冲突。

**17:14 的旧 e 运行没有令牌和操作快照，历史原因仍待复查，不能把当前结果当成当时的直接证据。** 本轮不改 AppData 优先顺序，也不通过提权、修改标签或 ACL 来让测试成功。

## 指定产物及已有结果

使用 `dist/OneShot-Lite-prototype-20261101-f/` 和同名 ZIP：

- ZIP：**50,787,416 bytes**。
- SHA256：`543411afb66db437e5e83706c9c6d23842d757658e0acadad7e697c70a635eb9`。
- 核心：`dist/OneShot-Lite-prototype-20261101-f/OneShotExecutor.exe`。
- worker：同目录 `worker/OneShotWindowsUseWorker.exe`，不得回退源码 Python worker。

Codex 已用 f、真实模型和下述专用签名包完成非 UI 验收：stdin 中文/emoji 问答、文件写入和读回，共 4 轮 done；work 为 198 UTF-16 单元、worker TEMP 为 88，新增字段正确，报告与清理正常。证据：`.runtime/executor/reports/appdata-context-20261101/frozen-f-qa/results.json`。这只是该次执行结果，不代替本轮独立上下文对照。

## 一、在检查上下文运行 f

在**新启动的子 PowerShell** 中执行，环境设置仅保留在这个进程及其子进程内。不要调用 `SetEnvironmentVariable(..., User/Machine)`。在仓库根准备独立证据目录和短的可写 core TEMP：

```powershell
Set-Location -LiteralPath '<仓库根目录>'
$checkRun = Join-Path (Get-Location).Path ('.runtime\deepseek-check\ctx-f-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $checkRun -ErrorAction Stop | Out-Null
$coreTemp = Join-Path (Get-Location).Path ('.runtime\executor-checktmp\f-' + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $coreTemp -ErrorAction Stop | Out-Null
$env:TEMP = $coreTemp
$env:TMP = $coreTemp
$paddingLength = 160 - $checkRun.Length - 6
if ($paddingLength -lt 1) { throw '检查根路径太长；记录原路径，不启动任务。' }
$longRuns = Join-Path $checkRun ('runs-' + ('x' * $paddingLength))
$exe = Join-Path (Get-Location).Path 'dist\OneShot-Lite-prototype-20261101-f\OneShotExecutor.exe'
$package = Join-Path (Get-Location).Path '.runtime\executor\acceptance\e2-qa-utf8-20261101\OneShot-E2-workspace.zip'
& $exe --engine windows-use --package $package --output-dir (Join-Path $checkRun 'reports') --run-dir $longRuns
```

`longRuns.Length` 应为 160；实际会话 work 路径应为 198 个 UTF-16 单元。记录完整命令、实际长度、退出码和最终 JSON。这里的签名任务只允许会话输出区文件操作，不访问桌面；第一步会提问。保持 stdin 打开，不传 `--answer`，收到提问后回复一条中文纯文本，例如“确认继续，仅操作会话输出区。”，不替模型写文件。

如果用持久 .NET ProcessStartInfo 驱动子进程，设置 `UseShellExecute=false`、`RedirectStandardInput=true`，用 BaseStream 明确发送 UTF-8 字节。**Windows PowerShell 5.1 的 .NET Framework 没有 StandardInputEncoding 属性**。已有 `$p` 子进程时：

```powershell
$utf8 = New-Object System.Text.UTF8Encoding($false)
$reply = '确认继续，仅操作会话输出区。'
$bytes = $utf8.GetBytes($reply + "`n")
$p.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
$p.StandardInput.BaseStream.Flush()
```

不要混用 StreamWriter 和 BaseStream 写同一条回复。含中文的 .ps1 在 Windows PowerShell 5.1 下以 UTF-8 BOM 保存。只改本次进程的 TEMP/TMP，不给模型密钥添加任何环境变量。

## 二、核对报告里的分配上下文

从本次 ZIP 读取 `data/evidence.json`、`data/session.json`、`data/session.jsonl` 和 `data/actions.json`，不要拿旧报告补齐字段：

1. `evidence.workDirectory` 与 `session.cleanup.workDirectory` 相等；`workDirectoryUtf16Units` 为实际 UTF-16 单元数（本例 198）。
2. `workerTemporaryDirectory` 与 work 分离，不超过 120 个 UTF-16 单元；记录选中的根和实际长度。不要仅凭“临时目录看起来短”判通过。
3. `workerTemporaryAllocator.processRole=executor`、PID 是本次父核心 PID、`workerStarted=false`。这是分配发生时的快照，不表示会话后来没有启动 worker；后者另有 workerPid 和引擎事件佐证。
4. 保存 `tokenSource`、`userSid`、`integritySid`、`mandatoryPolicy`、`restricted`、`restrictedSids`、`appContainer`、`elevated`。若有 `contextError`，如实返回，不能把查询失败当成普通 Medium 令牌。
5. 对失败候选保存 `workerTemporaryAttempts` 的 `operation`、`failurePath`、`winerror` 和 `temporaryRoot`。`createRoot` 是父目录创建阶段，`createPrivateDirectory` 是本次子目录创建阶段，其他阶段按实际值记录。**不要预设一定出现 WinError 5**：若 AppData 首次选择成功，也是真实有效结果。
6. 中文 answer 与提交文本精确匹配；`engine=windows-use`、`simulated=false`；实际文件 write/read 记录与 `.runtime/executor/acceptance/e2-qa-utf8-20261101/acceptance.json` 的 marker 一致；最终 exit 0、done/COMPLETED、reportError=null。记录实测轮数，不把探针或 FakeEngine 当真实任务。
7. worker 退出正常；worker 私有 TEMP、work/install 删除，报告和源包保留。空 `runs/<sessionId>/` 容器按现有设计保留，不再算清理缺陷。

## 三、同账号普通上下文对照

如能取得**用户手工启动的普通 PowerShell**，在该进程中再读取有效令牌并做唯一子目录 probe。它必须与上节 DeepSeek/工具启动的检查上下文明确分开。不能把同一工具再次启动的 shell 直接称为“普通用户上下文”，也不要提权或绕开限制来制造成功结果。

仓库已有只读 token 查询及可逆私有探针，可在普通 shell 的仓库根执行以下单个 Python 进程。该进程内同时读取自身 token、ACL，并尝试唯一 probe，因此不会用另一个进程的用户名代替实际 token。它只清理自己新建的探针和自己首次创建且仍为空的 tmp 根，不改现有权限：

```powershell
.\tests\.venv\Scripts\python.exe -B -c "import sys,json; sys.path.insert(0,'.runtime/executor/reports/appdata-context-20261101'); from context_probe import collect; print(json.dumps(collect('ordinary-user-shell'),ensure_ascii=True,indent=2))"
```

把输出保存到本次新建检查目录的 `ordinary-context.json`，不要覆盖 `.runtime/executor/reports/appdata-context-20261101/` 下的既有结果。只有确实在普通 shell 执行时才使用 `ordinary-user-shell` 标签；否则标记该对照为未验证。

比较普通样本与 f 报告中的 `userSid`、`integritySid`、模拟/进程 token 来源及 restricted 标志，不只比较账户名。普通 shell 里的探针若成功，同时记录该样本 token；若失败，返回具体 operation/WinError。目录 ACL 的 DACL FullControl 与 MIC mandatory label 是两层检查，不能据其一断定全部写权限。

如需要核对 mandatory label，可在同一上下文只读调用已有辅助函数，保存新输出而不运行会覆盖/拒绝已有文件的旧脚本主入口：

```powershell
.\tests\.venv\Scripts\python.exe -B -c "import sys,json,os; from pathlib import Path; sys.path.insert(0,'.runtime/executor/reports/appdata-context-20261101'); from inspect_labels import label; paths=[Path(os.environ['LOCALAPPDATA'])/'OneShot',Path.cwd()/'.runtime']; print(json.dumps([label(p) for p in paths],ensure_ascii=True,indent=2))"
```

没有显式 mandatory label 通常按默认 Medium 处理；Low + NO_WRITE_UP 的样本与其写入失败相符。即使本轮证据如此，也只能解释捕获了快照的本轮，**旧 e 的 17:14 失败仍无当时快照，不补写为已证实根因**。

## 返回结果

写 `<checkRun>/check-report.md`，附产物 SHA256、命令、退出码、报告路径、上述新增字段、失败操作及两种上下文对照。每项区分通过/失败/受阻/未验证。若运行失败，保留现场和 ZIP；ZIP 失败则返回 `reportError.diagnosticsPath` 对应的脱敏旁路 JSON 或 `diagnosticsError`，不要改路径/权限直到它恰好成功。

本轮不需要全套 GUI 回归、记事本截图或再次验收已通过的 e；不把普通账号名相同当成 token 相同，不把当前 Low 上下文解释追溯成旧 e 的事实。最终执行 UI/基座、干净机器、自删除、DSH 发布和许可仍属于后续工作。
