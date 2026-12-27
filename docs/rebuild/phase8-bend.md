# 斜置矩形弯道三档网格与有符号速度测点

## 结论和适用范围

2026-12-28，合成开发样本完成三档结构化六面体网格导出、独立几何复读与 Fluent 24.2 SP0 四核原生检查。[机器回执](phase8-bend-receipt.json)保留单元分区、导出网格、冻结快照和原生回执摘要。未运行流动求解。压降、局部速度、壁面 y⁺、稳态和瞬态统计均无新实测结果，`flow_gci=null`，`grid_independence` 和 `physical_verdict` 保持 `UNKNOWN`。本样本不计入陌生输入或实验验收。

|档位|径向 × 跨宽|上游 / 弯段 / 下游|单元数|最小正交质量|最大等角偏斜度|几何体积相对误差|
|---|---|---|---:|---:|---:|---:|
|[粗](../../benchmarks/regression/oblique-hex/coarse.json)|8 × 16|16 / 24 / 16|7,168|0.999794|0.013889|0.013577%|
|[中](../../benchmarks/regression/oblique-hex/medium.json)|12 × 24|24 / 36 / 24|24,192|0.999908|0.009259|0.006035%|
|[细](../../benchmarks/regression/oblique-hex/fine.json)|18 × 36|36 / 54 / 36|81,648|0.999959|0.006173|0.002682%|

预先选定的合成样本门槛为相邻 h 比 1.49 至 1.51、最小正交质量至少 0.95、最大偏斜度不高于 0.10。分别在回执回归中检查。平台通用 `internal-steady-rans` 门槛仍为 0.1 和 0.9。四核检查逐档独占默认工作站槽。原生总量按输出精度与回读结果核对，所有区域四个分区的数量之和均与网格一致。

## 几何与体积

弯段入口中心 O 为 (13, −21, 37) mm，起始切向 t、外径方向 n 和正跨向 b 分别为 (1, 2, 2)/3、(2, 1, −2)/3 和 (−2, 2, −1)/3。曲率中心为 O − Rn，R = 120 mm。截面为 24 mm × 48 mm，前后直段长 96 和 72 mm，转角 θ = π/3。入口外法向为 −t，出口为 0.5t − √3 n/2。两端面积各为 0.001152 m²。

从文件重新读取节点和面，逐面查验四角、绕序、相邻单元、边界与内面唯一性，再检查单元的八角 Jacobian 和面积向量闭合。逐截面复查投影、增长率和壁面首层。两方向共用一个增长率，`first_height_m` 表示两对壁面中较大的首层间距。实际间距分别存入 `radial_height_m` 和 `span_height_m`。首层和增长率只验证网格几何，不能据此认定低雷诺数近壁解析达标。

连续体积为 A(L₁ + L₂ + Rθ)，弯段用 M 根弦离散后的体积为 A[L₁ + L₂ + RM sin(θ/M)]。离散公式与回读数值相对误差须不超过 1e−10。特征尺寸 h = (V/N)^(1/3)，V 取回读离散体积。相邻 h 比 1.49996228、1.49998324，几何体积表观阶 1.99999075，细网格几何体积 GCI 0.00335269%。另行只读终审核对 125,627 个节点，坐标最大分量差 5.56e−16 m。终审范围不含本机账本和原生转录，主流程另行核对冻结快照、输入哈希与本机 Profile。

## 再现

在仓库根目录、已安装平台的 PowerShell 中，用新的输出目录逐档运行。每次检查前确认工作站空闲，确认空间和许可可用。保留原始输入及回执，前档有异常时先排查。

