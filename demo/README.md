# Demo 演示中心：先看真实效果，再一键体验

[查看稳态收敛回放](convergence-replay.md)，了解为什么残差已达标的仿真还需要观察温度或浓度。另见[异常诊断和自动召回验证](convergence-diagnostics.md)及[复现提示词](prompts/README.md#diagnostics)。

[中文首页](../README.zh-CN.md) · [安装指南](../docs/getting-started/README.md) · [使用指南](../docs/usage/README.md) · [通用 Prompt 库](../docs/prompts/README.md) · [记忆库](../memory/README.md) · [Skills 技能](../docs/skills/README.md)

这里集中展示 OMP Fluent 的**真实离线与实机演示结果**，以及**所有与 Demo 相关的专属提示词**（与[通用 Prompt 库](../docs/prompts/README.md)严格分离）。

> **想直接让 AI 带你跑通这些演示？** 请进入 [**Demo 专属提示词库 →**](prompts/README.md)（全程自然语言驱动，无需手敲代码）。

---

## 五个演示模块一览

| 演示模块 | 需要 Fluent 许可？ | 你能看到什么 | 对应入口 |
| --- | --- | --- | --- |
| **1. Tier A · 离线 6 案** | 不需要（零许可） | STEP 清洗、负体积拦截、内存安全读场、y⁺/GCI、记忆召回、图件质检 | [复制离线体验 Prompt →](prompts/README.md#tier-a) |
| **2. 零求解设计矩阵预览** | 不需要（零许可） | 基于真实 Sobol 采样与输入约束提前排除超限工况、估算核秒预算 | [复制矩阵预览 Prompt →](prompts/README.md#preview) |
| **3. Tier B · 实机基准（B01/B02 + 受热通道）** | 需要 Fluent 24.2 SP0 | 平行板层流解析解验收（B01）、三维混合组分验收（B02）、公开受热通道端到端演练 | [复制实机演练 Prompt →](prompts/README.md#walkthrough) |
| **4. 论文级科研出图样稿（B03 + 四工况研究）** | 仅看图/离线重绘无需许可 | 双栏三维速度截面定位、单栏受热通道温度场、四工况出口组分共享色标对比 | [查看样图集 →](tier-b/03-figures-suite/README.md) |
| **5. 烟囱流场与示踪剂记忆对照** | 不需要 | [两组工况在 L0–L5 收到的工程建议](memory-recall.md) | [复制回放 Prompt →](prompts/README.md#memory-recall) |

---

<a id="mixing"></a>
## 首页 GIF 动图解析：同一稳态场，沿下游动态扫描截面

<img src="../docs/assets/omp-fluent-demo.zh-CN.gif" width="100%" alt="双入口 T 形流道稳态解：多面体网格切换到 H₂O 质量分数云图，白线沿下游移动展示横截面混合过程" />

![T 形流道中心面和下游截面的水质量分数，统一使用 0 到 1 的色标](../docs/assets/mixing-section.png)

- **数据来源**：来自真实 Fluent 24.2 SP0 独立公开回归终解（`trial-run-7b0d78fb6bb8`），三维单流体等温非反应混合，主入口 `0.4 m/s`、支入口 `1.2 m/s`，`SST k-ω`，$Sc_t = 0.7$；Gmsh 生成后在 Fluent 转为 **21,447 单元**多面体网格，第 58 步停止并完成终解重载。
- **读图说明**：白线从 $x = 260\ \mathrm{mm}$ 移至 $580\ \mathrm{mm}$，展示的是**同一份稳态终解沿空间位置的变化**，而非瞬态时间演化。云图采用共享节点插值 + 高斯平滑（$\sigma = 1.4\ \mathrm{mm}$）与固定 `0–1` 色标；平滑仅用于展示，所有极值、守恒与均匀度均基于原始面值计算。
- 想把同类思路用到自己的工业管道混合项目？请参考[通用 Prompt 库 · 双入口非反应混合](../docs/prompts/README.md#mixing)。

---

<a id="study"></a>
## 四工况研究图样张：网格敏感性与变负荷对照

![同一空间朝向、0 至 1 共享色标下的粗、中、细网格和变负荷工况出口 H₂O 质量分数](../docs/assets/outlet-comparison.png)

[查看平滑矢量 PDF](../docs/assets/outlet-comparison.pdf) · [对照原始面值 PDF](../docs/assets/outlet-comparison-cell.pdf) · 180 mm 双栏，8 pt 嵌入字体，600 dpi PNG。

- **如何读这组图**：来自公开研究计划 [m4_study.json](m4_study.json)——前三幅（`coarse`、`medium`、`fine`）只改变网格分辨率，第四幅（`load`）在中网格上改变入口速度。**看网格影响比较前三幅，看负荷影响比较 (b) 与 (d)**。
- **诚实保真**：平滑图便于观察整体分布，但查极值必须看原始数据（例如图 (b) 原始最小值为 `0`，平滑显示最低约 `0.176`）；且本例相邻网格加密比约 `1.20` 与 `1.25`（低于 1.30），平台如实报告敏感性而非宣称“网格无关”。

---

## Tier A 离线 6 案速览（零许可）

运行 `demo/run_tier_a.py` 可在不安装 Fluent 的电脑上验证全部核心门禁（汇总写入本地隔离目录 `demo/.runs/tier-a/tier_a_summary.json`）：

| 案例 | 验证能力与预期现象 |
| --- | --- |
| **A01 · STEP 审计** | 检出单位与非 ASCII 命名风险，输出不覆盖源文件的清洗副本 |
| **A02 · 网格门禁** | 主动拦截负体积网格反例；未知单位保留原始包围盒 `bbox_raw` |
| **A03 · 场统计** | 内存安全采样、保留三维向量分量、单列 `NaN / Inf` 数量 |
| **A04 · y⁺ 与 GCI** | 壁面 5 区间占比统计，加密比不足时诚实输出 `sensitivity_only` |
| **A05 · 记忆召回** | 按仿真阶段召回规范卡，新蒸馏经验先进入隔离区 `candidates/` |
| **A06 · 图件质检** | 自动排查空白面板、标注碰撞与共享色标一致性 |

---

<a id="preview"></a>
<a id="live"></a>
## Tier B 实机基准与论文样图子目录

- [**B01 · 2D 平行板层流解析解验收**](tier-b/01-laminar-channel-exact/README.md)：对照充分发展层流解析解校验最大速度、压梯与质量守恒。
- [**B02 · 3D 混合弯管双组分稳态湍流**](tier-b/02-mixing-elbow-species/README.md)：验证组分输运、压力出口回流组分与离线多组分场读取。
- [**B03 · 科研出图样稿集（温度场 + 三维速度截面）**](tier-b/03-figures-suite/README.md)：查看单栏 85 mm 与双栏 180 mm 矢量 PDF / 600 dpi PNG 实测成品。
- [**全部 Demo 专属提示词库**](prompts/README.md)：直接复制 Prompt 让 AI 代跑上述所有 Demo。

---

<details>
<summary>手动排障参考：仅当开发者需要手动执行 Demo 脚本时核对</summary>

在仓库根目录的 PowerShell 中先设置解释器变量（本地输出均隔离在 `demo/.runs/`，不提交到 Git）：

```powershell
$py = '.\.venv\Scripts\python.exe'
$cli = '.\.venv\Scripts\omp-fluent.exe'

# 1. Tier A 离线 6 案
& $py demo/run_tier_a.py

# 2. 零求解预览真实 Sobol 设计矩阵（demo/m5_sampling.json）
& $py -m demo.m2_runs
$exampleRun = Read-Host '二维示例的 Run 路径，不含挑战码'
$project = Split-Path -Parent (Split-Path -Parent $exampleRun)
& $cli study preview $project --plan demo/m5_sampling.json

# 3. Tier B 实机干跑与提案（真正启动 Fluent 需先由操作者本人带外批准对应 Run）
& $py demo/run_tier_b.py --dry-run
& $py demo/run_tier_b.py --prepare
# 人工在独立终端完成 omp-fluent grant approve 后：
$run = Read-Host '已批准的 B01 run_dir'
& $py demo/run_tier_b.py --live $run
```

</details>
