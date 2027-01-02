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

仅传 `--sealed-cavity` 时要求一个实体和唯一内壳。用外壳包络体积与实体体积之差核对内腔，并校验包含关系和实体相交体积。多腔需给出[腔内点](#多腔与分离实体的指定位置提取)。嵌件和贯通通道需另行判别。该选项不对贯通端口自行封盖，不自动决定内腔中的介质。

指定 `--draft-project` 时，源文件必须属于同一项目的 `inputs/geometry` 或 `work/geometry`。只在项目的 `work/geometry` 下生成新 STEP 草稿，拒绝覆盖。导出后重新读取，复核拓扑、面积、体积、重心与几何交集，记录源文件和草稿哈希。草稿仍需尺寸检查与双签核后才能按 `promote-geometry` 晋级。未扩展 Fluent 的直接导入资格。

端口约束可组合使用 `centroid_m`、`normal` 与 `area_m2`。按各平面全部边界环长度计算周长 P，给出截面候选水力直径 4A/P。只有当对应环均构成湿周时该数值才适用于流量计算。没有给出角色或存在多解时保持 `confirmation_required`，不根据面序或面积大小猜测进出口。

## 多腔与分离实体的指定位置提取

~~~text
omp-fluent geometry-features HOUSING.step --sealed-cavity --cavity-point-m X Y Z --selectors PORTS.json --draft-project PROJECT
~~~

`X Y Z` 使用 OCCT 全局坐标系下的米，与 CAD 文件采用的长度单位分开。只有指定 `--sealed-cavity` 才接受该参数。选点须严格位于唯一内腔中，点到最近壁面的距离必须大于几何容差。没有给点时仍要求单实体、单内腔。选点只解决选腔问题，仍需明确指定边界条件。未指定角色或匹配不唯一时返回 `confirmation_required`。

1. 每个实体单独检查外壳包络体积减材料体积是否与其全部内腔的体积之和一致。逐腔复核包含、无材料交叠、内壳相互分离和与外壳分离。多实体还要求外壳包络互不接触。插入件、嵌套、相接或重叠的包络均拒绝。贯通流道的接触实体仍走单独的封盖流程。
2. 回执列出请求坐标、各内壳的实体、壳编号、体积与包含结果。源腔和草稿各自确认点在内部，分别记录壁面距离与容差。无法确认容差时拒绝。主进程检查点、命中数量、所选实体和壳编号、体积与间距，等体积不能互相替代。草稿名同时绑定源文件和选点摘要，不会覆盖另一选点的结果。
3. 本次复用首轮合成件，以单腔件和沿 x 方向平移 125、100、95 mm 的副本组成三种双实体，分别测试分离、相接和重叠。第一版的五份拒绝回执未带请求坐标，无法从单份回执分辨各次输入。复审还发现重读前的容差核验缺失。补充原始几何核验、局部壳号检查和请求回显后，在新项目中复测相同的 16 组参数，匹配与拒绝结论均未变。仅登记修复后的复测。见[逐项回执](phase9-cavity-point.json)。

|检查|实测|
|---|---|
|同一实体的两个独立内腔|分别导出 750 和 1,000 mm³。两个点到壁面的最小距离均为 2 mm|
|分离实体各含一个等体积内腔|各 21,000 mm³，重心 x 为 40 和 165 mm，点到壁面的最小距离均为 6 mm|
|单腔不传点|保留原行为，导出 21,000 mm³|
|多腔不传点，选点在壁面、容差内、材料、外部，或误填毫米数值|6 项均拒绝，未保留草稿|
|嵌件、贯通通道、无腔实体、接触或相交实体|5 项均拒绝，未保留草稿|

Gmsh 5.0.0 以毫米重载五份 STEP 草稿，逐件核对唯一实体、六个面、体积与重心，核对四个给定点的包含关系与最近面距离。FreeCAD 和 Gmsh 此处共用 OCCT 内核。样本只能验证矩形腔和本轮拒绝路径。曲面、多级装配和任意接触关系仍待验证。未晋级几何，未启动 Fluent，不计为独立实验或陌生算例。

本地复查包 `build/p9/phase9-cavity-point-final.zip` 包含 33 份文件，逐件重读验证。SHA-256 为 `4c566d5957dbd5ca9a410a54f4e1ccc3e1ee58207ad80c76515537519b84439e`。

## 实机结果

|合成件|预期|复核|
|---|---|---|
|矩形流道 STP、同形 IGES、单腔 STEP|每件 21,000 mm³，端口 20 × 15 mm|三者均匹配。每端周长 70 mm，水力直径约 17.143 mm。缝合和提腔的两份 STEP 草稿均已重读|
|矩形三通 STEP|15,000 mm³，两个 15 × 10 mm 主端口，一个 12 × 10 mm 支路|三个端口按独立位置、法向与面积约束一一匹配。主端口水力直径 12 mm，支路约 10.909 mm|
|单张 IGES 平面|不能构成封闭体|拦截|
|两个分离实体|不能作为单一流体域|拦截|
|贯通孔、两个封闭内腔、内腔带独立嵌件|无法确认唯一封闭空腔|三件均拦截|

## 从材料实体提取贯通流道

~~~text
omp-fluent geometry-features HOUSING.step --through-passage
omp-fluent geometry-features HOUSING.step --through-passage --selectors PORTS.json --draft-project PROJECT
~~~

第一条命令只列出开口供核对，角色未确认时返回 `confirmation_required`。第二条在全部开口一一绑定且重读通过后写出草稿。STEP 导出可能改变面序，发布草稿时去除面号约束后仍须唯一匹配同一开口，可组合使用 SI 坐标、法向与面积。不得把实体外壁指定为入口，剩余未指认开口不自动归类为墙或出口。不能同时选择 `--sealed-cavity`。

1. 先检查每个材料实体的有效性、闭合和正体积。多个实体必须无体积交叠且能连成一个实体，融合前后总体积须在相对误差 10⁻⁹ 内一致。存在分离间隙、额外闭腔或嵌件时拦截。
2. 以平面内环生成候选封盖，对外部包围体减去材料后的空间做布尔分割。用包围体内且远离材料的探针辨认外部空间。贯通侧孔和突扩流道可能在管内形成额外内环。两侧都连着内部区域的截面从封盖集合移除，再次分割。
3. 只接受唯一的有界流体实体，检查外部、内部与材料体积闭合。对每个流体面复核与材料的接触面积，逐个盖面核对重心、面积、几何交集、方向和唯一性。重读草稿后重新计算端口对应。主进程复核体积、开口数、壁面积和角色覆盖。

### 第二轮实机回归

[13 项贯通流道检查](phase9-passage-receipt.json)含 6 个匹配、6 个拒绝和 1 个待确认。另用新读取器重放首轮 9 件，完整回执 SHA-256 与首轮一致。两轮共用的测试文件不增加陌生几何数量。

|模型|结果|
|---|---|
|矩形贯通流道|30,000 mm³，两个开口|
|三通和绕任意轴旋转 37° 的同一三通|各 18,000 mm³，三个开口一一匹配|
|圆管、两件贴合装配、同轴突扩|依次匹配两个开口。突扩的内部台阶未被封堵|
|额外侧孔|识别三个开口，仅给定两个角色时清空绑定，不发布草稿|
|盲孔、两条互不连通的通道、额外盲腔、分离装配、重叠装配、闭腔误作通道|分别拦截，保留诊断原因|

六份 STEP 草稿均已在新的 FreeCAD 进程中重新读入。所有体积与解析参考值的相对差小于 10⁻⁸。实际工业装配树、非平面口缘、需增删材料的缝隙修复和不同网格路线的可用性仍待验证。上述计数不支持对工业 CAD 总体成功率作推断。

## 已确认流域的离线四面体预检

适用于一次选择一个贯通流道或封闭腔体。可保留连体支撑、内壳和独立障碍。开口须为可唯一确定的平面盖。材料实体、单口袋、泄漏、歧义和未能证明的曲面均阻断。此路径只调用无界面 FreeCADCmd 和隔离的 Gmsh Python，支持的面为平面、圆柱面和球面。没有兼容方法时停止。

### 从登记输入构造选择

以下示例使用 PowerShell 7。先给 `$Stock` 赋值为原材料 STEP 的绝对路径。配置文件可写 `freecad_exe = 'D:/software/FreeCAD/bin/FreeCADCmd.exe'`，按需加 `gmsh_python = '.../python.exe'` 指向能加载本包、Gmsh、NumPy 和 SciPy 的 Python。通过 `$env:OMP_FLUENT_CONFIG` 指定文件，或逐次使用 `--config-path`。默认使用 PATH 上的 freecadcmd 和当前 Python。

~~~powershell
$Root = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString("N"))
$P = (omp-fluent init-project $Root sample | ConvertFrom-Json).project_dir
$Entry = omp-fluent register-input $P --category geometry --file $Stock --name stock.step | ConvertFrom-Json
$Step = Join-Path $P $Entry.rel_path
$Found = omp-fluent geometry-features $Step --domain-candidates | ConvertFrom-Json
$Found.candidates | Select-Object candidate_id,kind,volume_m3,centroid_m,opening_count
~~~

