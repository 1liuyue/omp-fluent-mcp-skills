# 第八至十二阶段计划与验收记录

按 2026-12-28 更新的安排，第十、十一阶段暂缓，第十二阶段整合现有能力。第八阶段继续验证三维湍流的定量可靠性，第九阶段继续补齐几何自动化。各阶段分开复审、提交和推送。

|阶段|工作内容|当前范围|
|---|---|---|
|八|三维湍流、网格与时间离散误差、统计收敛、独立实验|正在执行。见[四核长窗复算](phase8-long-window.md)、[四核新网格六档实算](phase8-steady-v4.md)、[三档网格](phase8-reliability-review.md)、[棱柱层连续性](phase8-prism-review.md)、[实算对照](phase8-control-review.md)、[同核时间步与分流比复查](phase8-time-response.md)、[方差分解与复算时钟](phase8-window-review.md)、[终态端口逐面复算](phase8-face-review.md)及[能力和盲测回执](phase8-qualification-receipt.json)|
|九|工业几何自动化|[几何回归](phase9-cad-domains.md)已核对 STEP、STP、ASCII IGES、单一封闭内腔和非圆端口。[多腔选点](phase9-cad-domains.md#多腔与分离实体的指定位置提取)复核了同一实体的两腔和分离实体的等体积腔，5 件草稿回读通过，11 件如期拒绝。[贯通流道](phase9-passage-receipt.json)覆盖平面封盖与接触实体。[直管](phase9-sizing.md)与[双入双出歧管](phase9-manifold.md)已核对转换前的局部加密和四核分区。[管网核心修复](phase9-core-repair.md)对照了六档导出网格，复查了四面体质量和棱柱连接。[网格路线复审](phase9-route-review.md)已支持离线核对同项目的网格事务、原生质量报告及首层深度。多级装配、复杂修复、复杂几何路线和多面体转换仍待验证。原始 CAD 保持只读|
|十|传热与共轭传热|暂缓。保留流固耦合、温变材料、自然和混合对流、接触热阻、辐射及温度、热流、换热系数与 Nu 独立验收|
|十一|高级模型逐项资格|暂缓，保留已有结果。[首轮资格审查](phase11-model-review.md)核对二维与三维各 49 项登记，修复多区不完整回读。[远场二次复核](phase11-farfield-review.md)将二维两项历史操作标为待复核，现有二维 11 项、三维 15 项可确认单项实机回读。可压缩、燃烧和旋转组合仍缺独立实机核验，多相、离散相、非牛顿和动网格待分项建立资格|
|十二|自主仿真和科研交付|正在整合。[三维内流复审](phase12-network-review.md)已串联冻结需求与工况、三档网格、稳态与瞬态证据、独立参考隔离、独立图件和复现核查。[受限中文需求和三档建网](phase12-network-setup.md)已接入设计及受控调度。两组新网格的原生质量检查通过。[实时进度查询](phase12-network-progress.md)支持核对运行中的已发布批次和资源余量。已完成[归档终解到三档瞬态项目](phase12-network-restart.md)的联调。[新网格稳态](phase8-steady-v4.md)已完成六档受控调度与终解重算。长窗验证和正式交付分开记录|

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
- [FDA 喷嘴数据目录](https://github.com/OSEL-DAM/CFD-and-Blood-Damage-Benchmarks/blob/76cdd3423845a398fc75f8121be4130caca4de90/Nozzle/Data/README.md)列出突扩与扩散两个方向，各有喉部雷诺数 500、2000、3500、5000、6500 五档，共十包，同属一个几何族。原先六包的统计不完整。待核列单位、重复试验身份、入口剖面和不确定度。

- [NASA F-0512 方截面弯道](https://www.nasa.gov/wp-content/uploads/2025/11/humphrey-0512.zip)按[保管人公开的协议](../../benchmarks/holdouts/humphrey-0512-protocol.json)登记为单一装置的单一工况。合成的[斜置矩形弯道](phase8-bend.md)仅供开发回归。独立评分仍缺入口条件、剖面映射、Re 定义与物性、出口条件、不确定度和测站隔离。协议摘要为 `ed4cd47343b6b3a61816284b311aab102b0f457c97081e589d48205117e2d124`。

- [PIROUETTE 七棒束 PIV 数据 V2](https://data.mendeley.com/datasets/tswmf437jy/2)列出三种构型的 STEP、STL 与 Parasolid 流体域和测量工作簿。按[公开候选协议](../../benchmarks/holdouts/pirouette_v3-protocol.json)仅关注 V3 等温内流。多个构型和测量平面不增加独立装置数。[作者论文](https://doi.org/10.1016/j.nucengdes.2024.112938)用于核实实验定义。仍需匹配截面平均速度定义、入口湍流剖面及尺度、近格架可见区域和逐点误差。
- [PANGAEA 双入口 T 形混合器](https://doi.pangaea.de/10.1594/PANGAEA.982597?format=html)提供入口 PIV、下游时序及流向速度剖面。[公开候选协议](../../benchmarks/holdouts/li_mixer-protocol.json)将入口站与下游站分开，排除 DNS 和标量荧光结果。两个入口汇入同一出口，不能验证分流比。需对照[原研究](https://doi.org/10.1103/9g5s-68c3)核实三维入口条件、出口、坐标、实测行和分量误差。

当前[第八版登记](../../benchmarks/holdouts/phase8-r8.json) SHA-256 为 `b4289f9e9cb4f376c2979d09d36af6a00f6daf5533912b165f887f4b372f4510`。已登记 12 个候选来源。[三组局部速度实验](phase8-velocity-candidates.md)已补核部分入口数据。[单射流实验输入](phase8-experiment-inputs.md)已排除喷口截面、上游流量计及入口温度，环隙宽度仍有 0.01 mm 的图纸差异。仍无独立封存或评分。未启用传热及其他暂缓阶段。

[第五版登记](../../benchmarks/holdouts/phase8-r5.json) SHA-256 为 `6695d46e0dd9fc6f773177c3d0a080e3c4699b374803c0d5dbba91852ada18a4`。已登记 9 个候选来源。新增[五出口分流比及管件压损核验](phase8-instrument-review.md)，覆盖测点、共同分母、测环截距及跨工况隔离。正式封存 0/6，独立实验对照 0/3。两种测量算法仅用合成场核验。

[第四版登记](../../benchmarks/holdouts/phase8-r4.json) SHA-256 为 `134e9bbe0a25526d9efaa05fbe03d0bb4b2dce7f86b48dfc8c3078f37466cbf2`。补充[后向台阶](../../benchmarks/holdouts/driver_seegmiller_0-protocol.json)和[喷嘴](../../benchmarks/holdouts/fda_nozzle-protocol.json)的公开资料摘要、候选工况与分站规则。原始资料摘要标识数据来源，独立评分文件摘要仍为空。两组协议保留全部原有缺口。

[第三版登记](../../benchmarks/holdouts/phase8-r3.json) SHA-256 为 `49446696bfdc547d949b6bef29e8b9837c0a6ecb4fb0fc8903dabea85a73983a`。两份新增协议只登记公开目录、用途与未决问题，评分文件摘要为空。三档数值演示和公开目录都不计入盲测。七个候选来源中，已冻结陌生算例 0/6，已完成同构型独立实验对照 0/3，首轮通过率为空。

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

公开文件大小和整包摘要无法证明逐点不确定度、同构型匹配或独立封存。初次保管人网络请求超时。下表为 2026-12-28 主机从发布方直接投递至保管目录的回执。实施端只检查整包长度和摘要，未解包或读取测量值。目录中的文件不随仓库或网格审查包分发。

|公开来源|投递包 SHA-256|用途和现状|
|---|---|---|
|[PANGAEA Fig2](https://download.pangaea.de/dataset/982597/files/Fig2.zip)|`5e66aaa497cc60e72781101bf14b1d3d1862198dbf428de31f1496b8bc91112a`|只供边界准备。入口站及其余分量全部排除评分|
|[PANGAEA Fig5](https://download.pangaea.de/dataset/982597/files/Fig5.zip)|`47b0b5cb7cdcbb7d86312535eb391f3e29c7bc94fe9526a628fa5e022c08a2f1`|待核下游实测剖面。整包不得充当评分文件|
|[Mendeley V2](https://data.mendeley.com/datasets/tswmf437jy/2)|未取得|公开目录可查，下载和预览均返回 HTTP 403，保留发布方摘要|

另由独立保管人只读复算两个 ZIP 的 SHA-256，与投递记录相同，CRC 全部通过。`Fig2.zip` 中 9 个 DAT 和 1 个说明文件含入口 PIV、理论对照及不确定度描述，未见逐点不确定度列。`Fig5.zip` 中 6 个 DAT、1 个布局和 1 个说明文件，部分分区明确标为 DNS。未见统一实验来源或逐点不确定度列。其余分区仍需来源逐项识别，不能按排除 DNS 后的剩余数据直接评分。以上仅为保管范围内的结构复查，未向实施端提供测量值。

[原始 PANGAEA 目录](https://doi.pangaea.de/10.1594/PANGAEA.982597?format=html)列出的平均剖面、梯度和时序不能直接混为独立测点。该次审查保持第三版登记和候选缺口不变，7 个候选几何族、0 个正式封存案例、0 组独立实验对照。没有可报告的首轮成功率。

盲测审核现在只为已提交有效预测的案例打开明确指定的参考文件。首轮仅有失败记录时，即使指定揭盲路径也跳过该文件，失败仍计入首轮分母。后续单独固定的复测若提交完整预测，再校验参考文件并单列结果，禁止回填首轮。测试使用不存在的路径核验读隔离，并覆盖先失败、复测再失败、第三次取得预测的情况。

第九阶段提交 `f771bbb` 首轮远端 Windows 的 `test_dead_owner_after_commit` 在子进程退出后仍读到原进程标识。回归用例现在核对进程号和创建时间，最长等待 5 秒，仍可见则测试失败。生产逻辑未改变，禁止按超时接管。三个崩溃阶段及活跃会话保护在本地重复 6 轮，共 24 次通过。修复后的 Suite A 五项通过，802 项测试中 801 项直接通过，重复演示由专项覆盖，另行关闭跳过开关复跑通过。回执 SHA-256 为 `c93f59cd89e6de94720cdc2459713ecf8d6962b6eca4833a1b01b46ec3dc4f56`。

### 复查登记与首轮计数

~~~text
python scripts/assess_holdout.py benchmarks/holdouts/phase8-r8.json --plan-sha256 b4289f9e9cb4f376c2979d09d36af6a00f6daf5533912b165f887f4b372f4510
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

复核[原表 3](https://github.com/TMBWG/turbmodels/blob/20a39f549dbff988a6accc421ac84dafc4487695/Bradshaw/d4/bakstp2.dat#L118-L144)和[整理表](https://github.com/TMBWG/turbmodels/blob/20a39f549dbff988a6accc421ac84dafc4487695/Backstep_validation/cf.exp.dat#L1-L23)后，20 个有效点中上游 3 个，下游 17 个。阶缘行缺可用误差，排除。整理表已给绝对误差，20 行都与原表相对误差乘摩阻系数绝对值并舍入至 10⁻⁶ 的结果一致。不能二次换算。正文给出宽 151 mm、高 101 mm，与图中按 H = 12.7 mm 推算的 152.4 mm、101.6 mm 有差异。需确认真实几何、出口和油膜测量的展向位置与覆盖范围。压力孔的位置不能代替摩阻测站位置。

后续盲测须在读取答案前将测站分为建模输入和评分两组。此规则适用于速度、摩擦系数以及由多个测站计算的压降、分流比等量。

1. 由保管人为物理测站分配稳定身份，绑定实验批次、实际工况、测站位置和坐标约定。相同测站的不同变量、文件别名和不同单位沿用同一摘要。使用整个剖面作为入口时应隔离全站。
2. 计划中一旦包含盲测，所有 Case 均须显式填写 `input_station_sha256s`，包括开发、回归和正式交付。确实未使用实测站设置边界或拟合模型时填空数组。全计划的输入站均排除在评分之外。漏报其他算例的站位清单时，在打开任何目标值前拒绝揭盲。
3. 每个 Target 和 Observation 均需非空的有序 `station_sha256s`，包括所有参与计算的站。压降和分流比至少要有两个不同测站，单点局部速度可用一个。两侧顺序必须一致，重复、交叉或缺失均拒绝。测量定义摘要另行保留。旧版无测站清单的盲测文件须重新登记并锁定摘要。当前仅含已知回归案的候选计划无需修改。
4. 软件只能检查已声明身份，无法识别伪装成另一测站的重复数据。测站映射、上游站是否参与建模及工况独立性仍由保管人复审。

### 喷嘴测量定义预审

两种流向的论文数据处理不同。突扩方向需按实验室汇总重复试验，壁压参考位置为 z = 0，见[原始多实验室研究](https://doi.org/10.1115/1.4003440)及[对照方法](https://doi.org/10.1007/s13239-012-0087-5)。[扩散方向研究](https://doi.org/10.1007/s13239-013-0166-2)按 z = −0.048 m 处的入口剖面积分计算截面平均速度并归一化，壁压参考位置为 z = +0.09032 m。论文壁压统计为三组，[公开归档](https://github.com/OSEL-DAM/CFD-and-Blood-Damage-Benchmarks/tree/76cdd3423845a398fc75f8121be4130caca4de90/Nozzle/Data)中，按五档雷诺数升序，含压力记录的文件数在扩散方向分别为 3、4、4、4、4，突扩方向为 4、4、5、4、4。不能靠文件编号选择三组。仍需核实列单位、是否已经换算、试次与实验室映射、入口湍流和逐点误差。未将归一化轴速直接作为 m/s 登记。

突扩方向先核对 500 与 3500 两组，入口站 z = −0.088、−0.064 m 只作输入核查。下游中心线 z = +0.008、+0.032、+0.060 m 是五份记录均有的候选站。不对其余站补点。[2011 年研究](https://doi.org/10.1115/1.4003440)先平均同一实验室的重复试次，再按三间实验室等权汇总。[2017 年研究](https://doi.org/10.1371/journal.pone.0178749)针对其研究工况用五份数据的标准差估计实验不确定度。须在评分前固定统计方法及适用范围，不能将后者自动用于 500，也不能将 500 的流动作为复杂湍流验证。

保管人仅用 [Hariharan 等图 6](https://github.com/OSEL-DAM/CFD-and-Blood-Damage-Benchmarks/blob/76cdd3423845a398fc75f8121be4130caca4de90/Nozzle/Publications/Hariharan_PIV_Analysis_of_Nozzle_2011.pdf#page=8)的 z = −0.064 m 入口站，分别读取两档各 41 个图中标记。按入口截面均速归一并枚举各 120 种配对。500 档最小和次小的整体像素 RMS 为 1.70、3.26，3500 档为 1.47、3.67。两次最优配对一致，推定 Lab-1 三次为 763、243、468，Lab-2 为 297，Lab-3 为 999。此为图像推定，尚无作者编码表确认，不能外推到壁压、反向或其他雷诺数。保留 `replicate_identity` 缺口。仅入口回执 SHA-256 为 `0f1c49606e20606d487904f161d783c15886b2f8be07548ca828cb6628d4dc97`。无下游评分点参与配对。

## 四项同步机制

- **磁盘**。求解前按已验证参考预测常规和高频保存两种用量。自动清理仅限持有对应权限且无依赖的完整旧稳态分段。详见[实算复审](phase8-control-review.md)。
- **生命周期**。使用上述登记文件分开开发、回归、盲测及正式交付。失败样本与复测均可追溯。
- **图件**。各图独立导出，复核逐点数据、字体嵌入、物理尺寸、分辨率、文字碰撞和灰度符号。复审结论另存 Markdown 和数据文件。后续不再生成多图拼页或附带复审说明的汇总 PDF。点图没有连续色标，云图仍须另外核对色标范围和单位。
- **资格**。按维度和实际操作分列实现、离线测试、实机回读及实验验证。回放命令为 `python scripts/assess_qualifications.py --dimension 3 --delegated RUN1 RUN2`。只接受显式提交的已完成 v2 Run，默认排除委托方式，命令不发布 Profile。

本轮以 B 收紧与 C 长窗为输入。注册表共 49 行，36 行在三维 v2 声明实现，13 行不在该范围。11 行通过原生解的冷回放并有实机读回。测试列只记录这次冷回放，未纳入的单测能力保留 `UNKNOWN`。实机列的稳态转瞬态指继承稳态场的实际转换，不能推至所有多阶段边界组合。独立实验列全部为 `UNKNOWN`。任何单项设置的验证均不代表整案预测可靠。
