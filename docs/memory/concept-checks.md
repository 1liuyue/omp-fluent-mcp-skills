# 工程概念和公式核验记录

[返回记忆库](../../memory/README.md) · [按问题查询](how-to-use-memory.md) · [数值与排版回归测试](../../tests/test_memory_concepts.py)

首次核对将原有 13 张概念卡整理为 16 张。收敛专题增加 2 张，目前共 18 张，原编号与文件路径保留。原有 35 张故障记录仅参与格式和检索检查，本轮没有在 Fluent 中逐项重现；后续在 Fluent 24.2 SP0 实机复现并补充 9 张 SP0 踩坑卡，现共 44 张。

## 怎样查到拆分后的内容

| 要解决的问题 | 现在查哪里 | 与过去用法的关系 |
| --- | --- | --- |
| 各方程应该监控到什么水平 | [残差判据](../../memory/concepts/residual-convergence-criteria.md)、[瞬态判断](../../memory/concepts/transient-convergence.md) | 单列缩放条件与时间步口径。平台的趋势诊断阈值见[离线验证](../../demo/README.md) |
| 某个截面的测点浓度均匀吗 | [截面 RSD](../../memory/concepts/section-uniformity-rsd.md) | 合并烟道畸变、示踪剂和离散格式卡中重复的标准差与权重说明 |
| 入口湍流度和局部脉动有什么关系 | [湍流强度](../../memory/concepts/turbulence-intensity.md) | 从烟道畸变卡拆出，多负荷配方引用同一套假设 |
| 结果对加密是否敏感 | [三网格 GCI](../../memory/concepts/grid-convergence-index.md) | 从无实测可信度卡拆出，分别说明数值误差和实验确认 |
| 当前网格能否进入求解 | [指标定义](../../memory/concepts/mesh-quality-standards.md)、[工况预设](../../memory/presets/mesh-profiles.md)、[放行条件](../../memory/contracts/mesh-to-solve.md) | 指标定义不再重复列限值，放行条件与项目代码逐项比对 |

## 容易改变结论的差异

- **流向与测点**。三维角度要保留轴向分量的正负。圆环测点用面积二等分半径。核对 [EPA Method 1 第 11 节](https://www.epa.gov/sites/production/files/2017-08/documents/method_1_3.pdf)和[英国环境署测量平面指南](https://www.gov.uk/government/publications/monitoring-stack-emissions-measurement-locations/monitoring-stack-emissions-measurement-locations)时，应分别应用各自的角度定义与判据。
- **数值残差与物理守恒**。单元失衡绝对值之和与带符号的边界净流量用途不同。核对 [Fluent 残差监控](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)和[表面积分](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_compute_surfint.html)时，先记录缩放方式和流向。
- **近壁与网格**。首层全厚与质心距离的二倍关系取决于层形。分区阈值及缺失数据裁决对照[项目计算函数](../../src/omp_platform/physics/scales.py)。预设和多面体检查分别对照[网格指标](../../src/omp_platform/meshing/h5_audit.py)和[原生质量裁决](../../src/omp_platform/meshing/quality.py)。
- **流量与示踪剂**。CFD 截面积分是数值参考。声路投影、几何弦长和速度权重分别核查。示踪剂反推须区分注入前后、质量与摩尔基准。依据见[声道积分](../../memory/concepts/ultrasonic-quadrature-weights.md)及[稀释法](../../memory/concepts/tracer-gas-dilution-method.md)。
- **报告准确度**。相关系数平方与预测决定系数可能不同。敏感性包络、GCI 和标准不确定度不能直接互换。参考 [NASA 网格收敛教程](https://www.grc.nasa.gov/www/wind/valid/tutorial/spatconv.html)和[剖面误差卡](../../memory/concepts/velocity-profile-validation-metrics.md)。

标准公开范围页只能支持适用范围说明。未逐条获得全文依据的选型门槛和仪表布置分级不作为 ISO、ASTM 或 ASME 的强制条款。正式合规评定应按采用版本的完整条款执行。

## 公式如何检查

按 [GitHub 数学表达式语法](https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/writing-mathematical-expressions)整理数学块。长公式单独成段，表格保留列名、数值和单位。自动测试检查定界符、花括号、未转义的百分号和可能拆开表格的竖线。

本轮在本地 Chrome 中使用 MathJax 3.2.2 排版，检查公式数量、报错、空白和正文宽度，抽查流向角、RSD、GCI、声道积分的截图。GitHub 网页和其他阅读器的实际字体、行宽和数学支持可能不同。
