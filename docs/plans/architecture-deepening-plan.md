# 任务单：架构深化与热点 Seam 收口修复计划（AR1–AR6 / V1–V6）

> 历史实施任务单。当前预算、契约与验收状态以 `.omp/skills/fluent-sim-flow/budget.json`、`references/validator-map.md` 和 `scripts/check_all.py` 为准。

> **任务目标**：全量解决 `architecture-review-20261213T050947Z.html` 检出的 6 项架构 seam 泄漏与 3 处已核实的真实 Bug（出版图 4 重断链、`baseline_audit` preflight 漏拦、`annotations.py` 只读注解漂移），将系统整合为高内聚深 module 与单一事实来源（SSOT）。
> **关联基线**：[sop-closure-upgrade-plan.md](./sop-closure-upgrade-plan.md)、[current-flow-sop.md](../current-flow-sop.md)、[validator-map.md](../../.omp/skills/fluent-sim-flow/references/validator-map.md)、[gates.schema.json](../../omp_platform/data/gates.schema.json)。

---

## 一、全局硬约束与架构红线（执行 Agent 必读）

1. **单向依赖红线（可移植契约）**：`.omp/skills/fluent-sim-flow/scripts/` **严禁导入 `omp_platform` 或任何第三方库**（必须保持纯 Python stdlib）；相反，`omp_platform/` 可以读取/导入 `fluent-sim-flow/scripts/` 下的纯 stdlib 内核（已有先例：`guarded_run.py` 导入 `gate_table`）。
2. **技能脚本预算**：当前上限与实测值由 `.omp/skills/fluent-sim-flow/budget.json` 和 `lint.py` 输出拥有；新增逻辑优先放在 `omp_platform/` 或 `mcp-compat/`。
3. **只读源与机械封顶**：严禁修改任何源几何/网格/case/data；任何机械校验最高只给 `EVIDENCE-COMPLETE` / `recommend-evidence-complete`，绝不自动签发 `PASS`；所有 JSON 落盘必须 `allow_nan=False`。
4. **同步契约**：修改 MCP 工具元数据后，必须保证 `expected-tools.json`（`verify_workspace.py --sync-tools`）、[tool-dependency-graph.json](../operations/tool-dependency-graph.json)（`tool_graph_validator.py`）与运行时 `tools/list` 三方 100% 一致。
5. **Windows 沙箱说明**：纯同步脚本/单测在沙箱内运行；含 `asyncio` 的测试（`mcp-compat/tests`、`verify_workspace.py --mcp-handshake`、`scripts/check_all.py`）需要允许本机 loopback。

---

## 二、分阶段修复与重构工作包（按先止血、后深化顺序执行）

### Phase A：止血与崩溃安全（优先完成，立即消除真实 Bug 与写盘绕过）

