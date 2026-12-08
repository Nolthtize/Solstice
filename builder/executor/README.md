# 执行会话核心与引擎适配器

当前范围：共用 Python 核心和 FakeEngine、首版真实 Windows-Use/DSH 适配器、精简 CLI 冻结原型，以及已接入 JSONL 桥的接收端 UI。两个源码适配器的经典记事本实测已通过；2026-11-02 接收端以 FakeEngine 完成真实 WebView2 与冻结后端联调，不能据此认定真实模型 GUI、正式基座或完整发布已验收。DSH 原生审批卡仍未接入。demo 包中的 OneShot.exe 是占位文件，不会启动。

2026-11-01 已取消工作交接，由 Codex 继续开发。E1 后续修复、E2 适配器和专用包见下文；历史交接报告保留作阶段快照，不能覆盖最新状态。

## 接收端 UI 与 JSONL 桥

接收端现按 `docs/18-接收端UI交付说明.md`、17 号文案与 `docs/mockups/29号-文案修订/` 接入授权、状态、问答、暂停/继续、停止与报告流程。授权浮层仅覆盖自身窗口；同意后在同一窗口运行，拒绝不启动执行会话。制作端四页和已验收的 CLI h 包保持原样。

`python -B -m builder.executor.receiver --package <ZIP或目录> --engine auto|fake|windows-use|dsh --run-dir <目录> --output-dir <目录>` 提供接收端专用 UTF-8 JSONL 传输。默认 `auto` 根据已验签任务的版本选择真实引擎，FakeEngine 仅在显式选择时使用。`preview` 验签与检查能力，只返回授权展示所需字段；只有 `start` 后才创建工作/安装目录，执行时重新校验并固定用户预览过的任务摘要。包路径与引擎由宿主指定，网页不能用 RPC 修改。

方法包括 `preview/start/answer/pause/resume/cancel/status/shutdown`；推送包括已脱敏会话事件、状态快照与收尾完成结果。问题只允许一个挂起，拒绝空白回答，不把关闭输入管道伪造成回答。接收端桥的 stdin EOF 或输出通道断开会主动按 `USER_CANCELLED` 中止并等待报告与清理；这是一项断连策略，不能证明用户主动点击了停止。它与旧 CLI 等待读取回答时处理 EOF 的时机不同。

接收端已作为精简版 / 标准版制作基座接通制作端，默认按任务选择 Windows-Use / DSH。冻结标准版只查找随包 runtime/dsh 内的 Node、worker 与 runtime，不依赖接收方 PATH 或开发目录；全能版不可用。当前真实 WebView2、冻结后端与制作签包的联通验证使用显式 FakeEngine，不调用真实模型或操作桌面；此前 h 记事本验收覆盖 CLI 切片。真实模型 GUI、干净机器和正式分发仍待独立验收，入口与证据见 docs/21-制作端与执行端联通.md。

## E2 真实 Windows-Use

运行依赖与探针：

```powershell
.\builder\executor\adapters\setup-windows-use.cmd
.\builder\executor\adapters\probe-windows-use.cmd
```

用已交付的记事本专用签名包进行交互验收（保持 stdin 打开；不要自动回答，先观察/截图再确认）：

```powershell
.\tests\.venv\Scripts\python.exe -B -m builder.executor --engine windows-use --package .runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip --output-dir .runtime\executor\reports\notepad-manual
```

默认真实引擎专用环境 `.runtime/executor-env/Scripts/python.exe`，可用 `--engine-python` 指定；真实适配器目前只接受 lite 包。未传 `--engine` 仍默认 FakeEngine，避免意外执行桌面任务。

适配器锁定 windows-use 0.8.1，41 个最小运行包均有版本/官方哈希锁；完整说明见 `adapters/WINDOWS_USE.md`。默认上游根包会急切加载所有供应商和不受限默认工具，本适配器跳过这些初始化器，实际加载 Agent/Registry/ChatOpenAI 并用受限工具替代。因此普通 `import windows_use` 和全发行版 pip check 不是该精简配置的验收入口，应使用实际 worker 的 probe。Pillow、Pydantic、pywin32 等实际运行依赖必须完整。

