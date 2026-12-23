# Fluent 24.2 SP0 / PyFluent 踩坑免疫卡全索引（35 张）

[← 返回记忆库首页](../../memory/README.md) · [记忆库使用与沉淀指南](how-to-use-memory.md) · [中文首页](../../README.zh-CN.md)

以下收录 `memory/pitfalls/` 中全部 **35 张经实机验证的踩坑免疫卡**。每张卡片均包含触发症状正则、适用阶段与已验证规避方案，阶段建议可包含适用的避坑提示。发生报错时，AI 可用脱敏后的错误信息主动检索，核对适用条件后再按恢复流程处理。[了解如何查询](how-to-use-memory.md)。

---

<a id="mesh"></a>
## 一、几何与网格前处理（8 张）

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

---

<a id="physics"></a>
## 二、物理模型、边界条件与多组分（13 张）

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
| [PF-MP-PHASE-PATH](../../memory/pitfalls/PF-MP-PHASE-PATH.md) | 多相流边界条件嵌套在 `.phase['mixture'|'<phase>']` 下，且 VOF 区域补丁路径有专门层级。 |
| [PF-RAD-MC-BANDS](../../memory/pitfalls/PF-RAD-MC-BANDS.md) | 蒙特卡洛（MC）多波段辐射必须按波长升序创建波段，否则配置失败。 |
| [PF-SOLIDIFICATION-TYPO-DELH](../../memory/pitfalls/PF-SOLIDIFICATION-TYPO-DELH.md) | Fluent 凝固/熔化液相线温度键名官方拼写为 `tliqidus`（少一个 `u`），按正常拼写会报键不存在。 |
| [PF-FSI-POP-GAUGE](../../memory/pitfalls/PF-FSI-POP-GAUGE.md) | 单向内置 FSI 须核查 `expert.include_pop_in_fsi_force` 表压/参考压开关，防止载荷偏差。 |
| [PF-ACOUSTIC-DFT-WINDOW](../../memory/pitfalls/PF-ACOUSTIC-DFT-WINDOW.md) | 对周期性叶轮机械 DFT 声学错误施加 Hanning 窗会使声压幅值减半。 |

---

<a id="api"></a>
## 三、PyFluent API、求解与参数化（8 张）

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

---

<a id="post"></a>
## 四、后处理、HDF5 场读取、可视化与日志（6 张）

| 卡片编号与链接 | 核心避坑要点 |
| --- | --- |
| [PF-VTK-CFF-2D-SVY](../../memory/pitfalls/PF-VTK-CFF-2D-SVY.md) | `vtkFLUENTCFFReader` 读取二维 `.dat.h5` 的组分数组 `SV_Y` 会错位打乱，须用专用 `h5py` 读取器。 |
| [PF-CFF-FACES-C0-C1-LENGTH](../../memory/pitfalls/PF-CFF-FACES-C0-C1-LENGTH.md) | CFF `.cas.h5` 的 `faces/c0/1` 包含全量面片，离线读场须合并全部分片，严禁仅读单片。 |
| [PF-RAKE-POINTS-LIMIT-1000](../../memory/pitfalls/PF-RAKE-POINTS-LIMIT-1000.md) | Fluent Rake 采样线的 `number_of_points` 硬上限为 1000，超限会直接报错。 |
| [PF-TRANSCRIPT-GBK](../../memory/pitfalls/PF-TRANSCRIPT-GBK.md) | Windows 版 Fluent `.trn` 日志为 GBK 编码，直接按 UTF-8 读取会破坏中文路径与解析。 |
| [PF-VIZ-INVERTED-QUIVER](../../memory/pitfalls/PF-VIZ-INVERTED-QUIVER.md) | Matplotlib `quiver` 配合 `angles='uv'` 与翻转坐标轴会静默翻转箭头方向，造成流向误读。 |
| [PF-VIZ-SEAM-BOXES](../../memory/pitfalls/PF-VIZ-SEAM-BOXES.md) | 切面分区接缝处未焊接的重复顶点会在云图上产生虚假方框伪影，出图前须正确合并/焊接。 |
