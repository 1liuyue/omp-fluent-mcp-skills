# FreeCAD MCP（可选外部建模工具）

FreeCAD MCP 不是 `omp-fluent-mcp` 的依赖，也不属于 MCP 的安全底线。它只是本机可选的建模工具：
用于把 STEP 几何导入 FreeCAD、等比例缩放并导出 STEP/FCStd，再把模型交给 Fluent Meshing。

## 信任边界

- `FreeCADMCP` 通过本机 XML-RPC（默认 `127.0.0.1:9875`）执行 FreeCAD Python 代码；`execute_code` 以本机用户权限运行任意代码。
- 只连接本项目启动并拥有的 FreeCAD 进程；端口被占用时拒绝连接，不杀未知进程。
- 未安装 FreeCAD 不影响 MCP 的离线能力、Fluent 网格/求解/后处理。

## 配置

```powershell
$env:FREECAD_EXE = "<FREECAD_INSTALL_DIR>\bin\freecad.exe"
# 或每次传 --freecad-exe
```

默认端口 9875（由 FreeCADMCP 绑定；仅支持默认端口）。`freecad.exe` 必须是带 GUI 的 FreeCAD（FreeCADMCP 需要 GUI）。

## 启动、执行与关闭

推荐使用 demo 脚本，它负责启动、等待 RPC、执行和关闭：

```powershell
# 生成 1:50 小型烟囱模型（读取 demo/inputs/stack_fluid_domain.STEP，只读）
.venv\Scripts\python.exe demo\scripts\stack_small_model.py --freecad-exe "<FREECAD_INSTALL_DIR>\bin\freecad.exe"
```

也可以单独运行一个 FreeCAD Python 片段：

```powershell
.venv\Scripts\python.exe demo\scripts\freecad_mcp.py `
  --freecad-exe "<FREECAD_INSTALL_DIR>\bin\freecad.exe" `
  --code "import FreeCAD; print(FreeCAD.Version())"
```

关闭流程：

1. 通过 RPC 请求 GUI 主窗口关闭；
2. 等待 owned 进程退出；
3. 若 GUI 关闭后 launcher 仍存活，只对本次启动的 PID 执行 terminate/kill；
4. 不按进程名杀 FreeCAD，不影响用户自己打开的 FreeCAD。

已知现象：FreeCAD GUI 关闭后 launcher 进程可能以非零退出码结束；脚本按 owned PID 清理，并把它视为已关闭的 owned 会话。

## 安全与可复现建议

- 建模脚本应提交到仓库（如 `demo/scripts/stack_small_model.py`），不要只把 `execute_code` 片段留在会话记录里。
- 生成的 STEP/FCStd 记录 SHA-256 与缩放比例；源 STEP 只读、不得覆盖。
- 没有 FreeCAD 时，可直接使用已提交的 `demo/models/stack_chimney_small_1to50.step` 进行 Fluent 网格/求解。
