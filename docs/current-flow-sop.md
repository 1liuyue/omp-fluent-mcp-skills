# 工程 CFD 仿真流程 SOP（当前系统 · L0–L4b）

> **核心原则**：模式授权先于副作用 · 证据随运行落盘 · 门禁依赖阻塞下游 · 程序自动核验封顶于 `EVIDENCE-COMPLETE`，具名人工复核后方可签认 `PASS`。标记：**【强制】**代码阻断；**【校验】**检查并记录；**【工具】**只产出结果由调用方使用；**【文档】**文字约定。


---

## 一、三阶段闭环总览图（L0–L4b）

> 闭环由 `gates.schema.json` 的依赖顺序与 `validate_run.py` 的退出码实现；阶段状态不是独立对象。

```mermaid
flowchart LR
    subgraph P1["第一阶段：前置建模与算前校核 (L0–L2)"]
        S0["L0 Frame<br/>init_run.py 冻结 run.json<br/>可选 risk_tier 与 input_provenance"] --> S1["L1 Baseline<br/>环境/适配清单<br/>STEP / mesh_h5 / mesh_quality"]
        S1 --> S2["L2 算前校核<br/>oracle / pitfalls / resources"]
        S2 --> PB["derived/preflight_bundle.json<br/>blockers 非空即 FAIL"]
        S0 --> G0["environment / inputs / baseline_audit<br/>SHA256 + size + mtime + 溯源"]
        PB --> G0
        S1 --> G1{"mesh<br/>mesh.json + 预检乱码/拓扑"}
        PB --> G1
        S2 --> G2{"resource_capacity<br/>abort ∈ memory/commit/disk"}
        PB --> G2
    end
    subgraph P2["第二阶段：受控求解 (L3)"]
        S2 --> S3["L3 Execute<br/>检查点 → 单变量变更 → 有界迭代<br/>events.jsonl + 双精度通量"]
        S3 --> G3{"convergence + conservation<br/>共享收敛裁决 + 变更游标"}
        G3 -- "否：recovery_state_machine.py" --> S3
    end
    subgraph P3["第三阶段：实验验证与交付 (L4)"]
        S3 --> S4["L4a 实测/鲁棒性<br/>field validation / y+ / GCI / OAT"]
        S4 --> G4a{"wall / reference / grid / time / statistic<br/>FAIL 或 C 类翻转回退 L0"}
        S4 --> S5["L4b 可视化与评审<br/>render + vision + acceptance"]
        S5 --> G4b{"figure_table_integrity + delivery<br/>真实修复闭环 + 具名 approver"}
        G4b -- "否：仅重绘图件" --> S5
    end
```

---

## 二、Run 目录与人工视图

新 run 根目录只保留人工需要的四类内容：

```text
<case>-<task>-<MMDD-HHmm>/
├── README.md          # 完整设置、执行记录、结果、证据索引与签核
├── inputs/            # 初始输入文件不可变副本
├── case/              # 当前采用的 case/dat
├── results/
│   ├── v1/
│   └── v2/            # 重新审计或重新出图时递增
└── .evidence/         # 机器证据，人工通常无需查看
    ├── run.json
    ├── manifest.json
    ├── current.json
    ├── gates.json
    ├── events.jsonl
    ├── v1/
    ├── v2/
    ├── checkpoints/
    └── logs/
```

- 重新求解创建新 run 目录；继续迭代留在原 run。
- 重新审计/出图创建 `results/vN/` 与 `.evidence/vN/`，不覆盖旧版本。
- L4a 重写与 run 内重绘自动递增版本，不覆盖旧版本。
- `manifest.json` 是唯一产物索引；`outputs.json` 是兼容投影。
- `current.json` 与 `manifest.current` 指向当前 `Result Version`；机械门禁通过后提升，但签核前标记 `pending-signoff`，Delivery 签核后为 `signed`。
- `derived/*`、`raw/*`、`figures/*`、`qa/*`、`reviews/*` 作为逻辑别名解析到当前结果版本；历史 run 保持旧布局只读兼容。

### 历史 Run 迁移

