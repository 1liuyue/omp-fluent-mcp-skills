# 项目名称

## 目标与范围

填写物理问题、输出指标和明确不做的内容。

## 目录

- `inputs/`：原始几何、网格、case/data 和本算例使用的参考资料；只读。
- `scripts/`：仅本项目使用的自动化；从参数或 `project.json` 获取输入路径。
- `runs/<case>-<task>-<MMDD-HHmm>/`：每次重新求解创建新目录；重新审计或出图在同一目录递增 `results/vN/`，不覆盖旧版本。
- `reports/`：审查后的交付文档，通过项目内相对路径引用对应运行和图源。

## 开始前记录

- Ansys/Fluent 版本与补丁级别
- Python 环境和包版本
- 输入文件路径、大小、修改时间及必要时的 SHA-256
- 求解维度、精度、核数和停止条件
- 指标的区域、位置、单位、平均方式和参考值

## 输入清单

`project.json` 是输入证据的单一来源。每个输入记录必须包含：

- `path`、`size_bytes`、`modified_utc`、`sha256`
- `units` 与 `units_status`
- case/data 共用的 `pair_id`
- `read_only: true`

使用 `scripts/project_init.py` 创建项目，不手工复制半套目录。

## 运行保留与裁剪

- 收敛定版后保留终版解（或引用只读 `inputs/`），裁剪冗余中间迭代 `.cas.h5`/`.dat.h5` 并在对应运行目录写入 `PRUNED.json`。
- 临时联调或验收运行统一前缀（`smoke-*`、`drill-*`、`verify-*`、`workspace-check-*`、`tmp-*`），验收后清理，最长不超过 3 天。
- 任何历史证据删除需人工确认，并在根目录 `archive/cleanup-<YYYYMMDDTHHMMSSZ>-<tag>.json` 记录被删文件大小、修改时间与 SHA-256。
