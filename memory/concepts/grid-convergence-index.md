---
id: omp-public/concepts/grid-convergence-index
kind: concept
title: 三网格收敛指数 GCI 与网格敏感性
aliases: [网格无关性, 网格独立性, 网格敏感性, 网格收敛指数, 表观阶, 三网格, GCI, Richardson extrapolation]
stage: [L4, L5]
tags: [gci, grid-convergence, richardson-extrapolation, discretization-error]
summary: 用相同物理条件下的三套系统加密网格估计表观阶和细网格 GCI。区分百分数与比例，检查渐近范围。振荡、发散或参考值过小时仅报告敏感性。
applies_to: [all]
---

# 三网格收敛指数 GCI 与网格敏感性

比较同一工况、同一位置、同一统计口径的目标量。固定模型、离散格式和收敛要求，确认迭代误差与采样噪声小到足以分辨网格差异。局部加密不能自动代表全域系统加密。逐网格对照[实际 y⁺](yplus-wall-treatment.md)、[层内覆盖](prism-layer-design.md)和[有效粗糙度](wall-roughness.md)。若标准壁函数首层从对数区进入缓冲区，或改变了壁面处理，先解释建模影响，不能直接把全部差异归给离散误差。

## 计算顺序

以 1、2、3 分别代表细、中、粗网格，特征尺寸满足 $h_1<h_2<h_3$。定义 $r_{21}=h_2/h_1$ 和 $r_{32}=h_3/h_2$。同域、相似加密的三维网格可用平均单元体积的立方根估计尺寸。报告实际加密比。

$$
e_{21}=\phi_1-\phi_2,\qquad e_{32}=\phi_2-\phi_3
$$

等比加密 $r_{21}=r_{32}=r$ 且差值同号、随加密减小时，表观阶为

$$
p=\frac{\ln\lvert e_{32}/e_{21}\rvert}{\ln r}
$$

不等比加密时按同一主导误差项 $\phi(h)=\phi_0+C h^p$ 求解下式，不能代入平均加密比。

$$
\frac{e_{32}}{e_{21}}=r_{21}^{p}\,\frac{r_{32}^{p}-1}{r_{21}^{p}-1}
$$

细网格 GCI 的百分数读数为

$$
\mathrm{GCI}_{21,\%}=100\,F_s\frac{\lvert e_{21}/\phi_1\rvert}{r_{21}^{p}-1}
$$

三网格估阶时项目默认 $F_s=1.25$。例如粗、中、细的结果依次为 116、104、101，加密比均为 2，可得 $p=2$，细网格 GCI 约为 1.238%。`gci_fine_pct` 已乘 100。GCI 不是指定覆盖概率的区间，不能无依据地除以固定系数换成标准不确定度。

## 何时只报告敏感性

- `compute_gci` 按粗、中、细顺序接收结果。数据缺失、差值为零、振荡、发散、加密比不大于 1、参考值接近零或表观阶不在项目范围 $1\le p\le2$ 时，不出具有效 GCI。对近零量另报有单位的绝对差。
- 等比时检查 $\mathrm{GCI}_{32}/(r^p\,\mathrm{GCI}_{21})$ 是否接近 1。结合更多网格、解的平滑性和误差预算判断渐近性。机械检查通过仍需解释目标量是否满足容差。

参考 [NASA 网格收敛教程](https://www.grc.nasa.gov/www/wind/valid/tutorial/spatconv.html)。
