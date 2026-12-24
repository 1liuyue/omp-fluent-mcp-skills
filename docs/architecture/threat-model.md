# 威胁模型与执行安全边界（v4.2）

明确声明：**“先保存脚本、人工确认”不等于沙箱**。系统在代码层执行以下硬防线：

| 攻击面 / 风险 | 威胁描述 | 硬防线（代码级强制） |
|---|---|---|
| **路径穿越 / 符号链接 / TOCTOU** | 经 `..`、symlink、Windows junction/reparse point、UNC (`\\host\share`) 或 ADS (`:`) 越界覆盖只读输入或读取凭据 | 统一 `resolve_confined_path()`：`realpath` 解析、显式拒接 symlink/reparse point/UNC/ADS 与允许根外路径；消费关键输入前复制到运行自有暂存区并按文件句柄复核 SHA-256 |
| **子进程注入 / 凭据泄漏** | 子进程继承 `API_KEY`、代理变量或经 `shell=True` 注入命令 | 全部子进程强制 argv 列表（禁 `shell=True`）、固定可信可执行文件白名单、最小化 `env`（剥离全部密钥/Token/非必要代理环境变量，默认不外联）、超时经 Windows Job Object 仅回收自有子进程树 |
| **AI 自授权 / 自签核** | 幻觉或 Prompt 注入导致 LLM 自行授予 `full-delegation` 或签发 `Physical PASS` | MCP `grant_manage` 仅允许 `propose_grant`（写 `pending-human` + `challenge_nonce`）或 `revoke_grant`；激活 Grant 与签发 `Physical PASS` 强制走带外 CLI（`omp-fluent grant approve` / `omp-fluent gate approve`）或宿主 UI 非 LLM 确认令牌 |
| **LLM 任意代码执行（`run_code`）** | 求解器端任意 Python/Scheme 执行破坏宿主机 | 默认禁用；仅授权且通过 AST 白名单校验、并绑定 `(run_id, script_sha256, expiry_utc, grantor)` 的一次性授权令牌方可执行 |
| **ParaView / Gmsh 外部脚本** | 通过渲染/网格接口把 LLM 代码丢给外部解释器执行 | `src/omp_platform/viz/renderer.py`（`build_paraview_batch_script` 确定性模板）与 Gmsh 封装仅调用仓库固定脚本（`scripts/gmsh_step_mesh.py`），**仅传递纯数据 JSON 参数与固定模板**，严禁传递 LLM 生成的 Python 源码 |
| **FreeCAD MCP（`execute_code`）** | `127.0.0.1:9875` 以本机用户权限运行任意 Python（**非沙箱**） | 明确标定为**高风险可选外部适配器**（独立于核心 MCP 安全承诺）；仅连自有启动的 GUI 进程；草稿隔离在 `projects/<slug>/work/geometry/`；每次执行绑定 `build_domain.py` 哈希经人工显式确认 |
