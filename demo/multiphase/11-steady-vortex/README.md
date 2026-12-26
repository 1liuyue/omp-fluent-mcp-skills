# 11 · 搅拌罐自由液面

**Wave 4B 已完成离线初始场核对。** 目前可核对网格、相体积、Patch 操作和测量计划。Fluent 24.2 SP0 求解、最终涡面、收敛与实机资格均待验证。

[PyFluent 官方示例](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/steady_vortex.html) · [原始网格](https://github.com/ansys/example-data/blob/main/pyfluent/examples/Steady-Vortex-VOF/vortex-mixingtank.msh.h5) · [冻结规格模板](project.json)

## 如何复核

从上方原始网格链接取得 Git LFS 实体文件。文件大小为 40,264,027 字节，SHA-256 为 `33a8aeac6ac2a897bc95b3a45fc2e5f0bf9a291d147eded97f7d66508046ab18`。以下 PowerShell 示例从仓库根目录执行，使用已安装当前分支的 Python 环境。将 `$mesh` 指向下载的文件。每次使用新的工作目录，避免覆盖已有项目。

```powershell
$mesh = (Resolve-Path -LiteralPath ./vortex-mixingtank.msh.h5).Path
$demo = "demo/multiphase/11-steady-vortex"
$root = Join-Path "demo/.runs" ([guid]::NewGuid().ToString("N"))
$project = Join-Path $root "steady-vortex"
omp-fluent init-project $root steady-vortex --prompt-file "$demo/README.md"
if ($LASTEXITCODE) { throw "Project initialization failed" }
omp-fluent register-input $project --file $mesh --category geometry
if ($LASTEXITCODE) { throw "Mesh registration failed" }
$spec = Get-Content -Raw -Encoding utf8 "$demo/project.json" | ConvertFrom-Json
$spec | Add-Member -NotePropertyName project_slug -NotePropertyValue "steady-vortex"
$spec | ConvertTo-Json -Depth 64 | Set-Content -Encoding utf8 "$project/project.json"
omp-fluent init-run --project-dir $project --run-id vof-initial --decision "Check initial filling offline"
if ($LASTEXITCODE) { throw "Run initialization failed" }
omp-fluent vof-preview "$project/runs/vof-initial"
```

`vof-preview` 校验 SQLite 锚定的规格、输入清单、网格哈希和单位，检查每个边界及内部连接的相邻区域，再从 CFF 多面体有向面环积分体积和形心。命令无需 Grant，不启动 Fluent。只有 `scope=offline_initial_field_preview` 的几何预览可返回 `status=ok`，实机状态单列为 `live_status=unavailable`。

## 网格与初始场

官方页面写罐径 0.29 m。原网格以 m 标注，X、Y 跨度约 0.19 m，Z 跨度约 0.29 m。本例保留网格原尺寸和官方初始液位 0.19 m。规格的特征长度取横向跨度。没有按页面的直径数字缩放网格。

初始化采用水为主相、空气为次相。先显式设置所有流体区域的背景水体积分数为 0，再把形心落入闭区间盒内的单元设为 1。盒顶位于 z = 0.19 m。离线逐单元回放编译的两条命令，并与独立的几何选区比较。

| 区域 | 单元数 | 选中单元数 | 初始水量 / L | 初始空气体积 / L |
| --- | ---: | ---: | ---: | ---: |
| `mrf` | 150,920 | 150,920 | 0.633141 | 0 |
| `tank` | 183,424 | 121,828 | 4.740044 | 2.805463 |
| 全域 | 334,344 | 272,748 | 5.373185 | 2.805463 |

此次回放对比了全部 334,344 个单元，水体积分数最大绝对差为 0。相邻单元形心的连线上有 3,901 个 `water@0.5` 交点，线性插值的 z 范围约 0.18767–0.19252 m。这些数值描述初始场离散化。求解后需要单独在 Fluent 的等值面上测量高度最小值、面积平均值和最大值。

## 计算假设与签收条件

- 沿用示例的重力、240 r/min 旋转参考系和上轴绝对转速，使用隐式 VOF、体积分数截断值 `1e-6`、隐式体积力和曲率修正。转速以 SI 值 `25.13274122871834 rad/s` 冻结。
- 常物性、SST、SIMPLE、顶面表压 0 Pa、回流为空气、迭代上限 2,000 和监控阈值均为本例的工程假设。官方示例的演示步数及多相稳定化开关不能据此视为已复现。
- 仅有一个压力开口，净流量可以为零。检查各区域、内部连接及罐顶的质量不平衡绝对值，限值为 `1e-5 kg/s`。另检查水体积相对初始化回读值的漂移，限值为 0.5%。液面高度采用 0.1 mm 绝对稳定容差和 0.1% 相对容差。缺失或非有限读数均不能通过。
- SP0 还需核实相域和材料绑定、回流相分数、`mrf-tank` 的加载后拓扑、`vf-air` 残差名、初始单元场和相体积独立回读，以及重载后的 `water-vof` 等值面报告。当前真实事务返回 `vof_phase_binding_unverified`，不切换到单相求解，不登记实机资格。