发现时尚未提供角色，`confirmation_required`（退出 2）表示仍需明确选择。遇到 `blocked` 或 `unavailable` 先排查 `reason`。从 `candidates` 中核对目标的全局位置、类型和体积，勿使用 `source_bodies`。下例由用户指定候选与开口，不推断流向。

~~~powershell
$Id = Read-Host '输入确认的 candidate_id'
$C = @($Found.candidates | Where-Object candidate_id -eq $Id)
if ($C.Count -ne 1) { throw '需要唯一候选' }
$C = $C[0]
$C.openings | Select-Object id,centroid_m,outward_normal,area_m2
$C.obstacles | Select-Object material,centroid_m,sources,area_m2
$S = @{
  source_sha256=$C.source_sha256
  candidate_id=$C.candidate_id
  kind=$C.kind
  candidate_point_m=$C.witness.point_m
  fluid='channel'
  wall='housing'
  ports=@{}
  obstacles=@{}
}
foreach ($F in $C.openings) {
  $Name = Read-Host "确认开口 $($F.id) 的区名"
  $Type = Read-Host '输入边界类型'
  $S.ports.Add($Name, @{type=$Type; selector=@{centroid_m=$F.centroid_m; normal=$F.outward_normal}})
}
foreach ($O in $C.obstacles) {
  $S.obstacles.Add([string]$O.material, (Read-Host "确认障碍 $($O.material) 的壁面区名"))
}
$S | ConvertTo-Json -Depth 12 | Set-Content -Encoding utf8NoBOM (Join-Path $P selection.json)
$D = omp-fluent domain-draft $Step --project $P --selection selection.json | ConvertFrom-Json
if ($D.status -ne 'draft_created') { throw $D.reason }
$Folder = Join-Path $P $D.directory
~~~

