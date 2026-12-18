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

## 复现边界

本版小算例不依赖 FreeCAD。需要建模时将脚本与输出保存在对应项目中，记录软件版本、单位、输入哈希与缩放比例。
旧烟囱的独立建模脚本和模型仅保留在 [dd36bdf 归档](https://github.com/1liuyue/omp-fluent-mcp-skills/tree/dd36bdf/demo)。
