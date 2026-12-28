# 第十二阶段 · 独立复审三档稳态终解

当[三档稳态计划](phase12-network-setup.md)的三个 Run 都已有完整终解时，可以在启动瞬态前复审。此处使用 `time_steps=[]` 的原始索引。命令不会启动 Fluent、改变权限或读取实验答案。

```text
omp-fluent workflow steady CAMPAIGN --root ROOT --request-sha256 INDEX_PIN --plan-sha256 PLAN_PIN --output ROOT/review
omp-fluent workflow verify-steady CAMPAIGN --root ROOT --request-sha256 INDEX_PIN --plan-sha256 PLAN_PIN --output ROOT/review --manifest-sha256 MANIFEST_PIN
```

首次输出须在项目外的新目录。留存第一条命令返回的 `manifest_sha256`。第二条命令复查原目录，从已绑定的终解与网格重算所有量并重绘，逐文件核验摘要。两条命令均不接受揭盲文件、实验评分或全流程数值验收开关。含三个时间步的计划应使用[完整复审](phase12-network-review.md)。

## 如何判断结果

读 `review.md` 和 `evidence.json`。演算或重绘成功不代表流动通过。报告分别列出迭代停止原因、质量不平衡、y⁺、回流告警、末窗散差、后续诊断和每个工程量的网格判据。未收敛的值只供定位问题。终解回执摘要可用于选择[瞬态初始场](phase12-network-restart.md)。独立实验和时间统计均保留未评价状态。

- 三档实测等效尺寸按单元平均体积开立方计算。相邻比至少 1.3。质量误差 0.1% 和 y⁺ 第 95 百分位 1 为图中参考线。
- 收敛、壁面、回流、同核与守恒证据均满足后，还需检查相邻末窗散差和网格差。散差占比上限 25%。GCI 须有有效收敛模式，渐近比在 0.95 至 1.05 内。中细档终值相对差及两档 GCI 上限均为 2%。中细差以细档绝对值归一，细档为零时保留未定。
- 压降、出口净流量、分流比各选已定义的中细相对差最大者作图，其余全部列入表格。图中不拟合曲线。实心方块标记联合停止，空心圆标记达到迭代上限。所有质量误差均为正且含阈值的最大最小比达到 50 时，质量图采用对数纵轴。零值保留在线性轴上。
- 独立 PDF、SVG、600 dpi PNG 及 CSV 在 `figures/`。程序核对每个数据点的 Run、尺寸、数值与停止原因，检查 85 mm 栏宽、8 pt 字体与嵌入、边界和文字相交。彩色和灰度预览供人工校样。点图无连续色标。
