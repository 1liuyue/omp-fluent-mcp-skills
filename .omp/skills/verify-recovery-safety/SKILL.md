---
name: verify-recovery-safety
description: 内部维护校验技能：形式化核查 omp_platform.recovery.RecoveryStateMachine 的硬边界停机、单变量约束与预算上限。
---

# verify-recovery-safety

## When to use

- 修改 `src/omp_platform/recovery/state_machine.py` 或任何自动恢复/异常诊断逻辑后执行安全属性复核。

## When not to use

- 日常用户仿真发散排查（请使用 `fluent-sim-flow` 及其 `references/recovery.md`）。

## Execution workflow

1. 核查全部 5 类硬边界（`negative_cell_volume`、`nan_or_inf`、`license_lost`、`mesh_topology_corrupt`、`physics_assumption_change`）及负残差均立即停机。
2. 核查多变量同时修改、缺少有效检查点、尝试次数超限、残差恶化与放宽验收标准动作均被阻断。
3. 运行 `py -3.12 -m unittest tests/test_p1_kernels.py` 与 `py -3.12 scripts/check_all.py --group all`。

## Failure handling

- 任一安全不变量失效即阻断合并，严禁通过放宽阈值绕过测试。

## Completion criteria

- 全部恢复状态机回归测试与静态检查 100% 通过。
