# 任务单：工程 CFD 仿真 SOP 硬闭环升级计划与验收规则（WP1–WP5 / V1–V6）

> 历史实施任务单。当前预算、契约与验收状态以 `.omp/skills/fluent-sim-flow/budget.json`、`references/validator-map.md` 和 `scripts/check_all.py` 为准。

> **任务目标**：将当前仓库（`e:\case\omp`）从“工具齐全但前松后紧（L0–L2/L4a 工具与门禁脱节）”升级为与工程 CFD 校验 SOP（L0–L4b 三阶段六环节）完全一致的代码级硬闭环。
> **关联基线**：[current-flow-sop.md](../current-flow-sop.md)、[SKILL.md](../../.omp/skills/fluent-sim-flow/SKILL.md)、[validator-map.md](../../.omp/skills/fluent-sim-flow/references/validator-map.md)、[gates.schema.json](../../omp_platform/data/gates.schema.json)。

---

## 一、背景与当前差距摘要

对照 2026-12 仓库当时状态（`GuardedFluentRun`、`apply_cfd_transaction`、`set_workflow_phase`、`recovery_state_machine.py`、`figure_acceptance.py`）：

1. **现有优势（必须保留）**：
   - 运行时写保护与事务化：`GuardedFluentRun`（fail-closed 退出门禁）、`apply_cfd_transaction`（原子校验/检查点/自动回滚）、`set_workflow_phase`（在 `frame`/`post`/`audit` 阶段物理隐藏写工具）、`recovery_state_machine.py`（无检查点禁回退、负体积/许可错禁调参）。
   - 交付防伪与护栏：`figure_acceptance.py` 强制逐 panel 非 `receipt-only` 目视验收、`validate_run.py --check-inputs` 复核源输入哈希、写模式强制 `reviews/decision_audit_trail.md` 点名 `cfd-runner`，并接入 Git hooks / CI 静态门禁。
2. **核心差距（“前松后紧”）**：
   - **分级缺失**：未提供 `--tier fast|engineering|delivery` 预设，难以按风险档位一键收紧或裁剪门禁。
   - **L0–L2 Fail-Fast 失效**：`convert_operating_point`、`audit_step_geometry`、`audit_mesh_h5`、`physics_oracle_check`、`query_pitfalls`、`preflight_resources` 仅作为独立工具返回结果，未落盘至 `derived/preflight_bundle.json`，报 `CONFLICT`/`FAIL` 也不阻断进入网格或求解；`input_provenance: []` 为空也可直接放行。
   - **L3 契约缺陷与窗口污染**：`omp_platform/guarded_run.py`（L941, L957）输出 `"limit_cycle_plateau"` 与 `"no_iterations"`，不在 `.omp/skills/fluent-sim-flow/scripts/evidence_checks/convergence.py` 的合法 `SOLVE_OUTCOMES = ("converged", "unconverged", "stalled", "diverged")` 中；`audit_convergence()` 未让 `.out` 漂移 `FAIL` 阻断 `solve_outcome`，且未按 `events.jsonl` 最后一次数值格式/URF 变更游标截断旧迭代窗口。
   - **L4a 缺少回填与回退闭环**：`validate_vs_field`、`audit_yplus_distribution`、`compute_gci_sensitivity` 不自动写回 `derived/` 与 `run.json.input_provenance[].sensitivity_evidence`，也无命中 `FAIL` 或 C 类主导翻转参数时的 `rollback_target: "L0"` 强阻断。
   - **L4b 重绘只读核证缺失**：`render_case_figure` 缺少源 `.cas.h5`/`.dat.h5` 未被修改的机器前后指纹比对，且 `docs/current-flow-sop.md` 需随升级同步。

---

## 二、全局硬约束（执行 Agent 必须逐条遵守）

