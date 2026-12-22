<div align="center">

# OMP Fluent

**把图纸、工况和想弄清的问题交给 AI。它负责准备模型、运行 Fluent、核对结果和出图。**

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/README.md#live) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[English](README.md) · [第一次使用](#offline) · [完整仿真](#live) · [按需求选提示词](docs/prompts/README.md) · [论文出图](#figures) · [公开算例](demo/README.md)

<img src="docs/assets/omp-fluent-demo.zh-CN.gif" width="100%" alt="双入口 T 形流道：从多面体网格切换到 H₂O 质量分数，再沿下游移动切面，观察组分如何混合。" />

<sub>同一份 21,447 单元稳态解。白线沿下游移动，云图插值仅用于显示，不代表瞬态演化。[静态图与数据说明](demo/README.md#mixing)</sub>

</div>

## 你想用仿真回答什么问题？

| 我手上有 | 可以直接问 AI | 应当拿到的结果 |
| --- | --- | --- |
| 图纸或装配体 | [挡板和小孔都保留了吗？](docs/prompts/README.md#geometry) | 流体实际通过的空间、尺寸对照图、进出口清单 |
| STEP 模型 | [改造后风机余压够吗？](docs/prompts/README.md#solve) | 网格质量、两端压差、剩余裕量和判断依据 |
| 两路进气的流量和成分 | [下游多远可以放取样探头？](docs/prompts/README.md#mixing) | 同色标截面图、均匀度、中心点与平均浓度的偏差 |
| 网格和加热条件 | [温升和输入热量对得上吗？](docs/prompts/README.md#thermal) | 手算参考值、仿真温升、热量收支和误差 |
| 现场测量记录 | [测点能代表整个烟道吗？](docs/prompts/README.md#survey) | 测点偏差分析方案、缺测项和补测建议 |
| 别人交付的结果文件 | [哪些结论能独立复算？](docs/prompts/README.md#offline) | 文件配对、可用的物理量、复算表和证据缺口 |
| 中断的计算 | [能从上次保存处继续吗？](docs/prompts/README.md#resume) | 作业状态、可恢复位置和追加计算预算 |
| 多组设计方案 | [差异来自网格还是工况？](#study) | 对照试验、可比范围和优先复算的方案 |

<a id="offline"></a>
## 第一次使用，复制这段话给 AI

使用能读写本机文件、执行本地任务并连接本地工具的 AI 助手。在助手里打开一个**只放本项目资料的文件夹**，把下面这段话发给它。已有仓库就打开仓库目录。安装依赖时可能需要联网。

```text
请帮我安装并接入 https://github.com/1liuyue/omp-fluent-mcp-skills 。
先检查当前目录和已有环境。复用兼容安装，不覆盖我的工作，只在独立环境里安装。
按项目的安装指南运行六个离线示例，告诉我哪些检查通过、哪项错误被正确拦截。
在我同意后，只为这个助手添加本项目的工具连接，只开放我选定的项目目录。
实际调用工具验证连接。如果需要我刷新客户端或批准访问，只告诉我这一步怎么做。
最后用日常语言列出现在能做的事和实算还缺什么。不要启动 Fluent 或修改许可。
```

六个示例用来验证读文件、检查网格、统计数据和审图等功能，无需 Fluent 许可。**已有计算结果可以直接[离线复核](docs/prompts/README.md#offline)**。新计算需要自备 Fluent 和可用许可。当前实机自动求解面向 Windows 上的 **Fluent 2024 R2（24.2.0 SP0）**，以已验证的稳态、压力基、单流体设置为限。

<a id="live"></a>
## 从一份模型到一份报告

例如，你想知道新弯管会不会让风机余压不足。把文件放到项目文件夹，替换下面的【内容】。不确定的写「未知」，也可以直接附上图纸或工况表，让 AI 找出缺项。

```text
请用 OMP Fluent 完成一次弯管压降仿真，判断风机余压是否足够。
模型是【流体域 STEP 文件】，端口和单位见【图纸】，介质、流量和温度见【工况表】。
以入口和出口的面积平均静压之差为准，允许压差【90 Pa】，最多用【2 小时、12 GB 内存】。

先读资料，核对单位、端口、流量和物性，估算速度和压差量级，检查本机是否支持。
用一张表列出你读到的数值、出处和假设。只问会改变结论的问题，给出推荐方案和理由。
说明如何划网格、怎样判断算稳了、需保存哪些数据和图。等我确认方案。

确认后请你归档原件和任务，建立独立计算记录，准备网格、求解和交付所需的授权。
每次只申请当前需要的权限，告诉我影响、预算和批准方式。核实授权生效后继续。
网格合格再求解，监控残差、进出流量差和连续几个批次的压差变化。
遇到异常保留现场，别放宽判据、覆盖原件或重复启动。

完成后重新读取保存的结果，按约定的两个端面复算压差。
先告诉我压差、剩余裕量和不确定性是否会改变判断，再给出端面数据表、可用的流场图、
停止原因、核验记录和报告链接。缺证据就说明还不能判断什么，不代我签字。
```

**你只需在关键节点做决定。** 90 Pa 和资源上限仅为示例。[详细版任务书](docs/prompts/README.md#solve)还给出了可替换的物性、网格和收敛要求。没有自己的模型也可让 AI [跑公开受热通道，从手算温升到论文图](docs/prompts/README.md#walkthrough)。

| AI 做到哪里 | 你需要做什么 |
| --- | --- |
| 核对输入、提出方案 | 确认单位、端口、工况、验收标准和预算。由图纸新建的几何需完成双签核。 |
| 准备执行 | 核对本次计算编号（Run）、申请的动作和资源。让 AI 准备好[独立终端的批准步骤](docs/getting-started/README.md#approval)，由你本人执行。聊天中的「同意」不能激活授权。 |
| 交付结果 | 看证据是否支持结论。计算结束、证据齐全和工程验收是三个不同的判断，最终物理签核由人完成。 |

授权后可以直接回复「请检查刚才那次授权是否生效，从上次停下的位置继续」。不要把密钥、审批令牌或连接口令发进聊天。

<a id="figures"></a>
## 已经算完了，想要论文图

![同色标比较粗、中、细网格和变负荷工况出口的水质量分数](docs/assets/outlet-comparison.png)

前三幅只变网格，第四幅改变入口速度。比较负荷影响请看第二和第四幅。四幅图用相同尺度平滑显示，均匀度和极值都从原始面值计算。[对照原始面值图](docs/assets/outlet-comparison-cell.pdf) · [这组图能支持哪些结论？](demo/README.md#study)

```text
用 journal-figure 处理【已有计算目录】，不重算。我要用图说明【研究问题】。
投稿要求见【期刊作者指南或附件，未知就用通用双栏预设】。先检查已有数据和计划内能生成的图。
温度、速度和浓度云图请平滑显示，同组统一平滑尺度、视角、比例、单位和色标。
用原始数据报告极值和均值。若平滑会掩盖局部峰值，请给我原始值对照，并在图注中说明。
按最终栏宽检查字体、刻度、图例和分图编号。给我可选中文字的 PDF、高清 PNG、图注和来源，
说明哪些要求还没验证。
```

准备投稿时，最好在计算前把期刊指南发给 AI，便于提前选好测面、保存数据和设置字体。可直接查看三份带可选文字的 PDF 样稿。

[单栏温度图](docs/assets/heated-channel.pdf) · [双栏截面定位和速度曲线](docs/assets/velocity-sections.pdf) · [四工况出口对比](docs/assets/outlet-comparison.pdf) · [完整出图提示词和支持范围](docs/prompts/README.md#figures) · [绘图规范](skills/journal-figure/references/publication.md)

<a id="study"></a>
## 再问一个问题

- [网格再细一些，结论会变吗？](docs/prompts/README.md#study) 让 AI 比较三套网格和迭代波动。加密比不足时只能说明敏感性。
- [预算有限，哪些工况最值得算？](docs/prompts/README.md#screening) 先预览筛选条件、计算点和总预算，再逐点授权。保留失败点和未完成点。
- 「请检查这次计算的最新实际步数、上次保存位置和剩余预算。」可以随时问进度，后台程序有响应并不代表迭代在推进。

## 深入了解

[安装与排障手册](docs/getting-started/README.md) · [建模](docs/ai/freecad-geometry.md) · [独立审查](docs/ai/multi-model-review.md) · [工程记忆](memory/README.md) · [工具接口](docs/architecture/tool-surface-contract.md) · [研究与存储](docs/architecture/storage-and-saga.md) · [安全边界](docs/architecture/threat-model.md) · [贡献](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [更新记录](CHANGELOG.md) · [引用](CITATION.cff)
