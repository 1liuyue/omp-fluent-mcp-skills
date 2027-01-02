# 按任务分流

新建热点与重建方法任务先使用[问题声明和完整示例](analysis.md)。下面的宏和手工组图用于已有任务、指定槽位及其他图种。冻结过的任务通过合法修订或新的 Study 声明迁移，保留原观察量、单位、区域和测线。

## 只审图

只读原文件和指定的关联证据。先记录图号、目标栏宽和图的用途。清单和单图分开审计，再看最终文件。按“影响结论、影响可读性、待作者确认”分组，给出面板位置、可重复证据和修改建议。不要重跑、转层、覆盖或静默改图。

## 独立出图

1. 先列出问题、作比较的对象、保持不变的条件、观察量、单位和支持该结论的原始证据。缺关键参考状态时只追问影响结论的项。禁止搜索无关项目。
2. 优先选已核验的终解对或 Run。已有表、日志就保留列名、原时钟和缺口。只有图片时只能讨论可见内容。必要时先按 `fluent-data-offline` 核一组极值和代表点。
3. 在数据共同上级的可写位置放任务 JSON。只引用显式路径。用 `render --check` 审核每个源的定位、单位、范围、数量、时间和哈希，确认宏输入顺序、平面交集、相和分区。预检通过后在 Run 外新目录出图。
4. 先核定量 CSV 和原始单元图，再看连续场显示、配色和版式。多图共用方向、单位、相同物理范围与必要的色标。依次打开最终格式，附配方、清单、图注和未完成的检查项。不能将独立输出登记成受控成果。
5. 重排时从配方取 `request`，在原任务 JSON 所在目录另存任务，核对 `sources` 文件摘要并换输出目录。动画应复用完整批次，以重建整批色标。不要把清单或整份配方当作任务。

## 受控补图和研究报告

先查 `run_status` 与 `case_inspect(run_dir=..., verify_hashes=True)`，再核对冻结的 `figures`、已登记终解、旧发布组、权限、锁与未决事务。在 L5 调 `figure_render(run_dir=..., figure_id=...)`，一次发布整组。返回的 `rendered_figures` 应覆盖每项独立 ID。后端按任务明确指定 `auto`、`pyvista` 或 `paraview`。指定后端不可用要保留失败证据。只在允许按序选路时使用 `backend_order`，例如 `["paraview","pyvista","matplotlib"]`，与显式指定单一后端互斥。只跳过探测为不可用的候选，实际渲染或质检失败不自动换后端。

研究图只按用户给出的控制 Run 和研究点生成。核实可比点、缺失点、筛除依据、分母和工况。研究命令会更新报告和图表。仅审图、只读复算或只需一张独立图时不要执行该命令。

## 从校样到受控交付

用下文后二例的单 Run 任务作为 `job`，将来源中的 `case` 删除，改为 `"run":"."`。将其放入 `figures` 数组内的对象，与 `figure_id` 同级的是 `job`、可选的 `backend`。来源根名和面板的 `run_id` 均为 `self`。三维测面在每个 CFF 来源显式给出 `origin_m` 与 `normal`。两个测面可用相同的宏，各有独立 ID。不得嵌入外部数组、参考曲线、路径或用已有图片替换终解字段。

跨 Run 对照使用首例。在 Study 的 `figures` 内同样登记 `figure_id` 与 `job`。把各来源的 `case` 改为 `"run":"."`。示例中的 a、b 要换成实际冻结研究点名。每个点须具备能复核的终解及合格证据。控制 Run 单独的终解不能覆盖其他点。

修订通过原入口 `figure_render` 的 `revision` 参数提交。填写 `parent` 为上一版完整 `publication_id`，初版没有发布组时填 null。附非空 `reason`、本版完整 `figures`、按字典顺序列出的同 ID 替换项 `replace`、撤销项 `withdraw`。空清单可省略后两项。调用的 `figure_id` 必须属于新版。并发时核对父版本后重做修订。核查返回的报告、图件、图注与 CSV，确认 `inspect-artifacts --verify-hashes` 的交付状态。仅改后处理，不动快照与终解。历史版本通过 `omp_platform.viz.controlled.read_figure_revision(store, publication_id)` 校验登记和文件字节。