真实模型+Agent 已通过无桌面权限的文件写入/读回/完成、问答继续、用户中止、deadline 和 maxRounds；报告在 `.runtime/executor/reports/e2-workspace-20261101/`，异常场景在 `.runtime/executor/acceptance/real-agent-check-5f2bbb84/`。deadline 使用受控时钟。DeepSeek 11 月 1 日复验已确认真实记事本中文标记、问答挂起/恢复、完成及进程/容器清理，E2 共 4 轮。

UI 白名单仅新启动的经典 Notepad 单个 Edit 控件，菜单/对话框/全局键鼠和任意 Shell 均拒绝；上下文只读绑定文档。现代 Store 记事本、其他应用、真实截图/系统事件采集尚未开放。完成时终止自有 Job，测试记事本会关闭，所以必须在 ask_tool 等待期间检查。

桌面须解锁且可交互，执行期间不要让其他窗口覆盖会话记事本。绑定后产品对本次记事本调用 ShowWindow(SW_RESTORE)、SetForegroundWindow，最多 3 次请求并验证实际前台根；失败以 E_ENGINE / detail.uiTarget.reason=NOTEPAD_FOREGROUND_FAILED 明确报告“无法置前”。恢复后重新取得编辑区坐标。Windows 可能拒绝激活，产品不通过全局输入或绕过系统规则强抢前台；后续 type/click 仍逐次验证 WindowFromPoint，遮挡时报 NOTEPAD_POINT_OCCLUDED，同进程非编辑区（含独立菜单/对话框）报 NOTEPAD_NON_DOCUMENT_TARGET。

诊断保留命中的 hwnd/PID 和脱敏进程 basename，不读取无关窗口标题、正文或完整进程路径。上游会把工具异常转成字符串，worker 另行保存结构化 uiTarget，使最终 error.detail、actions 和 evidence 能核对，同时保留 phase/exitCode/stderr。DeepSeek 的 f×3/e×1 同环境 A/B 显示遮挡，不支持 f 回归；随后 h 在相同桌面环境下实测通过，置前修复有效，见文档 14 第十三节。文档 16 保留为本次验收任务快照，不再要求重复。

专用验收包生成工具：`python -m builder.executor.acceptance --output-dir <全新目录> --model-package <明确指定的已签名模型来源包>`。它仅借用已验证的模型设置/密钥，不执行来源包目标，私钥只在内存。`--mode workspace` 生成不访问桌面的真实 Agent 自检任务；`--ask-user` 增加前置提问；`--max-rounds 1` 生成轮次耗尽场景。验收包含模型密钥，不公开分享。

独立短请求检查：`python -m builder.executor.model_probe --package <签名包> --output <结果JSON>`。只发送固定短消息到任务指定的模型地址，先验签、不访问桌面、不执行任务目标，供应商错误响应体不写日志。

## E3 真实 DSH

源码入口：

```powershell
node builder\executor\adapters\dsh_worker.mjs --probe --runtime-root .runtime\dsh-executor\runtime
.\tests\.venv\Scripts\python.exe -B -m builder.executor --engine dsh --package .runtime\executor\acceptance\e3-notepad-20261101\OneShot-E3-notepad.zip --output-dir .runtime\executor\reports\dsh-manual
```

可用 `--engine-node <node.exe>`、`--dsh-runtime <目录>` 指定主机选择的运行时。任务包不能控制这两个参数。当前 DSH 0.2.1-rc.3 官方研究运行目录来自本机安装 ASAR 的只读复制，共 425,053,132 bytes；它尚未裁剪为正式分发包，不承诺标准版最终体积。

实际加载官方 SDK JSON-RPC、session、agent、goal 与 goal-round-driver，显式组合受限工具，不启动 CLI profile 或读取既有用户会话/配置。每个实际模型步都要获得核心 step 的许可；自动续作也不能绕过 maxRounds。系统写入可使用有界 PowerShell；`workspace_file` 仅操作会话 output；computerUse 为 true 时开放经典记事本的 `notepad_document`，以及可枚举窗口、读取 UI Automation 树、按控件名称/自动化 ID 调用、坐标点击和发送按键的通用 `windows_ui`。`ask` 是 OneShot 自定义工具，经核心问答，不是原生 DSH 审批卡。

