# 第九阶段首轮 CAD 流体域检查

本轮仅验证几何接入与草稿导出，不含 Fluent 求解。所有样本均为专门生成的合成回归件，未占用独立盲测。详见[几何回执](phase9-geometry-receipt.json)。

## 使用范围

~~~text
omp-fluent geometry-features DOMAIN.stp --selectors PORTS.json
omp-fluent geometry-features DOMAIN.iges --selectors PORTS.json
omp-fluent geometry-features HOUSING.step --sealed-cavity --draft-project PROJECT
~~~

默认只读。输入可为 STEP、STP、IGES 或 IGS。ASCII IGES 预检按 [NBS IGES 规范第 2.2.4.2 节](https://www.govinfo.gov/content/pkg/GOVPUB-C13-7b81ba8b0f709555f162cb496aa63b3b/pdf/GOVPUB-C13-7b81ba8b0f709555f162cb496aa63b3b.pdf#page=51)核对全局参数 13 至 15。当前只接受标准分隔符、明确的单位比例 1 和相符的单位标志与名称。核对 80 列记录、段落顺序、序号、末尾计数及跨行定长字符串。缺失或矛盾时停止，不依据包围盒猜单位。按照 [Open CASCADE 的 IGES 导入说明](https://dev.opencascade.org/doc/overview/html/occt_user_guides__iges.html)，在独立 FreeCAD 进程内读取，以 OCCT 的毫米为基准转换到 SI，避免重复缩放。

若 IGES 只有面，尝试在内存中缝合。必须得到单个合法闭壳，保留全部面及总面积，构造的实体有效、闭合并且体积为正。无法闭合时不输出可用体积。回归中的矩形流道在缝合前读到 6 个面、0 个实体，读取器仍返回非零体积。单独使用这个数字会漏掉拓扑问题。

`--sealed-cavity` 要求仅一个实体和唯一内壳。用外壳包络体积与实体体积之差核对内腔，并校验包含关系和实体相交体积。含嵌件、多腔和贯通通道需另行判别。该选项不对贯通端口自行封盖，不自动决定内腔中的介质。

指定 `--draft-project` 时，源文件必须属于同一项目的 `inputs/geometry` 或 `work/geometry`。只在项目的 `work/geometry` 下生成新 STEP 草稿，拒绝覆盖。导出后重新读取，复核拓扑、面积、体积、重心与几何交集，记录源文件和草稿哈希。草稿仍需尺寸检查与双签核后才能按 `promote-geometry` 晋级。未扩展 Fluent 的直接导入资格。

端口约束可组合使用 `centroid_m`、`normal` 与 `area_m2`。按各平面全部边界环长度计算周长 P，给出截面候选水力直径 4A/P。只有当对应环均构成湿周时该数值才适用于流量计算。没有给出角色或存在多解时保持 `confirmation_required`，不根据面序或面积大小猜测进出口。

## 实机结果

|合成件|预期|复核|
|---|---|---|
|矩形流道 STP、同形 IGES、单腔 STEP|每件 21,000 mm³，端口 20 × 15 mm|三者均匹配。每端周长 70 mm，水力直径约 17.143 mm。缝合和提腔的两份 STEP 草稿均已重读|
|矩形三通 STEP|15,000 mm³，两个 15 × 10 mm 主端口，一个 12 × 10 mm 支路|三个端口按独立位置、法向与面积约束一一匹配。主端口水力直径 12 mm，支路约 10.909 mm|
|单张 IGES 平面|不能构成封闭体|拦截|
|两个分离实体|不能作为单一流体域|拦截|
|贯通孔、两个封闭内腔、内腔带独立嵌件|无法确认唯一封闭空腔|三件均拦截|

后续还需验证装配关系、真实缝隙、误封盖、允许的几何变化量、局部修复和网格路线选择。上述计数不支持对工业 CAD 总体成功率作推断。
