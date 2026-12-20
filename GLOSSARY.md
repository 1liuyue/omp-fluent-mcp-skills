# GLOSSARY — OMP Fluent 领域统一术语表

本表冻结项目核心术语，确保代码、文档、Skill、MCP 工具与审查记录口径一致。

- **RunStore (`state.db`)**：位于 `.evidence/state.db` 的 SQLite 本地事务台账，是单次运行元数据、单调事件 `seq`、授权、门禁、事务状态与产物索引的**唯一写入真源**。
- **Read-Only Projection**：由 `RunStore` 确定性导出的只读文件（`run.json`、`manifest.json`、`README.md`、`.evidence/events.jsonl`、`runs/INDEX.md`），严禁业务代码反向修改。
- **Saga Compensating Transaction**：面向外部 Fluent gRPC 进程的补偿事务（`pending → checkpoint → apply → readback → verify → committed`）。不声称跨进程 ACID；若崩溃或回滚未证实，必须落入 `unknown-interrupted` 并由人工经 `omp-fluent recover-tx` 对账。
- **Mechanical Verdict**：自动化校验器给出的裁决，枚举严格限定自 `omp_platform.verdicts`（`PASS` / `EVIDENCE-COMPLETE` / `FAIL` / `FAIL-ACCEPTED` / `UNKNOWN` / `N/A` / `BLOCKED`）。机械校验最高仅达 `EVIDENCE-COMPLETE`。
- **Physical PASS**：具名人工经非仅看回执的独立复核后，通过**带外通道**（`omp-fluent gate approve` 或宿主非 LLM 确认令牌）签发的物理通过裁决。
- **Delegated PASS**：在带外激活的 `full-delegation` `Permission Grant` 有效期内签发的委托通过，显式区别于 `Physical PASS`。
- **Permission Grant**：针对单次运行的最小权限访问控制（ACL），含 `read-only`、`write-approved`、`full-delegation` 及可选 `allow_actions` 子集。MCP 内只能发起 `propose_grant`（带 `challenge_nonce`），激活必须走带外批复。
- **Workflow Layer (`L0–L5`)**：按仿真流程划分的 6 层接口面（`L0 env`、`L1 frame`、`L2 mesh`、`L3 solve`、`L4 post`、`L5 deliver`），按 `(session_id, run_id)` 隔离；只读 `[R]` 跨层自由，写/删 `[W]/[A]/[D]` 严格按层门禁。
- **Canonical Memory Source**：仓库根 `memory/`（命名空间 `omp-public/*`，Markdown + YAML Frontmatter，推 GitHub 并在构建 wheel 时打包为 `_bundled_memory/`）。
- **Runtime Memory Overlay**：用户本地（`user/*`）与项目私有（`project/<slug>/*`）记忆叠加层，通过显式 `overrides` + `base_version` + `rationale` 定制公共卡片。
- **Pitfall Replay Flywheel**：从 `error → rollback → adjusted success` 回执链与诊断记录中蒸馏 60–80 token 微坑位卡至 `memory/candidates/`，经脱敏校验与人工复核晋升到 `memory/pitfalls/` 并主动召回的免疫机制。
- **BatchSubprocessRunner**：基于 `AsyncJob` + 批量 `job.json`/`result.json` + Windows Job Object 的隔离外部进程执行器，进程完成即退出释放全部资源，替代常驻进程池。
- **Gate Suite A / Gate Suite B**：双套解耦验收门禁——Suite A 为零 Fluent 开源发布门禁（CI 必跑），Suite B 为本机实机资格验证门禁（按许可与外部适配器执行）。
