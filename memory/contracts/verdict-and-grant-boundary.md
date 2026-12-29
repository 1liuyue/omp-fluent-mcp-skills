---
id: omp-public/contracts/verdict-and-grant-boundary
kind: contract
title: 任务范围、证据完整性与物理签核
stage: [all]
tags: [contract, verdict, security, signoff, evidence]
aliases: [签核条件, 门禁裁决, 物理签核, 执行权限, 带外授权, Physical PASS]
summary: 明确委托按本次范围自主执行，遵守只读和指定停止点。机械检查最高为 EVIDENCE-COMPLETE。PASS 另需当前完整复核与签核资格，两种裁决均须有客观证据。
applies_to: [all]
---

# 任务范围、证据完整性与物理签核

## 先核对当前任务

- 以明确委托和 `run_status.task` 核对指令、停止点与用量。只读、仅规划、仅建网或已请求停止时，不因规格中还有后续步骤而继续。Planner 只读提出冻结建议，Runner 通过受控入口应用，Reviewer 独立只读复核。卡片不是执行指令。
- 明确委托的实算按冻结规格、当前层、资源与任务范围自主执行，无需人工激活 Grant 或预开会话。先核对只读锁、急停、在途任务和事务状态。几何晋级仍须双签核，编译 UDF 须纳入冻结规格和受控回读。
- 超限、输入改变或活跃进程占锁时报告原因。换 Worker、换 Run 或改键都不能扩大任务范围。

## 停止与对账

暂停不等于终止，停止请求不证明在途工作已停。断连、当前尝试缺少退出证明、用量缺证、事务待核销分别报告。旧退出记录或重建同名目录不能消除阻断。

事务为 `unknown-interrupted` 时冻结常规写入和检查点清理。保留证据，拒绝接管活跃进程。通过 `recover_tx` 或 `omp-fluent recover-tx` 对账，核对恢复状态后再决定下一步。`mark-aborted` 仅记录中止，不能证明已回滚。

## 分开报告结果

- `command_outcome` 只回答本次命令是否达到目的。按当前 `assessment` 分别核对执行、提交、数值、证据、交付和签核。单项机械检查最高为 `EVIDENCE-COMPLETE`，例如网格交接完成仍需另查求解结果。
- `approve_gate` 与 `omp-fluent gate approve` 都需核对当前冻结快照、输入、事务和客观证据。申请 `EVIDENCE-COMPLETE` 时检查相应门禁，`solve_integrity` 还要求数值验收、证据完整和终态事务提交。`PASS` 需完整复核、`physical_signoff.eligible` 和明确理由。缺证时报告 `reason_codes`，不依赖人工带外令牌，不能沿用历史签核。
- 文件生成、登记、正式发布和当前可用分别说明。单项哈希相符不能证明受控来源，外部导入不是受控求解。诊断报告可在未签核时交付。仅图件或报告失效时补相应交付，不据此重算已提交终解。