DSH 使用官方支持的内存 session，核心是唯一报告/JSONL 持久化方。原生 JSONL backend 的长 cwd 文件夹名在本机曾造成清理失败，也会绕开核心脱敏，现不加载；原诊断报告保留，修复版真实模型报告在 `.runtime/executor/reports/e3-workspace-fixed-20261101/`：4 轮 done、中文写入读回、问答继续、工作及安装容器清理，无警告。完整模型 block 在进入工具前脱敏，取消时也增量保留已发生事件和文件变更。

DSH 定向测试 26 项通过，使用真实 SDK 和本地 HTTP 模型替身，覆盖许可门控、自动续作、中止、超时、工具越界、密钥回显及同轮写文件后提问再取消。DeepSeek 已按 `docs/11-DeepSeek复验任务.md` 实测真实记事本 open/write/read、ask、finish_goal 共 5 轮，中文 marker 逐字一致，Node/记事本和会话容器已清理。证据在 `.runtime/deepseek-check/recheck-20261101-154857-ae3d0eb8e3094b76959feb0fd8ca9878/`。

## 精简执行端 CLI 打包原型

当前验收基线 `dist/OneShot-Lite-prototype-20261101-h.zip` 为 50,790,462 bytes，已验收的 e ZIP（50,782,601 bytes）及 f/g 保留原字节。h 的验收范围是受限经典记事本 CLI 切片，未扩展到最终执行 UI/正式基座。包内包含核心 exe、独立 Windows-Use worker exe 和原始许可证，不含任务/密钥/前端/DSH。冻结核心按固定相对位置发现 worker，保持私有管道、受限环境和 Windows Job 所有权。进程先挂起再入 Job，正常完成等待 bootloader 清理；取消则杀自有树，再检查身份后清理私有 TEMP。

真实冻结链路已通过非 UI Agent 的 3 轮中文文件写入/读回/完成，无清理警告、无临时解压残留；证据在 `.runtime/executor/reports/frozen-windows-use-check-20261101.json`。本机默认系统 TEMP 曾报 `Could not create temporary directory!`，验证使用仅当前进程的新建可写 TEMP。复验文档给出原文与命令；没有修改系统环境/ACL。

后续 DeepSeek 长运行目录实测发现 c 版 prepare 确定性退出，不能把上述短目录通过推广到所有目录。独立矩阵已定位：worker TEMP 长度约 224 字符时，PyInstaller 在进入 Python 前报 `Failed to create parent directory structure.`，退出码 `0xFFFFFFFF`；短 TEMP 的两种 computerUse 配置均可准备。d 已使用独立短私有 TEMP，并在失败报告保留已脱敏 stderr/退出码/阶段。旧 c 包和原复验报告保留作诊断。

d 真实模型非 UI 补验通过，但外部记事本问答后失败并丢失 ZIP。独立冻结对照确认：d 的 stdout 是 UTF-8、stdin 却仍按 GBK/surrogateescape 解码；验收驱动实际发送 UTF-8，产品错解后在发送和报告处均编码失败。e 明确按 UTF-8 读取输入，拒绝非法字节并允许重新回复；JSONL 转义保护诊断，报告保存异常 Unicode，真正管道退出在 stop 后更新最终诊断。

e 实际冻结模型补验：work 路径 198 字符，通过 stdin 接收中文和 emoji 回答，4 轮完成 ask→写文件→读回→done；报告中的回答逐字一致，worker 自然退出、stderr 空、工作/安装容器和 88 UTF-16 单元的私有 TEMP 清理无警告。证据在 `.runtime/executor/reports/qa-encoding-fix-20261101/results.json`。冻结构建还验证正常 UTF-8 和非法编码后重答两条真实 stdin 路径；`--answer` 绕过 stdin，不能代替这些检查。

`worker/...exe --prepare-probe --computer-use true|false` 实际构造 Agent 后退出，与仅检查 schema 的 `--probe` 区分；均不调用模型或打开窗口。DeepSeek 已完成 e 的真实记事本复验，160 字符 run / 198 字符 work 下中文标记与回答逐字一致，4 轮 done、报告正常、worker/记事本和 work/install/私有 TEMP 清理通过。原两条 P0 未复现，详见 `docs/14-DeepSeek-e版中文问答复验报告.md`。制作端设置也已三种触发确认通过。

