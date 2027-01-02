# v5 集成命令

以下命令把 JSON 结果写到标准输出。运行成功返回 0，校验失败或证据不足返回非零值。命令参数里的路径相对当前目录解析。JSON 文件使用 UTF-8，字段不能重复，数值必须有限。

| 命令 | 输入和行为 |
| --- | --- |
| `omp-fluent discover <input_path>` | 离线读取 CAD 或 CFF，输出 TopologyManifest。坐标单位未知时保留原始包围盒。 |
| `omp-fluent compose <run_dir> --patch <patch.json> [--freeze]` | 在已初始化的 Run 上调用 `spec_compose`。对象递归合并，数组整体替换。允许保存未完成的草稿，查看 `missing_facts` 和 `precheck_errors`。冻结要求预检通过、输入登记完整、草稿与对应项目的 `project.json` 一致且 Run 尚未冻结。 |
| `omp-fluent udf-check <source_path> [--preprocess]` | 审查源码 AST。加参数时在隔离预处理后再审查一次。 |
| `omp-fluent promote-udf <project_dir> <source_path> --hook heat:DEFINE_SOURCE:gas` | 源码须在项目的 `work/udf/` 下。每个挂载点重复一次 `--hook`，可指定 `--platform windows` 或 `--platform linux`。晋级只证明构建和二进制审查通过。 |
| `omp-fluent micro-qualify <spec.json> --cache <cache.sqlite> [--live]` | 对 v4 规格匹配微模板。离线只查询与本机匹配的历史回执。实机入口支持 24.2 SP0 稳态 Tier 1 单流体三维块，分别绑定一个速度入口、压力出口和壁面。真机探针独立创建小网格和 Run，验证三步迭代及冷重载。 |
| `omp-fluent mesh <spec.json> [--out <dir>]` | 输入包含 `source` 和 `mesh_intent`。通用 Gmsh 后端使用全局 `sizing`，支持单个直边 STEP 域或显式 `geometry.loops`、`geometry.shells`。STEP 路径相对规格文件目录，校验摘要与单位。显式几何直接给出源单位坐标。输出目录中生成 `mesh.json`，含 SI 节点、单元、边界及接口。 |
| `omp-fluent study-dag plan <dag.json> [--store <db>]` | JSON 包含 `study_id`、`base_spec` 和 `nodes`。先按拓扑顺序编译补丁和评估 Warmstart。指定 `<project>/studies/<study_id>/.evidence/state.db` 后创建或核验共享输入及血缘。 |
| `omp-fluent study-dag evaluate <dag.json> [--store <db>]` | 读取同一台账，或用文件中的 `results` 数组按 `node_id`、`status` 汇总。缺少的节点仍计入分母。 |
| `omp-fluent post <h5_path> --ops <ops.json> [--online <reports.json>]` | 输入同名前缀的 `.cas.h5` 或 `.dat.h5` 中任一文件。操作文件可为观测名到 ObservationSpec 的映射，或包含 `spec`、`observations` 和可选 `series`。线上报告按观测名提供值。 |
| `omp-fluent render <vizspec.json> --check [--backend pyvista\|paraview]` | 只读核对来源、字段、单位、支持域、色标与指定后端的发现状态。成功为 `checked`，不创建输出目录。[分析任务](../../skills/journal-figure/references/analysis.md)另返回统计域、配对或重建诊断和产品清单，使用 Matplotlib，省略外部后端选项。 |
| `omp-fluent render <vizspec.json> --out <dir> [--backend pyvista\|paraview]` | 接收原有 `fields[run_id][observation_id][field_id]`、文件型 `sources`、完整 VizSpec 或宏。标量表面可选 PyVista 或 ParaView。单任务写新 `figure/`，批次按 `figure_id` 分目录。见[任务示例](../../skills/journal-figure/references/examples.md)。 |

## 实机复验

在工作树的 `src` 位于 `PYTHONPATH` 首位、Gmsh 和 Fluent 24.2 SP0 可用的环境运行 `python scripts/verify_v5_b4_live_e2e.py`。第一行给出临时报告路径。同目录的 `vizspec.json` 含可重渲染的中截面场值。截面由单元中心数据插值得到，差值按相同坐标与连接关系配对。两个设计点分别求解，Warmstart 仅做兼容性评估。机械核验上限为 `EVIDENCE-COMPLETE`。