1. **只读源与运行隔离**：严禁修改任何源几何、网格、`.cas.h5`/`.dat.h5`；测试演练统一写入 `runs/_scratch/`（测完清理）或独立 `projects/<slug>/runs/<case>-<task>-<MMDD-HHmm>/`。
2. **技能脚本预算与零外依**：`.omp/skills/fluent-sim-flow/scripts/` 必须保持纯 Python 标准库，且通过 `lint.py` 预算门禁；当前上限见 `.omp/skills/fluent-sim-flow/budget.json`。复杂逻辑一律放 `omp_platform/`，校验器侧只放精简契约断言。
3. **门禁语义单一来源**：[validator-map.md](../../.omp/skills/fluent-sim-flow/references/validator-map.md) 的硬不变量不可破坏；机械检查最高只给 `EVIDENCE-COMPLETE`，绝不可由代码自动签发 `PASS`；任何 `NaN`/`Inf` 或未探测数据严禁静默归 `0` 或放行。
4. **三处同步机制**：若改 `gates.md` 表格需同步 `python -m omp_platform.gate_schema`；若增删 MCP 工具需运行 `scripts/verify_workspace.py --sync-tools` 并同步 [tool-dependency-graph.json](../operations/tool-dependency-graph.json)。
5. **Windows 沙箱说明**：本机 Windows 沙箱会阻断 Python 3.12 `asyncio` loopback socketpair，因此纯同步命令在沙箱内运行，`mcp-compat/tests`、`verify_workspace.py --mcp-handshake` 与全量 `check_all.py` 按需放行执行。

---

## 三、详细改进工作包（WP1–WP5）

### WP1（P0）：L0–L2 算前聚合落盘与强制前置阻断（实现真正 Fail-Fast）

- **目标**：将 L0–L2 散装预检聚合为可落盘契约 `derived/preflight_bundle.json`，并在求解入口与 `validate_run.py` 中强制阻断带病起算。
- **涉及文件与符号**：
  1. **新增** `omp_platform/preflight_bundle.py`：`run_preflight_bundle(...)`、`PREFLIGHT_BUNDLE_REL = "derived/preflight_bundle.json"`
  2. **修改** `mcp-compat/src/pyfluent_mcp_compat/tool_workflow.py`（L157–L184）：`cfd_preflight_tool` 增加 `action="run_bundle"`（复用已有复合工具入口，不膨胀工具总数）
  3. **修改** `omp_platform/guarded_run.py`（L309–L538）：`GuardedFluentRun` 增加 `run_preflight(...)` 并在 `iterate()` / 写操作前强制检查（`enforce_preflight: bool = True`）
  4. **修改** `.omp/skills/fluent-sim-flow/scripts/evidence_checks/gates.py` & `mesh_wall.py`
- **精确实现要求**：
  1. `run_preflight_bundle(run_dir, *, operating_point_kwargs=None, step_path=None, mesh_h5_path=None, oracle_spec=None, pitfalls_text=None, preflight_kwargs=None)`：
     - 依次调用对应子模块，收集 `checks: dict[str, Any]` 与 `blockers: list[dict]`；
     - 以下任一情况记入 `blockers` 且 `overall_status = "FAIL"`：
       - `operating_point.status == "CONFLICT"`
       - `step_audit.verdict == "FAIL"`，或 `step_audit.non_ascii_line_count > 0` 且未提供已清洗且 `topology_match == True` 的副本
       - `mesh_h5.status != "ok"` 或 `len(mesh_h5.garbled_names) > 0`
       - `physics_oracle.status == "FAIL"`
       - `preflight_resources.verdict == "FAIL"`
     - 无 blocker 且至少一项为 `WARN`/`UNKNOWN` 时 `overall_status = "WARN"`；全过时封顶 `"EVIDENCE-COMPLETE"`（严禁输出 `"PASS"`）；
     - 原子写入 `<run_dir>/derived/preflight_bundle.json`（`allow_nan=False`），若存在 `preflight_resources` 结果且 `run.json` 尚无 `limits.abort`，自动补全合法的 `commit`/`disk` 红线。
  2. `GuardedFluentRun` 在 `mode in {"mesh", "setup", "resume", "fresh-solve"}` 执行首次 `iterate()` 或写变更前：若 `derived/preflight_bundle.json` 存在且 `overall_status == "FAIL"`（且对应门禁无具名 `FAIL-ACCEPTED`），必须抛出 `RuntimeError` 阻断并记录 `events.jsonl`（`status="blocked"`）。
  3. `validate_run.py`（`gates.py` / `mesh_wall.py`）校验：当 `derived/preflight_bundle.json` 存在时：
     - 若 `blockers` 非空，阻断 `inputs` / `mesh` / `resource_capacity` / `delivery` 获得 `EVIDENCE-COMPLETE` 或 `PASS`（新增错误码 `preflight.blocker-unresolved`，除非该门禁为 `FAIL-ACCEPTED`）；
     - 若 `mesh_h5` 检出乱码区名或 STEP `topology_match == False`，在 `mesh` 门禁直接报 `mesh.preflight-failed`。