- 历史 revision 3 run 保持原名、原布局与原退出码，只读兼容。
- 迁移使用 `python scripts/migrate_run.py SOURCE --dest NEW_RUN [--case CASE --dat DAT]`，始终创建新目录。
- 输入复制到 `inputs/` 并重算 SHA-256；求解类 run 必须显式提供 case/dat 对，禁止猜测。
- 旧 `PASS` / `FAIL-ACCEPTED`、图件检查状态与 Permission Grant 全部重置；迁移后必须重新验证并签核。
- 迁移回执写入 `.evidence/v1/receipts/migration.json`，源 run 不允许移动、改名或改写。
- `projects/<slug>/runs/INDEX.md` 是人工查找入口；新 run、迁移、签核与 finalize 自动更新，可用 `scripts/update_run_index.py` 全量补录。
- `list_artifacts` / `show_artifact` / `export_artifact` 提供 manifest 优先的产物视图；文本有界预览，二进制只返回元数据，export 默认拒绝覆盖且禁止写回 run。

### 授权与签认

- 任务开始时询问 `read-only` / `write-approved` / `full-delegation`；未回答默认只读。
- Grant 记录在 `run.json.authorization.grant`，绑定 grantor、任务哈希与契约 revision；撤销、任务变化或 revision 变化即失效。
- `PASS` / `FAIL-ACCEPTED` 必须携带 `signoff`，绑定输入哈希、证据哈希、steps 哈希、criterion 与 observed 值。
- `full-delegation` 下 AI 可出具 `Delegated PASS`，但必须记录 `grant_id` 与 `delegated_by`，不得冒充人类 `Physical PASS`。

### MCP 控制工具与 Step 闸门

- `create_run`：按 `<case>-<task>-<MMDD-HHmm>` 创建 run，冻结 `steps` 与 `steps_sha256`，返回三档权限询问。
- `request_permission_grant`：`request` 只返回询问；`confirm` 必须在明确人类回复后记录 grant。
- `approve_gate`：记录 `Physical PASS`、`FAIL-ACCEPTED` 或 `Delegated PASS`，签认绑定当前输入与证据。
- `revoke_grant`：立即撤销授权。
- `promote_round`：仅在全部声明门禁机械闭合且签认有效时，提升当前 case/dat 与结果版本。
- `GuardedFluentRun` 在写操作前执行 `_require_step`；`iterate()` 必须具备完整 baseline、mesh、preflight 与有效 grant，否则阻断。

## 三、分级执行策略

> `mode` + `premises` 仍决定声明门禁；可选 `risk_tier` 只冻结风险预设，不裁剪模式底限。

| 风险档位 | 预设前提 | 适用场景 | 结论天花板 |
| --- | --- | --- | --- |
| `fast` | `discretization_claim=false` | 快速初筛、只读检查 | `EVIDENCE-COMPLETE`；禁止 `verified` / Delivery `PASS` |
| `engineering` | `near_wall_dependence=true`、`numerical_claim=true` | 工程复核、参数与壁面结论 | 具名签认后方可 `PASS` |
| `delivery` | `discretization_claim=true`、`figures=true`、`near_wall_dependence=true`、`numerical_claim=true` | 正式交付、网格/参考一致性声明 | 全门禁具名签认后方可 `PASS` |

`engineering` / `delivery` 强制非空 `input_provenance`。未传 `--tier` 的历史调用保持原行为；各 `mode` 的门禁底限不变。写模式闭合另需非空 `reviews/decision_audit_trail.md` 且点名 `cfd-runner`。

---

## 四、三阶段六环节执行清单

### 第一阶段：前置建模与算前校核（L0–L2）

#### L0：边界条件溯源与无量纲分析
- 选定 mode 与 decision/deliverables，建立独立运行目录；`init_run.py` 记录输入 `role/path/size/mtime_utc/sha256`，源输入只读。
- 冻结 `premises`、`metrics`/`criteria`、声明门禁、资源与停止上限；`limits.abort.metric` 仅可为 `memory`/`commit`/`disk`。
- `convert_operating_point` 完成标态/工况态换算、密度、Sutherland 黏度、Re/Ma 与多源流量冲突检测；`CONFLICT` 写入预检 bundle 并阻断。
- `input_provenance` 条目校验 `parameter`、`tier∈{A,B,C}`、`source`、`sensitivity`、`dimensionless_proof`；工程/交付档空溯源表直接结构失败，C 类高敏感缺 `sensitivity_evidence` 阻断 Delivery。
- **门禁**：`inputs` 复核源输入非空、未变、记录完整；存在预检 bundle 且 blocker 未获批时，`inputs` / `baseline_audit` / `mesh` / `resource_capacity` / `delivery` 不得升级为 `EVIDENCE-COMPLETE` 或 `PASS`；blocker 按自身 `gate` 字段精准归因。
- **入口**：`init_run.py --tier fast|engineering|delivery`；MCP `cfd_preflight(action="run_bundle")`、`convert_operating_point`。

