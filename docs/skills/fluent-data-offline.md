# Skill 详解：`fluent-data-offline`（零许可离线巡检与复算）

[← 上一个：fluent-sim-flow](fluent-sim-flow.md) · [返回 Skills 技能中心](README.md) · [下一个：journal-figure →](journal-figure.md)

`fluent-data-offline` 默认只读、无需 Fluent 许可。适合查原始文件、旧 Run 的停止与验收依据、历史签核和记忆取舍。只核对记忆历史时用 `memory_query(mode="history", run_dir=...)`，不为获取建议切层。方法问题按需查[工程记忆](../memory/how-to-use-memory.md)。

明确要求**登记**外部文件是单独的写入请求：用 `omp-fluent ingest-run <新Run> --cas <Case>`，可加 `--dat <Data>`、`--trn <日志>`。核对导入来源，不把文件登记当作受控求解。只要求审查时不导入。

---

## 一、核心能力与安全承诺

- **离线审查**：不启动 Fluent，不改动源文件。完整复核用 `case_inspect(verify_hashes=True, run_dir=...)`，快速状态不重验大文件。
- **离线能力**：
  1. **运行台账与血缘巡检**：核对历史 Run 目录各阶段产物、DAG 血缘关系与终解文件实时 SHA-256。
  2. **几何与网格离线体检**：排查 STEP 文件非 ASCII 命名隐患；读取 HDF5 网格原始包围盒（单位未确认一律标为 `coord_unit=unknown`，绝不瞎猜）。
  3. **HDF5 / CFF 与 Windows 日志防坑读取**：内置专用解析器规避常见坑——强制合并多片面场（绝不只读单片）、用专用 `h5py` 读取二维组分 `SV_Y`（绕开 VTK 错位 Bug）、流式解析 Windows GBK 编码 `.trn` 日志、孤立单元质心诚实返回 `NaN`（绝不填 `0`）。
  4. **独立守恒与测点对账**：复算端口质量/能量/组分通量守恒、壁面 $y^+$ 分布、GCI 网格收敛指标，以及与现场实测表的逐点偏差（MAE / RMSE）。

---

## 二、什么时候该用 / 不该用

- **适用场景**：
  - 审查第三方交付的 Case/Data 结论是否可独立复算。
  - 在没有 Fluent 许可的机器上做几何/网格预检、截面积分统计或历史数据核对。
- **不适用场景**：
  - 需要启动 Fluent 重新划网格、改边界或继续迭代求解 → 改用 [`fluent-sim-flow`](fluent-sim-flow.md)。

---

## 三、给用户的典型自然语言触发 Prompt

```text
请使用 fluent-data-offline 技能对【.cas.h5 与 .dat.h5 绝对路径】（可选日志：【.trn 路径或无】）做零许可只读复核，绝不启动 Fluent。
请帮我核查：
1. 文件配对完整性、维度、网格拓扑、多片面场覆盖、物种顺序及非有限值（NaN/Inf）。
2. 独立复算入口【区域名】与出口【区域名】的面积平均静压差，以及各端口有符号质量通量和相对不平衡。
3. 在截面【位置与法向】计算法向速度的面积均值、标准差与回流面积占比（不要用速度模代替轴向分量）。
4. 缺失字段诚实标为 UNKNOWN，先给我带文件摘要溯源的证据表与局限性说明。
```

> 完整对比复核版 Prompt 可直接从 [**通用 Prompt 库 · 第三方 Case/Data 离线复核**](../prompts/05-offline-audit-and-figures.md#offline) 复制。
