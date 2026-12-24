<div align="center">

# OMP Fluent

**面向 Ansys Fluent 2024 R2（v242）的 AI 原生 CFD 工程仿真平台**

*用自然语言把图纸、工况和工程问题交给 AI——由它完成建模核查、网格验收、受控求解、独立复算与论文级出图，人类只在关键决策点把关。*

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/03-live-fluent-setup.md) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[**English**](README.md) · [**安装指南**](docs/getting-started/README.md) · [**使用指南**](docs/usage/README.md) · [**通用 Prompt 库**](docs/prompts/README.md) · [**记忆库**](memory/README.md) · [**Demo 演示**](demo/README.md) · [**Skills 技能**](docs/skills/README.md)

<br/>

<img src="docs/assets/omp-fluent-demo.zh-CN.gif" width="100%" alt="OMP Fluent 实算演示：三维双入口 T 形流道从多面体网格切换到 H₂O 质量分数云图，并沿下游移动切面观察组分混合过程。" />

<sub><em>基于真实 Fluent 24.2 SP0 稳态终解（21,447 单元多面体网格）生成。白线沿下游空间移动，云图平滑仅用于可视化，所有守恒与均匀度统计均基于原始面值。<a href="demo/README.md#mixing">查看静态高清图与数据来源</a></em></sub>

</div>

## 项目简介

**OMP Fluent** 是一套让大语言模型（AI 助手）以**安全、可审计、可复现**的方式驱动 **Ansys Fluent 2024 R2（24.2.0 SP0）** 完成工程 CFD 仿真的开源平台。

传统的 CFD 自动化脚本往往“写死某个算例、出错就盲目重跑、缺证据也敢下结论”。OMP Fluent 面向**真实工程与科研用户**设计——你不需要记住复杂的 PyFluent API、TUI 命令或后处理脚本，只需像给资深 CFD 工程师布置任务一样，把图纸、STEP 模型、工况表和要回答的问题用自然语言发给 AI 助手，即可完成从前置量级核算到投稿级插图交付的全过程。

### 核心功能

| 能力阶段 | 面向用户的实际作用 |
| --- | --- |
| **前置核算与立项** | 自动读取图纸/工况表，核算流速、雷诺数 $Re$、马赫数 $Ma$ 与近壁首层高度 $h_0$，归档原始资料并冻结不可篡改的仿真规格（`CaseSpecIR v2` 单流体稳态，及 `schema_version == 3` 多区域共轭传热/导热与受控编译 UDF）。 |
| **流体域建模与三选一网格** | 支持 FreeCAD 流体域提取与双签核；在 Fluent Watertight、Gmsh 转多面体、外部米制网格三种正交路线间自动选型，并执行负体积与正交质量硬门禁。 |
| **受控求解与后台托管** | 预览方案、独立批准后，由后台 Worker 执行。AI 按方程选择残差标准，同时检查守恒、压降、温度或浓度的变化，说明[何时停止及为什么继续](docs/usage/convergence.md)。出现停滞、振荡或假收敛风险时，自动查找排查建议并给出[触发步号与实测依据](demo/convergence-diagnostics.md)。 |
| **多工况与网格验证** | 一键预览并编排三网格无关性研究（GCI）与多负荷 Sobol 参数筛选，自动保留失败点与未收敛点，明确区分网格误差与迭代波动。 |
| **零许可离线复核** | 无需启动 Fluent 或消耗许可，直接对第三方交付的 `.cas.h5`/`.dat.h5` 执行文件配对、分片合并读场、守恒复算与测点误差对账。 |
| **期刊级出图与报告同步** | 按单栏/双栏印刷尺寸生成平滑云图与原始面值对照图，输出可选中文字的矢量 PDF、600 dpi PNG、完整图注与带 SHA-256 校验的自动同步报告。 |

### 技术路线

OMP Fluent 采用**“六层纯注解 MCP 工具面 + 冻结规格与 Saga 事务台账 + 渐进式工程记忆 + 技能编排”**的四位一体架构：

