# 第二步：Agent 的安装与使用（OMP + MCP 与 Skill 挂载）

> 上一步：[第一步：项目的配置](01-project-config.md) · 下一步：[第三步：模型的接入与多角色审查](03-model-connect.md)

---

## 步骤 2.1：安装并验证 OMP Agent 客户端

### 1. 目的
在本地安装 OMP（Oh My Pi / 兼容 MCP + Skills 的 Agent 宿主），确认能在项目工作区中发现 `.omp/` 与 `.agents/skills.json`。

### 2. 给 AI 的 Prompt
```text
请检查本机是否已安装 OMP（或当前使用的 MCP 客户端，如 Claude Code / VS Code / Antigravity / Codex）：
1. 检查客户端配置文件路径，但不要直接覆盖已有配置。
2. 核对仓库根目录的 `.mcp.example.json`、`.vscode/mcp.example.json` 与 `.agents/skills.json`。
3. 告诉我当前宿主客户端类型及推荐的 MCP 配置文件位置。
```

### 3. 预期现象与回执
- AI 准确识别宿主配置文件路径，并确认仓库内 4 个对外用户 Skill（`fluent-sim-flow`、`fluent-data-offline`、`journal-figure`、`ansys-license-recovery`）均可被发现。

### 4. 常见排障
- 客户端未自动读取 `.agents/skills.json`：按客户端文档将 `skills/` 目录加入 Skill 搜索路径（切勿把 `.omp/skills/` 下的内部校验技能暴露给日常仿真会话）。

### 5. 进入下一步前提
已明确本机客户端的 MCP 配置文件路径。

---

## 步骤 2.2：安全合并 `omp-fluent` MCP 服务配置（不覆盖已有服务）

### 1. 目的
将 `omp-fluent`（运行 `.venv\Scripts\python.exe -m pyfluent_mcp_compat.server`）合并进客户端 MCP 配置，同时保留你原有的其他 MCP 服务（如 FreeCADMCP）。

### 2. 给 AI 的 Prompt
```text
请参照仓库里的 `.mcp.example.json`（VS Code 则参照 `.vscode/mcp.example.json`），
将 `omp-fluent` 服务安全合并进我的 MCP 客户端配置文件：
- `command` 填入第一步生成的 `.venv\Scripts\python.exe` 绝对路径；
- `args` 为 `["-m", "pyfluent_mcp_compat.server"]`；
- `env.OMP_FLUENT_CONFIG` 指向第一步生成的本机 `config.toml` 绝对路径；
- 严格保留配置文件中已存在的其他 MCP 服务，修改前先给我看 diff 预览。
```

### 3. 预期现象与回执
- AI 展示合并 diff，经你确认后写入客户端配置，原有 MCP 服务完好无损。

### 4. 常见排障
- 重启客户端后看不到工具：检查 `command` 是否误填了全局 `python` 而非 `.venv\Scripts\python.exe`（后者才安装了官方 `mcp` SDK）。

### 5. 进入下一步前提
重启或重载 MCP 客户端后，能够看到 `omp-fluent` 服务在线。

---

## 步骤 2.3：验证 29 工具面握手与只读探针

### 1. 目的
确认客户端实际拉取到的 `tools/list` 为精确的 29 个纯注解扁平工具，且只读探针 `env_probe` 与记忆召回 `memory_query` 正常响应。

### 2. 给 AI 的 Prompt
```text
请通过刚刚挂载的 `omp-fluent` MCP 服务执行只读验收（不要启动 Fluent，不要修改任何文件）：
1. 调用 `env_probe()`，确认返回 `tool_count: 29` 与 `session_id`。
2. 调用 `memory_query(mode="l1", stage="L2", query="y+")`，确认能够按需召回渐进记忆卡。
3. 调用 `memory_query(mode="pitfalls", error_text="unbound variable pm/boundaries")`，确认踩坑免疫库命中 `PF-FLUX-PM-BOUNDARIES`。
```

### 3. 预期现象与回执
- 3 个只读调用无需人工写授权即可直接返回 `status: "ok"`，且 `tool_count` 为 `29`。

### 4. 常见排障
- 提示 `Official mcp SDK is not installed`：回到第一步确认已在 `.venv` 中执行 `pip install -e .`。

### 5. 进入下一步前提
29 工具握手与 L0 只读探针全部通过 → 进入 [第三步：模型的接入与多角色审查](03-model-connect.md)。
