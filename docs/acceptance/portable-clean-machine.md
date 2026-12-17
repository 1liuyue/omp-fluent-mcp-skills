# 干净环境与有/无许可证验收记录（`omp-fluent-mcp` 0.2.0）

- 日期：2026-12-17
- 构建产物：`omp_fluent_mcp-0.2.0-py3-none-any.whl`
- SHA-256：`36281a78ae4ea94673566dd7f01c552ad050b99b9174677318bc8b8cb377a2fe`

## 1. 无 Ansys / 无许可证离线场景（已验证）

使用全新虚拟环境，仅安装构建出的 wheel（`pip install --no-index --no-deps`，不依赖仓库源码或 Ansys 包）：

```powershell
python -m venv <clean-venv>
<clean-venv>\Scripts\python.exe -m pip install --no-index --no-deps <wheel>
<clean-venv>\Scripts\omp-fluent.exe setup --ansys-root <nonexistent-v242> --allow-missing-ansys `
  --config <config.toml> --workspace <workspace> --profile-dir <profile>
<clean-venv>\Scripts\omp-fluent.exe init-run --run-dir <run> --mode setup --policy-mode standard --decision "..."
<clean-venv>\Scripts\omp-fluent.exe audit-legacy-run <run> --write
<clean-venv>\Scripts\omp-fluent.exe mcp-config --client antigravity --config <config.toml>
```

实测结果：

- wheel 内 `omp_fluent_mcp`、`omp_platform`、`pyfluent_mcp_compat` 均从安装目录导入，不依赖仓库路径。
- `setup` 返回 `status=DEGRADED`、`policy_mode=standard`、`tool_profile=core`，不因缺少 Ansys/许可证失败。
- `init-run` 生成 `.evidence/run.json`，`policy_mode=standard`。
- `audit-legacy-run` 输出 `record_status=light-observed-only`、`verification=unverified-observed-only`，`--write` 写入 `.evidence/legacy_audit.json` 且不改写 `run.json`。
- `mcp-config` 生成绝对路径命令与 `OMP_FLUENT_CONFIG` / `standard` / `core` 环境；无机器路径硬编码在包源码中。

## 2. v242 + 许可证环境（配置与本机握手已验证）

本机使用仓库 `.mcp.json` 的环境变量执行只读检查（未输出任何许可证口令，未启动或迭代 Fluent）：

- `omp-fluent doctor`（本地环境）：`ansys_v242=OK`（`AWP_ROOT242` 指向 v242）、`license_env=OK`、`runtime_profile=OK`（`EVIDENCE-COMPLETE`）、`extra_figures=OK`、DPF/Workbench/ParaView 解释器均 `OK`。
- `scripts/verify_workspace.py --mcp-handshake`：`mcp-handshake=PASS`，`server_name=ansys-fluent-mcp-solve`、`protocol_version=2025-06-18`、`tool_count=72`（72 个唯一工具）。
- 本机 `.venv` 的 `strict-profile` 检查因缺少 `Scripts\omp-pyfluent-compat.exe` 命名入口而单独失败（本地环境安装命名问题，不影响 MCP 握手）。
- 未执行 live Fluent 会话、求解或物理验证；那需要目标机上的显式授权。

## 3. 目标机（另一台 v242 机器）验收步骤

1. 按 [INSTALL.md](../../INSTALL.md) 安装 wheel 或源码包，执行 `omp-fluent setup`、`doctor`、`mcp-config`。
2. 离线/无许可证场景：`doctor` 应显示 `license_env=DEGRADED`，离线工具可用；运行 `audit-legacy-run` 校验历史 run。
3. 有许可证场景：按客户端配置启动 `pyfluent-compat`，确认 `mcp-handshake` 与 `tools/list` 成功；需要 live 求解时显式启用对应 server 模式并完成授权。
4. 记录结果时保留 `doctor --json`、MCP 握手报告与生成配置（脱敏，不含 `server-info`/许可证口令）。

## 4. 自动化回归基线（同次改动）

- `packages/omp-fluent-mcp/tests`：512 tests OK
- 根 `tests`：571 tests OK（1 skipped）
- `.omp/skills/fluent-sim-flow/tests`：61 tests OK
- `scripts/check_all.py --group static --fast`：8/9 PASS（仅既有 `layout-audit` WARN：根目录 tracked `stack_fluid_domain.STEP`、`test.md`）
- `verify_recovery.py`：864/864 cases PASS