- **避坑提醒**：
  - 兼容历史既有算例：当旧 run 目录不存在 `derived/preflight_bundle.json` 时，不可误杀既有技能单测；只有当文件存在、或在 `GuardedFluentRun` 新跑 `enforce_preflight=True` 时触发阻断。

---

### WP2（P0/P1）：L3 三联收敛、事件变更游标与 `solve_outcome` 契约修复

- **目标**：修复 `GuardedFluentRun.audit_convergence()` 非法 `solve_outcome` 枚举，强制 `.out` 漂移检查与 `events.jsonl` 变更游标联动。
- **涉及文件与符号**：
  1. **修改** `omp_platform/guarded_run.py`（L887–L989）：`GuardedFluentRun.audit_convergence()`、新增 `_last_numerics_mutation_iter()`
  2. **修改** `.omp/skills/fluent-sim-flow/scripts/evidence_checks/gates.py`（L369–L405）：`_check_convergence_claim()`
  3. **修改** `omp_platform/monitor_audit.py`：`audit_monitor_file()` 增加可选 `min_iteration: int | None = None` 参数，过滤掉 `iteration <= min_iteration` 的变更前数据行
- **精确实现要求**：
  1. `audit_monitor_file(..., min_iteration=None)`：若提供 `min_iteration`，只保留首列迭代号 `> min_iteration` 的行参与漂移与斜率统计，并在返回值记录 `valid_from_iter` 与 `discarded_pre_mutation_rows`。
  2. `GuardedFluentRun` 在每次 `mutating=True` 且非 `iterate` 的求解器设置变更（如离散格式、松弛因子、湍流模型）写入 `events.jsonl` 时，附带当前迭代号 `at_iter`（若无迭代记 `0`）。
  3. `GuardedFluentRun.audit_convergence()` 必须执行**三联裁决**：
     - 读取 `valid_from_iter = self._last_numerics_mutation_iter()`，仅取 `r["iter"] > valid_from_iter` 的残差行 `active_rows` 及同游标过滤后的 `monitor_audits`；
     - 严格映射 `solve_outcome` 到 `SOLVE_OUTCOMES = ("converged", "unconverged", "stalled", "diverged")` 合法四值：
       - 若残差含非有限值或 `transcript_diagnostics` 检出 `diverged` → `solve_outcome = "diverged"`；
       - 否则若 `active_rows` 为空 → `solve_outcome = "unconverged"`（`outcome_detail = "no_post_mutation_iterations"`）；
       - 否则若任一 `monitor_audits[i]["status"] == "FAIL"` → `solve_outcome = "unconverged"`（`outcome_detail = "monitor_drifting_or_nonfinite"`）；
       - 否则若 `c_last > self.limits.continuity_target` → `solve_outcome = "stalled"`（`outcome_detail = "limit_cycle_plateau"`）；
       - 否则 → `solve_outcome = "converged"`；
     - 在 `derived/convergence_check.json` 显式写入 `valid_from_iter`、`outcome_detail`、`monitor_audits`、`active_iteration_count`。
  4. `gates.py::_check_convergence_claim()` 增加校验：若 `convergence_check.json` 中存在 `monitor_audits` 且任一条目 `status == "FAIL"` 或含 `error`，直接报 `convergence.monitor-unstable` 阻断 `EVIDENCE-COMPLETE`/`PASS`。
- **避坑提醒**：
  - 流式监控行可能重复迭代号，必须先按 `iter` 去重再按 `valid_from_iter` 过滤；
  - 若某 `.out` 文件在 `min_iteration` 过滤后剩余 `< 6` 行，`audit_monitor_file` 必须按既有规范返回 `UNKNOWN`（不得伪造漂移 `0.0`）。

---

### WP3（P1）：L4a 证据自动落盘回填与 `rollback_target: "L0"` 闭环

- **目标**：打通 L4a 实测对比、`y+` 分布、GCI 与敏感性分析到 `derived/`、`run.json` 及 `delivery` 门禁的证据回填链路。
- **涉及文件与符号**：
  1. **修改** `omp_platform/field_validation.py`、`omp_platform/yplus_audit.py`、`omp_platform/gci_sensitivity.py`
  2. **修改** `mcp-compat/src/pyfluent_mcp_compat/sop_tools.py` & `tools.py`（声明可选 `run_dir` 写盘副作用）
  3. **修改** `.omp/skills/fluent-sim-flow/scripts/evidence_checks/gates.py`（L441–L465）：`_check_quantitative_delivery()`