~~~powershell
$root = 'build/bend-replay'
if (Test-Path -LiteralPath $root) { throw 'New output directory required' }
$runs = @()
$native = @()
foreach ($level in 'coarse','medium','fine') {
    $name = "oblique-$level"
    $project = "$root/$name"
    python scripts/prepare_internal_flow.py "benchmarks/regression/oblique-hex/$level.json" $project
    if ($LASTEXITCODE) { throw 'Prepare failed' }
    $runs += "$project/runs/$name"
    $receipt = "$root/$level-native.json"
    omp-fluent mesh-check "$project/inputs/geometry/passage.msh" --cores 4 --inventory > $receipt
    if ($LASTEXITCODE) { throw 'Native mesh check failed' }
    $quality = (Get-Content -LiteralPath $receipt -Raw | ConvertFrom-Json).metrics
    if ($null -eq $quality.max_skewness -or $quality.min_orthogonal_quality -lt 0.95 -or $quality.max_skewness -gt 0.10) { throw 'Quality out of bounds' }
    $native += $receipt
}
python scripts/assess_internal_flow.py @runs --bend --grid-receipts @native
if ($LASTEXITCODE) { throw 'Triplet verification failed' }
python scripts/plot_bend_grid.py @runs --grid-receipts @native --output "$root/submission"
~~~

## 局部速度和实验隔离

`scripts/assess_velocity_probes.py --bend` 要求锁定测点定义文件及其 SHA-256、原始收敛 Run 和带区域清单的原生回执。文件含冻结的 `snapshot_sha256`、同一 `frame`、正间隙 `clearance_m` 及按测站摘要索引的 `stations`。各站给出 `role`、`angle_deg`、`tangent_offset_m` 与 `points`。输入站的测点列表必须为空。评价点给出 `radial_fraction`、带符号 `span_half_widths` 和 `component`。分量分别为 `axial`、`radial`、`span`。局部切向为 t cos θ − n sin θ。仅在唯一单元内部取分片常值投影，拒绝错位、贴面和站位重复，不自动镜像或补点。输出单位固定为 m/s。三分量投影已做合成场回归，尚无弯道流场实机取样。

[公开协议](../../benchmarks/holdouts/humphrey-0512-protocol.json)中的 F-0512 为 40 mm 方截面、90° 弯道的单独工况。资料的两种格式不增加样本数。上游测站作输入时，同站其他分量也须从评分中剔除。拟合等值线上的点不可当成独立重复试验，缺测标记须先遮罩。实验脉动分量、SST 湍动能与 URANS 时间序列的 RMS 分开定义。配对、容差及不确定度仍未补齐，未解封评分值。

## F-0512 资料复查

