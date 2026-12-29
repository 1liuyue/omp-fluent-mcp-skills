# Skill 详解：`fluent-sim-flow`（CFD 全流程仿真编排）

[← 返回 Skills 技能中心](README.md) · [查看原始 SKILL.md](../../skills/fluent-sim-flow/SKILL.md) · [下一个：fluent-data-offline →](fluent-data-offline.md)

`fluent-sim-flow` 按用户指定的范围组织规划、冻结、建网、后台作业与交付。L0–L5 是工具层，不是六个审批步骤。只要方案就不冻结；明确要实算时由助手按任务自动准入，核对停止要求、资源、运行绑定和证据。详见[受控执行](../usage/02-approval-and-solve.md)。

---

## 一、什么时候该用 / 不该用

- **适用场景**：
  - 从图纸、STEP 几何或已有 Case/Data 发起新的稳态仿真、续算、三网格无关性（GCI）或多负荷参数研究。
  - 需要 `inputs/` 不可变归档、冻结规格、按任务自动执行与证据留痕的正式工程/科研任务。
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
| **L1 (`frame`)** | 核算 $Re/Ma/h_0$、登记原始任务与几何、冻结 `spec-snapshot.json` | 原件只读哈希锚定；AI 按任务使用带外 CLI 自动准入，不需操作者批准 |
| **L2 (`mesh`)** | 审计 STEP（非 ASCII / `BREP_WITH_VOIDS`）、在 3 种正交网格间选型、通过质量门禁并持久化端口面积 | 负体积硬阻断；单位缩放双检防双倍缩放 |
| **L3 (`solve`)** | 预览不连接；空闲后端入队，Worker 认领后执行。只要求排队就不启动 Worker | 受控单变量恢复；未知事务冻结，失联不是退出证明 |
| **L4 (`post`)** | 由 `flux_audit` 与 `validation_audit` 复核适用的守恒、近壁、GCI 和实测依据 | 分清明确未通过与缺证，不能把缺失值填 `0` |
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
请先在 L0–L1 做只读体检、量级核算（Re、Ma、h0）与方案规划，核对网格路线、收敛判据与预算，然后冻结 Run 并自主完成网格、求解、核验与交付。
```

> 更多可直接复制的行业场景 Prompt，请查看 [**通用 Prompt 库**](../prompts/README.md)。
