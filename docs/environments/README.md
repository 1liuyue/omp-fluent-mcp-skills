# 环境清单（docs/environments/）

本目录记录工作区现用三个 Python 环境（`.venv`、`.venv-dpf`、`.venv-workbench`）的**某一时点观测结果**，用作审计证据，不是跨环境锁文件。（已退役的 `.venv-pyfluent38` 已于 2026-11-21 移除，其快照已归档至 [`archive/retired-environments/venv-pyfluent38.json`](../../archive/retired-environments/venv-pyfluent38.json)。）

- 采集日期：2026-11-14（Asia/Shanghai）
- 采集方式：直接调用各环境自己的 `Scripts\python.exe`，再用同一解释器执行 `-m pip --version`、`-m pip check`、`-m pip freeze --all`；未安装、卸载、升级、修复或修改任何包。
- 采集时四个环境均独立采集、独立记录状态；四份原始清单的 `pip check` 都返回 `No broken requirements found.`（exit code 0），`pip freeze --all` 也都成功（exit code 0）。
- 本清单只证明包元数据状态，不证明导入、许可证、Ansys 安装、Fluent/DPF/Workbench 会话或数值结果可用。

采集命令（`<env>` 为下表环境目录，三条命令相互独立）：

```powershell
<env>\Scripts\python.exe -m pip --version
<env>\Scripts\python.exe -m pip check
<env>\Scripts\python.exe -m pip freeze --all
```

采集时设置 `PYTHONDONTWRITEBYTECODE=1`、`PIP_DISABLE_PIP_VERSION_CHECK=1`、`PIP_NO_CACHE_DIR=1`，以避免写入字节码、触发联网版本检查或使用缓存。

## 环境与职责

| 环境 | 清单 | 解释器 | 主要版本 | 预期职责 |
| --- | --- | --- | --- | --- |
| `.venv` | [`venv.json`](venv.json) | CPython 3.12.14（uv 管理） | core 0.43.0 / MCP 0.8.0 | 工作区主环境：运行 `pyfluent-compat`（依赖官方 MCP 库）、工作区脚本、验证与报告渲染 |
| `.venv-pyfluent38` | 已退役归档（`../../archive/retired-environments/venv-pyfluent38.json`） | — | core 0.38.0 / MCP 0.2.0 | 原 thesis/stack 复现参考；`pyfluent-legacy` 不再注册，环境目录已于 2026-11-21 移除 |
| `.venv-dpf` | [`venv-dpf.json`](venv-dpf.json) | CPython 3.10.12（Ansys v242 自带） | DPF Core 0.12.1 / Post 0.8.0 | 离线读取已保存 `.cas.h5/.dat.h5`，显式使用 v242 DPF Server |
| `.venv-workbench` | [`venv-workbench.json`](venv-workbench.json) | CPython 3.12.14（uv 管理） | PyWorkbench 0.14.0 | 连接本机已许可 Workbench 24.2+，做工程编排/只读状态检查 |

`.mcp.json` 与 `.vscode/mcp.json` 只注册主环境中的 `pyfluent-compat`，DPF 和 Workbench 解释器由适配器按配置调用。这两个文件是本机配置；上述 JSON 清单中的角色说明保留采集时的状态。

## 复现限制

1. **不可移动。** 虚拟环境目录均以 `<WORKSPACE_ROOT>\...` 绝对路径创建；复制或改名会破坏 `Scripts` 入口、`pyvenv.cfg` 和 `sys.prefix`。根目录 README 也明确 `.venv*` 不可移动。
2. **不是锁文件。** 仓库没有 requirements、lock、hash 或索引来源记录；`pip freeze --all` 只是已安装状态的快照。用它做 `pip install -r` 不属于本清单的支持范围，尤其 `.venv` 还包含 editable 本地包与 `pip` 本身。
3. **解释器来源不同。** 主环境与 Workbench 环境基于 uv 管理的 CPython 3.12；`.venv-dpf` 基于 `D:\Program Files\ANSYS Inc\v242\commonfiles\CPython\3_10\winx64\Release\python`。后者缺失时无法按原样重建，且 3.10/3.12 的 Ansys 二进制包不得互相混装。
4. **产品依赖不在 pip 清单内。** Fluent/DPF/Workbench 的实际安装、补丁级别、许可证和 Server 版本需另行核对。本机按项目约定为 Ansys 2024 R2 SP0；`ansys-fluent-core` 0.43.0 的上游前提是 2024 R2 SP05，因此主环境处于未支持/降级状态，本清单不证明可启动或求解。
5. **本地 editable 包。** `.venv` 的 `omp-pyfluent-mcp-compat==0.1.0` 来自 `mcp-compat/`，不在 PyPI；清单中的 requirement 路径已脱敏，重建需保留该源码目录。
6. **只覆盖 Windows x64。** 未记录代理、私有索引、环境变量或系统 DLL 状态；换工作站时这些差异可能导致不同解析结果或导入失败。
7. **`pip check` 的边界。** 它只检查已安装包之间的元数据依赖，不执行导入，也不检查 Ansys 产品、许可证或运行时 ABI。

## 脱敏说明

- 已检查凭据/密码、API token/key、URL userinfo 或认证参数、server-info 文件的值，以及 editable 本地绝对路径。
- 本次仅 `.venv` 的 editable 安装行包含本地绝对路径，已在 `venv.json` 中替换为 `<REDACTED_LOCAL_EDITABLE_PATH>`；其余环境未发现上述敏感内容。
- 解释器/环境目录、包版本和 Ansys 产品路径按任务要求保留，未做改写。

## 维护规则

- 本目录只保存新生成的清单与说明；不复制 `site-packages`、wheel、许可证文件或 `server_info`。
- 环境内容保持只读；复核时不得用安装/升级“修正”清单，而应重新采集并更新对应 JSON。
- 变更解释器或关键包后，应更新对应清单并在 `captured_at` 记录时间；不要把某个环境的清单套用到另一个环境。