保管人复核 [LBL-9650 技术报告](https://escholarship.org/content/qt4f08340h/qt4f08340h.pdf?t=p21n5y#page=4)第 4–6 页及 [Humphrey、Whitelaw 与 Yee（1981）](https://doi.org/10.1017/S0022112081001419)第 445–446 页，装置、工况、七个测站与测量方法相符。两个出处对应同一实验。文献补查不改动已锁定的登记和协议，也不纳入任何测点观测值。

- Re 的长度和速度定义有同构型的[层流研究](https://doi.org/10.1017/S0022112077001311)第 509、511 页旁证。水力直径和截面平均速度仍需与湍流工况的物性共同核实。
- [归档说明](https://www.nasa.gov/wp-content/uploads/2025/11/humphrey-0512.zip)第 5 节将周边扰动器定位在 12∶1 收缩段末端。形状、尺寸和公差仍未知。
- 1981 年论文第 461 页零流向梯度是截断域的计算条件，不能据此确认实验出口压力、液位或参考面。[Melling 与 Whitelaw（1976）](https://doi.org/10.1017/S0022112076002450)第 290–291 页描述直管装置，不能补充本弯道的出口条件。
- 1981 年论文第 446 页表 1 的通道误差与原归档第 10 节分开记录。仍缺逐点置信水平、适用范围、空间协方差和数字化误差。不得把误差上限直接作为每个测点的统计标准差。
- [Taylor 等（1982）](https://electronicsandbooks.com/edt/manual/Magazine/J/Journal%20of%20Fluids%20Engineering/J.Fluids.Engineering.1982.Vol.104.N3.pdf#page=84)第 350–351 页说明更换了上下游直段，入口为发展流。同一弯段尺寸与 Re 不足以转用其温度、压力或误差资料。

## 求解后复查

[三档弯道终解检查](../../src/omp_platform/post/bend_flow.py)复用冻结快照、已完成的带外授权作业、已提交事务、终解重载、端口积分和终止窗历史。仅支持原网格 Run 原位求解后的检查。下列位置参数以粗、中、细次序提供。省略 `--steady-solutions` 时只做网格预检。需要带符号局部速度时，按档追加三组 `--bend-survey FILE SHA256`。

~~~text
python scripts/assess_internal_flow.py R1 R2 R3 --bend --grid-receipts N1 N2 N3 --steady-solutions R1 R2 R3
~~~

- 重新核验 CFF 六面体、截面几何和壁面归属。壁面面数须与冻结网格、原生清点、y⁺ 的完整及有限样本数一致。y⁺ 中位数和 95 分位数上限为 1，质量不平衡上限取规格限值和 0.1% 的较严者。迭代未收敛、回流、流动警告、请求核数不同都阻断压降 GCI。
- 在单一指定速度入口、单一压力出口、不可压缩稳态条件下，总流出量受连续性约束。保留流出量及迭代波动用于诊断，独立评估入口到出口的质量加权静压差。每对网格的迭代极差之和不得超过档间差的四分之一。以细网格值为分母计算中细档相对变化。表观阶 1–2，渐近比 0.95–1.05，中细档变化和两级 GCI 均不超过 2% 时才给出压降单项机械通过。查看 `pressure_grid_independence` 和 `quantities`，单一压降不能证明全流场收敛。
- 测站方案逐档锁定各自的快照，除快照摘要外必须一致，含输入与评分分区、局部方向和留隙。保留有符号速度、单元索引及边界距离。局部速度只有终场，缺少逐点迭代误差证据。仅报告终值和中细档差值，细档为零时相对差保持空值，逐点 GCI 为空。不提供测站文件时 `local_velocity` 为空。

本轮[合成网格回执](phase8-bend-receipt.json)完整回放一致。三个原 Run 均无终解，流动检查按预期返回退出码 2 和 `completed_internal_flow_worker_required`。本地拦截记录为 `build/p8/controls/bend-blocked.json`，SHA-256 为 `20ae608008ba47070c78a2ff84500520075e18f05fcb728d20779cb196fd101d`。仅合成数列覆盖压降正例。弯道流场、局部速度、独立实验精度均未取得新的实机资格。

同一版在 C 管网中档重放原稳态解，660 次迭代收敛、质量不平衡 0.0000104%、壁面 y⁺ 的 95 分位数 0.436，保留 `flow_warnings`。Suite A 五项通过，788 项单测中 787 项通过，唯一跳过的重复演示另行复跑通过。Suite A 回执 SHA-256 为 `7f7dec36ad0a8b01646c40607b7c78806c9e14a8f8f003e90c2db94ff9a7b6d0`。

## 图件

[独立出图脚本](../../scripts/plot_bend_grid.py)直接回读三份冻结模型及其原生检查结果。先在临时目录放置两张图，逐图核验 PDF 和打印尺寸，清单校验通过后才整体移入新的输出目录。三档标注按组合选择位置，检查文字框相交、数据线穿越和图例遮盖。相同偏斜度的回归样本也须正常出图。

本机可复绘终稿位于 `build/p8/oblique-hex-v1/submission`。19 份文件打包为 `build/p8/phase8-bend-figures.zip`，SHA-256 为 `a18e2e13047c5d133fcad358557d223623c41990ada0c8c811046152f7379c72`。两页校样为 `build/p8/phase8-bend-proofs.pdf`。本次终稿取代首轮复审包中的图件，原始网格和各档数值未变。两图均为 85 mm 单栏，Arial 8 pt 嵌入，PDF 文字可选，PNG 为 600 dpi，另附 SVG、CSV、灰度样张及哈希清单。点间连线只引导读图，未平滑。初稿中档标注触及线段，已增加相交检查并重排。最终 PDF 渲染、彩色和灰度样张均已目视复核。平台 `figure_audit` 查验两张 PNG 及清单，哈希不一致为零。

1. `geometry-volume.pdf` 展示各档网格与连续体积的绝对相对偏差。误差取 |V/V连续 − 1| × 100%。
2. `mesh-skew.pdf` 展示 Fluent 读回的最大等角偏斜度。每个点均取对应网格的最大值，未作面积或体积平均。
