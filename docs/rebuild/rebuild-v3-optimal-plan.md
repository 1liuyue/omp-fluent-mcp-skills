# OMP Fluent 重构最优实施方案（v4.2 最终定稿）

> **历史蓝图归档说明**：本文档记录 v4.2 洁净重构初期架构蓝图；文内旧演示目录 `demo/tier-a` / `demo/tier-b` 已在后续 PyFluent 官方案例迁移中退役，现行 6 官方案例与门禁请以 [demo/README.md](../../demo/README.md) 为准。

- **目标仓库**：`E:\case\omp-rebuild`（洁净新建，不背负历史包袱）
- **参考仓库**：`E:\case\omp`（全程只读，仅提炼架构经验、已验证物理/工具缺陷与可复用资产，**不盲目拷贝脏工作树脚本，不迁移旧 run**）
- **定位**：面向“单发行版全能力、分层 MCP、可进化记忆飞轮、多方法网格、自动化流体域建模、轻量异质多模型审查”的最优落地架构蓝图
- **语言规范**：默认中文沟通与文档记录；代码、路径、字段名、命令、枚举与工具名保留英文原文。

---

## 1. 核心架构原则与顶层决策（Frozen Decisions）

相比 v2 计划的“白名单搬运 + 局部修补”，v3 采用**洁净重构（Clean-Slate Rebuild）**，冻结以下 **15 条**顶层架构决定：

| 维度 | v4.2 最优决定 | 相比旧仓/v2 计划的根本优势 |
|---|---|---|
| 1. 发行模型（#15） | **单一核心 Wheel（官方 `mcp` SDK + `Pydantic v2`，标准根 `src/` 布局）+ Optional Extras（`[fluent]`、`[figures]`、`[all]`）+ External Adapters**。统一命名：包名 `omp-fluent-mcp`、MCP 配置键与 CLI `omp-fluent`、stdio 服务入口 `omp-pyfluent-mcp` | 零发行版选择成本；去掉冗余 `packages/` 嵌套与命名混用；彻底解耦 `ansys-fluent-mcp` 私有变更；核心包秒装、`< 0.3s` 冷启动 |
| 2. 控制平面（#8） | **L0–L5 仿真流程分层（29 个扁平、100% 纯注解工具，零读写混装）+ 稳定 `tools/list`（~6–7k Token）+ 只读跨层自由 / 写操作按 `(session_id, run_id)` 严格按层门禁 + 带外人工批复授权/签核 + `AsyncJob` + SQLite 台账** | 杜绝 AI 自授权/自签 `PASS` 漏洞、保留完整 MCP `readOnlyHint`/`destructiveHint` 语义、杜绝 `oneOf` 兼容坑与切层死循环 |
| 3. 存储与外部事务（#2） | **SQLite（本地 NTFS/ext4 用 `WAL`，同步盘告警/降级 `DELETE`）+ `PRAGMA user_version` 迁移 + `projection_dirty` 标志**作为唯一写入真源（`.evidence/state.db`）；根目录 `run.json`/`manifest.json` 为只读投影；**外部 Fluent 写操作诚实建模为补偿事务（Saga）**，崩溃或回滚未证实必落 `unknown-interrupted` | 避免 OneDrive/同步盘 `-shm` 损坏、投影静默过期和未来 Schema 升级断裂；真正实现本地台账原子提交与外部求解器崩溃止损 |
| 4. 记忆分层（#3） | **Markdown + YAML Frontmatter（`.md` 卡，不提交 `index.json`，启动/构建动态生成 L0 索引）**；明确区分 **Canonical Source（根 `memory/`，`omp-public/*` 命名空间，构建打入 wheel）** 与 **Runtime Overlay（`user/*`、`project/<slug>/*`，支持显式 `overrides`）** | GitHub PR 可读性与 Diff 体验提升 10 倍，彻底消灭 `index.json` 合并冲突，同时保持 L0/L1/L2 极低 Token 召回 |
| 5. 免疫飞轮（#4） | **Pitfall Replay Flywheel**：统一 MD+YAML Schema v2，从 `error → rollback → adjusted success` 回执链自动蒸馏 **60–80 token 微坑位卡**，**强制候选隔离（`memory/candidates/`）→ 脱敏与回归校验 → 具名人工复核晋升 → 按 `(solver_type, turbulence, error_code)` 精准召回 Top 1–2 条** | 彻底修复旧仓 `distill_pitfall.py` 字段错位与直写漏洞，越用越稳且极省 Token |
| 6. 网格体系（#16） | **3 类正交网格策略 + 按物理/网格工况参数化的质量门禁（`MeshProfile`）**，按方法隔离在 `setup/mesh/<method>/` | 覆盖商业原生主力 / 开源参数化无 Meshing 许可 / 第三方通用导入（`external-mesh-import`，显式记录 `producer_tool` 与 `mesh_topology`） |
| 7. 建模生态（#13） | **FreeCAD 双模式流体域建模闭环**（交互 GUI `FreeCADMCP` + 无头 `freecadcmd` 批量重导；草稿全进 `projects/<slug>/work/geometry/`，AI+人工双签核后再哈希晋级到不可变 `inputs/geometry/`） | 彻底消除“只读 `inputs/` 又被写入脚本”的矛盾，同时支持无桌面窗口复现 |
| 8. Skill 体系（#5/#9） | **4 个独立入口 Skill + 紧凑 `references/` 子模块**（吸收 `cavoiie/fluent-cfd-skill` 与 `ansys/pyfluent` / `pyfluent-mcp` 最佳实践）；消除 `skills/` 与 `.omp/skills/` 的 4 份重复副本 | 上下文开销最低，单一真源，验证技能与用户技能物理分离 |
| 9. 多模型审查（#14） | **三角色独立配置（Gemini 规划 / DeepSeek 执行 / GPT 审查，可自由替换）+ 禁跨组 fallback + 风险分级轻量调度** | 日常只读任务零额外代理开销；高风险任务强制全新上下文异质终审 |
| 10. 工程底座 | **洁净架构壳（重写 SQLite `RunStore`/Saga/Security/官方 `mcp` SDK/MD+YAML `memory`/CLI/Scripts）+ 精选移植验证数学核**（移植并修复 `gci`/`yplus`/`step_audit`/`mesh_audit` (`bbox_raw`)/`operating_point`/`field_validation`/`recovery`）+ **先通 M0 最小纵向闭环** + **v1.0/v1.1 明确切分** | 兼顾架构洁净与 1,189 测试沉淀的数值准确性；先跑通脊柱，不因特性膨胀延期 |
| 11. 两类哈希边界 | 严格区分：**① 许可组件诊断哈希**（**不加入 `HashMismatch` 阻断门禁**，只认真实签出 `PROBE_PASS`，原记录如实存档不伪报通过）vs **② 运行时 Profile/API Tree 契约哈希**（`profile-lock.json` 变化须重验 SP0 接口兼容性） | 彻底消除“不以 HashMismatch 阻断 vs profile-lock 变化停机”的口径混淆 |
| 12. 双后端出图 | 离线出图同时支持 **`PyVista / VTK / Matplotlib`（默认内置）** 与 **`ParaView`（`pvpython --batch`，可选外部出版级 3D/2D 渲染）**，共用同一套 `review_subject` 与 4-Pass 验收管线 | 兼顾零外部依赖快速出图与复杂多面体 CFF 大网格的高保真渲染 |
| 13. 严格普适性 | **核心仓库零特定算例脚本**。根 `scripts/`、`src/`、`skills/`、`memory/` 与组图模板必须 100% 几何/算例无关，通过参数或配置驱动；任何针对单个具体项目的建模、截面坐标、工况与批处理脚本一律隔离在 `projects/<slug>/scripts/`（`.gitignore`） | 保证平台可长期复用于任意 CFD 领域，CI 自动拦截硬编码项目名、专属几何尺寸与单算例脚本 |
| 14. 物理规格编译 | 默认**单运行冻结绑定**（`create_run` 自动读取 `project.json` 并在 `run/input/spec-snapshot.json` 冻结 `spec_sha256`，中途修改触发 `spec_drift`；另支持可选进程级 `omp-pyfluent-mcp --spec <path>`）：按物理工况在 `cfd_transaction` 提交前做量纲/流量/热负荷积分预检（不适用项判 `N/A`），求解后输出“规格达标矩阵” | 解决多项目共享全局 `.mcp.json` 与中途改规格漂移问题，把物理约束变为硬防错 |
| 15. 分支式 Run 演进 | **v1.0** 在 `run.json` 原生保留零拷贝 `parent_run` + `checkpoint_sha256` + `patch.json` 指针，严禁复制/覆盖父 `.cas.h5`；**v1.1** 扩展为完整自动 `ΔV/ΔT` 差值场拼图与多分支 GCI 编排 | v1.0 零额外复杂度即可防覆盖省空间，v1.1 无缝平滑升级 |

---

## 2. 总体系统架构

```mermaid
flowchart TD
    USER["用户（自然语言 / 2D 图纸 / Prompt 库）"] --> OMP["OMP Agent 多模型编排"]
    subgraph ROLES["轻量风险分级多模型角色（.omp/config.yml，可替换）"]
        P["cfd_planner (Gemini)\n规划 / 建模方案 / 网格选型"]
        R["cfd_runner (DeepSeek)\n独占实时会话 / 事务执行"]
        V["cfd_review (GPT)\n预审 / 诊断 / 全新上下文终审"]
    end
    OMP --> ROLES

    ROLES --> SKILLS["Skill 层（skills/）\n4 个入口 + references/ 渐进加载"]
    ROLES --> MEM["统一 Memory 与 Pitfall 层（根 memory/）\nL0 索引 → L1 预算包 → L2 卡片"]

    ROLES --> MCP["统一发行 MCP 服务（omp-fluent-mcp，无模式分叉）\nL0 环境/记忆 → L1 项目/权限 → L2 几何/网格 → L3 求解 → L4 后处理 → L5 图件/交付"]

    MCP --> CORE["安全与并发内核（omp_platform）\nSQLite RunStore · Saga 补偿事务 · 路径/进程沙箱 · AsyncJob · BatchSubprocessRunner · CapabilityProbe"]

    CORE --> PROBE["运行时能力适配（按需探测，缺失即 unavailable）"]
    PROBE --> F242["Fluent 2024 R2 SP0\n(PyFluent + 本机 Profile Lock)"]
    PROBE --> FCAD["FreeCAD MCP\n(可选 GUI 127.0.0.1:9875)"]
    PROBE --> GMSH["Gmsh 独立环境\n(OMP_GMSH_PYTHON)"]
    PROBE --> DPF["DPF / Workbench\n(独立虚拟环境)"]
    PROBE --> VIZ["PyVista / VTK / Matplotlib\n(默认零许可离线渲染与组图)"]
    PROBE --> PV["ParaView (pvpython)\n(可选零许可出版级 3D/2D 渲染)"]

    CORE --> FS["洁净文件布局\nprojects/<slug>/ (真实项目) | demo/.runs/ (演示隔离)"]
```

### 2.1 对 #15 的精准定义：单一核心发行 + 四维正交控制（不把授权误称为“模式”）

旧仓把“装什么功能”“暴露多少工具”“多严格治理”“是否需要许可”全揉进了 `policy=standard|strict` 和 `tool_profile=minimal|core|offline|meshing|solver|post|research|full`，导致用户困惑、文档分裂。v3.1 将其拆清为**四个正交机制**：

1. **单一核心 Wheel（官方 `mcp` SDK + `Pydantic v2`）+ Optional Extras + External Adapters**：只有一个核心 Python 包与一个 MCP 入口（`omp-pyfluent-mcp`），核心仅依赖轻量标准库（`mcp`、`pydantic>=2`、`numpy`、`h5py`、`scipy`、`pillow`、`pyyaml`），**不强耦合 `ansys-fluent-mcp` 私有实现**。`ansys-fluent-core` 放在 `[fluent]` extra 并懒加载在 `backends/fluent_live.py`；工作站一条 `pip install -e ".[all]"` 装齐 `[fluent,figures]`，纯 CI/无 Fluent 机装 `.` 或 `.[figures]`（无产品模式分叉，同时提供 `uv.lock` / `constraints-win-py312.txt` 锁版本）。需独立安装/许可的外部软件（Fluent 24.2 SP0、DPF、Workbench、Gmsh、FreeCAD、ParaView）称为 **External Runtime Adapters**。
2. **运行时能力探测（Capability Discovery）**：启动时由 `CapabilityProbe` 自动探测各外部适配器与许可证可用性，输出结构化 `capabilities` 矩阵。缺失适配器时调用返回结构化 `capability_unavailable` 与精确修复指引（绝不崩溃、绝不伪造成功）。
3. **机械安全底线（Always-On Safety Floor，不可关闭）**：
   - 源输入 `inputs/` 严格只读（结合真实路径解析、符号链接/junction/UNC 拦截与 SHA-256 核验）；
   - 公开任意代码执行 `run_code` 默认关闭，所有 Fluent 状态修改只走 `apply_cfd_transaction`（预演摘要 → 检查点 → 执行 → 回读 → 失败回滚/标记 `unknown-interrupted`）；
   - 缺失字段、非有限值（`NaN`/`Inf`）、失败读取绝不强转为 `0` 或成功；
   - 仅关闭本服务创建的自有会话/进程（Windows Job Object 绑定），禁按进程名强杀；含口令的 `server-info` 严禁落盘入库。
4. **会话/运行级作用域与最小权限授权（ACL，而非产品模式）**：
   - 每个 `(session_id, run_id)` 独立持有 `run_phase` 与 `active_layer`（`L0–L5`），**保持 `tools/list` 稳定不变（29 个扁平 100% 纯注解工具）**；**所有 `readOnlyHint=True` 工具跨层自由可用**（避免调试期无意义切层循环），**所有写/状态变更/删除工具严格按当前层与 `Permission Grant` 校验并返回 `layer_blocked`**；
   - **防自授权 / 自签核红线**：MCP 内仅允许 AI 发起 `propose_grant`（写 `pending-human` + 随机 `challenge_nonce`）或 `revoke_grant`，以及推进机械裁决 `EVIDENCE-COMPLETE`；**激活 Grant** 与签发 **`Physical PASS`** 必须通过**带外通道**（终端执行 `omp-fluent grant approve` / `omp-fluent gate approve`，或由宿主 UI 注入非 LLM 生成的确认令牌）。`Permission Grant` 可按动作 ACL 细化 `allow_actions` 子集，这是标准的最小权限访问控制，不是分发不同产品模式。

