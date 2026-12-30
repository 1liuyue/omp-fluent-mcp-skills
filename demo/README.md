# PyFluent 官方案例演示中心（OMP Fluent 治理版）

[首页](../README.md) · [安装指南](../docs/getting-started/README.md) · [使用指南](../docs/usage/README.md) · [通用 Prompt 库](../docs/prompts/README.md) · [记忆库](../memory/README.md) · [Skills 技能](../docs/skills/README.md)

本目录按 Ansys PyFluent 官方示例分类体系组织，完整复用 **OMP Fluent L0–L5 分层 MCP、`CaseSpecIR` 冻结规格、按任务自动准入、多证据收敛审计与 600 dpi 科研图件质检**。所有运行产物严格隔离在 `demo/.runs/`（`.gitignore`），绝不写入 `projects/`。

> **想直接让 AI 带你跑通这些官方案例？** 请查看 [**PyFluent Demo 专属提示词库 →**](prompts/README.md)。

---

**本机 SP0 整案复核 9/9**。见[10 份运行的复核摘要](monitored-replay.json)和[验收范围](../docs/rebuild/phase1-generality-review.md)。03 按两个设计点合并判定。原始对照数据与后续监控复测分别保留。机械验收上限为 `EVIDENCE-COMPLETE`。

## 一、基础流场、传热与混合（`basic-flow-heat-mixing/`）

本类别包含 **6 个 1:1 对齐 Ansys PyFluent 官方输入与物理设置**的端到端验收案例，全部已在本机 Ansys Fluent 24.2 SP0 完成实机闭环并归档 600 dpi 复核云图：

| 编号与目录 | 对应 PyFluent 官方页面 | 官方输入与 OMP 路由 | 实机验收状态（Fluent 24.2 SP0） | 核心演示能力 |
| --- | --- | --- | --- | --- |
| [**01 · Mixing Elbow**](basic-flow-heat-mixing/01-mixing-elbow/README.md) | `mixing_elbow_settings_api` | `mixing_elbow.msh.h5` · `CaseGraph IR v4` (`solve`) | **1:1 实机验收**（对称面峰值流速 `+0.15%`，`EVIDENCE-COMPLETE`） | 3D 水介质冷热湍流混合、能量守恒、监控策略 v3 与图件质检 |
| [**02 · Conjugate Heat Transfer**](basic-flow-heat-mixing/02-conjugate-heat-transfer/README.md) | `conjugate_heat_transfer` | `cht_fin_htc_new.scdoc` · `CaseGraph IR v4` (L2 周期 + L3 14 区 CHT) | `452,614` 网格，9 对周期面，四核复测质量相对误差 `1.14e-6`，全局能量相对误差 `5.08e-6`，整案 `EVIDENCE-COMPLETE` | 百叶窗翅片管 14 区流固共轭传热、展向平移周期恢复、共形+非共形热接触 |
| [**03 · Parametric Static Mixer**](basic-flow-heat-mixing/03-parametric-static-mixer/README.md) | `parametric_static_mixer_1` | `Static_Mixer_main.cas.h5` · `CaseGraph IR v4` + `Study v1` | **1:1 实机验收**（`Base DP` & `DP1` 温差 `< 0.04 K` / 速差 `< 0.36%`，`EVIDENCE-COMPLETE`） | 显式设计点批量审批与执行、受约束 Sobol 采样零写入预览与核秒预算 |
| [**04 · Species Transport**](basic-flow-heat-mixing/04-species-transport/README.md) | `species_transport` | `gascomb.msh.gz` · `CaseGraph IR v4`（2D 轴对称燃烧） | **1:1 实机验收**（火焰峰值 `+0.17%`，出口温差 `+0.35%`，`EVIDENCE-COMPLETE`） | 2D 轴对称 `eddy-dissipation` 甲烷-空气燃烧、`mm→m` 缩放、`symmetry→axis` 转换与回流组分守恒 |
| [**05 · Catalytic Converter**](basic-flow-heat-mixing/05-catalytic-converter/README.md) | `catalytic_converter_workflow` | `catalytic_converter.dsco` · `CaseGraph IR v4` (L2 5 区 + L3 多孔) | `348,824` 网格，四核续算至第 1000 次，压降 `73.377 kPa`，整案 `EVIDENCE-COMPLETE` | 16 死区外壳自动剔除、5 区串联 `fluid-continuity` 与双层流多孔载体 |
| [**06 · Exhaust System FTM**](basic-flow-heat-mixing/06-exhaust-system-ftm/README.md) | `exhaust_system_settings_api` | `exhaust_system.fmd` · `CaseGraph IR v4` (`mesh_then_solve` FTM) | **1:1 实机验收**（`255,481` 网格，`x=0.38 m` 峰值流速 `+0.32% / -0.24%`，`EVIDENCE-COMPLETE`） | 脏几何 `.fmd` 平台内 L2 容错建网（`ftm-dirty-geometry`）、死区过滤与 L3 三入口 `SST k-ω` |

---

## 二、外气动、可压缩流与瞬态（`aero-compressible-transient/`）

