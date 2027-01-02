# Phase 10 · Fluent 24.2 SP0 原生网格资格

本流程只接受 B13 的单流体域、一阶四面体 SI 网格。资格属于具体 Run，B13 预检文件保持原样。即使网格合格，结果仍为 `solver_ready=false`、`physical_verdict="UNKNOWN"`。不初始化流场，不读写求解数据，不迭代，不审批物理门禁。

## 准备交接

先按 [Phase 9](phase9-cad-domains.md) 生成并复验预检目录。保留原材料、签核、晋级文件、选择、成功网格及失败候选。使用对应的 v4 `project.json`，提前登记任务说明。CLI 不代填材料、物性或边界值，也不覆盖项目规格。合成测试中的签核仅限测试进程新建的几何。

- `source` 取 `kind="mesh"`、`dimension=3`、`coord_unit="m"`、`rel_path="inputs/geometry/volume.msh"`，`sha256` 和 `cell_count` 来自 `external_mesh_import`。
- `topology.regions` 只有一个流体区。逐区按签核映射填写 `zone` 和 `kind`，不为 `interior` 配置物理边界。
- `mesh_intent` 采用 `backend="external-import"` 和 `domain_extraction="direct_fluid"`。配方为 `method="external-mesh-import"`、`producer_tool="gmsh-occ-tet"`、`topology="tet"`、`profile="internal-steady-rans"`。设置足够的 `max_cells`，不配置 `scale_to_m` 或求解 `execution`。
- 在 `resources` 中明确核数、内存、墙钟时间及最小剩余磁盘。启动使用 3D 双精度单核。正式预检和实机过程沿用工作站槽、任务预算、只读锁与急停。使用已配置的允许根目录。

在仓库根运行。下例的 `$Project` 为项目绝对路径，`$Precheck` 是该项目相对路径 `work/mesh-precheck/<id>`。检查每次命令退出码，失败即停。

```powershell
omp-fluent profile verify
omp-fluent domain-mesh-precheck $Project --verify $Precheck
$handoff = omp-fluent domain-mesh-handoff $Project --verify $Precheck | ConvertFrom-Json
$run = $handoff.run_dir
$preview = omp-fluent mesh-build $run | ConvertFrom-Json
omp-fluent mesh-build $run --task-scope mesh --key import --preview-sha256 $preview.preview_sha256
omp-fluent domain-mesh-qualify $run
omp-fluent domain-mesh-qualify $run --verify-only
```

交接会重新执行 B13 验证，登记不可变网格与 `inputs/reference/domain-handoff.json`，将输入清单和 v4 快照绑定至 Run。已有同名文件仅可复用一致字节。更换来源应新建隔离项目，禁止覆盖旧输入。资格命令只针对已提交网格。首次执行启动新会话，已有冷重开证据时只复验。显式 `--verify-only` 和 MCP `mesh_audit(run_dir=...)` 均不启动 Fluent。发生漂移时先检查返回原因和原始文件，禁止编辑回执或降低档案门槛。

## 资格条件

下列条件必须同时成立。首次提交后，单独的 `handoff.verdict` 只能证明首次受控交接。应读取 `mesh_qualified` 和 `qualification` 中的复验结果。

1. 双签核、预检目录、历史候选、不可变输入清单和 Run 快照仍相符。
2. 正式 `mesh-build` 事务已提交，唯一选中 Case、质量报告及 Profile 摘要仍匹配。
3. 两次 `mesh.check` 和 `mesh.quality` 记录完整，三项原生标量范围与报告一致。正交质量至少 0.10，偏斜度至多 0.90。
4. 单元中心 `fields.field_data.scalar_fields.range("cell-volume", node_value=False)` 与唯一流体区全部 `SV_VOLUME` 双精度值的极值一致。原生与 CFF 最小体积为正，相对误差不超过 1e-6，非正数为零，显示值与实际末位舍入区间一致。
5. 初次会话的关闭回执和同一 Run 尝试的进程树记录匹配。所有 PID 及创建时间已证实退出。
6. 第二个进程树在首个尝试结束后启动，读取固定 SHA-256 的 Case，完成零初始化、零迭代检查并取得独立退出双证。
7. 两次正交质量、偏斜度绝对差不超过 1e-6。纵横比、体积、各区面积按较大绝对值归一的相对差不超过 1e-6。
8. ASCII 与 CFF 节点双射，逐三角面检查归属及相邻四面体，连通分量为一，无重复或缺面，闭合残差不超过 1e-7。独立复核总体积、面积、原生 `SV_AREA`、各区面积加权重心与端口外法向。重心容差为 1 nm 与包围盒对角线的 1e-7 倍二者取大，端口法向点积至少 0.999999。
9. RunStore 登记的冷重开证据与实际文件匹配，最终 `mesh_audit` 返回受控交接 `EVIDENCE-COMPLETE`。

首次证据在 `setup/mesh/external-mesh-import/<tx_id>/`，冷重开证据在 `setup/cold/<id>/`。两侧保留原生检查、质量报告、三键范围及独立的 `native-volume.json`。关闭、尝试身份和计量事实以 RunStore 为准。失败导入目录不能当成选中网格，未确认退出按原事务及资源对账规则处理。

## 自测

`python scripts/verify_domain_native.py --offline` 运行离线契约测试。缺少 v242 SDK 时跳过依赖真实生成类的夹具。实机需安装 FreeCADCmd、Gmsh 和 PyFluent，设置 `OMP_TEST_FREECADCMD` 指向可执行文件，运行 `python scripts/verify_domain_native.py --live`。仅在隔离工作树使用该命令。它执行独立许可探针，缺锁时在默认忽略路径生成本机锁，既有锁漂移则停止。许可探针独立计数，许可通过不会填充操作回执。

实机脚本在新临时目录构造矩形、圆柱、三通带障碍及尖角样例。三组正例按顺序各启动两次，另做一次真实质量拒绝和一次冷重开范围文件字节漂移。终端输出证据目录，按 `SHA256SUMS` 核对。复验原始 Run 应使用同级 `cases` 目录，归档副本的绝对路径绑定仍指向原始项目。
