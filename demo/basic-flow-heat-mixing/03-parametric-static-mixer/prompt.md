请按 OMP Fluent 参数研究规范演练「基础流场、传热与混合」官方案例 `03-parametric-static-mixer`：
1. 冻结基准规格 `demo/basic-flow-heat-mixing/03-parametric-static-mixer/spec.json`（官方 `Static_Mixer_main.cas.h5`，双入口静态混合器，含能量方程与监控策略 v3）。
2. 先用 `omp-fluent study preview` 零写入预览显式设计点计划 `study_plan.json`（`Base DP`、`DP1`）与 Sobol 采样计划 `sampling_plan.json`，确认筛除样本理由、核秒预算与各子 Run 零权限继承。
3. 预算与设计矩阵核对通过后，用 `omp-fluent study run` 逐点自主执行，不等待人工批准。