- **精确实现要求**：
  1. 给 3 个 L4a 内核函数与对应 MCP handler 增加可选 `run_dir: str | Path | None = None`：
     - `validate_field_vs_cfd(..., run_dir=...)`：当 `status == "FAIL"` 时注入 `"rollback_target": "L0"` 与 `"rollback_reason"`；若提供 `run_dir`，落盘至 `<run_dir>/derived/l4a_field_validation.json`。
     - `audit_yplus_arrays` / `audit_yplus_csv(..., run_dir=...)`：若提供 `run_dir`，落盘至 `<run_dir>/derived/l4a_yplus_audit.json`（保留 `max_location` 与四段面积占比）。
     - `rank_sensitivity(..., run_dir=...)`：当 `dominant_class_c_parameters` 非空时注入 `"rollback_target": "L0"`；若提供 `run_dir`：
       1. 落盘至 `<run_dir>/derived/l4a_sensitivity.json`；
       2. 若 `<run_dir>/run.json` 存在且含 `input_provenance`，自动为匹配 `parameter` 且原 `sensitivity_evidence is None` 的条目回填 `"derived/l4a_sensitivity.json"`（绝不覆盖已有非空路径，绝不篡改 `tier`/`source`）。
     - `compute_gci(..., run_dir=...)`：若提供 `run_dir`，落盘至 `<run_dir>/derived/l4a_gci.json`。
  2. `gates.py::_check_quantitative_delivery()`：
     - 扫描 `derived/l4a_field_validation.json` 与 `derived/l4a_sensitivity.json`（若存在）；
     - 若任一文件含 `"rollback_target": "L0"`，且 `gates.json` 中对应门禁（`reference_consistency` / `delivery`）未按规范签核 `FAIL-ACCEPTED`，直接报 `l4a.rollback-to-l0-required`，阻断 `delivery` `PASS`。
  3. 更新 `tools.py` 中对应 3 个工具描述，显式声明：`Side effects: writes derived/l4a_*.json (and updates run.json input_provenance sensitivity_evidence) when run_dir is supplied.`。
- **避坑提醒**：
  - 写入 `run.json` 前必须做路径安全校验（防止 `run_dir` 越界写到只读源目录），且用 `json.dumps(..., allow_nan=False, indent=2)` 保证严格 JSON。

---

### WP4（P2）：引入轻量 `--tier fast|engineering|delivery` 预设与 L0 强制溯源

- **目标**：在不破坏既有 `mode + premises` 体系的前提下，对齐 SOP 的三档风险分级轨道与非空溯源表约束。
- **涉及文件与符号**：
  1. **修改** `.omp/skills/fluent-sim-flow/scripts/init_run.py`：`init_run(...)`、`main()` 增加 `--tier`（`fast` / `engineering` / `delivery`）
  2. **修改** `.omp/skills/fluent-sim-flow/scripts/evidence_checks/run_schema.py`：校验可选 `risk_tier` 字段
  3. **修改** `.omp/skills/fluent-sim-flow/scripts/evidence_checks/gates.py`：按 `risk_tier` 校验 `input_provenance` 非空与 `fast` 天花板
- **精确实现要求**：
  1. `init_run.py` 不破坏任何既有 CLI 调用（`--tier` 默认 `None`）；当传入 `--tier` 时：
     - `fast`：写入 `"risk_tier": "fast"`，默认 `discretization_claim=False`；
     - `engineering`：写入 `"risk_tier": "engineering"`，默认 `wall_bounded=True`、`reference_comparison=True`（若该 mode 允许）；
     - `delivery`：写入 `"risk_tier": "delivery"`，默认 `discretization_claim=True`、`figures=True`、`reference_comparison=True`、`wall_bounded=True`；
     - 保持 `required_gates(mode, premises)` 自动推导声明门禁。
  2. `run_schema.py`（仅在 `"risk_tier" in data` 且非 `None` 时生效，确保 100% 向后兼容）：
     - 校验 `risk_tier in {"fast", "engineering", "delivery"}`；
     - 若 `risk_tier == "fast"` 且 `conclusion_level == "verified"`，报 `tier.fast-ceiling`（快速初筛不可签 `verified`）；
     - 若 `risk_tier in {"engineering", "delivery"}` 且 `not data.get("input_provenance")`，报 `provenance.empty-for-tier`（阻断空溯源表蒙混过关）。
  3. `gates.py`：若 `risk_tier == "fast"` 且 `delivery.verdict == "PASS"`，报 `tier.fast-delivery-pass`（`fast` 轨道机械封顶 `EVIDENCE-COMPLETE`）。
