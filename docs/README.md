# 文档索引（`docs/`）

- `operations/`：MCP 与离线算子机器可读契约及出图规范：
  - `tool-dependency-graph.json`：`pyfluent-compat` MCP 工具、离线后处理算子及严禁替代边界图谱（与 `expected-tools.json` 联动校验）。
  - `caption-spec.md`：中英文双语学术图注生成与 9 项质检规则说明。
- `environments/`：Python 隔离环境（`.venv`、`.venv-dpf`、`.venv-workbench`）职责与快照脱敏规范（本机快照 JSON 由 `.gitignore` 忽略）。
- `acceptance/`：干净环境安装、无许可证离线模式与 v242 有许可证握手的验收记录。
- `tools/`：可选外部工具集成说明（如 `freecad-mcp.md`：FreeCAD MCP 启动/关闭/信任边界）。
- `pyfluent-mcp-introduction.md`：PyFluent / PyFluent-MCP 概念介绍与本平台工作总览（依据文档与源码判断）。
- `current-flow-sop.md`：当前系统流程 SOP（按三阶段六环节与回退矩阵组织），标注强制/校验/工具/文档四级约束。
- `fluent-yplus-control-guide.md`：Ansys Fluent 近壁 $y^+$ 选型标准、三步控制闭环、公式权威溯源复核及本项目审计入口。
- 演示资产与可复现脚本：`demo/README.md`、`demo/examples/stack_small_1to50.json`、`demo/scripts/`。

仿真操作硬边界与门禁细则见根目录 `AGENTS.md` 与 `skills/`；仓库内验证技能保留在 `.omp/skills/`。
