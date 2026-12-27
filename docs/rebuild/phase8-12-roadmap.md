# 第八至十二阶段计划与验收记录

按 2026-12-27 更新的安排，先验证三维湍流的定量可靠性。第十、十二阶段暂缓。最终目标是把现有能力整合成可复现的仿真工作流。各阶段分开复审、提交和推送。

|阶段|工作内容|当前范围|
|---|---|---|
|八|三维湍流、网格与时间离散误差、统计收敛、独立实验|正在执行。见[三档网格](phase8-reliability-review.md)、[棱柱层连续性](phase8-prism-review.md)、[实算对照](phase8-control-review.md)、[同核时间步与分流比复查](phase8-time-response.md)及[能力和盲测回执](phase8-qualification-receipt.json)|
|九|工业几何自动化|[几何回归](phase9-cad-domains.md)已核对 STEP、STP、ASCII IGES、单一封闭内腔和非圆端口。[贯通流道](phase9-passage-receipt.json)覆盖平面封盖与接触实体。多级装配、复杂修复、局部加密和网格路线仍待验证。原始 CAD 保持只读|
|十|传热与共轭传热|暂缓。保留流固耦合、温变材料、自然和混合对流、接触热阻、辐射及温度、热流、换热系数与 Nu 独立验收|
|十一|高级模型逐项资格|[首轮资格审查](phase11-model-review.md)已核对二维与三维各 49 项登记，修复多区不完整回读。可压缩、燃烧和旋转组合仍缺独立实机核验，多相、离散相、非牛顿和动网格待分项建立资格|
|十二|自主仿真和科研交付|暂缓整合。目标从自然语言需求、几何与物理理解、方案、网格、求解诊断，贯通网格及时间步验证、独立参考、独立图件和复现报告|

## 2026-12-28 第九阶段几何回归