选择对象的八个字段均必填。保留原 SHA、候选 ID、`through_passage` 或 `sealed_cavity`、全局米制严格内点。每个开口一个角色，值例如 `{"type":"velocity-inlet","selector":{"centroid_m":[0,0.03,0.02],"normal":[-1,0,0]}}`。可组合 `centroid_m`、单位外法向 `normal`、`area_m2` 和 `surface`。去掉可选的 `id` 后仍须联立唯一匹配。类型限 `velocity-inlet`、`mass-flow-inlet`、`pressure-inlet`、`pressure-outlet`、`wall`。独立障碍按材料编号字符串映射到各自区名，例如 `{"2":"baffle_a","3":"baffle_b"}`。闭腔的 `ports` 和无障碍时的 `obstacles` 用空对象。区名首字符为 ASCII 字母，其后只含 ASCII 字母、数字、下划线和连字符，总长最多 63，忽略大小写后唯一。保留 interior、default、default-interior、solid。严禁重复 JSON 字段和非有限数。

### 人工签核和正式晋级

`work/geometry/<id>/domain.step` 明确为 mm。对照原图、`domain-evidence.json` 中的 `mapping`、原生候选与 `dimension-check.json` 的 `measurements`（全局 SI）核对流体空间、开口朝向、障碍来源、体积、内点和区名。检查版本 1 的 `draft_sha256`、`evidence_sha256`、`mapping_sha256`、`source`、`units`、`selection` 和 `ai_check.status="verified"`。机器只写 `"human_signoff":{"approved":false}`。审核人同意后亲自将该对象改为 `{"approved":true,"reviewer":"审核人实际姓名"}`，替换示例姓名，保留其他字段及数值精度。不同意则停止。

