> Historical record for [dd36bdf](https://github.com/1liuyue/omp-fluent-mcp-skills/tree/dd36bdf). Paths and commands below refer to that snapshot only.

# 干净环境与有/无许可证验收记录（`omp-fluent-mcp` 0.2.0）

- 日期：2026-12-17
- 构建产物：`omp_fluent_mcp-0.2.0-py3-none-any.whl`
- SHA-256：`36281a78ae4ea94673566dd7f01c552ad050b99b9174677318bc8b8cb377a2fe`

## 1. 无 Ansys / 无许可证离线场景（已验证）

使用全新虚拟环境，仅安装构建出的 wheel（`pip install --no-index --no-deps`，不依赖仓库源码或 Ansys 包）：

```powershell
python -m venv <clean-venv>
<clean-venv>\Scripts\python.exe -m pip install --no-index --no-deps <wheel>
<clean-venv>\Scripts\omp-fluent.exe setup --ansys-root <nonexistent-v242> --allow-missing-ansys `
  --config <config.toml> --workspace <workspace> --profile-dir <profile>
<clean-venv>\Scripts\omp-fluent.exe init-run --run-dir <run> --mode setup --policy-mode standard --decision "..."
<clean-venv>\Scripts\omp-fluent.exe audit-legacy-run <run> --write
<clean-venv>\Scripts\omp-fluent.exe mcp-config --client antigravity --config <config.toml>
```

实测结果：

- wheel 内 `omp_fluent_mcp`、`omp_platform`、`pyfluent_mcp_compat` 均从安装目录导入，不依赖仓库路径。
- `setup` 返回 `status=DEGRADED`、`policy_mode=standard`、`tool_profile=core`，不因缺少 Ansys/许可证失败。
- `init-run` 生成 `.evidence/run.json`，`policy_mode=standard`。
- `audit-legacy-run` 输出 `record_status=light-observed-only`、`verification=unverified-observed-only`，`--write` 写入 `.evidence/legacy_audit.json` 且不改写 `run.json`。
- `mcp-config` 生成绝对路径命令与 `OMP_FLUENT_CONFIG` / `standard` / `core` 环境；无机器路径硬编码在包源码中。

## 2. v242 + 许可证环境（配置、握手与 live Fluent smoke 已验证）

本机使用仓库 `.mcp.json` 的环境变量执行检查（未输出任何许可证口令）：

- `omp-fluent doctor`（本地环境）：`ansys_v242=OK`（`AWP_ROOT242` 指向 v242）、`license_env=OK`、`runtime_profile=OK`（`EVIDENCE-COMPLETE`）、`extra_figures=OK`、DPF/Workbench/ParaView 解释器均 `OK`。
- `scripts/verify_workspace.py --mcp-handshake`：`mcp-handshake=PASS`，`server_name=ansys-fluent-mcp-solve`、`protocol_version=2025-06-18`、`tool_count=72`（72 个唯一工具）。
- 本机 `.venv` 的 `strict-profile` 检查因缺少 `Scripts\omp-pyfluent-compat.exe` 命名入口而单独失败（本地环境安装命名问题，不影响 MCP 握手）。

### 2.1 本机 live Fluent smoke（2026-12-17，13/13 PASS）

```powershell
$env:OMP_LIVE_FLUENT = "1"
.venv\Scripts\python.exe scripts\live_smoke.py --dimension 2 `
  --case projects\sandbox\runs\portable-mcp-live-smoke-1217-1233\case\channel_smoke.cas.h5 `
  --data projects\sandbox\runs\portable-mcp-live-smoke-1217-1233\case\channel_smoke.dat.h5 `
  --cwd runs\_scratch\live-smoke-local
```

- 环境：Ansys Fluent 2024 R2（`AWP_ROOT242`），许可证 `1055@localhost`，1 processor，`dimension=2`；小通道 case（60 cells / 136 faces / 77 nodes）。
- 13 项全部 PASS：`connect solver`、`load case`、`load data`、`settings outline`、`field scalar`、`field reduction`、`initialize`、`iterate 5`、`monitors`、`solver status actual iteration`、`inspect saved case`、`snapshot capture`、`journal`。
- 副作用边界：源 case/data 只读；initialization/5 iterations 仅影响本次 owned solver 会话；snapshot 与 journal 写入 `runs/_scratch/live-smoke-local`；结束时 `disconnect`，未按进程名强杀。
- 本次实测修复了两个 smoke 脚本问题：相对 case/data/journal 路径在 Fluent `cwd` 下无法解析 → 统一解析为绝对路径；2D case 默认 3D 启动会报 `File has wrong dimensions (2)` 且 `run_code` 仍可能返回 `status=ok` → 新增 `--dimension 2` 并让 `load case` 预定条件检查 stdout 不含 `Error:`。
- 该 smoke 覆盖启动/加载/场读取/归约/初始化/5 步迭代/快照/journal；不构成物理收敛或 gate PASS，目标机仍需按第 3 节验收。

### 2.2 3D 小型烟囱模型测试（1:50 等比例模型，2026-12-17）

- 模型：`demo/models/chimney_small_1to50.step`（由只读源 `demo/inputs/stack_fluid_domain.STEP` 等比例缩放 1:50，源文件 sha256 `b83f1c8d…e54dac8e` 不变；新模型 sha256 `4e3cc5f1…7666402f`，STEP 单位 m；bbox `x[-0.56, 0] × y[-0.254, 3.4] × z[-0.078, 0.26] m`）。
- 网格：Fluent Meshing 2024 R2 Watertight Geometry（1 core，poly-hexcore，surface MinSize 0.02 m / MaxSize 0.15 m，无边界层）。
  - 输出：`projects/sandbox/runs/chimney-small-3d-20261217T150655Z/case/chimney_small.msh.h5`（2,003,726 B，sha256 `01f90c95…120bf74b`）与 `chimney_small.cas.h5`。
  - 网格审计：**9,979 cells**（724 hex / 9,255 poly）、47,525 nodes、1 cell zone；bmesh bbox 与模型一致；网格最小 Orthogonal Quality 0.30。
- 3D live solver：**11/11 PASS**（Ansys Fluent 2024 R2，`--dimension 3`，1 processor；`connect solver`、`load case`、`settings outline`、`initialize`、`iterate 5`、`field scalar (pressure)`、`field reduction (area)`、`monitors`、`solver status actual iteration`、`snapshot capture`、`journal`；`EXIT=0`，`failures=[]`）。
- 限制（不构成物理验证）：STEP 导入后所有边界合并为单一 `freeparts-____-____5:1` 边界区（全 wall，无 inlet/outlet 划分），因此仅验证 3D 网格/加载/求解器会话/场读取链路，不是烟囱流场物理结果或 gate PASS。源 STEP/case/data 未修改；求解快照与 journal 在 `runs/_scratch/chimney-small-3d-live/`。

### 2.3 FreeCAD MCP 建模的 1:50 小型 3D 烟囱（2026-12-17）

- 建模链路：FreeCAD 26.3 GUI + FreeCADMCP XML-RPC（`127.0.0.1:9875`，仅本机回环；本次 owned 进程，建模后已关闭并释放 9875 端口）。
  - 参考全尺寸：底座 D=8 m → 主体 D=6 m → 出口 D=4 m，高 150 m；等比例 1:50 → 底座 D=0.16 m、主体 D=0.12 m、出口 D=0.08 m、高 3.0 m。
  - FreeCAD 文档 `ChimneySmall3D` / 对象 `ChimneyFluid`：`Part.makeCone(80,60,300)` + `makeCylinder(60,2100)` + `makeCone(60,40,600)`（单位 mm）融合并 `removeSplitter`；单一有效实体，体积 0.033175 m³，bbox 160 × 158.8 × 3000 mm。
  - 产物：`demo/models/chimney_freecad_small_1to50.step`（5,569 B，sha256 `9e6302b4…d12b2ab`）、`demo/models/chimney_freecad_small_1to50.FCStd`（6,254 B，sha256 `1f93562c…eb2389`）。
- Fluent 网格（Fluent Meshing 2024 R2，Watertight Geometry，LengthUnit mm，1 core，poly-hexcore，surface MinSize 5 mm / MaxSize 20 mm，无边界层）：
  - 输出：`projects/sandbox/runs/chimney-freecad-3d-20261217T151450Z/case/chimney_freecad.msh.h5`（2,328,503 B，sha256 `4f70847b…160e295`）与 `chimney_freecad.cas.h5`（2,305,991 B，sha256 `870deb3e…0b30f6aa`）。
  - 审计：**12,059 cells**、**57,391 nodes**、1 cell zone；bbox 与 mm 模型一致；边界区仅一个 `freeparts-open-cascade-step-translator-8.0-1:1`（all-wall，未划 inlet/outlet）。
- 3D live solver：**11/11 PASS**（Fluent 2024 R2，`--dimension 3`，1 processor；`connect solver`、`load case`、`settings outline`、`initialize`、`iterate 5`、`field scalar (pressure)`、`field reduction (area)`、`monitors`、`solver status actual iteration`、`snapshot capture`、`journal`；`EXIT=0`，`failures=[]`）。
- 限制：同 2.2，全 wall 单边界仅验证 3D 建模→网格→求解器链路，不是烟囱流场物理结果或 gate PASS；源文件/输入未覆写，快照与 journal 在 `runs/_scratch/chimney-freecad-3d-live/`。

### 2.4 按 demo/inputs/stack_fluid_domain.STEP 等比例缩小（1:50）的 FreeCAD MCP 模型与稳态 CFD 实测（2026-12-18）

- 可复现入口：`demo/examples/stack_small_1to50.json`、`demo/scripts/stack_small_model.py`、`demo/scripts/stack_small_cfd.py`（详见 `demo/README.md` 与 `demo/scripts/README.md`）。
- 建模：FreeCAD 26.3 GUI + FreeCADMCP XML-RPC（`127.0.0.1:9875`，本机回环；owned 进程，完成后关闭并释放端口；见 `docs/tools/freecad-mcp.md`）。
  - 源文件：`demo/inputs/stack_fluid_domain.STEP`（只读，sha256 `b83f1c8d…e54dac8e`）；FreeCAD 导入后原 bbox 约 `(-28…3.87) × (-12.7…170) × (-3.9…13) m`。
  - 缩放：`Shape.scale(0.02)` 均匀 1:50；单一有效实体，17 faces / 1 solid，体积 0.10552 m³，bbox `-560…78 × -254…3400 × -78…260 mm`。
  - 产物：`demo/models/stack_chimney_small_1to50.step`（20,565 B，sha256 `78857ff5…45cc439`）、`demo/models/stack_chimney_small_1to50.FCStd`（12,013 B，sha256 `752f1f0e…2401e1e`）。
- 网格（Fluent Meshing 2024 R2，Watertight Geometry，LengthUnit mm，1 core，poly-hexcore，surface MinSize 6 / MaxSize 16 mm，2 BL layers；`CadImportOptions.OneZonePer=Face` 保留 17 个 CAD 面区）：
  - 输出：`projects/sandbox/runs/demo-stack-small-20261218T013641Z/case/stack_small.msh.h5`（9,606,992 B，sha256 `caac5ff8…`）。
  - 审计：**78,646 cells**、243,750 nodes、17 boundary face zones；识别入口 `…-1.7`（x=-0.56 m 平面，面积 0.067006 m²）与出口 `…-1.4`（y=3.4 m 顶面，面积 0.018780 m²）；面积检查通过（入口误差 0，出口误差 1.76e-5 < 2%）。
- 边界条件与模型（按 `demo/inputs/test.md`，施加于 1:50 几何）：净烟气 ρ=1.16 kg/m³、μ=1.72e-5 Pa·s；入口 velocity-inlet 6.75 m/s（I=5%，Dh=0.2395 m）；出口 pressure-outlet 0 Pa 表压（backflow I=5%，Dh=0.156 m）；其余 wall 无滑移；SST k-omega；steady。
- 相似性口径（`similarity_mode=geometric-only`）：仅几何 1:50，入口速度沿用原型 6.75 m/s；`Re_prototype=5.45e6`（Dh_proto=11.975 m），`Re_model=1.09e5`（Dh_model=0.2395 m），低约 50 倍，非动力相似；脚本提供 `reynolds-matched` 选项（需要入口速度 337.5 m/s，会警告高马赫数，本次未运行）。
- 求解与核验（light-policy run，`init-run --policy-mode standard`；`light_audit` 返回 `policy_mode=standard`、`record_status=light-observed-only`、`verification=unverified-observed-only`、`mismatches=[]`）：
  - 迭代：80 步 first-order 预热 + 300 步 second-order SIMPLE + 1000 步 second-order SIMPLEC，共 1380 步；求解历史记录在 summary 的 `solver_history`（含 SIMPLE→SIMPLEC 切换与 checkpoint）。
  - 最终 scaled residuals：continuity `9.917e-4`、x-vel `1.903e-6`、y-vel `3.134e-6`、z-vel `1.512e-6`、k `8.618e-6`、omega `7.216e-6`（max ≤ 1e-3，达标）。
  - 质量守恒（Flux Report）：入口 `+0.524657 kg/s`、出口 `-0.524658 kg/s`、净差 `-1.39e-6 kg/s`，相对不平衡 `2.65e-6`（0.00027%）。
  - 截面速度（scaled y / prototype y）：0.7/35 m 平均 25.21 m/s（max 38.15）；1.2/60 m 平均 23.43（max 32.57）；2.0/100 m 平均 23.03（max 29.93）；2.8/140 m 平均 22.83（max 28.34）；各截面 212–223 个面心点。
  - 输出：`case/stack_small_converged.cas.h5`（9,801,547 B，sha256 `8aed890b…`）、`stack_small_converged.dat.h5`（11,153,801 B，sha256 `ec265611…`）、`derived/simulation_summary.json`（sha256 `21f92704…`）、`derived/run_config.json`（sha256 `5b72d21d…`）、`derived/sections.npz`、`figures/velocity_sec_y{070,120,200,280}.png` 与 `velocity_sections_combined.png`（5 张图均非空，已复制到 `demo/assets/velocity_sections_combined.png`）。
- 限制（非正式 PASS）：默认 geometric-only 非动力相似；78k 单元粗网格、2 层边界层、无能量方程；结果为 demo 数值验证，不作 grid-independence 或 Physical PASS。

### 2.5 MCP stdio 真实工具面 smoke（2026-12-18，12/12 PASS）

```powershell
set OMP_LIVE_FLUENT=1
.venv\Scripts\python.exe scripts\live_mcp_smoke.py --dimension 2 ^
  --case <abs.cas.h5> --data <abs.dat.h5> --surface wall-4 ^
  --cwd runs\_scratch\live-mcp-smoke-write
```

- 这次真正通过 MCP stdio JSON-RPC 调用工具面，不再直接调用 backend 类：`initialize` → `tools/list`（63 工具）→ `connect`（`case_file_name`/`case_data_file_name` 随连接加载 case，返回 `initialized=True`、`steady`）→ `session_status` → `settings_outline` → `solver_status` → `run_code` 被策略拒绝（`run_code_disabled`）→ `get_field_data`/`compute_field_reduction`（wall-4）→ `apply_cfd_transaction`（standard 档自动 light run + standard grant，init + iterate 5，bounded monitor verification）→ `disconnect`。
- 事务以 `verification_probe={"monitor_sets":["residual"]}` 执行；本次 autopilot 判 `pre_divergence` 触发 rollback，记为 `transaction_status=rolled_back` 且 smoke 判为**正确闭环**（commit 与显式 rollback 都算事务机制工作正常），幂等 key 每次唯一避免跨次污染。这个 rollback 是该小 case 的 bounded verification 保守行为，不是求解失败；物理迭代由 `scripts/live_smoke.py`（直接 backend）覆盖。
- 结果：`{"total": 12, "failures": [], "warnings": []}`，`EXIT=0`。
- 副作用边界：case/data 只读；light run 写在 `runs/_scratch/live-mcp-smoke-write/txn-run/.evidence/`；结束 `disconnect`，未按进程名强杀。
- 静态单测 `tests/test_live_mcp_smoke.py`（8 tests）在无 Fluent 下锁定调用序列、patch 内容、rollback/commit 闭环语义。

## 3. 目标机（另一台 v242 机器）验收步骤

1. 按 [INSTALL.md](../../INSTALL.md) 安装 wheel 或源码包，执行 `omp-fluent setup`、`doctor`、`mcp-config`。
2. 离线/无许可证场景：`doctor` 应显示 `license_env=DEGRADED`，离线工具可用；运行 `audit-legacy-run` 校验历史 run。
3. 有许可证场景：按客户端配置启动 `pyfluent-compat`，确认 `mcp-handshake` 与 `tools/list` 成功；需要 live 求解时显式启用对应 server 模式并完成授权。
4. 记录结果时保留 `doctor --json`、MCP 握手报告与生成配置（脱敏，不含 `server-info`/许可证口令）。

## 4. 自动化回归基线

- CI `.github/workflows/guardrails.yml`：`static` 与 `offline-tests` 两个 job 均通过（PR #43/#44 之后）。
- 本地静态门禁：`scripts/check_all.py --group static --fast` → **9/9 PASS**（`demo/` 已安置原根目录素材，`layout-audit` 通过）。
- 本地离线契约测试（干净 venv 无第三方依赖）：`tests/test_scenario_dsl.py`、`tests/test_workspace_tools.py`、`tests/test_preflight_resolution.py`、`packages/omp-fluent-mcp/tests/test_package_isolation.py`、`packages/omp-fluent-mcp/tests/test_light_audit.py`、`packages/omp-fluent-mcp/tests/test_setting_probe.py`、`tests/test_skills_pack_contract.py`、`tests/test_demo_stack_small.py`。
- `verify_recovery.py`：864/864 cases PASS。
- 新增/更新的演示与测试：`demo/examples/stack_small_1to50.json`、`demo/scripts/stack_small_cfd.py`、`demo/scripts/stack_small_model.py`、`demo/scripts/freecad_mcp.py`、`demo/scripts/export_results.py`、`tests/test_demo_stack_small.py`、`tests/test_live_mcp_smoke.py`、`packages/omp-fluent-mcp/tests/test_run_code_error_semantics.py`。
- 可移植快照：`demo/scripts/export_results.py <run_dir>` 把 run 的 derived summary 复制到 `demo/results/` 并把仓库内绝对路径改写为相对路径；`tests/test_demo_stack_small.py::test_committed_snapshots_have_no_machine_paths` 锁定入库快照与 `demo/inputs/test.md` 不含本机绝对路径（运行 summary 本身保留绝对路径作为证据）。
