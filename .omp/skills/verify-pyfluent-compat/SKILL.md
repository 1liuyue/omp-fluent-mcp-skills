---
name: verify-pyfluent-compat
description: 内部维护校验技能：核查 29 工具 MCP 表面一致、L0-L5 会话层隔离、纯注解规范与 Fluent 24.2 SP0 profile 锁定。
---

# verify-pyfluent-compat

## When to use

- 修改 `src/pyfluent_mcp_compat/`、`catalog.py`、`server.py`、`profile.py` 或 MCP 配置后执行仓库级兼容性回归核验。

## When not to use

- 日常用户 CFD 仿真任务（内部维护专用，不随用户 Skill 清单暴露）。

## Execution workflow

1. 运行 `py -3.12 scripts/check_tool_surface.py` 验证 29 工具纯注解、扁平 Schema、派生文件零漂移与黑盒 `list_tools()` 一致。
2. 运行 `py -3.12 scripts/check_all.py --group all` 验证架构、记忆、Skill 与全部离线单测。
3. 若本机存在 Fluent 24.2 SP0，运行 `omp-fluent profile verify` 核查 `profile-lock.json` 哈希一致。

## Failure handling

- 若 `expected-tools.json` 或 `tool-dependency-graph.json` 漂移，先确认变更合法再执行 `py -3.12 scripts/check_tool_surface.py --sync`。

## Completion criteria

- `check_tool_surface.py` 与 `check_all.py --group all` 全部返回 `PASS`。
