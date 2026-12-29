# 安装指南（全程让 AI 代办）

[首页](../../README.md) · [使用指南](../usage/README.md) · [通用 Prompt 库](../prompts/README.md) · [记忆库](../../memory/README.md) · [Demo 演示](../../demo/README.md) · [Skills 技能](../skills/README.md)

本安装指南面向**不想手敲终端命令的工程与科研用户**。你只需要把下面每一步准备好的自然语言 Prompt 复制给具备本机文件与终端能力的 AI 助手，由它完成环境检测、隔离安装、工具接入与实机体检；你只需在关键节点确认路径和权限。

## 三步完成安装与接入

| 步骤 | 要完成的事 | 是否需要 Fluent 许可 | 进入分步指南 |
| --- | --- | --- | --- |
| **第一步** | 建立独立虚拟环境、按需安装依赖，并跑通 6 个离线验证示例 | 不需要（零许可） | [01 · 环境安装与离线验收 →](01-install-and-offline-check.md) |
| **第二步** | 为你的 AI 客户端接入 `omp-fluent` 本地 MCP 工具并做只读连通验收（可选配置多模型审查） | 不需要（零许可） | [02 · 接入 AI 客户端与验收 →](02-connect-ai-client.md) |
| **第三步** | 检查本机 Windows Fluent 24.2 SP0 路径、生成版本档案与许可签出探针 | 需要自备 Fluent 许可 | [03 · 本机 Fluent 实机配置 →](03-live-fluent-setup.md) |

> **只想先离线复核别人交来的 `.cas.h5`/`.dat.h5` 或先体验功能？** 完成第一步和第二步即可开始工作，第三步可以留到真正需要本机实算时再做。

---

## 环境前提一览

- **AI 助手**：任意支持读写本机文件、执行本地任务并接入本地 `stdio MCP` 的客户端（如 OMP Agent、VS Code / Copilot、Claude Desktop、Cursor 等）。
- **基础软件**：Windows 推荐安装 [Git](https://git-scm.com/downloads) 与 64 位 [Python 3.12](https://www.python.org/downloads/)（兼容 3.12–3.14）。如果电脑上还没装，也可以直接让第一步里的 AI 先帮你检查并给出安装链接。
- **实机求解前提（仅第三步）**：Windows 本机已安装 **Ansys Fluent 2024 R2（24.2.0 SP0）** 且具备可用许可。当前实机自动求解面向已验证的稳态、压力基、单流体设置。

<a id="install"></a>
## 一步到位：给 AI 的首次安装与接入总 Prompt

如果你希望 AI 连续帮你完成“第一步 + 第二步”，在 AI 助手中打开一个**专用于本项目的独立文件夹**，直接发送：

```text
请帮我安装并接入 https://github.com/1liuyue/omp-fluent-mcp-skills 。
先检查当前目录、Git、Python 3.12–3.14 和已有虚拟环境；不要覆盖我已有的工作，只在仓库独立的 .venv 里安装。
我的主要用途是【离线读结果 / 论文出图 / 后续本机 Fluent 实算】，请只安装对应的依赖选项。
安装完成后，运行 6 个离线示例，告诉我哪些检查通过、哪项错误输入被正确拦截。
在我确认后，再为当前 AI 客户端接入本项目的本地 MCP 服务，且仅开放【我选定的项目目录】。
最后用真实的只读工具调用验证连接，用日常语言告诉我现在能做什么、实算还缺什么。
全程不要启动 Fluent，不要修改本机许可配置。
```

<a id="update"></a>
## 后续更新：从 GitHub 拉取最新版本到本地

当你电脑上已经安装过 OMP Fluent，想把 GitHub 上的最新功能、文档、记忆卡或修复同步到本机时，直接把下面这段话发给 AI 助手（无需手敲任何 Git 或 pip 命令）：

```text
请帮我把本机的 OMP Fluent 仓库（【仓库所在目录，若当前已在仓库根目录可删去此括号】）从 GitHub（https://github.com/1liuyue/omp-fluent-mcp-skills）更新到最新版本。

请按以下安全步骤执行：
1. 先检查后台是否还有正在运行的 Fluent Worker，并检查本地仓库是否有未提交的修改或新增文件。如果有未保存改动或正在运行的计算，先停下来告诉我，绝不要强制覆盖我的本地文件、个人配置（如 .mcp.json、.omp/config.yml）或历史计算目录（Run）。
2. 先从 GitHub 获取最新更新摘要，告诉我远程有哪些新提交和主要变化；确认安全且本地分支干净后，以无损快进方式（fast-forward）拉取更新。
3. 拉取完成后，仅在仓库现有的独立 .venv 中按我之前安装过的依赖选项重新安装，执行依赖无冲突检查（pip check）与离线发布门禁校验（Suite A）。
4. 最后用通俗语言告诉我：这次更新了哪些内容、是否需要重启或刷新 AI 客户端以加载最新工具/记忆卡，以及所有检查是否全部通过。全程不要启动 Fluent 或修改本机许可配置。
```

<a id="connect"></a>
<a id="live"></a>
<a id="approval"></a>
<a id="run"></a>
<a id="results"></a>
<a id="study"></a>
## 关键操作速查（进入下一步）

- **如何开始真实求解？** 直接提出仿真任务即可，正常执行无需手动批准；仅需方案时明确说“不启动 Fluent”。详见[使用指南 · 自主执行与监控](../usage/02-approval-and-solve.md)。
- **如何从模型走到报告？** 详见[使用指南总览](../usage/README.md)。
- **想先跑通一个公开示例？** 请前往[Demo 专属提示词库](../../demo/prompts/README.md)。

---

<details>
<summary>技术参考：标准本地 MCP 配置模板（供 AI 助手自动合并或开发者排障使用，普通用户无需手改）</summary>

AI 助手在第二步接入工具时，会自动按以下标准结构将 `omp-fluent` 合并到客户端配置中（不会覆盖其他 MCP 服务）。路径中的 `D:/CFD/...` 需替换为本机实际绝对路径：

**OMP 等使用 `mcpServers` 的客户端（`.mcp.json`）**：

```json
{
  "mcpServers": {
    "omp-fluent": {
      "command": "D:/CFD/omp-fluent-mcp-skills/.venv/Scripts/python.exe",
      "args": ["-m", "pyfluent_mcp_compat.server"],
      "env": {"OMP_FLUENT_ALLOWED_ROOTS": "D:/CFD/projects"}
    }
  }
}
```

**VS Code 工作区客户端（`.vscode/mcp.json`）**：

```json
{
  "servers": {
    "omp-fluent": {
      "type": "stdio",
      "command": "D:/CFD/omp-fluent-mcp-skills/.venv/Scripts/python.exe",
      "args": ["-m", "pyfluent_mcp_compat.server"],
      "env": {"OMP_FLUENT_ALLOWED_ROOTS": "D:/CFD/projects"}
    }
  }
}
```

完整示例见仓库根目录 [.mcp.example.json](../../.mcp.example.json) 与 [.vscode/mcp.example.json](../../.vscode/mcp.example.json)。

</details>
