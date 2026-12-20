# OMP Fluent 公共记忆库（Canonical Source: `omp-public/*`）

- 全部采用 **Markdown + YAML Frontmatter（`.md`）**，随 GitHub 推送并在构建 Wheel 时打包入 `_bundled_memory/`（显式排除 `candidates/*.md`）。
- **不提交 `index.json`**：L0 紧凑索引在运行时基于 Frontmatter 动态生成，杜绝 Git 合并冲突。
- **叠加层覆盖**：用户本地 `~/.omp/memory/`（`user/*`）与项目私有 `projects/<slug>/memory/`（`project/<slug>/*`）通过显式 `overrides` + `base_version` + `rationale` 定制公共卡片。
- **脱敏红线**：禁止任何 Windows/UNC 绝对路径、真实项目名、运行时间戳、许可端点、口令或 `server-info`。
