# P8 双轨发布门禁验收报告（OMP Fluent v4.2 洁净重构）

> **历史验收归档说明**：本文为 2026-12-20 P8 阶段快照；后续已将旧 `demo/run_tier_a.py` 替换为基于 6 个官方 PyFluent 迁移案例的 `Suite A v2`（见 [demo/README.md](../../demo/README.md)）。

- **验收日期**：2026-12-20
- **重构工作区**：`omp-rebuild`（独立全新 Git 仓库，源仓库 `omp` 全程零修改，当前全部提交均在本地 `main`，未推送远程）
- **机械验收结论**：`EVIDENCE-COMPLETE`（待你人工复核后签发最终 `Physical PASS`）

---

## 一、双轨发布门禁实测回执（`scripts/verify_release_gates.py --suite both`）

### Gate Suite A：开源无许可发布门禁 — **PASS**

| 检查项 | 状态 | 说明 |
| --- | --- | --- |
| `git diff --check` | **PASS** | 零空白符与合并冲突标记 |
| `scripts/check_all.py --group all` | **PASS** | `architecture` G1+G2+G3（0 违规）、`memory`（38 规范卡 / 28 踩坑卡）、`tool-surface`（29 工具 4 方一致）、`skills`（4 用户 + 2 内部 / 14 子模块）、`markdown-links`（零断链）、`compileall`、`unittest`（**59/59 OK**） |
| `demo/run_tier_a.py` | **PASS** | 6 个零许可离线演示案全部跑通，产物隔离落盘至 `demo/.runs/tier-a/` |
| `omp-fluent walk-m0` | **PASS** | 端到端纵向闭环（`doctor → create_run → propose/approve_oob → connect → dry_run → Saga commit → save_reload → disconnect → report_build`）全绿 |

### Gate Suite B：本机有许可 Fluent 资格验证门禁 — **SKIPPED_HOST_UNAVAILABLE**

- 探测结果：`AWP_ROOT242` 为 `available`；当前全局 `py -3.12` 未安装 `ansys-fluent-core`（严格遵守不修改全局 Python 原则）。
- 不阻断开源 Suite A 发布；在独立 `.venv` 中执行 `pip install -e ".[all]"` 与 `omp-fluent profile generate` 后，即可运行 3 个 Tier B 核心实算验收案（`01-laminar-channel-exact`、`02-mixing-elbow-species`、`03-figures-suite`）。
- 许可策略：仅以功能签出探针 `PROBE_PASS` 为准，**不设 `HashMismatch` 阻断门禁**。

---

## 二、16 条原始需求 + 4 条补充约束验收矩阵

| # | 需求 / 约束 | 核心交付制品 | 状态 |
| --- | --- | --- | --- |
| 1 | Fluent 24.2 SP0 适配与官方 PyFluent 对齐 | `src/pyfluent_mcp_compat/profile.py`、`.omp/runtime/pyfluent-profiles/v242-sp0/official-parity-matrix.json` | `EVIDENCE-COMPLETE` |
| 2 | `projects/<slug>/` 分阶段记录与安全自动清理检查点 | `src/omp_platform/project/{manager,cleanup,artifact_view}.py`、`projects/_template/` | `EVIDENCE-COMPLETE` |
| 3 | 仓库根 `memory/` 按需查阅并整体推 GitHub + 打入 wheel | `memory/`（38 张 MD+YAML 卡片）、`src/omp_platform/memory/store.py`、`pyproject.toml` | `EVIDENCE-COMPLETE` |
| 4 | 踩坑 → 蒸馏 → 隔离 → 晋级 → 召回免疫记忆库 | `src/omp_platform/memory/flywheel.py`、28 张 `memory/pitfalls/PF-*.md`、`memory/candidates/` | `EVIDENCE-COMPLETE` |
| 5 | 通用 `fluent-sim-flow`、许可恢复与 Skill 瘦身去重 | `skills/`（4 用户 Skill）+ `.omp/skills/`（2 内部 Skill）+ `scripts/check_skills.py` | `EVIDENCE-COMPLETE` |
| 6 | 独立 `demo/` 演示算例库（与 `projects/` 隔离） | `demo/tier-a/`（6 案 + `run_tier_a.py`）+ `demo/tier-b/`（3 案），输出落 `demo/.runs/` | `EVIDENCE-COMPLETE` |
| 7 | 清晰可沿用标准根 `src/` 架构 | `src/{omp_platform,pyfluent_mcp_compat,omp_fluent_mcp}`、根 `pyproject.toml`、`tests/` | `EVIDENCE-COMPLETE` |
| 8 | L0–L5 分层 MCP（29 扁平纯注解工具） | `src/pyfluent_mcp_compat/{catalog,layers,server}.py`、`scripts/check_tool_surface.py` | `EVIDENCE-COMPLETE` |
| 9 | 专项能力以 `references/` 子模块按需加载 | `skills/fluent-sim-flow/references/`（14 个子模块，零孤儿文件） | `EVIDENCE-COMPLETE` |
| 10 | 可复制 Prompt 示例库 | `docs/prompts/README.md`（20 条实战 Prompt）+ `benchmarks/prompts/`（8 评测用例） | `EVIDENCE-COMPLETE` |
| 11 | 单图 + 合理组图与确定性视觉防错 | `src/omp_platform/viz/{templates,renderer,audit}.py`（7 单图 + 9 通用组图模板） | `EVIDENCE-COMPLETE` |
| 12 | 三段式保姆级 AI 安装配置文档 | `docs/getting-started/{README,01-project-config,02-omp-agent,03-model-connect}.md` | `EVIDENCE-COMPLETE` |
| 13 | FreeCAD 仅建流体域 + 自动标注 + 双签核晋级生态 | `docs/ai/freecad-geometry.md`、`omp-fluent promote-geometry` | `EVIDENCE-COMPLETE` |
| 14 | 轻量三角色多模型审查（Gemini/DeepSeek/GPT 可换） | `.omp/config.example.yml`、`.omp/agents/*.md`、`docs/ai/multi-model-review.md` | `EVIDENCE-COMPLETE` |
| 15 | 单一统一核心发行（无产品模式分叉） | `pyproject.toml` 单核心 wheel + optional extras + `CapabilityProbe` 诚实 `unavailable` | `EVIDENCE-COMPLETE` |
| 16 | 3 种正交网格划分方法 | `src/omp_platform/meshing/methods.py`、`scripts/{gmsh_step_mesh,fluent_poly_ingest}.py` | `EVIDENCE-COMPLETE` |
| +1 | 不设许可 `HashMismatch` 阻断门禁 | `skills/ansys-license-recovery/SKILL.md`、`src/pyfluent_mcp_compat/profile.py` | `EVIDENCE-COMPLETE` |
| +2 | 支持 ParaView（`pvpython --batch`）双后端出图 | `src/omp_platform/viz/renderer.py`（PyVista + ParaView） | `EVIDENCE-COMPLETE` |
| +3 | 严格普适性（零单算例/烟囱硬编码） | `scripts/check_architecture.py` G3 守门员 0 违规 | `EVIDENCE-COMPLETE` |
| +4 | SQLite 唯一真源、Saga 补偿、路径/子进程安全边界 | `run_store.py`、`saga.py`、`security/{paths,subprocess_runner}.py`、`batch_runner.py` | `EVIDENCE-COMPLETE` |
