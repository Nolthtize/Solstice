# Solstice

Solstice（原名 OneShot）是一套面向 Windows 的桌面临时任务工具。制作端把任务目标、能力边界和运行配置签名后生成发送端；接收方在授权后运行任务，并得到包含操作记录、会话记录和摘要的本地报告。

当前主线使用 **C# WinForms + WebView2 + 独立 Python 进程**。制作端和接收端都不依赖 pywebview 或 pythonnet。标准版接入了 DSH 和 Computer Use；精简版使用隔离的 Windows-Use worker。全能版入口保留，当前不可用。

> 这是 Windows 桌面任务工具，不是音乐软件。QQ 安装只是通用 Computer Use 能力的一次测试样本，不是产品设计目标。

## V2.1

V2.1 修复接收端在旧版 VC++ 运行库环境下的启动失败。制作端后端、接收端后端和精简版 worker 都会带上锁版本的 `vcruntime140.dll` 与 `vcruntime140_1.dll`，构建时校验架构、SHA256 和 `memcpy` 导出，并通过实际进程模块路径确认 Windows 加载的是程序目录内的版本。

发送端仍是单个 EXE。接收方无需安装 Visual C++ 2015–2022 运行库，也不需要从网上下载单个 DLL。后续可交付版本按 V2.2、V2.3 继续递增。

## 已完成范围

- 制作端：任务编辑、设置、能力校验、签名任务包生成、订单记录和本地报告路径管理。
- 精简版发送端：签名任务验证、Windows-Use 隔离执行、问题等待与用户中止。
- 标准版发送端：签名任务验证、DSH/Computer Use 执行、问题等待与用户中止。
- 公共执行核心：状态机、deadline、最大轮次、FakeEngine、报告 ZIP、现场保留和自有进程清理。
- 固定版本 WebView2 运行时随发布包分发，不要求接收方另外安装浏览器内核。
- V2.1 起随发布包分发锁版本的 VC++ 运行库，不要求接收方安装 Visual C++ 运行库。
- 任务包和报告采用可复现文件清单；报告默认包含 `index.html`、`summary.md`、`data/actions.json`、`data/session.jsonl` 和原任务包。

真实模型、不同 DPI、无管理员权限的全新 Windows 环境和最终发布者签名仍需按版本继续验收。仓库中的历史文档会明确区分“已自动化验证”“真实桌面实测”和“尚未验证”，不能把旧版本结果直接算到新构建上。

## 仓库内容

| 目录 | 内容 |
|---|---|
| `builder/ui/` | 制作端 Web UI |
| `builder/backend/` | 制作端 Python 后端、打包和签名 |
| `builder/shell/` | 制作端 WinForms/WebView2 原生壳 |
| `builder/executor/` | 共用执行核心、假引擎、Windows-Use 和 DSH 适配器 |
| `builder/receiver/` | 接收端 UI 与原生壳 |
| `builder/release/` | 发布、固定 WebView2 运行时和基座构建脚本 |
| `builder/singlefile/` | 单文件发送端启动器 |
| `docs/` | 设计、接口、验收记录与交接材料 |
| `tests/` | 自动化、页面联调、打包和验收测试源码 |

生成目录、内置基座、浏览器运行时、测试虚拟环境、订单、报告、个人设置、模型密钥和签名私钥不会进入 Git。它们应由本机安装步骤或发布构建重新生成。

## 开发启动

环境目标为 Windows 10/11 x64、.NET Framework 4.8，以及锁定的 Python 3.14.7 构建环境。

开发版制作端使用系统自带编译器直接构建，不使用 NuGet 或 MSBuild：

```powershell
.\builder\shell\build-shell.cmd
.\builder\shell\bin\OneShotShell.exe
```

原生壳会从项目根目录定位 `builder/ui` 和 Python 后端。运行前需要按 `builder/release/README.md` 准备本机依赖和 WebView2 运行时。发布版入口为 `Solstice.exe`。

公共执行核心可先用假引擎运行：

```powershell
python -m builder.executor --engine fake --package <已签名任务包.zip>
```

完整测试命令和依赖准备见 `builder/release/README.md`、`builder/executor/README.md` 与 `tests/` 中的脚本。不要把本机私有验收路径写进新的测试或说明。

## 数据与安全

- API 密钥只应通过设置界面或进程环境传入，不写入仓库、任务包或日志。
- 签名私钥只保存在 Windows 凭据管理器；仓库中的 `signature.bin` 是任务包的一部分，不是制作端私钥。
- `.gitignore` 会排除本机状态、运行目录、内置基座、测试发送端、订单和发行 ZIP。
- 接收方关闭或中止任务后，执行器只清理工作目录和自身安装容器；报告 ZIP 与失败现场按测试策略保留。
- 提交前应检查暂存内容，确认没有 `.runtime/`、API 密钥、私钥、用户名称、运行 EXE 或任务包。

## 许可证

本项目原创源码采用 **GPL-2.0-or-later**，详见 `LICENSE`。第三方组件、固定版本 WebView2 运行时以及最终发布包的附随义务见 `THIRD_PARTY_NOTICES.md`。GPL 不改变微软 WebView2、DSH 或其他第三方软件各自的许可证。

发布最终可执行文件时，应在同一版本的位置提供完整对应源码、构建脚本、第三方许可证和可重现构建说明。本文不构成法律意见。
