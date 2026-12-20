# 架构守卫矩阵（v4.2）

以下不变量由 `scripts/check_all.py --group static` 与 CI 强制执行：

| 守卫类别 | 规则 | 执行脚本 |
|---|---|---|
| **G1 裁决词表单一来源** | `src/` 运行时代码禁止硬编码裁决字面量，必须从 `omp_platform.verdicts` 导入枚举（M0 起生效） | `scripts/check_architecture.py` |
| **G2 零 `sys.path` 侵入** | `src/omp_platform`、`src/pyfluent_mcp_compat`、`src/omp_fluent_mcp` 禁止任何 `sys.path.insert` / `sys.path.append` | `scripts/check_architecture.py` |
| **G3 核心普适性** | `src/`、`scripts/`、`skills/`、`memory/` 禁止硬编码真实项目路径（`projects/<non-template>`）、Windows 绝对盘符路径、许可端点（`port@host`）或 `server-info` | `scripts/check_architecture.py` |
| **G4 Markdown 相对链接** | 仓库 Markdown 相对链接不得存在死链 | `scripts/check_markdown_links.py` |
| **G5 字节编译** | `src/`、`scripts/`、`tests/` 通过 `python -m compileall` | `scripts/check_all.py` |
| **G6 工具清单与 Memory/Skill 守卫** | 自 P3/P4/P5 起依次接入 `check_memory.py`、`check_tool_surface.py`、`check_skills.py` | `scripts/check_all.py` |
