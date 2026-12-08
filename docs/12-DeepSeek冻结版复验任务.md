# DeepSeek 冻结执行端复验与设置点击定位

> 历史任务，已收到 d 版结果：长 TEMP 修复、设置点击通过；冻结 CLI 输入编码和报告出现新缺陷。后续只使用 [13-DeepSeek问答编码复验任务](13-DeepSeek问答编码复验任务.md) 指定的 e 版。本文件和原始失败证据保留。

日期：2026-11-01。只验收指定产物，不修改产品源码、系统环境变量、注册表或 ACL。使用本次新建的记事本，不操作用户原有窗口或文档，不读取/打印 model.key。

## 已确认的结论

上次复验已经确认源码 E2、E3 的真实记事本中文输入、问答、完成与清理通过，不必重复跑它们。精简冻结 c 版的两次失败也成立；原报告第 7 节“未执行”与第 6 节冲突，是记录残留，不能覆盖失败证据。

Codex 的独立矩阵已定位 c 版失败根因：worker TEMP 长约 224 字符时，PyInstaller 在 Python 启动前报 `Failed to create parent directory structure.`，退出码 `0xFFFFFFFF`；短 TEMP 下两种 computerUse 配置都能准备成功。

新版会为 worker 选择独立短私有目录，检查目录身份和链接，退出只删除本次创建的子目录；失败报告包含阶段、退出码、限长且脱敏的 stderr。外置临时目录清理失败会使会话失败并保留现场。

本轮目标：验证新版冻结产物在原先那种长运行目录中完成真实记事本任务；再定位制作端“设置”按钮的点击情况。

## 指定冻结产物

使用 `dist/OneShot-Lite-prototype-20261101-d/` 和同名 ZIP。ZIP 为 50,773,746 bytes（约 48.42 MiB），SHA256：

```text
f37793e73741e85d74ac7b0b2af3f456b1b61084cb89dcbeb6852c8fcd7553cf
```

不要使用旧 c 版或任何 INCOMPLETE 目录。d 的 schema、长 cwd 的两种权限 prepare 探针、默认假引擎回放与清单已通过；Codex 另用 d 在 198 字符 work 路径下通过真实非 UI 模型任务，3 轮 done，临时目录清理无警告。这个结果仍不能代替本轮实际窗口验收。

先在仓库根执行两个不同层次的探针：

```powershell
Set-Location -LiteralPath '<仓库根目录>'
$checkRun = Join-Path (Get-Location).Path ('.runtime\deepseek-check\frozen-fix-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $checkRun 'core-tmp') -ErrorAction Stop | Out-Null
$env:TEMP = Join-Path $checkRun 'core-tmp'
$env:TMP = $env:TEMP
.\dist\OneShot-Lite-prototype-20261101-d\worker\OneShotWindowsUseWorker.exe --probe
.\dist\OneShot-Lite-prototype-20261101-d\worker\OneShotWindowsUseWorker.exe --prepare-probe --computer-use true
```

TEMP/TMP 只在这个检查 PowerShell 进程中生效。第一个探针检查 schema，第二个实际构造 Agent/Registry/工具并到达 ready，随后退出；两者都不调用模型、不打开窗口。不能把它们当成真实任务通过。

## 长运行目录中的真实任务

保持 stdin 打开的交互终端或持久子进程会话，执行：

```powershell
$paddingLength = [Math]::Max(1, 160 - $checkRun.Length - 6)
$longRuns = Join-Path $checkRun ('runs-' + ('x' * $paddingLength))
.\dist\OneShot-Lite-prototype-20261101-d\OneShotExecutor.exe --engine windows-use --package .runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip --output-dir (Join-Path $checkRun 'reports') --run-dir $longRuns
```

不要传 `--answer`。等待 ask_tool 时，先观察、截图并读取本次记事本文字，与 `.runtime/executor/acceptance/e2-notepad-20261101/acceptance.json` 的 marker 对照，再提交纯文本确认。产品自己负责输入，不要替它输入或保存文档。

检查：

- 实际运行的是 `dist/...-d/OneShotExecutor.exe` 和同目录 worker，无源码 Python worker 回退。
- 长 `workDirectory` 与短 `workerTemporaryDirectory` 分离；后者应在已记录的应用临时根内，本次子目录长度不超过 120 字符。
- 记事本文字逐字匹配 marker，问答恢复后 done/COMPLETED、reportError=null。
- `data/evidence.json` 中 engine=windows-use、simulated=false；worker/本次记事本退出，工作/安装容器清理、报告和源包保留，worker 私有临时目录无残留。
- 如失败，保留原现场和报告，返回 `error.detail.phase/exitCode/stderr` 与 evidence.workerDiagnostics；不要改路径、配置或环境直到它“恰好成功”。

若中止测试，应另开全新 checkRun；在 waiting_user 时中止，确认自有进程退出、报告保留、失败现场保留，worker 私有解压目录清理。不要终止用户已有的 Python/Node/记事本进程。

本轮自动化回归为 **305 passed / 2 skipped，24.85s**，跳过仍为符号链接权限。修复证据汇总在 `.runtime/executor/reports/recheck-fix-20261101/results.json`。

## 制作端“设置”点击定位

继续使用原 `dist/OneShot-Builder-portable-20261101-e/OneShot.cmd`。这次不改前端。静态检查确认按钮没有禁用条件，点击处理会先同步切页再请求后端；缺基座不能解释“完全无变化”。构建导航在尚无构建任务时隐藏，是现有设计，本轮不用伪造基座解锁它。

先实际点击“设置”，记录截图和顶栏标题。若仍无变化，打开 F12 Console，仅检查按钮及页面状态，不读取模型/签名/设置字段的值：

```javascript
var settingsButton = document.querySelector('button[data-page="settings"]');
var settingsRect = settingsButton.getBoundingClientRect();
({
  rect: settingsRect.toJSON(),
  devicePixelRatio,
  viewport: { width: innerWidth, height: innerHeight },
  disabled: settingsButton.disabled,
  hidden: settingsButton.hidden,
  hitPage: document.elementFromPoint(settingsRect.x + settingsRect.width / 2, settingsRect.y + settingsRect.height / 2)?.closest('[data-page]')?.dataset.page,
  pageLabel: document.getElementById('page-label').textContent,
  settingsVisible: !document.getElementById('page-settings').hidden
})
```

再做两个对照并分别记录结果：正常聚焦按钮后按 Enter；在 Console 执行 `settingsButton.click()`，等待请求完成后再次读取 pageLabel/settingsVisible。这些只是触发已有按钮，不修改源码。

返回实际点击、键盘、DOM click 三种结果、按钮 CSS 矩形和 DPI/viewport、命中元素及控制台异常原文。不能只凭屏幕变化百分比判定失败，也不能仅凭静态代码判通过。关闭制作端后检查壳/后端无残留。

## 报告范围

返回 `<checkRun>/check-report.md`，逐项写通过/失败/受阻/未验证，附命令、退出码、脱敏错误原文、截图和产物路径。产品内截图/Windows 事件采集仍未实现；外部验收截图不冒充产品自动证据。HTML/Markdown 已压缩重复的原生事件正文，完整 JSON/JSONL 仍保留。

本轮不代表干净机器、最终执行端 UI、DSH 原生审批卡、EXE 自删除或正式分发许可已经通过。失败如实返回，由 Codex 继续修复。
