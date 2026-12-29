# 先辨认几何代表什么

## 文件检查不等于水密证明

对指定 STEP 用 `geometry_audit(step_path=step)`。对照输入登记的 `sha256`，看 `verdict`、`reason`、`length_unit`、`detected_units`、`entities` 和 `pitfalls`。空文件、头或记录不完整、混合单位、仅开放壳、单位未知都不能直接送网格。核对实物基准长度和允许的源单位；检测到单位不表示当前路线接受它。`BREP_WITH_VOIDS` 提醒有内腔，不表示该腔就是目标流体。

非 ASCII 名称先核对 `non_ascii_line_count` 和关键区域名。仅在允许写副本、具备 `mesh` 且已在网格层时，用 `geometry_prepare(run_dir=r, step_path=step)`，核对 `source_sha256`、`cleaned_sha256` 和 `artifact`，重审 `setup/geometry/` 副本。清洗可能破坏名称映射，不修拓扑，也不自动替换冻结源。`inputs/` 不原地修补。

## 区分流体实体、封闭腔与贯通流道

用户范围允许外部几何检查时，`omp-fluent geometry-features <cad> --selectors <faces.json>` 调用 FreeCADCmd，支持 STEP/STP 或 ASCII IGES/IGS；不属于纯事务预览。看 `geometry.valid`、`closed`、`solid_count`、`volume_m3`、`faces` 和 `frame`。单域要一个有效闭合正体积实体；多区域保留固体与接触，转[区域网格](meshing.md)。

- 已给流体实体：直接检查。面选择文件每角色一个约束对象，按全局 SI 的 `area_m2`、`centroid_m`、平面外法向 `normal` 等识别；曲面用 `surface` 或 `id`，不猜恒定法向。这里不是网格配方的选择器数组。
- 密封内腔：加 `--sealed-cavity`。只有单实体单腔才可默认选择；否则用 `--cavity-point-m <x> <y> <z>` 指定严格内点，核对唯一命中、宿主、壳、间隙与体积，不能按体积大小猜。
- 贯通流道：改用 `--through-passage`，核对平面开口、唯一连通流道、封口数和剩余壁面积。每个开口都要唯一角色，导出时还需脱离面 ID 可复现的物理锚点。

`confirmation_required` 看 `candidates`、`alternatives`，补齐角色依据再取 `matched` 与 `bindings`。`blocked` 或 `unavailable` 报实际原因，不用包络代替缺失细节。需要导出或改形时才走[草稿与双签核](freecad-modeling.md)。
