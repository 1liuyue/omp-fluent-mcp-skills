# OMP Fluent

**面向 Ansys Fluent 2024 R2 (v242) 的 AI 原生 CFD 工程仿真平台**

[English README](README.md) · [三步保姆级 AI 安装指南](docs/getting-started/README.md) · [20 个可复制 Prompt](docs/prompts/README.md) · [独立演示算例库](demo/README.md) · [FreeCAD 流体域建模生态](docs/ai/freecad-geometry.md)

OMP Fluent 让 AI Agent 能够通过 **29 个扁平纯注解分层 MCP 工具** 驱动 Ansys Fluent 完成从 **FreeCAD 流体域建模 → 三选一网格划分 → 冻结物理规格受控求解 → 多证据验证 → PyVista/ParaView 科研出图与报告交付** 的全流程可追溯仿真。

---

## 你可以直接这样对 AI 说

> “请使用 `fluent-sim-flow` 对我晋级后的 STEP 几何完成稳态 CFD 仿真：先做量级核算与记忆召回，向我申请带外 Permission Grant；按工况选择合适网格方法并通过质量门禁；所有求解器修改走 Saga `dry_run` + 事务提交；最后核验质量守恒、壁面 $y^+$，输出统一色标组合图与 `figure_manifest.json`。”

## 核心能力一览

- **Fluent 24.2 SP0 适配与 4 轴诚实报告**：`omp-fluent profile generate|verify` 诚实区分 `official_support`（`unsupported-below-sp05`）与本机实测兼容性；许可就绪严格以功能探针 `PROBE_PASS` 为准（**不设 `HashMismatch` 阻断门禁**）。
- **L0–L5 六层 29 工具 MCP（`omp-pyfluent-mcp`）**：稳定 `tools/list`、100% 纯 `readOnlyHint`/`destructiveHint` 注解、按 `(session_id, run_id)` 隔离写门禁；兼容 **OMP、WorkBuddy、豆包、Antigravity、Claude Code、VS Code** 等支持 MCP 的 AI 客户端接入；**激活授权与签发 `Physical PASS` 必须经带外 CLI 人工确认**。
- **单一统一发行包（`omp-fluent-mcp`）**：无 `standard/strict` 或 `core/full` 产品分叉；Fluent、PyVista、ParaView、FreeCAD、Gmsh 均按需探测，缺失诚实报 `unavailable`。
- **不可变 `projects/<slug>/` 与安全清理检查点**：`inputs/` 全程只读、FreeCAD 草稿经双签核 `promote-geometry` 晋级、`--from-parent` 构建 Run DAG 血缘、`cleanup-run` 实时重算 `solve/final/` SHA-256 且永不删除终产与 `.evidence/state.db*`。
- **渐进式 `memory/` 与踩坑免疫飞轮**：38 张规范 MD+YAML 卡片（含 28 条 Fluent 24.2 SP0 实战踩坑），动态 L0/L1/L2 按需召回，支持 `user/*` 与 `project/<slug>/*` 显式 `overrides` 叠加，隔离区 `candidates/` 经人工审阅晋级。
- **三种正交网格方法**：`fluent-watertight-polyhexcore`（默认主力）、`gmsh-hxt-bl-poly`（离线开源 + Fluent 多面体转换，含 AGPLv3 提示）、`external-mesh-import`。
- **双后端科研出图与确定性防错**：7 类单图 + 9 套通用组合图模板、PyVista + ParaView `pvpython --batch` 双后端、ROI 非空白/文本碰撞/共享色标截断/清单哈希自动审计。
- **轻量三角色多模型审查**：按风险分级调度（`cfd-planner` Gemini / `cfd-runner` DeepSeek / `cfd-reviewer` GPT，可在 `.omp/config.yml` 自由替换模型）。

## 三分钟零许可快速体验

无需安装 Ansys Fluent 或许可证即可完整体验平台能力并跑通 6 个 Tier A 离线演示：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m omp_fluent_mcp.cli doctor --json
.\.venv\Scripts\python.exe demo\run_tier_a.py
.\.venv\Scripts\python.exe scripts\check_all.py --group all
```

需要手把手让 AI 帮你完成本机配置（项目配置 → OMP Agent 安装 → 多模型接入），请直接打开 [三步保姆级安装指南](docs/getting-started/README.md)。

## 架构与协作文档

- [29 工具分层契约](docs/architecture/tool-surface-contract.md) · [SQLite 台账与 Saga 补偿事务](docs/architecture/storage-and-saga.md) · [安全威胁模型](docs/architecture/threat-model.md)
- [多模型角色审查与控制边界](docs/ai/multi-model-review.md) · [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md) · [更新日志](CHANGELOG.md)
