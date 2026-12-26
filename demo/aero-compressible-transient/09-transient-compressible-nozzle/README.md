# 09 · 可压缩喷管的瞬态背压响应

[Demo 索引](../../README.md) · [建网规格](mesh_spec.json) · [求解规格](spec.json) · [实机对照](live_comparison.json) · [任务原文](prompt.md) · [PyFluent 官方脚本](https://github.com/ansys/pyfluent/blob/main/examples/00-fluent/transient_compressible_nozzle_workflow.py)

**Fluent 24.2 SP0 建网和网格交接已通过。** 求解结果尚未核验，物理结论为 `UNKNOWN`。

官方几何经 Watertight Geometry 生成 16,088 个单元，体积为 0.00646839 m³，无非正体积单元。最小正交质量 0.285035，按多面体网格口径计算的最大偏斜度 0.714965，最大长宽比 17.21。实际流体区名为 `solid`。除 `walls` 外还存在一个面积为 0.0132516 m² 的壁面 `solid:1`，含 235 个面。两处均设为无滑移绝热壁面。

## 输入与验收口径

Windows 使用 `examples.download_file("nozzle.dsco", "pyfluent/transient_compressible_simulation")`。下载到项目外的临时目录，按 [源文件登记流程](../../../docs/usage/README.md) 登记原文件与提示词，核对 `mesh_spec.json` 中的 CAD SHA-256。使用 Watertight Geometry、8 层边界层及 poly-hexcore。建网后核对米制尺度、流体区 `solid`、壁面 `walls`、入口、出口与对称面。将通过交接的 `volume.cas.h5` 作为独立的只读源登记。求解用 `spec.json` 绑定本次 Case 的哈希和全部五个边界。重新生成时按新文件的实际哈希、区名和尺度重新冻结。当前固定网格规格未包含教程的密度梯度自适应。

| 阶段 | 输入和判据 |
| --- | --- |
| 稳态 | 密度基隐式、理想气体、能量方程、SST、300 K、CFL 25。操作压为 0 Pa，入口总压 91192.5 Pa，初始静压和出口静压 74666.3925 Pa。最多 400 步，每 10 步采样，至少观察 50 步，连续 3 批通过联合判据后才切换。质量相对误差上限 0.005，能量绝对误差上限 10 W。 |
| 瞬态 | 继承稳态解，一阶隐式，100 个物理时间步，每步 28.5596 μs，最多 10 次内迭代。每步记录 `x=0.15 m` 的 YZ 喉部截面和出口的面积平均静压，以及出口有符号质量流率。先核对截面确实穿过最小流通面积。 |

出口压力按官方脚本的可执行公式计算。其正弦相位为 `2200 t`，所以 `SinusoidalLaw.frequency_hz` 取 `2200/(2π)`，约 350.141 Hz。均值 74676.525 Pa，振幅 12159 Pa。瞬态初始值较稳态背压高 10.1325 Pa。100 步覆盖约一个周期，只能用于观察启动响应。

## 复核

- 稳态用实际喉部面积和入口总状态计算一维等熵临界质量通量，注明壁面黏性、激波和背压对理想模型的限制。
- 从 `solve/time_history.jsonl` 读取物理时间、压力和流量。按同一时间步对照边界净输运与独立积分得到的域内质量、总能变化。缺失储存项时保留 `UNKNOWN`。
- 从冷重载验证过的终解提取对称面 Mach 数、静压和密度梯度，交叉核实激波位置。不得用设定背压曲线替代求解器的截面测量。
