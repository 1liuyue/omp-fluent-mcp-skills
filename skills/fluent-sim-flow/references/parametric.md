# 研究计划、成员身份与逐点推进

## 先选分支，不靠目录猜成员

- 单个项目分支：`omp-fluent init-run --project-dir <project_dir> --from-parent <parent_run_id> --decision "<分支理由>"`。核对 `parent_checkpoint_rel`、父身份与回执，不用工作目录推断检查点。记录父关系不等于读取父解；追加迭代看[续算](recovery.md)。
- v2 监控稳态研究：先 `omp-fluent study preview <project_dir> --plan <plan.json>`。核 `variables` 绑定既有边界字段、SI 上下界、完整 `points` 或[筛选方案](optimization.md)、目标权重和观察窗、计划摘要与核秒预留。无隐式笛卡尔积。仅规划或干跑到此，不创建控制 Run。系统加密用 STEP，`scale` 只改网格尺寸而非物理几何。
- v3 区域研究：`omp-fluent regional-study prepare <project_dir> --plan <plan.json>` 会生成独立冷启动分支，不是预览。保留基线、原计划和冻结顺序；逐 Run 按区域路线独立执行。`omp-fluent regional-study evaluate <project_dir> --runs <run_a> <run_b>` 只读复核所列成员。核 `plan_sha256`、`definition_sha256`、`runs`、`all_qualified` 和 `group_met`；子集不能补齐分母，`legacy_membership_unverified` 不能推断全组。

## 普通 v2 研究

基线须冷启动且各阶段有监控。`pressure_drop` 是 `role` 减 `reference` 的静压差；`mass_flow` 是流入为正的净流率；`uniformity` 指明组分。`area` 按面面积，`mass` 平均按面质量通量绝对值，缺面或零分母不插补。实测值与 `measurement_uncertainty` 用目标原单位成对给出。

1. 执行任务用 `omp-fluent study create <project_dir> --plan <plan.json>`，按返回的控制 Run 执行 `omp-fluent study run <control>`。控制 Run 不求解，成员逐点自动准入、串行执行；不逐点提案或审批。指定 `--point <name>` 只处理该点。`warm_from` 仅指向在先、同尺度、终解证据合格的冷启动点；核对父终解和边界差异，不重新初始化，不静默退到冷启动。
2. 重开用原控制 Run。`--resume` 只续接已对账的 `resumable` 或重试尚无求解事务且允许重试的受阻 Job；已提交不重算。改计划另建研究；身份冲突、已发布成员缺失或被替换时停，不以同名目录补点。创建中断只按原请求恢复。
3. `omp-fluent study report <control>` 只读重算；`--plot` 会写控制 Run，核 `deliver`。按 `assessment` 分列计划、选中、未选、缺失、执行、提交、数值达标、证据完备、可比较、交付、失败与受阻点，再报 `research_goal_met`。`report_generated` 或部分成功不证明全组通过。`usage` 中缺账或未结算的总量不作零，`measured` 只作小计。统一可比图件的基底、单位和色标，非平面端口不强投影。

## 有固定 Workflow 请求的工况组

`omp-fluent workflow schedule <request> --root <root> --request-sha256 <请求摘要> --plan-sha256 <计划摘要> --disk-reference <根内相对参考路径>` 只查询。核对 `stage`、`run_id`、`disk_plan`、`host`、`required_actions` 和 `admission`。

- `automatic_on_advance`：兼容字段 `independent_grant_required` 不要求人工批准；`active` 只说明已有区间。任务要求执行且其他条件满足时，把 `schedule` 换成 `advance`，保留完全相同的参数，追加 `--run-id <本次下一点>`。每次只推进该点，核 `completed_one`、`outcome` 和 `requirements_met` 后重新查询。
- `blocked` 查 `admission.reason` 和 `next_action`。`complete_delivery` 只补交付；`reconcile_job`、`reconcile_execution`、`review_resource_usage` 分别核作业、外部退出或用量。`campaign_advance_required` 回原计划，不能用普通 Worker、改计划或换 Grant 代替。停止范围、旧主失联与预算不明按[恢复](recovery.md)处理。
- `complete_for_plan` 只表示当前计划执行结束。核 `group_assessment` 和下一步是否还缺时间层或回放。`reviewed` / `verified` 只说明复核动作完成，历史回执、当前场复验、数值达标和实验对照分列；未独立发布的实验资料保持封存。

## 时间研究

先 `omp-fluent time-step-study <parent_run>` 看 `blockers` 与 `proposed_stage`。实际派生才用 `omp-fluent prepare-time-step <parent_run> <new_slug>`；默认细化步长，延长采样用 `--extend-stride <步距>`，只收紧残差用 `--tighten-residuals <因子>`，不混用。核对原始共同初场，不把上一时间层末场当下一层初场；新分支不继承 Grant。内步未收敛时先解决时间分辨率，不靠延长统计掩盖。见[瞬态复核](convergence.md)。
