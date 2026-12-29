# Fluent 24.2 SP0 / PyFluent 踩坑卡精选

[← 返回记忆库首页](../../memory/README.md) · [记忆库使用与沉淀指南](how-to-use-memory.md) · [首页](../../README.md)

这里按阶段列出常见现象及对应卡片，不是全量清单。查所有公共卡请看 [memory/pitfalls/](../../memory/pitfalls/)；查当前范围实际生效的卡，用 `omp-fluent memory index` 查看 `kind` 为 `pitfall` 的条目。个人和项目覆盖、适用版本会影响结果，隔离候选不在其中。

遇到报错，先用脱敏症状和错误码[检索卡片](how-to-use-memory.md)，再对照本次版本、工况和原始记录。下表解释已知现象，不授予执行权限；只读复核止于诊断，实算恢复遵循[冻结计划与硬边界](../../memory/heuristics/divergence-recovery-matrix.md)。

---

<a id="mesh"></a>
## 一、几何与网格前处理

| 卡片编号与链接 | 核心避坑要点 |
| --- | --- |
| [PF-MESH-NONASCII-STEP](../../memory/pitfalls/PF-MESH-NONASCII-STEP.md) | 含中文或非 ASCII 字符的 CAD/STEP 实体或面名导入 Fluent 会变成乱码 `____`，导入前须先审计清洗。 |
| [PF-MESH-BREP-VOIDS](../../memory/pitfalls/PF-MESH-BREP-VOIDS.md) | 含 `BREP_WITH_VOIDS` 内腔的 STEP 可能生成双面耦合壁，导致无法设置速度/质量流量入口。 |
| [PF-MESH-FILENAME-CASE](../../memory/pitfalls/PF-MESH-FILENAME-CASE.md) | Watertight `Import Geometry` 执行时要求参数名为 PascalCase 的 `FileName`，而非 `file_name`。 |
| [PF-MESH-ARGUMENTS-CACHE](../../memory/pitfalls/PF-MESH-ARGUMENTS-CACHE.md) | 公开的 `task.arguments.set_state` 仅更新缓存，真正执行读取的是 `task._task.Arguments`。 |
| [PF-MESH-ADD-CHILD](../../memory/pitfalls/PF-MESH-ADD-CHILD.md) | 直接调用 `AddChildToTask()` 添加边界层复合子任务会静默失败，须用规范复合任务接口。 |
| [PF-MESH-BOI-RELATIVE-LENGTH](../../memory/pitfalls/PF-MESH-BOI-RELATIVE-LENGTH.md) | 在 Watertight 中将 BOI 的 `SizeRelativeLength` 设为 `'no'` 会触发缺失 Labels 报错。 |
| [PF-MSH-3D-FACE-ORIENTATION](../../memory/pitfalls/PF-MSH-3D-FACE-ORIENTATION.md) | 程序生成的三维 Fluent ASCII `.msh` 若面法向朝外（`c0->c1` 反向），会导致负体积或拓扑异常。 |
| [PF-MSH-SECTION45-DEC-HEX](../../memory/pitfalls/PF-MSH-SECTION45-DEC-HEX.md) | Fluent ASCII `.msh` 在 (12)/(13) 段用十六进制区域 ID，而在 (45) 段用十进制，混用会导致区域错配。 |
| [PF-SP0-FTM-DEAD-ZONES-AND-UNITS](../../memory/pitfalls/PF-SP0-FTM-DEAD-ZONES-AND-UNITS.md) | FTM 切换求解器后 CFF HDF5 保留 `origin-*` 死区面（`zoneType=40`，`c0=c1=0`），且 `.fmd` 已为米制无需再乘 `0.001`。 |
| [PF-SP0-FTM-EMPTY-FMDFILENAME](../../memory/pitfalls/PF-SP0-FTM-EMPTY-FMDFILENAME.md) | FTM 导入任务若将 `FMDFileName` 留空，封装器会拼接出含盘符冒号的非法路径并在 120 s 后超时。 |
| [PF-SP0-QUAD-ASPECT-RATIO-SQRT2](../../memory/pitfalls/PF-SP0-QUAD-ASPECT-RATIO-SQRT2.md) | Fluent 24.2 SP0 对完全正交的二维正方形网格也会报告 `Maximum Aspect Ratio = 1.41421`（$\sqrt{2}$），不可误判为网格畸变。 |
| [PF-SP0-WTG-MULTI-VOLUME-NAMES](../../memory/pitfalls/PF-SP0-WTG-MULTI-VOLUME-NAMES.md) | Watertight 多流道建区时流体体可能从 `fluid:0` 起跳号命名，且未标记为 `dead` 的多余固体会被连带体网格化。 |

