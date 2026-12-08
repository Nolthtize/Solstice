# 接收端界面与原生壳

按 `docs/18-接收端UI交付说明.md`、`docs/17-UI文案定稿.md` 和 `docs/mockups/29号-文案修订/` 实现，独立于制作端 `builder/ui/`。

## 运行与构建

当前整合预览包：`dist/OneShot-Receiver-preview-20261102-g/OneShot.exe`，同名 ZIP 可解压使用；g 同步用户在可编辑文本中定下的 20 处新文案。双击选择签名任务 ZIP；如果程序同目录有 `config/task.pack.json`，自动读取本目录任务。确认目标、点击同意后选择报告保存位置，再开始执行。

仅看无模型的完整流程，在仓库根目录运行：

```powershell
.\dist\OneShot-Receiver-preview-20261102-g\OneShot.exe --engine fake --package tests\demo\orders\OneShot-standard-T-20261029-001.zip
```

页面明确显示“假引擎验证”。默认 `auto` 根据已验签任务的版本选择真实引擎，不自动回退到 fake；预览包捆绑 Windows-Use worker，未捆绑 DSH。

```powershell
.\builder\receiver\shell\build-shell.cmd
.\builder\receiver\shell\bin\OneShot.exe
.\builder\receiver\build-receiver.cmd --name OneShot-Receiver-preview-custom
```

原生壳使用系统 `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`，不使用 NuGet/MSBuild。独立运行包使用固定版本的 `.runtime/build-env` 冻结 Python 桥，并从已验收 h 清单验证、复制 worker 和许可证原字节。V2.1 起在接收端后端和 worker 旁带上锁版本的 VC++ 运行库，接收方无需安装 Visual C++ 运行库。已有发布目录或 ZIP 拒绝覆盖。

## 结构与行为

```text
builder/receiver/
  ui/                 页面、定稿文案与同步检查
  shell/              WinForms/WebView2、DPI manifest、子进程桥
  build-receiver.cmd  独立运行包构建入口
builder/executor/
  receiver.py         授权门控、验签预览、会话控制与事件
```

窗口 856×700 逻辑像素，授权卡 600×320；遮罩只覆盖窗口内部，背景模糊裁在圆角内。同意后约 200ms 淡出并在原窗口运行。拒绝不创建执行工作目录或报告，退出清理私有浏览器资料与冻结解压目录；原始任务和程序安装文件保留。

预览只验签，授权后重验并建立自有快照，阻止授权间换包。会话事件驱动运行、单问题纯文本回答、暂停/继续、停止确认、终态与报告入口。暂停允许当前调用结束，在下一步前生效；暂停不延长 deadline。`Ctrl+Alt+Q` 由原生宿主直接取消，注册失败则阻止启动。运行时关闭先确认中止，后端异常断开后允许正常退出。

只显示实际轮次、耗时和脱敏事件；无真实 ETA 时不显示估时。尚无产品截图采集，显示 0 并禁用入口。答案不回显日志。只有显式 `?preview=...` 才呈现带标识的设计示例。

持久运行现场默认在每用户 `OneShot/receiver-runs`，不可用时安全回退，不放在浏览器缓存或冻结临时解压目录。成功清理自有 work/install；失败与中止保留现场，报告保存到所选位置。输入管道 EOF 或传输失联按中止收尾，不能据此证明用户主动停止。原生 Job 只兜底清理自身后台进程树。

## 验证边界

全仓源码回归 356 passed / 2 skipped。实际 WebView2、原生桥和 FakeEngine 已覆盖完成、暂停恢复、中文/emoji 回答、停止确认、急停处理、断线退出、启动失败和拒绝。设计关键框几何偏差 0 逻辑像素；不作 PNG 全像素相同承诺。

真实模型 GUI、多 DPI、全局快捷键实按、原生文件对话框交互和干净机器仍需独立复验。正式基座、DSH 发布、产品截图/系统事件、运行中 EXE 自删除及正式分发许可尚未完成。

详细证据见 `docs/19-接收端UI实现与验证.md`，独立复验 prompt 见 `docs/20-DeepSeek接收端UI复验任务.md`。
