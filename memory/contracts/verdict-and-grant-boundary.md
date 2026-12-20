---
id: omp-public/contracts/verdict-and-grant-boundary
kind: contract
title: 裁决上限与带外授权安全边界契约
stage: [all]
tags: [contract, verdict, grant, security, out-of-band]
summary: AI 与机械检查最高仅可推进至 EVIDENCE-COMPLETE；激活 Permission Grant 与签发 Physical PASS 必须经带外 CLI 人工确认。
applies_to: [all]
---

# 裁决与授权边界契约

1. **统一裁决枚举**：所有代码必须从 `omp_platform.verdicts.Verdict` 导入，禁止硬编码字面量。
2. **机械裁决上限**：自动化验证最高只能产出 `EVIDENCE-COMPLETE`，绝不可自行签发 `PASS`。
3. **防自授权**：MCP 工具只能调用 `grant_manage(action="propose")` 生成 `challenge_nonce`，激活授权必须由人工在带外执行 `omp-fluent grant approve`。
4. **未知中断冻结**：一旦 Saga 事务进入 `unknown-interrupted`，所有后续写操作与检查点清理立即冻结，直至人工通过 `omp-fluent recover-tx` 显式核销。