```mermaid
flowchart LR
    U["用户（自然语言）<br/>提供图纸 / 工况 / 问题"] --> S["Skills 技能编排<br/>4 大用户技能 + 14 专项模块"]
    S <--> M["渐进式记忆库 memory/<br/>68 张工程卡 · 按阶段推荐"]
    S --> T["L0–L5 分层 MCP（29 工具）<br/>100% 纯注解 · 越层/越权阻断"]
    T --> G["带外人工批准 Permission Grant<br/>SQLite 台账 + Saga 事务防断电"]
    G --> W["隔离后台 Worker / 离线引擎<br/>Fluent 24.2 SP0 · FreeCAD · PyVista"]
    W --> D["证据验收与交付<br/>多证据门禁 · 论文级 PDF/PNG · 同步报告"]
```

1. **L0–L5 分层纯注解 MCP 工具面（29 工具）**：严格拆分只读工具与写/删工具；只读随时可用，写入按 `env → frame → mesh → solve → post → deliver` 六层阶段门禁控制，防止 AI 跳过前检直接改求解器。
2. **冻结规格（`CaseSpecIR v2` / `schema_version == 3`）与 SQLite Saga 事务**：每次计算（`Run`）在启动前冻结输入哈希与物理规格快照（`schema_version == 3` 多区域/编译 UDF 需额外通过 `qualify` 与 `udf` 带外 `oob-tty`/`oob-hmac-token` 授权）；所有状态变更先预览再幂等提交，断电或崩溃落入 `unknown-interrupted` 时自动写冻结，保护最后一个可信检查点。
3. **带外独立批准（Out-of-Band Grant）**：AI 可以拟方案、做预览、准备批准步骤，但真正消耗许可或修改状态的写入操作，必须由操作者本人在独立终端核对范围与预算后激活，聊天中的“同意”不会触发授权。
4. **按阶段查阅工程记忆**。AI 在体检、立项和切换阶段时收到相关摘要。比如烟囱纯流场会提示核查网格和守恒，加入示踪气体后还会提示检查压力出口的回流组分。本地混合检索支持口语提问、个人约定和项目私有规则。报错时自动查找相关经验，交付报告区分推荐和实际声明的取舍。经验证的恢复记录先进入项目候选区。[查看两个工况的逐阶段对照](demo/memory-recall.md)。
5. **诚实证据与多模型独立审查**：支持规划、执行、终审三角色异构模型分工；机械核查最高仅推进至 `EVIDENCE-COMPLETE`，缺失字段一律诚实记为 `UNKNOWN`（绝不填 0），最终工程结论 `Physical PASS` 始终由人类签发。

### 核心特色

- **全程自然语言操作，告别手敲代码**：从环境安装、工具接入到跑完完整仿真与出图，全部提供可直接复制给 AI 助手的中文 Prompt，非编程背景的流体工程师也能顺畅上手。
- **开箱即用的零许可能力**：没有安装 Fluent 也能立刻运行 6 个离线验证案例、复核第三方 `.cas.h5`/`.dat.h5` 结果、预览多工况设计矩阵与审阅科研图件。
- **物理与统计双红线**：连续云图平滑仅用于展示，所有极值、均匀度与通量守恒严格基于原始数据计算；绝不为了“好看”或“通过”而私自放宽收敛判据。
- **面向真实 Fluent 24.2 SP0 的深度排雷**：内置 35 条实机踩坑免疫卡，自动规避 Windows GBK 日志乱码、HDF5 多分片漏读、2D 组分数组错位、非 ASCII 几何名乱码等高频陷阱。

---

## 六大核心文档导航

点击下方任意板块进入对应的分步指南与子目录：