> 兼容提示：CLI 中可保留内部诊断子命令（如 `--layer`、`--check-only`），但不再向用户暴露 `standard/strict`、`lite/full` 或 `offline/live` 产品模式。

---

## 3. 仓库目录架构（#7）

面向长期演进与团队协作的洁净目录结构：

```text
E:\case\omp-rebuild/
├─ pyproject.toml                    # 统一根包配置（Hatchling，官方 mcp SDK + Pydantic v2，extras: [fluent,figures,all,dev]，显式打包 memory/ 并排除 candidates/*.md）
├─ constraints-win-py312.txt         # 可选确定性依赖锁（兼容普通 pip 与 uv.lock，防传递升级破坏干净安装）
├─ AGENTS.md                         # AI 协作者总宪章（路由、安全底线、角色边界）
├─ GLOSSARY.md                       # 领域统一术语表
├─ README.md                         # 英文/中文总览与快速入口
├─ README.zh-CN.md
├─ LICENSE
├─ CITATION.cff
├─ .gitignore                        # 隔离 projects/<real>/、demo/.runs/、.venv*、.mcp.json、*.trn、本地记忆候选
├─ .gitattributes                   # 固定 *.step 二进制与 contracts/memory/skills/demo/benchmarks 的 LF 换行（防跨平台 SHA-256 漂移）
├─ .mcp.example.json                 # MCP 配置模板（mcpServers）
├─ .agents/
│  └─ skills.json                    # 客户端 Skill 桥接清单（指向根 skills/）
├─ .github/
│  └─ workflows/
│     └─ guardrails.yml              # 静态门禁 + 记忆脱敏 + Schema + 单元 + Wheel 构建自检
├─ .githooks/                        # 提交前快速校验
├─ .vscode/
│  └─ mcp.example.json               # VS Code MCP 模板（servers）
├─ .omp/
│  ├─ config.example.yml             # 3 角色可替换模型配置模板（严禁提交密钥）
│  ├─ agents/                        # cfd-planner.md、cfd-runner.md、cfd-reviewer.md、README.md
│  ├─ skills/                        # 仅存放仓库内部验证技能（不与用户 skills/ 重复！）
│  │  ├─ verify-pyfluent-compat/
│  │  └─ verify-recovery-safety/
│  └─ runtime/
│     └─ pyfluent-profiles/
│        └─ v242-sp0/                # 入库脱敏模板（profile-lock.example.json / parity / expected-tools）；本机生成物 .gitignore
├─ src/                              # 标准单包根 src/ 布局（消除冗余 packages/ 嵌套）
│  ├─ omp_platform/                  # 纯领域内核（零 Fluent 导入，可完全离线单测）
│  │  ├─ contracts/                  # 统一 Pydantic v2 schema（run, manifest, memory, pitfall, gate, mesh, figure）
│  │  ├─ store/                      # SQLite RunStore（WAL/同步盘降级/user_version/projection_dirty）、只读投影、Cleanup、ArtifactView、门禁/晋级状态机
│  │  ├─ security/                   # resolve_confined_path（禁 symlink/junction/UNC/ADS）、子进程最小 env 与 Job Object、AST 校验
│  │  ├─ memory/                     # MD+YAML MemoryStore（omp-public/* + user/* + project/* 显式 overrides）、PitfallFlywheel、脱敏扫描器
│  │  ├─ tx/                         # Saga 补偿事务（pending → apply → readback → committed / unknown-interrupted）、可选 --spec 预检器
│  │  ├─ recovery/                   # Bounded recovery state machine（精选移植 + 加锁、单变量、预算硬顶）
│  │  ├─ physics/                    # 量纲、Re/Ma/y+、入口湍流、热阻、误差与不确定度、GCI（精选移植验证核）
│  │  ├─ geometry/                   # STEP 审计、ASCII 清理、B-Rep 拓扑一致性、FreeCAD 尺寸核对（精选移植验证核）
│  │  ├─ meshing/                    # 3 类正交网格方法路由、H5 审计（bbox_raw+coord_unit）、CGNS→Poly 规范化、MeshProfile 门禁
│  │  ├─ post/                       # CaseReader（诚实 probes/partial）、Flux、Monitor、Convergence、FieldCoverage
│  │  ├─ render/                     # PyVista/VTK 单图渲染、9 类通用组图模板、色标/CVD、ROI/碰撞/共享色标与 review_subject 验收
│  │  ├─ jobs/                       # AsyncJob 注册表 + BatchSubprocessRunner（批量 JSON 文件 IPC + Windows Job Object）
│  │  ├─ capabilities/               # CapabilityProbe（Fluent/License/DPF/WB/Gmsh/FreeCAD/Viz/ParaView）
│  │  └─ verdicts.py                 # 唯一裁决词表枚举（PASS / EVIDENCE-COMPLETE / FAIL / FAIL-ACCEPTED / UNKNOWN / N/A / BLOCKED）
│  ├─ pyfluent_mcp_compat/           # 官方 mcp SDK 服务端 + Fluent 24.2 SP0 懒加载适配
│  │  ├─ catalog.py                  # 单一工具元数据表（29 个扁平 100% 纯注解工具、L0–L5、副作用、步骤映射）
│  │  ├─ layers.py                   # L0–L5 按 (session_id, run_id) 隔离的写门禁路由器（只读自由 / 写拦截 layer_blocked）
│  │  ├─ server.py                   # 官方 mcp SDK Server（稳定 tools/list、omp:// 资源、会话隔离上下文）
│  │  ├─ profile.py                  # Profile Lock / API Parity / SP0 Quirks 守卫
│  │  ├─ backends/                   # fluent_live（懒加载 ansys-fluent-core）、meshing、resilience、offline_reader、dpf、workbench、viz、paraview、freecad_bridge
│  │  └─ errors.py                   # 结构化错误信封 + 恢复指令 + run_dir 位置/关键字统一绑定
│  └─ omp_fluent_mcp/                # 统一用户 CLI（omp-fluent）
│     ├─ cli.py                      # setup / doctor / mcp-config / profile(generate|verify|status) / init-project / init-run / promote-geometry / grant(approve|revoke) / gate(approve) / recover-tx / cleanup-run / memory / pitfall(distill|promote) / validate-run / job / build-report
│     ├─ config.py                   # 用户级 config.toml（合并更新 + --dry-run + 脱敏预览）
│     └─ setup_ops.py                # 自动环境探测与配置生成
├─ skills/                           # 唯一用户分发 Skill 目录
│  ├─ AUTHORING.md                   # 自定义 Skill 编写规范
│  ├─ fluent-sim-flow/               # 总体流程编排 Skill + references/ 子模块
│  ├─ fluent-data-offline/           # 离线 Case/Data/Field/SVAR 读取与归约
│  ├─ journal-figure/                # 单图与出版级组图 + templates/
│  ├─ ansys-license-recovery/        # Windows ANSYS/FlexNet 本地许可恢复
│  └─ templates/
│     └─ custom-cfd-workflow/        # 用户扩展模板
├─ memory/                           # 全局共享记忆规范源（MD + YAML Frontmatter，推 GitHub + 打入 wheel；不提交 index.json）
│  ├─ README.md                      # 记忆治理规则与脱敏红线
│  ├─ schema/                        # memory-frontmatter.v2.schema.json、pitfall-frontmatter.v2.schema.json
│  ├─ concepts/                      # *.md 物理概念与公式卡（Re, Ma, y+, 质量/能量守恒, 面积加权 vs 算术平均）
│  ├─ presets/                       # *.md 通用默认值卡（空气物性, 稳态残差与守恒, y+ 目标, URF 起点）
│  ├─ selectors/                     # *.md 决策选择器（边界命名匹配, 3 类网格方法选型矩阵, 湍流模型选型）
│  ├─ heuristics/                    # *.md 工程启发式规则（负体积硬停, 极限环排查, 缺失禁置零）
│  ├─ recipes/                       # *.md 可复用配方（Gmsh BL→Poly, 单图/组图绑定, STEP ASCII 清洗）
│  ├─ contracts/                     # *.md 门禁、步骤、裁决摘要投影（自动生成，禁止手改）
│  ├─ pitfalls/                      # *.md 已人工核准的 active 踩坑卡（含原 28 条迁移）
│  └─ candidates/                    # 待审核候选坑（仅模板入库；运行生成的本地候选 .gitignore）
├─ docs/
│  ├─ getting-started/               # 保姆级三块 AI 代配指南（#12）
│  │  ├─ README.md                   # 总导航与完整耗时/前置条件表
│  │  ├─ 01-project-config.md        # 项目配置（Python/依赖/可选环境/Fluent/doctor）
│  │  ├─ 02-omp-agent.md             # OMP Agent 安装、Skill 桥接、MCP 挂载
│  │  └─ 03-model-connect.md         # 模型接入、3 角色配置、异质隔离与首跑验收
│  ├─ prompts/
│  │  └─ README.md                   # 20 条场景可直接复制 Prompt 库（#10）
│  ├─ ai/
│  │  ├─ freecad-geometry.md         # FreeCAD MCP 2D→3D 流体域建模与双签核规范（#13）
│  │  └─ multi-model-review.md       # 三模型轻量路由、角色隔离与交接规范（#14）
│  ├─ architecture/                  # 架构决策记录（ADR）、分层映射、并发不变量、Guardrails
│  ├─ compatibility/                 # Fluent 24.2 SP0 兼容报告、D1–D6 已知缺陷与官方 Parity 矩阵
│  └─ references/                    # 深度专题（y+ 控制指南、连续性残差语义、速度剖面指标等）
├─ demo/                             # 独立演示域（严禁写入 projects/，#6）
│  ├─ README.md
│  ├─ run_demo.py                    # 统一回放与验证器（输出至 demo/.runs/）
│  ├─ cases/
│  │  ├─ tier-a-offline/             # 免许可必跑（channel, pipe, heat, traverse, transient, missing-evidence）
│  │  └─ tier-b-live-viz/            # v1.0 核心实时/出图（laminar-channel-exact, mixing-elbow-species, figures-suite；v1.1 扩 rotating-mrf, recovery-drill）
│  └─ .runs/                         # .gitignore，演示临时输出
├─ projects/
│  └─ _template/                     # 真实项目唯一入库模板（其他 projects/<slug>/ 全 .gitignore）
├─ scripts/                          # 洁净重写的跨项目开发/CI/构建脚本
│  ├─ check_all.py                   # 统一自检入口（--group static|unit|build|live）
│  ├─ check_architecture.py          # 裁决词表、单锁存储、禁用直写、分层一致性守卫
│  ├─ check_memory.py                # 记忆 MD+YAML Frontmatter Schema、ID 唯一、overrides 校验、脱敏扫描
│  ├─ check_skills.py                # Skill frontmatter、体量预算、死链、去重、references 索引与示例工具 Schema 校对
│  ├─ check_tool_surface.py          # 由 catalog.py 一键 --sync 生成 expected-tools 与 dependency-graph，CI 只读防漂移
│  ├─ build_parity_matrix.py         # 对齐本机 SP0 API tree 与官方 PyFluent 能力清单
│  ├─ gmsh_step_mesh.py              # 重建版 Gmsh 隔离网格脚本（HXT+BL；无 BL 仅作参数开关不单列方法）
│  ├─ fluent_poly_ingest.py          # 重建版 CGNS→Polyhedra 转换与质量门禁脚本
│  ├─ paraview_render.py             # 重建版 ParaView (pvpython) 零许可 CFF 渲染脚本
│  └─ freecad_fluid_domain.py        # 可选 FreeCAD 流体域建模/标注/核对辅助模板
├─ benchmarks/                       # 数值/性能基线与 AI Prompt 回归基准（001_offline_audit..008_incomplete_inputs）
└─ tests/                            # 端到端集成、CLI、Demo 回放、静态守卫变异测试、Skill 示例 Schema 测试
```

> 说明：不再保留旧仓根目录杂乱的 `runs/`、`resilient_checkpoints/`、`downloads/` 以及旧项目中混入根 `scripts/` 的单算例专用脚本；平台核心代码、通用脚本、Skill 与记忆库保持 100% 普适，所有单项目专属脚本一律落入 `projects/<slug>/scripts/`（且由 `check_architecture.py` 守卫禁止向公共层泄漏项目名、专属尺寸或单算例逻辑）。`omp_platform` 按变化频率细分子包并强制单模块职责边界（杜绝旧仓 `figure_composer.py` 2,483 行、`approved_transaction.py` 2,319 行等巨型文件）。只读 Web Dashboard 与跨求解器 `SolverAdapter` 仅列为 v1 后扩展路线，不拖慢核心重构。

---

## 4. Fluent 24.2 SP0 适配与官方 PyFluent 对齐（#1）

### 4.1 诚实四维兼容性模型

PyFluent 官方当前标注的 Fluent 2024 R2 支持起点为 SP05（本机为 24.2 SP0 Build 10192）。严格拆分四个维度记录，**绝不将本机资格验证写成官方支持**：

```json
{
  "official_support": "unsupported-below-sp05",
  "runtime_compatibility": "verified-controlled",
  "api_parity": "partial-with-documented-workarounds",
  "mcp_parity": "superset-with-safety-overrides"
}
```

每项能力状态仅允许使用：`supported`、`verified-degraded`、`unavailable`、`blocked`、`unknown`（缺少实测回执一律保持 `unknown`）。

### 4.2 Profile 目录与 Lock 机制

```text
.omp/runtime/pyfluent-profiles/v242-sp0/
├─ profile-lock.example.json         # 入库模板（不含本机路径）；本机生成的 profile-lock.json 走 .gitignore
├─ official-parity-matrix.json       # 入库：与官方 ansys/pyfluent & ansys/pyfluent-mcp 逐能力对齐表
├─ expected-tools.json               # 入库：由 catalog.py 自动派生，禁止手改
├─ profile-lock.json                 # .gitignore（本机锁定：Fluent build/SP、AWP_ROOT242 指纹、PyFluent/MCP/API/Python 版本与哈希）
├─ profile-manifest.json             # .gitignore（本机兼容验证状态与回执索引）
├─ api_tree/api_objects.json         # .gitignore（本机生成，仅在 profile-lock.json 记录 SHA-256）
├─ v242/                             # .gitignore（本机生成 solver/、meshing/、object_model/，由 `omp-fluent profile generate` 重建）
└─ receipts/                         # .gitignore（本机 15 步 SP0 实测验证回执）
```