第八阶段实验和数值验收仍在进行。独立的几何检查有 4 件匹配、5 件按预期拦截。实机回执与草稿的本地复审包 `build/p9/phase9-cad-review.zip` SHA-256 为 `a0427f711dbd1ece3864db73a203f29776e1ae026c9747ac4b099ac925ae0268`。本轮 Suite A 五项通过，749 项单测中 748 项通过。唯一跳过的 `tests.test_p6_viz_and_demos.TestP6VizAndDemos.test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 已由 9 案专项演示覆盖，关闭跳过开关后单独复跑通过。整套回执 SHA-256 为 `151952626f74c834eb21c3a2f0dc054d9fce3cec736a515ba6f3f7acb9bc3883`。

贯通流道复查共 13 件，6 件匹配并通过 STEP 草稿重载，1 件因额外开口待确认，6 件拦截。与首轮有重用输入，不合并计作独立样本。55 份文件已逐项回读，本地 `build/p9/phase9-passage-review.zip` SHA-256 为 `a4383734cb12b9b3d79b0ae4a08bf700f73cc81cedc844ca7b15e2f456f0a1e3`。草稿未晋级。

### STEP 路线与局部加密

[两档网格复测](phase9-sizing.md)保留首轮失败及全部修复记录。四核分区核对通过，球内边长中位数比 2.486，远场分区中位数变化最大 1.91%。该项只覆盖直管转换前的混合网格。未增加盲测样本或流动验证数。Suite A 五项通过，801 项测试中 800 项直接通过，唯一跳过的重复演示已由专项演示覆盖并关闭跳过开关单独复跑通过。回执 SHA-256 为 `89a4735abb7532b8bdd8f194f5147c62fae1e14075404cd4b9b1448144d18f06`。

## 2026-12-28 第八阶段实算复审

**第八阶段仍未验收。** [冻结预览](phase8-reliability-receipt.json)中的 10 个作业全部有终态，[作业回执](phase8-queue-receipt.json)中 9 个完成，B 长窗在第 268 批因合计内存超过 6 GB 中断并确认回滚。49 笔事务中 48 笔提交、1 笔回滚，无未决事务，求解槽已释放。B 长窗中断前的记录不参与统计评分。五个完整瞬态作业的[配对分析](phase8-control-review.md)及四个稳态作业的[三档对照](phase8-steady-grid.md)分别保留。粗档复用已有的两个同网格归档。

|量|B|C|
|---|---:|---:|
|满足稳态联合停止的档数|0/3|1/3，仅中档|
|中细档压降终值最大相对差|12.014%|6.707%|
|中细档分流比终值最大相对差|24.444%|0.0320%|
|收紧内迭代残差阈值时 RMS 最大相对差|46.43%|22.92%|
|有充分证据的流动 GCI|0/12|0/8|

各端口终值的相对差只作诊断。粗档与中细档请求核数不同，且部分稳态场未收敛。已完成的 C 中档局部速度取值回归采用求解后选点，未计作盲测。六档近壁层、端口和终解均已从原始文件回放。新增四个稳态作业均使用单槽四核，外部合计采样 1,480 次，最高 RSS 4.495 GB，最低磁盘可用量 11.740 GB。未清除历史失败、恢复点或其他会话文件。

后续[稳态长窗复核与同核复算准备](phase8-iteration-study.md)已核对 B 的回流、守恒和出口稳定性，单独诊断 C 的连续性残差。C 三档新 Run 已在相同四核配置下冻结并预览，尚无新解。B 长窗须用新的资源估计和独立 Run。新的实验组须先补齐原始工况和误差定义，封存输入站与评分站。未对现有作业追加授权、修改锁定阈值或签发物理通过。

本机代码基线 `070b1ac` 执行 `python scripts/verify_release_gates.py --suite A --workers 2`，五道检查全部通过。734 项测试中 733 项通过，唯一跳过项为 `tests.test_p6_viz_and_demos.TestP6VizAndDemos.test_pyfluent_6_case_offline_demo_suite_executes_cleanly`，由专项门禁执行全部 9 个演示。关闭重复测试跳过开关后又单独运行该项并通过。本机 Suite A 回执 SHA-256 为 `1aef307a07e0ee617c35af95297221ac87eb3cd8ed1b559b3929420f4857971e`。Windows 与 Ubuntu 远端检查均已通过。

## 2026-12-28 第八阶段合成弯道回归

[三档斜置弯道](phase8-bend.md)均已完成四分区实机网格检查。几何体积细网格 GCI 为 0.00335269%。本机 37 份原始网格、核验结果、图件和检查记录封装在 `build/p8/phase8-bend-review.zip`，SHA-256 为 `a7b580029e0e8fcf9cfee243dc7bc18de9f2aa9079bed547c07a61426b027ae6`。Suite A 五项通过，单测 769 项中 768 项通过，重复演示测试 `test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 由九案专项覆盖，关闭跳过开关后单独复跑通过。Suite A 回执 SHA-256 为 `53f410e00275764e4adabc8ec8717001a5eda8ebe26650502e3c0fc6d7b0f62d`。本次补充的局部速度坐标投影只经合成场测试。

### 磁盘核验和终稿复绘

