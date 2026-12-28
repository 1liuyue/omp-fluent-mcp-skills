# 第八阶段 · 三组局部速度实验元数据筛查

[第六版登记](../../benchmarks/holdouts/phase8-r6.json)的 SHA-256 为 `406f4347b10d9c7bef0a1b160dc019edef5505ed71980f08c262b3b6c88a49f0`。在第五版的 9 个来源外增加 3 个候选。保留全部原始工况、缺口和门槛。以下只列可以用来确定工况或测量方式的公开信息。此次没有读取评分站的观测值、下载评分表、指定实验验收容差或提交首轮预测。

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
