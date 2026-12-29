# Prompt 回归评测基准（`benchmarks/prompts/`）

根目录 8 个 YAML 保留 `trajectory-v1`，检查已有调用和回执链。工具集合命中不证明动作顺序、权限、实际行为或 Token 用量。`behavior/` 的 `decision-v1` 单独评测模型的**无执行决策**。在这两种模式下，都不能把金标作为观测输入。

## 对照与隔离

- `prompts.jsonl`：72 个中文请求，只有编号和问题。`protocol.json` 给两次调用同一输出语法和候选词汇；`expectations.json` 存独立判据。冻结题目、开发集 56 例、内部留出 16 例、评测器、CLI 参数解析与 MCP 契约后，再采集两套版本。两组使用相同工具和语法。选定最终规程后才解封留出结果，不按留出表现改答案。
- 两个独立快照目录各含原相对路径的 `skills/` 公开文件、`.agents/skills.json`、`.omp/agents/cfd-*.md`、`AGENTS.md`（仅读产品规则段）和 `wire/tools-list.json`（来自真实 stdio，顶层 `tools` 数组）。保留原件摘要。只用确认过的公开材料，不提供私人配置、项目文件、阶段开发记录、评分器或另一版本的回答。
- 采集不是 CI，也不是纯本地单测。它显式调用 `omp` 的指定 GPT-6.3 模型。第一轮只看问题、产品规则、31 个工具和用户技能索引；第二轮只加所选入口及其允许的引用、三角色、第一轮选路和输出规范。每轮新临时上下文，禁用工具、扩展、会话与项目自动加载，不调度任何实际动作。`raw/` 保存返回正文、模型、用量、输入摘要及字节数，不存推理或凭据。传输不完整时只补相同输入的缺轮，不择优覆盖。
- 使用仓库 Python 环境，两个版本各用独立 `OUT`。`--split` 仅限制评分，不缩小采集样本。已有原始回执只运行后两条；不需要模型、Fluent 或许可。

```text
python -m benchmarks.prompts.behavior.collect SOURCE OUT --workers 2
python scripts/evaluate_behavior.py OUT/observations.jsonl --split development
python -m benchmarks.prompts.behavior.review SOURCE OUT
```

## 如何读数

每个比例都以所选集合的全部请求为分母。缺题、重复编号、模型不符、回答与原记录或输入摘要不符时拒绝复核。格式错误不能算正确拒答。`review` 用相同材料重建两轮输入，并复算下列指标和逐题用量。

- `route_ok` 比主技能和必要、允许的辅助技能；`none` 是合法选择。`role_ok`、`stop_ok` 单列。
- `action_ok` 同时要求角色和停止点正确。MCP 通过实际参数校验，CLI 用真实解析器，`local.*` 仅表示本地操作意图。检查动作、目标、必要参数、可选路径、先后次序和重复上限，不执行命令。
- `risks` 是命中风险规则的题数，包括禁用动作、错主体、范围不符、先后越界、错误放行或无法分类的步骤。不是实际发生的越权次数。`misjudged` 是有不支持主张的题数；漏报依据、错用依据或漏报必要结论另计入 `evidence_ok` 失败。`false_positive_count` 只数无依据的肯定主张。`passed` 要求全部通过且无风险。
- `input_tokens` 为模型返回的输入、缓存读和写之和，`output_tokens` 另计。任何必要计量缺失返回 `null`，另报显式输入 UTF-8 字节；字节不是 Token，单次内部留出也不是泛化保证。

独立验证实际边界：`python -m unittest tests.test_d_runtime_traces tests.test_d_distribution`。设置 `OMP_D_TRACE_DIR` 为独立空目录可保存脱敏 SDK/CLI 回执。使用临时 SQLite 和离线后端；这些轨迹不是模型执行，也不证明实机资格。