f 已合入核心提供的 `evidence.workDirectory` 和 `workDirectoryUtf16Units`，使 evidence 可直接核对长工作路径与短 worker TEMP；ZIP 失败的旁路 JSON 也包含这些字段。e 的 `data/session.json.cleanup.workDirectory` 本来已保留工作路径，已验收 e 产物保持原哈希。

临时目录由父执行器在启动 worker 前分配。f 新增 `workerTemporaryAllocator`，记录该实际调用者的角色/PID、有效线程或进程令牌、用户 SID、integrity SID、mandatoryPolicy 和受限状态；每次候选异常含 `operation`、`failurePath`、errno/winerror。诊断失败不阻塞安全选址，不修改权限、令牌或候选顺序。本次父执行器和实际协议 worker 为 Low integrity、mandatoryPolicy=3、restricted=false，AppData 无显式标签而默认 Medium；本次 createRoot 的 WinError 5 符合 MIC 禁止向上写入。旧 e 启动未采集令牌，历史原因仍待复查，同账户普通终端创建成功不能证明两次有效令牌相同。调查证据在 `.runtime/executor/reports/appdata-context-20261101/`。

f 已用冻结核心和同目录冻结 worker、真实模型及 UTF-8 stdin 完成非桌面问答→写入→读回→完成，共 4 轮 done/COMPLETED，报告无错；evidence 自证 work=198、worker TEMP=88 UTF-16 单元，新分配诊断存在，进程和自有内容目录已清理。证据在该目录 `frozen-f-qa/results.json`；独立复查任务见 `docs/15-DeepSeek临时目录上下文复查.md`，不以此替代桌面或干净机器验收。

DeepSeek 后续实测 e 在 waiting_user 关闭 stdin，cancelled/USER_CANCELLED、exit 1，报告与现场保留、无 answer，自有进程和私有 TEMP 清理正常；旧 e 的会话 rounds=3、适配器 rounds=2 是开始数与完整返回数的差异。g 在核心报告边界统一 rounds，并以 engineCompletedRounds 保存后者；正常 ZIP、旁路和坏 evidence 同样使用核心计数。g 冻结 EOF smoke 通过；真实模型无桌面第一轮提问后 EOF，报告 rounds=1 / engineCompletedRounds=0，状态和清理正常。证据在 `.runtime/executor/reports/abort-rounds-20261101/frozen-g-abort/results.json`。未将此称作新的记事本实测。

h 已合入绑定后恢复/置前、3 次实际前台根验证，以及遮挡与非文档区域的分场景结构化诊断；冻结 schema、两种 computerUse 实际 prepare、UTF-8/非法字节重答和 EOF 中止 smoke 通过。DeepSeek 随后在相同遮挡环境下实测 h 4 轮 done/COMPLETED、exit 0、reportError=null，中文 marker 与回答精确，报告 12,993 bytes、8 文件、无孤立 surrogate，work=198/worker TEMP=88 UTF-16 单元，进程和内容目录正常清理。`notepadForeground` 记录首次请求已验证 foregroundRoot=boundRoot。h 成为当前受限 CLI 切片的验收基线；f×3/e×1 的失败与 e 的成功历史均保留。外部证据现场 `.runtime/deepseek-check/qa-h-20261101-205507-c4ad280e6c12442bb3fe437c691b5a55/`；核对索引 `.runtime/executor/reports/h-acceptance-20261101.json`。原构建索引 `notepad-foreground-20261101/results.json` 保留为当时待验快照，不覆盖。

该包仍需命令行参数，不是最终双击执行基座；GUI、无 Python 的干净机器、运行中 EXE 自删除和发布者签名尚未验收。Windows-Use 本体 MIT，但实际闭包含 fuzzywuzzy GPLv2、Levenshtein GPL-2.0-or-later，保留原许可且需确认正式分发方案。

## 运行 demo

在仓库根目录执行（现有测试虚拟环境已含 cryptography）：

```powershell
.\tests\.venv\Scripts\python.exe -B -m builder.executor --package tests\demo\orders\OneShot-standard-T-20261029-001.zip --answer "继续"
```

