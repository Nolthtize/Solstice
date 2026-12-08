# Solstice

**Solstice**是一套基于DeepSeek Harness二次开发的面向 Windows 的桌面临时任务交付工具。  
制作端将任务目标、能力边界与运行配置签名后打包为单个可执行文件；接收方在明确授权后运行任务，并在结束后获得包含操作记录、会话记录与执行摘要的本地报告。

## 架构概览

当前主线采用 **C# WinForms + WebView2 + 独立 Python 进程** 架构，制作端与接收端均不依赖 `pywebview` 或 `pythonnet`：

- **标准版**：接入 DSH（DeepSeek Harness）与 Computer Use 能力。
- **精简版**：使用隔离的 `Windows-Use` Worker。
- **全能版**：界面入口保留，当前暂不可用。

---

## 版本说明：V2.1

**V2.1** 修复了接收端在旧版 VC++ 运行库环境下的启动失败问题：

- 制作端后端、接收端后端与精简版 Worker 均随附锁定版本的 `vcruntime140.dll` 与 `vcruntime140_1.dll`。
- 构建阶段自动校验 DLL 架构、SHA256 与 `memcpy` 导出，并在运行时通过实际进程模块路径确认 Windows 加载的是程序目录内的本地版本。
- 发送端仍保持**单文件 EXE** 交付形态，接收方无需预先安装 Visual C++ 2015–2022 运行库，也无需联网下载单独 DLL。
- 后续可交付版本将按 `V2.2`、`V2.3` 顺序递增。

---

> [!IMPORTANT]
> 真实大模型表现、不同 DPI 缩放、无管理员权限的全新 Windows 环境以及最终发布者代码签名，仍需随版本迭代持续验收。仓库历史文档严格区分“已自动化验证”“真实桌面实测”与“尚未验证”，不会将旧版本验收结论直接沿用至新构建。
> 不同大模型对系统安全边界、命令风险及权限控制的判断能力存在差异。请勿在生产环境或重要设备上选用能力不稳定、安全性未经验证的模型，也不要下达涉及高度敏感操作（如修改系统关键配置、批量删除文件、处理高权限凭据等）的任务指令。
---

## 仓库结构

| 目录 | 说明 |
| :--- | :--- |
| `builder/ui/` | 制作端 Web UI |
| `builder/backend/` | 制作端 Python 后端、打包与签名逻辑 |
| `builder/shell/` | 制作端 WinForms / WebView2 原生宿主壳 |
| `builder/executor/` | 公共执行核心、`FakeEngine`、`Windows-Use` 与 DSH 适配器 |
| `builder/receiver/` | 接收端 UI 与原生宿主壳 |
| `builder/release/` | 发布打包、固定 WebView2 运行时与基座构建脚本 |
| `builder/singlefile/` | 单文件发送端启动器 |
| `docs/` | 设计文档、接口说明、验收记录与交接材料 |
| `tests/` | 自动化测试、页面联调、打包与验收测试源码 |

> 生成目录、内置基座、浏览器运行时、测试虚拟环境、订单、报告、个人设置、模型密钥与签名私钥**均不进入 Git 仓库**，应通过本机安装步骤或发布构建流程重新生成。

---

## 开发启动

### 环境要求
- Windows 10 / 11 x64
- .NET Framework 4.8
- 锁定的 Python 3.14.7 构建环境

### 构建与运行开发版制作端

使用系统自带编译器直接构建（不依赖 NuGet 或 MSBuild）：

```powershell
.\builder\shell\build-shell.cmd
.\builder\shell\bin\OneShotShell.exe
```

原生壳会自动从项目根目录定位 `builder/ui` 与 Python 后端；运行前请按 `builder/release/README.md` 准备本机依赖与 WebView2 运行时（发布版入口为 `Solstice.exe`）。

### 使用假引擎测试公共执行核心

```powershell
python -m builder.executor --engine fake --package <已签名任务包.zip>
```

完整测试命令与依赖准备请参见 `builder/release/README.md`、`builder/executor/README.md` 及 `tests/` 中的脚本。请勿将本机私有验收路径写入新增测试或文档中。

---

## 数据与安全

- **密钥隔离**：API 密钥仅通过设置界面或进程环境变量传入，不写入仓库、任务包或日志。
- **私钥保护**：签名私钥仅保存在 Windows 凭据管理器中；仓库中的 `signature.bin` 属于任务包校验数据，并非制作端私钥。
- **Git 忽略策略**：`.gitignore` 已排除本机状态、运行目录、内置基座、测试发送端、订单与发行 ZIP。
- **退出清理**：接收方关闭或中止任务后，执行器仅清理临时工作目录与自身安装容器；报告 ZIP 与失败现场按测试策略保留。
- **提交前自检**：提交前请核对暂存区内容，确保不包含 `.runtime/`、API 密钥、私钥、本地用户名、运行 EXE 或任务包。

---

## 许可证

- 本项目原创源码采用 **GPL-2.0-or-later** 开源协议，详见 `LICENSE`。
- 第三方组件、固定版本 WebView2 运行时及最终发布包的附随义务详见 `THIRD_PARTY_NOTICES.md`。GPL 协议不改变微软 WebView2、DSH 或其他第三方软件各自的许可条款。
- 分发最终可执行文件时，应在同一发布位置提供完整对应的源码、构建脚本、第三方许可证及可重现构建说明（本文不构成法律意见）。

---

## 开发者注:

本项目代码主要通过 **AI 辅助编程（Vibe Coding）** 方式构建。  
尽管在开发与开源前已尽可能核对第三方依赖及许可协议，但受限于 AI 生成代码的特性，若本仓库中无意间包含了与您项目高度相似或可能涉及版权/许可冲突的代码片段，请随时通过邮件联系 **`nolthtize@gmail.com`**。我将在收到邮件后第一时间核实、对接，并配合完成修改、署名补充或移除处理。
