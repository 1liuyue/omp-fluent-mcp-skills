# Fluent 通用仿真能力复审

基线为 `08ab35a71464f3be93623a281bc0eeed9626c4cd` 加审查期间的工作区修改。[复审回执](fluent-generality-receipt-08ab35a.json)记录冻结的文件、测试、能力查询与逐 Run 复核结果。本次只做仓库审查、离线验证和干跑，未启动 Fluent、未发放 Grant、未签发 `Physical PASS`，未使用私有算例。

## 判断

**当前适合工程师监督下、限定模型与输入的可复用仿真。对未知几何、陌生物理组合和自动验收，现有证据还不足以支持无人值守交付。** 最值得投入的是让模型声明、提交前检查、实际写入、冷重载、验收五个环节一致。只增加模型名称会让误判更难发现。

按公开 9 案的代表路线计，8 案通量检查达到 `EVIDENCE-COMPLETE`，3 案的求解证据整体达到该等级，5 案 `UNKNOWN`，1 案 `FAIL`。从 3 案到 9 案的差额中，5 案缺少合格的监控式收敛证据，1 案出现实际守恒超差。补跑监控能检验前五案能否达标，不能预先认定会通过。这个分母只回答公开流程的可复核程度，不能估算整个 Fluent 的覆盖率、陌生工况成功率或物理正确率。

### 样本口径

采用 [demo 目录](../../demo/README.md) 和各案 `live_comparison.json` 指向的物理路线。01 和 03 用输入哈希前缀、迭代数及设计点区分 Run。02、04、05、06 优先选用实际 CAD 或官方源文件链，排除旧的简化网格。07 选有终解验证的 v2 目录。08 选 PBNS 路线并单列另一套求解器。09 选原始试验并单列敏感性试验。对同一案例不按成功与否挑选替代 Run。

| 案例及代表 Run | 通量 | 整案求解证据 | 限制 |
| --- | --- | --- | --- |
| 01 弯管 `pyfluent-807235a060a9` | 齐 | 齐 | 120 次迭代，有监控 |
| 02 翅片管 CHT `cht-official-l3-01` | 齐 | 未知 | `iteration_limit` |
| 03 静态混合器 `pyfluent-ebb4450ef2e9`、`pyfluent-a44fd1ba10a3` | 两点齐 | 两点齐 | 独立运行分别 150、190 次。另两条 Study 子 Run 均达迭代上限，批量闭环尚未证明 |
| 04 轴对称燃烧 `p3-gascomb-02` | 齐 | 齐 | 仅覆盖已演示的混合物、模型和设置 |
| 05 多孔介质 `cat-official-l3-02` | 齐 | 未知 | `iteration_limit` |
| 06 容错网格 `p3-ftm-l2-02` | 齐 | 未知 | `iteration_limit`，后续续算记录也缺合格监控 |
| 07 外流 `ahmed-l3-solve-sp0` | 齐 | 未知 | v2 目录的 Run 达迭代上限，另一同名 Run 无合格终解 |
| 08 跨声速 `pbns-sst-sp0` | 齐 | 未知 | 记录为 `converged`，缺监控式证据。二维翼型代替原三维 CAD，不能算三维验证 |
| 09 喷管 `w3-solve-04` | 失败 | 失败 | 100 步内迭代收敛，28 步能量超限。末步 16.055 W 超过 10 W。敏感性试验仍失败 |

“齐”对应机械判定 `EVIDENCE-COMPLETE`。整案按 [evidence_check](../../src/omp_platform/post/solve_evidence.py) 判断，覆盖终解、通量、收敛和适用的图件检查。这里没有为历史 Run 追加授权或补齐环境、交付、实测对照等独立证据。若把 03 的 Study 子 Run 作为验收对象，整案齐全数为 **2/9**。另行检查 08 的 `dbns-sa-fmg-sp0-v4`，通量和整案均为 `FAIL`，不能用 PBNS 的结果替代。

