# 2 · 把 OMP Fluent 接给 AI

[安装与检查](01-project-config.md) · [使用自己的项目](README.md#run) · [可选：独立审查](03-model-connect.md)

**目标**：让客户端真正列出工具、读取一条工程记忆，而不是让模型复述 README。只使用命令行可以跳过本页。OMP Agent 是客户端之一，不由本项目安装。其他客户端请先确认当前版本支持启动本地 **stdio MCP** 进程，仅支持远程 URL 的客户端不能直接使用下列配置。

## 让 AI 帮忙接入

```text
客户端是【名称及版本】，仓库在【绝对路径】，只允许访问【可信项目目录】。
先查这个客户端是否支持本地 stdio MCP、配置文件格式和服务工作目录；不支持就停。
检查 .venv 中的 Python 与 omp-fluent。只展示拟新增的 omp-fluent 条目和配置位置，
遮盖已有令牌，保留其他服务。经我确认再备份并合并，不修改仓库里的 example 文件。
重载后实际列出本服务工具，调用 env_probe 和 api_discover；不启动 Fluent。
```

## 手动配置：只合并一个服务

在仓库根目录运行 `(Resolve-Path .\.venv\Scripts\python.exe).Path`，把结果放进 `command`。下面假设仓库在 `D:/CFD/omp-fluent-mcp-skills`，可信项目在 `D:/CFD/projects`。**替换两处路径**；Windows JSON 用 `/` 或双反斜杠。Linux / macOS 使用 `.venv/bin/python` 的绝对路径。

### OMP 或使用 `mcpServers` 的客户端

按客户端实际配置位置合并，例如本地项目 `.mcp.json`。只复制 `omp-fluent`，不要求启用 FreeCAD 服务。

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

### VS Code 工作区 `.vscode/mcp.json`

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

| 设置 | 如何选择 |
| --- | --- |
| `command` | 虚拟环境 Python 配合上面的 `args`。也可直接用该环境的 `omp-pyfluent-mcp` 可执行文件，此时删除 `args`。`omp-fluent` 是管理 CLI，不是 stdio 入口。 |
| 工作目录 | 在仓库根目录打开客户端或设置服务工作目录。实机时需与 Profile、Worker 一致。指定 Python 绝对路径不会自动切换目录。 |
| `OMP_FLUENT_ALLOWED_ROOTS` | 只选可信的项目父目录。多目录 Windows 用 `;`，POSIX 用 `:`。不设置时依次取配置的 `workspace_root`、服务当前目录。该限制不约束 AI 的其他 shell 工具。 |
| `OMP_FLUENT_CONFIG` | 只在改用非默认用户配置时加入 `env`，填写实际 TOML 路径。不要把模板占位符当真值。 |
| `AWP_ROOT242` | 实机服务和 Worker 须继承同一 v242 根目录。修改环境变量后重启客户端。 |

示例文件：[通用 JSON](../../.mcp.example.json) · [VS Code JSON](../../.vscode/mcp.example.json)。本机配置和访问凭据不提交。FreeCADCmd 用于后台几何检查；让 AI 操作 FreeCAD 建模是[另一条连接](../ai/freecad-geometry.md)。

## 验收：在新会话粘贴

```text
只用 omp-fluent 做只读连通测试，不调用 connect，不创建 Run：
1. 列出该服务的 tools/list，调用 api_discover()，核对 count 与清单。
2. 调用 env_probe()，区分本机可用和缺失的可选组件。
3. 调用 memory_query(mode="l1", stage="L2", query="y+")，给出实际命中的卡片 ID。
4. 调用 api_discover(path="simulation_spec")，列出 source、boundaries、solution 的用途。
任何调用失败请报告工具名、脱敏错误和下一步；不要凭记忆补答。
```

**预期**：服务目录为 29 个工具，能读取 v2 Schema。工具数量不等于已验证的 Fluent 操作数量。支持 MCP Skills 扩展的客户端可发现 `fluent-sim-flow`、`fluent-data-offline`、`journal-figure`、`ansys-license-recovery`；否则按需从 [skills/](../../skills/) 打开对应 `SKILL.md`。不要把内部维护技能当作仿真步骤。

**排障**：

- 服务退出：用同一解释器执行 `-m pip check`；检查 JSON 路径和 `args` 分隔。手动运行 stdio 入口会等协议输入，不会弹出 GUI。
- 有工具但路径被拒：核对实际 Run 的父目录是否被允许，不要放开整个磁盘。演示路径 `demo/.runs/` 与私有 `projects/` 分开授权访问。
- CLI 能找到 Profile、MCP 找不到：比较工作目录及 `AWP_ROOT242`，不要复制别人的锁文件。

连通后可直接[选择任务 Prompt](../prompts/README.md)，无需先购买其他模型。
