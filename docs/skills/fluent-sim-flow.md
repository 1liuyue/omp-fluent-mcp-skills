# Skill 详解：`fluent-sim-flow`（CFD 全流程仿真编排）

[← 返回 Skills 技能中心](README.md) · [查看原始 SKILL.md](../../skills/fluent-sim-flow/SKILL.md) · [下一个：fluent-data-offline →](fluent-data-offline.md)

`fluent-sim-flow` 是 OMP Fluent 的核心主技能，负责把自然语言工程需求、图纸/STEP 几何或已有 Case/Data，沿着 **L0 → L5 六层门禁** 推进为可审计、可复现的 Fluent 24.2 SP0 仿真结果。

---

## 一、什么时候该用 / 不该用

- **适用场景**：
  - 从图纸、STEP 几何或已有 Case/Data 发起新的稳态仿真、续算、三网格无关性（GCI）或多负荷参数研究。
  - 需要严格执行 `inputs/` 不可变归档、冻结 `CaseSpecIR v2`、带外独立批准（Permission Grant）与证据留痕的正式工程/科研任务。
- **不适用场景**：
  - 仅对已有 `.cas.h5`/`.dat.h5` 做零许可离线读取与复算 → 改用 [`fluent-data-offline`](fluent-data-offline.md)。
  - 仅制作或审计科研图件 → 改用 [`journal-figure`](journal-figure.md)。
  - 本机 ANSYS/FlexNet 许可服务离线或签出失败 → 先用 [`ansys-license-recovery`](ansys-license-recovery.md)。

---

## 二、L0–L5 六层全流程与对应能力

体检、创建计算记录与切换阶段会附上[工程记忆建议](../memory/how-to-use-memory.md)。AI 核对适用性后选读正文。单独审查已有结果时，AI 可按问题和计算目录只读查询，保持原阶段。默认混合检索使用本地工程词表和稀疏向量。发生异常时自动关联排查建议，后台自动恢复仍限于已冻结和授权的步骤。报告能追溯实际声明的取舍与隔离候选。

| 阶段层 | 这一步做什么 | 关键保护机制 |
| --- | --- | --- |
| **L0 (`env`)** | 体检本机能力、核对实测操作清单，按阶段从记忆库召回避坑经验 | 只读，不消耗许可 |
| **L1 (`frame`)** | 核算 $Re/Ma/h_0$、归档原始 Prompt 与几何至 `inputs/`、冻结 `spec-snapshot.json` 并提案 | 原件只读哈希锚定；写入须带外人工批准 |
| **L2 (`mesh`)** | 审计 STEP（非 ASCII / `BREP_WITH_VOIDS`）、在 3 种正交网格间选型、通过质量门禁并持久化端口面积 | 负体积硬阻断；单位缩放双检防双倍缩放 |
| **L3 (`solve`)** | 先干跑预览（`dry_run`）编译后的操作，再提交后台 Worker 求解与实时监控 | 异常时有界单变量恢复；崩溃落入 `unknown-interrupted` 自动写冻结 |
| **L4 (`post`)** | 校核质量/能量/组分通量守恒、壁面 $y^+$ 分布与 GCI（$1 \le p \le 2$） | 强制多片合并读场；缺失或 `NaN` 诚实记 `UNKNOWN` 绝不填 `0` |
| **L5 (`deliver`)** | 联动 `journal-figure` 核验图件、生成自动同步报告并校验图件 SHA-256 | 机械推进最高至 `EVIDENCE-COMPLETE`，`Physical PASS` 由人工签核 |

---

## 三、内置 14 个专项参考模块（AI 按需自动加载）

`fluent-sim-flow` 将各细分领域的专业规范拆分在 `skills/fluent-sim-flow/references/` 中，AI 在进入对应环节时按需读取：

| 类别 | 专项参考模块 |
| --- | --- |
| **几何与网格** | [geometry.md](../../skills/fluent-sim-flow/references/geometry.md) · [meshing.md](../../skills/fluent-sim-flow/references/meshing.md) · [freecad-modeling.md](../../skills/fluent-sim-flow/references/freecad-modeling.md) |
| **物理、收敛与恢复** | [physics.md](../../skills/fluent-sim-flow/references/physics.md) · [convergence.md](../../skills/fluent-sim-flow/references/convergence.md) · [recovery.md](../../skills/fluent-sim-flow/references/recovery.md) |
| **验证、参数化与优化** | [validation.md](../../skills/fluent-sim-flow/references/validation.md) · [parametric.md](../../skills/fluent-sim-flow/references/parametric.md) · [optimization.md](../../skills/fluent-sim-flow/references/optimization.md) |
| **交付、审查与平台适配** | [report.md](../../skills/fluent-sim-flow/references/report.md) · [multi-model-review.md](../../skills/fluent-sim-flow/references/multi-model-review.md) · [memory-flywheel.md](../../skills/fluent-sim-flow/references/memory-flywheel.md) · [v242-sp0-compat.md](../../skills/fluent-sim-flow/references/v242-sp0-compat.md) · [layered-mcp.md](../../skills/fluent-sim-flow/references/layered-mcp.md) |

---

## 四、给用户的典型自然语言触发 Prompt

```text
请使用 fluent-sim-flow 技能，在【项目父目录】为我推进【项目名】的完整仿真。
原始资料是【STEP 路径或图纸路径】和【工况表】，我想回答的核心问题是【例如：出口压降是否 <= 90 Pa】。
请先在 L0–L1 做只读体检、量级核算（Re、Ma、h0）与方案规划，给出网格路线、收敛判据与预算，等我确认后再冻结 Run 并分阶段向我提交带外批准步骤。
```

> 更多可直接复制的行业场景 Prompt，请查看 [**通用 Prompt 库**](../prompts/README.md)。
