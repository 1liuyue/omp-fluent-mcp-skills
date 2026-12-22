<div align="center">

# OMP Fluent

**让 AI 规划 CFD 试验，用 Fluent 求解，再用保存的场数据核对结果。**

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/README.md#live) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[English](README.md) · [**安装与使用**](docs/getting-started/README.md) · [**九份仿真任务书**](docs/prompts/README.md) · [公开算例](demo/README.md) · [研究命令](docs/architecture/storage-and-saga.md)

<img src="docs/assets/omp-fluent-demo.zh-CN.gif" width="100%" alt="双入口 T 形流道：从多面体网格切换到 H₂O 质量分数，再沿下游移动切面，观察组分如何混合。" />

<sub>同一份 21,447 单元稳态解。白线沿下游移动，云图插值仅用于显示，不代表瞬态演化。[静态图与数据说明](demo/README.md#mixing)</sub>

</div>

## 从你手头的资料开始

| 我现在有…… | 第一步 | 需要 Fluent 许可吗？ |
| --- | --- | --- |
| 一台普通电脑 | [跑 6 个离线演示](#offline) | 不需要，也不需要模型账号 |
| 已有 Case/Data 或 Run 目录 | [检查文件配对、场覆盖和守恒证据](docs/prompts/README.md#offline) | 不需要 |
| 图纸或装配体 | [提取并核对流体域](docs/prompts/README.md#geometry) | 不需要 |
| STEP 或网格 | [压降](docs/prompts/README.md#solve) · [混合](docs/prompts/README.md#mixing) · [温升](docs/prompts/README.md#thermal) | 规划不需要，Fluent 划分、转换和求解需要 |
| 装有 Fluent 的工作站 | [先跑公开基准，再做自己的算例](#live) | 需要 |
| 已完成的监控算例 | [做三网格、变工况或模型对照](#study) | 预览、复核不需要；新求解需要 |

可以单独用命令行，也可以把 29 个 MCP 工具接给 AI。**AI 提出计划和写入申请，你在独立终端批准指定 Run。** 程序可以核验证据，不能代替工程师签发物理结论。

<a id="offline"></a>
## 先跑通离线示例

不熟悉命令行？直接复制[安装 Prompt](docs/getting-started/README.md#install)。手动安装推荐 Python 3.12，与 CI 一致。已下载仓库就从根目录开始，跳过前两行；已有兼容的 `.venv` 不要覆盖。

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

## 让 AI 接手自己的算例

按[接入与验收](docs/getting-started/README.md#connect)配置本地 stdio MCP，让助手实际读取 v2 规格和工程记忆。接着选一份[完整仿真任务书](docs/prompts/README.md)，把文件路径、工况、测量位置和判据一起交给它。第一次回复应区分已知输入、需确认的假设和缺项，先不启动 Fluent。

例如：[风机余压够不够](docs/prompts/README.md#solve) · [在哪里取样能代表平均浓度](docs/prompts/README.md#mixing) · [烟道测点偏差](docs/prompts/README.md#survey) · [已有解如何续算](docs/prompts/README.md#resume)

<a id="live"></a>
## 第一次实算：先验证工作站

当前实机目标是 **Ansys Fluent 2024 R2（24.2.0 SP0）**。以下只安装 Python 连接和绘图包、检查依赖，不安装 Fluent 本体，也不签出许可。

```powershell
.\.venv\Scripts\python.exe -m pip install ".[fluent,figures]"
.\.venv\Scripts\python.exe demo/run_tier_b.py --dry-run
```

1. [确认安装目录、真实 Build ID、Profile 与许可](docs/getting-started/README.md#live)。三维 STEP 还需 FreeCADCmd，Gmsh 路线另装 `meshing`。
2. [按 B01/B02 示例](demo/README.md#live)准备独立 Run。先审查并在终端逐项批准，再启动。不要把 `--dry-run` 或旧结果复核当作新实算。
3. 核对 `solve/qualification.json` 和 `solve/final/reload-receipt.json`。检查最终设置、停止原因、残差、守恒与工程量窗口。`completed` 只代表事务完成，`EVIDENCE-COMPLETE` 也不等于 `Physical PASS`。

[自己的项目：登记源文件 → 冻结规格 → 审批 → 提交 Worker](docs/getting-started/README.md#run) · [验收与故障处置](docs/getting-started/README.md#results)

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

[看真实四工况对比图](demo/README.md#study) · [三网格验证](docs/prompts/README.md#study) · [多负荷筛选](docs/prompts/README.md#screening)

## 参考资料

[FreeCAD 建模](docs/ai/freecad-geometry.md) · [独立审查](docs/ai/multi-model-review.md) · [工程记忆](memory/README.md) · [MCP 契约](docs/architecture/tool-surface-contract.md) · [存储与事务](docs/architecture/storage-and-saga.md) · [安全边界](docs/architecture/threat-model.md) · [贡献](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [更新记录](CHANGELOG.md) · [引用](CITATION.cff)
