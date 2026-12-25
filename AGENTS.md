# AGENTS.md — OMP Fluent 协作者操作规范（v4.2）

默认用中文沟通和记录审查结论。代码、路径、字段名、命令与枚举保留英文原文。完整重构蓝图见 [rebuild-v3-optimal-plan.md](docs/rebuild/rebuild-v3-optimal-plan.md)。

## 1. 不可关闭的机械安全底线

1. **不可变源输入**：`projects/<slug>/inputs/` 全程只读；FreeCAD 草稿仅写入 `projects/<slug>/work/geometry/`，双签核后经 `promote-geometry` 哈希晋级入 `inputs/geometry/`。
2. **受控写入与防自授权**：公开 `run_code` 默认关闭；Fluent 状态变更一律经 `CaseSpecIR` 单一编译器与 `cfd_transaction`（Saga 补偿事务：`pending → checkpoint → apply → readback → verify → committed`，崩溃或回滚未证实必落 `unknown-interrupted` 并冻结所有写工具，仅允许 `solve_control(action="interrupt")` 与带外 `omp-fluent recover-tx`）。`spec-snapshot.json` 哈希锚定在 `state.db` 并在 `cfd_transaction` / `flux_audit` 双向 fail-closed 核验。MCP 内 AI 只能发起 `grant_manage(action="propose", allow_actions=...)` 或推进机械裁决 `EVIDENCE-COMPLETE`，**激活 Grant 与签发 `Physical PASS` 必须走带外 CLI（支持 `run_id` 绑定 HMAC `--approval-token` 与 `--require-tty` 交互确认）**。
3. **诚实数据与单位**：缺失字段、失败读取与 `NaN`/`Inf` 永不记为 `0` 或成功；未确认单位的网格包围盒一律记为 `bbox_raw` + `coord_unit="unknown"`。
4. **严格普适性、跨项目隔离与会话所有权**：`src/`、`scripts/`、`skills/`、`memory/` 与组图模板零硬编码项目名、专属几何尺寸或单算例脚本；新建仿真任务除非用户显式指定历史项目路径，**严禁自动扫描或读取 `projects/` 下其他无关算例的报告/数据/脚本**（防止盲测污染）；仅关闭本服务自有会话/进程树，含口令的 `server-info` 禁入日志与仓库。
5. **通用底座优先与非全托管接入**：即使某前沿算例物理模型超出声明式 `CaseSpecIR` 暂需自定义脚本，也**必须优先复用平台零授权只读能力**（`env_probe`、`memory_query`、`api_discover`、`mesh_audit`、`omp-fluent mesh-check`、`omp-fluent reopen-check`）并将外部产物经 `omp-fluent ingest-run` 纳入 `RunStore` 取证链，禁止从零手写一次性解析脚本或完全脱管。
6. **许可与 Profile 哈希分离**：许可就绪只看功能签出探针 `PROBE_PASS`，**不设 `HashMismatch` 阻断门禁**（如实留存原记录，不伪报通过）；运行时 `profile-lock.json` 哈希变化须重跑 SP0 验证。

## 2. 按任务风险轻量调度

| 任务类型 | 调度方式 |
| --- | --- |
| 仓库开发、文档维护、离线测试、只读体检、快速出图 | 主会话直接完成（0 额外代理），留存回执并目视核对图件 |
| 复核已有结果、争议复盘、仅审图 | 仅派 `cfd-reviewer`（只读磁盘证据，不重跑） |
| 常规新算例、标准设置、续算 | `cfd-planner` → `cfd-runner` → `cfd-reviewer`（终审） |
| 改网格、物理模型、边界条件、正式交付 | `cfd-planner` → `cfd-reviewer`（预审）→ `cfd-runner` → `cfd-reviewer`（全新上下文异质终审） |

角色模型在 `.omp/config.yml` 配置（模板见 `.omp/config.example.yml`），回退链严禁跨入审查模型族。

## 3. 统一命名与分层 MCP

- **对外命名**：PyPI 包 `omp-fluent-mcp` · MCP 配置键与 CLI `omp-fluent` · MCP stdio 入口 `omp-pyfluent-mcp`。
- **L0–L5 稳定 29 工具面**：所有 `[R]` 只读工具跨层随时可用；所有 `[W]/[A]/[D]` 写/鉴权/清理操作按 `(session_id, run_id)` 当前层与带外激活的细粒度 `Permission Grant`（`allow_actions`）严格校验（越层返回 `layer_blocked`，越权返回 `permission_denied`）。
- **单一核心发行**：无 `standard/strict` 或 `core/offline/full` 产品模式分叉；外部软件（Fluent 24.2 SP0、DPF、Workbench、Gmsh、FreeCAD、ParaView `pvpython`）由 `CapabilityProbe` 探测，缺失诚实报 `unavailable`。

## 4. 存储与自检门禁

- **运行台账**：`.evidence/state.db`（SQLite `SCHEMA_USER_VERSION = 3`，本地用 `WAL`，同步盘告警降级 `DELETE`）是唯一写入真源，持久记录 `grants.approval_method`（含 `challenge_nonce` 3600s TTL）、`recovery_state`、`run_kv`（边界参考面积与冻结规格哈希）；根目录 `run.json`、`manifest.json`、`README.md` 与 `.evidence/events.jsonl` 为只读投影。
- **记忆体系**：仓库根 `memory/`（Markdown + YAML Frontmatter，`omp-public/*`）为规范源，构建 wheel 自动打入包内（排除 `candidates/*.md`）；`user/*` 与 `project/<slug>/*` 叠加层通过显式 `overrides` 定制。
- **静态与发布门禁**：提交前执行 `python scripts/verify_release_gates.py --suite A`（覆盖 `git diff --check`、6 项静态护栏、全量单元测试、6 案例离线演示与 M0 纵向冒烟），或快速执行 `python scripts/check_all.py --group static` 与 `git diff --check`。