在五个演示归档目录中按“存在 Run 台账和终解 Data”筛出 26 个 Run。全部冻结快照有锚且校验成功。通量齐全 21、未知 2、失败 3。整案齐全 9、未知 14、失败 3，其中 12 个为 `no_monitored_convergence`，2 个没有通过验证的最新终解。样本含重试、旧网格、设计点、探针和复测，且排除未生成终解的任务，所以 9/26 不能当作成功率。[圆柱 Re=100 复测](../../tests/fixtures/cylinder_re100/README.md) 的求解证据齐全，首次盲测曾改过代码，不能记为首次免改码通过。

## 应优先处理的缺陷

### P0　瞬态同时配置两个能量上限会漏判

[solve_evidence.py](../../src/omp_platform/post/solve_evidence.py) 第 294–345 行仅在没有相对限值时检查绝对限值。对照 [spec_compiler.py](../../src/omp_platform/tx/spec_compiler.py) 第 213–230 行，稳态逐项检查。

用 09 的同一末步通量和储能率调用 `transient_conservation_audit`。原规格只设 10 W，误差 16.055326 W，判定 `FAIL`。在内存副本中保留 10 W 并新增 1% 相对限值和 5,000 W 参考量，误差 0.3211%，只输出相对判据，通量判为 `EVIDENCE-COMPLETE`。该对照只验证函数行为，原 Run 及原裁决不变。

两个限值应独立产生证据，任一失败都应失败。增加仅绝对、仅相对、同时配置且各自单独超限、零参考量和储能缺失的回归。更新后的整案检查已在第 577–585 行重放日志并对一阶隐式、每批一步的记录按步复核，原喷管 72 步合格、28 步失败，敏感性试验 10 步合格、15 步失败。逐步检查仍调用同一阈值函数。二阶隐式和多步采样不走该逐步分支，需要明确按末步、统计窗或全程验收，以及无法恢复步内库存时的证据边界。

### P0　单位与缩放可自相矛盾且通过正式预览

[plan_compiler.py](../../src/omp_platform/tx/plan_compiler.py) 第 128–135、233–234 行只要求非米输入有缩放值。[shared_setup.py](../../src/pyfluent_mcp_compat/backends/shared_setup.py) 第 17–23、37–40 行直接执行正的有限倍率，返回的倍率来自传参。用 01 的离线注册网格调用 `check_project → init_project_run → cfd_transaction(dry_run=True)`，米制无缩放、米制再乘 0.001、毫米乘 1000 均为 `preview`，`physical_sha256` 前缀相同。后两项可能使几何尺度严重偏离意图。未对实际求解器写入。物理摘要相同不代表事务预览相同，两者作用应分开。

将输入单位到 SI 的换算限定为唯一规则，显式几何缩放应单独记录目的、确认及预期包围盒。导入后回读尺寸，区分 CAD、已缩放的 Case、Mesh 和续算。现有 [网格单位工具](../../src/omp_platform/meshing/methods.py) 不会自动保护这条编译路径。

### P1　测量可以被接受后静默丢失，或延迟到求解端才失败

[MeasurementSpec](../../src/omp_platform/tx/measurements.py) 允许通用体积和多类表面量。[适配器](../../src/pyfluent_mcp_compat/backends/measurements.py) 第 144–180、205–218、258–263 行只分派力与部分表面报告。[终解读取](../../src/pyfluent_mcp_compat/backends/pyfluent_backend.py) 第 675–679 行仅在返回非空时保存测量。

01 中新增 `volume / temperature_k / volume_average` 指向流体区，正式干跑通过，冻结且编译出该请求。离线调用配置与读取分派均得到空字典。壁面 `surface / y_plus / area_average` 也通过预览，进入适配器被拒绝。v3 的独立区域指标和离线 y+ 读取另有实现，本结论限于通用 `measurements`。将支持的目标、量、归约、维度和模型组合交给同一张表校验。冷重载逐个核对输出名称、单位和有限性，缺项不得给出完整证据。

### P1　实机资格展示过粗，区域能力又可能漏报