#### L1：几何预处理与网格质量检验
- `audit_step_geometry` 检查 ISO 头尾、非 ASCII 行、单位、实体计数与水密性；`clean_step_ascii` 拒绝覆盖源文件，生成 ASCII 副本并返回源/目标 SHA256 与 `topology_match`。非 ASCII 未清洗或拓扑不匹配写入 blocker。
- `audit_mesh_h5` 零许可证审计边界面命名、递归 ctype、`____`/U+FFFD 乱码、节点包络与可选 BOI 密度；非 `ok` 或乱码区名写入 blocker。`mesh_quality` 读取 live 网格质量。
- **门禁**：`mesh` 同时读取 `derived/mesh.json` 与预检 bundle；乱码区名或 STEP `topology_match == false` 直接报 `mesh.preflight-failed`。
- **入口**：MCP `audit_step_geometry`、`audit_mesh_h5`、`mesh_quality`。

#### L2：算前物理合理性与计算资源评估
- `physics_oracle_check` 核算 Re 流态、Haaland/Darcy 压降量级、连续性、首层 y+ 与壁面处理一致性；`FAIL` 写入 blocker。
- `query_pitfalls` 按症状/代码与版本检索本地缺陷库，结果随 bundle 落盘。
- `preflight_resources` 实测 RAM、Windows Commit、CPU 与目标盘空间；`FAIL` 阻断，`run.json.limits.abort` 为空时自动补全合法 `commit`/`disk` 红线。
- **门禁**：`resource_capacity` 要求至少一条正阈值、单位与动作，配合 `resource_status.json` 和预检 bundle；未获批 blocker 阻断升级。
- **入口**：MCP `physics_oracle_check`、`query_pitfalls`、`preflight_resources`、`cfd_preflight(action="run_bundle")`。

### 第二阶段：受控求解（L3）

#### L3：受控迭代求解与稳定性监控
- 区分 `resume` 与 `fresh-solve`；一阶迎风初值 → 检查点 → 二阶离散。离散格式、松弛因子等变更写 `events.jsonl` 的 before/after/readback 与 `at_iter`。
- `autopilot_evaluate` 解析 GBK/UTF-8 日志并检测预发散、震荡、停滞、漂移、NaN/Inf；`audit_monitor_out` 计算尾窗漂移与峰峰值，默认上限 1%，支持 `min_iteration`。
- `convergence_verdict.py` 复用纯 stdlib `evidence_checks/convergence.py`，实时与离线 adapter 共用解析、去重、游标与裁决；`solve_outcome` 仅为 `converged|unconverged|stalled|diverged`，monitor `FAIL`/错误使 Convergence 报 `convergence.monitor-unstable`。
- 收敛残差与 `.out` 仅使用 `iter > valid_from_iter` 的窗口；重复迭代先去重，剩余样本少于 6 个时 monitor 为 `UNKNOWN`。
- **算前硬门禁**：`iterate()` 前强制 setup plausibility、冻结 step 证据、preflight、有效 grant 与 active 许可回执；任一项缺失即在 Fluent 调用前阻断。
- **门禁**：`convergence` 与 `conservation` 为同级门禁；上游非正结论阻断其 `PASS`/`EVIDENCE-COMPLETE`。失败仅回退已有检查点并单变量调节；许可错误、负体积、invalid y* 禁止自动调参。
- **入口**：MCP `autopilot_evaluate`、`audit_monitor_out`、`compute_boundary_flux`、`compute_flux_balance`、`evaluate_recovery`；`recovery_state_machine.py`。

### 第三阶段：实验验证与交付（L4）