#### AR1（对应评审 #6）：出版图闭环修复与深化
- **现状缺陷（已实测确认 4 重断链）**：
  1. [figure_pipeline.py:150](../../omp_platform/figure_pipeline.py#L150) 检查 `verdict in {"FAIL", "WARN"}`，但 [vision_critic.py](../../omp_platform/vision_critic.py) 返回 `"revise"` / `"recommend-evidence-complete"`；
  2. `figure_pipeline.py:153,157` 匹配 `"SPARSE_CANVAS"` / `"LOW_DPI"`，但 `vision_critic.py` 发出 `"layout.sparse-canvas"` / `"image.low-dpi"`；
  3. `figure_pipeline.py:29,105-117` 将默认 `journal="nature_double"` 拆成 `--column double`，而 [journal_figure_audit.py:583](../../scripts/journal_figure_audit.py#L583) 仅允许 `choices=["1col", "1.5col", "2col"]`，默认直接 `argparse exit 2`；
  4. `figure_pipeline.py:48,144,154` 写入顶层键 `journal` / `rasterize_contours` / `tight_layout`，但 [figure_composer.py:514-535,1041](../../scripts/figure_composer.py#L514-L535) 读取的是 `journal_preset`、`style["rasterize_contours"]`（或 `layer["rasterize_contours"]`）且根本不认 `tight_layout`。
- **改造目标与文件**：
  - 修改 `omp_platform/figure_pipeline.py`，必要时微调 `omp_platform/vision_critic.py`。
  - **精确改动**：
    1. 建立显式 `JOURNAL_TO_AUDIT_ARGS` 映射表（覆盖 `nature_single`/`nature_double`/`science_single`/`science_double`/`elsevier_single`/`elsevier_1_5`/`elsevier_double`/`asme_single`/`asme_double`/`thesis_cn` → `("publisher", "1col"|"1.5col"|"2col")`），并将合法预设名写入 `current_spec.setdefault("journal_preset", ...)`（仅当 `journal` 在 `figure_composer.JOURNAL_PRESETS` 中时）；未知格式返回结构化 `error_code="invalid_arguments"`，不再静默触发 `exit 2`。
    2. 统一修复触发器：以 `last_vision.get("verdict") == "revise"` 为准；按真实 code 路由修复策略：
       - 应用 `last_vision.get("patch_ops")` 到 `current_spec`（真正消费 `vision_critic` 生成的声明式补丁，如 `colormap.banned`、`vector.inverted-uv`、`contour.flat-facets`、`journal.internal-suptitle`）；
       - `image.low-dpi` / `image.low-resolution` → 提升 `current_spec["dpi"] = 600`；
       - `layout.sparse-canvas` → 调整 `figure_composer.py` 真正识别的边距/布局键（检查 `figure_composer.py` 支持的 `margins` / `layout` / `gridspec` 参数，禁止写入无消费者假键 `tight_layout`）；
       - PDF 超 5 MB → 写入 `current_spec.setdefault("style", {})["rasterize_contours"] = True`（真正被 `figure_composer.py:1041` 读取）。
    3. 当 `journal_figure_audit.py` 返回非 0 退出码或失败时，显式写入 `round_info["journal_audit_error"]` 与 `stderr_tail`，严禁吞错。
    4. 若提供可选 `acceptance_run_dir` 参数，调用 `scripts/figure_acceptance.py` 校验 `qa/acceptance.json` 并附带 `acceptance_status` 字段到返回体。

#### AR2（对应评审 #3）：Run 工件写入统一收口至 `omp_platform/evidence_io.py`
- **现状缺陷**：[evidence_io.py](../../omp_platform/evidence_io.py) 已提供原子写 + 路径约束 + 严格有限 JSON；当时 [guarded_run.py](../../omp_platform/guarded_run.py) 仍有直接 `.write_text(...)` 绕过它。
- **改造目标与文件**：
  - 扩展 `omp_platform/evidence_io.py`：增加 `RunArtifactStore(run_dir)`（封装 `write_json(rel_path, payload)`、`write_derived(filename, payload)`、`append_jsonl(rel_path, record)`、`write_text_atomic(rel_path, text)`、可选 `register_output(...)`），所有路径强制 `relative_to(run_dir)` 校验、`os.fsync` 原子替换、`allow_nan=False`。
  - 修改 `omp_platform/guarded_run.py` 与 `omp_platform/preflight_bundle.py`：将当时全部裸 `.write_text(...)` 切换为 `self._store.write_json(...)` / `self._store.write_derived(...)`。
  - **验收硬线**：`guarded_run.py` 内直接调用 `.write_text(` 的次数降为 **`0`**。

---

### Phase B：四大热点 Seam 深模块重构

#### AR3（对应评审 #1，首选核心）：收敛裁决深 module
- **现状缺陷**：
  - [convergence.py](../../.omp/skills/fluent-sim-flow/scripts/evidence_checks/convergence.py)（366 行）只有 `SOLVE_OUTCOMES` 被导入，主体完全孤立；
  - 实时 `guarded_run.py:1016-1142`、`autopilot.py`、`monitor_audit.py`、`transcript_core.py:42-75` 存在三套残差解析器与三套漂移定义。
- **改造目标与文件**：
  1. **补强单一权威内核**：保持 `evidence_checks/convergence.py` 纯 stdlib 并在其 `NONFINITE_RE` 兼容 Windows Fluent `1.#QNAN`/`-1.#IND`/`1.#INF`（严格遵守行数预算！只改正则与必要接口，净增 `<= 0` 行），确保其支持 `parse_residual_table`、去重、`valid_from_iter` 游标过滤、残差/monitor 稳定性裁决与标准 `SOLVE_OUTCOMES` 输出。
  2. **新增进程内薄门面 `omp_platform/convergence_verdict.py`**：
     - 直接复用 `evidence_checks.convergence` 的解析与裁决内核（通过 `SKILL_SCRIPTS` 路径导入，遵守单向依赖），提供两个清晰 adapter：
       - `evaluate_live_convergence(residual_rows, *, valid_from_iter, continuity_target, monitor_files, transcript_path)`（供 `GuardedFluentRun.audit_convergence` 调用）；
       - `evaluate_saved_convergence(transcript_path, *, byte_offset=0, valid_from_iter=0, monitor_files=None, run_doc=None)`（供离线回放与 `autopilot` 调用）；
     - 统一产出 `convergence_check.json` 与 `series.json` 所需结构，彻底消除实时/离线双口径。
  3. **清理冗余解析器**：
     - `omp_platform/guarded_run.py::audit_convergence`（L1016–1142）缩减为调用 `evaluate_live_convergence(...)` + `self._store.write_derived(...)`；
     - [transcript_core.py](../../omp_platform/transcript_core.py)：删除 L42–56 硬编码 `latin-1` 6 方程解析器，改为委托共享解析器（保留原有公开函数签名做向后兼容薄包装）；
     - `omp_platform/autopilot.py`：`parse_fluent_transcript_residuals` 改为复用同一解析器，漂移统计与 `monitor_audit.py` 共用同一 `_relative_drift` 实现（不再各算一套）。

#### AR4（对应评审 #4）：MCP 单一工具描述 module
- **现状缺陷**：工具名称、描述、注解、副作用、`WORKFLOW_PHASES`、`MUTATING_SOLVER_TOOLS`、`toolkit_server`、依赖图与 `expected-tools.json` 分散在 6 个文件；`COMPANION_TOOL_SIDE_EFFECTS` 零消费者空转；`audit_yplus_distribution` 与 `compute_gci_sensitivity` 注解已与代码写盘行为分歧。
- **改造目标与文件**：
  1. **新增 `mcp-compat/src/pyfluent_mcp_compat/tool_registry.py`（及纯元数据 `_tool_catalog.py`）**：定义冻结数据类 `ToolSpecEntry(name, description, handler, requires_live_session, annotation_profile, side_effects, phases, mutating, toolkit_exposed)` 作为所有 companion/server 工具的**唯一真源（SSOT）**；
     - 同步修正 `audit_yplus_distribution` 与 `compute_gci_sensitivity` 的 `annotation_profile = WRITES_OUTPUT` 与真实 `side_effects`（含 `optional-writes-derived-json`）。
  2. **由 `tool_registry.py` / `_tool_catalog.py` 机械派生全部视图**：
     - `tools.py`：`companion_domain_tools()` 由 `tool_registry` 生成；
     - [annotations.py](../../mcp-compat/src/pyfluent_mcp_compat/annotations.py)：`COMPANION_TOOL_ANNOTATIONS` 与 `SERVER_TOOL_ANNOTATIONS` 从 `tool_registry` 派生；**删除空转的 `COMPANION_TOOL_SIDE_EFFECTS`（或改为直接由 `tool_registry` 派生并接入单测强校验其与 `tools.py` 描述一致，不再无人消费）**；
     - [tool_workflow.py](../../mcp-compat/src/pyfluent_mcp_compat/tool_workflow.py)：`WORKFLOW_PHASES` 与 `MUTATING_SOLVER_TOOLS` 从 `tool_registry` 派生（保持原有公开常量名不变以兼容所有既有测试）；
     - [toolkit_server.py](../../mcp-compat/src/pyfluent_mcp_compat/toolkit_server.py)：从纯元数据目录核对离线暴露清单（**注意**：严禁引入 `ansys-fluent-core`/`ansys-fluent-mcp` 导入！通过纯元数据 `_tool_catalog.py` 或延迟绑定 handler，保持 `toolkit_server.py` 零 Fluent 导入的亚秒级启动特性）。
  3. 同步运行 `scripts/verify_workspace.py --sync-tools` 并检查 [tool-dependency-graph.json](../operations/tool-dependency-graph.json) 节点覆盖率。

#### AR5（对应评审 #5）：实时求解器报告执行深 module
- **现状缺陷**：[tool_flux.py:16](../../mcp-compat/src/pyfluent_mcp_compat/tool_flux.py#L16) 跨模块导入 `tool_surface.py` 的 3 个私有函数，并重复了 ~120 行 `probe → active → discover → validate → run → parse → missing-row proof → persist_measurement` 逻辑。
- **改造目标与文件**：
  1. **新增 `mcp-compat/src/pyfluent_mcp_compat/_report_executor.py`**：封装公共报告执行器 `execute_solver_report(...)`、`resolve_domain(...)`、`discover_surfaces(...)`、`validate_before_run(...)` 及统一缺失行证明与 receipt 持久化逻辑。
  2. **瘦身两个 adapter**：
     - [tool_surface.py](../../mcp-compat/src/pyfluent_mcp_compat/tool_surface.py)（`surface_integral_tool`）与 [tool_flux.py](../../mcp-compat/src/pyfluent_mcp_compat/tool_flux.py)（`boundary_flux_tool`）改为薄 adapter，仅传入各自命令路径、参数映射与解析回调；
     - 彻底消除 `tool_flux.py` 对 `tool_surface` 私有符号的导入（保留 `tool_surface.py` 对外/测试可能导入的公共兼容别名若测试依赖）。

#### AR6（对应评审 #2）：门禁评估收口与 `baseline_audit` 漏拦修复
- **现状缺陷**：
  - **真实 Bug**：[preflight_bundle.py:175-184](../../omp_platform/preflight_bundle.py#L175-L184) 对 `physics_oracle` 写入 `gate="baseline_audit"`，但 [gates.py:358](../../.omp/skills/fluent-sim-flow/scripts/evidence_checks/gates.py#L358) 只检查 `{"inputs", "mesh", "resource_capacity", "delivery"}`，**漏掉 `"baseline_audit"`**；
  - `guarded_run.py:1427-1730` 与 `gates.py` 各自手写一套门禁证据、上游阻断与接受策略。
- **改造目标与文件**：
  1. **立即修复 `gates.py:357-372`**：将 `_check_preflight_claim` 扩展为包含 `"baseline_audit"`，并且按 `bundle["blockers"]` 中每条 blocker 的 `gate` 字段精准归因（只要存在 `blocker.get("gate") == name` 或 `name == "delivery"` 且无具名 `FAIL-ACCEPTED`，即报 `preflight.blocker-unresolved`！）。（注意净增行数控制在 `<= 3` 行，严守 `lint.py` 预算！）
  2. **新增 `omp_platform/gate_evaluator.py`**：集中持有 runtime 侧的门禁规划（`evaluate_run_gates(...)`）、上游依赖阻断传播（直接读取 `gate_table.default_contract()` 的 `dependency_order`/`upstream`，不再手写重复依赖）、`preflight_bundle` blocker 映射到对应门禁（含 `baseline_audit`），以及 `FAIL-ACCEPTED` 保留策略；
  3. **瘦身 `omp_platform/guarded_run.py:1427-1730`**：`finalize_and_validate()` 委托 `gate_evaluator.evaluate_run_gates(...)` 生成 `gates.json`，避免 runtime 规划逻辑与 validator 契约再次漂移。

---

## 三、全量验收与校验规则（V1–V6 门禁，缺一不可）

### V1：静态护栏与预算红线（强制 `exit 0`）
```powershell
.venv\Scripts\python.exe scripts\check_all.py --group static
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\lint.py
```
**通过判据**：
- `check_all.py --group static` 输出 `OVERALL: PASS`；
- `lint.py` 必须 `status == "PASS"`、`problems == []`，且**不得修改 `lint.py` 预算上限**：`script_lines <= 7800`、`core_script_lines <= 5580`、`tool_script_lines <= 2226`。

### V2：全量回归测试与 MCP 握手（强制 `exit 0`，零 skip/xfail 掩盖）
```powershell
.venv\Scripts\python.exe scripts\check_all.py
```
**通过判据**：`fluent-sim-flow-lint`、`runs-audit`、`layout-audit`、`config-check`、`tool-graph`、`compileall`、`skill-tests`、`mcp-compat-tests`、`root-tests`、`verify-workspace`（含 `--mcp-handshake`）**全部 10 项 PASS**，`OVERALL: PASS`。

### V3：18 条架构深化与缺陷修复机检断言（新增 `tests/test_architecture_deepening.py` + `mcp-compat/tests/test_architecture_seams.py` 必须全部覆盖）

| 编号 | 对应包 | 校验场景 / 静态或动态断言 | 必须满足的机检结果 |
| :-: | :-: | :--- | :--- |
| **M1** | AR1 | `compose_publication_figure(journal="nature_double", ...)` 映射校验 | 传给 `journal_figure_audit.py` 的参数为 `--publisher nature --column 2col`，**不触发 `argparse exit 2`** |
| **M2** | AR1 | 模拟 `vision_critic` 返回 `verdict="revise"` + `code="image.low-dpi"` | `figure_pipeline` 真正触发第 2 轮重绘，`current_spec["dpi"] == 600`，`len(rounds) == 2` |
| **M3** | AR1 | 模拟 `vision_critic` 返回 `verdict="revise"` + `patch_ops`（禁用色标 `jet`） | `current_spec` 对应 panel/layer 的 `cmap` 被真实替换且进入第 2 轮 |
| **M4** | AR1 | 模拟输出 PDF > 5 MB | 写入 `current_spec["style"]["rasterize_contours"] is True`（而非顶层无效键），且 `current_spec` 不含 `figure_composer` 未知的 `tight_layout` 假键 |
| **M5** | AR2 | 静态扫描 `omp_platform/guarded_run.py` 中的 `write_text(` | 匹配数量 **`== 0`**（所有写入均经 `evidence_io`） |
| **M6** | AR2 | `RunArtifactStore` 写入含 `NaN` 对象或路径 `../escape.json` | 分别抛出 `ValueError`，磁盘无残留 `.tmp` 或半截文件 |
| **M7** | AR3 | 静态检查 `evidence_checks.convergence` 使用情况 | 生产模块 `omp_platform/convergence_verdict.py` 直接调用 `evidence_checks.convergence`，不再仅被测试导入 |
| **M8** | AR3 | 同一份含 `1.#QNAN` 与变更游标 `at_iter=50` 的残差 + `.out` 数据分别喂给实时与离线 adapter | 两者产出**完全一致的** `solve_outcome`、`valid_from_iter` 与 `monitor_audits` 裁决 |
| **M9** | AR3 | `transcript_core.parse_residual_table` 解析含 GBK 中文日志 + 8 方程（含 energy/species）或非有限值 | 正常解析（不再硬编码 `latin-1` 或写死 6 方程），与主解析器结果一致 |
| **M10** | AR4 | 检查 `audit_yplus_distribution` 与 `compute_gci_sensitivity` 的 MCP annotations | `readOnlyHint is False`（与 `run_dir` 写盘行为一致），不再标 `READ_ONLY` |
| **M11** | AR4 | 检查 `COMPANION_TOOL_SIDE_EFFECTS` 空转问题 | 已被删除或由 `tool_registry` 派生且有测试断言每个工具的 `side_effects` 与注册表一致、无孤立手写表 |
| **M12** | AR4 | `toolkit_server.py` 子进程零 Fluent 导入测试 | `python -c "import pyfluent_mcp_compat.toolkit_server as m; import sys; assert 'ansys.fluent.core' not in sys.modules"` 退出码 **`0`** |
| **M13** | AR4 | 工具面派生一致性校验 | `tools.py`、`annotations.py`、`tool_workflow.py`、`expected-tools.json`、`tool-dependency-graph.json` 覆盖完全一致，无孤儿工具名 |
| **M14** | AR5 | 静态扫描 `mcp-compat/src/pyfluent_mcp_compat/tool_flux.py` | **零** `from .tool_surface import _` 私有跨导入 |
| **M15** | AR5 | `surface_integral_tool` 与 `boundary_flux_tool` 均经过 `_report_executor.py` 跑通单测 | 原有 `test_tools_surface.py` 与 `test_backend.py` 全部 PASS，且缺行/busy/inactive_domain 行为一致 |
| **M16** | AR6 | `preflight_bundle.json` 仅含 `physics_oracle` 失败（`gate="baseline_audit"`） | `validate_run.py` 在 `baseline_audit` 标记为 `EVIDENCE-COMPLETE` 时**精准报 `preflight.blocker-unresolved`（`exit_code == 2`）** |
| **M17** | AR6 | 同上场景但 `baseline_audit` 具名签核 `FAIL-ACCEPTED` | `baseline_audit` 放行，无误报 `preflight.blocker-unresolved` |
| **M18** | AR6 | `GuardedFluentRun.finalize_and_validate()` 走 `gate_evaluator` | 当上游 `baseline_audit` 因 preflight blocker 降级为 `FAIL`/`UNKNOWN` 时，下游 `convergence`/`conservation` 自动同步降级，不再与 `validate_run.py` 产生结构冲突 |

### V4：真实端到端冒烟（出版图闭环 + 门禁闭环）
1. 在 `runs/_scratch/ar_e2e_smoke/`（测完清理）用真实 `figure_composer.py` recipe 跑一次 `compose_publication_figure(..., journal="nature_double", max_autofix=1)`，确认 `journal_figure_audit.py` **exit 0** 产出有效 `audit_report.json`（不再 exit 2），且若人为注入低 DPI 或禁用色标时确认发生真实 2 轮修复；
2. 跑一次带 `physics_oracle` 失败的 `GuardedFluentRun` 模拟演练，确认 `baseline_audit` 与 `validate_run.py --check-inputs` 行为 100% 对齐，无 `write_text` 绕过。

### V5：代码卫生与契约同步核查
- `.venv\Scripts\python.exe -m omp_platform.gate_schema` 检查编译态 schema 无漂移；
- `git status --short` 确认 `runs/_scratch/` 已清空、根目录无临时散落文件、未修改任何只读 `.cas.h5`/`.dat.h5`/`.STEP` 源文件。

### V6：执行 Agent 交付汇报硬格式
执行 Agent 完工汇报须严格遵循 [AGENTS.md](../../AGENTS.md)：
- 列出 AR1–AR6 改动文件与新增模块清单（含行号与关键符号）；
- 贴出 **V1–V5 全部真实命令、退出码、M1–M18 对应测试名称及 `lint.py` 最终行数预算**；
- 严格标注 **已执行验证** / **依据文档或源码判断** / **未验证或受阻**，未实跑的命令严禁标为通过。
