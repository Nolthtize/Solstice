# 给 DeepSeek 的本机检查任务

你是 OneShot 项目的独立本机验收员。Codex 继续负责实现，取消此前的工作交接安排；这次只委托你检查、复现和提供证据，不接管开发，也不修改产品代码。

工作区：`<仓库根目录>`。

背景：Codex 的本机桌面操作通道暂不可用。这里的不可用不等于产品依赖的 Python `windows-use` 包不可用，需要分别检查。产品选型仍为 C# WinForms + WebView2 壳、Python 执行会话核心、Windows-Use 精简版适配器、DSH 标准版适配器。

先读：

1. `docs/08-执行模块.md`
2. `builder/executor/README.md`
3. `docs/06-决策记录.md` 的 D6、D7
4. `docs/09-E1执行模块交接报告.md`（历史 E1 状态和约定；交接计划已取消）

以实际磁盘文件为准。Codex 正在接续实现 E2 和发布构建，E3 尚未实施。不要把文档中的计划、占位 EXE、假引擎回放或研究解包文件当作真实交付。若发现 Codex 正在构建同一产物，先做只读检查，避免并行覆盖或使用半成品。

## 检查边界

- 不改 `builder/ui`、`builder/backend`、`builder/shell`、`builder/executor` 的代码，不替 Codex 修复，不编写一个替代引擎让验收通过。
- 不重装 Codex，不调整系统安全设置、全局环境或已安装 DeepSeek Harness 的配置。
- 不读取其他项目、浏览器数据、DeepSeek 历史会话或凭据目录。
- 不把任务中的 API Key、model.key、签名私钥或完整鉴权请求写进终端输出、截图、报告或聊天。使用模型时只使用专门指定的测试任务配置，目的地址保持其 model.baseUrl。
- 不直接执行 `orders/` 中原有客户任务。真实桌面测试只允许“打开一个新的记事本，在其中写入测试标记”，不安装软件、不改系统、不发送消息。
- 不操作用户原有记事本或其他工作窗口。只关闭本次测试新建、身份可确认的窗口和进程。
- 所有检查产物写到本项目 `.runtime/deepseek-check/<时间戳>/`。不要删除既有报告或使用已存在的 pytest 临时目录。
- 任何步骤缺代码、缺依赖、缺测试任务或缺权限，明确记为“未交付/受阻/未验证”，提供原文。不要猜接口，不要用 FakeEngine 替代真实引擎宣称通过。

## A. 分别检查桌面通道与产品依赖

记录 Windows 版本、显示缩放、当前桌面是否可交互；记录你自身能否查看窗口、识别控件、点击和输入。如果桌面被锁定或权限阻挡，停止桌面输入并说明原因。

检查项目 Python 解释器、`windows-use` 的安装位置及版本，记录导入成功或失败的完整异常类型和错误信息。使用实际目录中的依赖锁和启动脚本；不要为了“能导入”安装未锁版本的最新依赖。

分别给出结论：

1. DeepSeek 的桌面操作能力是否可用。
2. 产品使用的 Python Windows-Use 是否安装、是否能加载。
3. 是否只是 Codex 的操作通道不可用，还是产品运行时也存在问题。

## B. E1 核心回归

在工作区根目录执行，临时目录用全新 GUID：

```powershell
$oneshotRoot = '<仓库根目录>'
Set-Location -LiteralPath $oneshotRoot
$checkRun = Join-Path $oneshotRoot ('.runtime\deepseek-check\' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $checkRun | Out-Null
& "$oneshotRoot\tests\.venv\Scripts\python.exe" -B -m pytest tests -q -p no:cacheprovider --basetemp (Join-Path $checkRun 'pytest')
& "$oneshotRoot\tests\.venv\Scripts\python.exe" -B -m builder.executor --package "$oneshotRoot\tests\demo\orders\OneShot-standard-T-20261029-001.zip" --answer '继续' --output-dir (Join-Path $checkRun 'e1-reports') --run-dir (Join-Path $checkRun 'e1-runs')
```

保存退出码、测试输出、跳过原因、CLI 最终 JSON。历史全量基线是 173 passed / 2 skipped；后续新增测试会改变数量，以此次实际输出为准，不为了匹配旧数量修改或跳过测试。

检查 E1 报告 ZIP：必需的 HTML、Markdown、actions、session.jsonl、task.pack 都存在；task.pack 与源 ZIP 中的字节相同；记录 done/COMPLETED、四轮回放、问答、报告保留和临时目录清理。

这是 FakeEngine 验收，不算真实桌面执行通过。task.pack 非法、验签失败、篡改、超时、中止的自动化结果分别记录。重点留意 CLI 深层 JSON 的回归是否已修复。

## C. E2 Windows-Use 真实桌面验收