~~~powershell
omp-fluent promote-geometry $P (Join-Path $Folder domain.step) --dim-check (Join-Path $Folder dimension-check.json) --operator (Read-Host '实际晋级操作人') --name fluid-v1.step
~~~

晋级后保持项目位置、登记输入、选择文件、草稿及签核原件不变。角色、单位、候选或依据改变须重新出草稿、审核并用新版本名晋级。仅调整合法网格尺寸可复用同一签核。新命令的 STEP、选择和配方路径可用项目内绝对路径或相对项目根的路径。`--geometry`、`--verify` 只用相对项目根的路径。

### 两种配方和复核

~~~powershell
'{"mode":"auto"}' | Set-Content -Encoding utf8NoBOM (Join-Path $P auto.json)
'{"mode":"explicit","size_m":0.002,"min_size_m":0.0001,"max_size_m":0.003,"max_cells":150000,"max_total_cells":250000,"timeout_s":150}' | Set-Content -Encoding utf8NoBOM (Join-Path $P custom.json)
$R = omp-fluent domain-mesh-precheck $P --geometry inputs/geometry/fluid-v1.step --recipe auto.json | ConvertFrom-Json
if ($R.status -ne 'precheck_passed') { throw $R.reason }
omp-fluent domain-mesh-precheck $P --verify $R.directory
~~~

显式模式把最后建网命令的 `auto.json` 换为适合该实体的 `custom.json`。仅 explicit 要求 `size_m`。两模式均接受示例中的五个可选正数限额。以包围盒对角线 D 计，默认尺寸区间为 [D/10000, D/2]，自定上界不得超过 D。自动尺寸取体积立方根除以 12、两倍体积除以壁面积、各口水力直径除以 8、曲率圆周长除以 36 和尺寸上界的最小值。水力直径为四倍开口面积除以周长。圆口至少 32 段。低于下界或估算超预算即停止。每次最多 200000 个四面体，两次累计最多 350000，单次最长 180 秒，全程最多 600 秒，Gmsh 单线程。项目资源限制更严时从严。仅离散或形状质量不达标时允许一次将尺寸乘 0.7 的返修。失败查看 `reason`、`attempts`，隔离的 `.rejected-*` 目录不得用作交付。

每次成功独立发布到 `work/mesh-precheck/<id>/`。查看 request、geometry-binding、route、readback、quality 和 manifest 的 JSON 文件。复核会重新校验签核链、摘要、OCC 对应及磁盘 `volume.msh` 的单元、面向、分区、空间与质量。单元有向体积须为正，面积向量闭合相对残差 ≤ 1e-7。平面域体积及多边形口面积相对误差 ≤ 1e-6，曲面域体积和曲线口面积 ≤ 1%，各壁面区面积 ≤ 2%。外接球形状质量最小值 ≥ 0.03，全体四面体不加权线性 P05 ≥ 0.25。此指标不能代替 Fluent 正交、偏斜或近壁检查。

成功退出 0，阻断退出 2。`external_mesh_import` 给出后续登记所需的米制 ASCII 文件路径、SHA、维数、拓扑、实际单元数和区表。离线机械 PASS 保持 `mesh_qualified=false`、`solver_ready=false`、`physical_verdict="UNKNOWN"`、`requires_native_mesh_check=true`。本命令不启动 Fluent、不创建 Run、不写正式网格输入。
