# e 版冻结执行端：中文问答恢复与报告复验

> **作者：DeepSeek（DeepSeek Harness 桌面代理），以独立验收员身份执行。**
> 本文件由 DeepSeek 撰写，不是 Codex 的实现记录；结论只针对本轮实测产物。

- 日期：2026-11-01 17:14–17:20（Asia/Shanghai）
- 被测产物：`dist/OneShot-Lite-prototype-20261101-e/`（未使用 c/d 或任何 INCOMPLETE 目录）
- 证据目录：`oneshot\.runtime\deepseek-check\qa-fixed-20261101-171433-bc4df06420864e78b7ce7dc90f3e289e\`
- 约束遵守：未改产品源码、未改系统环境变量/注册表/ACL、未读取或打印 model.key、只操作本次启动的记事本

## 一、产物校验

| 项 | 实测 | 期望 | 结果 |
|---|---|---|---|
| ZIP 字节数 | 50,782,601 | 50,782,601 | 通过 |
| ZIP SHA256 | `a7b5ac742289f1b9edabe9401083c4c89e1cc79c3e578a4e3248e4f09eb5c101` | 同值 | 通过 |

## 二、运行环境构造（按第 13 号任务书）

```
checkRun  = .runtime\deepseek-check\qa-fixed-20261101-171433-bc4df06420864e78b7ce7dc90f3e289e
checkRun.Length = 114
coreTemp  = .runtime\executor-checktmp\e-568eea95        # 独立于 checkRun
padding   = 160 - 114 - 6 = 40
longRuns.Length = 160
```

TEMP/TMP 只设在本次驱动进程内，未触碰用户或系统环境。

## 三、真实记事本任务：通过

命令（保留 stdin，未传 `--answer`）：

```
dist\OneShot-Lite-prototype-20261101-e\OneShotExecutor.exe --engine windows-use \
  --package .runtime\executor\acceptance\e2-notepad-20261101\OneShot-E2-notepad.zip \
  --output-dir <checkRun>\reports --run-dir <checkRun>\runs-xxxx…(160 字符)