| 编号与目录 | 对应 PyFluent 官方页面 | 官方输入与 OMP 路由 | 实机验收状态（Fluent 24.2 SP0） | 核心演示能力 |
| --- | --- | --- | --- | --- |
| [**07 · Ahmed Body**](aero-compressible-transient/07-ahmed-body/README.md) | `ahmed_body_workflow` | 官方半车 CAD，CaseGraph IR v4 | 254,029 个单元，$C_d=0.28520$，$C_l=0.25435$，整案 `EVIDENCE-COMPLETE` | BOI 加密、多壁面选择与测力、移动地面 |
| [**08 · External Compressible Flow**](aero-compressible-transient/08-external-compressible-flow/README.md) | `external_compressible_flow` | 官方 ONERA M6 机翼与独立的 NACA 0012 二维网格 | 三维 PMDB 导入、458,937 单元、四核建场与双核续算，独立复核远场相消后达到 `EVIDENCE-COMPLETE`。二维 PBNS + SST 的 $C_d=0.02478$，$C_l=0.25511$，整案 `EVIDENCE-COMPLETE`。DBNS + SA + FMG 冷重载成功，质量误差 3.60%，通量审计 `FAIL` | 远场、Sutherland 黏度、壁面压力系数 |
| [**09 · Transient Compressible Nozzle**](aero-compressible-transient/09-transient-compressible-nozzle/README.md) | `transient_compressible_nozzle_workflow` | 官方 `nozzle.dsco`，CaseGraph IR v4 | 16,088 个单元。压力基 Coupled 复测 100 步全部收敛，统一焓参考后最大 3.297 W，`EVIDENCE-COMPLETE`。原密度基瞬态峰值 16.055 W，保留 `FAIL` | 独立密度基稳态、正弦背压、喉部和出口时序、四时刻激波诊断、能量差对照 |

07 和 08 的联合收敛结论来自后续监控复测。历史运行缺少相同的监控证据，不能用复测状态替代原图对应的状态。08 密度基方案和 09 密度基瞬态仍保留各自的失败记录。

## 使用和清理归档

- 公开目录保留说明、冻结规格、数据和历史图。图件复审覆盖 9 个案例的 21 张 PNG 与 8 份配套 PDF。使用前请读各案例勘误，尤其是 04 转化率、07 对称面、08 弦向坐标及 09 两套焓参考。独立投稿图的要求见[选图与数据核验](../skills/journal-figure/references/data.md)。
- `--offline` 检查两类 demo 的图片链接、印刷分辨率和可见内容，并对有摘要的外流与瞬态资产复核 SHA-256。像素检查不能证明物理结论。只有本机归档完整时才使用 `--verify-existing` 重放实算记录。
- 清理本地缓存先用 `omp-fluent cleanup-run <run_dir> --keep-latest 1` 预览。核对实算已完成、终解成对且可验证，并检查跨目录续算引用。研究统计窗、耐久性分段、瞬态时刻场和恢复点可能依赖旧检查点。保留这些证据，确认候选集合后再对对应 Run 使用 `--apply`。清理后重新执行 `--verify-existing`。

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

`--list`、`--offline` 和 `--verify-existing` 覆盖 9 案。`--download` 与 `--prepare` 适用于 01–06。07–09 的实机输入与复核流程见各案例说明。

```powershell
$py = '.\.venv\Scripts\python.exe'

# 1. 离线复核 01–06 基础流程和 07–09 的全部规格编译
& $py demo/run_pyfluent_demos.py --offline

# 2. 查看按类别组织的官方案例清单与官方文档链接
& $py demo/run_pyfluent_demos.py --list

# 3. 通过 ansys.fluent.core.examples.download_file 拉取官方真实几何/网格/算例文件（可选，需联网与 PyFluent）
& $py demo/run_pyfluent_demos.py --download 01-mixing-elbow

# 4. 只冻结和预览，不开算（02/05 可加 --stage mesh 准备 L2 建网）
& $py demo/run_pyfluent_demos.py --prepare 01-mixing-elbow

# 请求实算时，AI 核对 source_origin 是 official_downloaded 后按 Run 路线执行：
# 网格用 mesh-build 预览并提交；求解用 solve submit 排队并启动 Worker，无需手动批准。

# 5. 复核 demo/.runs/ 内指定的实机台账。可用 --archive-root 指定本机归档根目录
& $py demo/run_pyfluent_demos.py --verify-existing
```

`--verify-existing` 按[运行索引](live-runs.json)检查冻结规格、事务、求解回执、重载后的 case/data 文件、逐批记录、四项机械门禁及报告同步状态。03 要求两个设计点分别达标。任一必需记录缺失时，相应案例为 `UNKNOWN`，命令返回非零。只克隆仓库时可运行 `--offline`。公开摘要和历史对照表均不能替代本地台账。

---

<a id="mixing"></a>
## 静态高清图展示与诚实数据声明

![汽车排气歧管容错建网实机复核图：x = 0.38 m 中心截面 100 步与 200 步速度模对比（600 dpi）](basic-flow-heat-mixing/06-exhaust-system-ftm/assets/x038_velocity_contour.png)

- **诚实保真**：上图来自案例 `06-exhaust-system-ftm`（官方脏几何 `exhaust_system.fmd` 在本机 Fluent 24.2 SP0 完成 L2 容错建网 255,481 单元 → L3 三入口 `SST k-ω` 实机终解，600 dpi 无截断共享色标）；云图节点插值仅用于视觉呈现，截面峰值流速（`5.385 m/s` / `5.367 m/s`，对照官方 `5.38 m/s` 偏差 `+0.32% / −0.24%`）与通量守恒均严格基于原始三维 CFF 单元值计算，并通过像素与文本碰撞门禁。
- **更多官方 600 dpi 实机复核图**：[01 · 混合弯管](basic-flow-heat-mixing/01-mixing-elbow/README.md) · [02 · 翅片管共轭传热](basic-flow-heat-mixing/02-conjugate-heat-transfer/README.md) · [03 · 静态混合器参数研究](basic-flow-heat-mixing/03-parametric-static-mixer/README.md) · [04 · 轴对称燃烧组分输运](basic-flow-heat-mixing/04-species-transport/README.md) · [05 · 催化转化器多孔介质](basic-flow-heat-mixing/05-catalytic-converter/README.md)。
