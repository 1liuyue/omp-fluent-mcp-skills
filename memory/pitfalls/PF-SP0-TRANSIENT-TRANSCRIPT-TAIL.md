---
id: omp-public/pitfalls/PF-SP0-TRANSIENT-TRANSCRIPT-TAIL
kind: pitfall
title: PF-SP0-TRANSIENT-TRANSCRIPT-TAIL
stage: [L3, L4]
tags: [pitfall, transient, sp0, transcript, dual-time]
summary: 双时间步流式日志可能缺失批末物理时间。优先使用求解器原生文件，关闭后复核每步结束时间、步号和实际内迭代数。
applies_to: [all]
severity: blocker
symptom_patterns:
- transient_step_index_mismatch
- incomplete_transient_transcript
- transient_flow_time_mismatch
- transient_batch_replay_mismatch
- Incomplete iteration history without verified convergence
- sample_missing_after_resume
code_patterns:
- dual_time_iterate
- stop_transcript
auto_action: inspect_transient_step_history
---

## 现象

在 Fluent 24.2 SP0 build 10192 和 PyFluent 0.45.1 上曾观察到批末残差尚未收齐，文件已结束。最后一个时间步只有内迭代行，缺少 `Flow time` 和物理步号。流式客户端的 `stop()` 会先注销回调，求解命令返回本身无法证明异步日志已全部写入。

稳态分批监控也可遇到同样的截尾。残差表最后一列仍为 1，没有求解器收敛标记。暂停后重采样只会重读同一批已关闭的文件，不能据此补推最后一行。

## 处理

续算时，SP0 可能在剩余迭代数仍为整步上限时回显前一步的末行和 `! <iter> solution is converged`。跳过回显行和它的标记。每读到新残差行就撤销先前标记，只承认与本步最后一条实际迭代行编号相同的收敛消息。冷回放也要从原生日志重新解析，核对实际迭代次数、末行数值和物理时间。不能仅靠历史摘要里的布尔值签收。

用当前自有会话的 `settings.file.start_transcript` 和 `stop_transcript` 成对记录受控求解区间。文件关闭后核对时间步总数、每步物理时间、连续步号、每步内迭代数和独立读取的求解器时钟。缺少时间标记时拒收该批，不补写最后一行，不用计划时间代替实测值。

稳态和瞬态共用求解器原生日志。稳态按剩余迭代计数和原生收敛标记复核实际工作量。重采样仍无法证实批末时，等待受控回滚并确认未决状态已清除，再按冻结规格重新预览。

时序样本和 Case/Data 检查点分别验收。发生回滚后，保留下来的时序仅供诊断。只有实际存在且通过哈希、配对与重启时间核验的检查点才可用于新 Run 续算。
