# 11 · 搅拌罐自由液面

**Fluent 24.2 SP0 双核零步初始化已通过逐单元核验。** 从原始网格建立水和空气两相，执行 Patch，保存并重载 Case/Data，退出后再从磁盘复算。零步基线、改进后的 SST 准备和首批诊断分别记录。完整求解、最终涡面和实机资格仍待验证。见 [SP0 回读记录](initial_readback.json)。

[PyFluent 官方示例](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/steady_vortex.html) · [原始网格](https://github.com/ansys/example-data/blob/main/pyfluent/examples/Steady-Vortex-VOF/vortex-mixingtank.msh.h5) · [冻结规格模板](project.json)

### 首批 10 步实测结果

**试算已在第 10 步停止。** 两笔诊断事务都已提交并从文件复核。第 10 步出现明显数值失稳，不可用作物理结果或续算起点。参见 [两阶段回读与哈希](batch_readback.json) 和 [七项逐步残差](residuals.csv)。

| 监测量 | 改进初场 | 第 10 步 |
| --- | ---: | ---: |
| 水体积 / L | 5.373185 | 5.697188 |
| 空气体积 / L | 2.805463 | 2.481460 |
| 水相 0.5 等值面面积 / m² | 0.028500 | 0.052953 |
| 面元最低高度 / m | 0.186479 | 0.160333 |
| 面积加权平均高度 / m | 0.192801 | 0.199150 |
| 面元最高高度 / m | 0.195161 | 0.232419 |
| 罐顶混合相净流入 / (kg/s) | 0 | 0.186187 |
| 罐顶水相净流入 / (kg/s) | 0 | −0.023268 |
| 罐顶空气净流入 / (kg/s) | 0 | 0.209456 |
| 内部面向转子区净流入 / (kg/s) | −0.000244 | 79.818245 |

- **监测核验。** 准备事务 `tx-ab365459` 和试算事务 `tx-1d1c78df` 均使用 2 个计算节点。保存重载后各项等值面读数复现。按面法向换算，原生报告与 CFF 三组 `SV_FLUX` 的最大绝对差小于 1e-15 kg/s。罐顶流入 0.568378 kg/s，流出 0.382191 kg/s。内部面的水相流量仅计入区域收支。
- **验收失败。** 水量相对漂移 +6.03%，超过 0.5% 限值。罐顶净流量和两个区域的不平衡均超过 1e-5 kg/s。出现 8 次回流警告。连续性残差从第 6 步的 0.95533 升至 5.8826，第 10 步七项均超过 1e-3。
- **定位线索。** 零步时全域 `SV_P` 为 0，重力已启用，内部面已有可测的净流量。第 10 步速度分量合成峰值约 8,270 m/s，超过 1,000 m/s 的 475 格全在罐区，含 129 格纯空气和 346 格混合单元。此时 SST 黏度比仍未触顶。后续应从零步状态单独验证静水平衡初场及旋转区启动方式，现有证据尚不能判定唯一原因。

## 原始网格实机结果

事务 `tx-9dfcc8a6` 已提交。Fluent 24.2 Build 10192 将原网格的 4 个分区合并到 2 个计算节点。加载、配置、Patch、保存、重载和终检均为 0 次迭代、0 s。事务证据为 `EVIDENCE-COMPLETE`，`qualified=false`，最终解完整性为 `UNKNOWN`。

| 检查 | SP0 实测 |
| --- | --- |
| 相序及回流 | 唯一活动体积分数方程为 `vf-air`。未启用全相求解。仅空气在 `tank_top` 启用回流体积分数，值为 1。主相为水，次相为空气。 |
| 材料绑定 | `mrf`、`tank` 各自的相线程与具名相域均为 `water → water-liquid`、`air → air`。Settings 逐区材料名为空，保留 `live_zone_materials_confirmed=false`。 |
| 密度和动力黏度 | 水为 998.2 kg/m³、0.001003 Pa·s，空气为 1.225 kg/m³、0.000017894 Pa·s。材料设置与全部分片的 `SV_DENSITY`、`SV_MU_LAM` 一致。 |
| 初始填充 | 两相的 `SV_VOF` 均逐格核对原始盒选，334,344 个单元最大绝对误差为 0，两相之和最大偏差为 0。水 272,748 格，空气 61,596 格。分区体积见下表。 |
| 模型控制 | `mp/scheme-type=0`，`implicit-bf?=true`。隐式及显式候选截断值均为 `1e-6`。缺少独立读值，保留 `ambiguous_defaults`。 |

**湍流黏度限幅需单独跟踪。** 保存的混合相字段 `SV_K`、`SV_O` 均全域为 1。按 `SV_MU_T / SV_MU_LAM` 复算，259,687 个单元在限值 `1e5` 处，全部位于水相，空气相为 0 格。该计数与写盘前日志一致。重载后 Fluent 又报告 245,358 格限幅，未另存重载后的场。两次计数代表不同阶段，不能据此判断迭代趋势。材料分子动力黏度核验独立于湍流黏度。

原始网格和本机生成的 Case/Data 不随示例分发，可用记录中的 SHA-256 核对本次文件。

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

初始化采用水为主相、空气为次相。按 [Fluent 24.2 用户指南 §26.2.12.1](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_multiphase_setup.html) 对次相执行 Patch。盒外的空气体积分数为 1，形心落入闭区间盒内的单元为 0。盒顶位于 z = 0.19 m。离线逐单元回放背景和盒内两条参考指令，按互补关系计算水相，与独立几何选区比较。实机初始化走独立的原生场函数 Patch，预览会同时给出参考指令以及实际执行的 `field_patch`。

| 区域 | 单元数 | 选中单元数 | 初始水量 / L | 初始空气体积 / L |
| --- | ---: | ---: | ---: | ---: |
| `mrf` | 150,920 | 150,920 | 0.633141 | 0 |
| `tank` | 183,424 | 121,828 | 4.740044 | 2.805463 |
| 全域 | 334,344 | 272,748 | 5.373185 | 2.805463 |

此次回放对比了全部 334,344 个单元，水体积分数最大绝对差为 0。相邻单元形心的连线上有 3,901 个 `water@0.5` 交点，线性插值的 z 范围约 0.18767–0.19252 m。这些数值描述初始场离散化。求解后需要单独在 Fluent 的等值面上测量高度最小值、面积平均值和最大值。

### SP0 原生 Patch 的离散判别

单独使用六面体寄存器和坐标范围寄存器时，SP0 在本次运行中均报 `0 cells marked`。同时给出流体区和寄存器时，全域被填成水。改用 Fluent 原生自定义场函数时，名称和公式都须按字符串传入，数值须采用普通小数。使用 `1e-30` 时，本机 Case 保存的语法树把它拆成了 `1 - 30`。

直接用 0.19 m 计算原生坐标函数时，水相单元比独立几何积分多 1 格。对当前固定网格，编译器在每个实际切分网格的盒面上求相邻的内外形心投影，取两者中点用于数值判别。每次预览和提交都要从原网格重算，逐面比较和整体比较均须零差异。此处相邻高度为 0.18999897242625788 m 和 0.19000008560497886 m，执行判别位置为 0.18999952901561837 m。原始规格、期望场及最终逐格验收仍使用 0.19 m。

原网格有 1,012,921 个节点槽，其中 976,591 个被网格面引用。保存时 SP0 清零了 36,330 个未使用槽。初始化核验比较所有有效坐标排序后的 SHA-256、槽数、拓扑与分区体积。原始网格文件哈希另行严格核对。

## SP0 接口预检和初始化回读

```powershell
$run = "$project/runs/vof-initial"
omp-fluent regional-preflight $run
```

PyFluent 0.45.1 的 v242 模块可定位 45 项中的 42 项。用 `api_discover` 可以检查命令参数名。本机生成模块能找到 `setup.models.multiphase.models`、相域材料、次相回流体积分数、盒选区、`calculate_patch` 和等值面。下列三个来自新版示例的路径缺失，预检返回 `blocked` 和退出码 2。

- `setup.models.multiphase.vof_parameters.vof_formulation`
- `setup.models.multiphase.vof_parameters.vof_cutoff`
- `setup.models.multiphase.advanced_formulation.implicit_body_force`

预检用 SQLite 事务、冻结规格和三个文件的实时哈希核实已提交的初场。`vof_initialization` 单列会话核数、相序、材料依据、截断值状态、比较格数和误差。存在有效零步记录时报告 `vof_solver_unqualified`。文件损坏或尚未提交时显示 `vof_phase_binding_unverified`，不沿用过期读数。两种状态都不能启动完整求解。

只读适配器 `inspect_vof_setup` 按相域名逐区核对材料、次相回流值与初始选区。SP0 已核实回流体积分数为常数时使用 `option=value`。节点存在不保证当前数值可读，也无法独立证明主次相顺序。常规 `solve_spec`、`submit` 和 `retry` 保持阻断。禁止把显式 VOF 滤波截断值当作隐式模型截断值。

### 从原始网格执行零步初始化

1. 先执行 `omp-fluent mesh-check <原始网格> --dimension 3 --cores 1`。本例网格的 SP0 单核原生检查得到最小单元体积 4.135848×10⁻¹² m³、最小正交质量 0.201903、最大长宽比 29.35。网格检查与初始场验收分别记录。
2. 在 `frame` 层为本 Run 提议 `solve`、`qualify`。人工带外激活后用 `connect(run_dir=..., cores=2)` 建立自有空会话。进入 `solve` 层，仅向 `cfd_transaction` 提交 `patch={"initialize_vof": true}`，先用 `dry_run=true` 预览。确认操作只有 `load_mesh`、`regional_setup`、`initialize`、`verify_vof_initial`，再用同一会话的 `preview_sha256` 和独立的 `idempotency_key` 提交。
3. 在 SP0 上，`change_phases_names` 的实测输入顺序为次相、主相。先通过唯一活动回流相与唯一 `vf-*` 方程确认相序，再逐相配置材料。回读隐式形式、体积力、候选截断值、两相常物性、回流和各区域材料。标准初始化后按次相执行原生场函数 Patch，保存并重载 `setup/physics/<tx_id>/initial.cas.h5` 和同名 Data。
4. 用 `case_inspect(run_dir=..., verify_hashes=true)` 复核 `setup_snapshot`。成功时阶段为 `vof_initialization_only`。相域按具名域 ID 关联保存字段。逐格分数和闭合误差上限为 1e-7，两相全域与逐区体积相对误差上限为 1e-6。保存和重载前后，迭代数和流动时间必须均为零。核验结束后断开自有会话。若事务回滚，保留失败证据，禁止把中间文件认作已验收产物。

### 双核零步准备与首批试算

仅在核实上述零步 Case/Data 后，在同一个 Run 分别提交 `prepare_vof` 和 `probe_vof_batch`。每个阶段各用新的自有双核空会话，仍需带外 `solve` 与 `qualify`。预览后将同一补丁、`preview_sha256` 与独立幂等键交给 `cfd_transaction`。退出会话后用 `case_inspect(verify_hashes=true)` 检查 `setup_snapshot.diagnostics`。批次从准备事务的文件副本起算，禁用用户自选重启文件、额外迭代和参数覆盖。这两项诊断均保留 `qualified=false`。

1. **隐式截断值。** [Fluent 24.2 §26.2.2.3](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_multiphase_setup.html) 说明该输入项仅在显式模型中可指定，也给出隐式默认值及上下限。本机 SP0 Build 10192 的隐式模型动态菜单实测开放了 `define.models.multiphase.volume_fraction_parameters.volume_fraction_cutoff`。只在零步副本上依次检查基准、减半、恢复、重读原副本。专用 `results.report.multiphase_summary(verbosity_option="detailed")`、`vof/implicit-low-limit` 和各态保存的 Case 一致读到 `1e-6 → 5e-7 → 1e-6 → 1e-6`。显式值一直为 `1e-6`，另外两个 `mp/` 对照项均为 0。此证据验证本机该路径的参数映射，不能外推到其他版本，也未直接测量求解器内部截断算法。
2. **SST 初值。** 由水平特征长度、转速及出口回流设置估计启动尺度。取 `U = |Ω| L / 2`、`k = 1.5 (I U)²`、`ω = k max(ρ/μ) / R`，其中 `R` 为规格中的回流黏度比。所得 `k = 0.02137756 m²/s²`、`ω = 2127.526 s⁻¹` 仅为数值初值。标准初始化后重新调用原 Case 中已存在的次相场函数。保存及重载均对 334,344 格检查 `SV_K`、`SV_O`、`SV_MU_T`、`SV_MU_LAM`。黏度比范围 0.688–10，触顶 0 格。原限幅上限 `1e5` 保持不变。
3. **液面及分相监测。** 在 `water-vof = 0.5` 上计算面元最低高度、面积平均高度、面元最高高度和面积。各相各区分别由原生体积加权平均乘区域体积计算库存，再由 CFF 单元体积与相分数积分核对。出口与内部连接面分别建立混合相、水相和空气相的质量流量报告，按原生报告流入相邻区域为正的方向对账。内部面在相邻区域取相反符号。稳态迭代没有可用于累计通量的物理时间增量。

[Fluent 稳态 VOF 适用条件](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_vof_ss_td.html) 对由初始液位决定最终液面的工况有明确限制。此处沿用冻结的稳态设置做接口与数值诊断。短批结果不用于推断真实涡面、物理时间历程或收敛解。

### 三个缺失设置的只读核对

`regional-preflight` 中的 `native_readback` 列出三项固定映射，原始 `schema.gaps` 保留。对服务自有、已加载的会话，`inspect_native_controls` 先确认多相模型为 `vof`，再按固定名称调用 [PyFluent RPVars](https://fluent.docs.pyansys.com/version/stable/api/hidden/ansys_fluent_core_rpvars.html) 单参数读取，并复查模型。没有创建会话、修改设置或发送交互式 TUI 回答的入口。

| 缺失的 Settings 字段 | 原生读取 | 判定依据 |
| --- | --- | --- |
| `vof_formulation` | `mp/scheme-type` | 24.2 安装目录 `src/mphase/sg_mphase.h` 给出隐式 `0`、显式 `1`。空值 `-1` 和布尔值无效。 |
| `implicit_body_force` | `implicit-bf?` | 仅接受布尔值。本次会话及保存的 Case 均为 `true`。 |
| `vof_cutoff` | `vof/implicit-low-limit` | 仅在隐式已确认时比较，最多返回 `candidate_match`。同时记录其他同值变量，不作为替代值。 |

[Fluent 2024 R2 多相模型手册](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_multiphase_setup.html) 给出隐式截断值范围 `[0, 1e-6]`，同时说明该输入项仅在显式形式下可指定。因此本例将 `1e-6` 作为期望值核对。不能由默认值相同推断 SP0 支持隐式截断值写入，也不能调用显式滤波菜单代替。原始零步事务只查通用汇总，未获得独立标签。后续准备事务增加了多相专用汇总和零步对照。两类报告保留各自的证据范围。

24.2 的 `sg_mphase.h` 分别定义了 `VOF_LOW_LIMIT` 与用于相方程的 `VOF_LOW_CUTOFF`，头文件没有证明它们与保存变量一一对应。v242 生成的 `tui.define.models.multiphase` 下有 `model`、`volume_fraction_parameters`、`body_force_formulation` 三个命令。这里的 `volume_fraction_parameters` 是整条交互命令，生成接口没有给出可按字段读取的子菜单。只读模式不调用交互式菜单。受控准备事务在隐式 VOF 激活后检查动态子菜单，仅使用实测可用的专用叶。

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

#### 对照试验 · 将公开 23.1 文件重载到 24.2 SP0

用上述 23.1 公开文件做过一次完整的 SP0 重载读回。功能签出为 `PROBE_PASS`，读回前后迭代数和物理时间均为 0。服务已退出。Windows 暂未释放工作目录，清理状态为 `incomplete`。实测结果如下。

| 证据 | 读数及结论 |
| --- | --- |
| 体积分数方程、回流 | `vf-water`，未启用全相求解。只有 `water` 启用回流体积分数。两项支持主相 `air` 对应 `phase-2`，次相 `water` 对应 `phase-3`，与本例冻结顺序相反。 |
| 回流组成 | 顶部压力出口的次相水回流体积分数为 0，因此气相回流体积分数为 1。按相名计算的回流组成符合预期，不能据此接受相序或材料。 |
| 材料 | Settings 的逐区材料读数缺失。按 Case 区域 ID、名称、相域 ID 关联 `Thread Variables` 后，`mrf` 和 `tank` 共四条流体记录均引用 `air`。实机读到该材料的常数密度 1000 kg/m³、动力黏度 0.001 Pa·s，符合保存场，违反冻结物性。 |
| 原生控制 | `mp/scheme-type=0`、`implicit-bf?=true`。显式和隐式限值均为 `1e-6`，两个 `mp/` 隐式限值均为 0。服务器多相组只返回 `models` 和 `number-of-phases`，汇总未列截断值，故保留 `ambiguous_defaults`。 |

此结果用于验证接口。不能据此交换冻结的主次相、放宽物性校验或声称已验证截断值写入。复用公开 Case 时先检查文件本身，示例网页的设定意图和已有文件可能不同。

### 初始化核对

取得零步 Case/Data 和独立的相域映射证据后，运行下列离线核对。`$case` 指向 `.cas.h5`，`$primaryGroup` 和 `$secondaryGroup` 必须分别是已确认的主相和次相 CFF 组名，不能按编号猜测。

```powershell
omp-fluent vof-preview $run --initial-case $case --phase-groups $primaryGroup $secondaryGroup
```

工具校验配对信息、网格范围、分区体积、选区单元数和连接面数，在加载后的网格顺序中重建目标场，读取两个 `SV_VOF` 标量场的全部分片。逐单元绝对误差和两相和偏差上限为 `1e-7`，体积相对偏差上限为 `1e-6`。缺相、漏片、非有限值或错误配对一律阻断。该诊断仅核实给定文件，映射来自调用方，不能签发实机资格。合成 CFF 覆盖了正常回读、分片缺失、相序颠倒和字段损坏。本次事务退出后使用已确认的 `phase-2`（水）与 `phase-3`（空气）复算，与事务内逐格结果和文件哈希一致。

## SP0 独立会话回读

[冷重载回执](sp0_cold_readback.json) 记录了 Fluent 24.2 SP0 Build 10192 的双核原网格检查，以及旋转工况两个存档的单核重载。原网格共 334,344 格，最小正交质量 0.201903。网格检查使用 `internal-steady-rans`，仅覆盖该配置的机械指标。两份 Case/Data 的哈希与原事务一致，迭代计数分别保持 0 和 10，物理时间均为 0 s。

首轮两个会话均因 `zone_materials` 阻断，Windows 文件占用还导致临时目录延迟清理。复测保留 Settings 的四个停用状态和空材料名，按实时相域核对保存的区域绑定，再对两个流区的水、空气分别检查所有单元的密度和动力黏度。四组物性均与冻结规格一致。改用求解器侧文本记录后，复测会话均已退出，临时目录已自动清理。

两份场的原生 `SV_VOF` 均逐格闭合，最大偏差为 0。按重载后的分相体积报告，水量增加 6.03%，空气量减少 11.55%，均超过 0.5% 限值。第 10 步罐区峰速为 8269.66 m/s，峰值单元中心位于 (−89.094, −31.765, 172.281) mm，空气体积分数为 0.998251，该格表压为 −3.893 MPa。该位置可用于跟踪启动阶段的异常，现有存档无法确定首次越限步或根因。

对比原双核重载报告，单核重载的分区相体积最大差为 4.93×10⁻¹⁶ m³，分相及混合相流量最大差为 8.53×10⁻¹⁴ kg/s。第 10 步等值面面积相差 5.42×10⁻⁸ m²，高度统计量最大差为 9.69×10⁻⁹ m。上表的分相体积来自 CFF 几何重构，和这里的原生报告分别记录。

实机操作密度方法为 `minimum-phase-averaged`，编号 0，密度 1.225 kg/m³。用原生最低单元中心高度计算的静压预测峰值为 1855.393304 Pa，与离线重构相差 0.000237 Pa。此次未写入静压。默认初始化字段包含 `pressure`，Patch 可选变量列表为空，仍需验证实际写入与重载。多相汇总确认当前截断值为 `1e-6`。`vof/implicit-low-limit` 写入映射的依据仍是[准备事务中的改值与恢复试验](batch_readback.json)。

## 静止罐压力对照（离线准备）

[离线回放记录](stationary_reference.json) 绑定了原网格、旋转工况准备态和第 10 步的 Case/Data 哈希。旋转准备态中，转子区 150,920 格的速度峰值为 1.65124 m/s，罐体区 183,424 格的速度均为零。第 10 步触发速度、两相库存和连续性增长四项保护。早期没有逐步全场，无法追溯首次越限的步号。

两组从同一登记网格重新初始化，移除转子参考系和轴壁旋转，保留两流区及其共形连接。仅用参考速度 2.3876104167282426 m/s 计算相同 SST 种子。两组分别冻结 `vof.static_initialization.pressure_mode` 为 `zero` 和 `hydrostatic`，保持其余物理参数一致。

- 按 [Fluent 24.2 多相操作密度](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_multiphase_setup.html) 与 [TUI 方法编号](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_tcl/TUIx1-20002.html)，核对活动方法 `minimum-phase-averaged`、编号 0 和有效密度 1.225 kg/m³。原始网格的 2,650 个通气口面均位于 z ≈ 0.29 m，比补丁液位高约 0.10 m。气相接零表压开口，液侧约化静压为 `(998.2 − 1.225) × 9.81 × max(0.19 − z, 0)` Pa。重建单元中心的解析峰值为 1855.393 Pa。此数值尚待 SP0 写入和重载验证。
- 分别确认静止壁、禁用参考系、全格初速上限 1e-10 m/s、逐格压力误差上限 0.05 Pa、相分数闭合和入口全场重读。顶面和内部面初始净量上限均为 1e-5 kg/s。原生等值面位移以每组各自的零步读数为基准。初始化几何液位仍为 0.19 m。
- 每组双核，最多 10 次稳态迭代，逐步检查。任一相库存相对初值漂移超过 0.5%、峰速达到 19.30751149 m/s（十倍重力速度尺度）、连续性残差连续增长 3 次且达到首步 5 倍时停止。字段缺失、发散、非有限值或相分数闭合误差超过 1e-7 阻断事务。提前停止保留实际完成步数，禁止自动续算。以上各项只用于启动诊断。

### 零压与静水压的离线对照

[初始力平衡和历史高速区统计](pressure_balance_diagnostic.json) 使用两个独立 Run 的冻结规格，只有初始压力模式不同。两进程并行执行网格积分，未启动静止罐 Fluent 迭代。

沿重力轴对每个单元计算压力合力与扣除操作密度后的重力之和。先把多边形面按顶点均值分成三角形，再按液位裁切，积分指定的连续分段线性压力。重力项使用实际 Patch 规则，按单元中心将整格置为水或空气。这里的力偏差只衡量两种表示之间的差异，不包含 Fluent 的压力插值、离散动量方程或旋转效应。

| 轴向量 | 零表压 | 静水表压 |
| --- | ---: | ---: |
| 全域约化重力 / N | −52.55149 | −52.55149 |
| 全域压力合力 / N | 0 | +52.34780 |
| 单元合力绝对值之和 / N | 52.55149 | 0.23274 |
| 未被液面切过的单元合力绝对值之和 / N | 51.10713 | < 1e-12 |

静水压把这项偏差降低约 99.56%。剩余偏差集中于液面穿过的 2,018 格，其中 1,594 格被整格填水，424 格被整格填气。几何截水体积为 5.352358 L，按中心填充为 5.373185 L，相差 20.83 mL。两组使用相同填充，这个初始体积差不能解释历史试算中相对初场增加的 324.00 mL 水量。

对原旋转工况第 10 步的网格重新生成初始填充掩码，按同一份 Case/Data 的具名相域、单元顺序和面邻接关系统计。超过 1,000 m/s 的 475 格均位于初始水区，均未被初始液面切过，313 格直接接触罐壁。峰值单元在初始液面下 17.72 mm。按较低的 19.3075 m/s 阈值统计，2,018 个初始切面单元中有 1,953 个超限。两种统计描述不同强度的异常，无法从终态确定异常最早出现的位置。

### 近壁异常的分层复核

[近壁回放回执](wall_diagnostic.json) 绑定原旋转工况的准备态与第 10 步 Case/Data。静止罐规格仅提供相名、初始填充、壁区、重力轴和监测阈值。回放没有写入压力或执行静止罐迭代。

用共面邻接关系从罐壁向罐内分层，始终限于同一流体区。选取初始水区、初始液位下 0 至 40 mm 的单元，按格数统计第 10 步速度严格超过 1,000 m/s 的比例。这里的阈值仅用于辨认极端值。

| 罐壁起算层 | 样本格数 | 极端高速格数 | 占比 |
| --- | ---: | ---: | ---: |
| 第一层 | 1,774 | 313 | 17.64% |
| 第二层 | 1,774 | 141 | 7.95% |
| 第三层 | 1,774 | 16 | 0.90% |
| 同区其余单元 | 17,151 | 5 | 0.029% |

475 格中有 454 格位于前两层。第一层在液面下 10 至 20 mm 最集中，447 格中有 176 格超出上述阈值。以每 10 mm 为一档，按第一层的液深分布对其余各层合计的比例加权，得到 0.768%，第一层约为其 23 倍。这个倍数描述空间分布，不能确定起始位置。

将第一层 313 格与同一深度范围内其余 1,461 格比较。后者的速度中位数也达到 257 m/s，已明显异常。两组中位数如下。

| 物理量 | 大于 1,000 m/s | 其余单元 |
| --- | ---: | ---: |
| 水体积分数 | 0.00179 | 0.61974 |
| 混合密度 / (kg/m³) | 3.01 | 619.09 |
| 单元与共面邻格最大绝对压差 / MPa | 5.188 | 0.727 |
| 壁距 / mm | 0.380 | 0.376 |
| 单元体积除以相邻壁面面积 / mm | 0.758 | 0.751 |
| 沿壁速度的 z 分量 / (m/s) | −1,306 | −233 |

按共享内面划分连通区，贴壁首层的 313 格分成 6 个连通区，最大两个分别有 135 格和 91 格，只有 1 格孤立。合并全罐区 475 个极端高速格后，最大连通区为 220 格。多数极值成片出现。

对每个第一层单元，取共面邻格之间较大体积除以较小体积的最大值，并计算从 c1 到 c0 的形心连线与指向 c0 的面面积向量之间的最大夹角。两项均只计内部面。高速格与同层其余格的体积比中位数分别为 1.18465、1.18490，夹角中位数分别为 0.082°、0.321°。峰值格对应 1.18454 和 0.128°。这两项几何指标没有显示局部畸变加重，仍需考察分辨率与离散方式的影响。以上夹角与 Fluent 报告的正交质量采用不同定义。

峰值单元沿壁速度为 8,242.85 m/s，其中 z 分量为 −8,185.71 m/s，水平分量大小为 968.88 m/s。单元中心法向速度大小为 665.24 m/s。该单元密度为 2.97 kg/m³，与相邻单元最大绝对压差为 34.84 MPa。两个存档中罐壁面上水、空气和混合相的绝对质量流量之和分别为零。单元中心速度不能代替壁面通量。

第一层全部单元水量合计减少 10.49 mL，其中 313 个极端高速格减少 2.94 mL。同一罐区其余单元增加 334.49 mL，全域净增 324.00 mL。局部失水与全域增水应分别追踪。现有证据支持优先排查低密度单元的压差与沿壁加速，也需保留网格、湍流和边界条件的影响。

试算逐步记录 `samples[*].wall_layers`。以 19.30751149 m/s 为保护阈值时，回放中贴壁第一层达到或超过阈值的格数从 0 变为 8,576。实机对照按相同已完成步数比较各层的越限格数、峰速位置、水体积分数、密度和邻格压差。Case/Data 无法配对或字段不足时记录 `unavailable`。两组都触发时优先核查共用设置，只有零压组触发时优先复核初始压力失衡。两组在短窗口内都稳定时，再隔离旋转相关设置。仅凭存档无法确定首次越限步。

### 两组实机运行方式

在两个独立项目根下分别冻结零压和静水压 Run。两组均须有有效的 `solve` 和 `qualify` 独立授权。先在仓库根目录检查配对条件，实际运行时使用第二行。

```powershell
python scripts/run_vof_pressure_pair.py $zeroRun $hydrostaticRun
python scripts/run_vof_pressure_pair.py $zeroRun $hydrostaticRun --execute
```

也可在两个 Run 均无事务时使用下列命令排队。`--propose` 只提交缺失的授权申请。队列每 45 秒复核两份独立授权、规格哈希、内存及 Fluent 占用，最多等待 3,600 秒。只有双方都具备 `oob-hmac-token` 或 `oob-tty` 激活的 `solve` 和 `qualify` 权限，且主机空闲、预算足够时，才提交一批。超时、已有事务或规格变化会结束等待。

```powershell
python scripts/run_vof_pressure_pair.py $zeroRun $hydrostaticRun --execute --propose --wait-seconds 3600
```

每组使用两个计算进程，分别从原始网格开始。每个阶段各自建立新会话并完成预览，双方均就绪后才提交。两组初始化与准备事务均成功后才进入逐步试算。两笔事务独立提交，如一侧失败，保留两侧的真实状态，不自动续算。检查每组的 `stop`、`samples`、实际步数和事务时间窗。触发保护停止也可以完成诊断事务，不能据此签发稳定性或物理资格。

瞬态 VOF 当前仅支持离线验证。显式设置单个一阶隐式瞬态阶段，`monitor=null`，阶段与 `transient_monitor` 的 `batch_time_steps` 均为 1，并提供 CFL 预算。沿用 Wave 3 的物理时间、双时间迭代和 `solve/time_history.jsonl`。按每相流入为正计算 `ρΔV/Δt − ṁ` 和累计质量差，内部交换面仅用于区域核对。缺步、时间错位或哈希不符将拒绝回放。尚未开放完整实机求解或签发物理资格。

## 计算假设与签收条件

- 沿用示例的重力、240 r/min 旋转参考系和上轴绝对转速，使用隐式 VOF、体积分数截断值 `1e-6`、隐式体积力和曲率修正。转速以 SI 值 `25.13274122871834 rad/s` 冻结。
- 常物性、SST、SIMPLE、顶面表压 0 Pa、回流为空气、迭代上限 2,000 和监控阈值均为本例的工程假设。官方示例的演示步数及多相稳定化开关不能据此视为已复现。
- 仅有一个压力开口，净流量可以为零。检查各区域、内部连接及罐顶的质量不平衡绝对值，限值为 `1e-5 kg/s`。另检查水体积相对初始化回读值的漂移，限值为 0.5%。液面高度采用 0.1 mm 绝对稳定容差和 0.1% 相对容差。缺失或非有限读数均不能通过。
- 正式验收仍须核对完整的监测窗口、体积漂移和逐区守恒。完整求解事务仍返回 `vof_phase_binding_unverified`，不切换到单相求解，不登记实机资格。
