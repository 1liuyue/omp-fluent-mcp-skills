---
id: omp-public/pitfalls/PF-SP0-TRANSIENT-RESIDUAL-ECHO
kind: pitfall
title: PF-SP0-TRANSIENT-RESIDUAL-ECHO
stage: [L3, L4]
tags: [pitfall, transient, sp0, residuals, dual-time]
summary: SP0 双时间步日志可能在新步重复打印上一物理步的末行残差。核对迭代编号、剩余预算和物理时间，防止将回显行算成额外内迭代。
applies_to: [all]
severity: blocker
symptom_patterns:
- invalid_transient_inner_iterations
- transient_step_count_mismatch
code_patterns:
- dual_time_iterate
auto_action: inspect_transient_step_history
---

## 现象

Fluent 24.2 SP0 build 10192 的双时间步日志会在内迭代后打印 `Flow time`。下一步开始时，表头下可能出现前一步的终值，迭代号和残差未变，末列剩余次数已恢复为完整预算。分批后首行也可能出现同样的回显。

## 复核方法

按时间标记分组。只在步首对照上一行的迭代号与残差，跨文件首行则核对完整内迭代预算。观察到预算下降后计入实际工作量。独立检查实际步数、流动时间和每步收敛标记。禁止因达到步数或内迭代预算就宣告收敛。
