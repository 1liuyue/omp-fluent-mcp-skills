# PyFluent 08 · 可压缩跨声速外流（ONERA M6 三维机翼与 NACA 0012 二维翼型）

- **所属分类**：外气动、可压缩流与瞬态（[返回 Demo 总目录](../../README.md)）
- **参考官方页面**：[Modeling External Compressible Flow](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/external_compressible_flow.html)
- **OMP 规格**：[PBNS + SST 规格 `spec.json`](spec.json) · [DBNS + SA + FMG 规格 `spec_dbns_sa_fmg.json`](spec_dbns_sa_fmg.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

## 官方三维机翼导入复核

原先三次失败的运行均在冻结规格中保存了空的 `Import Geometry.FileName`，转录随后报 `CAR: invalid argument [1]: wrong type [not a pair]`。将文件名绑定到字面量 `"$SOURCE_PATH"` 后，相同 SHA-256 的 `wing.pmdb` 由 Fluent 24.2 SP0 导入成功。读取器识别出两个对象，体网格仅保留 `fluid`。配套的 `wing.scdoc` 作为参考文件登记，本次没有单独测试它的导入。

按 [Fluent 24.2 教程](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_tg/flu_tg_oneram6_wing.html) 在 Watertight Geometry 中使用毫米。转到求解器时 Fluent 自动转换为米。规格不再附加缩放。三块无滑移绝热翼面为 `wing_top`、`wing_bottom`、`wing_edge`，另有 `fluid_symmetry` 对称面与 `pressure_farfield` 压力远场。

### 三维结果

推荐查看 [12 层网格](mesh_12l.json)、[四核建场](spec_12l.json)、[双核续算](spec_12l_resume.json) 与 [12 层回执和对照试验](live_12l.json)。8 层对照也保留了[网格](mesh_spec.json)、[建场](spec_wing.json)、[续算](spec_wing_resume.json)、[回执](live_3d.json)和[图件](assets/m6_surface_cp.pdf)。各规格中的源哈希来自实机。更换输入文件或重新生成网格时须登记实际哈希，另建 Run。原 9 案回放索引中的 08 仍指向二维验收记录。

| 边界层 | 单元数 | 建场与续算进程 | 末次迭代 | $C_L$ | $C_D$ | 重载质量相对误差 | 重载能量差 | SST 近壁筛查 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 8 层 | 390,474 | 4 → 4 | 480 | 0.264092 | 0.0179622 | 1.82e−11 | 0.0959 W | 未通过 |
| 12 层 | 458,937 | 4 → 2 | 270 | 0.266219 | 0.0178920 | 1.75e−7 | 0.6385 W | 通过 |

12 层为控制参数，未逐面证明全部层数均被保留。首层目标厚度 0.25 mm，增长率 1.2。上、下翼面相邻网格深度中位数约 0.237 mm，翼缘 0.132 mm。最小正交质量 0.12868，按多面体规则计算的最大偏斜度 0.87132，最小体积 3.625e−12 m³。

19,160 个壁面样本全部有限，y⁺ 中位数 68.67，P95 为 106.55，最大 119.21。全翼面有 17.37% 位于缓冲层（5 < y⁺ < 30），超过 300 的为零，符合本项目 `yplus_insensitive` 筛查。翼缘单独统计有 99.16% 位于缓冲层，局部摩擦阻力仍有不确定性。全翼面未达到 `low_re` 或 `wall_function` 的独立筛查要求。

12 层四核建场在第 190 次在线达标。以该终场分别做关闭伪时间的四核续算、保留全局伪时间且将连续性限值收紧至 1e−4 的四核与双核续算。三条路线都在第 270 次连续三批达标。后两条路线仅计算进程数不同，升阻系数差均小于 2e−9。相对 8 层对照，12 层升力系数增加约 0.81%，阻力系数降低约 0.39%。这两套网格不能证明网格无关性。

**远场净流量的证据边界**。严格净值比对在上述各段都保留 `matches=false`。四核建场和两条四核续算的高精度逐面求和与 Fluent 分别相差 2.87、3.55、3.63 个总绝对通量的双精度间隔，整案判为 `UNKNOWN`。双核终场的 3,778 个远场面流入和流出均约 300,709 kg/s，另 24,068 个外表面逐面零通量。Fluent 净值 3.894082406e−5 kg/s，CFF `math.fsum` 净值 3.894089777e−5 kg/s。绝对差 7.371e−11 kg/s，小于一个间隔 1.164e−10 kg/s。两者同号且均通过冻结的质量限值，由独立的 `machine_precision_only` 路径完成复核，四项门禁为 `EVIDENCE-COMPLETE`。仅此工况的机械取证完成，未签发 `Physical PASS`。

![ONERA M6 十二层网格上翼面压力系数和 y+，以及三个展向截面的计算与试验对照](assets/m6_12l.png)

[下载 PDF](assets/m6_12l.pdf)。图幅 180 × 145 mm，PNG 为 600 dpi，PDF 嵌入 Arial 与 DejaVu Sans。云图按上翼面原网格着色，未平滑。压力系数用相邻流体单元的表压除以来流动压，色标范围 −1.326 至 1.111，y⁺ 用壁面原值，范围 7.62 至 114.22。

图中实线按截面与翼面网格交线的局部弦坐标排列，空心点来自 [NASA 收录的 ONERA M6 Test 2308](https://www.grc.nasa.gov/www/wind/valid/m6wing/m6wing.html)。七个展向截面采用名义半展长 1.1963 m，按[原始表](https://www.grc.nasa.gov/www/wind/valid/m6wing/ONERAb114.tec)第六站的 0.96 取值，网页索引写为 0.95。排除一个无法区分上下表面的前缘点，在各侧采样范围内按局部弦坐标线性插值。上表面 184 点、下表面 86 点的压力系数平均绝对误差分别为 0.0550 和 0.0242。外翼激波附近仍有明显偏差，例如 90% 半展长处上表面均方根误差为 0.132。

### 三维工况与网格

三维算例采用压力基 Coupled、SST k–ω、理想气体和三系数 Sutherland 黏度律，开启能量方程和黏性耗散。远场静压 80,600 Pa，表压为零，静温 255.56 K，Mach 数 0.8395，迎角 3.06°。三块翼面合并测力，参考面积 0.7532 m²，参考弦长 0.64607 m，动压 39,734.42 Pa。升力方向与来流正交，展向为 y。

本机四进程运行的单元预算为 80 万。修正绑定后原网格产生 1,005,305 个单元，平台按预算回滚。下列两轮均使用 Poly-Hexcore，翼面、翼缘、影响体分别设 15、4、15 mm，表面尺寸 3–1600 mm，六面体核心最大 1024 mm。相较 [PyFluent 示例](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/external_compressible_flow.html)，本次放粗了局部及远场尺寸。翼尖最外端实测 y = 1.21847 m，后缘终点约 1.19662 m。

### 三维求解与验收

每 10 次迭代采样，至少覆盖 50 次迭代，要求七个方程残差、远场流量与温度、升阻系数和守恒连续三批达标。质量按参考流量 222.565 kg/s 归一化，相对上限 0.001，能量绝对差上限 50 W。温度、密度、动量、k 和 ω 均使用二阶迎风，压力使用二阶。重载时复核同一对 Case/Data 的哈希和场覆盖。

全局伪时间模式下额外设置 AMG 阈值时，SP0 报 `mg-controls` 未激活，事务在迭代前回滚。建场使用全局伪时间及默认内部控制。8 层对照的续算读入已核验的 Case/Data，关闭伪时间，流动 Courant 数 10000，压力、动量显式松弛分别为 0.25，k、ω 松弛分别为 0.5。多项控制同时调整，不能把变化归因于其中任意单项。

[8 层网格 PNG](assets/m6_surface_cp.png) 与上方 12 层图的 y⁺ 色标范围不同。两张图应结合各自刻度读取，不能按颜色直接比较。

8 层对照网格使用 smooth-transition。第 400 次重载时能量差 59.989 W，整段记为 `FAIL`。续算时耦合 AMG 内部阈值取 `1e-5`，第 480 次连续三批达标。近壁检查覆盖 19,156 个面，25.24% 的面 y⁺ 超过 300，`yplus_insensitive` 独立筛查失败。

8 层对照的远场严格净值比对保留 `matches=false`。逐面检查确认 3,778 个双向远场面以外，23,506 个外表面的流量均为零。原生双精度通量的 `math.fsum` 为 3.93781e-9 kg/s，Fluent 回读 4.04575e-9 kg/s。相差 1.07934e-10 kg/s，低于总绝对流量 601,417.86 kg/s 对应的一个双精度间隔 1.16415e-10 kg/s。两份净值同号，均满足冻结的质量限值。独立核对记为 `machine_precision_only`，无法据此断定 Fluent 采用哪种求和顺序。

## 二维 NACA 0012 对照

原 Wave 2 使用 Gmsh 生成的 28,812 单元二维网格，保留 PBNS + SST 和 DBNS + SA + FMG 两条路线的实测记录。这两组结果仅适用于二维翼型。

### 二维四核监控续算

`p1-sp0-08-13` 沿用二维 PBNS + SST 的网格、气体模型、边界和二阶格式，从第 1148 次续算至第 1228 次。Coupled 关闭伪时间，流动 Courant 数取 10000，压力和动量显式松弛均为 0.25，$k$ 和 $\omega$ 松弛均为 0.5，耦合方程 AMG 内部终止阈值取 `1e-5`。这一组数值只在当前网格和续算起点上验证。

每 10 次采样，末窗跨度 50 次。远场净流量、温度、升阻力系数、各方程残差与守恒连续三批达标。末窗净流量极差为 `4.63e-7 kg/s`，绝对容差 `1e-6 kg/s`，相对容差 0.001。重载后 $C_d=0.024780$、$C_l=0.255111$，质量相对误差 `1.33e-9`，能量差 0.1112 W。80 个远场面的 CFF 积分与报告相差 `7.19e-13 kg/s`。整案达到 `EVIDENCE-COMPLETE`。原始 Wave 2 数据、图件及密度基失败记录见下文。

## 物理与 Wave 2 通用内核能力

- **可压缩理想气体 + 三系数 Sutherland 黏度律**：`density_law: "ideal-gas"` + `viscosity_law: "sutherland"`（$\mu_0 = 1.716\times 10^{-5}\ \mathrm{Pa\cdot s}, T_0 = 273.11\ \mathrm{K}, S = 110.56\ \mathrm{K}$）。
- **单外包 `pressure-far-field` 远场边界与远场守恒审计**：支持 `mach_number` + `angle_of_attack_deg` 自动转单位方向向量；远场质量守恒按自由来流参考通量 $\rho_\infty U_\infty A_{\mathrm{ref}}$ 归一化，彻底消除单远场边界误判。
- **双求解器与双湍流路线**：同一平台内核零源码修改支持 `pressure-based + Coupled + sst-k-omega` 与 `density-based-implicit + Roe-FDS + Courant=5.0 + spalart-allmaras + fmg`（自动钉死 `nut` 二阶迎风并路由 SP0 `turbulent_viscosity_ratio_profile.value`）。
- **通用壁面 $C_p(x/c)$ 提取**：通过 [aerodynamics.py](../../../src/omp_platform/post/aerodynamics.py) 直接从原始 CFF `SV_P` 提取上下翼面压力系数与激波位置。

## Ansys Fluent 24.2 SP0 实机验收结果（$M_\infty = 0.80, \alpha = 1.25^\circ$）

| 求解路线（同一 28,812 单元网格，预算各 300 步） | $C_d$ | $C_l$ | 上翼面激波 $x/c$ | 远场质量相对误差 | 重载复验 | 审计裁决 |
| --- | --- | --- | --- | --- | --- | --- |
| **PBNS Coupled + SST $k\text{-}\omega$ + Sutherland**（第 248 步收敛） | **`0.02478`** | **`0.2551`** | **`0.580`**（$M_{\max}=1.355$） | **`1.36e-7`** | `reloaded = true` | **`EVIDENCE-COMPLETE`** |
| **DBNS Implicit (Roe-FDS, CFL=5) + SA + FMG + Sutherland** | `0.02814` | `0.2737` | `0.596` | `3.60e-2`（300 步 CFL=5 远场波未完全洗出） | `reloaded = true` | `FAIL`（诚实检出未收敛） |

- **基准对照**：AGARD AR-138 湍流 NACA 0012（$M_\infty = 0.80, \alpha = 1.25^\circ$）文献范围 $C_d \approx 0.022\text{–}0.026$、$C_l \approx 0.25\text{–}0.33$，上翼面正激波位于 $x/c \approx 0.57\text{–}0.62$；PBNS+SST 驻点峰值 $C_{p,\max} = +1.146$，与 $M_\infty = 0.80$ 可压缩等熵驻点理论值 $+1.170$ 高度吻合。

**原图说明**　右图的 DBNS 曲线仅用于失败诊断。PBNS 的实算迭代数以重载回执和原始转录为准。历史剖面横轴以面心采样极值归一化，约为 0.000252 至 0.998021 m。严格按几何弦长归一化时，弦端为 0 和 1 m。图中激波位置为历史估值。

![NACA 0012 跨声速马赫数云图（含 M=1.0 声速线）与 PBNS/DBNS 表面 Cp(x/c) 激波对比（600 dpi）](assets/transonic_naca0012_shock_cp.png)
