# CFD 图注与图内标注规范（Caption & In-Figure Annotation Spec）

本规范适用于 `e:\case\omp-case` 仓库所有离线与实时 CFD 出图，对齐 Elsevier / CJA、AIAA 及 ASME V&V 20 出版体例，并与 `AGENTS.md` 和 `.omp/skills/fluent-sim-flow/references/visualization.md` 的可视化证据契约保持一致。

## 1. 职责分离

- **图内标注（In-figure annotation）**：仅放坐标轴量名与单位、色标标题与单位、规范无衬线加粗子图标号 `(a)` / `(b)`、局部放大框/比例尺与简洁图例。投稿模式（`publication_mode=True`）禁止绘制图内总标题（`suptitle`）与原始 `.cas.h5`/`.dat.h5` 文件名。
- **图下题注（Figure caption）**：自洽交代图种、物理量与参考口径、几何位置、工况标签、数据关联（cell/node）、渲染器类型、共享色标范围（如适用）以及 `(a)`/`(b)` 子图说明。

## 2. 单位与符号体例

- 同一份报告/论文只允许采用一种轴单位括号风格：`bracket`（`x [m]`）或 `paren`（`x (m)`），不可混用。
- 无量纲量显式标注 `[-]` 或在题注中写明参考量定义（如 $C_p$ 须交代 $p_\infty$ 与 $q_\infty$）。
- 物理量用斜体（$v_y, p, y^+, Re, \Delta y_1$），单位、数字与缩写下标用正体（$\text{m/s}, \text{Pa}, \phi_{\text{ext}}$）。

## 3. 四类图种必填元数据（`manifest.json -> caption_meta`）

| `kind` | 必填字段 | 特殊口径要求 |
| --- | --- | --- |
| `mesh` | `case_label`, `section`, `topology`, `renderer`, `dpi`, `panels` | 局部放大图须在 `panels` 声明 `(a)` 与 `(b)` 并附放大区坐标范围 |
| `contour` | `case_label`, `variable`, `units`, `selection`, `association`, `time_set`, `display_range`, `cmap`, `renderer`, `dpi` | 静压须注明 `gauge` / `absolute`；对比组须声明 `comparison_group` 并冻结共享 `display_range` |
| `vector_streamline` | `case_label`, `variable`, `units`, `selection`, `time_set`, `renderer`, `dpi` | 稳态流线严禁称为瞬态迹线；Q 准则须标明 Raw Q / 归一化口径与单位 $\text{s}^{-2}$ |
| `xy` | `case_label`, `x_label`, `x_units`, `y_label`, `y_units`, `series_sources`, `renderer`, `dpi` | 多系列须具备灰度可辨的线型 + 标记组合；GCI 图须标注 $r_{21}, r_{32}, p, F_s$ |

## 4. 机械质检规则（`scripts/caption_qc.py`）

- `QC-1`（`FAIL`）：禁止 `.cas.h5` / `.dat.h5` / `.msh` 或本地绝对路径泄漏到出版图注或图内标题。
- `QC-2`（`FAIL`）：`manifest` 声明的子图标号集合必须与题注中的 `(a)`/`(b)` 标号集合完全一致。
- `QC-3`（`FAIL`）：物理量缺单位或同批图件混用 `[unit]` 与 `(unit)` 括号体例。
- `QC-4`（`FAIL`）：压力图缺表压/绝压口径；稳态流线误称瞬态迹线。
- `QC-5`（`FAIL`）：同一 `comparison_group` 内各图 `display_range` 不一致，或题注未写明共享色标范围。
- `QC-6`（`FAIL`）：题注渲染器描述与回执 `renderer` 冲突（禁止宿主侧渲染冒充 `solver-native`）。
- `QC-7`（`WARN`）：出现未量化主观越权词（如“高度一致”、“完美吻合”、“证明已收敛”、“obviously”等）。

> 机械质检通过仅构成 `EVIDENCE-COMPLETE` 证据链的一部分，物理与交付 `PASS` 仍需人工开图核查与具名批准。