## 可预检的二维示例

下列坐标对应测试用单位方格，任务文件与 `flow.cas.h5` 和配对 DAT 放在同一目录，双方案则放在其下的 a 和 b 文件夹。实际使用按原始网格更换坐标、字段、区域、速度标尺和数据路径。第一例的两个区域共边，固体只参与温度统计。第三例只有在能证实连续性时才插值，核对诊断中的降级原因。

### 同尺度温度对照

```json
{"sources":{"a":{"plane":{"kind":"cff","case":"a/flow.cas.h5","coord_unit":"m","zones":["volume","solid"],"output_unit":"degC"}},"b":{"plane":{"kind":"cff","case":"b/flow.cas.h5","coord_unit":"m","zones":["volume","solid"],"output_unit":"degC"}}},"vizspec":{"layout":{"rows":3,"cols":2,"width_pt":510,"height_pt":590,"gap_pt":18,"margins_pt":14},"panels":[{"panel_id":"a0","renderer_id":"contour_2d","slot":{"row":0,"col":0},"sources":[{"run_id":"a","observation_id":"plane","field_id":"temperature","unit":"degC"}],"title":"A overview","style":{"locator_m":[0,2,0,2]},"colorbar_group":"t"},
{"panel_id":"a1","renderer_id":"contour_2d","slot":{"row":1,"col":0},"sources":[{"run_id":"a","observation_id":"plane","field_id":"temperature","unit":"degC"}],"title":"A detail","style":{"window_m":[0,2,0,2],"profile_m":[0,1.5,2,1.5]},"colorbar_group":"t"},
{"panel_id":"a2","renderer_id":"cell_profile","slot":{"row":2,"col":0},"sources":[{"run_id":"a","observation_id":"plane","field_id":"temperature","unit":"degC"}],"title":"A profile","style":{"profile_m":[0,1.5,2,1.5]}},
{"panel_id":"b0","renderer_id":"contour_2d","slot":{"row":0,"col":1},"sources":[{"run_id":"b","observation_id":"plane","field_id":"temperature","unit":"degC"}],"title":"B overview","style":{"locator_m":[0,2,0,2]},"colorbar_group":"t"},
{"panel_id":"b1","renderer_id":"contour_2d","slot":{"row":1,"col":1},"sources":[{"run_id":"b","observation_id":"plane","field_id":"temperature","unit":"degC"}],"title":"B detail","style":{"window_m":[0,2,0,2],"profile_m":[0,1.5,2,1.5]},"colorbar_group":"t"},
{"panel_id":"b2","renderer_id":"cell_profile","slot":{"row":2,"col":1},"sources":[{"run_id":"b","observation_id":"plane","field_id":"temperature","unit":"degC"}],"title":"B profile","style":{"profile_m":[0,1.5,2,1.5]}}],"colorbar_groups":[{"group_id":"t","colormap":"inferno","unit":"degC"}]},"publication":{"preset":"sci-double-col","journal":"jfm"}}
```

### 定位、速度与矢量

```json
{"sources":{"self":{"plane":{"kind":"cff","case":"flow.cas.h5","coord_unit":"m","zone":"volume"}}},"vizspec":{"layout":{"rows":2,"cols":2,"width_pt":510,"height_pt":420,"gap_pt":18,"margins_pt":14},"panels":[{"panel_id":"view0","renderer_id":"contour_2d","slot":{"row":0,"col":0},"title":"Location","sources":[{"run_id":"self","observation_id":"plane","field_id":"speed","unit":"m/s"}],"style":{"locator_m":[0,2,0,1.25]},"colorbar_group":"v"},
{"panel_id":"view1","renderer_id":"contour_2d","slot":{"row":0,"col":1},"title":"Detail","sources":[{"run_id":"self","observation_id":"plane","field_id":"speed","unit":"m/s"}],"style":{"profile_m":[0,0.5,2,0.5],"window_m":[0,2,0,1.25],"vectors":true,"reference_speed":5},"colorbar_group":"v"},
{"panel_id":"view2","renderer_id":"cell_profile","slot":{"row":1,"col":0,"colspan":2},"title":"Profile","sources":[{"run_id":"self","observation_id":"plane","field_id":"speed","unit":"m/s"}],"style":{"profile_m":[0,0.5,2,0.5]}}],"colorbar_groups":[{"group_id":"v","unit":"m/s","colormap":"viridis"}]},"publication":{"preset":"sci-double-col","journal":"jfm"}}
```

