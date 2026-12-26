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

## SP0 接口预检和初始化回读

```powershell
$run = "$project/runs/vof-initial"
omp-fluent regional-preflight $run
```

PyFluent 0.45.1 的 v242 模块可定位 45 项中的 42 项。用 `api_discover` 可以检查命令参数名。本机生成模块能找到 `setup.models.multiphase.models`、相域材料、次相回流体积分数、盒选区、`calculate_patch` 和等值面。下列三个来自新版示例的路径缺失，预检返回 `blocked` 和退出码 2。

- `setup.models.multiphase.vof_parameters.vof_formulation`
- `setup.models.multiphase.vof_parameters.vof_cutoff`
- `setup.models.multiphase.advanced_formulation.implicit_body_force`

只读适配器 `inspect_vof_setup` 按相域名逐区核对材料、次相回流值与初始选区。体积分数为常数时按 `option=value` 检查，实际枚举待 SP0 核实。节点存在不保证当前数值可读，也无法独立证明主次相顺序。当前 `submit`、`retry` 和直接写事务均阻止执行。禁止把显式 VOF 滤波截断值当作隐式模型截断值。

### 三个缺失设置的只读核对

`regional-preflight` 中的 `native_readback` 列出三项固定映射，原始 `schema.gaps` 保留。对服务自有、已加载的会话，`inspect_native_controls` 先确认多相模型为 `vof`，再按固定名称调用 [PyFluent RPVars](https://fluent.docs.pyansys.com/version/stable/api/hidden/ansys_fluent_core_rpvars.html) 单参数读取，并复查模型。没有创建会话、修改设置或发送交互式 TUI 回答的入口。

| 缺失的 Settings 字段 | 原生读取 | 判定依据 |
| --- | --- | --- |
| `vof_formulation` | `mp/scheme-type` | 24.2 安装目录 `src/mphase/sg_mphase.h` 给出隐式 `0`、显式 `1`。空值 `-1` 和布尔值无效。 |
| `implicit_body_force` | `implicit-bf?` | 仅接受布尔值。24.2 的 `src/pbns/sg_press.h` 的压力修正函数有布尔参数 `implicit_bf_p`，仍需当前模型的实机对照。 |
| `vof_cutoff` | `vof/implicit-low-limit` | 仅在隐式已确认时比较，最多返回 `candidate_match`。同时记录其他同值变量，不作为替代值。 |

[Fluent 2024 R2 多相模型手册](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_multiphase_setup.html) 给出隐式截断值范围 `[0, 1e-6]`，同时说明该输入项仅在显式形式下可指定。因此本例将 `1e-6` 作为期望值核对。不能由默认值相同推断 SP0 支持隐式截断值写入，也不能调用显式滤波菜单代替。后续需在启用 VOF 的同版本独立会话中核对原生设置和保存的 Case，特别是截断值的有效来源。缺少独立证据时继续标为候选。

24.2 的 `sg_mphase.h` 分别定义了 `VOF_LOW_LIMIT` 与用于相方程的 `VOF_LOW_CUTOFF`，头文件没有证明它们与保存变量一一对应。v242 生成的 `tui.define.models.multiphase` 下有 `model`、`volume_fraction_parameters`、`body_force_formulation` 三个命令。这里的 `volume_fraction_parameters` 是整条交互命令，生成接口没有给出可按字段读取的子菜单。当前只记录这些入口，不调用、不猜测提示顺序。

已有保存文件时，`$case` 指向 `.cas.h5`，可选的 `$data` 指向同目录、同文件名前缀的 `.dat.h5`。使用安装了 PyFluent 的环境执行。

```powershell
omp-fluent vof-native-check $run --case $case
omp-fluent vof-native-check $run --case $case --data $data
```

该命令校验冻结 Run、原始网格哈希和本机 Profile 绑定。它只从 Case 的 `settings/Rampant Variables` 解析数据，以 `case-config` 内的 `sg-mphase?` 判断模型。顶层同名布尔值可能与活动模型不同。提供 Data 时按相域 ID 读取 `SV_VOF` 分片，检查值域和两相之和，主次相顺序仍需独立证据。退出码 2 表示阻断，0 仅表示所检查的离线项目一致。完成比较的报告始终保留 `qualified=false`、`writable=false` 和未核实项。

[Ansys 公开的搅拌罐文件](https://github.com/ansys/example-data/tree/f23145746df5a2711d5144bdcecf2bdca01bcdf4/pyfluent/examples/Steady-Vortex-VOF) 中，`vortex_init.cas.h5` 为 23.1 Build 164，三项读数分别为 `0`、`true`、`1e-6`。隐式候选值与 `vof/explicit-low-limit` 相同，另一个 `mp/implicit-vof-low-limit` 为 0。两相的材料名字段都指向 `air`，与本例冻结配置不符。配对 Data 覆盖 334,344 个单元，两相之和的最大绝对偏差为 0，其中 2,012 个单元处于混合状态。严格初始化检查还检测到网格边界范围不符。该文件只用于诊断回归。本机 24.2 Build 10192 单相弯管 Case 同样保存截断值 `1e-6`，模型检查将三项均标记为 `inactive`。

### 实机只读核对相序与截断值

先在受信任的外部 Case/Data 上完成离线检查。确认 SP0 的负载与许可可用后，在有本机 Profile 的仓库根目录执行下列命令。使用当前分支安装的 CLI。

```powershell
omp-fluent vof-native-check $run --case $case --data $data --reopen
```

**省略 `--reopen` 时只做离线检查。** 此命令不接受 `--iterations`。此模式只启动单核隔离会话，在临时目录中读入经哈希复核的副本，采集活动设置与内置汇总报告，比较前后计数和读数，最后关闭自有会话。全程不修改原文件，不进行设置、初始化、Patch 或迭代。报告区分输入 Case 的导出版本和实际运行版本。返回 `blocked` 时可检查 `live_observed`、`mismatches` 与 `failed_stage`，区分已成功读取的不一致项和读取失败。仅 `PROBE_PASS` 表示功能签出成功。

- **主次相**。按 [Fluent 相域索引说明](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_udf/flu_udf_GenPurposeLoopingMacros.html)，主相索引为 0。域 ID 和文件排列顺序不能替代索引。本模式要求恰有两个相，确认未启用全相求解时，核对唯一的 `vf-<相名>` [体积分数方程](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_multiphase_solution.html) 与压力出口唯一启用体积分数指定方式的相。两项都应指向同一个次相。缺少活动标记、相名或方程时保留 `undetermined`，证据相反时返回 `conflict`。有了相序证据再按名称关联 CFF 组。还要逐区比对实际材料、常数密度、动力黏度和次相回流体积分数。单凭相名吻合无法通过。
- **隐式截断值**。比较 `vof/implicit-low-limit`、其他相似变量、服务器实际返回的 `vof-parameters/vof-cutoff` 及原生汇总中的独立标签。无有效独立读数且存在同值变量时返回 `ambiguous_defaults`。独立读数与候选一致时返回 `value_corroborated`，仅支持当前工况。单一默认值无法证明参数映射，始终保留 `mapping_confirmed=false`。若报告未提供对应项，不从最小正体积分数反推限值。
- **物性及初始场**。提供 Data 时逐分片检查 `SV_DENSITY` 和 `SV_MU_LAM`，按两相各自的冻结常物性比对。缺字段、分片不完整或非有限值均不能通过。上述 23.1 官方文件的两相密度均为 1000 kg/m³，动力黏度均为 0.001 Pa·s。水相最小正体积分数约为 `4.71e-7`，有一个单元的正值低于规格中的 `1e-6`。这只描述该文件保存的场值。

上述检查仅产生外部文件诊断。正式求解仍要求原网格、材料与初始化回读均符合冻结规格，并通过独立的 SP0 资格验证。

#### 24.2 SP0 Build 10192 的实机记录

用上述 23.1 公开文件做过一次完整的 SP0 重载读回。功能签出为 `PROBE_PASS`，读回前后迭代数和物理时间均为 0。服务已退出。Windows 暂未释放工作目录，清理状态为 `incomplete`。实测结果如下。

| 证据 | 读数及结论 |
| --- | --- |
| 体积分数方程、回流 | `vf-water`，未启用全相求解。只有 `water` 启用回流体积分数。两项支持主相 `air` 对应 `phase-2`，次相 `water` 对应 `phase-3`，与本例冻结顺序相反。 |
| 回流组成 | 顶部压力出口的次相水回流体积分数为 0，因此气相回流体积分数为 1。按相名计算的回流组成符合预期，不能据此接受相序或材料。 |
| 材料 | Settings 的逐区材料读数缺失。按 Case 区域 ID、名称、相域 ID 关联 `Thread Variables` 后，`mrf` 和 `tank` 共四条流体记录均引用 `air`。实机读到该材料的常数密度 1000 kg/m³、动力黏度 0.001 Pa·s，符合保存场，违反冻结物性。 |
| 原生控制 | `mp/scheme-type=0`、`implicit-bf?=true`。显式和隐式限值均为 `1e-6`，两个 `mp/` 隐式限值均为 0。服务器多相组只返回 `models` 和 `number-of-phases`，汇总未列截断值，故保留 `ambiguous_defaults`。 |

此结果用于验证接口。不能据此交换冻结的主次相、放宽物性校验或声称已验证截断值写入。复用公开 Case 时先检查文件本身，示例网页的设定意图和已有文件可能不同。

### 初始化核对

后续取得初始化后、迭代前保存的同名 Case/Data 和独立的相域映射证据，再运行下列离线核对。`$case` 指向 `.cas.h5`，`$primaryGroup` 和 `$secondaryGroup` 必须分别是已确认的主相和次相 CFF 组名，不能按编号猜测。

```powershell
omp-fluent vof-preview $run --initial-case $case --phase-groups $primaryGroup $secondaryGroup
```

工具校验配对信息、网格范围、分区体积、选区单元数和连接面数，在加载后的网格顺序中重建目标场，读取两个 `SV_VOF` 标量场的全部分片。逐单元绝对误差和两相和偏差上限为 `1e-7`，体积相对偏差上限为 `1e-6`。缺相、漏片、非有限值或错误配对一律阻断。该诊断仅核实给定文件，映射来自调用方，不能签发实机资格。合成 CFF 覆盖了正常回读、分片缺失、相序颠倒和字段损坏。仍需取得与原网格匹配的 SP0 初始化文件。

## 计算假设与签收条件

- 沿用示例的重力、240 r/min 旋转参考系和上轴绝对转速，使用隐式 VOF、体积分数截断值 `1e-6`、隐式体积力和曲率修正。转速以 SI 值 `25.13274122871834 rad/s` 冻结。
- 常物性、SST、SIMPLE、顶面表压 0 Pa、回流为空气、迭代上限 2,000 和监控阈值均为本例的工程假设。官方示例的演示步数及多相稳定化开关不能据此视为已复现。
- 仅有一个压力开口，净流量可以为零。检查各区域、内部连接及罐顶的质量不平衡绝对值，限值为 `1e-5 kg/s`。另检查水体积相对初始化回读值的漂移，限值为 0.5%。液面高度采用 0.1 mm 绝对稳定容差和 0.1% 相对容差。缺失或非有限读数均不能通过。
- SP0 还需核实相域和材料绑定、回流相分数、`mrf-tank` 的加载后拓扑、`vf-air` 残差名、初始单元场和相体积独立回读，以及重载后的 `water-vof` 等值面报告。当前真实事务返回 `vof_phase_binding_unverified`，不切换到单相求解，不登记实机资格。