| 板块 | 核心内容与亮点 | 快捷直达 |
| --- | --- | --- |
| **1. 安装指南** | **无需手动敲命令**——分三步把 Prompt 发给 AI，自动完成独立环境安装、MCP 工具接入与本机 Fluent 体检。 | [进入安装指南 →](docs/getting-started/README.md) |
| **2. 使用指南** | 面向工程用户的自然语言闭环手册：立项冻结、关键节点独立批准、后台求解监控、异常续算与论文出图。 | [进入使用指南 →](docs/usage/README.md) |
| **3. 通用 Prompt 库** | 按仿真全流程分类的实战 Prompt，**置顶展示「烟囱流场与示踪剂稀释法完整流场仿真 Prompt」**（不含 Demo 提示词）。 | [进入通用 Prompt 库 →](docs/prompts/README.md) |
| **4. 记忆库** | 收录 **68 张**公共工程记忆卡（33 张规范卡 + 35 张踩坑卡），可直接问[网格达到什么标准才能转入求解](memory/contracts/mesh-to-solve.md)，也可按阶段获取建议。 | [进入记忆库 →](memory/README.md) |
| **5. Demo 演示** | 展示离线 6 案、公开实机基准、多工况对比图与论文样稿；**全部 Demo 专属提示词集中存放于此**。 | [进入 Demo 演示 →](demo/README.md) |
| **6. Skills 技能** | 详细介绍 `fluent-sim-flow`、`fluent-data-offline`、`journal-figure`、`ansys-license-recovery` 四大技能及使用指南。 | [进入 Skills 技能 →](docs/skills/README.md) |

---

<a id="offline"></a>
## 30 秒零许可上手

使用支持本地文件读写与 MCP 工具的 AI 助手，打开一个**专用于本项目的空文件夹**（或已有仓库目录），直接复制发送下面这段话：

```text
请帮我安装并接入 https://github.com/1liuyue/omp-fluent-mcp-skills 。
先检查当前目录和已有环境。复用兼容安装，不覆盖我的工作，只在独立虚拟环境里安装。
按项目的安装指南运行六个离线示例，告诉我哪些检查通过、哪项错误被正确拦截。
在我同意后，只为这个助手添加本项目的工具连接，只开放我选定的项目目录。
实际调用工具验证连接。如果需要我刷新客户端或批准访问，只告诉我这一步怎么做。
最后用日常语言列出现在能做的事和实算还缺什么。不要启动 Fluent 或修改许可。
```

> 想要更细致的安装步骤与排障说明，请查看[**安装指南**](docs/getting-started/README.md)；想直接体验公开算例，请前往[**Demo 演示与专属提示词**](demo/prompts/README.md)。

---

<a id="figures"></a>
## 论文级科研出图预览

![同色标比较粗、中、细网格和变负荷工况出口的水质量分数](docs/assets/outlet-comparison.png)

<sub><em>四工况出口 H₂O 质量分数同色标对比（双栏 180 mm，8 pt 嵌入字体，600 dpi）。平滑仅用于视觉呈现，均匀度与极值均取自原始面值。<a href="docs/assets/outlet-comparison.pdf">查看矢量 PDF</a> · <a href="docs/assets/outlet-comparison-cell.pdf">对照原始面值图</a> · <a href="docs/skills/journal-figure.md">了解 journal-figure 技能</a></em></sub>

---

## 延伸技术参考

- **架构与安全**：[MCP 29 工具契约](docs/architecture/tool-surface-contract.md) · [存储与 Saga 事务设计](docs/architecture/storage-and-saga.md) · [威胁模型与安全边界](docs/architecture/threat-model.md) · [静态守门员说明](docs/architecture/guardrails.md)
- **建模与审查生态**：[FreeCAD 流体域建模与双签核](docs/ai/freecad-geometry.md) · [多模型异构独立审查](docs/ai/multi-model-review.md) · [烟囱流场与示踪剂通用实验方案](docs/references/stack-flow-measurement-experiment-plan.md)
- **社区与版本**：[术语表](GLOSSARY.md) · [更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [学术引用](CITATION.cff)
