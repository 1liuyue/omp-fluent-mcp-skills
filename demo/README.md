# PyFluent 官方案例演示中心（OMP Fluent 治理版）

[首页](../README.md) · [安装指南](../docs/getting-started/README.md) · [使用指南](../docs/usage/README.md) · [通用 Prompt 库](../docs/prompts/README.md) · [记忆库](../memory/README.md) · [Skills 技能](../docs/skills/README.md)

本目录按 Ansys PyFluent 官方示例分类体系组织，完整复用 **OMP Fluent L0–L5 分层 MCP、`CaseSpecIR` 冻结规格、带外授权审批、多证据收敛审计与 600 dpi 科研图件质检**。所有运行产物严格隔离在 `demo/.runs/`（`.gitignore`），绝不写入 `projects/`。

[11 · 搅拌罐自由液面](multiphase/11-steady-vortex/README.md) 已在官方网格上核对 VOF 初始填充量和 Patch 离线回放，SP0 实机验证待完成。

[10 · 轴流风机性能曲线](rotating-machinery/10-axial-fan-performance-curve/README.md) 已完成五个工况的离线编译，SP0 实机验证待完成。

> **想直接让 AI 带你跑通这些官方案例？** 请查看 [**PyFluent Demo 专属提示词库 →**](prompts/README.md)。

---

## 一、基础流场、传热与混合（`basic-flow-heat-mixing/`）

本类别包含 **6 个 1:1 对齐 Ansys PyFluent 官方输入与物理设置**的端到端验收案例，全部已在本机 Ansys Fluent 24.2 SP0 完成实机闭环并归档 600 dpi 复核云图：

| 编号与目录 | 对应 PyFluent 官方页面 | 官方输入与 OMP 路由 | 实机验收状态（Fluent 24.2 SP0） | 核心演示能力 |
| --- | --- | --- | --- | --- |
| [**01 · Mixing Elbow**](basic-flow-heat-mixing/01-mixing-elbow/README.md) | `mixing_elbow_settings_api` | `mixing_elbow.msh.h5` · `SimulationSpec v2` (`solve`) | **1:1 实机验收**（对称面峰值流速 `+0.15%`，`EVIDENCE-COMPLETE`） | 3D 水介质冷热湍流混合、能量守恒、监控策略 v3 与图件质检 |
| [**02 · Conjugate Heat Transfer**](basic-flow-heat-mixing/02-conjugate-heat-transfer/README.md) | `conjugate_heat_transfer` | `cht_fin_htc_new.scdoc` · `RegionalSpec v3` (L2 周期 + L3 14 区 CHT) | **1:1 实机验收**（`452,614` 网格 / 9 对周期面，质量 `1.57e-6`、能量 `3.14e-5`，`EVIDENCE-COMPLETE`） | 百叶窗翅片管 14 区流固共轭传热、展向平移周期恢复、共形+非共形热接触 |
| [**03 · Parametric Static Mixer**](basic-flow-heat-mixing/03-parametric-static-mixer/README.md) | `parametric_static_mixer_1` | `Static_Mixer_main.cas.h5` · `SimulationSpec v2` + `Study v1` | **1:1 实机验收**（`Base DP` & `DP1` 温差 `< 0.04 K` / 速差 `< 0.36%`，`EVIDENCE-COMPLETE`） | 显式设计点批量审批与执行、受约束 Sobol 采样零写入预览与核秒预算 |
| [**04 · Species Transport**](basic-flow-heat-mixing/04-species-transport/README.md) | `species_transport` | `gascomb.msh.gz` · `SimulationSpec v2`（2D 轴对称燃烧） | **1:1 实机验收**（火焰峰值 `+0.17%`，出口温差 `+0.35%`，`EVIDENCE-COMPLETE`） | 2D 轴对称 `eddy-dissipation` 甲烷-空气燃烧、`mm→m` 缩放、`symmetry→axis` 转换与回流组分守恒 |
| [**05 · Catalytic Converter**](basic-flow-heat-mixing/05-catalytic-converter/README.md) | `catalytic_converter_workflow` | `catalytic_converter.dsco` · `RegionalSpec v3` (L2 5 区 + L3 多孔) | **1:1 实机验收**（`348,824` 网格 / 压降 `73.56 kPa`，5 区质量/能量误差 `< 3.2e-5`，`EVIDENCE-COMPLETE`） | 16 死区外壳自动剔除、5 区串联 `fluid-continuity` 与双层流多孔载体 |
| [**06 · Exhaust System FTM**](basic-flow-heat-mixing/06-exhaust-system-ftm/README.md) | `exhaust_system_settings_api` | `exhaust_system.fmd` · `SimulationSpec v2` (`mesh_then_solve` FTM) | **1:1 实机验收**（`255,481` 网格，`x=0.38 m` 峰值流速 `+0.32% / -0.24%`，`EVIDENCE-COMPLETE`） | 脏几何 `.fmd` 平台内 L2 容错建网（`ftm-dirty-geometry`）、死区过滤与 L3 三入口 `SST k-ω` |

---

## 二、外气动、可压缩流与瞬态（`aero-compressible-transient/`）

