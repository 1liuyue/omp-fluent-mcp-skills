# 安装与迁移指南（`omp-fluent-mcp` + 可选 `skills/`）

本指南面向在新 Windows 电脑上部署 **Ansys Fluent 2024 R2 (`v242`)** MCP 服务的用户。MCP 服务与 skill 完全分离：你可以只装 MCP 使用，也可以按需挂载官方 `skills/` 或编写自己的 skill。

---

## 一、前置条件

- **操作系统**：Windows 10 / 11（64 位）
- **Ansys 版本**：**Ansys 2024 R2（`v242`）**（仅支持 `v242`；如无本机许可，离线读取与离线渲染工具仍可正常使用）
- **Python**：3.12（建议 3.12.x，使用独立虚拟环境，勿改全局 Python 或 Ansys 内置 Python）

---

## 二、三步完成安装

### 第 1 步：创建虚拟环境并安装 MCP 包

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip

# 方式 A：安装分发的 wheel（含离线出图与出版拼图推荐加 [figures]）
.\.venv\Scripts\python.exe -m pip install "omp_fluent_mcp-0.2.0-py3-none-any.whl[figures]"

# 方式 B：从本仓库源码安装
.\.venv\Scripts\python.exe -m pip install -e ".\packages\omp-fluent-mcp[figures]"
```

> 仅需基础求解器/离线读取而不需要 PyVista/Matplotlib 出图时，可省略 `[figures]`。

### 第 2 步：初始化本机配置（自动探测 v242）

```powershell
.\.venv\Scripts\omp-fluent.exe setup
```

- 自动探测 `AWP_ROOT242`、Windows 注册表及各盘 `Program Files\ANSYS Inc\v242`，并在当前用户目录写入本机专属的 `%APPDATA%\omp-fluent\config.toml`（不入版本库、不含任何密码或口令）。
- 默认配置为 **`policy = "standard"`**（强制执行 4 条安全底线 + 写前检查点/读回/失败回滚）与 **`tool_profile = "core"`**（约 27 个核心工具，低上下文开销）。
- 若需自定义工作区目录或显式指定 Ansys 路径：
  ```powershell
  .\.venv\Scripts\omp-fluent.exe setup --ansys-root "C:\Program Files\ANSYS Inc\v242" --workspace "D:\cfd-runs"
  ```
- 若当前电脑仅做离线读取/出图（未装 Ansys），追加 `--allow-missing-ansys`。

### 第 3 步：体检并生成客户端 MCP 配置

```powershell
# 1. 环境体检
.\.venv\Scripts\omp-fluent.exe doctor

# 2. 生成绝对路径 MCP 配置（按客户端选择 antigravity / claude / vscode）
.\.venv\Scripts\omp-fluent.exe mcp-config --client antigravity
# 或直接写入文件：
.\.venv\Scripts\omp-fluent.exe mcp-config --client vscode --out .vscode\mcp.json
```

把输出的 JSON 填入对应 AI 客户端的 MCP 配置即可立即使用。

---

## 三、`omp-fluent doctor` 诊断结果说明

| 检查项 | 状态 | 含义与处理方法 |
| --- | --- | --- |
| `ansys_v242` | `FAIL` | 未找到 Ansys 2024 R2 (`v242`)。请确认安装目录以 `v242` 结尾，或设置 `AWP_ROOT242` 后重跑 `omp-fluent setup --ansys-root ...` |
| `license_env` | `DEGRADED` | 未设置 `ANSYSLMD_LICENSE_FILE`。离线工具（`inspect_saved_case`、`audit_mesh_h5`、`render_case_figure`）仍可正常使用；实时求解需配置许可变量 |
| `runtime_profile` | `DEGRADED` | 未配置 `v242` runtime profile 清单。只读与离线可用；若需在 v242 SP0 上执行实时写操作，请生成本地 profile 并在 `config.toml` 中指向 `profile-manifest.json` |
| `workspace` | `DEGRADED` | 工作区目录不存在或不可写。运行 `omp-fluent setup --workspace <可写目录>` |
| `extra_figures` | `OPTIONAL_MISSING` | 未安装 `matplotlib` / `pyvista` / `vtk`。需要离线出图时执行 `pip install "omp-fluent-mcp[figures]"` |
| `optional_dpf` / `workbench` / `pvpython` | `OPTIONAL_MISSING` | 可选外设解释器未配置，不影响主 Fluent MCP 使用 |

---

## 四、日常轻量档用法与历史记录审计

默认 `standard` 档不要求授权与门禁签认，但记录保持真实：

- **新建/选择运行目录**：可以先用 CLI 初始化，或直接把一个已存在的目录作为 `run_dir` 传给 `apply_cfd_transaction`（首次写入会自动创建 `.evidence/run.json` 并记录 `policy_mode=standard`）。
  ```powershell
  .\.venv\Scripts\omp-fluent.exe init-run --run-dir "D:\cfd-runs\my-case" --mode setup --decision "daily setup change" --policy-mode standard
  ```
- **事务回执**：每次写入仍经过检查点 → 写入 → 读回 → 失败回滚，回执中记录 `policy_mode=standard`；不会被标成 `PASS` 或正式门禁结论。
- **历史/绕过流程的旧 run**：只读审计并生成不覆盖原记录的事实副档：
  ```powershell
  .\.venv\Scripts\omp-fluent.exe audit-legacy-run "D:\cfd-runs\old-run" --write
  ```
  副档写入 `legacy_audit.json`，列出已声明状态、门禁 verdict、磁盘实际产物与不一致项，`verification` 固定为 `unverified-observed-only`。

## 五、切换严格治理档位（正式交付 / 论文终版）

日常使用默认 `standard` + `core`。若需要完整的授权（`Permission Grant`）、冻结步骤、全门禁校验与具名签认（`Physical PASS`）：

```powershell
.\.venv\Scripts\omp-fluent.exe mcp-config --client antigravity --policy strict --tool-profile full
```

也可随时通过 CLI 校验任意运行目录：

```powershell
.\.venv\Scripts\omp-fluent.exe validate-run <run_dir> --check-inputs
```

---

## 五、挂载 Skill 或编写自己的 Skill（完全可选）

MCP 本身自带使用说明（`instructions`）和契约资源（`omp://policy`、`omp://docs/*`），**不装任何 skill 也能独立安全使用**。

- **使用官方参考 skill**：将本仓库的 `skills/` 目录复制到你的机器，并在客户端配置中挂载：
  - Antigravity：在项目 `.agents/skills.json` 中写入 `{"entries": [{"path": "skills"}]}`
  - Claude Code / OMP：将 `skills/` 下需要的子目录放入 `.claude/skills/` 或 `~/.claude/skills/`
- **编写自己的 skill**：阅读 [skills/AUTHORING.md](skills/AUTHORING.md)，复制 [skills/templates/my-fluent-workflow/SKILL.md](skills/templates/my-fluent-workflow/SKILL.md) 或参考完全独立的示例 [skills/examples/quick-check/SKILL.md](skills/examples/quick-check/SKILL.md)。

---

## 六、打包分发（维护者）

```powershell
uv build --wheel packages/omp-fluent-mcp
```

产物位于 `packages/omp-fluent-mcp/dist/omp_fluent_mcp-0.2.0-py3-none-any.whl`，连同 `skills/` 目录与本 `INSTALL.md` 一并分发即可。分发包不包含任何本机 `config.toml`、`server-info` 口令或个人算例。
