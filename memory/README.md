# OMP Fluent 渐进式工程记忆库（`memory/`）

本目录是 OMP Fluent 的规范知识真源（命名空间 `omp-public/*`），整体随仓库推送至 GitHub，并在构建 wheel 时自动打入 `omp_fluent_mcp/_bundled_memory/`（显式排除隔离区 `candidates/`）。

## 目录结构

- `schema/`：Frontmatter 字段契约（[card-frontmatter.schema.json](schema/card-frontmatter.schema.json)）
- `concepts/`：CFD 核心概念与核验标准（12 张原子卡片：$y^+$、网格质量、收敛与守恒、Fluent 连续性残差缩放、无量纲简化判据、管道流场畸变指标、等面积布点、流量计布置误差、超声波 Gauss-Jacobi/OWICS 权重推导、示踪气体稀释法、速度剖面验证指标、后处理平均与插值）
- `presets/`：按物理工况参数化的标准阈值预设（1 张：`MeshProfile`）
- `selectors/`：模型与方法选型决策树（3 张：湍流模型、3 种正交网格方法、EN ISO 16911-2 流场预调查）
- `heuristics/`：发散诊断与单变量恢复矩阵（1 张）
- `recipes/`：离线巡检与高频操作配方（2 张：零许可离线巡检、Fluent 2024 R2 多负荷参数化设计点）
- `contracts/`：裁决上限与带外授权边界契约（1 张）
- `pitfalls/`：已验证的 Fluent 24.2 SP0 / PyFluent 踩坑免疫卡（34 条，随 Flywheel 持续演进）
- `candidates/`：**隔离区**（Pitfall Replay Flywheel 自动蒸馏产物，不参与正式召回，不打入 wheel；人工审阅后经 `omp-fluent memory promote-pitfall` 晋级至 `pitfalls/`）

## L0 / L1 / L2 按需召回与叠加层

1. **零静态索引漂移**：运行时由 `MemoryStore` 动态扫描内存建 L0 目录，**不提交 `index.json`**。
2. **三层按需加载**：
   - `L0`：目录清单（`id`/`title`/`stage`/`tags`/`summary`）
   - `L1`：按当前仿真阶段（`L0`–`L5`）、标签或关键词召回 Top-K 摘要（60–80 token/条）
   - `L2`：仅对命中的 1–2 张卡片按需读取正文
3. **叠加层规则**：
   - 本机用户层：`user/*`
   - 项目私有层：`projects/<slug>/memory/`（`project/<slug>/*`）
   - 若覆盖上游卡片，**必须**在 Frontmatter 中显式声明 `overrides: omp-public/...`；同层重名或悬空 `overrides` 一律 Fail-Closed 报错。