| 编号与目录 | 对应 PyFluent 官方页面 | 官方输入与 OMP 路由 | 实机验收状态（Fluent 24.2 SP0） | 核心演示能力 |
| --- | --- | --- | --- | --- |
| [**07 · Ahmed Body**](aero-compressible-transient/07-ahmed-body/README.md) | `ahmed_body_workflow` | 官方半车 CAD，v2 | 254,029 个单元，$C_d=0.2852$，$C_l=0.2550$，通量审计 `EVIDENCE-COMPLETE` | BOI 加密、多壁面选择与测力、移动地面 |
| [**08 · External Compressible Flow**](aero-compressible-transient/08-external-compressible-flow/README.md) | `external_compressible_flow` | 官方机翼导入失败，改用 NACA 0012 二维网格 | PBNS + SST 的 $C_d=0.02478$，$C_l=0.2551$，通量审计 `EVIDENCE-COMPLETE`。DBNS + SA + FMG 冷重载成功，质量误差 3.60%，通量审计 `FAIL` | 远场、Sutherland 黏度、壁面压力系数 |
| [**09 · Transient Compressible Nozzle**](aero-compressible-transient/09-transient-compressible-nozzle/README.md) | `transient_compressible_nozzle_workflow` | 官方 `nozzle.dsco`，v2 | 16,088 个单元。压力基 Coupled 复测 100 步全部收敛，统一焓参考后最大 3.297 W，`EVIDENCE-COMPLETE`。原密度基瞬态峰值 16.055 W，保留 `FAIL` | 独立密度基稳态、正弦背压、喉部和出口时序、四时刻激波诊断、能量差对照 |

07 和 08 的 PBNS 路线未留存监控式收敛证据，整案复核为 `UNKNOWN`。表中通量审计仅针对对应收支。

---

## 目录结构（精简原则：仅保留官方 1:1 必要文件）

```text
demo/
├── README.md                          # 本索引页（按官方类别组织）
├── pyfluent_cases.py                  # 官方案例元数据、下载与冻结脚手架
├── run_pyfluent_demos.py              # 统一 CLI（--list / --offline / --download / --prepare / --verify-existing）
├── prompts/README.md                  # Demo 专属自然语言提示词索引
├── basic-flow-heat-mixing/            # 类别一：基础流场、传热与混合
│   ├── 01-mixing-elbow/               # README.md · prompt.md · spec.json · reference.json · live_comparison.json · assets/
│   ├── 02-conjugate-heat-transfer/    # README.md · prompt.md · mesh_spec.json · spec.json · live_comparison.json · assets/
│   ├── 03-parametric-static-mixer/    # README.md · prompt.md · spec.json · study_plan.json · sampling_plan.json · reference.json · live_comparison.json · assets/
│   ├── 04-species-transport/          # README.md · prompt.md · spec.json · live_comparison.json · assets/
│   ├── 05-catalytic-converter/        # README.md · prompt.md · mesh_spec.json · spec.json · live_comparison.json · assets/
│   └── 06-exhaust-system-ftm/         # README.md · prompt.md · spec.json · reference.json · live_comparison.json · assets/
└── aero-compressible-transient/       # 类别二：外气动、可压缩流与瞬态
    ├── 07-ahmed-body/                 # README.md · prompt.md · mesh_spec.json · spec.json · live_comparison.json · assets/
    ├── 08-external-compressible-flow/ # README.md · prompt.md · spec.json · spec_dbns_sa_fmg.json · live_comparison.json · assets/
    └── 09-transient-compressible-nozzle/ # 原始方案、独立稳态和压力基复测 · assets/ · coupled/
```

---

## 统一命令入口（零许可离线 + 实机准备）

`--list` 和 `--offline` 覆盖 9 案。`--download`、`--prepare` 与 `--verify-existing` 适用于 01–06。07–09 的实机输入与复核流程见各案例说明。

```powershell
$py = '.\.venv\Scripts\python.exe'

# 1. 离线复核 01–06 基础流程和 07–09 的全部规格编译
& $py demo/run_pyfluent_demos.py --offline

# 2. 查看按类别组织的官方案例清单与官方文档链接
& $py demo/run_pyfluent_demos.py --list

# 3. 通过 ansys.fluent.core.examples.download_file 拉取官方真实几何/网格/算例文件（可选，需联网与 PyFluent）
& $py demo/run_pyfluent_demos.py --download 01-mixing-elbow

# 4. 为实机 Fluent 24.2 SP0 准备冻结 Run 并生成待人工带外授权命令（绝不自授权；02/05 可加 --stage mesh 准备 L2 建网）
& $py demo/run_pyfluent_demos.py --prepare 01-mixing-elbow

# 5. 离线独立复核 demo/.runs/pyfluent-live/ 中的实机收据哈希与守恒结果
& $py demo/run_pyfluent_demos.py --verify-existing
```

---

<a id="mixing"></a>
## 静态高清图展示与诚实数据声明

![汽车排气歧管容错建网实机复核图：x = 0.38 m 中心截面 100 步与 200 步速度模对比（600 dpi）](basic-flow-heat-mixing/06-exhaust-system-ftm/assets/x038_velocity_contour.png)

- **诚实保真**：上图来自案例 `06-exhaust-system-ftm`（官方脏几何 `exhaust_system.fmd` 在本机 Fluent 24.2 SP0 完成 L2 容错建网 255,481 单元 → L3 三入口 `SST k-ω` 实机终解，600 dpi 无截断共享色标）；云图节点插值仅用于视觉呈现，截面峰值流速（`5.385 m/s` / `5.367 m/s`，对照官方 `5.38 m/s` 偏差 `+0.32% / −0.24%`）与通量守恒均严格基于原始三维 CFF 单元值计算，并通过像素与文本碰撞门禁。
- **更多官方 600 dpi 实机复核图**：[01 · 混合弯管](basic-flow-heat-mixing/01-mixing-elbow/README.md) · [02 · 翅片管共轭传热](basic-flow-heat-mixing/02-conjugate-heat-transfer/README.md) · [03 · 静态混合器参数研究](basic-flow-heat-mixing/03-parametric-static-mixer/README.md) · [04 · 轴对称燃烧组分输运](basic-flow-heat-mixing/04-species-transport/README.md) · [05 · 催化转化器多孔介质](basic-flow-heat-mixing/05-catalytic-converter/README.md)。