- **避坑提醒（关键预算约束）**：
  - `.omp/skills/fluent-sim-flow/scripts/` 的 `tool_script_lines` 上限为 `2226`（当前已达 `2221`，**仅剩 5 行余量**），且 `init_run.py` 计入 `tool_script_lines`！
  - 给 `init_run.py` 加 `--tier` 逻辑时，必须同步精简 `init_run.py` 内部冗长注释/空行，或将预设映射字典放进 `gate_table.py`（`core_script_lines` 尚有 260+ 行余量），确保 `lint.py` 的 `tool_script_lines <= 2226` 绝对不超标。

---

### WP5（P2）：L4b 重绘只读流场校验与文档/契约同步

- **目标**：机械验证 L4b 重绘绝不触碰源流场文件，并同步文档实态。
- **涉及文件**：
  1. **修改** `mcp-compat/src/pyfluent_mcp_compat/adapter_viz.py`（L170–L390）：`render_case_figure_tool`
  2. **修改** `docs/current-flow-sop.md`、`.omp/skills/fluent-sim-flow/references/validator-map.md`
- **精确实现要求**：
  1. `render_case_figure_tool` 在调用子进程前后，分别采样 `case`/`data`（或 `manifest` 指向的源 `.cas.h5`/`.dat.h5`）的 `(st_size, st_mtime_ns)`：若前后一致写入 `"source_flowfield_untouched": True`；若意外变化直接返回 `status="error", error_code="source_flowfield_mutated"`。
  2. 更新 `docs/current-flow-sop.md` 中所有已从【工具】/【文档】升级为【强制】/【校验】的条款，并核对 `python -m omp_platform.gate_schema` 无契约漂移。

---

## 四、验收标准与校验规则（V1–V6 门禁，缺一不可）

### V1：仓库静态护栏与脚本预算（强制 `exit 0`）
执行命令：
```powershell
.venv\Scripts\python.exe scripts\check_all.py --group static
```
**通过判据**：
- 输出 `OVERALL: PASS`（6 项全绿：`fluent-sim-flow-lint`、`runs-audit`、`layout-audit`、`config-check`、`tool-graph`、`compileall`）；
- 单独核查 `.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\lint.py` JSON 输出中 `problems == []`，预算上限以 `.omp/skills/fluent-sim-flow/budget.json` 为准。

