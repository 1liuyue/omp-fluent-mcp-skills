<div align="center">

# OMP Fluent

**面向 Ansys Fluent 2024 R2 (v242) 的 AI 原生 CFD 工程仿真平台**

*用自然语言打通：平面图纸 → FreeCAD 流体域建模 → 三选一网格 → 冻结规格受控求解 → 多证据验证 → PyVista / ParaView 科研出图与报告交付*

[![CI Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Ansys Fluent 24.2](https://img.shields.io/badge/Ansys%20Fluent-24.2%20SP0-FFB71B)](docs/architecture/tool-surface-contract.md)
[![MCP 29 工具](https://img.shields.io/badge/MCP%20工具面-29%20个纯注解工具-0EA5E9)](docs/architecture/tool-surface-contract.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E)](LICENSE)

[**English**](README.md) · [**零基础三步安装指南**](docs/getting-started/README.md) · [**26 条实战 Prompt**](docs/prompts/README.md) · [**离线演示库**](demo/README.md) · [**FreeCAD 建模生态**](docs/ai/freecad-geometry.md)

<br/>

<img src="docs/assets/omp-fluent-demo.zh-CN.gif" alt="OMP Fluent v4.2 全流程演示 — Tier A 零许可门禁、Fluent 24.2 SP0 实算验收（B01/B02）与科研出图质检（B03）" width="920"/>

<sub><em>基于真实 Tier A（6/6）与 Tier B（Ansys Fluent 24.2 SP0）实算数据生成的端到端演示动画 — 运行于隔离目录 <code>demo/.runs/</code>。</em></sub>

</div>

---

## 一图看懂全链路架构

```mermaid
flowchart LR
    A["平面图纸 / 自然语言<br/>FreeCAD 仅建流体域"] -->|"AI+人工双签核<br/>promote-geometry"| B["不可变 inputs/<br/>+ 冻结 project.json"]
    B --> C["L0–L5 分层 MCP<br/>29 个扁平纯注解工具"]
    M["渐进记忆库 memory/<br/>57 规范卡 · 35 踩坑卡"] <-->|"L0/L1/L2 按需召回<br/>+ 踩坑免疫飞轮"| C
    C --> D["3 种正交网格方法<br/>Watertight · Gmsh · 导入"]
    D --> E["Saga 补偿事务<br/>SQLite 台账 + 带外授权"]
    E --> F["多证据验证<br/>守恒 · y+ · GCI"]
    F --> G["PyVista / ParaView<br/>7 单图 · 9 组图 + 自动质检"]
```

---

## 你可以直接这样对 AI 说

兼容 **OMP、WorkBuddy、豆包、Antigravity、Claude Code、VS Code** 等支持 MCP 的 AI 客户端：

```text
请使用 fluent-sim-flow 对我晋级后的 STEP 几何完成稳态 CFD 仿真：
1. 先做量级核算（雷诺数、马赫数、首层网格高度 h0）并按需查阅记忆库。
2. 向我申请带外授权，按工况选择最合适的网格方法并通过质量门禁。
3. 所有 Fluent 设置变更先做 Saga 干跑预览再提交，求解后核验质量守恒与壁面 y+。
4. 生成统一色标组合图与 figure_manifest.json，并完成空白/碰撞/色标自动质检。
```

---

## 为什么选择 OMP Fluent？

| 对比维度 | 传统一次性脚本 / 裸大模型 | OMP Fluent (v4.2) |
| --- | --- | --- |
| **MCP 工具面** | 动辄 70+ 工具或裸开高危 `run_code` | **L0–L5 共 29 个扁平、100% 纯注解工具**，按 `(session_id, run_id)` 隔离写门禁 |
| **状态与崩溃安全** | 散落 JSON 文件，中途崩溃易状态分裂 | **SQLite `state.db` 唯一真源** + Saga 补偿事务（异常即 `unknown-interrupted` 写冻结） |
| **权限与不可变底线** | AI 可能自授权、改写源几何或误删结果 | `inputs/` 全程只读；**激活授权与签发 `Physical PASS` 强制走带外 CLI**；清理检查点实时重算终产哈希 |
| **工程经验沉淀** | 换个对话又踩一遍 Fluent 24.2 的老坑 | **57 张规范 MD+YAML 卡片（含 35 条 v242 SP0 踩坑）** + 用户/项目叠加层 + 踩坑免疫飞轮 |
| **网格划分路线** | 绑定单一划分方式，无许可就卡死 | **3 种正交方法**：`fluent-watertight-polyhexcore`、`gmsh-hxt-bl-poly`（离线开源）、`external-mesh-import` |
| **科研出图与质检** | 纯白图、色标截断、文字重叠难发现 | **PyVista + ParaView `pvpython --batch` 双后端**，7 类单图 + 9 套通用组图 + ROI/碰撞/共享色标确定性审计 |
| **多模型质量把关** | 同一个模型既当运动员又当裁判员 | **按风险分级的三角色轻量审查**（规划 / 执行 / 异质全新上下文终审，支持自由换模型） |
| **分发与适配** | 多模式分叉难安装、无 Fluent 就报错 | **单一统一核心包（`omp-fluent-mcp`）**；缺失外部软件诚实报 `unavailable`；许可只看 `PROBE_PASS`（无 `HashMismatch` 阻断） |

---

## 三分钟零许可快速体验

无需安装 Ansys Fluent 或许可证，即可完整验证底座并一键跑通 **6 个 Tier A 离线演示**：

```powershell
# 若在受限终端/沙盒中 `py -3.12` 无法识别，请直接改用 `python`
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[all,dev]"
.\.venv\Scripts\omp-fluent.exe doctor --json
.\.venv\Scripts\python.exe demo\run_tier_a.py
.\.venv\Scripts\python.exe scripts\verify_release_gates.py --suite A
```

> **电脑已装好 ParaView / FreeCAD / Gmsh，但 `doctor` 报 `unavailable`？** `doctor` 仅检测 `%APPDATA%\omp-fluent\config.toml` 与系统 `PATH`。未加入 `PATH` 的软件（注意 FreeCAD 安装目录 `bin\` 下通常已附带 `gmsh.exe`）请用以下命令登记：
> ```powershell
> .\.venv\Scripts\omp-fluent.exe config --ansys-root "<ANSYS v242>" --pvpython "<ParaView>\bin\pvpython.exe" --freecad-exe "<FreeCAD>\bin\freecadcmd.exe"
> ```
> 完整的自动扫描规则、**软件与官方包安全更新说明**见 **[第一步：安装、配置与更新指南](docs/getting-started/01-project-config.md)**。

> **非计算机专业 / 不懂命令行？** 直接打开 **[零基础保姆级三步安装指南](docs/getting-started/README.md)**——无需手敲命令，把里面的提示词复制发给 AI，授权后 AI 就能帮你自动装 Git/Python、配项目、连 OMP / WorkBuddy / 豆包、并实测三角色模型！

---

## 核心文档导航

| 文档入口 | 内容简介 |
| --- | --- |
| **[零基础三步安装与配置指南](docs/getting-started/README.md)** | 第一步装项目 → 第二步连 OMP / WorkBuddy / 豆包 → 第三步配三角色大模型 |
| **[26 条一键可复制实战 Prompt](docs/prompts/README.md)** | 含清晰 `【请填写】` 留空项，覆盖 FreeCAD 装机建模、网格、求解、GCI、科研出图与**向记忆库添加知识** |
| **[独立演示算例库（`demo/`）](demo/README.md)** | 6 个零许可 Tier A 离线演示 + 3 个 Tier B 核心 Fluent 实算验收案（与 `projects/` 隔离） |
| **[FreeCAD 流体域建模生态](docs/ai/freecad-geometry.md)** | 平面图纸 → 仅建流体域 → 自动标注核对 → AI+人工双签核哈希晋级 |
| **[轻量三角色多模型审查](docs/ai/multi-model-review.md)** | 按风险四档轻量路由与 OMP 调度层 / 平台机械门禁控制边界 |

<details>
<summary><b>架构契约、安全模型与开发协作（点击展开）</b></summary>

- [L0–L5 29 工具分层契约](docs/architecture/tool-surface-contract.md) · [工具依赖图](docs/architecture/tool-dependency-graph.json)
- [SQLite 台账与 Saga 补偿事务](docs/architecture/storage-and-saga.md)
- [安全威胁模型与边界](docs/architecture/threat-model.md)
- [渐进式工程记忆库（`memory/`）](memory/README.md)
- [Prompt 回归评测基准（`benchmarks/prompts/`）](benchmarks/prompts/README.md)
- [P8 双轨发布门禁验收报告](docs/rebuild/p8-acceptance-report.md)
- [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md) · [更新日志](CHANGELOG.md) · [学术引用](CITATION.cff)

</details>