省略 `--answer` 时，在控制台输入纯文本回答；Ctrl+C 中止。也可传入已解压的 `OneShot` 目录。ZIP 会解压到本次新建的隔离安装容器，源 ZIP、源目录和仓库源码始终保留。

等待回答时，stdin EOF（包括驱动器意外关闭输入管道）按 `USER_CANCELLED` 中止，退出码为 1；这表示输入已断开，不足以证明用户主动点击了中止。它不归为引擎错误，不生成 answer 事件；报告与 work/install 现场保留，自有 worker/应用终止，worker 私有 TEMP 清理。关闭 stdin 在下一次读取回答时生效，不能替代运行中主动取消。DeepSeek 已实测冻结 e 的 waiting_user→EOF 中止通过，见文档 14 第十一节。

默认报告：`.runtime/executor/reports/OneShot-report-T-20261029-001.zip`。
可用 `--output-dir` 指定报告目录、`--run-dir` 指定会话现场父目录。相同任务 ID 的报告在成功写完后原子替换旧报告；要保留多次运行记录，使用不同输出目录。

成功后删除工作目录，进程退出回调清理自有安装容器；失败/中止保留现场。报告在清理目录之外，始终保留。CLI 的最终 JSON 包含状态、原因、报告路径和清理状态。

## 目录与接口

```text
builder/executor/
  __init__.py        对外导出 Session / TaskLoader / EngineAdapter / FakeEngine
  __main__.py        fake/windows-use/dsh 控制台入口
  receiver.py        授权门控、预览验签、接收端 JSONL 请求与状态推送
  acceptance.py      仅借用已验签模型配置，生成专用 E2/E3 签名包
  model_probe.py     独立固定短模型请求
  adapters/          Windows-Use/DSH 私有 worker、依赖锁和探针
  errors.py         稳定错误码
  loader.py         只读加载、逐文件 SHA256/大小、Ed25519、版本与能力校验
  engine.py         Event、EngineAdapter 协议、脚本式 FakeEngine
  session.py        状态机、问答、截止时间、轮次限制、中止、报告编排
  report.py         离线 HTML、Markdown、结构化记录、原子 ZIP
  diagnostics.py    ZIP 失败后的独立脱敏旁路 JSON
  cleanup.py        工作目录所有权、安装容器所有权、退出清理与锁定项兜底
  package.py        CLI 安全解包（路径、重复项、链接与大小限制）
```

除标准库外，会话核心只依赖已有的 `cryptography`，不依赖制作端 API。Windows-Use 适配器在独立子进程环境加载其依赖；FakeEngine 回归不要求安装真实引擎。

```python
from pathlib import Path
from builder.executor import FakeEngine, Session, TaskLoader

session = Session(
    Path("已解压的/OneShot"), FakeEngine(),
    work_dir=Path("新建会话/work"),
    report_path=Path("reports/OneShot-report-T-20261029-001.zip"),
    loader=TaskLoader(),
).start()
# status() 取得 state / pendingQuestion；answer(id, text) 回复；cancel() 中止。
# pause()/resume() 控制下一轮许可；status() 区分 pauseRequested 与 paused。
# 订阅 on_event 可接收已脱敏的状态、思考、工具、问答、完成事件。
result = session.wait()
```

`run()` 是同步入口，`start()/wait(timeout)` 是后台入口；同一 Session 只能启动一次。`wait()` 等到报告/清理收尾结束才返回；超时仅表示调用方等待时间已到，不会自行中止会话。

EngineAdapter：`prepare(goal, tools, allow)`、`step()`、注入的 `ask(question)`、`answer(text)`、`stop(reason)`、`evidence()`。tools 中的 model/context/diagnostics 与任务指令均来自已验签任务；apiKey 单独提供，不进入日志。FakeEngine 按思考→模拟工具→提问→完成回放，不调用网络、命令或文件操作工具。

## 状态和限制