#### L4a：实测数据验证与鲁棒性分析
- `validate_vs_field` 按 ID 或一维坐标对齐实测与 CFD，输出 MAE/RMSE/Bias/MAPE/R²、极值误差与对比图；提供 `run_dir` 时写 `derived/l4a_field_validation.json`，`FAIL` 注入 `rollback_target="L0"`。
- `audit_yplus_distribution` 按面积加权统计 `[0,1]`、`(1,30)`、`[30,300]`、`>300` 占比、加权分位数与极大值坐标；提供 `run_dir` 时写 `derived/l4a_yplus_audit.json`。
- `compute_gci_sensitivity` 实现 Celik GCI 与 OAT 排序；提供 `run_dir` 时写 `derived/l4a_gci.json` / `derived/l4a_sensitivity.json`，仅回填空的匹配 `sensitivity_evidence`，不覆盖已有路径或篡改 `tier`/`source`。
- C 类主导参数翻转结论时写 `rollback_target="L0"`；对应门禁未具名 `FAIL-ACCEPTED` 时阻断 Delivery。
- `GuardedFluentRun.finalize_and_validate()` 自动扫描 `derived/l4a_*.json` 并投影到对应 gate plan；产物同时登记到 `outputs.json`，无需手工修改 `gates.json`。
- **门禁**：`wall_resolution`、`reference_consistency`、`grid_independence`、`time_step_independence`、`statistical_stationarity` 按前提触发；上游非正结论阻断其升级。
- **入口**：MCP `validate_vs_field`、`audit_yplus_distribution`、`compute_gci_sensitivity`。

#### L4b：结果可视化核查与综合评审
- `render_case_figure` 支持共享或显式色标、平滑云图与插值；子进程前后采样源 case/data 的 `(st_size, st_mtime_ns)`，变化即返回 `source_flowfield_mutated`，成功回执含 `source_flowfield_untouched=true`。
- `audit_figure_vision` 自动挂载于成图，检测空白帧、低分辨率/DPI、禁用色标、色标截断、矢量反向与面片伪影；程序判定为 `revise` 或 `recommend-evidence-complete`，不出 `PASS`。
- `compose_publication_figure` 将 journal 别名映射为合法 `--publisher/--column` 与 `journal_preset`，只消费 critic 的真实 `patch_ops` 与 code；低 DPI、稀疏画布、PDF 超限分别写入 `dpi`、`layout.wspace/hspace`、`style.rasterize_contours`。
- `figure_qc.py` 复算有效 DPI 与跨图色标一致性；`figure_acceptance.py` 要求每图 acceptance 条目、非 `receipt-only` 方法及逐 panel 复核。
- 传入 `acceptance_run_dir` 时，`compose_publication_figure` 自动执行 figure QC 与 acceptance，并返回 `submission_ready`；缺 `outputs.json` 时 QC 明确记为 `SKIPPED`，不会伪装为通过。
- **门禁**：`figure_table_integrity` 与 `delivery` 的 `PASS` 需具名 `approver`、非 `receipt-only` 方法及 `inspected: true`；`validate_run.py --check-inputs` exit 0 是闭合必要条件。
- **入口**：MCP `render_case_figure`、`audit_figure_vision`；`validate_run.py`、`figure_qc.py`、`figure_acceptance.py`。

---

## 五、异常最小回退矩阵

| 失败现象 | 归因层级 | 受控回退路径 |
| --- | --- | --- |
| 工况 `CONFLICT`；工程/交付档溯源为空；C 类缺证明 | L0 | 预检 bundle 落盘并按 `gate` 阻断输入/基线/网格/资源/交付升级；C 类高敏感缺证据阻断 Delivery |
| CAD 非 ASCII、拓扑不匹配、网格乱码区名 | L1 | 清洗副本必须 `topology_match=true`；否则 bundle blocker 与 `mesh.preflight-failed` 阻断 |
| Re 流态/模型冲突、Commit 不足 | L2 | oracle/resource `FAIL` 写入 bundle 并阻断；合法 abort 红线自动补全 |
| 残差震荡/发散、monitor 漂移、通量不守恒 | L3 | 共享收敛裁决与变更游标；仅回退已有检查点并单变量调节 |
| 实测偏差过大或 C 类假设翻转结论 | L4a | 写 `rollback_target="L0"`；无具名 `FAIL-ACCEPTED` 时阻断 Delivery |
| 色标/DPI/遮挡问题或源流场被触碰 | L4b | `compose_publication_figure` 应用真实补丁并重绘；源指纹变化返回 `source_flowfield_mutated`，不得交付 |