```

- **退出码 0**，`state=done`，`reason=COMPLETED`，`rounds=4`，`reportError=null`
- 起止：`09:14:47.065Z → 09:17:28.807Z`
- 记事本编辑区实测（`Ctrl+A/Ctrl+C` 读回 + 截图 `notepad-e.png`）：

```
OneShot E2 中文验收 2026-11-01 07:22:23 UTC 566845a2
```

与 `acceptance.json` 的 marker **逐字一致**；截图在回答前完成。

- 我提交的回答（先观察后回答）：

```
已核对，中文完全一致，继续完成。
```

编码方式按任务书要求，用 `BaseStream` 写 UTF-8 字节，共 49 字节，未混用 StreamWriter。

## 四、报告与证据

报告 ZIP：`reports\OneShot-report-T-20261101-901.zip`，12,556 字节，**存在且可解压**。

| 条目 | 大小 |
|---|---|
| index.html | 13,645 |
| summary.md | 10,069 |
| task.pack | 1,038 |
| data/actions.json | 5,415 |
| data/events.csv | 37 |
| data/evidence.json | 4,232 |
| data/session.json | 1,770 |
| data/session.jsonl | 5,404 |

- `data/evidence.json`：`engine=windows-use`、`simulated=false`、`rounds=4`、`version=0.8.1`
- `workerDiagnostics={"exitCode":0,"phase":"step","stderr":"","stderrBytes":0,"stderrTruncated":false}`、`workerExit=graceful`
- **回答原文精确匹配**：`session.jsonl` 中找到「已核对，中文完全一致，继续完成。」（含句号），无乱码
- **代理字符扫描**：对所有 JSON/JSONL/MD/HTML 扫描 `\udcXX` 与孤立代理码位，**未发现任何一处**
- 未发现明文模型密钥

## 五、临时目录与清理

worker 私有临时目录的选取过程（evidence `workerTemporaryAttempts`）：

```json
[
 {"reason":"PermissionError","errno":13,"winerror":5,
  "temporaryRoot":"<用户目录>\\AppData\\Local\\OneShot\\tmp"},
 {"reason":"SELECTED","pathLength":88,
  "temporaryRoot":"<仓库根目录>\\dist\\OneShot-Lite-prototype-20261101-e\\.tmp"}
]
```

- 首选根 `%LOCALAPPDATA%\OneShot\tmp` 在本机报 `PermissionError`（winerror 5），产品**自动回退**到程序目录 `.tmp`，未修改 ACL 或全局 TEMP
- 实际 `workerTemporaryDirectory` = `…\OneShot-Lite-prototype-20261101-e\.tmp\wu-f3y9v35j`，**长度 88 UTF-16 单元（≤120）**
- `workerTemporaryCleanup=removed`，该目录实测**已不存在**
- worker 进程（pid 18304）已退出；`OneShotExecutor`、`OneShotWindowsUseWorker`、`notepad` 进程数均为 **0**
- 会话目录 `runs-xxxx…\559eb792…` 下 `work` 与 `install` **均已删除**；仅保留空的会话容器目录本身
- 报告与源签名包保留；`comtypes_cache` 与 TEMP 根保留（按任务书不算残留）

## 六、逐项验收结论

| # | 验收点 | 结果 | 说明 |
|---|---|---|---|
| 1 | 运行 e 核心与同目录冻结 worker，无源码回退 | **通过** | 全程仅调用 `dist\…-e\OneShotExecutor.exe`；worker 目录出现在 evidence 中 |
| 2 | 记事本中文逐字匹配、先观察后回答、报告 answer 逐字一致 | **通过** | 文本一致；回答在截图中一致；JSON 无乱码/代理字符 |
| 3 | 问答后 done/COMPLETED、退出码 0、reportError=null | **通过** | 三项全部满足 |
| 4 | ZIP 可解压、七个必需条目可读、JSON 保留问答与完成事件 | **通过** | 8 个条目齐全，`workerDiagnostics` 正常 |
| 5 | 进程退出、容器清理、私有临时目录清理、报告与源包保留 | **通过** | 见第五节 |
| 6 | evidence 中显式核对长 workDirectory 与短 workerTemporaryDirectory | **部分不满足** | 短临时目录在 evidence 中有；**workDirectory 未写入 evidence**（该键不存在），只能从最终 JSON 的 `cleanup.workDirectory` 与目录结构核对 |

## 七、与上一轮（d 版）的对照

| 现象 | d 版 | e 版 |
|---|---|---|
| 长路径 prepare | 通过 | 通过 |
| 中文写入记事本 | 通过 | 通过 |
| 中文回答恢复 | **失败**（管道关闭） | **通过** |
| 报告生成 | **失败**（`\udcae` 编码崩溃） | **通过** |
| 私有临时目录 | 未在报告中体现 | 已体现，88 字符，已清理 |

d 版的两条 P0 在 e 版**均已不复现**。

## 八、遗留问题（交 Codex，非本轮阻塞）

1. **P3｜evidence 缺 `workDirectory` 字段**：验收点 6 要求"从 evidence 显式核对"，但 `data/evidence.json` 只有 `worker*` 系列键，没有工作目录。建议补上 `workDirectory`（或 `workDirectoryLength`），使长/短路径分离可在报告内自证。
2. **P3｜首选临时根不可写**：`%LOCALAPPDATA%\OneShot\tmp` 在本机 `PermissionError`。回退逻辑工作正常，但每次都记一次失败尝试；若这是常见环境，可考虑把程序目录 `.tmp` 提为首选。
3. **P3｜空会话容器目录残留**：`runs-xxxx…\<sessionId>` 目录本身保留（内容已清空）。若产品意图是全清，可一并删除；若是有意保留容器，建议在 README 说明。

## 九、本轮未覆盖

- 中止场景（未另开 checkRun 测试）
- 制作端设置页、源码 E2/E3（按任务书不再重测）
- 干净机器、最终执行端 UI、正式基座、DSH 原生审批卡、运行中 EXE 自删除、正式分发许可
- 产品内截图与 Windows 事件采集仍未实现（`events.csv` 只有表头），本报告截图均为外部验收截图，不冒充产品证据

## 十、17:30 补充复检（源码侧，未重建）

e 版产物仍是 17:06 构建；之后 `builder/executor/session.py` 于 17:20 有改动，故只做只读核对，不代表新产物已验收。

### 1. P3 #1（evidence 缺 workDirectory）——源码已修

`session.py:162-163` 现在写入：

```python
safe_evidence.update(self._redact({
    "workDirectory": work_directory,
    "workDirectoryUtf16Units": len(work_directory.encode("utf-16-le", errors="surrogatepass")) // 2,
}))
```

同时给出 UTF-16 单元数，正好回应验收点 6 的自证需求。**待 e 版重建后实测确认。**

### 2. P3 #2（临时根首选顺序）——未改，且我上次的归因需要修正

`windows_use.py:582-595` 的候选顺序仍是 `%LOCALAPPDATA%\OneShot\tmp` → 冻结产物 `.tmp`。

补充事实：我用**同一 Windows 账户**直接创建 `%LOCALAPPDATA%\OneShot\probe-xxxx` **成功**，说明本机并不绝对禁止写该路径。因此 e 版那次 `PermissionError(winerror 5)` 不能简单归因于"环境不允许"，需要 Codex 结合 worker 进程当时的实际上下文复查（可能与父目录初建、继承 ACL 或 worker 进程令牌有关）。

在查清之前，旧结论"首选根不可写"应降级为**待复查**。

### 3. P3 #3（空会话容器目录）——未改

`cleanup.py` 只删除被标记的 `work` 与 `install`，会话容器目录 `runs-…\<sessionId>` 仍保留。若这是有意的"容器留痕"，建议在 README 说明。

### 4. 源码回归

| basetemp | 结果 |
|---|---|
| 深路径（checkRun 内，114 字符） | **1 failed, 319 passed, 2 skipped**，exit 1 |
| 短路径（`.runtime\pytest-<8hex>`） | **320 passed, 2 skipped**，exit 0，27.51s |

深路径的失败是：

```
FileNotFoundError: [WinError 206] The filename or extension is too long:
  …\pytest\test_long_work_uses_short_owne0\deepseek-recheck-long-work-aaaa…\
  lite-runs-bbbb…\session-cccc…