同网格参考逐档重放后，C 三档当时均可覆盖一次单独作业的逐批存盘估计。细档扣除 4.3 GB 保留量后另余约 1.47 GB。详见[二次核验](phase8-iteration-study.md)。[弯道终稿](phase8-bend.md)支持从三档模型和回执直接复绘，逐图核对字体、文字位置、像素和原始数据。全量复审五项通过，780 项测试中 779 项通过，专项重复的 `test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 跳过后单独复跑通过。回执 SHA-256 为 `2a73a258aef4451f10339caa4913ddc142bbd1b1a15d23f300d490680ca2da60`。

## 第八阶段验收口径

|项目|预登记目标|当前证据与缺口|
|---|---|---|
|陌生输入|至少 6 案、3 族、3 组同构型独立实验|候选 7 族，冻结 0 案，已对照 0 案、0 族、0 组。首轮比例未定义|
|空间离散|每案至少 3 档，主要工程量变化不超过 2%|B、C 各三档网格和终值均已复查。20 项流动 GCI 均缺少前置证据。须先控制初场、迭代、采样和时间步误差|
|壁面分辨率|首层厚度、总厚度、增长率、覆盖率及 y⁺ 联合核验|六档导出网格棱柱柱列完整，均已核对壁面 y⁺。C 中档建议保持 14 层，其他五档因未收敛拒绝给出调整方案|
|稳态与转换|先诊断守恒、局部回流和稳态振荡，再审瞬态接续|B 短窗存在局部回流警告。[三维稳态网格对照](phase8-steady-grid.md)单列迭代稳定性和 y⁺，不能代替瞬态统计|
|时间离散与统计|适用时至少 3 档步长，时间均值与脉动 RMS 变化均不超过 2%|两案已有三档归档。收紧残差后脉动差超限。C 单档长窗的分块与相关性误差均未通过|
|守恒|适用的定密度稳态工况质量不平衡不超过 0.1%|C 中档 0.0000104%，B 中档 0.117926% 超限。瞬态按输运、控制体储量及逐时回读另审|
|多核一致性|固定物理量和单档时间步，分别审均值及 RMS|B 请求核数对照在目标内，C 的 RMS 超限。单槽串行，按余量复核资源。详见[内存复核与 B 长窗回滚](phase8-worker-memory.md)|
|实验与交付|按实验不确定度确定物理容差。成功算例逐一交付独立投稿图件|压降、分流比、局部速度分别登记位置、单位和定义。有符号摩阻系数另列。通用 2% 数值门槛不能代替实验容差|
|回归与数据质量|全量回归，说明每项跳过。缺失数据误判通过为 0|缺少量、误差、单位、摘要或测点身份时拒绝评分。已发现问题保留首轮结果并另记复测|

### 几何输入预检

2026-12-28 复现了 STEP 文本检查的三类误判。原先缺少长度单位时仍可通过文本检查，产品名称或注释可能被当成单位和闭壳声明，注释或结尾标记也可能被当成文件头。修复后按声明读取跨行记录，跳过注释和标签，仅在转换单位声明中识别英寸和英尺名称。未确认单位返回 `UNKNOWN`，未结束记录拒绝通过。解析流的摘要须与复读一致，清理副本不得写入 `inputs`。

按各自锁定的输入清单回放 B、C 六个网格 Run 的 STEP 文件，均与原摘要相符，声明单位均为 mm。每份均有一个实体和一个闭壳声明。B 有 13 项 `ADVANCED_FACE`，C 有 11 项。此项仅核验文本声明，不能代替几何内核的闭合、拓扑及尺度检查。

### 候选资料

公开清单仅提供实验来源、测量定义和核验状态。协议摘要按公开协议文件计算。评分文件由保管人另行封存。每个实验组有独立的来源编号，测量文件、实验室、重复测点和雷诺数档均不能自动增加独立几何族数量。

- [后向台阶](https://tmbwg.github.io/turbmodels/backstep_val.html)优先核对 0° 顶壁工况。原表与整理表交叉核验了 20 个底壁有符号摩擦系数测点及逐点误差定义。需锁定有限宽度、侧壁与入口条件。[SSTm 页面](https://tmbwg.github.io/turbmodels/backstep_val_sst.html)给出数值基准设置，不能当成实测入口条件。
- [弱曲率矩形弯道与直方管](https://tmbwg.github.io/turbmodels/bradshaw.html)分别保留 F-0234 的触发装置、入口与不确定度缺口，以及 F-0111 的壁面方向、入口和误差定义缺口。弱曲率资料不支持直角弯头验收。
- [FDA 喷嘴](https://github.com/OSEL-DAM/CFD-and-Blood-Damage-Benchmarks/tree/76cdd3423845a398fc75f8121be4130caca4de90/Nozzle)两个方向、各三档雷诺数共六个数据包，同属一个几何族。待核列单位、重复试验身份、入口剖面和不确定度。

- [NASA F-0512 方截面弯道](https://www.nasa.gov/wp-content/uploads/2025/11/humphrey-0512.zip)按[保管人公开的协议](../../benchmarks/holdouts/humphrey-0512-protocol.json)登记为单一装置的单一工况。合成的[斜置矩形弯道](phase8-bend.md)仅供开发回归。独立评分仍缺入口条件、剖面映射、Re 定义与物性、出口条件、不确定度和测站隔离。协议摘要为 `ed4cd47343b6b3a61816284b311aab102b0f457c97081e589d48205117e2d124`。

- [PIROUETTE 七棒束 PIV 数据 V2](https://data.mendeley.com/datasets/tswmf437jy/2)列出三种构型的 STEP、STL 与 Parasolid 流体域和测量工作簿。按[公开候选协议](../../benchmarks/holdouts/pirouette_v3-protocol.json)仅关注 V3 等温内流。多个构型和测量平面不增加独立装置数。[作者论文](https://doi.org/10.1016/j.nucengdes.2024.112938)用于核实实验定义。仍需匹配截面平均速度定义、入口湍流剖面及尺度、近格架可见区域和逐点误差。
- [PANGAEA 双入口 T 形混合器](https://doi.pangaea.de/10.1594/PANGAEA.982597?format=html)提供入口 PIV、下游时序及流向速度剖面。[公开候选协议](../../benchmarks/holdouts/li_mixer-protocol.json)将入口站与下游站分开，排除 DNS 和标量荧光结果。两个入口汇入同一出口，不能验证分流比。需对照[原研究](https://doi.org/10.1103/9g5s-68c3)核实三维入口条件、出口、坐标、实测行和分量误差。

当前[第三版登记](../../benchmarks/holdouts/phase8-r3.json) SHA-256 为 `49446696bfdc547d949b6bef29e8b9837c0a6ecb4fb0fc8903dabea85a73983a`。两份新增协议只登记公开目录、用途与未决问题，评分文件摘要为空。三档数值演示和公开目录都不计入盲测。七个候选来源中，已冻结陌生算例 0/6，已完成同构型独立实验对照 0/3，首轮通过率为空。

[第二版登记](../../benchmarks/holdouts/phase8-r2.json) SHA-256 为 `03d276c930b9706f76cc0fe7e71695676670c0dd94d01e82ece5bcc68ac1dc15`。保留的[首版登记文件](../../benchmarks/holdouts/phase8.json)固定 SHA-256 为 `96456ced96b259d8508a630a6731fde90b7da9954c0bfffd74ad8558bc6a979c`。B、C 的两个已知物理规格仅作回归。后续实测工况须另存新版本，先解决来源缺口，冻结几何、边界、物性、测点、评价时段、单位、容差和失败处理，再提交预测。保管人与实现者分离。

第三版的 14 项登记测试通过。额外使用未注册的标识和不存在的参考路径模拟揭盲请求，程序先拒绝未注册标识，未加载参考数据。Suite A 五项通过，789 项单测中 788 项通过，唯一跳过的重复演示测试关闭跳过开关后单独复跑通过。整套回执 SHA-256 为 `3a25c607d692a1e17951fd4fd44e2eddaaf5fcad31c7cd8fcc9a22cec202b0b5`。

### 公开文件清单与隔离

2026-12-28 核验公开元数据。下表单独记录分发包信息，原始文件、测量行、预测和审批凭据均未写入公开登记。下游剖面和时序可能来自同一组试验，不能作为独立重复计数。

|来源|文件|字节|核对范围|
|---|---|---:|---|
|[Mendeley V2 文件清单](https://data.mendeley.com/public-api/datasets/tswmf437jy/files?folder_id=root&version=2)|`DATA_PIV_PIROUETTE_VVER-1200_BME_2023.rar`|19,771,464|目录及文件记录的长度一致，发布方 SHA-256 为 `7d0752f07880c398930c53a9d1cfce0793ded90897f2acebb28784f077a63729`|
|[PANGAEA 入口](https://download.pangaea.de/dataset/982597/files/Fig2.zip)|`Fig2.zip`|7,495,375|HTTP HEAD 200，入口数据限边界准备|
|[PANGAEA 下游时序](https://download.pangaea.de/dataset/982597/files/Fig4.zip)|`Fig4.zip`|1,579,329,883|HTTP HEAD 200，未下载|
|[PANGAEA 下游剖面](https://download.pangaea.de/dataset/982597/files/Fig5.zip)|`Fig5.zip`|130,647|HTTP HEAD 200，待核区分实测和计算行|

公开文件大小和整包摘要无法证明逐点不确定度、同构型匹配或独立封存。保管人的独立网络请求超时，尚未独立复算两份小 ZIP 和 RAR 的摘要，也未确认压缩包内结构。主机获取的元数据和保管人审核范围分开记录。

### 复查登记与首轮计数

~~~text
python scripts/assess_holdout.py benchmarks/holdouts/phase8-r3.json --plan-sha256 49446696bfdc547d949b6bef29e8b9837c0a6ecb4fb0fc8903dabea85a73983a
python scripts/assess_holdout.py PLAN --plan-sha256 PLAN_PIN --ledger FIRST --ledger-sha256 FIRST_PIN
python scripts/assess_holdout.py PLAN --plan-sha256 PLAN_PIN --ledger FIRST --ledger-sha256 FIRST_PIN --reveal CASE RELEASE --retests REPEATS --retest-sha256 REPEATS_PIN
~~~

1. `development`、`regression`、`blind`、`delivery` 分列。每个 `problem_sha256` 唯一。仅 `blind` 可绑定无遗留缺口的 `source`、保管人预先固定的 `reference_sha256` 与逐点 `targets`。每个目标锁定物理量、单位、测量定义摘要和正的绝对容差。
2. 首轮文件含 `plan_sha256` 与 `attempts`。每案以 `case`、`number=1`、`receipt_sha256` 绑定证据，记录完整的 `predictions` 或明确的 `failure`。所有首轮样本均有记录后才允许加载显式公布的参考。保管人独立保存文件摘要和时间顺序。程序不会沿计划中的路径查找答案。
3. 每份参考绑定 `problem_sha256` 和完整的 `observations`。逐点要求 `value`、`reported_absolute_error`、`definition_sha256` 和 `unit`。各点分别检查工程容差和实验报告误差。默认不要求两者数值相同。无量纲量用 `1`，压差用 `Pa`，速度用 `m/s`。近零测点采用预登记绝对误差。
4. 复测文件以 `first_ledger_sha256` 绑定首轮，另存 `attempts`，编号逐案从 2 连续递增。首轮比例以全体已登记盲测为分母，含网格失败、求解失败和超差。未完结或没有案例时比例为 `null`。覆盖数仅计实际完成对照的首轮案例。成功读取报告的退出码不表示物理通过。
5. 摘要校验只检验内容是否与外部锁定值一致。实验独立性、冻结先后、测点物理可比性、Run 真伪与物理签核仍需独立审核。缺少证据不得自行签发 Physical PASS。评分回放不写入 RunStore。

### 测站隔离与后向台阶预审

2026-12-28 补充核对了 [Driver 与 Seegmiller 原文](https://doi.org/10.2514/3.8890)第 163–165 页、[NASA 风洞几何](https://www.grc.nasa.gov/WWW/wind/valid/backstep/backstep01/backstep01.html)、[上游 LDV 测站](https://github.com/TMBWG/turbmodels/blob/20a39f549dbff988a6accc421ac84dafc4487695/Bradshaw/d4/bakstp1.dat#L6-L28)及 [Pitot 测站表 4a](https://www.grc.nasa.gov/WWW/wind/valid/backstep/backstep01/bstepdata.txt)。名义跨度为 12H，阶侧有全跨触发带。上游站仅有部分横向位置的剖面，缺近侧壁完整覆盖、第三分量及耗散尺度。两份剖面的坐标原点、单位和归一化速度须分别匹配。二维基准的计算设置无法补齐三维入口实测。保留候选登记的缺口，仍不计入三维独立实验。

后续盲测须在读取答案前将测站分为建模输入和评分两组。此规则适用于速度、摩擦系数以及由多个测站计算的压降、分流比等量。

1. 由保管人为物理测站分配稳定身份，绑定实验批次、实际工况、测站位置和坐标约定。相同测站的不同变量、文件别名和不同单位沿用同一摘要。使用整个剖面作为入口时应隔离全站。
2. 计划中一旦包含盲测，所有 Case 均须显式填写 `input_station_sha256s`，包括开发、回归和正式交付。确实未使用实测站设置边界或拟合模型时填空数组。全计划的输入站均排除在评分之外。漏报其他算例的站位清单时，在打开任何目标值前拒绝揭盲。
3. 每个 Target 和 Observation 均需非空的有序 `station_sha256s`，包括所有参与计算的站。压降和分流比至少要有两个不同测站，单点局部速度可用一个。两侧顺序必须一致，重复、交叉或缺失均拒绝。测量定义摘要另行保留。旧版无测站清单的盲测文件须重新登记并锁定摘要。当前仅含已知回归案的候选计划无需修改。
4. 软件只能检查已声明身份，无法识别伪装成另一测站的重复数据。测站映射、上游站是否参与建模及工况独立性仍由保管人复审。

### 喷嘴测量定义预审

两种流向的论文数据处理不同。突扩方向需按实验室汇总重复试验，壁压参考位置为 z = 0，见[原始多实验室研究](https://doi.org/10.1115/1.4003440)及[对照方法](https://doi.org/10.1007/s13239-012-0087-5)。[扩散方向研究](https://doi.org/10.1007/s13239-013-0166-2)按 z = −0.048 m 处的入口剖面积分计算截面平均速度并归一化，壁压参考位置为 z = +0.09032 m。论文壁压统计为三组，[公开归档](https://github.com/OSEL-DAM/CFD-and-Blood-Damage-Benchmarks/tree/76cdd3423845a398fc75f8121be4130caca4de90/Nozzle/Data)中每个扩散方向数据包有四个含压力的文件，不能靠文件编号选择三组。仍需核实列单位、是否已经换算、试次与实验室映射、入口湍流和逐点误差。未将归一化轴速直接作为 m/s 登记。

## 四项同步机制

- **磁盘**。求解前按已验证参考预测常规和高频保存两种用量。自动清理仅限持有对应权限且无依赖的完整旧稳态分段。详见[实算复审](phase8-control-review.md)。
- **生命周期**。使用上述登记文件分开开发、回归、盲测及正式交付。失败样本与复测均可追溯。
- **图件**。单栏图复核逐点数据、字体嵌入、物理尺寸、分辨率、文字碰撞和灰度符号，留存 PDF 校样。两幅点图没有连续色标，云图仍须另外核对色标范围和单位。
- **资格**。按维度和实际操作分列实现、离线测试、实机回读及实验验证。回放命令为 `python scripts/assess_qualifications.py --dimension 3 --delegated RUN1 RUN2`。只接受显式提交的已完成 v2 Run，默认排除委托方式，命令不发布 Profile。

本轮以 B 收紧与 C 长窗为输入。注册表共 49 行，36 行在三维 v2 声明实现，13 行不在该范围。11 行通过原生解的冷回放并有实机读回。测试列只记录这次冷回放，未纳入的单测能力保留 `UNKNOWN`。实机列的稳态转瞬态指继承稳态场的实际转换，不能推至所有多阶段边界组合。独立实验列全部为 `UNKNOWN`。任何单项设置的验证均不代表整案预测可靠。