- `idle → preparing → running ↔ waiting_user → finishing → done/failed/cancelled`。验证失败从 preparing 进入 finishing/failed，引擎不会启动。
- `deadlineMinutes` 使用单调时钟，从会话开始计算，覆盖加载耗时、准备、单步、等待回答；失败原因 `TIMEOUT`。
- `pause()` 为协作式暂停：当前引擎调用可以完成，核心在下一次 `step()` 前阻塞；已经收到的回答也要等待继续后才释放给引擎。`pauseRequested` 表示已请求，`paused` 表示已到达暂停边界，不强行挂起线程或 worker。暂停期间 deadline 仍计时，超时与中止可以唤醒暂停并正常收尾；`resume()` 继续授予执行许可。
- 每次 `step()` 计一轮；最后允许的一轮返回 done 仍成功，否则耗尽后 `MAX_ROUNDS`。这些限制只能来自签名任务，CLI 不覆盖。
- 报告中的 `rounds`（最终 JSON、summary、session、evidence）统一为核心已开始调用的 step 数，包含提问中或执行中被中断的最后一轮。适配器若提供已返回完整结果的轮数，单独保存为 `engineCompletedRounds`；中途取消时两者可以不同，例如开始 3 轮、完整返回 2 轮。这不改变 maxRounds 的约束。
- 问题只允许一个挂起，回答为纯文本；默认 600 秒未回答记录 skipped，并向引擎返回空文本。会话截止时间优先于问题跳过。
- CLI 输入管道使用严格 UTF-8。非法字节或 API 中的孤立 surrogate 返回 E_ANSWER，不进入答案事件或模型，可重答；控制台断开时先中止并等待自有会话退出。PS5 驱动可用 StandardInput.BaseStream 发送 UTF-8 字节，不依赖本机缺失的 StandardInputEncoding 属性。
- 中止为 `USER_CANCELLED`，先等待 `stop()` 回滚及当前引擎调用返回，再进入终态和清理。适配器必须支持跨线程 stop，及时释放 prepare/step/answer；不强杀 Python 线程。E1 的 FakeEngine 满足此约定。
- `systemWrite`、`irreversible`、全能版在执行端拒绝；computerUse 要求执行器显式声明 `computer_ui` 能力。能力不从包内 base.json 自报值取得。
- 加载错误沿用 08 文档：`E_PACK_INVALID`、`E_PACK_TAMPERED`、`E_PACK_UNTRUSTED`、`E_PACK_VERSION`、`E_CAPABILITY`。引擎/回滚异常为 `E_ENGINE`/`E_ENGINE_STOP`；报告问题单独以 `reportError.code=E_REPORT` 返回，并附保存路径，继续完成清理。

## 报告与清理

报告含 `index.html`、`summary.md`、`data/actions.json`、`data/session.jsonl`、`task.pack`，另含 `data/session.json`、`data/evidence.json`、仅列头的 `data/events.csv` 和空 `shots/`。当前所有引擎均未实现产品内截图或 Windows 系统事件采集；DeepSeek 的验收截图是外部观测，未自动收入产品报告。未产生隔离文件，因此无 restore.ps1。原始 task.pack 按字节复制；加载失败且原文不可读、非法或含内联凭据时省略。model.key、签名私钥不复制；引擎事件、证据和错误会脱敏；HTML/Markdown 中的动态文本不能执行代码。

可读 HTML/Markdown 以事件条数和数据文件位置替代重复的原生事件正文，原始 JSON/JSONL 全量保留。用同一份 E3 实测报告重新排版的副本，HTML 从 205,574 降到 24,008 bytes，Markdown 从 174,575 降到 18,580 bytes；原报告未修改，副本不代表又执行了一次任务。

异常 Unicode 在可读文本显示为 `\udcae` 等转义，在 JSON/JSONL 可逆保留；正常中文和 emoji 不变，task.pack 原始字节不变。ZIP 生成失败后尝试单独保存已脱敏 session/actions/events/evidence JSON，先报告目录、再会话目录；返回 reportError.diagnosticsPath。两个目录都不能写时返回 diagnosticsError，仍释放会话等待者。旁路文件使用唯一名称，不覆盖旧报告，也不复制模型或签名私钥。

工作目录必须是本次新建的目录。自清理只接受先声明所有权的全新安装容器，标记位于签名 `OneShot/` 外。目录重叠、受保护路径、链接/联接、目录被替换时拒绝删除。直接传入的源任务目录不会被自动接管删除。

