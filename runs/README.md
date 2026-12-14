# `runs/` 目录使用与防堆积规范

工作区根目录 `runs/` **不存放任何算例运行产物**，仅承接**固定覆写的最新工作区体检回执**与**用完即清的临时演练缓冲区 `runs/_scratch/`**。

## 1. 目录分流规则

1. **所有算例运行统一进入项目目录**：
   - 网格、求解、后处理、多模型审查（`reviews/`）与许可恢复探针，必须写入 `projects/<project-slug>/runs/<case>-<task>-<MMDD-HHmm>/`。
   - **严禁**在根 `runs/` 下新建算例目录或散落一次性 JSON/Markdown/文本报告。
2. **根目录 `runs/` 仅允许存在以下内容**：
   - 固定覆写的最新工作区校验回执：`workspace-verification.json`、`profile-verification.json` 及本 `README.md`。
   - 临时冒烟缓冲区：`runs/_scratch/<name>/`（已加入 `.gitignore`，验收后立即清空，不得被任何报告、文档或测试作为持久证据引用）。
   - 若未来确有受 `tests/` 或 `scripts/` 强引用的冻结回归夹具目录，须由 `scripts/audit_runs.py` 扫描确认为 `protected_referenced`，无引用目录一律视为违规堆积。

## 2. 运行生命周期

| 类别 | 路径范围 | 保留策略 |
| --- | --- | --- |
| `ephemeral`（临时） | `runs/_scratch/*`、项目内 `smoke-*` / `drill-*` / `verify-*` / `workspace-check-*` / `tmp-*` | 单次联调或冒烟用，验收后清理，最长不超过 **3 天** |
| `active`（在研） | `projects/<slug>/runs/<case>-<task>-<MMDD-HHmm>/` | 在研期间保留清单、日志、派生数据与必要检查点 |
| `frozen`（冻结） | 受 `reports/`、`tests/`、`scripts/` 引用的运行 | 长期保留 `run.json`、`gates.json`、`outputs.json`、`events.jsonl`、`reviews/`、`derived/` 与终版图源；冗余中间 `.h5` 裁剪后写入 `PRUNED.json` |

## 3. 巡检与清理命令

```powershell
# 巡检 runs/ 与各项目运行目录卫生（严格模式返回非零退出码阻断堆积）
.venv\Scripts\python.exe scripts\audit_runs.py --strict

# 巡检工作区顶层目录白名单（防止根目录再次混入散落文件或未登记目录）
.venv\Scripts\python.exe scripts\audit_runs.py layout --strict

# 预览并清理 runs/_scratch/ 临时缓冲区
.venv\Scripts\python.exe scripts\audit_runs.py clean-scratch
.venv\Scripts\python.exe scripts\audit_runs.py clean-scratch --apply
```
