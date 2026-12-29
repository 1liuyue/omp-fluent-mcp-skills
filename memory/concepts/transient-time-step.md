---
id: omp-public/concepts/transient-time-step
kind: concept
title: 瞬态时间步长、库朗数与输出采样间隔
aliases: [时间步长, 时间步怎么选, 时间步多大, 瞬态步长, 库朗数, 柯朗数, 采样频率, 采样间隔, 频率分辨率, 每周期步数, 涡脱落频率, CFL, Courant number, time step size, time_step_s]
stage: [L1, L2, L3, L4]
tags: [cfl, courant-number, transient-step-size, sampling-interval, time-step-size]
summary: 按最小物理时间尺度、目标周期与局部网格估算时间步。区分隐式精度建议、显式稳定性和主涡解析区 CFL。另查实际输出间隔、采样时长与减半步长后的幅值和相位。
applies_to: [all]
---

# 时间步、内迭代和采样各控制什么

物理步长 $\Delta t$ 决定推进间隔，每步最大迭代数控制单步求解预算，输出间隔决定能从记录中恢复哪些波动。稳态伪时间和每批步数不能代替物理步长。

## 按计算方式选初值

| 计算方式 | Fluent 2024 R2 建议 | 应查看的证据 |
| --- | --- | --- |
| 一般迭代式隐式瞬态 | 从最短相关时间常数的 1/10 或更小起估。涡脱落或叶片通过可先按每周期约 20 步试算 | 两者并存取更小步长。手册以每步约 5–10 次迭代作效率参考，另看敏感区域 `Cell Convective Courant Number`。不能据迭代数宣称时间精度足够 |
| 显式瞬态 | 步长受 CFL 稳定性约束 | 查求解器根据全域最小局部允许步长给出的限制。不能从隐式参考值或单一平均速度推算稳定上限 |
| LES 等尺度解析模拟（SRS） | 对简单单相不可压、无反应问题，主解析区近各向同性网格以 CFL 约 1 起步。中心差分时宜 < 1 | 重点看目标涡结构所在区域和时间离散耗散。反应、多相、强耦合问题另核对更快过程与模型限制 |

参见 [User's Guide §36.13](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_calc_time.html) 和 [§15.2.4.1–2](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_turb_choosing.html)。通用隐式章节提到敏感区对流库朗数不宜超过约 20–40，这个效率和稳定性参考值不能用作主涡解析区的精度目标。

单向均匀对流可用 $Co\approx\lvert U\rvert\Delta t/\Delta x$ 估量级，$\Delta x$ 沿输运方向。非结构网格要看实际局部场，不能把最薄棱柱的法向厚度配上切向主流速度当作精确 CFL。可压缩显式稳定性还受波速等因素影响。

## 采样够不够

固定步长且每 $m$ 步记录一次，则样本间隔 $\Delta t_s=m\Delta t$，采样率 $f_s=1/\Delta t_s$。均匀采样的可辨频率须低于 $f_s/2$，还需防止更高频率混叠。$N$ 个连续不重复样本的 DFT 频率间隔为 $f_s/N$。变步长应读取实际时间戳，不能把等步数当作等时间。

例如目标 50 Hz，按每周期 20 步得到 0.001 s。每 10 步才保存一次时，采样率只有 100 Hz，目标正落在奈奎斯特边界，某些相位会采成全零。若每步采样并保留 1000 个样本，频率间隔为 1 Hz。提高输出频率不能修复求解步长过大的误差。

## 复核时分别给出结论

1. 按冻结阶段核对 `time_step_s`、`num_time_steps`、`max_iter_per_step` 及实际推进时间。记录步内残差、收支和触顶次数。`batch_time_steps` 只描述分批，另查监控序列实际间隔。
2. 固定网格、模型、时间格式、相同物理时长和过渡段剔除规则，减半步长时相应增加步数。比较同相位的周期量，随机波动则比较相同统计区间的均值、均方根和谱。两步长结果仅支持敏感性说明。
3. 独立延长采样窗口，判断统计量是否稳定。详见[瞬态内迭代和统计收敛](transient-convergence.md)。以上为方案和复核建议，不自动调整冻结计划。