按本机 `api_discover(path="capabilities")` 查询。受审快照的 47 行含 46 项标记已实现及 1 项规划中的 `boundary.outflow`。后续工作区增加 `thermal.viscous_heating`，重查变成 48 项，新增项在两个维度均为 `declared_offline`。下表为补查值，未逐项重新实算。

| 维度 | verified_live | declared_offline | unavailable | 已验证行去重后的资格键 | 对应 Run ID 数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2D | 26 | 21 | 1 | 14 | 5 |
| 3D | 19 | 28 | 1 | 8 | 4 |

[能力注册表](../../src/omp_platform/tx/capabilities.py) 让 12 项共享 `configure_flow`，其中包括层流、SST、realizable k-ε，三类模型可同时引用同一次设置回执。2D 还有两项共用 `regional_setup`。补查后共 36 个不同资格键，其中 13 个没有在 [Profile 普通操作](../../src/pyfluent_mcp_compat/profile.py) 或 [READBACKS](../../src/pyfluent_mcp_compat/operation_qualification.py) 中登记，包括规划项。[handlers_frame.py](../../src/pyfluent_mcp_compat/handlers_frame.py) 第 183–209 行的列表入口没有传入 `regional_states`。即便另有区域回归，周期、轴线、体积反应和多孔介质等也无法在这张表中按相应键直接得到证明。列表还将密度基求解器及 SA 标为可用于 v3，而 [RegionalPhysics](../../src/omp_platform/tx/regional_spec.py) 第 153–158 行均不接受。

改进时对照 schema、维度、模型及组合条件记录观测值。设置回读、守恒和求解整案分列展示。保留 DBNS 设置已回读、对应案例通量失败这两条事实。禁止拿一条通用设置回执为未出现的模型背书。

### P1　阶段和权限需求的计算口径分离

在 01 中保留全局稳态，追加 `time_mode=transient`、`monitor=null`、`inherit_solution=true` 的时间步阶段。编译、立项均通过，能力抽取包含瞬态和稳态切换，`check_project` 仍只列 `solve, deliver`。[manager.py](../../src/omp_platform/project/manager.py) 第 449–468 行主要看全局时间模式。[handlers_solve.py](../../src/pyfluent_mcp_compat/handlers_solve.py) 第 210–251 行按编译操作类型匹配资格，通用 `solve_stage` 无法区分稳态与瞬态。

应当按所有阶段的有效物理模式推导动作、能力和资格缺口，并在预览、排队、Worker 执行时比较一致性。这里复现的是提案缺项，未提交写操作，未验证越权执行。

### P1　发布复核入口与真实台账不同步

[verify_release_gates.py](../../scripts/verify_release_gates.py) 的 Suite B 默认只探测依赖和根目录，`READY_FOR_LICENSED_RUN` 没有验证许可签出。其 `--mode live` 分支调用 `--prepare all` 并检查准备数量，没有等待求解和验收。`--run-dir` 被解析但未转交复核逻辑。[verify_existing_runs](../../demo/pyfluent_cases.py) 第 510–602 行按固定目录寻找 `summary.json`。本机标准入口 6/6 均为 `UNKNOWN / missing_summary`，尽管可直接从 RunStore 验证部分结果。该函数还会过滤非数字通量，并为缺失的部分组分流量提供零默认值。

建议为每个目标路线绑定明确的项目相对路径、Run ID、输入和规格摘要，复用正式的冻结检查和 `evidence_check`。把准备、已执行、通量合格、证据齐全分别输出。对同名 Run、缺摘要、失败重试和替代几何建立回归，不自动挑选成功者。

### P2　实体重命名及冷安装迁移仍有缺口

- 01 中改变面名、调整排列，物理摘要输入不变。08 将两块翼面统一改为仍匹配选择器的其他名称，角色集合保持不变，物理摘要输入中的 `resolved_entity_groups`、`measurements` 随网格名称改变。[simulation_spec.py](../../src/omp_platform/tx/simulation_spec.py) 第 60–72 行排除了顶层绑定，嵌套绑定仍在。建议用角色和选择条件表达物理意图，实体与网格摘要另行保存。保留现有对真实绑定变化的完整性保护。
- 在同一带 Gmsh、PyFluent 的环境内，隔离掉未跟踪的本机 Profile 后，[test_regional_meshing.py](../../tests/test_regional_meshing.py) 第 166–188 行期望预览，实际为 `operation_not_verified / profile_lock_missing`。同一用例单独复现。保留生产拒绝逻辑，离线测试显式注入可验证的测试夹具，另测缺 Profile 时拒绝。CI 的可选依赖组合不同，不能由本机结果推定远端 CI 已失败。

