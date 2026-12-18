# 离线验收记录

![六项结果分步回放](acceptance.gif)

这段回放由 toolkit 的 `verification.json` 生成，屏幕上只保留公开输入的指标。它使用 stdio 实际调用结果，未连接 Fluent。点击[输入与计算说明](../../demo/README.md)查看假设。

| 观察量 | 复核方法 | 本轮结果 |
| --- | --- | --- |
| 平行板通道 | 在 8、16、32 个横向单元上离散动量方程并检查局部闭合 | 压降 3 Pa，外推均速 0.100 m/s，表观阶 2 |
| 圆管 | Re = ρUD/μ。以充分发展层流压降公式复核 | Re 500，压降 16 Pa |
| 复合壁 | 单位面积总热阻 0.2 m²·K/W，温差 40 K，面积 2 m² | 400 W，合成能量不平衡为 0 |
| 环带积分 | 内、外环面积比 1∶3，速度 4、2 m/s | 2.5 m/s，流量 1.9635 m³/s。直接点平均会高估 20% |
| 测量不确定度 | 三次重复值与独立分量，覆盖因子 2 | 均值 1.9600 m³/s，扩展不确定度 0.0231 m³/s |
| 瞬态衰减 | 后向 Euler 在 t/τ=1 与解析解比对 | 40 步绝对误差 0.00455118，稳态审核 UNKNOWN |
| 残差缺失 | 删除末次 x 速度残差 | UNKNOWN，要求补证据 |

**复现。** 从仓库根运行。第二条命令需使用第一条打印的实际路径。生成 GIF 需要 Windows 上的 Segoe UI 和 Consolas 字体。

```powershell
& $py demo\verify.py --server toolkit --record
& $py demo\replay.py "<verification.json 的完整路径>" "$env:TEMP\acceptance.gif"
```

随包入口见 [QUICKSTART](../../QUICKSTART.md)；独立实机路径见[仓库最新安装指南](https://github.com/1liuyue/omp-fluent-mcp-skills/blob/main/INSTALL.md)。公开参考记录不具备真实网格、求解器收敛或出版图件的证明效力。
