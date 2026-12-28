<div align="center">

# OMP Fluent

**面向 Ansys Fluent 2024 R2（24.2 SP0）的 AI 原生 CFD 工程仿真平台**

*用自然语言把图纸、工况与工程问题交给 AI——由平台执行几何核查、网格验收、受控求解、独立复算与科研出图；人类只在授权与物理结论处把关。*

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml)
[![Python](https://img.shields.io/badge/Python-3.12%E2%80%933.14-3776AB)](pyproject.toml)
[![Fluent](https://img.shields.io/badge/Ansys%20Fluent-24.2%20SP0-DF9822)](docs/getting-started/03-live-fluent-setup.md)
[![PyFluent Demos](https://img.shields.io/badge/PyFluent%20Demos-6%2F6%20%E5%AE%9E%E6%9C%BA%E9%97%AD%E7%8E%AF-2E8B57)](demo/README.md)
[![License](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[**30 秒快速上手**](#quick-start) · [**安装指南**](docs/getting-started/README.md) · [**使用指南**](docs/usage/README.md) · [**通用 Prompt 库**](docs/prompts/README.md) · [**工程记忆库**](memory/README.md) · [**官方案例 Demo**](demo/README.md) · [**Skills 技能**](docs/skills/README.md)

</div>

---

## 一、定位与核心能力

**OMP Fluent** 让 AI 助手以**安全、可审计、可复现**的方式驱动 Ansys Fluent 24.2 SP0，解决传统 CFD 自动化脚本“写死单算例、出错盲目重跑、缺少证据也敢下结论”的痛点。用户无需记忆 PyFluent API 或 TUI 命令，全程通过自然语言即可完成从前置核算到成果交付的闭环。

| 仿真阶段 | 面向工程与科研用户的实际能力 |
| --- | --- |
| **1. 前置核算与规格冻结** | 读取图纸与工况表，核算特征流速、雷诺数 Re、马赫数 Ma 与近壁首层高度 h₀；将原始资料只读归档至 `inputs/`（带 SHA-256），冻结 `CaseSpecIR v2`（单流体稳态）或 `schema_version == 3`（多区域 CHT、多孔介质、周期边界与受控编译 UDF）。 |
| **2. 流体域建模与三选一网格** | 支持 FreeCAD 流体域提取与双签核晋级；在 Fluent Watertight / Fault-Tolerant Meshing、Gmsh 转多面体、外部米制网格三条正交路线间自动选型，强制执行负体积与正交质量硬门禁。 |
| **3. 受控求解与多证据收敛** | 先干跑预览编译后的操作序列，经人类带外授权后交由隔离 Worker 执行；联合监控各方程残差、有符号边界质量/能量/组分通量守恒与工程目标量稳定窗口（详见[收敛与停止判据](docs/usage/convergence.md)）。 |
| **4. 参数化与网格无关性研究** | 一键预览并编排三网格无关性研究（GCI）、多负荷 Sobol 参数筛选与显式设计点研究，完整保留失败点与未收敛点，明确区分网格离散误差与迭代波动。 |
| **5. 零许可离线独立复核** | 无需启动 Fluent 或消耗许可，直接对第三方 `.cas.h5` / `.dat.h5` 执行文件配对、HDF5 多分片合并读场、守恒复算、Run 台账完整性取证与测点误差对账。 |
| **6. 科研出图与报告同步** | 按单栏（85 mm）/ 双栏（180 mm）印刷尺寸生成平滑云图与原始面值对照图，输出可选中文字的矢量 PDF、600 dpi PNG、规范图注及带哈希校验的自动同步报告。 |

---

三维湍流的实测范围和局限见[三档网格审查](docs/rebuild/phase8-reliability-review.md)和[核数、残差与统计窗对照](docs/rebuild/phase8-control-review.md)。两套管网的脉动统计仍未收敛。参见[第八至十二阶段路线和盲测登记](docs/rebuild/phase8-12-roadmap.md)。`omp-fluent workflow` 支持[受限中文工况、三维管网建网与调度](docs/rebuild/phase12-network-setup.md)和[归档结果复审](docs/rebuild/phase12-network-review.md)。

### 通用能力注册表

通过现有的 `api_discover(path="capabilities", dimension=2)` 查询能力注册表，三维工况改用 `dimension=3`。可用 `capabilities.measurement` 等子路径按类别筛选。v2 与 v3 共用边界设置、测量解析、求解阶段编译与冷重载校验，MCP 工具数仍为 29。

- `verified_live` 表示本机、该维度和对应 `qualification_key` 有匹配的实机回执。设置回读与守恒审计各自取证。
- `declared_offline` 表示已实现，但缺少匹配的本机凭据。`unavailable` 表示当前不可用。
- [运行时资格](src/pyfluent_mcp_compat/operation_qualification.py)可用 `omp-fluent profile qualify <run_dir>` 离线复核。添加 `--publish` 将核验结果写入与 `profile-lock.json` 哈希绑定的本机索引。用 `omp-fluent profile verify --require-operation 2:boundary_pressure_far_field` 检查单项资格。
- 对已明确委托的 v2 运行，`profile qualify --delegated` 可复核带外 CLI 授权。它要求运行期间的 `solve` 和 `qualify` 记录、完整事务、冷重载、整案与通量双重 `EVIDENCE-COMPLETE`，按 `oob-cli` 留痕。该选项无法激活授权或签发 `Physical PASS`，也不适用于多区域或 UDF。

## 二、架构与安全底线

```mermaid
flowchart LR
    U["用户自然语言需求"] --> S["Skills 技能编排"]
    S <--> M["渐进式记忆库 · 77 张卡"]
    S --> T["L0–L5 分层 MCP · 29 工具"]
    T --> G["带外人工授权 · SQLite Saga"]
    G --> W["隔离 Worker / 离线引擎"]
    W --> D["多证据验收 · 图件与报告交付"]
```

- **L0–L5 纯注解 MCP 工具面（29 工具）**：只读检查随时可用，状态写入严格按 `env → frame → mesh → solve → post → deliver` 六层推进，越层返回 `layer_blocked`、越权返回 `permission_denied`。
- **冻结规格与 Saga 事务防断电**：`.evidence/state.db` 为唯一写入真源；任何状态变更遵循 `pending → checkpoint → apply → readback → verify → committed`，异常中断自动落入 `unknown-interrupted` 并冻结写入，保护最后可信检查点。
- **防自授权与诚实裁决上限**：AI 仅可发起授权提案，真正执行写入或消耗许可必须由操作者通过带外 CLI 独立批准（支持 `--require-tty` 与 HMAC 令牌）；机械检验最高仅推进至 `EVIDENCE-COMPLETE`，缺失或非有限字段一律记为 `UNKNOWN`（绝不填 0），最终 `Physical PASS` 始终由人类签发。
- **渐进式工程记忆与 SP0 踩坑免疫**：内置 **77 张公共记忆卡**（33 张方法规范卡 + 44 张 Fluent 24.2 SP0 实机踩坑免疫卡），支持本地混合检索及个人/项目覆盖层，自动规避 Windows GBK 日志乱码、HDF5 多分片漏读、2D 组分数组错位、周期面重命名等高频陷阱。

---

## 三、PyFluent 案例与实机证据

### 基础流场、传热与混合（6 / 6）

仓库完整迁移了 Ansys PyFluent 官方示例中的 **「基础流场、传热与混合」** 全部 6 个代表算例，均已使用官方原文件在本机 **Ansys Fluent 24.2 SP0** 通过 OMP Fluent 平台主导完成端到端实机闭环（[查看完整对比与复核图件 →](demo/README.md)）：

| 编号与案例 | 官方原文件 | 平台规格与路由 | 实机复核结果（Fluent 24.2 SP0） |
| --- | --- | --- | --- |
| [**01 · 混合弯管**](demo/basic-flow-heat-mixing/01-mixing-elbow/README.md) | `mixing_elbow.msh.h5` | `v2` · 3D 湍流冷热混合 | 对称面峰值流速偏差 `+0.15%`，质量/能量守恒闭合，`EVIDENCE-COMPLETE` |
| [**02 · 翅片管共轭传热**](demo/basic-flow-heat-mixing/02-conjugate-heat-transfer/README.md) | `cht_fin_htc_new.scdoc` | `v3` · L2 周期建网 + L3 14 区 CHT | `452,614` 网格、9 对周期面恢复，300 次后质量相对误差 `1.14e-6`、全局能量相对误差 `5.08e-6` |
| [**03 · 静态混合器参数研究**](demo/basic-flow-heat-mixing/03-parametric-static-mixer/README.md) | `Static_Mixer_main.cas.h5` | `v2` + `Study v1` 显式设计点 / Sobol | `Base DP` 与 `DP1` 出口温差 `< 0.04 K`、速差 `< 0.36%` |
| [**04 · 轴对称燃烧组分输运**](demo/basic-flow-heat-mixing/04-species-transport/README.md) | `gascomb.msh.gz` | `v2` · 2D 轴对称 `eddy-dissipation` | 火焰峰值温差 `+0.17%`，出口平均温差 `+0.35%`，CH₄/CO₂ 组分闭合 |
| [**05 · 催化转化器多孔介质**](demo/basic-flow-heat-mixing/05-catalytic-converter/README.md) | `catalytic_converter.dsco` | `v3` · L2 5 区建网 + L3 多孔载体 | `348,824` 网格、16 死区自动剔除，续算至第 1000 次，压降 `73.377 kPa` |
| [**06 · 排气歧管容错建网**](demo/basic-flow-heat-mixing/06-exhaust-system-ftm/README.md) | `exhaust_system.fmd` | `v2` · L2 FTM + L3 三入口 SST k-ω | `255,481` 网格，x = 0.38 m 截面峰值流速偏差 `+0.32% / −0.24%` |

<a id="figures"></a>
### 外气动、可压缩流与瞬态

| 案例 | 输入和求解方法 | SP0 实机证据 |
| --- | --- | --- |
| [07 · Ahmed Body](demo/aero-compressible-transient/07-ahmed-body/README.md) | 官方半车 CAD，254,029 个单元，移动地面和车身多壁面测力 | 监控续算至第 350 次，$C_d=0.28520$，$C_l=0.25435$，质量相对误差 `5.04e-10` |
| [08 · 跨声速外流](demo/aero-compressible-transient/08-external-compressible-flow/README.md) | 官方三维 ONERA M6（Mach 0.8395）与二维 NACA 0012（Mach 0.8） | 三维机翼四核建场、双核续算，$C_L=0.266219$、$C_D=0.017892$，见[远场舍入复核和近壁检查](demo/aero-compressible-transient/08-external-compressible-flow/README.md)。二维 PBNS + SST 的 $C_d=0.02478$，$C_l=0.25511$，质量相对误差 `1.33e-9`。DBNS + SA + FMG 的质量误差为 3.60%，守恒审计 `FAIL` |
| [09 · 瞬态可压缩喷管](demo/aero-compressible-transient/09-transient-compressible-nozzle/README.md) | 官方 `nozzle.dsco`，稳态转正弦背压，附[能量差对照](demo/aero-compressible-transient/09-transient-compressible-nozzle/coupled/pressure-history.png)和[流场](demo/aero-compressible-transient/09-transient-compressible-nozzle/coupled/shock-evolution.png) | 压力基 Coupled 复测 100 步全部收敛，统一焓参考后峰值 3.297 W < 10 W，`EVIDENCE-COMPLETE`。原密度基瞬态有 28 步超限，保留 `FAIL` |

**SP0 整案复核 9/9**，详见[实机复核摘要](demo/monitored-replay.json)。10 份指定运行的整案与守恒均达到 `EVIDENCE-COMPLETE`，其中 03 包含两个设计点。机械验收未签发 `Physical PASS`。07 和 08 原始运行缺少监控记录，保留 `UNKNOWN`，上表列出新的监控续算结果。

运行 `python demo/run_pyfluent_demos.py --offline` 可复核六个基础流程及三个新案例的规格编译。持有本地实机归档时，运行 `python demo/run_pyfluent_demos.py --verify-existing` 可按[运行索引](demo/live-runs.json)独立复核 9 案。

[二维圆柱绕流盲测](tests/fixtures/cylinder_re100/README.md)采用独立轻量网格。Re = 100 时，4,000 步均收敛，后 100 s 的升力时序给出 St = 0.16623，较 0.165 高 0.75%。原试验暴露两处通用日志问题，修复后复测，未满足首次零源码修改的要求。

### 科研出图样张

![催化转化器 5 区多孔介质实机复核图：中心截面静压与速度模分布及 5 站位质量加权平均流速（600 dpi）](demo/basic-flow-heat-mixing/05-catalytic-converter/assets/catalytic_converter_official_flow.png)

<sub><em>案例 05（官方 <code>catalytic_converter.dsco</code>）：L2 Watertight 建网（348,824 多面体单元，自动剔除 16 个外壳死区）→ L3 5 区串联多孔介质实机终解（600 dpi，无截断色标）。云图插值仅用于视觉呈现，压降 ΔP = 73.56 kPa 与各轴向站位质量加权平均流速均取自原始三维 CFF 单元值。<a href="demo/basic-flow-heat-mixing/05-catalytic-converter/README.md">查看案例详情</a> · <a href="demo/README.md">查看全部案例</a> · <a href="docs/skills/journal-figure.md">了解 journal-figure 技能</a></em></sub>

---

<a id="quick-start"></a>
<a id="offline"></a>
## 四、30 秒零许可快速上手

### 方式一：直接发给 AI 助手（推荐，无需手敲命令）

使用支持本地文件读写与 MCP 工具的 AI 客户端，打开专用于本项目的空目录（或已克隆仓库目录），复制发送：

```text
请帮我安装并接入 https://github.com/1liuyue/omp-fluent-mcp-skills 。
先检查当前目录和已有环境。复用兼容安装，不覆盖我的工作，只在独立虚拟环境里安装。
按项目的安装指南运行六个离线示例，告诉我哪些检查通过、哪项错误被正确拦截。
在我同意后，只为这个助手添加本项目的工具连接，只开放我选定的项目目录。
实际调用工具验证连接。如果需要我刷新客户端或批准访问，只告诉我这一步怎么做。
最后用日常语言列出现在能做的事和实算还缺什么。不要启动 Fluent 或修改许可。
```

### 方式二：本地终端零许可自检（无需 Fluent 许可）

```powershell
# 创建独立虚拟环境并安装核心包（如需出图与开发校验，将 . 改为 ".[figures,dev]"）
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[figures,dev]"

# 运行 6 个 PyFluent 官方案例零许可离线治理验证
.\.venv\Scripts\python.exe demo/run_pyfluent_demos.py --offline

# 运行完整 Suite A 发布门禁（6 项静态护栏 + 410 项单测 + 6 案离线治理 + M0 纵向冒烟）
.\.venv\Scripts\python.exe scripts/verify_release_gates.py --suite A
```

---

## 五、文档导航

| 板块 | 核心内容 | 直达链接 |
| --- | --- | --- |
| **1. 安装指南** | 三步完成独立环境安装、MCP 客户端接入与本机 Fluent 24.2 SP0 体检 | [进入安装指南 →](docs/getting-started/README.md) |
| **2. 使用指南** | 立项冻结、带外授权审批、后台求解监控、异常续算与论文出图闭环手册 | [进入使用指南 →](docs/usage/README.md) |
| **3. 通用 Prompt 库** | 按仿真全流程归档的实战 Prompt（置顶：烟囱流场与示踪剂稀释法完整仿真） | [进入通用 Prompt 库 →](docs/prompts/README.md) |
| **4. 工程记忆库** | 77 张公共记忆卡（33 张规范卡 + 44 张 SP0 踩坑免疫卡）与自然语言召回指南 | [进入工程记忆库 →](memory/README.md) |
| **5. 官方案例 Demo** | 6 个基础流程、3 个外气动和瞬态案例、复核图与提示词 | [进入官方案例 Demo →](demo/README.md) |
| **6. Skills 技能** | `fluent-sim-flow`、`fluent-data-offline`、`journal-figure`、`ansys-license-recovery` 详解 | [进入 Skills 技能 →](docs/skills/README.md) |

---

## 六、延伸技术参考

- **架构与安全**：[MCP 29 工具契约](docs/architecture/tool-surface-contract.md) · [存储与 Saga 事务](docs/architecture/storage-and-saga.md) · [威胁模型与安全边界](docs/architecture/threat-model.md) · [静态守门员说明](docs/architecture/guardrails.md)
- **建模与独立审查**：[FreeCAD 流体域建模与双签核](docs/ai/freecad-geometry.md) · [多模型异构独立审查](docs/ai/multi-model-review.md) · [烟囱流场与示踪剂通用实验方案](docs/references/stack-flow-measurement-experiment-plan.md)
- **项目与社区**：[术语表](GLOSSARY.md) · [更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [学术引用](CITATION.cff)
