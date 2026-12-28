# 第八阶段 · 三组局部速度实验元数据筛查

[第六版登记](../../benchmarks/holdouts/phase8-r6.json)的 SHA-256 为 `5590a9b0197ba00a8bad64452a781c8f0a9f50fc49fd96ddd876f09db31d504d`。在第五版的 8 个来源外增加 3 个候选。保留全部原始工况、缺口和门槛。以下只列可以用来确定工况或测量方式的公开信息。此次没有读取评分站的观测值、下载评分表、指定实验验收容差或提交首轮预测。

|来源|可用于规划的信息|封存前需要核实的内容|
|---|---|---|
|[Hurnik 等侧送风实验](https://doi.org/10.1016/j.dib.2015.07.035) · [输入隔离协议](../../benchmarks/holdouts/hurnik_room-protocol.json)|三维等温侧向射流。按原型计的房间为 6 × 6 × 3 m，送风口为 0.144 × 0.096 m，供气速度 5.16 m/s。缩尺模型为 1∶5。|复核原型尺度、排风口高程、物性、湍流入口和坐标映射。两正交平面的激光多普勒测速（LDA）轴向平均量还要确认测量体积、驻留时间加权和不确定度。|
|[Utah State University 三并联通道](https://digitalcommons.usu.edu/all_datasets/126/) · [输入隔离协议](../../benchmarks/holdouts/usu_parallel-protocol.json)|目录分列实测几何、补连点、STEP、环境条件和通道出口的三分量立体粒子图像测速（PIV）。|未确认 `dP37_CCC` 是否等温。须确认壁面、出口、物性、测量体积和坐标变换。目录说明中 CSV 和实际附件 XLSX 的对应关系待核。README 下载返回 403。|
|[Texas A&M 单射流](https://cht.tamu.edu/research/vv-benchmark-problem-2-single-jet-computational-fluid-dynamics-cfd-numeric-model-validation/) · [ASME 协议表 1](https://event.asme.org/Events/media/library/resources/v-v/VV-Benchmrk-No-2-Description-Updated-9-9-19.pdf#page=7) · [输入隔离协议](../../benchmarks/holdouts/tamu_jet-protocol.json)|先筛等温水第 4 组。喷口直径 19.05 mm，质量流量 0.158 kg/s，Re 10,622。19.74 °C 是表列共用入口均温。|冠部曲线、环形出口和入口湍流需要确认。须剔除近喷口与近壁测区的重复位置。名义轴对称工况不足以证明对非对称三维管网的适用性。|

## 测站隔离

- 侧送风的入口表单独保管。已换算到原型的数据不得再乘尺度比。候选评分表 `LDA&LVTA_results.xlsx` 整表留给保管方，先排除与入口重叠及由入口派生的点。[后续模拟的表 3](https://www.mdpi.com/1996-1073/17/5/1261)记录作者的计算设置，不能据此填补实验条件。
- 并联通道同一工况的 10 个混合区 PIV 文件按一组处理。入口场只允许从独立测站取得。工况等温性未证实前不进入本阶段求解。
- 单射流的协议含流线图。实现方只接收经保管人筛选的边界和几何信息。不能用近喷口的评分场反推入口。

上述三组均须先确认速度分量、时空平均和仪器误差定义，冻结独立工程容差和输入站排除清单，再由保管人封存评分文件。没有一组可代替管网 B 或 C 的同构型实验。登记复查为正式封存 0/6、独立实验对照 0/3、首轮通过率未定义。

## 第七版登记的入口复算

2026-12-28。保留第六版。新增[第七版登记](../../benchmarks/holdouts/phase8-r7.json)及[侧送风入口协议](../../benchmarks/holdouts/hurnik_room-v2-protocol.json)。核对 [Hurnik 等实验方法 §1.1、1.3、1.5](https://pmc.ncbi.nlm.nih.gov/articles/PMC4589826/)及[作者提供的入口工作簿](https://pmc-oa-opendata.s3.amazonaws.com/PMC4589826.1/mmc1.xlsx)。工作簿为 5,865,325 字节，SHA-256 为 `5c994a7ba60f5e7c0b3bd2072deaa2c74d88c7513bf2ed2c14e38ff2bbac2c66`。未读取评分工作簿的测量值。原始工作簿不随仓库分发。

[只读复算工具](../../scripts/audit_inlet_survey.py)先核对外部登记摘要，再逐层核对协议和工作簿。按协议确定两张表，通过工作簿关系解析工作表编号。只读指定数值和缓存，拒绝用公式充当原始测量，未调用 Excel 或重算外链。文件名按下载后的路径替换。

```powershell
python scripts/audit_inlet_survey.py benchmarks/holdouts/phase8-r7.json `
  --plan-sha256 30936aab36534d3f8bbd508a93f3cf03be601e26df71af341e82f6349514d21b `
  --source hurnik_room --protocol benchmarks/holdouts/hurnik_room-v2-protocol.json `
  --workbook mmc1.xlsx
```

|原型站位|复算方法|输入诊断结果|
|---|---|---|
|x = 0.0125 m，`Pitot tube`|核对 B6:G101 的顺序、坐标、速度、面积权重与加权贡献。60 个内部点各取 0.0125² m²，36 个周边点等分余下面积，含四角。独立复算并核对 H6。|截面 0.013824 m²，加权均速 5.16021844 m/s，按喷口面积折算 0.07133486 m³/s。|
|x = 0.145 m，`LDA 1.1De`|逐块核对 19 × 22 个点的 z 和局部 y 坐标、两分量均速和两分量脉动标准差。复算 I15:T21、K62:R66、K85:R89 的均值并核对 J3、J4、J5、M4、M5。|核心均速 5.16385952 m/s，两个标准差均值 0.180555 和 0.223690 m/s。按两个横向方差相等估算核心 k = 0.06633727 m²/s²，湍流强度 4.07248%。|

已按原型尺度读取，不再按模型比例换算。皮托管测点的扩展不确定度 0.5% 不能用于 LDA 评分。第二站的核心估计无法确定整个送风口的湍流场或耗散尺度。工作簿中的喷嘴上游静压不能直接施加到送风口，实验室与房间等压也不能确定排口静压。排口准确位置与边界、局部纵坐标原点、测量体积和逐点误差仍需核实。

[测站隔离](../../src/omp_platform/eval/holdout.py)在所有算例申报的输入站之外，合并每个来源的 `excluded_input_station_sha256s`。即使来源尚未关联算例，任何计分目标或仪器也不得复用这份清单中的身份。当前两站的身份按来源键与原型 x 坐标生成，整个截面及派生量共用同一标识。别名、另一工况和测量体积是否重叠仍须保管人核查。该方法只适用于每个来源键绑定单一工况与坐标系的登记。

登记来源仍为 11 组。正式盲测 0/6，独立实验对照 0/3，首轮通过率未定义。复算成功仅表明输入数据与指定处理方法相符，物理结论维持 `UNKNOWN`。
