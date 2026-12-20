# P0 基线记录（洁净建仓与契约冻结）

- **建仓日期**：2026-12-20
- **目标仓库**：`E:\case\omp-rebuild`（分支：`main`）
- **蓝图版本**：[rebuild-v3-optimal-plan.md](rebuild-v3-optimal-plan.md)（v4.2 最终定稿）
- **参考源仓库（全程只读）**：`E:\case\omp` @ `2165cc6`（`fix(mesh-audit): count homogeneous empty ctype groups via attributes`）
- **迁移策略**：不复制源仓库脏工作树脚本，不迁移历史 run；仅采用洁净架构壳，后续 P1 按需精选移植并修复纯数值/审计核。

## P0 已冻结产物

- 根配置：`pyproject.toml`（官方 `mcp` SDK + `Pydantic v2` + Hatchling 根 `src/` 布局 + `memory/` `force-include` 排除 `candidates/*.md`）、`.gitignore`、`.gitattributes`、`LICENSE`、`CITATION.cff`。
- 客户端与代理模板：`.mcp.example.json`、`.vscode/mcp.example.json`、`.agents/skills.json`、`.omp/config.example.yml`。
- 宪章与架构文档：`AGENTS.md`、`GLOSSARY.md`、`README.md`、`README.zh-CN.md`、`docs/architecture/{threat-model,tool-surface-contract,storage-and-saga,guardrails}.md`。
- 标准目录骨架：`src/{omp_platform,pyfluent_mcp_compat,omp_fluent_mcp}/`、`tests/`、`skills/`、`memory/`（全量子目录）、`demo/`、`projects/_template/`（拆分 `inputs/` 与 `work/geometry/`）、`benchmarks/prompts/`、`.omp/`、`scripts/`。
- 静态守卫与 CI：`scripts/check_all.py`、`scripts/check_architecture.py`、`scripts/check_markdown_links.py`、`.github/workflows/guardrails.yml`、`.githooks/pre-commit`。
