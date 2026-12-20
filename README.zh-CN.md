# OMP Fluent

**面向 Ansys Fluent 2024 R2 (v242) 的 AI 原生 CFD 工程仿真平台。**

> 当前阶段：**P0 基线已冻结**（v4.2 洁净重构蓝图）。详见 [rebuild-v3-optimal-plan.md](docs/rebuild/rebuild-v3-optimal-plan.md) 与 [p0-baseline.md](docs/rebuild/p0-baseline.md)。

- **单一核心发行**：单一核心 Wheel（`omp-fluent-mcp`，官方 `mcp` SDK + `Pydantic v2`，根 `src/` 布局），工作站一键 `pip install -e ".[all]"`，外部软件（Fluent 24.2 SP0 / DPF / Workbench / Gmsh / FreeCAD / ParaView）由 `CapabilityProbe` 自动探测，缺失诚实报 `unavailable`。
- **L0–L5 分层 MCP**：29 个扁平、100% 纯注解工具；只读跨层自由，写/删/签核严格按 `(session_id, run_id)` 层级与带外人工授权拦截。
- **可靠台账与补偿事务**：SQLite `.evidence/state.db` 唯一写入真源 + 只读 JSON 投影 + 外部 Fluent Saga 补偿事务（崩溃或回滚未证实必落 `unknown-interrupted`）。
- **可进化记忆与免疫飞轮**：根 `memory/` 采用 Markdown + YAML Frontmatter，推 GitHub 并随 Wheel 打包，配套候选隔离的 Pitfall Replay Flywheel。

## 本地静态门禁

```powershell
py -3.12 scripts/check_all.py --group static
git diff --check
```