### 原值与插值对照

```json
{"sources":{"self":{"plane":{"kind":"cff","case":"flow.cas.h5","coord_unit":"m","zone":"volume"}}},"vizspec":{"layout":{"rows":2,"cols":2,"width_pt":510,"height_pt":420,"gap_pt":18,"margins_pt":14},"panels":[{"panel_id":"view0","renderer_id":"contour_2d","slot":{"row":0,"col":0},"title":"Cells","sources":[{"run_id":"self","observation_id":"plane","field_id":"speed","unit":"m/s"}],"style":{"display":"cell","profile_m":[0,0.5,2,0.5],"window_m":[0,2,0,1.25]},"colorbar_group":"v"},
{"panel_id":"view1","renderer_id":"contour_2d","slot":{"row":0,"col":1},"title":"Detail","sources":[{"run_id":"self","observation_id":"plane","field_id":"speed","unit":"m/s"}],"style":{"profile_m":[0,0.5,2,0.5],"window_m":[0,2,0,1.25],"display":"smooth"},"colorbar_group":"v"},
{"panel_id":"view2","renderer_id":"cell_profile","slot":{"row":1,"col":0,"colspan":2},"title":"Profile","sources":[{"run_id":"self","observation_id":"plane","field_id":"speed","unit":"m/s"}],"style":{"profile_m":[0,0.5,2,0.5]}}],"colorbar_groups":[{"group_id":"v","unit":"m/s","colormap":"viridis"}]},"publication":{"preset":"sci-double-col","journal":"jfm","purpose":"interpolation","composition":"adaptive"}}
```

## 迁移核对表

| 入口 | 新执行依据 | 回归依据 |
|---|---|---|
| 历史温度或速度场、定位截面、分支组、壁面 y⁺、终态诊断 | `legacy_plan` 转换已有语义，无法确定的自定义布局需显式声明 | `test_publication`、`test_pub_figures` |
| 宏、自由组合和同宏多切面 | `FigureSpec.job` 或独立 VizSpec，按图件 ID 逐一核对 | `test_figure_intents`、`test_journal_figure` |
| Study 多点 | 已核验成员与声明的测面，研究发布组重检来源 | `test_pub_figures`、`test_figure_intents` |
| 独立 CSV、批量、动画 | 预检全部输入，锁定比较范围，失败批次保留明细 | `test_journal_figure`、`test_v5_vizspec_and_paraview` |

### 声明目标和拆图

在原任务的 `publication` 中增添选项。沿用独立 CLI、受控 job 和 Study 的来源规则。显式槽位默认保留。可重排时选 `"composition":"adaptive"`，有高度上限且允许拆分时加 `"allow_split":true`。超高后按完整行拆分，首张保留图件 ID，后续各张以 `.part-2` 等标识。审查时查配方的 `sheets`，关联原始 panel_id、图注与清单。缺少任一分张都不能交付。

同温度窗口对照可在两组温度图上共用色标、测线、窗口和 `mark_peak`，各自加相同测线的 `cell_profile`。设置 `"purpose":"hotspots"`。例如 `"distribution_regions":["solid"]` 会按实际名为 solid 的选区输出分布，需替换为已核对的区域名。新统计表随同一发布组入账。只有可核验的部件、材料与测面才给出共同域。保留旧任务的采样和物理含义，历史清单只按原有证据范围复核。