---

<a id="physics"></a>
## 二、物理模型、边界条件与多组分

| 卡片编号与链接 | 核心避坑要点 |
| --- | --- |
| [PF-OUTLET-BACKFLOW-SPECIES](../../memory/pitfalls/PF-OUTLET-BACKFLOW-SPECIES.md) | 压力出口组分设置须使用 `backflow_species_mass_fraction` 键名，而非普通入口组分键名。 |
| [PF-SPECIES-MIXTURE-DENSITY](../../memory/pitfalls/PF-SPECIES-MIXTURE-DENSITY.md) | Fluent 24.2 SP0 开启组分输运时，混合材料 `density.option` 须按兼容枚举显式配置。 |
| [PF-SPECIES-VOLUMETRIC-CAR](../../memory/pitfalls/PF-SPECIES-VOLUMETRIC-CAR.md) | 直接给 `mixture.species.volumetric_species` 赋 Python 列表会触发 CAR 报错，须走标准接口。 |
| [PF-COMP-OP-PRESSURE](../../memory/pitfalls/PF-COMP-OP-PRESSURE.md) | 可压缩理想气体或密度基求解必须显式核对 `operating_pressure`，避免表压/绝压错位。 |
| [PF-AXI-SYMMETRY-TO-AXIS](../../memory/pitfalls/PF-AXI-SYMMETRY-TO-AXIS.md) | 二维轴对称或旋流仿真若 $r=0$ 中心线误设为 `symmetry` 而非 `axis`，会报错或发散。 |
| [PF-CHT-SLIT-SOLID](../../memory/pitfalls/PF-CHT-SLIT-SOLID.md) | 多固体共轭传热（CHT）若不同固体共享内部面未正确耦合，会导致传热界面失效。 |
| [PF-CONDUCTION-FLOW-EQN](../../memory/pitfalls/PF-CONDUCTION-FLOW-EQN.md) | 纯固体导热、MSMD 电池或空间辐射模型若未关闭流动方程，会白耗算力并引发无意义残差。 |
| [PF-SHELL-INIT-ORDER](../../memory/pitfalls/PF-SHELL-INIT-ORDER.md) | 多层壳体导热的内部界面（如 `wall:2`）仅在特定初始化顺序后才生成，提前引用会报错。 |
| [PF-MP-PHASE-PATH](../../memory/pitfalls/PF-MP-PHASE-PATH.md) | 多相流边界条件嵌套在 `.phase['mixture']` 或指定相的 `.phase['<phase>']` 下，且 VOF 区域补丁路径有专门层级。 |
| [PF-RAD-MC-BANDS](../../memory/pitfalls/PF-RAD-MC-BANDS.md) | 蒙特卡洛（MC）多波段辐射必须按波长升序创建波段，否则配置失败。 |
| [PF-SOLIDIFICATION-TYPO-DELH](../../memory/pitfalls/PF-SOLIDIFICATION-TYPO-DELH.md) | Fluent 凝固/熔化液相线温度键名官方拼写为 `tliqidus`（少一个 `u`），按正常拼写会报键不存在。 |
| [PF-FSI-POP-GAUGE](../../memory/pitfalls/PF-FSI-POP-GAUGE.md) | 单向内置 FSI 须核查 `expert.include_pop_in_fsi_force` 表压/参考压开关，防止载荷偏差。 |
| [PF-ACOUSTIC-DFT-WINDOW](../../memory/pitfalls/PF-ACOUSTIC-DFT-WINDOW.md) | 对周期性叶轮机械 DFT 声学错误施加 Hanning 窗会使声压幅值减半。 |
| [PF-SP0-AXIS-AUTO-RENAME](../../memory/pitfalls/PF-SP0-AXIS-AUTO-RENAME.md) | 通过 `set_zone_type` 将 `symmetry-N` 转为 `axis` 时，SP0 会自动重命名为 `axis-N`，须改回原名以保持冻结绑定一致。 |
| [PF-SP0-PERIODIC-SHADOW-RENAME](../../memory/pitfalls/PF-SP0-PERIODIC-SHADOW-RENAME.md) | Solver `read_case()` 会将周期影子面规范化为 `<primary>-shadow`，且 CFF `faces/c1` 省略所有 `shadowZoneId != 0` 的面区。 |

---

<a id="api"></a>
## 三、PyFluent API、求解与参数化