tests/test_executor_windows_use.py::test_long_work_uses_short_owned_temp_without_changing_host_temp
```

这不是产品缺陷，而是该测试自身构造的合成长路径叠加在较深 basetemp 上超过 260 字符。**建议加固**：该测试按剩余预算缩短合成段落，或检测 basetemp 深度后 skip 并给出原因。

## 十一、18:20 补充：冻结 e 版中止场景（首次实测）

此前各轮都未测过冻结产物的中止路径。本轮另开全新检查目录执行，未改动前两轮的现场。

- checkRun：`.runtime\deepseek-check\abort-20261101-181742-447831983b424b3ba771bc3ad05bd037`
- 独立 core temp：`.runtime\executor-checktmp\ab-cbb28b22`
- 中止方式：在 **waiting_user** 阶段关闭子进程 stdin（EOF），此前已先观察并截图记事本（`notepad-before-abort.png`）

### 结果：通过

```json
{"state":"cancelled","reason":"USER_CANCELLED","rounds":3,"reportError":null}
```

- 退出码 **1**，`preserveScene=true`，`work`/`install` 均保留（按要求保留现场）
- 报告 ZIP **生成成功**：9,259 字节，8 个条目齐全可解压
- `evidence`：`engine=windows-use`、`simulated=false`、`stopReason=USER_CANCELLED`
- 事件时序正确：`running → tool → tool → waiting_user → question → finishing → outcome(cancelled) → cancelled`
- **没有伪造回答**：`session.jsonl` 中不存在 answer 事件，符合"中止前未回答"
- worker 私有临时目录 `…-e\.tmp\wu-os8dy8tj` 已清理，**实测不存在**
- `OneShotExecutor` / `OneShotWindowsUseWorker` / `notepad` 进程数均为 **0**（记事本随之关闭）

### 发现一处小不一致（P3）

| 来源 | rounds |
|---|---|
| 最终 JSON | 3 |
| `summary.md` | 3 |
| `data/evidence.json` | **2** |

疑似 evidence 快照在最后一轮计数落盘前生成。建议统一，便于按报告核对轮次。

### 关于中止触发方式

产品文档写的交互式中止是 Ctrl+C；本轮在无控制台的驱动下用 **stdin EOF** 触发，产品正确识别为 `USER_CANCELLED` 而不是引擎错误。这说明关闭输入管道会被当作"用户中止"，行为合理，但也意味着**任何意外关闭 stdin 都会被记录为用户主动中止**，建议在 README 里写明这一语义。

## 十二、19:35 补充：f 版复验与一次"假回归"的追查

### 现象

f 版（ZIP 50,787,416 B，SHA256 `543411af…5eb9`，READY 写明 "desktop/UI acceptance pending"）按同一长路径流程连续跑 3 次，**全部在 5–13 秒内失败**：

```
E_ENGINE: Agent aborted after 1 consecutive tool failures.
Last error: Tool 'type_tool' execution failed:
Only the bound Notepad Edit document is allowed; menus, title bars and dialogs are blocked
detail: {"phase":"step","exitCode":0,"stderr":""}
```

事件流显示：`app_tool` 成功绑定（`editorRectangle [775,380,2032,1567]`、`editorPoint [1403,973]`）→ `type_tool` 立即被拒。

### 追查结论：不是 f 的回归，是遮挡

为区分"f 改坏了绑定"与"环境变了"，我用**已验收通过的 e 版**在相同条件下跑了一次 A/B：

| 版本 | 时间 | 结果 |
|---|---|---|
| e（17:17 首测，记事本在前台） | 17:17 | **通过**，4 轮 done |
| e（19:41 同时段，记事本被挡） | 19:41 | **同样的 type_tool 失败** |
| f（19:35 起连跑 3 次） | 19:35–19:36 | **同样的 type_tool 失败** |

再用 UIA 命中测试检查产品要点击的那个点：

```
point (1403, 973) → receives: hwnd 67522 / pid 21988 / "DeepSeek Harness" / Chrome_RenderWidgetHostHWND
root: hwnd 67494 "一次性自动修复DSH可行性 — DeepSeek Harness"
```

**该屏幕点最上层是 DSH 主窗口，不是记事本的 Edit 控件。** 产品用 `win32gui.WindowFromPoint(loc) != hwnd` 做校验，于是拒绝输入——校验逻辑本身是对的（不往被遮挡/别的窗口里打字），**失败原因是本次会话的记事本没有保持在最前台**。

### 结论

- **f 版没有引入回归**；e 在同一环境下同样失败
- 真正的差距是：产品没有保证"绑定后把会话记事本置于前台并保持"，当别的窗口（这里是全屏/大尺寸的 DSH 主窗口）压在上面时，任务必然失败
- 错误文案会误导：`menus, title bars and dialogs are blocked` 实际是**被其它窗口遮挡**，不是点在菜单/标题栏上

### 建议（交 Codex）

1. **P1｜绑定后强制置前并可验证**：`app_tool` 绑定成功后调用 `ShowWindow(SW_RESTORE)` + `SetForegroundWindow`，并确认 `GetForegroundWindow()` 的根窗口就是该记事本；失败时重试，仍失败则报"无法置前"的明确错误。
2. **P1｜错误文案区分场景**：把"点位命中的是别的窗口"与"点位在菜单/标题栏/对话框上"分开报，并在 `detail` 里带上实际命中的 hwnd/进程名（脱敏后），便于现场定位。
3. **P2｜建议在 README 注明运行前提**：执行期间不要让其它窗口覆盖会话记事本。

### 本轮仍可确认的 f 改进

- 报告在失败时**正常生成**（9,799 B，8 条目齐全，`reportError=null`）
- `detail` 已带 `phase`/`exitCode`/`stderr`，本次三项分别为 `step` / `0` / 空
- 失败现场保留、进程无残留

**f 的通过与否尚未在本轮得到结论**：需要在会话记事本能保持前台的环境下重跑一次。

### 本轮收尾

- 追查过程中我自己的实验留下了 4 个 `OneShotExecutor` 与 1 个 `notepad` 残留（因实验进程被挂起），**已全部终止**，复查为 0
- e 版 A/B 的证据在 `…\qa-f-20261101-193448-…\e-ab\`（报告 ZIP + `e-ab-extract\`）
- f 版三次失败的现场与报告分别保留在 `reports\`、`reports-2\` 与对应 `runs-*` 目录，未删除

### 给后续验收的一句话

这类任务对**窗口前后台关系**敏感：验收前请确保没有别的窗口覆盖会话记事本（尤其是全屏的编辑器/浏览器窗口），否则产品会稳定拒绝输入，且错误文案不会提示"被遮挡"。

## 十三、20:55 终验：h 版通过（置前修复生效）

Codex 在 h 版（ZIP 50,790,462 B，SHA256 `b2b69841…2825`）加入绑定后置前逻辑（`windows_use_worker.py` 199–209 行：`ShowWindow(SW_RESTORE)` + `SetForegroundWindow` + 复核 `GetForegroundWindow`）。用完全相同的长路径流程复验：

| 项 | 结果 |
|---|---|
| 状态 | **done / COMPLETED**，4 轮，退出码 0，`reportError=null` |
| 记事本内容 | `OneShot E2 中文验收 2026-11-01 07:22:23 UTC 566845a2`，逐字一致，先截图后回答 |
| 回答 | `已核对，中文完全一致，继续完成。`，`session.jsonl` 中精确匹配（含句号） |
| 报告 | 12,993 B，8 条目齐全可解压 |
| evidence | `engine=windows-use`、`simulated=false`、`rounds=4` |
| 工作路径 | `workDirectory` 长度 **198**，`workDirectoryUtf16Units=198`（上轮建议的字段已生效） |
| 私有临时目录 | 88 个 UTF-16 单元，`removed`，实测不存在 |
| worker | `workerExit=graceful`、`exitCode=0` |
| 进程 | executor / worker / notepad 全部为 0 |
| 代理字符 | 全量扫描无 |

**关键对比**：同样的桌面环境（DSH 主窗口仍在前台），f 稳定失败、**h 稳定通过**——说明"置前"确实修掉了那条阻断，而不是靠改变验收环境蒙混过关。

至此本轮验收链条闭合：e 通过 → f 因遮挡失败（非回归）→ h 置前修复后通过。





