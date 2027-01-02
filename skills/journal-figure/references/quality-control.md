# 质检与排错

分析图按[测量证据 v2](analysis.md)逐件复核。遇到 `VIZ_REGION_IDENTITY_REQUIRED` 先查冻结角色与材料映射；`VIZ_NO_COMMON_AREA` 检查物理坐标、测面和实际交集。缺少共同面积不表示温差为零。遇到 `VIZ_CONDITION_MISMATCH` 核实用途和冻结字段，不能删掉必要的固定条件。遇到 `VIZ_TEXT_COLLISION` 或 `VIZ_REGION_LABEL_OVERFLOW` 先扩大栏宽、精简显示名或调整测线补图。发布失败后复核上一发布 ID 与成员文件，禁止在原产品内手改图注或重签摘要。

1. **数据**。比对来源摘要、可读范围、单位、基准、相、面或单元数量、极值与位置。复算一个切面加权均值或一个测点。时间序列核实原时钟和断点。原值、重建显示值和动画时间分别记录。
2. **场图**。对照原始单元图，在孔边、薄壁、接缝和极值点放大查看。不允许跨空隙着色。检查矢量的面内方向、共享色标的上下限、差值符号与中点。查看灰度图，对照红绿色觉缺陷下的辨识度，必要时加线型、符号或拆图。灰度预览只辅助人工检查。
3. **版面**。用成品尺寸打开 PNG、PDF 及所有交付格式。检查文字可选择、字体嵌入、缺字、图例、色标、小数位与刻度。核对 PDF 页面宽度和有效分辨率。检查 GIF 首末帧及中间帧、标注时刻、固定视角和色标。没有做过的检查列为待核。
4. **复现**。交付目录、请求、原始来源与清单摘要要能互相核对。逐项查 `image_rendered`、`outputs`、`print_qc`、`manifest_sha256`、`supplement_sha256`。独立输出保持 `delivery_eligible=false`。机械检查通过不能代替物理判断、目视复核或期刊确认。

独立出版图的 `-gray.png` 和 `-deuteranopia.png` 用于人工检查。后者按 Machado 等人的模型模拟绿色盲显示，使用线性 sRGB 与[严重度 100 的系数](https://github.com/njsmith/colorspacious/blob/master/colorspacious/cvd.py)，最长边限制在 1024 像素。它不覆盖所有色觉差异，也不能用作印刷原图。发散色标两端在灰度下可能非常接近，认读正负时须核对零点和方向，必要时增加符号或分图。

| 症状 | 处置 |
| --- | --- |
| `VIZ_ZONE_REQUIRED`、`VIZ_FIELD_MISSING`、`VIZ_UNIT_MISMATCH` | 回到原始区域、相、数组与单位。不得用其他区、其他字段或零填补 |
| `VIZ_EMPTY_CUT`、`VIZ_INVALID_AREAS`、`VIZ_NONPLANAR_CONTOUR` | 复核单位、原点、法向、退化面与支持域。非平面用三维视角 |
| `VIZ_SUPPORT_MISMATCH` | 检查网格、面序、点序和比较依据。撤回无法对齐的差值图 |
| `VIZ_RANGE_CLIPPED`、`VIZ_SCALE_INVALID` | 覆盖全部原值，非正量不用对数，差值关于零对称 |
| `VIZ_PANEL_TOO_SMALL`、`VIZ_TEXT_COLLISION` | 增加栏宽、换行、缩短标签、减少列数或拆图，再按实际栏宽复看 |
| `VIZ_SOURCE_DRIFT`、`VIZ_MANIFEST_DRIFT` | 保留失败证据，重新核实来源并用新目录生成 |
| 批次 `partial` | 成功项单独核验，列出失败项和错误码。缺帧时不得用残缺动画代替 |

交付说明包含图号与路径、用途、来源、字段与单位、测面与时间、原始范围、显示处理、版式与文件格式、机械与人工检查、未核事项。未提供目标期刊规范时只说明实际参数。

### 证据不足时

`semantic_verified` 只列本次成功复算的图号。旧版空列表不能证明数值核验已完成。出现 `figure_semantic_mismatch` 时检查详细原因及面板的表、测线、网格和图注，修订原请求后再生成。原生端口缺失 `no_native_ports` 与 `net_mismatch` 分别排查。前者核对流道边界与闭式截面声明，后者逐端口核对相、面数、方向、积分系数、读回值及容差。用数值审查结果限制结论。