| 卡片编号与链接 | 核心避坑要点 |
| --- | --- |
| [PF-PYFLUENT-043-FIELD-DATA](../../memory/pitfalls/PF-PYFLUENT-043-FIELD-DATA.md) | PyFluent 0.43 移除了旧的 `LiveFieldData.get_surface_data` / `get_scalar_field_data` 接口，须用新 API。 |
| [PF-DISC-ATTR-ASSIGN](../../memory/pitfalls/PF-DISC-ATTR-ASSIGN.md) | `solution.methods.discretization_scheme` 是类字典 flobject，不能用普通属性赋值修改。 |
| [PF-FLUX-PM-BOUNDARIES](../../memory/pitfalls/PF-FLUX-PM-BOUNDARIES.md) | 向 `results.report.fluxes.*` 传入未激活的物理场或边界会直接报错。 |
| [PF-SI-RETURNS-NONE](../../memory/pitfalls/PF-SI-RETURNS-NONE.md) | `results.report.surface_integrals.*` 仅向控制台打印结果而返回 `None`，不能直接拿返回值做计算。 |
| [PF-INTERP-READ-OK](../../memory/pitfalls/PF-INTERP-READ-OK.md) | 初始化后再调用 `tui.file.interpolate.read_data(path)` 存在兼容性失败风险，须按正确顺序读取插值文件。 |
| [PF-SESSION-DETACHED](../../memory/pitfalls/PF-SESSION-DETACHED.md) | `switch_to_solver()` 会使原网格会话句柄失效，未接管的新求解会话可能残留孤儿进程。 |
| [PF-PARAM-CWD-DRIFT](../../memory/pitfalls/PF-PARAM-CWD-DRIFT.md) | 参数化设计点更新会自动切换 Fluent 工作目录，导致相对路径读写发生漂移。 |
| [PF-THERMAL-UNIT-SI](../../memory/pitfalls/PF-THERMAL-UNIT-SI.md) | `units.set_units()` 只改 GUI/TUI 显示单位，Settings API 底层仍严格要求国际单位制（SI）。 |
| [PF-SP0-INTERIOR-MASSFLOW-SIGN](../../memory/pitfalls/PF-SP0-INTERIOR-MASSFLOW-SIGN.md) | SP0 中内部面（`zoneType=2`）的 `surface-massflowrate` 以流入 `c0`（`c1 -> c0`）为正，复算多区连通质量平衡须按此定向。 |
| [PF-SP0-MONITORED-EARLY-STOP](../../memory/pitfalls/PF-SP0-MONITORED-EARLY-STOP.md) | 默认 `check_convergence=True` 会在默认残差达标后于 1 步即中断批次迭代，受监控求解须抑制原生早停。 |
| [PF-SP0-SETTINGS-SET-STATE-STDOUT](../../memory/pitfalls/PF-SP0-SETTINGS-SET-STATE-STDOUT.md) | PyFluent 0.45 对旧版 TUI 与 `=` 赋值会向 `stdout` 输出弃用警告，可能污染 MCP stdio JSON-RPC 帧，须改用 `set_state`。 |

---

<a id="post"></a>
## 四、后处理、HDF5 场读取、可视化与日志

| 卡片编号与链接 | 核心避坑要点 |
| --- | --- |
| [PF-VTK-CFF-2D-SVY](../../memory/pitfalls/PF-VTK-CFF-2D-SVY.md) | `vtkFLUENTCFFReader` 读取二维 `.dat.h5` 的组分数组 `SV_Y` 会错位打乱，须用专用 `h5py` 读取器。 |
| [PF-CFF-FACES-C0-C1-LENGTH](../../memory/pitfalls/PF-CFF-FACES-C0-C1-LENGTH.md) | CFF `.cas.h5` 的 `faces/c0/1` 包含全量面片，离线读场须合并全部分片，严禁仅读单片。 |
| [PF-RAKE-POINTS-LIMIT-1000](../../memory/pitfalls/PF-RAKE-POINTS-LIMIT-1000.md) | Fluent Rake 采样线的 `number_of_points` 硬上限为 1000，超限会直接报错。 |
| [PF-TRANSCRIPT-GBK](../../memory/pitfalls/PF-TRANSCRIPT-GBK.md) | Windows 版 Fluent `.trn` 日志为 GBK 编码，直接按 UTF-8 读取会破坏中文路径与解析。 |
| [PF-VIZ-INVERTED-QUIVER](../../memory/pitfalls/PF-VIZ-INVERTED-QUIVER.md) | Matplotlib `quiver` 配合 `angles='uv'` 与翻转坐标轴会静默翻转箭头方向，造成流向误读。 |
| [PF-VIZ-SEAM-BOXES](../../memory/pitfalls/PF-VIZ-SEAM-BOXES.md) | 切面分区接缝处未焊接的重复顶点会在云图上产生虚假方框伪影，出图前须正确合并/焊接。 |
