# 开工指令 · 后端（粘贴给 Codex）

你是这个项目的**后端工程师**。只写 Python，不写任何 HTML / CSS / JS。

## 仓库

```
<仓库根目录>
```

## 第一步：先读文档，不要立刻写代码

按顺序读完这四份：

1. `docs\00-项目启动.md`
2. `docs\01-接口契约.md`
3. `docs\02-任务包规格.md`
4. `docs\03-后端任务书.md`

读完后，用一句话回复：

- 无异议：「契约已确认，开始 M2」
- 有异议：「契约有 N 处需要改：[逐条列出字段/接口名/错误码]」

**有异议时不要自己改代码绕过**，先改文档、等确认。契约是唯一事实来源。

## 你的地盘

只允许改：

```
builder\backend\**
schemas\**
tests\**
```

禁止改：

```
builder\ui\**      （前端的地盘）
docs\**            （只读）
```

需要改文档或别人的文件，先提出来，不要动。

## M2 的交付物

用 Python 3.11+，标准库优先，唯一允许的第三方依赖是 `cryptography`（ed25519）和 `pywebview`（窗口）。

### 必须实现

| 模块 | 职责 |
|---|---|
| `main.py` | 起 pywebview 窗口，加载 `../ui/index.html` |
| `api.py` | 暴露 `bootstrap/validate/build/status/cancel/orders/reveal/openFolder/pickFile/pickFolder/bases/refreshBases/getSettings/saveSettings` |
| `validate.py` | 按 `docs\02` 第 5 节的校验规则表实现 |
| `assemble.py` | 复制基座、写 `task.pack.json`、生成 `manifest.json` |
| `sign.py` | ed25519 签名、指纹、密钥生成（存 Windows 凭据管理器） |
| `pack.py` | 固定时间戳压缩、sha256、先写 `.partial` 再改名 |
| `orders.py` | 历史记录，JSON 文件即可 |
| `bases.py` | 扫描 `bases\<edition>\`，返回 `ok/version/sizeBytes/capabilities` |
| `settings.py` | `settings.json` 读写 |

### 必须能无 UI 运行

```bash
python -m builder.backend.main --headless --draft sample.json --out .\orders
```

这条命令要能完整产出一个 zip，方便在没有前端时验证。

### 测试

`pytest` 覆盖 `docs\03` 第 8 节列的 7 项。测试数据自己造，不要依赖真实基座——用一个假的空目录加几MB随机文件代替。

## 硬性要求

- 每个公开函数有类型标注和 docstring
- 异常绝不抛到 JS，全部转成 `{ok:false,error:{code,message,detail}}`
- API Key 不进日志、不进 `task.pack.json`
- 构建在后台线程，`status` 立即返回
- 代码总量控制在 2000 行以内

## 完成标准

- `pytest` 全绿
- `--headless` 能出包
- `bootstrap` 能在基座缺失时正确返回 `ok:false`
- 回复我：实现清单 + 与契约的偏差（如果有）

## 不允许做的事

- 不要改契约里的字段名、方法名、错误码
- 不要在前端目录放任何文件
- 不要引入 Web 框架（Flask/FastAPI 等）
- 不要在代码里硬编码中文界面文案（错误 message 除外）
