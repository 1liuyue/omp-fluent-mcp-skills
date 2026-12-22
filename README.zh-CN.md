<div align="center">

# OMP Fluent

**让 AI 规划 CFD 试验，用 Fluent 求解，再用保存的场数据核对结果。**

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/01-project-config.md) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[English](README.md) · [**安装与使用**](docs/getting-started/README.md) · [**可复制 Prompt**](docs/prompts/README.md) · [公开算例](demo/README.md) · [研究命令](docs/architecture/storage-and-saga.md)

<img src="docs/assets/omp-fluent-demo.zh-CN.gif" width="100%" alt="双入口 T 形流道：从多面体网格切换到 H₂O 质量分数，再沿下游移动切面，观察组分如何混合。" />

<sub>同一份 21,447 单元稳态解。白线表示取样位置变化，不是流动随时间演化。[静态图与数据说明](demo/README.md#mixing)</sub>

</div>

## 从你手头的资料开始

| 我现在有…… | 第一步 | 需要 Fluent 许可吗？ |
| --- | --- | --- |
| 一台普通电脑 | [跑 6 个离线演示](#offline) | 不需要，也不需要模型账号 |
| 已有 Case/Data 或 Run 目录 | [检查文件配对、场覆盖和守恒证据](docs/prompts/README.md#offline) | 不需要 |
| 图纸、STEP 或网格 | [确认流体域、单位和进出口](docs/prompts/README.md#geometry) | 检查不需要；Fluent 划分、转多面体和求解需要 |
| 装有 Fluent 的工作站 | [先跑公开基准，再做自己的算例](#live) | 需要 |
| 已完成的监控算例 | [做三网格、变工况或模型对照](#study) | 预览、复核不需要；新求解需要 |

可以单独用命令行，也可以把 29 个 MCP 工具接给 AI。**AI 提出计划和写入申请，你在独立终端批准指定 Run。** 程序可以核验证据，不能代替工程师签发物理结论。

<a id="offline"></a>
## 先跑通离线示例

不熟悉命令行？直接复制[安装 Prompt](docs/getting-started/01-project-config.md#install)。手动安装推荐 Python 3.12，与 CI 一致。已下载仓库就从根目录开始，跳过前两行；已有兼容的 `.venv` 不要覆盖。

**Windows · PowerShell**

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\omp-fluent.exe doctor --json
.\.venv\Scripts\python.exe demo/run_tier_a.py
```

<details>
<summary>Linux / macOS 离线命令</summary>

```bash
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/omp-fluent doctor --json
.venv/bin/python demo/run_tier_a.py
```

</details>

看到 **`status: ok`、`case_count: 6`**，打开 `demo/.runs/tier-a/tier_a_summary.json`。其中有故意输入负体积等反例，正确拦截就是预期结果。未装 Fluent 时 `doctor` 显示 `DEGRADED` 不妨碍离线体验。这里没有启动求解器。

## 让 AI 第一次调用工具

按[客户端接入指南](docs/getting-started/02-omp-agent.md)添加 `omp-fluent`，刷新工具列表。只需支持本地 stdio MCP 的客户端，不要求先配三个模型。复制这段验证连接：

```text
只读测试 omp-fluent，不启动 Fluent，不修改文件。
调用 env_probe()、api_discover(path="simulation_spec")，再用
memory_query(mode="l1", stage="L2", query="y+") 查近壁要求。
列出实际返回的证据、缺少的可选组件，以及我现在能离线完成哪些任务。
如果工具没连上，请明确说明，不要根据文档猜测结果。
```

<a id="live"></a>
## 第一次实算：先验证工作站

当前实机目标是 **Ansys Fluent 2024 R2（24.2.0 SP0）**。以下只安装 Python 连接和绘图包、检查依赖，不安装 Fluent 本体，也不签出许可。

```powershell
.\.venv\Scripts\python.exe -m pip install ".[fluent,figures]"
.\.venv\Scripts\python.exe demo/run_tier_b.py --dry-run
```

1. [确认安装目录、真实 Build ID、Profile 与许可](docs/getting-started/01-project-config.md#live)。三维 STEP 还需 FreeCADCmd，Gmsh 路线另装 `meshing`。
2. [按 B01/B02 示例](demo/README.md#live)准备独立 Run。先审查并在终端逐项批准，再启动。不要把 `--dry-run` 或旧结果复核当作新实算。
3. 核对 `solve/qualification.json` 和 `solve/final/reload-receipt.json`。检查最终设置、停止原因、残差、守恒与工程量窗口。`completed` 只代表事务完成，`EVIDENCE-COMPLETE` 也不等于 `Physical PASS`。

换成自己的项目时，先给 AI 明确的停止点：

```text
只做方案：输入【STEP 或网格绝对路径】，目标【物理量、单位、加权方式和容差】。
请检查单位、边界角色和主机实测能力，列出缺失的物性、工况与假设。
给出稳态 v2 规格草案、网格路线、资源上限和收敛条件。
先等我确认；不新建 Run、不申请授权、不启动 Fluent。
```

<a id="study"></a>
## 从一个算例到一组可比较的试验

**项目**保存登记过的输入和设置，**Run** 冻结一次执行，**研究**用控制 Run 管理多个独立授权的设计点。修改工况要派生新 Run，不覆盖历史终解。

| 想回答的问题 | 从哪里开始 | 结果怎么看 |
| --- | --- | --- |
| 网格够细吗？ | [三网格与热启动计划](demo/m4_study.json) → `study preview` | 用实测加密比和迭代波动；不满足 GCI 条件时只报敏感性 |
| 哪些设计点值得复算？ | [Sobol 筛选计划](demo/m5_sampling.json) → `study report` | 保留被拒和未完成的点；观测非支配集不是全局最优 |
| 出口离混合区太近吗？ | `study diagnose` → `plan-experiments` → `compare-sections` | 延长域后比较相同空间位置，而非两个不同的出口 |
| 客户端退出后还在算吗？ | [独立 Worker](docs/getting-started/README.md#worker) → `solve_monitor` | 看最新实测步号；心跳不代表迭代推进 |
| 长任务达标了吗？ | `study endurance` | 有效计算时长、资源和物理收敛分别判定 |

[看真实四工况对比图](demo/README.md#study) · [复制研究 Prompt](docs/prompts/README.md#study) · [从新建项目到恢复中断](docs/getting-started/README.md#run)

## 参考资料

[FreeCAD 建模](docs/ai/freecad-geometry.md) · [独立审查](docs/ai/multi-model-review.md) · [工程记忆](memory/README.md) · [MCP 契约](docs/architecture/tool-surface-contract.md) · [存储与事务](docs/architecture/storage-and-saga.md) · [安全边界](docs/architecture/threat-model.md) · [贡献](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [更新记录](CHANGELOG.md) · [引用](CITATION.cff)
