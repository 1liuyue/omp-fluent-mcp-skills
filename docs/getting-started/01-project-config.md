# 第一步：项目的配置（Python `.venv`、本机 `config.toml` 与离线冒烟）

> 返回 [安装总导航](README.md) · 下一步：[第二步：Agent 的安装与使用（OMP）](02-omp-agent.md)

---

## 步骤 1.1：检查本机环境并创建独立虚拟环境

### 1. 目的
确认本机 Windows、Git、Python 3.12 与可选 Ansys Fluent 24.2 安装状态，并在项目内创建独立 `.venv`（绝不污染全局 Python）。

### 2. 给 AI 的 Prompt
```text
请帮我在当前目录配置 OMP Fluent 项目（不要修改全局 Python，不要改动 Ansys 安装）：
1. 检查本机 Git、Python 3.12（`py -3.12 --version`）和环境变量 `AWP_ROOT242`。
2. 在项目根目录创建独立虚拟环境 `.venv` 并升级 pip。
3. 使用 `.\.venv\Scripts\python.exe -m pip install -e ".[figures]"`（若本机已装 Fluent 24.2 则改为 `".[all]"`）安装核心包。
4. 运行 `.\.venv\Scripts\python.exe -m pip check` 核对依赖无冲突。
最后告诉我 `.venv` Python 绝对路径、已安装的可选能力以及任何缺失项。
```

### 3. 预期现象与回执
- `.venv\Scripts\python.exe` 创建成功，`pip check` 输出 `No broken requirements found`。
- 未装 Fluent 的电脑只装 `.[figures]` 或 `.` 同样可以零报错完成。

### 4. 常见排障
- 提示找不到 `py -3.12`：请先从 python.org 安装 Python 3.12（勾选 Add to PATH）。
- 仅做离线体验时遇到 `ansys-fluent-core` 下载慢：改用 `pip install -e .` 即可，Fluent 依赖完全可选。

### 5. 进入下一步前提
`.venv\Scripts\python.exe -m omp_fluent_mcp.cli doctor --json` 可以正常输出 JSON。

---

## 步骤 1.2：写入本机 `config.toml` 并执行 `doctor` 体检

### 1. 目的
以合并安全方式记录本机可选外部软件路径（Ansys、ParaView `pvpython`、FreeCAD 等），绝不把本机绝对路径或敏感许可端点写进 Git 仓库。

### 2. 给 AI 的 Prompt
```text
请先帮我探测本机是否存在 Ansys v242、`pvpython`（ParaView）与 `freecadcmd`（FreeCAD），
然后使用 `.\.venv\Scripts\python.exe -m omp_fluent_mcp.cli config --dry-run ...` 预览将要写入本机 `config.toml` 的变更；
确认无误后再去掉 `--dry-run` 写入，最后执行 `.\.venv\Scripts\python.exe -m omp_fluent_mcp.cli doctor --json`。
不要把许可证文件真实内容或口令写入任何仓库文件。
```

### 3. 预期现象与回执
- `config` 输出脱敏 diff（`license_file` 显示 `<REDACTED_LICENSE>`）。
- `doctor --json` 返回 `overall: "OK"`（已装 Fluent）或 `"DEGRADED"`（纯离线可用，绝不报 `FAIL`）。

### 4. 常见排障
- `pvpython` 显示 `unavailable`：如需使用 ParaView 后端，请把 ParaView 安装目录下的 `bin\pvpython.exe` 路径通过 `--pvpython` 写入 `config.toml`。

### 5. 进入下一步前提
`doctor --json` 成功返回且关键离线依赖均为 `available`/`OK`。

---

## 步骤 1.3：生成 `v242-sp0` 本机 Profile 并跑通 6 个 Tier A 离线演示

### 1. 目的
生成本机 `profile-lock.json`（不复用示例模板），并零许可一键跑通 6 个 Tier A 离线演示与全套静态自检。

### 2. 给 AI 的 Prompt
```text
请帮我完成两项验收：
1. 运行 `.\.venv\Scripts\python.exe -m omp_fluent_mcp.cli profile generate` 生成本机 `profile-lock.json`，再运行 `profile verify` 核对结果。
2. 运行 `.\.venv\Scripts\python.exe demo\run_tier_a.py` 与 `.\.venv\Scripts\python.exe scripts\check_all.py --group all`。
请把 Tier A 6 个案例的结果摘要与 `check_all.py` 的 PASS 状态汇总给我。
```

### 3. 预期现象与回执
- `profile verify` 返回 `EVIDENCE-COMPLETE`（`official_support` 诚实标为 `unsupported-below-sp05`）。
- `demo/run_tier_a.py` 输出 `case_count: 6`，产物仅落在 `demo/.runs/tier-a/`；`check_all.py` 全项 `PASS`。

### 4. 常见排障
- 若本机许可证服务离线导致后续实算失败，请直接使用 `ansys-license-recovery` Skill（仅以 `PROBE_PASS` 为准，无 `HashMismatch` 阻断）。

### 5. 进入下一步前提
`check_all.py --group all` 与 `demo/run_tier_a.py` 均为 `PASS` → 进入 [第二步：Agent 的安装与使用（OMP）](02-omp-agent.md)。
