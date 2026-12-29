---
name: verify-pyfluent-compat
description: 内部维护校验技能：核查 31 工具 MCP 表面一致、L0-L5 会话层隔离、纯注解规范与 Fluent 24.2 SP0 profile 锁定。
---

# verify-pyfluent-compat

## When to use

- 修改 `src/pyfluent_mcp_compat/`、`catalog.py`、`server.py`、`profile.py` 或 MCP 配置后执行仓库级兼容性回归核验。

## When not to use

- 日常用户 CFD 仿真任务（内部维护专用，不随用户 Skill 清单暴露）。

## Execution workflow

1. 用仓库环境运行 `python scripts/check_tool_surface.py`，核对手工真源 `catalog.py`、派生物、直接分发与 SDK v2 独立 stdio 的真实 `tools/list`。比较 31 名称、说明、必填、默认、枚举、类型、范围、封闭对象及纯注解。
2. 用 `python -m unittest tests.test_c_protocol tests.test_c_skills tests.test_mcp_surface_and_hardening tests.test_skill_tool_examples` 核对实际调用、错误与副作用。分发变化加 `tests.test_d_distribution`：有无扩展都只给四个用户技能与公开引用，不能带内部技能。发布时按仓库门禁去重。
3. 主机核验在明确范围内另做。`omp-fluent profile verify` 检查锁及资格，不验证许可；`doctor --check-license` 会启动 Fluent，不属于零许可检查。

## Failure handling

- 仅在确认目录变更合法后 `python scripts/check_tool_surface.py --sync`，再跑协议验证。`tool_surface_contract` 漂移会使旧 SP0 资格失效；保留原锁，待重新验证。不能以漂移触发许可修复，也不以 `PROBE_PASS` 恢复资格。

## Completion criteria

- 报告直接调用、真实传输与隔离分发的实测结果。未验证的实机项单列，不把离线通过写成主机通过。