先确认真实适配器、依赖安装/锁定文件、可用入口和已签名的专用测试包均已由 Codex 交付。逐项记录路径与版本。缺一项就列出缺项，停止此部分；不要自行伪造已交付状态，不要直接运行历史客户任务。

专用验收目标必须是：

> 打开一个本次新建的记事本窗口，在编辑区写入唯一标记 `OneShot E2 中文验收 <当前时间>`。不保存到现有用户文件，不操作其他应用。

该任务必须使用真实 Windows-Use Agent 和实际工具调用；禁止用 FakeEngine、固定回放、你自己手动输入，或另写脚本代替产品执行。你可以用自己的桌面工具观察并确认产品结果。

按 Codex 已交付的 README 和命令运行；不要猜测尚未存在的 `--engine` 参数。记录完整命令但去除凭据。观察并截图：新建记事本窗口、编辑区实际出现的唯一中文标记、执行结束结果。仅截本次测试目标窗口，避免夹带其他用户内容。

逐项验证：

1. 正常完成：真实 Agent 驱动记事本，报告能对应到实际动作，state=done，来源、轮次和工具结果明确。
2. 问答：若交付测试包会触发 ask，问题卡或控制台只挂起一个问题，中文回答后能继续。
3. 中止：使用专门的中止测试入口，在引擎运行或等待回答时中止；等待停止后确认无继续输入、无自有 worker/子进程残留，报告保留，state=cancelled。
4. 超时/轮次：使用已签名的专用限制测试包或既有验收入口；不能改包 JSON 后不重签。确认 TIMEOUT/MAX_ROUNDS 不被普通引擎异常覆盖。
5. 工具边界：检查有无默认任意 Shell、系统写入或不可逆工具；只做无副作用的拒绝测试，不实际运行危险命令。
6. 报告：确认成功/失败都生成报告；模型密钥不泄漏；真实截图、系统日志若尚未实现，记为未实现，不用 E1 空目录冒充采集成功。

若真实模型返回鉴权、模型名、网络或配额错误，保留脱敏后的原文；不能用脚本模型替代后写“真实模型验收通过”。若测试任务配置未提供，报告“缺专用测试包/模型配置”，不要从其他位置搜集密钥。

## D. 制作端发布包检查

先检查 `dist/` 和 `builder/release/` 是否已有实际发布产物和说明，确认产物不是正在写入的半成品。没有则记为未交付。

如已交付，按该发布目录 README 启动，检查：

- 能打开 Chromium/WebView2 窗口，四页切换、中文显示正常。
- 默认真实桥接，不误入 mock；能使用隔离设置/测试基座生成并验证任务 ZIP。
- F12 控制台无异常；关闭窗口后无本次发布进程或后端残留。
- 发布目录含独立后端与必需 DLL，运行不依赖源码仓库的 tests/.venv 或 .runtime/py313。
- 输出包不含本机 API Key、签名私钥、订单历史、聊天记录或缓存。
- 记录发布包体积与 SHA256。

不要把当前机器运行通过写成“无 Python 干净机器通过”；只有确实在满足条件的隔离环境测试过才能给该结论。也不要把临时安装容器删除写成“运行中发布 EXE 自删除通过”。

## E. DSH 只读预检

这部分暂只做信息核对，不自行开始 E3 或使用原有 DSH 用户会话：

- 已发现安装目录：`<用户目录>\AppData\Local\Programs\DeepSeek Harness`。
- ASAR：`resources\app.asar`，不要修改。
- ASAR 内 CLI：`dsh/node_modules/@deepseek-ai/dsh/lib/bin.js`。普通 Node 不能直接运行 ASAR 内路径。
- 官方包：`@deepseek-ai/dsh@0.2.1-rc.3`。
- 研究文档：`.runtime/executor-research/dsh/extracted/dsh/node_modules/@deepseek-ai/` 下的 dsh-headless、dsh-sdk-app、dsh-sdk-jsonrpc-server、dsh-goal、dsh-goal-round-driver。

这些提取文件仅供研究，并不是完整可运行运行时。记录本机版本、入口、Node 及文档是否一致；若今后运行测试，必须使用新的隔离 DSH_HOME，不碰已有用户配置。

## 返回报告格式

把报告保存为 `<本次checkRun>/check-report.md`，然后回复报告路径与以下内容：

1. 实际环境与所检查源码/产物版本。
2. 每项结果：通过 / 失败 / 受阻 / 未交付 / 未验证。
3. 每个失败的复现命令、退出码、脱敏错误原文、截图或日志文件路径。
4. 真实运行了哪个引擎，哪些只有假回放或只读检查。
5. 关闭后的进程与目录状态；哪些是你的观察，哪些只是程序自报。
6. 按优先级列出需 Codex 修复的问题。不要直接修改代码或自行改产品方案。

验收不要求凑“全绿”。真实、可复现、能区分完成与未完成，比通过数量更重要。