> **`omp-fluent profile generate` 无 `ansys-fluent-mcp` 生成链路**：前提为已装 `pip install -e ".[fluent]"` + 已设 `$env:AWP_ROOT242` + 许可探针 `PROBE_PASS`。命令启动本机空白 24.2 SP0 会话，直接调用 **`ansys-fluent-core` 内置代码生成器**（`ansys.fluent.core.codegen`）产出 `v242/`，再由纯 Python 自省生成的 settings/meshing 对象树导出 `api_tree/api_objects.json` 并写入本机 `profile-lock.json`，全程零 `ansys-fluent-mcp` 依赖。

### 4.3 官方 PyFluent 能力对齐矩阵（14 域）

| 能力域 | 官方 PyFluent / `ansys-fluent-mcp` | v3 适配策略 | 已知 SP0 / 客户端约束与自动规避 |
|---|---|---|---|
| Launch / Connect | `launch_fluent` / `connect` | `connect` + `disconnect` + `SessionLifecycle` | 禁止重连残留 `_case_path`/`_resilient_events`；`switch_to_solver` 后强制重挂新句柄（`PF-SESSION-DETACHED`）；细化 8 类启动错误码（`fluent_executable_missing`、`fluent_process_creation_failed`、`fluent_dll_load_failed` 如 Windows `WinError 623`、`fluent_license_checkout_failed`、`fluent_mpi_start_failed`、`fluent_startup_timeout`、`fluent_connection_failed`、`fluent_profile_mismatch`） |
| Settings Tree | `settings` API + `search_api` | `settings_outline`、`describe_path`、`get_allowed_values`、`find_named_object` | `D3`：`describe_path` 不展开命令参数，需提示查 `api_tree` / `get_help` |
| TUI / Scheme | `solver.tui` / `solver.scheme` | 仅在 `apply_cfd_transaction` 受控白名单内使用 | Windows 中文 transcript 强制 GBK 解码（`PF-TRANSCRIPT-GBK`） |
| Meshing Workflow | `watertight` / `fault_tolerant` | `meshing_status`、`switch_to_solver` + 受控事务（核心推荐使用 `watertight`，`fault_tolerant` 仅保留底层 API 透传不作主推） | `PF-MESH-ADD-CHILD`（用 `InsertCompoundChildTask`）、`PF-MESH-ARGUMENTS-CACHE`（写 `task._task.Arguments` 并回读）、`PF-MESH-FILENAME-CASE`（`FileName`）、`PF-MESH-BOI-RELATIVE-LENGTH` |
| Solver Workflow | `initialization` / `run_calculation` | 全部经 `apply_cfd_transaction`（含 `InitialState`） | `PF-DISC-ATTR-ASSIGN`、`PF-INTERP-READ-OK`；续算禁重新初始化 |
| Field Data | `FieldData` / `SolutionVariableData` | `get_field_data`（限幅采样）、`compute_field_reduction` | `D4`：PyFluent 0.43+ 移除 `get_surface_data`/`get_scalar_field_data`；`D6`：rake `number_of_points ≤ 1000`；raw 数组禁整块回传 LLM |
| Flux / Integrals | `report.fluxes` / `surface_integrals` | `compute_flux_balance`、`compute_boundary_flux`、`compute_surface_integral` | `D1`/`PF-FLUX-PM-BOUNDARIES`：禁传失活 `physics=`/`boundaries=`；`D2`/`PF-SI-RETURNS-NONE`：从 stdout/report-def 提取返回值 |
| Monitors | `monitors` / `report_definitions` | `get_monitors`（求解期间只读直通，按 iteration 去重） | 恒零/断档/近零分母严格按 `F6` 判据处理 |
| Case/Data IO | `read_case_data` / `write_case_data` | `case_snapshot` + SHA-256 配对校验 | 严禁仅靠时间戳配对 case/data |
| Journal | `journal` | `journal_control` | 写入隔离至 `solve/logs/` |
| Resilient Checkpoint | `resilient` mode | `resilient_control` + `_enable_resilient` 纳入主锁 | `SC-11`：`wait_for_standbys` 默认 `resync=False`，避免隐式写 checkpoint 与双倍超时 |
| Parametric Study | `parametric_studies` | `describe_parametric_study` + 独立子运行目录 | `PF-PARAM-CWD-DRIFT`：显式绑定绝对 CWD，禁跨点混写 |
| Offline Reader | `FileSession` / `CaseFile` / `DataFile` / `h5py` | `inspect_saved_case`、`audit_mesh_h5`、`dpf_probe_results` | `F4`：子探测失败返回 `probes` 状态 + `partial`，字段填 `null`，禁报 `status=ok` 空列表；注意离线 `FileSession` 无 `session.scheme` |
| Visualization | 官方 `ansys-fluent-visualization` | **双后端替代**：默认 `pyvista` + `vtk` + `matplotlib`；可选外部 `ParaView`（`pvpython` + `FluentCFFCaseReader`），统一走 `render_case_figure`（`backend="auto\|pyvista\|paraview"`）与 `render_xy_plot` | 记为 `verified-degraded`（零许可离线可用，支持出版级 600 DPI 与 3D 拼图）；未安装 ParaView 时 `pvpython` 探测为 `unavailable` 并自动走 PyVista；实时视口截图保留 `screenshot` |

### 4.4 SP0 15 步资格验证顺序（自动化可回放）

1. MCP `initialize` 握手并核验 `server_info` 与 `capabilities`；
2. 获取 `tools/list` 并校验三方清单一致；
3. 启动受控自有空白 Fluent 24.2 SP0 会话；
4. 读取 settings 与 mesh 摘要；
5. 加载小型只读基准 case（验证源哈希未变）；
6. 执行事务 `dry_run` 获取 `preview_sha256`；
7. 执行可逆写入 + `readback` 验证；
8. 执行受控初始化或续算；
9. 运行有限迭代并采样 `get_monitors`；
10. 提取有限场量并验证无 `NaN`/`Inf`；
11. 保存 `final.cas.h5` / `final.dat.h5` 到运行目录；
12. 断开并重新加载保存的 case/data；
13. 再次提取同一场量并验证数值一致（写入重载回执）；
14. 校验源输入目录 SHA-256 零变动；
15. 断开自有会话并确认无残留进程句柄。

> **许可 vs 程序完整性哈希区分红线**：
> - **许可组件诊断哈希（不加入 `HashMismatch` 门禁）**：许可就绪只看真实功能签出探针（`PROBE_PASS`）；如诊断输出出现 `HashMismatch`，仅按原样保留在 `.evidence/receipts/` 供追溯，既不阻断仿真流程，也不得伪报为“完整性通过”或 gate `PASS`。
> - **程序与运行时 Profile 契约哈希**：`profile-lock.json` 锁定 Fluent build/SP、PyFluent 版本、API tree 与 codegen 哈希；发生变动代表接口签名可能漂移，须重跑 SP0 资格验证才能放行实时写入。两者性质完全不同，绝不混为一谈。

---

## 5. 并发安全、可靠性内核与威胁模型（根除 SC-01–SC-14 & F1–F6）

### 5.1 核心结构性不变量

重写的 `omp_platform` 从第一天起执行以下 10 条**结构性不变量**，彻底避免旧仓事后打补丁：

1. **SQLite `RunStore` + 只读投影（根除 `SC-01/SC-04/SC-05/SC-08/SC-14`，不再误称多 JSON 为 ACID）**
   - **本地元数据真源**：每个运行使用 `.evidence/state.db`（本地 NTFS/ext4 启用 `WAL` + `synchronous=FULL` + `busy_timeout=5000` + `BEGIN IMMEDIATE`；若检测到 OneDrive/同步盘则告警并自动退化 `journal_mode=DELETE`，UNC 直接拒绝；及时关闭句柄防 Windows 锁残留；内置 `PRAGMA user_version` 支持未来平滑迁移）原子管理运行状态、单调递增 `seq` 事件流、`Permission Grant`、门禁裁决、`tx` 事务台账、产物索引与 `recovery_plan`。
   - **大文件存储**：`.cas.h5`/`.dat.h5`/`.msh.h5`/`.png`/`.pdf`/`.npz` 等大文件写入 `setup/`、`solve/`、`result/` 并以 SHA-256 登记入 `state.db`（临时文件 → `fsync` → 原子 `replace` → 在 DB 提交点登记；未在 `state.db` 登记的孤儿回执/文件一律报 `integrity_error` 阻塞人工排查，严禁回退读取制造假成功）。Run DAG 子分支对父 checkpoint 采用**零拷贝 SHA-256 只读引用**，加载前实时复核父哈希。
   - **可读投影 + 脏标记**：根目录 `run.json`、`manifest.json`、`README.md` 与 `runs/INDEX.md` 均由 `state.db` 确定性导出为**只读投影**（且全部 JSON 产物强制携带 `schema_version`）；若提交后投影写入失败，在 `state.db` 记 `projection_dirty=1`，下次读取自动幂等补导。
2. **外部 Fluent 补偿事务 Saga（诚实面对不可与外部 gRPC 组成 ACID 的事实）**
   - 明确声明：Fluent gRPC 进程位于 SQLite 事务边界之外，**不存在跨进程 2PC/ACID**。所有写入采用 **Saga 补偿事务**：
     `pending (写入 state.db) → checkpoint → apply → readback → verify → committed (更新 state.db)`。
   - 若 Fluent 已执行成功但 `state.db` 提交前崩溃，或回滚失败/无法回读证实恢复，事务状态必须落入 **`unknown-interrupted`**（显式冻结后续写入，由人工核查求解器现场后执行 **`omp-fluent recover-tx <run-dir> --tx <tx_id> --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>`** 显式解锁对账，严禁静默重试或假装回滚成功）。
   - **协程取消安全**：异步调用底层 Fluent 线程时，执行锁绑定在工作线程实际退出点，而非协程取消的 `finally`；超时只向上返回 `operation_in_progress` + `job_id`。
   - `InitialState` 回滚失败时保留显式 `session_dirty=true` 标记，引导新建受控会话而非永久死锁。
3. **`AsyncJob` 长任务协议（根除 `SC-10`）**
   - 所有预计 > 15s 的操作（离线渲染、DPF 读取、网格生成、求解分段、参数点）统一支持异步 `job_id` 模式：立即返回 `accepted` + `job_id`，由 `job_status(job_id)` / `session_status` 轮询完成状态与最终回执。
   - 重试同一 `idempotency_key` **绝不**静默创建 `v2/v3` 新结果版本并作废签核；版本升级必须显式传入 `new_version=true`。
4. **`BatchSubprocessRunner` 替代常驻进程池（彻底根除 `SC-02/SC-03/F5` 与 VTK 内存泄漏）**
   - 放弃易死锁的自定义常驻 `WarmWorkerPool`（消除 `stdin` 管道卡死、句柄泄漏、忙进程淘汰竞态与 VTK 跨渲染显存/内存泄漏）。
   - 所有外部/重型离线计算（PyVista、ParaView `--batch`、DPF、Gmsh）统一经 `BatchSubprocessRunner` 运行：**一次批量子进程消费一个 `job.json`、写出产物与 `result.json` 后进程退出**，由 OS 与 Windows Job Object 100% 回收内存与句柄。
   - **严禁超时盲重跑**：一旦子进程已启动并写入目标任务目录，超时或返回非零退出码直接透传结构化错误/状态，**禁止**静默重跑同一计算。
5. **诚实读取与覆盖率语义（固化 `F1/F2/F4/F6`）**
   - `case_reader` 输出每个子探测器的 `probes` 状态与顶层 `partial`；失败字段返回 `null`，`surface_count` 报真实总量。
   - 场量对比强制报告计划点/面积覆盖率，拒绝重复 ID，近零量必须使用声明的 `abs_tol` 或 `reference_scale`，不足则 `UNKNOWN`。
   - 图件验收绑定 `review_subject`（运行 revision、规范化配方哈希、面板 ID、成品哈希）；输入变动自动变 `STALE`。
   - 监控/收敛判据支持 `rel_tol`/`abs_tol`/`reference_scale`/`unit`，恒零/断档/近零分母诚实判 `UNKNOWN`。
6. **会话/运行隔离路由 + `SessionLifecycle`（根除 `SC-06/SC-09/SC-12/SC-13`）**
   - `run_phase` 与 `active_layer` 严格按 **`(session_id, run_id)`** 隔离存储在会话上下文与 `state.db` 中，**不使用进程级全局状态**。
   - **稳定 `tools/list` 工具面**：切换层级时服务端不动态增删全局 `tools/list`（安全不依赖客户端是否支持或刷新 `ToolListChangedNotification`），而是每次调用即时校验 `(session_id, run_id)` 当前层级并返回 `layer_blocked`（附 `suggested_layer` 与 `allowed_layers`）。
   - `_enable_resilient` 全部纳入 `SessionLifecycle.track("connect")` 保护；内部受控执行错误检测在 `finish(result)` 落盘之前完成。
   - `error_receipt` 使用 `inspect.Signature.bind` 同时解析位置参数与关键字参数中的 `run_dir`。
   - Transcript 去重采用字节偏移游标机制，替代易错的前后缀模糊重叠拼接。
7. **合并安全配置（固化 `F3`）**
   - `omp-fluent setup` 默认合并更新（未传字段保留原值），支持 `--dry-run` 脱敏预览（零文件/目录副作用）、`--clear <field>` 显式清空、`--reset` 全量重建。
   - **无 Fluent 环境诚实健康度**：仅缺可选 Fluent/许可时，`omp-fluent doctor` 报 `DEGRADED`（核心离线能力可用）而非误报整体 `FAIL`，并同时输出 `python -m omp_fluent_mcp.cli` 模块启动方式（兼容 Windows `.exe` 入口缺失）。
8. **大数组与大文件流式性能不变量（吸收性能评审）**
   - **先切片再转 Python**：向量采样强制分离“行数上限 `limit`”与“分量维度 `components`”，一律 `array[:limit].tolist()`，禁止全量 `array.tolist()[:limit]`；`finite_stats` 走 NumPy 向量化路径（千万级分块统计），保留非数值输入兼容路径。
   - **流式哈希与增量日志**：统一单份 `sha256_file()`（`hashlib.file_digest`），严禁 `read_bytes()` 整读大 case/transcript/journal；transcript 增量 reader 必须处理文件截短/轮转、GBK 多字节边界、未写完尾行及迭代号重置。