### V2：全量回归测试套件（强制 `exit 0`，零失败、零跳过掩盖）
执行命令（含 `asyncio` 套件需允许本机 loopback）：
```powershell
.venv\Scripts\python.exe scripts\check_all.py
```
或分项执行并汇总：
1. `.venv\Scripts\python.exe -m unittest discover -s .omp\skills\fluent-sim-flow\tests -p "test_*.py"`
2. `.venv\Scripts\python.exe -m unittest discover -s mcp-compat\tests -p "test_*.py"`
3. `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
4. `.venv\Scripts\python.exe scripts\verify_workspace.py --mcp-handshake`

**通过判据**：全部 `OK`，`runs/workspace-verification.json` 为 `PASS`，`expected-tools.json` 与运行期 `tools/list` 100% 一致，且无任何新增 `skip`/`xfail`。

### V3：WP1–WP5 对抗式行为契约校验矩阵（新增 `tests/test_sop_closure_upgrades.py` 必须覆盖全部 C1–C12）

| 编号 | 对应包 | 测试场景（对抗式正/负例） | 必须满足的可机检断言 |
| :-: | :-: | :--- | :--- |
| **C1** | WP1 | `run_preflight_bundle` 输入冲突流量（`CONFLICT`）或乱码 HDF5 | `overall_status == "FAIL"`，`blockers` 非空，`derived/preflight_bundle.json` 落盘且 `json.dumps(..., allow_nan=False)` 合法 |
| **C2** | WP1 | `run_preflight_bundle` 全项正常 | `overall_status == "EVIDENCE-COMPLETE"`（**严禁等于 `"PASS"`**），`blockers == []` |
| **C3** | WP1 | `GuardedFluentRun` 在 `preflight_bundle == FAIL` 时调用 `iterate()` | 抛出异常阻断执行，`events.jsonl` 记录 `status == "blocked"`，求解器 `iterate` 调用次数 `== 0` |
| **C4** | WP1 | `validate_run.py` 校验含未获批 `preflight_bundle` blocker 的 run 目录 | 返回 `exit_code == 2`（structural FAIL），stdout 含 `preflight.blocker-unresolved` |
| **C5** | WP2 | `GuardedFluentRun.audit_convergence()` 连续性未达标（平台震荡） | `solve_outcome == "stalled"`（合法 `SOLVE_OUTCOMES` 成员，**禁止出现 `"limit_cycle_plateau"` 或 `"no_iterations"`**） |
| **C6** | WP2 | `audit_convergence()` 残差达标但 `.out` 物理量漂移 `> 1%` | `solve_outcome == "unconverged"`，且 `validate_run.py` 阻断 `convergence` 门禁升级（报 `convergence.monitor-unstable`） |
| **C7** | WP2 | 第 50 步在 `events.jsonl` 发生离散格式/URF 变更，前 50 步平稳、51–60 步漂移 | `valid_from_iter == 50`，前 50 步被剔除，`audit_monitor_out` 仅基于 `> 50` 步计算且判 `FAIL` / `UNKNOWN` |
| **C8** | WP3 | `rank_sensitivity(..., run_dir=d)` 命中 C 类主导翻转参数 | 落盘 `derived/l4a_sensitivity.json`、自动回填 `run.json.input_provenance[].sensitivity_evidence`、写入 `rollback_target == "L0"` |
| **C9** | WP3 | `validate_run.py` 校验含 `rollback_target == "L0"` 且无 `FAIL-ACCEPTED` 的 `delivery PASS` | 返回 `exit_code == 2`，stdout 含 `l4a.rollback-to-l0-required` |
| **C10** | WP4 | `init_run.py --tier engineering` 且 `input_provenance == []` | `validate_run.py` 报 `provenance.empty-for-tier`（`exit_code == 2`） |
| **C11** | WP4 | `init_run.py --tier fast` 试图设置 `conclusion_level == "verified"` 或 `delivery == PASS` | `validate_run.py` 报 `tier.fast-ceiling` / `tier.fast-delivery-pass`（`exit_code == 2`） |
| **C12** | WP5 | `render_case_figure_tool` 正常渲染/重绘后检查回执 | 回执含 `"source_flowfield_untouched": True`；模拟源 `.dat.h5` mtime 被篡改时返回 `error_code == "source_flowfield_mutated"` |

### V4：契约与工具面防漂移核查
- 执行 `.venv\Scripts\python.exe -m omp_platform.gate_schema` 检查编译态 `omp_platform/data/gates.schema.json` 无漂移；
- 执行 `.venv\Scripts\python.exe scripts\tool_graph_validator.py` 返回 `exit 0`；
- 执行 `git status --short` 确认零临时垃圾文件残留在根目录或 `runs/_scratch/`，且 `.mcp.json` / `.vscode/mcp.json` / `.cas.h5` / `.dat.h5` 未被意外暂存。

### V5：真实算例端到端演练门禁（Offline E2E Drill）
在独立目录 `projects/thesis-ch34-repro/runs/sop-upgrade-e2e-<UTC>/` 使用只读真实资产（`stack_fluid_domain.STEP` + `solve-80pct-v3-ske-20261129T105500Z` 数据）完成**正反双向实测**：
1. **阻断演练**：故意注入冲突工况或未清洗 STEP → 证明 WP1 正确阻断（`validate_run.py` 退出码 `2`）；
2. **闭环演练**：修复输入跑通 L0–L4b 全部落盘产物 → `validate_run.py <run_dir> --check-inputs` 退出码必须为 **`3`（`UNCLOSED`，结构错误数 `== 0`，等待具名工程师签核）** 或在模拟具名签核后为 **`0`（`PASS`）**，且必须实际打开生成的对比图目视复核。

### V6：执行 Agent 交付汇报硬格式
执行 Agent 完工汇报必须按 `AGENTS.md` 规范提供：
- 改动文件清单（含行号与关键符号）；
- **V1–V5 每项校验的真实命令、退出码与关键输出摘录**；
- 严格区分 **已执行验证** / **依据文档或源码判断** / **未验证或受阻** 三类标签，严禁在未运行 `check_all.py` 时声称“全部通过”。
