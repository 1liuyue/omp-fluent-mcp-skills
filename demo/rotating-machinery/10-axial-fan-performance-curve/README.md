# 10 · 轴流风机性能曲线

**当前状态为离线编译通过，Fluent 24.2 SP0 实机验证待完成。** 本例未归档流量、压升或力矩结果，不计入实机通过数。

本例参考 [PyFluent 官方轴流风机工作流](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/axial_fan_performance_curve_workflow.html)。[project.json](project.json) 声明三维稳态等温模型、旋转参考系和测量，[study.json](study.json) 在同一基线上定义 5 个独立冷启动工况。

| 扫描或测量 | 口径 |
| --- | --- |
| 转速 | 绕正 Y 轴，155.534 rad/s |
| 出口表压 | 25、50、125、150、200 Pa。基线的 0 Pa 仅用于初始化规格 |
| 横坐标 | 入口体积流量，单位 m³/s |
| 纵坐标 | 出口静压面积平均值减去入口总压面积平均值，单位 Pa |
| 第二幅图 | 转子叶片壁面关于同一轴和原点的带符号力矩，单位 N·m |

压升采用终解的实测值。即使入口总压设定为零，也必须读取它的实际面积平均值。力矩保留 Fluent 的符号，未据此推导轴功率或效率。

## 网格与验证边界

从 [Ansys 官方示例数据](https://github.com/ansys/example-data/blob/main/pyfluent/axial_fan_performance_curve/axial_fan.msh.h5) 取得原始 `axial_fan.msh.h5`。本仓库仅提供规格，网格由使用者登记。检查实际文件为 13,121,108 字节，SHA-256 为 `24d61debdd8501daf7546f7680e5bf95f2f1b1c18f01b1445df5b1ee56ff71d1`。

- HDF5 的 `meshes/1` 声明单位为 mm。原始网格含 334,764 个节点和 56,963 个单元，换算后包围盒跨度为 2.4 × 4.42 × 2.4 m。特征长度暂取横向计算域宽度 2.4 m。实机载入后按包围盒核对单位，仅在仍为原始尺度时应用 0.001 缩放，再核查保存的 Case。
- 先用 `omp-fluent mesh-check` 核查原生网格。导入前的两个流体连接面为 `zoneType=15`，需确认求解器将其识别为两区之间的 interior。原网格的 `rotating-fan-stationary-upwards` 是有两侧单元的壁面。当前绑定采用上游侧，若导入生成 shadow 或改变归属，须依据实机拓扑补齐绑定并重新冻结。禁止略过未声明面检查。
- 沿用官方案例的 SST 曲率修正、Kato–Launder 选项、生产项限制器、SIMPLEC 和 PRESTO!。项目要求最后阶段采用二阶迎风，本例对动量、k 和 ω 使用二阶，官方示范使用一阶。常物性空气、监控容差和单点资源上限为本例的工程假设，实际复核时要一并确认。
- 每个工况至多 2,500 次迭代。质量相对失衡容差 0.1%。连续性、三向速度、k 和 ω 残差，端口质量流量及 4 项测量都需达到冻结策略。各项相对稳定性容差为 0.1%，绝对容差分别为 10⁻⁶ m³/s、0.05 Pa、0.05 Pa 和 0.001 N·m。等温审计不请求温度、热流或焓报告。

## 准备与复核

在新的 Demo 工作目录中用 `omp-fluent init-project` 初始化基线项目。用 `omp-fluent register-input` 把原网格登记为 `geometry`，把研究说明登记为 `prompts`。将本例的 `project.json` 作为该基线的规格，并使 `project_slug` 与项目目录名一致。不要覆盖既有项目或改写 `inputs/`。

以下 PowerShell 示例假定 `$base` 是新建基线项目的绝对路径，且当前目录是仓库根目录。

```powershell
$plan = (Resolve-Path 'demo/rotating-machinery/10-axial-fan-performance-curve/study.json').Path
$study = omp-fluent regional-study prepare $base --plan $plan | ConvertFrom-Json
$study.runs | Select-Object name, values, run_dir
```

`prepare` 仅创建独立项目和 Run，冻结每个工况的规格。实机验证需要各 Run 完成独立的事务预览、带外授权、求解和终解重载。先确认一个工况的 SP0 单位、区域连接、轴向、报告类型和读回值，再扩展到全部工况。

```powershell
$runDirs = @($study.runs.run_dir)
omp-fluent regional-study evaluate $base --runs $runDirs
omp-fluent regional-study evaluate $base --runs $runDirs --csv
omp-fluent regional-study evaluate $base --runs $runDirs --svg
```

默认输出逐点 JSON。缺失、失败、未求解或无有效回执的工况会阻止整表和图件导出。后两条命令将 CSV 和可编辑 SVG 写到标准输出。仅在退出码为 0 时保存到研究结果目录。图件用于工程对比，正式交付还需单独进行图件质检和人工物理签核。

## 复用到其他旋转机械

在 `performance_curve` 中把转子区域及 4 个测量名映射到自己的 v3 规格。流量和总压必须对应同一个入口，出口静压必须对应扫描的压力出口，力矩必须来自该转子的壁面且与 MRF 轴向、原点一致。转速可固定在项目中，或通过 `group=mrf`、`field=omega_rad_s` 扫描。每个转速至少需要两个不同的出口表压，性能曲线计划内压力一律按 Pa 输入。每条线按测得的入口流量排序，点间连线不作拟合或外推。