9. **宿主机物理规格编译器（两级绑定，默认单运行冻结）**
   - **默认单运行冻结绑定**：`create_run`/`init-run` 自动读取 `projects/<slug>/project.json`，计算 `spec_sha256` 并冻结快照至 `run/input/spec-snapshot.json` 与 `state.db`；若中途原 `project.json` 发生修改，`cfd_transaction` 检出 `spec_drift` 并阻断，要求显式重开 Frame。可选进程级 `omp-pyfluent-mcp --spec <path>` 仅作单项目专用会话快捷覆盖。
   - 按物理工况声明适用性（不适用项判 `N/A`）：提交前结合已读边界面积对拟设速度/质量流量/热流密度做量纲与积分守恒核对，超阈值阻断并返回精确 `repair` 提示；求解后输出机器可审计的“规格达标矩阵”。
10. **单位诚实性与零 `sys.path` 侵入（根除旧仓架构债）**
   - 原始 HDF5 网格包围盒一律命名 **`bbox_raw`** 并附显式 `coord_unit`（`"unknown"|"m"|"mm"|...`）；仅在读取到可靠单位元数据或经显式换算因子后才导出 `bbox_m`。
   - 包内（`omp_platform`、`pyfluent_mcp_compat`、`omp_fluent_mcp`）**禁止**任何 `sys.path.insert` / `sys.path.append` 注入；门禁审批与版本晋级状态机严格下沉在 `omp_platform/store/`，MCP handler 只做薄适配（由 `check_architecture.py` 强守卫）。

### 5.2 威胁模型与执行安全边界（明确“人工确认脚本 ≠ 沙箱”）

| 攻击面 / 风险 | 威胁描述 | 硬防线（代码级强制） |
|---|---|---|
| **路径穿越 / 符号链接 / TOCTOU** | 恶意路径经 `..`、symlink、Windows junction/reparse point、UNC (`\\host\share`) 或 ADS (`:`) 越界覆盖只读输入或读取凭据 | 统一 `resolve_confined_path()`：`realpath` 解析、显式拒接 symlink/reparse point/UNC/ADS 与允许根外路径；消费关键输入前复制到运行自有暂存区并按文件句柄复核 SHA-256（降低 TOCTOU） |
| **子进程注入 / 凭据泄漏** | 子进程继承 `API_KEY`、代理变量或经 `shell=True` 注入命令 | 全部子进程强制 argv 列表（禁 `shell=True`）、固定可信可执行文件白名单、最小化 `env`（剥离全部密钥/Token/非必要代理环境变量，默认不外联网络）、超时经 Windows Job Object 仅回收自有子进程树 |
| **LLM 任意代码执行（`run_code`）** | 求解器端任意 Python/Scheme 执行破坏宿主机 | 默认禁用；仅授权且通过 AST 白名单校验、并绑定 `(run_id, script_sha256, expiry_utc, grantor)` 的**一次性授权令牌**方可执行 |
| **ParaView / Gmsh 外部脚本** | 通过渲染/网格接口把 LLM 代码丢给外部解释器执行 | `backends/paraview.py` 与 `gmsh` 封装只调用仓库固定脚本（`scripts/paraview_render.py`、`scripts/gmsh_step_mesh.py`），**仅传递纯数据 JSON 参数文件**，严禁传递 LLM 生成的 Python 源码 |
| **FreeCAD MCP（`execute_code`）** | `127.0.0.1:9875` 以本机用户权限运行任意 Python（**非沙箱！**） | 明确标定为**高风险可选外部适配器**（独立于核心 MCP 安全承诺）；仅连自有启动的 GUI 进程；每次执行必须绑定 `build_domain.py` 哈希经用户显式一次一签，严禁由不可信图纸/网页文本直接触发 |

---

## 6. 项目与运行产物系统（#2）

### 6.1 项目模板（`projects/_template/`）

```text
projects/<slug>/
├─ project.json                      # 工况、介质物性、目标指标、单位、允许误差、资源上限
├─ README.md                         # 项目背景与关键结论摘要
├─ inputs/                           # 全程不可变！仅存原始输入与经签核晋级的最终几何
│  ├─ geometry/                      # 外部原始 STEP 或由 work/geometry/ 双签核后晋级的最终 STEP（禁直接写入草稿）
│  ├─ drawings/                      # 原始 2D 图纸（PDF/PNG/DXF）
│  ├─ prompts/                       # 用户原始任务 Prompt（<YYYYMMDD-HHmm>-prompt.md）
│  ├─ reference/                     # 实验/文献/标准参考数据（带来源与不确定度）
│  └─ input_manifest.json            # 每个输入文件的 role、size、mtime、sha256（含 promoted_from_work_sha256）
├─ work/                             # 可写工作草稿区（不破坏 inputs/ 只读契约）
│  └─ geometry/                      # FreeCAD 生成的 build_domain.py、.FCStd、自动标注 PNG、dimension-check.json、draft.STEP
├─ memory/                           # 项目级私有经验与边界约定（.gitignore，不推 GitHub）
├─ runs/
│  └─ INDEX.md                       # 由 RunStore 自动生成的运行总索引
├─ reports/                          # 跨 run 汇总报告与交付包
└─ scripts/                          # 仅本项目专用的参数化/批处理脚本
```

### 6.2 单次运行目录（`projects/<slug>/runs/<run-id>/`）

`<run-id>` 命名：`<case>-<task>-<MMDD-HHmm>`（重名自动加秒）。

```text
projects/<slug>/runs/<run-id>/
├─ run.json                          # 由 state.db 导出的只读投影（运行元数据、阶段指针及可选 Run DAG 父引用 parent_run）
├─ manifest.json                     # 由 state.db 导出的只读产物索引投影（含 hash、version、producer、sources、inspection、pruned）
├─ README.md                         # 由 RunStore 自动投影的人类可读摘要
├─ input/                            # 本次运行冻结的输入快照与归一化描述（不重复拷贝大几何，引用 SHA-256 + 必要小文件快照）
│  ├─ prompt.md                      # 关联自 projects/<slug>/inputs/prompts/ 的本次任务 Prompt
│  ├─ normalized-problem.json        # 结构化目标、BC、物性、判据、预算
│  ├─ spec-snapshot.json             # 冻结自 project.json 的只读物理规格快照（含 spec_sha256）
│  └─ input-snapshot.json            # 源输入 SHA-256 与相对路径绑定（核验源未被篡改）
├─ setup/                            # 基线与前处理产物
│  ├─ geometry/                      # ASCII 清洗后的工作 STEP、B-Rep 拓扑对比、audit_step_geometry 报告
│  ├─ mesh/
│  │  ├─ <method-id>/                # 多方法隔离尝试（如 watertight-polyhexcore/、gmsh-hxt-bl-poly/）
│  │  └─ selected.json               # 最终选用网格路径、SHA-256、选型依据与质量门禁回执
│  └─ physics/                       # operating_scales、湍流/y+ 估算、设置 diff、初始事务预览
├─ solve/                            # 求解产物
│  ├─ final/
│  │  ├─ final.cas.h5                # 最终受保护结果（严禁清理）
│  │  ├─ final.dat.h5
│  │  └─ reload-receipt.json         # 重载有限值校验回执（cleanup-run 硬前置！）
│  ├─ checkpoints/                   # 中间检查点（可安全自动清理）
│  └─ logs/                          # monitor_*.out、transcript（GBK→UTF-8）、journal
├─ result/                           # 后处理与交付产物
│  ├─ metrics/                       # 守恒通量、y+ 分布、收敛判定、GCI、规格达标矩阵 JSON
│  ├─ comparisons/                   # 可选 Run DAG 多分支对比表、GCI 汇总与差值场（ΔV / ΔT）数据
│  ├─ figures/
│  │  ├─ single/                     # 单图（云图/矢量/网格/y+/残差/XY）
│  │  ├─ composite/                  # 组图（A/B 对比、参数矩阵、论文主图）
│  │  ├─ assets/                     # 裸 3D 资产与 .npz 切片（可按需保留/标记）
│  │  └─ qa/acceptance.json          # review_subject 绑定的 4-Pass 与 §9 视觉验收记录
│  ├─ tables/                        # CSV / Markdown 数据表
│  └─ report.md                      # 最终证据报告（区分 EVIDENCE-COMPLETE 与人工 Physical PASS）
└─ .evidence/                        # 隐藏不可变证据与本地事务台账目录
   ├─ state.db                       # SQLite WAL 写入真源（含同目录 -wal/-shm；归档前执行 PRAGMA wal_checkpoint(TRUNCATE)）
   ├─ receipts/                      # 不可变事务、工具、错误与清理回执（仅 state.db 登记后有效）
   ├─ reviews/                       # 多模型 JSON + 中文 MD 交接链（01-plan / 02-proposal / 03-exec / 04-diag / 99-final）
   └─ events.jsonl                   # 从 state.db 导出的只读事件流投影（供人类/审计工具离线查阅）
```

> **单一写入真源规则**：`.evidence/state.db`（SQLite WAL）是运行状态的**唯一写入真源**；根目录 `run.json`、`manifest.json`、`README.md` 与 `.evidence/events.jsonl` 均由 `RunStore` 导出为**只读投影**，严禁绕过 `state.db` 直接改写。

### 6.3 自动清理与安全策略（`cleanup-run`）

支持两种触发：**显式命令** `omp-fluent cleanup-run <run-dir> [--dry-run|--apply]` 和 **可选收尾策略**（`decide` 阶段且 `reload-receipt.json` 通过后执行自动建议/按授权清理）。

| 类别 | 具体路径 | 硬前置条件 |
|---|---|---|
| **允许清理** | `solve/checkpoints/*`、未选用的 `setup/mesh/<discarded>/` 中间大网格（可选 `--include-discarded-meshes`）、临时中间场导出、已归档压缩的冗长 transcript | 1) 清理前**实时执行 `sha256_file()`** 核对 `solve/final/final.cas.h5` 与 `final.dat.h5` 与 `state.db` 一致；2) `solve/final/reload-receipt.json` 为有限值通过；3) `state.db` 中无 `pending` 或 `unknown-interrupted` 事务；4) 先经 `--dry-run` 输出待删清单与预计释放字节数 |
| **严禁删除** | `run.json`、`manifest.json`、`README.md`、`input/`、`setup/geometry/`、`setup/mesh/selected.json`（及最终网格）、`setup/physics/`、`solve/final/`、`result/`、`.evidence/{state.db*,receipts,reviews,events.jsonl}` | 任何参数都不得突破（含 SQLite WAL 伴生文件 `-wal`/`-shm`；归档前执行 `wal_checkpoint(TRUNCATE)`） |

清理完成后在 `state.db` 事务内标记被清理条目的 `pruned = 1`，导出最新 `manifest.json`，并写入 `.evidence/receipts/cleanup-receipt.json`（记录删除清单、释放空间、触发人/策略与 `solve/final` 复核哈希）。

---

## 7. 全局 Memory（Canonical Source + Runtime Overlays）与 Pitfall Replay Flywheel（#3 & #4）

### 7.1 明确区分 Canonical Source 与 Runtime Overlays

- **唯一规范源（Canonical Source，命名空间 `omp-public/*`）**：仓库根 `memory/`（**全部采用 Markdown + YAML Frontmatter `.md` 文件**，推 GitHub 可读且 Diff 友好）。构建 wheel 时由根 `pyproject.toml` Hatchling 按子目录 `force-include` 自动打包成 `omp_fluent_mcp/_bundled_memory/`（**显式排除 `memory/candidates/*.md`**）——它只是构建产物，**不是第二份手工维护源**。**不提交自动生成的 `index.json` 到 Git**，L0 索引由 `MemoryStore` 在启动时基于 Frontmatter 内存动态生成（零合并冲突）。
- **运行时叠加层（Runtime Overlays，独立命名空间）**：
  - 用户本地层：`~/.omp/memory/`（命名空间 `user/*`）；
  - 项目私有层：`projects/<slug>/memory/`（命名空间 `project/<slug>/*`，`.gitignore` 不推 GitHub）。
- **解析与覆盖语义（解决“项目无法覆盖通用卡”）**：不同命名空间永不发生同名键冲突；当项目或用户需要合理定制某条公共默认值/规则时，必须在新卡片里显式声明 **`overrides: "omp-public/preset.mesh.yplus_targets"` + `rationale` + `base_version`**（显式版本继承！）。仅当**同一命名空间内出现重复 ID** 或**未声明 `overrides` 却强行覆盖同一约束键**时，才触发 Fail-Closed 阻断。
- **安全脱敏红线（CI 强门禁 `check_memory.py`）**：公共 `memory/` 禁止任何 Windows/UNC 绝对路径、`projects/<非 _template 项目>` 引用、运行时间戳、许可端点（`port@host`）、`server-info`、`api_key`/口令。

### 7.2 统一 Memory Card 格式（Markdown + YAML Frontmatter v2）

兼顾 **GitHub 人类阅读/PR 审查体验** 与 **L0/L1/L2 极低 Token 渐进披露**：

```markdown
---
schema_version: 2
namespace: omp-public
id: preset.mesh.yplus_targets
version: 1
kind: preset
status: active
stage: [frame, baseline, verify]
tags: [mesh, yplus, boundary-layer, sst]
gist: "SST y+: wall-resolved <=1 (aim 1), log-law 30-300 (aim 60), BL growth <=1.25"
applies_when:
  turbulence: [k-omega-sst]
profile_scope: [all]
overrides: null
source: {type: workflow_contract, ref: docs/references/fluent-yplus-control-guide.md}
confidence: verified
physical_signoff: false
---

# SST 湍流模型近壁 `y+` 与边界层网格标准

- **前置条件**：壁面受限流动，且已知特征速度、`rho`、`mu`。
- **核心阈值**：壁面解析 `y+ <= 1`（目标 `1`）；对数律壁面函数 `30 <= y+ <= 300`（目标 `60`）；边界层增长率 `<= 1.25`。
- **操作步骤**：
  1. 估算 `C_f` 与摩擦速度 `u_tau`；
  2. 反算首层高度 `h0`；
  3. 求解后核验面积加权与最大 `y+` 分布（避开缓冲区 `5 < y+ < 30`）。
```
> 叠加层覆盖写法示例（`project/<slug>/*` 或 `user/*`）：`overrides: {target: "omp-public/preset.mesh.yplus_targets", base_version: 1, rationale: "low-Re resolved wall requirement"}`。`stage` 词表全仓统一为 `frame | baseline | execute | verify | decide`。

