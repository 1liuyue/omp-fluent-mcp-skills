---
name: verify-recovery-safety
description: 仓库内部维护：回归核查 RecoveryStateMachine 的硬停、单变量、预算及调用方证据。不用于日常故障诊断或实机恢复。
---

# verify-recovery-safety

## When to use

- 修改 `src/omp_platform/recovery/state_machine.py` 或任何自动恢复/异常诊断逻辑后执行安全属性复核。

## When not to use

- 日常用户仿真发散排查（请使用 `fluent-sim-flow` 及其 `references/recovery.md`）。

## Execution workflow

1. 以 `src/omp_platform/recovery/state_machine.py` 的硬边界及冻结策略为准，核实非法残差、超限、多变量、缺检查点、恶化及试图放宽标准的处理。不在技能中维护阈值副本。
2. 运行 `python -m unittest tests.test_p1_kernels tests.test_m2_resilience tests.test_convergence_diagnostics`。核查只读诊断无执行副作用，恢复仍受授权、预算、所有权与事务约束。
3. 涉及经验提取时加 `tests.test_memory_feedback tests.test_d_memory_lifecycle`；区分验证回滚、人工处置、真实调整段和后续窗口，拒绝错配或模拟证据晋升。

## Failure handling

- 任一安全不变量失效即阻断合并，严禁通过放宽阈值绕过测试。

## Completion criteria

- 列出实际覆盖的状态、调用方和静态门禁结果。离线反例通过不等于形式化证明或实机验证。
