# 第八阶段 · TAMU 单射流实验输入复核

[第八版登记](../../benchmarks/holdouts/phase8-r8.json)仅更新 `tamu_jet` 的第 4 组等温水实验。另 11 个来源、两个回归算例及覆盖门槛沿用[第七版](../../benchmarks/holdouts/phase8-r7.json)。本次核对补齐了雷诺数定义、喷口坐标和部分几何标注。环隙尺寸仍有出入，入口湍流和测量不确定度尚未核实，**该组仍为候选**。

## 来源与摘要

[Texas A&M 实验主页](https://cht.tamu.edu/research/vv-benchmark-problem-2-single-jet-computational-fluid-dynamics-cfd-numeric-model-validation/)列出实验与文献。下表的 PDF 是 ASME 公开方法协议，包含流场图，保管人应只向实现方提供筛选后的输入。仓库不分发原始 PDF、工作簿或测量场。

|文件|SHA-256|
|---|---|
|[ASME 协议，2,114,931 字节](https://event.asme.org/Events/media/library/resources/v-v/VV-Benchmrk-No-2-Description-Updated-9-9-19.pdf#page=4)|`87f018ac3b8635c46ad6b62dea0c7de3c1792cfd8e8fb45830af9eb852c92e5c`|
|[TAMU 输入协议第二版](../../benchmarks/holdouts/tamu_jet-v2-protocol.json)|`3ce5eeeb4cbf6ae91b97f4b64994d4006083fdc519f676006f7ba82404b757ca`|
|第七版登记|`59d5948e536b9028eec2b10ef2c86aac0f8acd04e44ed5f16ebdd1b96890c109`|
|第八版登记|`b4289f9e9cb4f376c2979d09d36af6a00f6daf5533912b165f887f4b372f4510`|

## 可以复核的实验输入

- [§II.1，第 4 页和第 5 页图 2 图注](https://event.asme.org/Events/media/library/resources/v-v/VV-Benchmrk-No-2-Description-Updated-9-9-19.pdf#page=4)说明系统是闭式水循环，变频离心泵供水，流量计监测，稳定流量为稳态判据。25 个通道仅开中央 C1。上腔为整体浇铸的透明亚克力。所有尺寸按 1∶16 试验台记录，不能再按原型放大。图 2 含流线，通道编号只取自图注。
- [§II.2，第 6 页图 3](https://event.asme.org/Events/media/library/resources/v-v/VV-Benchmrk-No-2-Description-Updated-9-9-19.pdf#page=6)标注喷口直径 19.05 mm，出口平面至冠顶高 196.85 mm。向下排水的环隙内外径分别为 370.1 和 408.18 mm。按径差折算单侧宽度为 19.04 mm，图上单列的径向尺寸为 19.05 mm。两者相差 0.01 mm，可能涉及舍入，尚无制造公差佐证。保留两组原标注。不得据示意图拟合冠部曲线或确定环形出口长度、过渡和截断位置。
- [§III，第 7 页表 1](https://event.asme.org/Events/media/library/resources/v-v/VV-Benchmrk-No-2-Description-Updated-9-9-19.pdf#page=7)列出第 4 组质量流量 0.158 kg/s 和 Re 10,622。19.74 °C 为表中共用入口均温。§II.1 定义 `Re = Vavg Dj / ν`，`Vavg` 是上腔入口截面平均流速，`ν` 取入口均温下水的运动黏度。

据表列圆整值，`A = π Dj² / 4` 约为 0.000285022957 m²，质量通量 `G = ṁ / A` 约为 554.341312 kg/(m²·s)。由 `G Dj / Re` 反推的动力黏度约为 0.000994182075 Pa·s，仅用于检查量纲与输入是否相容。复算保留位数便于回归，不代表仪器精度。仍须独立核实水的物性、工况误差、上游发展段、入口剖面、湍流和出口压力处理。

## 输入站与评分场隔离

图 3 和 §II.2 定义喷口出口中心为原点，x 横向，y 轴向向上。入口是 **y = 0** 的喷口截面。若把 x 当轴向，误排的将是整条中心线。按协议中 `partition.excluded_input_station_keys` 的顺序，将每个键的 ASCII 字节取 SHA-256，写入登记的 `excluded_input_station_sha256s`。

|键|排除范围|
|---|---|
|`tamu_jet/y_m/0x0.0p+0`|喷口出口整个截面及其平均量。坐标为米制正零的 `float.hex()`。|
|`tamu_jet/supply_flowmeter`|循环流量计和由它导出的量。|
|`tamu_jet/inlet_temperature`|表列共用入口温度记录及派生量。|

后两项是保守预留的输入标识，仪器实体位置尚未核定。保管人仍需核对别名、跨工况复用和测量体积交集。与第七版的两处侧送风输入合计，五项标识均接受[登记校验](../../src/omp_platform/eval/holdout.py)的跨来源检查。

近入口和近冠壁的 PIV 测区宽 × 高分别为 100 × 170 mm 和 120 × 115 mm。两区均交保管人保留，不得用近入口测区拟合边界。视场尺寸不足以定位每个采样体积。须先确认坐标变换、速度分量、时空平均、遮挡和逐分量测量误差，再排除输入交集、去重跨区观测，独立冻结工程容差并封存参考数据。

[USU 三通道实验目录的 Methodology 和 Comments](https://digitalcommons.usu.edu/all_datasets/126/)说明了工况命名和加热示例。此次未能取得 README，缺少对 `dP37_CCC` 等温条件的独立核实，维持原登记。

## 离线复查

在仓库的 Python 环境中执行以下命令。第一个命令核对登记摘要与状态。第二个命令还核对协议摘要、图纸尺寸差、输入复算和测站排除。模拟计分只用合成来源，测试直接计分与经仪器取压孔间接复用两种情形。外部 PDF 摘要需由保管人对原文件另行核验。

```powershell
python scripts/assess_holdout.py benchmarks/holdouts/phase8-r8.json --plan-sha256 b4289f9e9cb4f376c2979d09d36af6a00f6daf5533912b165f887f4b372f4510
python -m unittest discover -s tests -p "test_phase8_experiment_inputs.py" -v
```

复查结果为 12 个候选来源，正式盲测 0/6，独立实验对照 0/3，首轮通过率未定义，物理结论为 `UNKNOWN`。本次未打开评分工作簿、未提交预测，也未签发物理裁决。