### 7.3 三级按需召回与阶段注入

- **L0（极省 Token）**：`omp://memory/index` 或 `omp://memory/index/{layer}` — 仅返回 `{id, kind, stage, gist, tags}`。
- **L1（阶段预算包，默认 ≤ 800 tokens）**：`omp://memory/pack/{stage}` — 按当前仿真阶段确定性筛选 `status="active"` 卡片，附 per-entry SHA-256 与 `omitted_ids`。
- **L2（单卡全文）**：`omp://memory/card/{card_id}` — 按需精读具体公式、步骤、阈值与参考文档链接。

| 阶段 | 自动优先召回内容 |
|---|---|
| `frame` | 工况无量纲概念（Re/Ma）、流体预设、项目约束、历史高危 Pitfall |
| `baseline` | 几何清洗配方、**3 类正交网格选型矩阵**、y+ 与边界层标准、湍流模型选型 |
| `execute` | 求解器 URF/离散预设、v242 SP0 API 陷阱（`PF-MESH-*`、`PF-FLUX-*`、`PF-DISC-*`）、收敛与恢复启发式 |
| `verify` | 守恒定义、y+ 核验区间、面积加权 vs 算术平均、GCI 与误差口径、测量不确定度 |
| `decide` | 单图/组图来源绑定配方、报告结构、签核与清理检查清单 |

### 7.4 Pitfall Replay Flywheel（统一 Schema + 候选隔离）

统一 `pitfalls/` 卡片兼容匹配与治理字段：`id`（`PF-*`）、`status`（`candidate|active|deprecated|conflict`）、`category`、`severity`（`blocker|major|minor`）、`profile_scope`（如 `["v242-sp0"]` / `["all"]`）、`solver_type`、`turbulence`、`error_code`、`symptom_patterns`（正则）、`code_patterns`（静态 AST/正则拦截）、`gist`（60–80 token 微坑位摘要，用于低开销注入）、`summary`、`root_cause`、`fix`、`auto_action`、`evidence_hashes`、`reviewer`、`promoted_utc`、`regression_test`。

触发源覆盖人工复盘与**事务自愈回执链**：每当出现 `error → rollback → adjusted success` 闭环，自动以 `dry-run` 提炼脱敏微坑位卡进入 `memory/candidates/`；后续 `preflight` 与同类报错重试仅按 `(solver_type, turbulence, error_code, profile_scope)` 精准注入 Top 1–2 条微卡（不塞大手册）。

```mermaid
flowchart LR
    ERR["踩坑发生\n.evidence/reviews/04-correction-*.md\n+ solve/logs/ + .evidence/receipts/"] --> DIST["omp-fluent pitfall distill\n（默认 dry-run，提取并统一 Schema v2）"]
    DIST --> CAND["memory/candidates/\n（强制 status=candidate，脱敏扫描）"]
    CAND --> TEST["Schema 校验 + 回归样本匹配\n（symptom_patterns/code_patterns 必命中原错误）"]
    TEST --> REV["具名人工物理/工程复核\n（严禁 AI 自动晋升！）"]
    REV --> PROM["omp-fluent pitfall promote <id> --reviewer <name>\n→ 移入 memory/pitfalls/ (active)"]
    PROM --> RECALL["主动免疫召回\n① query_pitfalls ② preflight/tx 静态拦截\n③ 阶段 L1 包注入"]
```

**迁移要求**：将旧仓 `pitfalls.json` 的 28 条已验证坑完整无损迁入 `memory/pitfalls/`（按 Schema v2 补齐 `status="active"`、`profile_scope`、`stage`），并逐条配套最小正则/样本回归测试。

---

## 8. 分层 MCP 架构与工具契约（#8）

### 8.1 L0–L5 六层统一映射（29 个扁平、100% 纯注解领域工具）

```text
统一对外命名：PyPI 包名 = omp-fluent-mcp | MCP 配置键名 & CLI = omp-fluent | MCP stdio 入口 = omp-pyfluent-mcp
“三方工具清单一致”精确定义为以下三份制品完全同源等价（+ 运行时第 4 方黑盒核对）：
  ① src/pyfluent_mcp_compat/catalog.py         （源码 Pydantic 元数据单一真源）
  ② expected-tools.json                        （派生工具名与扁平参数签名快照）
  ③ docs/architecture/tool-dependency-graph.json（前置/副作用/层级依赖图）
  ④ [黑盒校验] 实时 MCP tools/list === expected-tools.json
```

遵循两条设计铁律：**① 绝不把只读与写/删动作混在同一工具名下**（保留纯粹的 MCP `readOnlyHint`/`destructiveHint` 注解，供客户端安全自动放行只读）；**② 保持扁平 Schema、避免复杂 `oneOf` 判别联合**（杜绝小模型参数串台与客户端 Schema 兼容坑），稳定 `tools/list` 控制在 **29 个工具（~6–7k Token，较 72 工具省 ~65–70%）**：

| 层级 | `set_workflow_phase` 名称（按 `(session_id, run_id)` 隔离） | 对应 `run.json.phase` | 本层工具（共 29 个，标注 `[R]`只读 / `[C]`会话控制 / `[W]`写入 / `[A]`带外鉴权提议 / `[D]`清理删除） |
|---|---|---|---|
| **L0 环境与免疫** | `env` | `frame` | `env_probe` `[R]`（capabilities/`doctor`/profile/资源/`workbench`/当前 `session_id`）、`memory_query` `[R]`（L0/L1/L2 记忆与 `query_pitfalls`，另配 `omp://memory/*`） |
| **L1 项目与基线** | `frame` | `frame` / `baseline` | `run_status` `[R]`（状态/健康度 `get_simulation_health`/产物列表）、`case_inspect` `[R]`（离线元数据/字段/对比）、`api_discover` `[R]`（`search_api`/`settings_outline`/`describe_path`/`allowed_values`）、`physics_check` `[R]`（工况量级/`physics_oracle`/`plan_simulation`/`validate_plan`）、`create_run` `[W]`、`set_workflow_phase` `[C]`、`grant_manage` `[A]`（仅 `propose_grant` 生成 `challenge_nonce` 或 `revoke_grant`，**不可自批复**）、`connect` `[C]`、`disconnect` `[C]` |
| **L2 几何与网格** | `mesh` | `baseline` | `geometry_audit` `[R]`（纯只读 STEP 审计/ASCII 问题检测/尺寸核对）、`geometry_prepare` `[W]`（写出 ASCII 清洗后工作 STEP 至 `setup/geometry/`）、`mesh_audit` `[R]`（`audit_mesh_h5`/`mesh_quality`/`meshing_status`）、`switch_to_solver` `[W]`（+ `cfd_transaction` 网格作用域） |
| **L3 设置与求解** | `solve` | `execute` | `cfd_transaction` `[W]`（L2 网格作用域 / L3 求解作用域 Saga `dry_run`+`apply`，含冻结规格预检与 `spec_drift` 检测）、`solve_monitor` `[R]`（`get_monitors`/`diagnose_fluent_startup`）、`solve_control` `[W]`（`interrupt_solver`/`case_snapshot`/`journal`/`resilient`）、`recovery_diagnose` `[R]`（纯只读 `explain_failure`/`evaluate_recovery`）、`recover_tx` `[W]`（显式对账 `unknown-interrupted`） |
| **L4 后处理与验证** | `post` | `verify` | `field_extract` `[R]`（`list_fields`/切片采样/归约/面积分/`dpf_probe`）、`flux_audit` `[R]`（`flux_balance`/`boundary_flux`/收敛判定）、`validation_audit` `[R]`（`y+`/GCI/场覆盖率/参数研究） |
| **L5 图件与交付** | `deliver` | `decide` | `figure_render` `[W]`（单图/组图/XY/截图，`backend=auto\|pyvista\|paraview`）、`figure_audit` `[R]`（ROI/碰撞/共享色标/4-Pass/vision）、`report_build` `[W]`（报告生成/产物导出）、`approve_gate` `[A]`（仅推进机械 `EVIDENCE-COMPLETE` 或有效带外授权下的 `Delegated PASS`；**`Physical PASS` 须带外 CLI 签核**）、`cleanup_run` `[D]`（`dry-run`/安全清理）、`distill_pitfall` `[W]`（仅写入 `memory/candidates/`） |

> **`session_id` 来源与隔离**：`stdio` 传输在 `initialize` 握手时为本进程生成唯一 `session_id = "stdio-<pid>-<8hex>"`（未来 Streamable HTTP 复用原生 `Mcp-Session-Id`），写入 `state.db` 的 `session_layers(session_id, run_id, active_layer, updated_utc)` 表，多子代理并发操作同一 `run_dir` 互不覆盖。
> **只读跨层自由 + 写操作严格按层门禁**：所有 `[R]` 只读工具跨层随时可用（零切层死循环）；所有 `[W]/[A]/[D]` 操作严格按 `(session_id, run_id)` 当前层 + 带外激活的 `Permission Grant` 实时拦截（越层返回 `layer_blocked` + `suggested_layer`），且 `cfd_transaction` 在 `L2 (mesh)` 禁改求解器 BC/迭代。
> **三方一致校验（单源自动生成）**：仅手工维护 `src/pyfluent_mcp_compat/catalog.py`；`expected-tools.json` 与 `docs/architecture/tool-dependency-graph.json` 均由 `python scripts/check_tool_surface.py --sync` 一键自动生成，CI 以只读模式运行 `check_tool_surface.py` 防漂移，`omp-fluent doctor` 另做 ④ 黑盒握手核对。

### 8.2 写操作与跨环境边界

- 所有 Fluent 写操作固定走 Saga 补偿管线：`dry_run → preview_sha256 → Permission Grant 校验 → state.db 写 pending → checkpoint → apply → readback → verify → state.db 提交 committed`（执行或回读失败触发回滚；若崩溃或回滚未证实则强制转入 `unknown-interrupted` 并冻结后续写入，待人工执行 `omp-fluent recover-tx` 对账）。
- `omp://` 核心资源（无须占用工具槽位）：`omp://capabilities`、`omp://layers`、`omp://memory/index`（**基于 `.md` Frontmatter 内存动态生成，非读取入库 `index.json`**）、`omp://memory/index/{layer}`、`omp://memory/pack/{stage}`、`omp://memory/card/{card_id}`、`omp://contracts/{gates|steps|verdicts}`。
- **不再拆分 `omp-cfd-toolkit-mcp` 为另一套容易功能漂移的服务**：主服务 `omp-pyfluent-mcp` 在无 Fluent/无许可机器上同样可完整启动并执行全部 L0/L1（离线）/L2（文件审计）/L4（离线后处理）/L5（出图报告）工具！

---

## 9. 多方法网格划分体系（精简为 3 类正交方法，#16）

新增 `memory/selectors/meshing-methods.md` 与 `skills/fluent-sim-flow/references/meshing.md`。经优劣取舍，核心平台只纳入 **3 类真正正交**的网格方法（去掉与主方法重叠或退化的子变体，降低维护与 AI 误选成本）。每次划分落盘在 `setup/mesh/<method-id>/`，**永不覆盖上一次网格**；通过统一质量门禁后写入 `setup/mesh/selected.json`。

| 方法 ID | 定位与适用场景 | 依赖环境 | 边界层策略 | 核心优势 | 约束 / 风险与回退 |
|---|---|---|---|---|---|
| **`fluent-watertight-polyhexcore`** | **① 默认主力**：水密 CAD、常规内/外流、共轭传热（复杂窄缝在同一工作流内切 `poly` 单元参数，不另立方法） | Fluent 24.2 SP0 | `AddBoundaryLayers`（`InsertCompoundChildTask`，显式 `h0` + `growth ≤ 1.25`） | 核区六面体高效省内存、近壁多面体稳定、原生支持 BOI | 须规避 `PF-MESH-ADD-CHILD`、`PF-MESH-ARGUMENTS-CACHE`、`PF-MESH-BOI-RELATIVE-LENGTH`；失败转 `gmsh-hxt-bl-poly` |
| **`gmsh-hxt-bl-poly`** | **② 开源参数化 / 无 Meshing 许可**：复杂水密腔体、需要纯脚本可复现批处理网格（无 BL 需求仅关闭 BL 参数，不另立方法） | 隔离环境 `OMP_GMSH_PYTHON` + Fluent 求解器导入 | `Plugin(BoundaryLayer)`（显式 `open_faces`、`h0`、`growth`、`total_thickness`） | 全开源参数化、无需 Fluent Meshing 许可 | **必须**经 `fluent_poly_ingest.py` 执行 `/mesh/polyhedra/convert-domain` 抬升正交质量；**注意 `Plugin(BoundaryLayer)` 的 AGPLv3 合规提示**；失败转方法 ① |
| **`external-mesh-import`** | **③ 外部网格统一导入适配器**：接收任意外部软件（Ansys Meshing、ICEM、Gmsh Transfinite、FreeCAD 等）生成的结构化/扫掠/多面体 `.msh.h5`/`.cgns`/`.cas.h5`，强制登记 `producer_tool`、`mesh_topology`、`coord_unit` | 外部工具生成后直接导入（零强制依赖） | 随源网格保留（按需读回壁面首层尺度） | 覆盖高精度 GCI 基准与第三方网格生态 | 不宣称为单一生成算法，仅做标准化导入与质量审计；须核验 `bbox_raw`+`coord_unit` 与边界命名；无法满足时退回方法 ① |

> **取舍说明**：不单列 `fluent-watertight-poly`（只是方法 ① 内的单元类型开关）、`gmsh-hxt-opt`（只是方法 ② 关闭 BL 的退化子集）和 `fluent-fault-tolerant`（包络易吞细节且维护重；非水密脏几何优先退回 §13 FreeCAD 修补水密后再走方法 ①/②，极端脏装配体由外部工具处理后走方法 ③ 导入）。

**按物理工况与网格方法参数化的质量门禁（`MeshProfile`）**：
不再将单一数值硬编码为所有仿真的通用门禁，改为按工况配置（如 `incompressible-internal-rans`、`compressible-transonic`、`cht-solid-fluid`、`transient-vortex`、`conduction-only`），每项阈值附文献/手册依据（Fluent User Guide / 教材 / 已验证基准）：
- **普遍硬阻断**：负体积单元数 `> 0`、非 ASCII 乱码区域名（`____`）、拓扑缺失声明的必填边界、超出内存预算；
- **工况参数化核验**（不适用时诚实返回 **`N/A`**，缺证据返回 **`UNKNOWN`**）：如 `min_orthogonal_quality`（例：稳态压力基常规建议 `≥ 0.10`，目标 `≥ 0.15`，来自 Fluent User Guide）、`max_skewness`、`max_aspect_ratio`（BL 与主流分区判定）、BL 增长率、合并后面积偏差（多壁合并时启用）、`y+` 目标带（纯导热/无黏流动自动 `N/A`）、能量/质量闭合容差（密闭等温腔体按需 `N/A`）。