## 通用性的边界

| 环节 | 目前可复用的部分 | 距离陌生工况自动交付的缺口 |
| --- | --- | --- |
| 立项、治理与交付 | 29 工具、冻结输入、Saga、回读、任务监督、带外审批和报告投影已有实现及回归 | 解决能力和权限推导分歧。保证从报告可定位到指定 Run 和实测参考 |
| 几何与网格 | 有 STEP 检查、二维几何、Gmsh、Fluent 工作流、外部网格及交接检查 | [MeshRecipe](../../src/omp_platform/tx/spec_fields.py) 仍需网格方法、质量配置和选择条件。复杂 CAD 经常需要人工定义分区、封堵、局部加密及接口，尚未证明任意 CAD 自动选型 |
| 单流体 v2 | 单材料、稳态内外流、指定 RANS、压力基或密度基、部分理想气体、轴对称、受限瞬态和反应 | [single_fluid.py](../../src/omp_platform/tx/single_fluid.py) 限制非反应混合物为等温。已有燃烧例不能外推到任意热组分输运或化学机理 |
| 区域 v3 | 稳态导热、CHT、多孔、热接触、周期边界，以及重力、Boussinesq、MRF、P1/DO 等配置路径 | 稳态压力基或导热，区域材料不支持组分。MRF 仅限 3D。配置支持与组合实机验证需分别列出。[UDF](../../src/omp_platform/tx/udf.py) 限于确定性模板 |
| 可压缩和瞬态 | 有远场、Sutherland、双时间步、谐波边界、时序、统计窗与频谱 | 独立核实能量收支、采样频率、初始储量、重启一致性与时间步敏感性。圆柱质量闭合不证明喷管能量闭合 |
| 批量与优化 | 有 Study、显式设计点、采样、网格研究、预算及恢复路径 | [Study v1](../../src/omp_platform/studies/study.py) 的变量和目标有枚举范围。需验证批量结果与逐点运行的判据等价，保留失败点并完成独立复算 |
| 后处理与外部接入 | CFF 配对、分片读场、通量复核、图件、外部结果接入可以复用 | 区分原生可求解、只可读取及外部接入。没有发现 VOF、Eulerian 多相、DPM、动网格或滑网、LES/DES、相变等端到端声明式求解链 |

以上对照仓库公开规格和当前执行器。范围为当前 SP0 适配，不评价 Fluent 产品自身的功能上限，也不把所有可选模型视作同等重要。

## 迁移测试与后续验收

按 [通用自动仿真方案 U1–U7](general-cfd-automation-plan.md) 评估。该方案是目标参照，表中“部分”说明已验证部分行为，未完成整项实机盲测。

| 项目 | 复审观察 | 下一项可验收的测试 |
| --- | --- | --- |
| U1 重命名、重排 | 普通面通过，带组测量的摘要不稳定 | 同时改变 Zone ID、名称、排列及路径，比较角色、物理意图、绑定变化和输出 |
| U2 单位 | 0.1016 m 与 101.6 mm、2300 Pa 与 2.3 kPa 一致，未知单位受阻。矛盾缩放未拦截 | 同一几何不同单位完成导入、重载和面积/体积核对，重复缩放在预览前阻断 |
| U3 多端口与歧义 | 增加第三入口能编译，重复 Zone 被拒绝 | 未标注面、相似候选、分裂端口、逆流和同角色多面需验证没有漏计和重复计量 |
| U4 坐标变换 | 有方向和维数检查，未证明完整刚体变换不变性 | 几何、参考系、重力、方向及测面同步变换，对照标量和变换后的力向量 |
| U5 切换物理 | 基础组合可用，双限值、测量、阶段操作仍有缺口 | 切换方程后逐项比较配置、回读、必需场及守恒判据，故意缺字段必须受阻 |
| U6 输入与续算 | 已有网格、Case、匹配校验、续算和离线读取 | 新增错配、缺分片、错误维度、重启后载荷更新、重启前后全程守恒的联合盲测 |
| U7 洁净安装 | 不依赖私有数据可完成多数离线门禁，但有 Profile 依赖 | 只装 wheel 的新环境分别测试无可选依赖、有 Gmsh/PyFluent 无 Profile、有匹配回执 |

