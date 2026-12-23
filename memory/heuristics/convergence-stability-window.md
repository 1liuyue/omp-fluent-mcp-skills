---
id: omp-public/heuristics/convergence-stability-window
aliases: [稳定窗口, 收敛窗口, 连续达标, stability window]
kind: heuristic
title: 按实测步数核验稳定窗口
stage: [L3, L4]
tags: [stability-window, measured-span]
summary: 用真实迭代号检查跨度，同时限制两窗均值漂移与后窗极差。窗口未满、达上限与联合通过分别报告。
applies_to: [all]
---

# 按实测步数核验稳定窗口

同一稳态设置下，取满足至少两倍 `window` 个样本和 `min_span_iterations` 实测跨度的最短尾段，样本等权，奇数时后半窗多一个。以前窗均值 $a$、后窗均值 $b$ 计算

$$
D=|b-a|,\qquad S=\max(x_{\mathrm{late}})-\min(x_{\mathrm{late}}),\qquad T=T_{\mathrm{abs}}+T_{\mathrm{rel}}|a|
$$

要求 $D\le T$ 且 $S\le T$。每个量均使用自己的单位和容差。项目默认每批请求 10 步，至少跨 50 个实测步，连续 3 批联合通过。即使每批提前停止也不补点。换阶段、恢复调整、断点重启后清空历史。趋势诊断另需至少 6 批，不能推迟已符合要求的联合停止。