---

## 10. Skill 体系瘦身与外部借鉴（#5 & #9）

### 10.1 外部学习基准（P5 启动前必读提炼）

1. **[cavoiie/fluent-cfd-skill](https://github.com/cavoiie/fluent-cfd-skill)**：学习其开放 `SKILL.md` 标准 + 紧凑路由 + 领域化 `references/` 拆分方式（`workflow`、`solver-selection`、`boundary-conditions`、`turbulence-and-wall-treatment`、`numerics-and-convergence`、`validation-checklist`、`error-recovery`、`pyfluent-mcp`），并在文档中显式注明借鉴来源与开源协议合规性（不未经许可整段照搬）。
2. **[ansys/pyfluent](https://github.com/ansys/pyfluent)**（含 `AGENTS.md`）与 **[ansys/pyfluent-mcp](https://github.com/ansys/pyfluent-mcp)**：学习其“确定性基础设施 vs AI 推理层”职责边界与最新 API 习惯。

### 10.2 旧仓 Skill 逐项去留决策表

| 旧仓路径 | 决策 | 新仓去向与理由 |
|---|---|---|
| `skills/fluent-sim-flow/` + `.omp/skills/fluent-sim-flow/`（目前两份已分叉：4.8 KB vs 11.0 KB） | **合并重写** | 仅保留 `skills/fluent-sim-flow/` 为唯一真源（`SKILL.md` 控制在 ~200 行内，其余全放 `references/`）；原 lint/tests 迁入 `scripts/check_skills.py` 与 `tests/` |
| `skills/fluent-data-offline/` + `.omp/skills/fluent-data-offline/` | **去重保留** | 仅保留 `skills/fluent-data-offline/`（独立触发场景明确：零求解器场数据读写/归约/传输） |
| `skills/journal-figure/` + `.omp/skills/journal-figure/` | **去重保留** | 仅保留 `skills/journal-figure/`（独立触发场景明确：单图与出版级组图/4-Pass 审图） |
| `skills/ansys-license-recovery/` + `.omp/skills/ansys-license-recovery/` | **去重保留** | 仅保留 `skills/ansys-license-recovery/`（`windows-local-flexnet.md` 38 KB 保持按需 reference，绝不塞进 `SKILL.md`）；明确以功能探针 `PROBE_PASS` 判定就绪，**不设 `HashMismatch` 阻断门禁** |
| `.omp/skills/verify-pyfluent-compat/` | **保留在内部** | 仅留 `.omp/skills/`（仓库研发/兼容性校验专用，不污染用户上下文） |
| `.omp/skills/verify-recovery-safety/` | **保留在内部** | 仅留 `.omp/skills/`（恢复状态机形式化安全校验专用） |
| `skills/AUTHORING.md` + `skills/templates/my-fluent-workflow/` | **瘦身保留** | 保留 `skills/AUTHORING.md` + `skills/templates/custom-cfd-workflow/`（供用户写领域专属 Skill） |
| `skills/examples/quick-check/` | **移出或删除** | 并入 `docs/prompts/` 与 `demo/`，避免占用 Skill 发现目录 |

### 10.3 `skills/fluent-sim-flow/references/` 子模块规划

遵循“**优先放 `references/`，仅可独立触发+独立运行时才升格为独立 Skill**”原则：

| 子模块文件 | 职责 | 对应用户参考表 |
|---|---|---|
| `geometry.md` | CAD/STEP 检查、ASCII 清洗、水密性、FreeCAD 建模衔接 | `fluent-geometry` |
| `meshing.md` | 3 类正交网格方法选型矩阵、BL 与 `y+`、BOI、多壁合并、质量门禁 | `fluent-meshing` |
| `physics.md` | 模型选择（稳态/瞬态、层流/RANS/LES、传热/多相/组分/旋转）与量级核算 | `fluent-physics` |
| `convergence.md` | 残差、对齐监控窗口、有符号质量/能量守恒与近零判据 | `fluent-convergence` |
| `recovery.md` | 发散诊断、单变量回退阶梯、硬边界、事务回滚与预算耗尽停机 | `fluent-recovery` |
| `validation.md` | 网格/时间步独立性（GCI）、实验/测量验证、不确定度与覆盖率 | `fluent-validation` |
| `parametric.md` | 参数研究设计、隔离目录、并行预算与可行点追踪 | `fluent-parametric` |
| `optimization.md` | 设计空间、目标/约束、候选点高分辨率复核（禁仅凭代理外推） | `fluent-optimization` |
| `report.md` | 证据报告结构、声明=数值+定义+来源+裁决、签核边界 | `fluent-report` |
| `visualization.md` | **轻路由指针**：仅列单图/组图触发规则与渲染后端（PyVista / ParaView）选择并跳转 `journal-figure`，杜绝双份标准漂移 | `journal-figure` 协同 |
| `pitfall-replay.md` | 踩坑蒸馏→候选隔离→复核晋升→召回标准操作 | Pitfall Flywheel |
| `mcp-layers.md` | L0–L5 切换策略、30s 异步轮询与 `AsyncJob` 规则 | 分层 MCP |
| `multi-model-review.md` | 三角色轻量调度规则与 `.evidence/reviews/` 交接格式 | #14 多模型审查 |
| `pyfluent-api.md` | v242 SP0 API 边界、FieldData vs SVAR、D1–D6 实测陷阱速查 | SP0 适配 |

**自动化体量与一致性守卫（`scripts/check_skills.py` + `tests/test_skill_tool_examples.py`）**：
- 强制 `SKILL.md ≤ 250 行`、frontmatter 合法、全部相对链接有效、`references/` 全量在 `SKILL.md` 索引表登记、零跨 `skills/` 与 `.omp/skills/` 的同名重复；
- 每个 Skill 统一补齐 `When not to use`（不适用范围、信息不足处置、可推断 vs 须用户确认参数）与 `Common mistakes`；
- **示例参数自动化校验**：解析所有 Skill 文档里的工具名、参数键、必填项与枚举，直接对照 `catalog.py` / 真实 `tools/list` Schema（只读示例实测调用、写入示例走 mock），彻底杜绝类似旧仓文档写 `clean_ascii=true` 而真实参数为 `clean_output_path` 的漂移。

---

## 11. 单图、双后端渲染与出版级组图规范（#11）

统一在 `skills/journal-figure/` 与 `omp_platform/render/` 落地，产物分存 `result/figures/single/` 与 `result/figures/composite/`。

### 11.1 双离线渲染后端（零 Ansys 许可）

通过 `figure_render(..., backend="auto|pyvista|paraview")` 统一调度（均经 `AsyncJob` + `BatchSubprocessRunner` 批量隔离运行，避免 30s 超时重算与 VTK 内存泄漏）：

| 渲染后端 | 适用场景 | 依赖与隔离 | 关键渲染规范 |
|---|---|---|---|
| **`pyvista`（默认内置）** | 常规 2D/3D 云图、矢量、网格局部放大、`y+` 壁面分布、残差与 XY 验证曲线、CI 自动出图 | `omp-fluent-mcp[figures]`（`pyvista`/`vtk`/`matplotlib`） | 无需外部软件，默认 `auto` 兜底；无头/CI 强制 `PYVISTA_OFF_SCREEN=true`；支持导出 `.npz` 切片 |
| **`paraview`（可选增强）** | 复杂多面体大网格 `.cas.h5`/`.dat.h5` 的高质量 3D/2D 切片、等值面、流线与论文主图 | 外部 ParaView `pvpython`（在 `config.toml` 配置 `pvpython`，由 `CapabilityProbe` 自动探测；缺失时降级提示 `unavailable`） | 只读 `FluentCFFCaseReader`；支持 `--batch render_job.json` 单进程批量渲染全部切面（提速 5–10x）与 `--force-offscreen-rendering`；2D 切片采用薄板局部 `Clip → Tetrahedralize → Slice` 防多面体破洞与内存爆炸；2D 切片关闭镜面/漫反射（`Ambient=1, Diffuse=0`）保真色标；黑色 `FeatureEdges` 边界描边；若启用 `CellDatatoPointData` + `InterpolateScalarsBeforeMapping`，必须在图注与回执中显式标注“节点平滑插值”（区别于原始单元值） |

两类后端均只输出**裸资产与标准化回执**，进入同一套组图合成、4-Pass 审计与 §9 验收流水线。`backends/paraview.py` 直接调用 `scripts/paraview_render.py`（由 `pvpython` 执行），保持单一渲染实现、零逻辑重复。

### 11.2 单图与组图标准

- **单图标准族（`single/`）**：① 标量云图（压力/温度/速度/涡量）；② 矢量图/流线图；③ 网格局部放大与边界层细节；④ 近壁 `y+` 分布直方图/壁面云图；⑤ 残差与物理监控收敛曲线；⑥ XY 剖面验证曲线（含不确定度误差棒）；⑦ 仿真 vs 实测散点 Parity 图。
- **组图模板库（`composite/`）**：沿用并规范化 **9 类通用**声明式 JSON 模板——`gallery_3d`、`graphical_abstract`、`hero_callout`、`locator_matrix`、`oblique_plane_paths`、`parametric_row`、`scheme_matrix`、`validation_xy`、`geometry_locator_sections`（左侧半透明 3D 模型+任意切面定位、右侧 2×2 统一色标截面、底部沿程指标折线；适用于管道、风道、联箱、阀门、换热器等任意内/外流几何，严禁绑定特定算例）。
- **组图与数据保真硬约束**：
  1. 先渲染**裸资产**（3D 面板 `show_scalar_bar: false`，输出至 `assets/`），再按目标期刊栏宽（`nature-1col/2col`、`elsevier-2col`、`asme-2col`、`thesis-cn`）合成拼图；
  2. 同类 A/B 对比图强制**共享色标范围、规范刻度与离散阶数**；
  3. 感知均匀且色盲安全色表（`viridis`/`cividis`/`plasma`/`RdBu_r`）；
  4. 明确标注单位、视角、插值方式（区分 `raw`/`cell`/`nodal`/`linear`/`publication`）及 `(a)(b)(c)` 子图标签；**禁止跨越实体/空洞/非连通域做盲目质心三角剖分**，优先保留原网格拓扑并屏蔽无效单元，记录插值前后 `min/max` 防止极值超调（定量指标一律算自原始数据）；
  5. **确定性图形防错与视觉审计**：
     - 摒弃失效于纯白图的 `Image.getbbox()`，改用通道标准差/动态范围 + **实际绘图区 ROI 覆盖率** + 全透明/全黑/全白/单色检测（均匀物理场以原始场数据裁决，不误拒）；
     - 渲染层自动执行 **文本框 bbox 碰撞检测**、**共享 colorbar 范围与全部子图实际 `min/max` 一致性校验**（杜绝色标只反映最后一张子图）及色标白名单校验；
     - *（v1.1 扩展：围绕数值极值/最差网格质量/回流反号点的 600-DPI 自动局部放大 inset）*。
  6. **强一致性清单**：同步导出 `figure_manifest.json`（含 `schema_version`、绑定 `data_sha256`、`recipe_sha256`、`image_sha256`、`renderer`、`result_version`）并接入 CI 校验，杜绝摘要尺寸与提交图片不一致；
  7. **4-Pass 自动审计 + 视觉验收**（`source_flowfield_untouched=true`），结果绑定 `review_subject` 写入 `result/figures/qa/acceptance.json`。

---

## 12. 独立双层 Demo 矩阵（#6）

彻底与 `projects/` 隔离，所有运行输出统一落盘 **`demo/.runs/`**（`.gitignore`）。明确区分**解析/合成验证**与**真实 Fluent 求解**，严禁混淆：

| 层级 | Demo ID | 类型与覆盖能力 | 依赖 | 关键预期产物与断言 |
|---|---|---|---|---|
| **Tier A（CI 必跑，零 Fluent）** | `channel` | 平行板充分发展流 + 三组网格 GCI | 纯 Python | 压降、外推均速、表观阶 `p ≈ 2` |
| **Tier A** | `pipe` | 圆管充分发展层流量级核算 | 纯 Python | `Re = 500`、解析压降 |
| **Tier A** | `heat` | 双层平壁串联热阻 + 能量闭合 | 纯 Python | 总功率 `400 W` |
| **Tier A** | `traverse` | 管道/通道截面测点遍历面积加权 vs 算术平均 + 不确定度 | 纯 Python | 点均值 vs 环带面积均值、扩展不确定度 `k=2` |
| **Tier A** | `transient` | 后向 Euler 衰减误差 + 稳态判据防误判 | 纯 Python | 误差随 `dt` 收敛；稳态判据诚实返回 `UNKNOWN` |
| **Tier A** | `missing-evidence` | 缺项故障注入保护 | 纯 Python | 缺 x 速度残差 → 强制 `UNKNOWN` |
| **Tier B（v1.0 核心实机/出图）** | `laminar-channel-exact` | 2D 平行板充分发展层流解析解真求解验证（`u(y)=1.5*U_bar*(1-(2y/H)^2)`）+ 3 网格 GCI | Fluent SP0 + 许可 | 速度剖面误差、压降、最大/平均速比与加密收敛阶 |
| **Tier B（v1.0 核心实机/出图）** | `mixing-elbow-species` | 3D 弯管混合/传热/组分全流程（含单图+组图+`cleanup-run`） | Fluent SP0 + 许可 | 完整 `state.db`/只读投影 `run.json`/`manifest.json`/`solve/final`/`result/figures/{single,composite}`/`report.md`/`.evidence/` |
| **Tier B（v1.0 核心出图）** | `figures-suite` | 离线渲染单图与组图全链验收（含 PyVista 默认与可选 ParaView `pvpython --batch` 对比） | `omp-fluent-mcp[figures]`（可选 `pvpython`） | `single/`、`composite/`、`figure_manifest.json`、`qa/acceptance.json` |
| **Tier B（v1.1 扩展）** | `rotating-mrf` / `recovery-drill` | 旋转域 MRF 与受控发散恢复/Pitfall 演练 | Fluent SP0 + 许可 | 扭矩/通量平衡；单变量回退 + `memory/candidates/` 候选草稿 |

> **Demo 工程铁律（吸收评审 §3.3–§3.5 & §8）**：
> - Demo **严禁**维护第二套简化收敛判定（禁止 `max(residuals.values()) <= tol` 漏判缺失方程或 `NaN`），一律直接复用 `omp_platform/post/` 的统一判定器；
> - Demo **严禁**后处理覆盖求解摘要（图件与统计按 `result/` 版本化写入，并与 `figure_manifest.json` 哈希一致校验）；
> - Demo 真实求解路径统一接入 `apply_cfd_transaction` 与真实递增 `seq`，不伪造受保护标识；
> - 凡属几何缩尺案例，须在 README 与图面醒目标注 `Re_model / Re_prototype` 差异，且在不可压缩等温模型下拦截马赫数超限的 `reynolds-matched` 求解。

---

## 13. AI 自动化建模生态：FreeCAD MCP 闭环（#13）

规范落在 `docs/ai/freecad-geometry.md`，定位为**上游几何生产生态**（非核心运行时强依赖，未装 FreeCAD 不影响求解与离线分析）。

### 13.1 信任边界与目录隔离（高风险可选外部适配器）

- 明确声明：FreeCAD MCP 的 `execute_code` 以本机用户权限运行任意 Python（**非沙箱**），独立于核心 MCP 安全承诺，仅作为高风险可选外部适配器。
- 仅连接本项目自有启动的带 GUI FreeCAD 实例（默认 XML-RPC `127.0.0.1:9875`）；端口被占用时拒绝连接，严禁杀未知进程。同时支持无头 **`freecadcmd.exe`** 执行参数化 `build_domain.py` 批量重导 STEP，降低对桌面窗口的依赖。
- **所有草稿产物写入 `projects/<slug>/work/geometry/`**（严禁写入只读 `inputs/`！）；`build_domain.py` 每次执行须经人工核对脚本哈希并一次性确认，禁止由不可信图纸内容自动触发。

### 13.2 9 步流体域建模与双签核晋级流水线

1. **读取平面图纸**：用户将原始图纸放入只读 `projects/<slug>/inputs/drawings/`，AI 提取关键尺寸、公差、单位与流道拓扑（缺尺寸必须提问，禁止猜测）。
2. **流体域方案生成**：明确**只建流体域**（内流腔体布尔并集，或外流计算域包围盒布尔减实体/挡板），显式列出单位换算（如 `mm → m`）和预计边界命名清单（**纯 ASCII**，如 `inlet_main`、`outlet_top`、`wall_casing`，杜绝 `PF-MESH-NONASCII-STEP`）。
3. **FreeCAD MCP 参数化建模**：在 `work/geometry/` 生成参数化 `build_domain.py` 与 `.FCStd`。
4. **自动标注关键尺寸**：在 `work/geometry/` 利用 Draft/TechDraw 自动生成带标注的三视图与等轴测投影 PNG，并导出 `dimension-check.json`（字段：`dim_id`、`drawing_value`、`model_value`、`unit`、`tolerance`、`abs_err`、`status`）。
5. **AI + 人工双重核对**：AI 先逐项核对 `dimension-check.json` 与投影图（检查穿模、未闭合、流向错）；**人工必须逐项签核关键特征尺寸与进出口位置**。
6. **导出草稿 STEP**：在 `work/geometry/` 生成纯 ASCII 命名的 `draft.STEP`。
7. **哈希晋级至不可变 `inputs/`**：双签核通过后执行显式 `promote-geometry`，**一次性复制并锁定**最终 `.STEP` 到 `projects/<slug>/inputs/geometry/`，在 `input_manifest.json` 记录 FreeCAD 版本、单位、缩放比、源 `work/geometry/` SHA-256（`promoted_from_work_sha256`）与签核人。
8. **几何审计**：调用 L2 `audit_step_geometry` 核验水密性、包围盒尺寸、面积、法向与非 ASCII 字符。
9. **进入 Frame**：锁定只读源输入，后续网格清洗副本仅写入 `run/setup/geometry/`。

---

## 14. 轻量异质多模型审查体系（#14）

### 14.1 三角色独立配置模板（`.omp/config.example.yml`）

```yaml
# 用户可按自身 Provider 与偏好自由替换 model ID；严禁提交 API Key
modelRoles:
  cfd_planner: google/gemini-<configured-model-id>     # 规划、建模方案、网格选型、静态核查
  cfd_runner: deepseek/deepseek-<configured-model-id>  # 独占实时 Fluent 会话与事务执行
  cfd_review: openai/gpt-<configured-model-id>         # 独立预审、诊断与终审

retry:
  # 硬约束：回退链严禁跨入审查模型所属 Provider/模型族，防止异质性静默失效
  fallbackChains:
    cfd_planner: []
    cfd_runner: []
    cfd_review: []

policy:
  require_fresh_context_final_review: true
  require_heterogeneous_final_review: true
  heterogeneity_basis: canonical_model_family          # 忽略别名、上下文长度后缀与推理档位
```

### 14.2 轻量风险分级调度（避免加重系统）

| 任务类型 | 调度路径 | 上下文要求 |
|---|---|---|
| 只读体检、离线后处理、查记忆、快图 | 主会话直接完成（0 额外代理） | 留存回执与视觉检查 |
| 复核旧结果、仅审图、争议复盘 | 仅派 `cfd_review` | 只读磁盘证据，不重跑 |
| 常规新算例、标准设置、续算 | `cfd_planner → cfd_runner → cfd_review`（终审） | 每次派发全新上下文 |
| 改网格、改物理模型/BC、高不确定度、正式交付 | `cfd_planner → cfd_review（预审）→ cfd_runner → cfd_review（终审）` | 终审必须 fresh context 且与规划、执行模型族均异质 |

### 14.3 轻量交接契约（`.evidence/reviews/`）

不引入任何额外重型编排服务，只用成对的 JSON + 中文 Markdown 文件串联 `upstream_handoff` SHA-256：
- `01-plan-review-r{k}`（预审，高风险）
- `02-proposal-r{k}-handoff`（规划）
- `03-execution-r{k}-handoff`（执行）
- `04-correction-r{k}-handoff`（异常诊断，也是 Pitfall Flywheel 上游输入）
- `99-final-review-r{k}`（终审）

每份 JSON 必须记录真实 `actor.model_id`、`fresh_context`、`evidence_refs[]`、`findings[]`、`decisions[]` 与 `next_stage_contract`。**控制边界声明**：MCP 服务端无法强迫外部客户端切换模型——异质派发与新上下文由 **OMP Agent + Skill** 负责执行，而 **`omp_platform`（`validate-run`）** 负责对磁盘交接链做确定性事后硬校验；若 `model_id` 不可核实、发生跨组回退或与规划/执行同族，终审强制判 `heterogeneity_unverified` 并阻断正式跨模型签核。

---

## 15. 保姆级三块安装文档与 Prompt 示例库（#10 & #12）

### 15.1 安装文档写作铁律与三份本机配置边界

先明确三份本机配置各自的单一职责（互不混淆、均禁入 Git 含密钥/绝对路径）：
- **机器环境配置**（Windows `%APPDATA%\omp-fluent\config.toml`，Linux `~/.config/omp-fluent/config.toml`，由 `omp-fluent setup` 维护）：Ansys、Profile、DPF、Workbench、Gmsh、FreeCAD、`pvpython` 等路径；
- **Agent 角色配置**（`.omp/config.yml`，从 `.omp/config.example.yml` 复制）：`modelRoles`、`fallbackChains`、`policy`；
- **MCP 连接配置**（`.mcp.json` 或 Codex/Claude/VS Code 用户配置，由 `omp-fluent mcp-config` 生成）。

`docs/getting-started/` 拆为清晰三块 + 总览索引，**每一步严格包含 5 个固定模块**：
1. **本步目标与前置检查**（系统、磁盘、网络/离线 wheelhouse、所需账号）
2. **复制给 AI 的 Prompt**（开箱即用、含只读先查后改护栏、明确禁止破坏系统 Python/Ansys）
3. **预期输出与关键指标**（用户一眼判断是否成功）
4. **常见报错与回退**（路径空格、代理、依赖冲突、许可 `-95`/`Invalid host`、端口占用）
5. **通过门禁**（可执行校验命令，退出码 `0` 才进下一步）

| 文档 | 内容范围 |
|---|---|
| `docs/getting-started/README.md` | 三阶段流程图、硬件与软件清单、可选组件矩阵（Fluent / DPF / Workbench / Gmsh / FreeCAD / ParaView） |
| `docs/getting-started/01-project-config.md` | 克隆仓库 → Python 3.12 独立 `.venv` → 工作站一键安装 `pip install -e ".[all]"`（纯离线/CI 用 `.[figures]` 或 `.`，提供 `constraints-win-py312.txt` / `uv.lock` 锁依赖）→ 可选隔离环境（`.venv-dpf`/`.venv-workbench`/`OMP_GMSH_PYTHON`/FreeCAD/ParaView `pvpython`）→ `AWP_ROOT242` 检查与 Profile 校验 → `omp-fluent setup`（支持 `--pvpython`）/ `doctor` → Tier A Demo 全绿 |
| `docs/getting-started/02-omp-agent.md` | 明确区分 **OMP Agent CLI** 与本项目包；安装 OMP Agent、确认版本、挂载 `.agents/skills.json`（4 个用户 Skill）、写入 MCP 配置（`.mcp.json` / Codex / Claude / VS Code，不泄露本机绝对路径进 Git）、验证 `tools/list` 与 `omp://capabilities` |
| `docs/getting-started/03-model-connect.md` | 接入 Gemini / DeepSeek / GPT（或其他兼容 Provider）、填写本地 `.omp/config.yml` 三角色与 `fallbackChains`、API 连通性与真实 `model_id` 核验、异质隔离测试、跑通首条只读 + 小型 Demo 任务 |

### 15.2 Prompt 示例库（`docs/prompts/README.md`）

迁移升级旧仓 13 条实测 Prompt，扩展至 **20 条**标准模板（每条含 `<占位符>`、停止条件与期望产物）：
01 环境与版本盘点 · 02 本地全能力安装与 `doctor` · 03 SP0 Profile 生成与 15 步资格验证 · 04 MCP 连通性与层级切换验证 · 05 FreeCAD 2D→3D 流体域建模与自动标注核对 · 06 STEP 几何审计与 ASCII 清洗 · 07 网格方法选型（3 类正交方法决策） · 08 网格生成/导入与质量门禁 · 09 物理量级、`Re/Ma` 与 `y+` 核验 · 10 新算例分阶段规划与受控求解 · 11 续算（严禁重初始化） · 12 残差、对齐监控与有符号守恒收敛判定 · 13 失败诊断与单变量恢复 · 14 Pitfall 蒸馏、复核与晋升 · 15 网格独立性（GCI）与参数研究 · 16 截面测点遍历验证与不确定度 · 17 单图生成与验收（含 PyVista / ParaView 后端选择） · 18 多面板组图生成与 4-Pass 审计 · 19 检查点 `dry-run` 安全清理与报告交付 · 20 三模型异质审查派发。

### 15.3 价值优先首页 README 与 Prompt/性能基准

- **首页 README 结构**：项目定位（*OMP Fluent — An AI-native CFD workflow platform for Ansys Fluent*）→ 直观效果图与异常恢复演示 → 一句可粘贴自然语言 Prompt → 3 分钟离线体验 → 完整安装 → 支持矩阵 → 架构与可信度设计（治理细节放在首次体验之后）。
- **Prompt 回归基准（`benchmarks/prompts/`）**：覆盖离线审计、圆管/通道、续算、网格失败、缺许可、GCI、出版图、输入不全 8 类用例，量化工具命中率、非法动作拦截率、Token 消耗与数值误差*（配对消融评测 `benchmarks/paired/` 列入 v1.1）*。
- **CI 分层矩阵（取代显式少数文件列表）**：`L0` Ubuntu 静态与契约 → `L1` Ubuntu 全量无许可单测 → `L2` Windows 路径/中文/空格/LF-CRLF 哈希/入口 → `L3` 干净 venv Wheel 安装 → `L4` MCP stdio 黑盒握手 → `L5/L6` 本机 Fluent 空白连接与基准小算例回滚 → `L7` 性能基准（数组采样、流式哈希、渲染、MCP 冷启动）。

---

## 16. 分阶段实施路线图（M0 最小纵向闭环 → P1–P8，杜绝大爆炸重构）

| 阶段 | 核心目标 | 关键交付物 | 硬完成门禁 |
|---|---|---|---|
| **P0** 洁净建仓与基线冻结 | 初始化 Git、目录骨架、`.gitignore`/`.gitattributes`、根 `pyproject.toml`（含 Hatchling 映射）、基础 CI | 目录树、`AGENTS.md`、`GLOSSARY.md`、`docs/architecture/`（含威胁模型与三方工具定义）、`guardrails.yml` | `check_all.py --group static` 与 `git diff --check` 零告警 |
| **M0 最小纵向闭环（Walking Skeleton）** | **优先打通最薄端到端脊柱**，先验证核心架构再铺开子系统：`doctor → init-run → connect/read → 单补偿事务（+ readback）→ save/reload → offline report` | 最小 `verdicts.py`、`SQLite WAL RunStore`、最小 `ApprovedTransaction`（Saga + `unknown-interrupted`）、最小 `omp-pyfluent-mcp`（稳定 `tools/list`）、离线假后端 + 报告投影 | 一条命令跑通全链路闭环（含崩溃注入落 `unknown-interrupted` 验证） |
| **P1** 内核加固、数学核移植与安全边界 | 在 M0 脊柱上补齐并发、路径/进程安全、物理规格编译与流式性能，**精选移植验证数学核** | `resolve_confined_path`、子进程最小 env/Job Object、`jobs/`、移植并修复的 `physics`/`geometry`/`meshing(bbox_raw)`/`recovery`、`capabilities/`、`config.py`、`--spec` 预检器、`sha256_file` + 增量 GBK transcript | 并发竞态/崩溃/路径穿越(junction/symlink/UNC)/worker 超时禁重跑/规格超差/零 `sys.path` 故障注入测试全绿 |
| **P2** 项目隔离、`parent_run` 指针与安全清理 | 落地 `projects/_template/`（拆分 `inputs/` 与 `work/geometry/`）、只读 JSON 投影、`parent_run` 零拷贝指针、安全清理 | `init-project`、`init-run`（支持 `--from-parent` + `patch.json`）、`promote-geometry`、`cleanup-run`（实时复算 `solve/final` 哈希前置 + 保护 `state.db*`）、`ArtifactView`、`check_architecture.py` | `inputs/` 不可变；子分支不复制/不改父文件；清理前置 `reload-receipt.json` 与 DB 无待决事务生效 |
| **P3** MD+YAML Memory 叠加层与 Pitfall Flywheel | 落地根 `memory/`（`omp-public/*`，`.md` + YAML Frontmatter，不提交 `index.json`）、Overlay 命名空间与显式 `overrides`、脱敏门禁、迁移 28 条坑与微卡飞轮 | `memory/` 全套 `.md` 卡、`check_memory.py`、`pitfall distill/promote`（60–80 token 微卡）、wheel 打包验证 | 同命名空间冲突阻断；跨命名空间显式 `overrides` 可用；候选不可自动晋升；wheel 离线可动态生成 L0 索引（不含 `candidates/*.md`） |
| **P4** SP0 适配、29 工具稳定分层 MCP 与复合接口 | 补齐 `catalog.py` 单源派生（29 个扁平 100% 纯注解工具）、只读跨层自由 / 写操作按 `(session_id, run_id)` 拦截、带外授权与签核、`v242-sp0` Profile 生成与 Parity Matrix | `src/pyfluent_mcp_compat/`、`src/omp_fluent_mcp/cli.py`（含 `profile`/`grant`/`gate`/`recover-tx`）、`check_tool_surface.py`、`v242-sp0/{profile-lock.example,official-parity-matrix,expected-tools}.json` | ①②③④ 工具清单全一致；100% 纯注解校验与防自授权单测通过；双客户端并发切层无串扰；离线启动 `< 0.3s`；实机 15 步 SP0 回执 |
| **P5** 3 类网格体系、Skill 瘦身与外部借鉴 | 调研吸收 `cavoiie/fluent-cfd-skill`（合规注明来源）等；重写 4 个用户 Skill + 14 个 `references/` + 2 个内部验证 Skill；重建干净版 `gmsh_step_mesh.py` 与 `fluent_poly_ingest.py` | `skills/`、`.omp/skills/`（仅 2 个验证技能）、`check_skills.py`、`tests/test_skill_tool_examples.py`、3 类网格参数化 `MeshProfile`、AGPLv3 隔离合规提示 | 零重复 Skill；`SKILL.md ≤ 250 行`；工具示例 Schema 校验全绿；Gmsh 脚本离线测试通过 |
| **P6** FreeCAD 生态、精简双层 Demo 与双后端出图 | 落地 `docs/ai/freecad-geometry.md` 与 `promote-geometry` 流程；构建 v1.0 Tier A（6 离线）+ Tier B（3 核心：`laminar-channel-exact`、`mixing-elbow-species`、`figures-suite`）；打通 `PyVista` + 可选 `ParaView (--batch)`、ROI + 碰撞 + 共享色标防错 | `demo/run_demo.py`、`demo/cases/`、`scripts/paraview_render.py`、`backends/paraview.py`、9 类通用组图模板、`figure_acceptance` | Tier A 零许可全绿；产物只在 `demo/.runs/`；图件确定性防错与 `figure_manifest.json` 哈希校验通过 |
| **P7** 三块保姆级文档、Prompt、首页 README 与多模型角色 | 写齐 AI 代配三块安装文档、20 条 Prompt、价值优先 `README.md`/`README.zh-CN.md`、`benchmarks/prompts/`（8 类）、三角色配置模板 | `docs/getting-started/`、`docs/prompts/README.md`、`README.md`、`README.zh-CN.md`、`benchmarks/prompts/`、`.omp/config.example.yml`、`.omp/agents/`、`docs/ai/multi-model-review.md` | 干净环境按文档 Prompt 演练闭环通过；跨组 fallback 拦截单测与 fresh-context 异质性校验通过 |
| **P8** 双套独立门禁验收与发布 | **严格拆分**：**Gate Suite A（开源发布门禁，零 Fluent）** 与 **Gate Suite B（本机实机资格验证门禁，需许可）** | 开源发布报告与 Wheel；实机 SP0 资格验证报告与 Tier B 完整证据包 | §17.2 验收矩阵逐项闭合（A 绿即可开源发版，B 绿才声明本机 SP0 实时就绪） |

---

## 17. 全局停止条件与可执行验收矩阵

### 17.1 停止条件（任一触发即停止自动推进并保留现场）

- **运行时 Profile 契约哈希**（`profile-lock.json` 中 Fluent build/SP、PyFluent 版本、API tree/codegen）变化且未重新完成 SP0 验证（与**许可组件 `HashMismatch`** 无关；许可就绪只看 `PROBE_PASS`，不设 `HashMismatch` 阻断门禁）；
- SP0 读写或重载验证缺少实测回执，或外部事务出现未对账的 `unknown-interrupted`；
- 不可变 `projects/<slug>/inputs/` SHA-256 发生变更；
- 出现 `unknown` / 非有限值 / 许可失败却被标为 `0` 或 `PASS`；
- `cleanup-run` 在缺少 `solve/final/reload-receipt.json` 或 `state.db` 尚有未结事务时被强行触发；
- `catalog.py` / `expected-tools.json` / `tool-dependency-graph.json` 三方不一致或实时 `tools/list` 偏离快照；
- 公共 `memory/` 扫描命中本地绝对路径、真实项目名或敏感凭据；
- 终审模型 `model_id` 不可核实、未启用 fresh context 或与规划/执行模型同族；
- `demo/` 向 `projects/` 发生任何写入，或路径守卫拦截到 symlink/junction/UNC 越界。

### 17.2 可执行验收矩阵（双套门禁彻底解耦）

#### Gate Suite A — 开源发布门禁（零 Fluent / CI 必跑）

| ID | 验收项 | 执行命令 | 输入/夹具 | 预期值 / 容差 | 证据产出 | 负责门禁 |
|---|---|---|---|---|---|---|
| A01 | 静态、普适性与架构守卫 | `python scripts/check_all.py --group static` | 源码树 | 退出码 `0`；零 `sys.path` 侵入；零硬编码项目名/单算例脚本 | `static-report.json` | CI / `omp_platform` |
| A02 | 核心 Wheel 单发行构建与干净安装 | `pip wheel . -w dist/` → 干净 `.venv` `pip install dist/omp_fluent_mcp-*.whl`（离线用 `--no-index --find-links <wheelhouse>`）+ `omp-fluent doctor --json` | `pyproject.toml` + `memory/` | 退出码 `0`；无 Fluent 时 `overall="DEGRADED"`（非 `FAIL`）；wheel 内含 `_bundled_memory/` 且**不含 `candidates/*.md`** | `wheel-install-receipt.json` | CI |
| A03 | SQLite 台账 + Saga 故障注入 + 安全边界 | `python -m unittest tests/test_store_saga.py tests/test_security_paths.py tests/test_batch_runner.py` | 模拟 Fluent / 崩溃注入 / symlink & junction & UNC 夹具 | 退出码 `0`；崩溃必落 `unknown-interrupted`；孤儿回执拒绝假成功；批量子进程超时禁盲重跑且 Job Object 干净回收；越界路径 100% 拒绝 | `unit-report.xml` | CI / 内核 |
| A04 | 三方工具清单 + 纯注解 + 写层隔离 + 防自授权 | `python scripts/check_tool_surface.py` + `tests/test_mcp_layers.py` | `catalog.py` / 自动派生的 `expected-tools.json` 与 `tool-dependency-graph.json` + stdio 子进程 | ①②③④ 集合差集 = `∅`；29 工具 100% 纯注解（零读/写混装）；只读跨层放行、越层写返回 `layer_blocked`；MCP 无法自批 Grant 或自签 `Physical PASS` | `tool-surface-receipt.json` | CI / MCP |
| A05 | MD+YAML Memory 命名空间 / 脱敏 / 微卡飞轮 | `python scripts/check_memory.py` + `tests/test_pitfall_flywheel.py` | `memory/` + 伪造敏感路径/项目名夹具 | 退出码 `0`；动态 L0 索引确定性一致；敏感注入被拒；显式 `overrides` 可用；候选不可自动晋升 | `memory-audit.json` | CI / Memory |
| A06 | Skill 去重与工具示例 Schema 校对 | `python scripts/check_skills.py` + `python -m unittest tests/test_skill_tool_examples.py` | `skills/` + `.omp/skills/` + `catalog.py` | 退出码 `0`；零同名重复；`SKILL.md ≤ 250` 行；示例工具名/参数/枚举零失配 | `skill-audit.json` | CI / Skills |
| A07 | 性能与单位诚实性回归 | `tests/test_array_perf.py` + `tests/test_mesh_units.py` | 20 万×3 合成数组 + mm 坐标 HDF5 夹具 | 向量采样维度完整、slice-first 较全量 `tolist()` 显著加速（记录基线）；未确认单位必输出 `bbox_raw`+`coord_unit="unknown"` | `perf-receipt.json` | CI |
| A08 | Tier A 6 项离线 Demo | `python demo/run_demo.py --tier a` | `demo/cases/tier-a-offline/` | 退出码 `0`；数值相对误差 `≤ 1e-6`（绝对 `≤ 1e-10`）；`transient` 稳态判据与 `missing-evidence` 返 `UNKNOWN`；`projects/` 零写入 | `demo/.runs/tier-a-summary.json` | CI |
| A09 | 双后端出图防错（PyVista 无头必跑） | `pip install ".[figures]"` 后在 `PYVISTA_OFF_SCREEN=true` 下执行 `python demo/run_demo.py --case figures-suite --backend pyvista` | 合成多面板 + 纯白/碰撞/错色标反例夹具 | 退出码 `0`；反例 100% 被拒；正常图过 ROI/碰撞/共享色标/`figure_manifest.json` 哈希校验 | `demo/.runs/figures/qa/acceptance.json` | CI |
| A10 | 多模型隔离 + 文档与 Prompt 完备 | `tests/test_model_roles.py` + 文档链接校验 | `.omp/config.example.yml` + `docs/getting-started/` + `docs/prompts/` | 同族或跨组 fallback 必标 `heterogeneity_unverified`；死链 = 0；三块安装文档含全部 5 模块 | `docs-roles-audit.json` | CI |

#### Gate Suite B — 本机实机资格验证门禁（按本机环境与许可执行）

| ID | 验收项 | 执行命令 | 输入/夹具 | 预期值 / 容差 | 证据产出 | 负责门禁 |
|---|---|---|---|---|---|---|
| B01 | 许可功能探针（**不设 `HashMismatch` 阻断**） | `omp-fluent doctor --check-license` | 本机 FlexNet / ANSYS 环境 | 真实签出返回 `PROBE_PASS`（如有 `HashMismatch` 仅如实落盘不阻断、不伪报完整性通过） | `.evidence/receipts/license-probe.json` | 本机操作者 |
| B02 | SP0 15 步实机资格验证 | `omp-fluent profile verify --live` | `v242-sp0/profile-lock.json` + 小型基准 case | 15 步回执齐全且无 `NaN`/`Inf`；源 SHA-256 零变动；自有会话干净退出 | `v242-sp0/receipts/*.json` | 本机操作者 |
| B03 | 解析解真求解与 3 网格 GCI（Tier B） | `python demo/run_demo.py --case laminar-channel-exact` | 2D 平行板层流 | 速度剖面/压降与 Poiseuille 解析解偏差达申报容差；3 网格 GCI 按 `1 ≤ p ≤ 2` 判定（越界降级敏感性） | `demo/.runs/laminar-channel-exact/` | 本机操作者 |
| B04 | 端到端内部流闭环 + `cleanup-run` | Tier B `mixing-elbow-species` + `omp-fluent cleanup-run <dir> --dry-run/--apply` | 只读 STEP + `--spec project.json` | 完整生成 `state.db`、只读投影 `run.json`/`manifest.json`、`solve/final/`（含 `reload-receipt.json`）、单/组图与报告；清理后 `solve/final/` 与全部证据哈希完好 | `cleanup-receipt.json` + `.evidence/reviews/` | 本机操作者 + 具名人工签核 |
| B05 | 可选外部适配器联调（按本机已装） | `figures-suite --backend paraview`（`--force-offscreen-rendering` + `--batch`）/ Gmsh / FreeCAD `promote-geometry` | 本机已装 `pvpython` / `OMP_GMSH_PYTHON` / FreeCAD GUI & `freecadcmd` | 已装适配器实测通过并校验 `inputs/` 不可变；未装适配器诚实报 `unavailable`（不阻塞 Suite A/B01–B04） | `optional-adapters-receipt.json` | 本机操作者 |
| B06 | 签核诚实性终检 | `omp-fluent validate-run <run-dir>` | 全部已闭合门禁 | 机械校验最高输出 `EVIDENCE-COMPLETE`；`Physical PASS` 绑定具名人工签核与当前 `state.db` 摘要 | `validation-receipt.json` | 具名人工 |

---

## 18. v1.1 与 Post-v1 演进路线（不阻塞 v1.0 核心交付）

### v1.1（紧随 v1.0 稳定后的高价值增强）
1. **完整 Run DAG 差值场拼图**：基于 v1.0 已预留的 `parent_run` 指针，自动生成跨分支 `ΔV/ΔT` 差值场对比图与多分支 GCI 编排。
2. **600-DPI 数值热点自动局部放大 inset**：读取极值/最差网格/回流反号点自动切特写辅助视觉审计。
3. **配对消融评测（`benchmarks/paired/`）**：在通用算例上量化对比层级守卫/记忆/补丁的 Token 与恢复率。
4. **Tier B 扩展 Demo**：补齐 `rotating-mrf` 与 `recovery-drill`。

### Post-v1（长期生态方向）
1. **只读本地 Web Dashboard**：聚合几何、网格、实时残差、守恒、图件、事务证据与审批状态（首版只读，审批须绑定摘要）。
2. **多求解器抽象 `SolverAdapter`**：在 Fluent 24.2 SP0 全链路闭环稳定后，再按需评估 OpenFOAM / CFX 接入。
3. **代理模型多目标优化闭环**：结合 `parametric` + 代理模型 + 高分辨率候选复核的自动寻优工作流。
4. **公开演示素材增强**：首页 30 秒 GIF、异常恢复闭环演示视频及实验-CFD 误差对比包。
