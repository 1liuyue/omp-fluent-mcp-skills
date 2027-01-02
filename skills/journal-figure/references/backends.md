# 后端选择与探测

| 需求 | 入口与检查 |
| --- | --- |
| 已有 Fluent 场、表或日志的独立版式 | 默认离线读取 CFF，按需使用 PyVista 处理几何，Matplotlib 排版、绘图及导出。二维连续场重建优先走默认路径 |
| 原始表面离屏绘制 | `--backend pyvista`。实际启动离屏绘图器，核对驱动和输出 |
| ParaView 表面离屏绘制 | `--backend paraview`。通过已配置的 pvpython 启动固定工作脚本，检查返回码、图像、尺寸和摘要 |
| 可追溯 Run 交付 | 以冻结计划、当前 Worker 和实际成图回执为准。不能用独立 CLI 绕过门禁 |
| 指定 Fluent 原生画面、CFD-Post 或 Tecplot | 先核实用户提供的宏、版本、许可与数据来源。可复用已有导出的数值和图件。独立 CLI 没有这三种原生后端 |

显式表面后端适用于 contour_2d、slice_3d、iso_surface_3d、locator_3d。曲线、矢量、流线和最终排版仍由公共绘图器完成。仅含图表时省略后端。局部放大用默认绘图器。显式后端失败要说明原因，不得将另一种渲染冒充原生结果。

## pvpython 排查

1. 用 `omp-fluent doctor` 查看 `paraview_pvpython`。探测按调用方显式路径、本机 config.toml 中的 pvpython、PATH 的顺序。已经配置但路径无效时先核实配置，不能擅自选其他版本。
2. 对已确认的绝对路径运行 `& '<pvpython.exe 完整路径>' --version`。普通 Python 能导入 PyVista 或 PowerShell 找不到短命令，都不足以判断这个可执行文件是否可用。
3. 使用已知标量的简单表面先执行 `render --check --backend paraview`，随后在全新输出目录实际渲染。预检只检查来源和发现状态。核对面值和点值归属、方向、无光照颜色、实际像素、可读性和哈希。
4. `PV_INVALID_CONFIG` 检查配置语法，`PV_INVALID_EXECUTABLE` 检查可执行文件，`PV_EXIT_NONZERO` 查工作脚本与版本兼容性，`PV_INVALID_RESOLUTION` 查离屏窗口与分块截图，`PV_TIMEOUT` 查运行资源。不要更改系统图形设置或终止其他会话。

### 正交投影

平面 ParaView 和 PyVista 校准读回 `views` 中的实际相机与 `projection_error_px`。该值衡量摄像机中心和正交比例的坐标偏差。仍需比对成品主体和标尺。仅有 RGB 输出时不生成采样极值。