**建议按以下顺序投入。**

1. 先修数值误判和预览误放。将双能量阈值、矛盾缩放、未支持测量、阶段资格四类反例加入发布门禁。要求缺证时不报成功，预览支持的输出在回读中逐一出现。
2. 再打通实机复核。固化代表 Run 索引，按新监控规则取得 02、05、06、07、08 的全新证据。单列 03 的 Study、08 的原几何与 DBNS，追查 09 的能量定义、时序和储能。工程放行另需独立物理基准与人工签核。
3. 最后检验迁移。建议先冻结代码，用独立保管的 3 类输入各做 4 个变体，覆盖稳态热混合、多区域传热、外流或瞬态。每类安排 3 个可解样本和 1 个故意不完整样本，分别统计首次免改码成功、正确拒绝、错放、人工干预次数与计算预算。12 个样本用于暴露缺口，不用于估算全行业成功率。按目标业务再选择下一模型族。

## 验证范围和复现方式

本次覆盖仓库公开代码、测试、技能、记忆规则、发布工具、基准和演示归档。受审快照有 157 个 `src` Python 文件、66 个测试模块。全量执行离线发布门禁，人工重点追踪影响求解、守恒、迁移和验收的调用路径，未逐行证明所有分支。审查期间工作树在变化，完整门禁以回执中列出的 13 个文件版本和基线为准。随后另行检查 5 个新增或更新文件，涉及端口输运诊断、黏性加热资格和测试。对补查版本执行了 6 个相关模块的 42 项测试，全部通过。两轮测试有重叠，不能累加。端口通量重建仅作诊断，没有计入守恒达标。

- 将受版本控制的文件按工作区内容复制到隔离目录，`projects/` 仅带入 `_template`。使用 Python 3.12.10 和独立配置。默认 Windows 临时目录过长，出现文件创建失败，改用工作区短临时目录，未放宽物理或资源限制。
- 无本机 Profile 的早期快照执行 Suite A，454 项中 2 项跳过，区域网格预览断言失败。加入本机已有的三份 Profile 文件后，后续 454 和 456 项快照分别通过。最终受审快照四路并行运行时，网格测试触发 `insufficient_available_memory`。同一快照保持资源门槛不变，降为两路并行后 Suite A 五项全部通过，456 项测试中 2 项跳过、454 项通过。
- Suite A 的五个门禁为差异检查、静态与单元、离线演示、实机用例准备预检、M0 纵向冒烟。01–06 使用生成网格或替身走离线流程，07–09 只编译计划。Suite B 只运行 `--mode probe` 以及演示驱动的 `--verify-existing`。本次没有独立执行功能签出探针，许可状态为 `UNKNOWN`。
- 逐条读取回执列出的演示 Run。先调用 `RunStore.verify_spec_snapshot_integrity()` 确认锚定，再调用 `evidence_check(store, snapshot["spec"])` 和 `verified_solution`。只使用已有演示证据，不重跑求解。主结论依赖本机可用的历史归档，单独克隆公开仓库无法从摘要恢复全部原始场数据。

在拥有相同依赖和归档的隔离副本中，可用下列命令复核发布门禁与标准入口。已有 Run 缺少旧式摘要时，最后一条命令预期返回非零。

```powershell
python scripts/verify_release_gates.py --suite A --workers 2
python scripts/verify_release_gates.py --suite B --mode probe
python demo/run_pyfluent_demos.py --verify-existing
```