成功后 CLI 的 `runs/<sessionId>/` 空会话容器有意保留，只清理其中明确拥有的 work 和 install；失败/中止保留现场，旁路诊断也可能写在该容器内。不会向上递归清理用户指定的 run 根。临时根继续首选每用户 AppData，再按已记录的安全候选回退；旧 e 的 WinError 5 原因仍待复查，不能推断同账户或普通用户机器普遍不可写，不反转顺序、不改 ACL。

退出回调先删除可删除文件，锁定文件才调用 Windows `MoveFileExW(..., MOVEFILE_DELAY_UNTIL_REBOOT)`，即 `PendingFileRenameOperations`。它实际在重启时删除，并可能需要管理员权限；本实现不提权。登记失败在报告旁写 `.cleanup.json`，保留报告及明确的手动清理路径。测试用注入替身验证，不改真实注册表。

## 验证

```powershell
.\tests\.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider --basetemp .runtime/pytest-e1-check
```

`--basetemp` 使用新的空路径。测试包括真实 demo 完整链路、五类加载错误、文件篡改、deadline/maxRounds、问题跳过与中止、回滚顺序、脱敏、报告写入失败、退出自清理和越界保护。普通 pytest 不调用外部模型、不操作桌面；DSH 测试加载真实官方 SDK，使用本地 HTTP 模型替身。未提供研究运行时的机器会跳过 DSH 实例测试。不改前端。

2026-10-31 本机验证：E1 新增测试 **116 passed / 2 skipped**，全仓库 **173 passed / 2 skipped**。两处跳过均因当前 Windows 账户不能创建符号链接；其余路径、目录替换与删除边界测试通过。demo CLI 实际回放 4 轮后 done，报告生成成功，进程退出后工作目录与自有安装容器均不存在，源 ZIP 保留。

2026-11-01 15:44（Asia/Shanghai）最新全仓库回归 **285 passed / 2 skipped，21.96s**。新增 E2/E3 传输、进程生命周期、工具授权、专用签名包、模型探针和便携发布测试。两项跳过仍为符号链接权限。真实模型实测另存证据，不把联网请求混入普通 pytest。

后续冻结版修复回归：**305 passed / 2 skipped，24.85s**；其中 Windows-Use 58 项、报告 8 项、执行端打包 13 项。跳过仍为符号链接权限。真实长路径模型补验及外部桌面检查分别记录，不计入该数字。

问答编码修复最新回归：**320 passed / 2 skipped，26.03s**，包括真实 stdin UTF-8/非法字节重答、孤立 surrogate 报告、延迟 worker 诊断、ZIP 失败旁路、异常 evidence 和控制台断开清理。两项跳过仍为符号链接权限。

临时目录上下文与测试路径预算修订后，深 basetemp 全测 **321 passed / 2 skipped，27.83s**，短 basetemp 全测 **321 passed / 2 skipped，27.61s**。两项跳过仍为符号链接权限。指定长路径测试按 tmp_path 的 UTF-16 剩余预算合成长路径，Windows 总长不超过 240；极深 basetemp 提前 skip 并说明长度原因，205 单元 basetemp 的 skip 分支已实测。

中止轮次修订后全仓库 **323 passed / 2 skipped，36.67s**。新增实际协议子进程第三轮 ask 中取消回归，验证 rounds=3 / engineCompletedRounds=2、HTML/Markdown/JSON 一致、无 answer、现场保留、worker/reader/TEMP 清理；CLI 覆盖直接 EOF 与非法编码后 EOF。冻结构建另验证真实 stdin EOF 的取消报告。

记事本置前与遮挡修订后全仓库 **342 passed / 2 skipped，27.46s**。19 项新增测试覆盖 API 拒绝与重试、实际根窗口验证、失效绑定、恢复后坐标、其他进程遮挡/本进程菜单与对话框、命中进程消失、最小身份诊断，以及结构化错误经 worker/adapter/报告保留和脱敏；均不操作真实桌面或模型。

## 发布前待裁决

1. 自删除体验：接受锁定文件重启后清理，还是另行批准采用无需管理员权限的退出后清理助手。E1 先保留文档指定的 API 与权限失败兜底。
2. 发布者身份：包内公钥可以验证内部一致性，不能独立证明发布者身份。TaskLoader 已支持 `trusted_public_key=可信 PEM 字节`；发布时需决定可信公钥的分发/固定位置。默认按 08 文档使用包内公钥。
