# 公开示例：先看输出，再决定是否实算

[首页](../README.zh-CN.md) · [安装](../docs/getting-started/README.md#install) · [任务 Prompt](../docs/prompts/README.md) · [研究预览](#preview) · [实机 B01/B02](#live)

**只想看效果或让助手代办**，可以直接看[温度和截面样图](tier-b/03-figures-suite/README.md)、[四工况对照](#study)，或复制[离线体验](../README.zh-CN.md#offline)和[首次实算](../docs/prompts/README.md#walkthrough)提示词。后面的命令供助手和手动操作时参考。

以下从仓库根目录运行。每个新 PowerShell 终端先执行：

```powershell
$py = '.\.venv\Scripts\python.exe'
$cli = '.\.venv\Scripts\omp-fluent.exe'
```

`demo/.runs/` 是本地演示输出，不在 Git 仓库内。下面的图片供阅读，**不是可用来替代原始 Case/Data 的验证输入**。不要将私有项目放进演示目录。

## Tier A · 无需 Fluent

```powershell
& $py demo/run_tier_a.py
Get-Content -Raw -Encoding UTF8 demo/.runs/tier-a/tier_a_summary.json
```

`status: ok`、`case_count: 6` 表示演示执行完成。检查明细中的正例和反例；并非六次真实求解。

| 案例 | 看什么 |
| --- | --- |
| A01 · STEP | 单位、非 ASCII 风险与不覆盖源文件的清洗副本 |
| A02 · 网格 | 负体积被阻断；未知单位保留 `bbox_raw` |
| A03 · 场统计 | 先采样、保留向量分量、单列 NaN / Inf |
| A04 · y⁺ 与 GCI | 壁面分段与不满足要求时的 `sensitivity_only` |
| A05 · 记忆 | 按阶段召回，候选经验先进入隔离区 |
| A06 · 图件 | 空白、标注碰撞、共享色标的质量检查 |

<a id="preview"></a>
## 不启动求解器，先预览一次真实设计矩阵

下面的 `demo.m2_runs` **会写演示输入、两个隔离 Run 和待审批提案**，不会激活授权或启动 Fluent。只看设计矩阵，无需批准提案。复制输出中 `01-laminar-channel-exact` 那行的 **Run 路径**，不要带末尾的挑战码。

```powershell
& $py -m demo.m2_runs
$exampleRun = Read-Host '二维示例的 Run 路径，不含挑战码'
$project = Split-Path -Parent (Split-Path -Parent $exampleRun)
& $cli study preview $project --plan demo/m5_sampling.json
```

查看 `sampling_audit`、`points` 和 `reserved_core_seconds`。这个[固定网格示例](m5_sampling.json)用 4 个 Sobol 样本，入口速度上限约束为 0.085 m/s。超限样本在求解前排除，不补抽；输出压差上限 2.4 Pa 则必须等实算后才能检查。预览不会给出最优速度。

```text
请在仓库根目录用 .venv 执行 demo.m2_runs，只生成演示文件和待批提案，不批准、不提交。
从输出提取二维项目根，用 demo/m5_sampling.json 执行 study preview。
给出样本序号、速度、筛除理由、点数和预留核秒。解释哪些判据仍需实算。到此停止。
```

<a id="live"></a>
## Tier B · 在 Fluent 工作站上做资格验证

先完成[依赖、Profile 与许可核对](../docs/getting-started/README.md#live)。脚本名中的 Tier B 指基准集，不等于命令一定会启动 Fluent。

| 操作 | 真实行为 |
| --- | --- |
| `& $py demo/run_tier_b.py --dry-run` | 读取场景和依赖，检查 `missing_required`，不启动 |
| `& $py demo/run_tier_b.py` | 仅报告依赖是否就绪；`plan_ready` 不是实算 |
| `& $py demo/run_tier_b.py --verify-existing` | 从固定的 `demo/.runs/tier-b/` 复核历史摘要与文件；全新仓库没有这些产物，不会自动查找新 Run |
| `& $py demo/run_tier_b.py --prepare` | 在新的 `demo/.runs/m1-…/` 准备 B01、B02，分别提案，等待人工审批 |
| `& $py demo/run_tier_b.py --live $run` | **启动 Fluent**，只执行指定的已批准 Run，保存并重载核验 |

### 第一次建议只批准 B01

```powershell
& $py demo/run_tier_b.py --dry-run
& $py demo/run_tier_b.py --prepare
```

1. 找到 `runs` 中 `01-laminar-channel-exact` 对应的 `run_dir` 和 `command`。核对本次任务、快照及 `solve`、`qualify` 权限。不要把另一项的挑战码贴过来。
2. **操作者本人**在独立 PowerShell 中切回仓库根目录。命令开头的 `omp-fluent` 若不在 PATH，换成 `.\.venv\Scripts\omp-fluent.exe`；把 `<your-name>` 换成本人标识，保留 `--require-tty`，按提示确认。不要把审批命令交给 AI 代执行。
3. 回到原终端，输入刚才批准的绝对路径：

```powershell
$run = Read-Host '已批准的 B01 run_dir'
& $py demo/run_tier_b.py --live $run
& $cli inspect-artifacts $run --verify-hashes
Get-Content -Raw -Encoding UTF8 (Join-Path $run 'solve/qualification.json')
```

4. 查看 `metrics`、`limits`、`verdict`，再看 `solve/final/reload-receipt.json`。B02 需要独立审批，不能复用 B01 的授权。要同时验收两项，可**改用** `& $py scripts/verify_release_gates.py --suite B --mode live --run-dir $b01 --run-dir $b02`，其中两个变量是新批准、尚未求解的路径；不要在已运行的目录上重复提交。

| 案例 | 审查重点 |
| --- | --- |
| [B01 平行板](tier-b/01-laminar-channel-exact/README.md) | 对照充分发展层流解析解检查最大速度、压梯和质量守恒。端面总压差不能直接当作充分发展段压梯。 |
| [B02 混合流道](tier-b/02-mixing-elbow-species/README.md) | 依据实际材料顺序读取组分，核对入口注入、出口携带和有符号质量通量。 |
| [B03 图件](tier-b/03-figures-suite/README.md) | 依赖已有解，检查截面、色标、图件与摘要；不是 `--prepare` 创建的第三个求解 Run。 |

```text
先检查 B01 的准备条件，只运行 --dry-run。条件满足并经我确认后运行 --prepare，
告诉我两个 Run 的路径、各自判据和权限，停在人工审批前。不要把历史复核当实算。
我独立批准 B01 后，核对实际生效的授权，只执行这一项。报告 metrics、limits、verdict、
终解重载和关闭状态。B02 留在待审批状态，不签发 Physical PASS。
```

<a id="mixing"></a>
## 首页动图：同一稳态场，沿下游取截面

![T 形流道中心面和下游截面的水质量分数，统一使用 0 到 1 的色标](../docs/assets/mixing-section.png)

**Steady T-junction · H₂O mass fraction, 0–1.** The cursor marks a spatial section of one saved solution, not elapsed time. The static image shows the center plane. In the animation the square shows a transverse section. Interpolation is for display only.

首页使用独立公开回归 `trial-run-7b0d78fb6bb8`，并非 B02 默认网格。三维单流体、等温非反应混合，主入口 0.4 m/s、支入口 1.2 m/s，SST k-ω，湍流 Schmidt 数 0.7。Gmsh 生成后在 Fluent 转多面体，最终 21,447 个单元。第 58 步停止，终解重载。每帧来自同一组已核对摘要的 `final.cas.h5` 和 `final.dat.h5`。

左侧中心面和右侧横截面都将相邻单元的 H₂O 质量分数平均到共享节点，再在切面内线性插值并对流体区标量做高斯平滑（σ = 1.4 mm），使用固定的 0–1 色标。白线从 x = 260 mm 移至 580 mm。平滑仅用于显示，不改变网格分辨率；极值、守恒和均匀度仍以原始数据为准，不能从 GIF 取色反算。[按同一取样思路编写任务书](../docs/prompts/README.md#mixing)。

<a id="study"></a>
## 读一张研究图：哪些点可以比较？

![同一空间朝向、0 至 1 共享色标下的粗、中、细网格和变负荷工况出口 H₂O 质量分数](../docs/assets/outlet-comparison.png)

[平滑显示 PDF](../docs/assets/outlet-comparison.pdf) · [原始面值 PDF](../docs/assets/outlet-comparison-cell.pdf) · 180 mm，8 pt，PNG 为 600 dpi。u、v 分别沿求解坐标的 y、z 正方向，原点在出口中心，单位为 mm。

四幅图都先按顶角加权将出口面值插到共享节点，再在各面内线性插值，最后对标量做高斯平滑（σ ≈ 1.56 mm）。**看整体分布用平滑图，找极值要查原始数据。** 例如（b）的原始最小值为 0，平滑显示的最低值约为 0.176。均匀度、极值和网格敏感性分析均使用原始结果。

**Outlet H₂O mass fraction · common scale.** The first three panels change mesh resolution. The fourth changes inlet speeds on the medium grid. It is not a fourth refinement level.

图来自另一项公开研究 `mix`，不是上面 GIF 的四个时刻。[研究计划](m4_study.json)中 `coarse`、`medium`、`fine` 只改变网格，`load` 在中网格热启动并提高入口速度。**问网格影响就比较前三幅，问负荷影响就比较 (b) 与 (d)**。这次网格的实际相邻加密比约为 1.20 和 1.25，均低于计划的 1.30，只能报告敏感性，不能据此宣称网格无关。

制作同类图需带监控的 v2 基准和匹配的端口、物种及网格配方。研究的控制 Run 另行取得 `deliver` 后，执行 `study report <控制Run> --plot`。详见[研究路线](../docs/getting-started/README.md#study)与[研究 Prompt](../docs/prompts/README.md#study)。
