# 六个小型验收案例

这些数值参考和合成监控数据可以在无 Fluent、无许可证的机器上运行。需要已安装本项目的 Python 环境。所有命令都从仓库根目录执行。

```powershell
.\.venv\Scripts\python.exe demo\verify.py
.\.venv\Scripts\python.exe demo\verify.py --server toolkit --record
.\.venv\Scripts\python.exe demo\verify.py --server compat
```

默认直接调用工程算子。两个 server 选项各自启动真实 stdio 子进程，完成 initialize 和 tools/list，确认不暴露写事务，然后经 cfd_preflight 和 cfd_audit_run 逐项核对。任何数值偏离、项目缺失或协议失败都以非零状态退出。加 --record 会在本机 projects/sandbox/runs 下创建独立验收记录。历史结果不会被覆盖。

| 输入与预期 | 核对项 | 适用范围 |
|---|---|---|
| [01 通道](cases/01-channel.json) | 压降 3 Pa，外推均速 0.1 m/s，表观阶 2 | 充分发展平行板流，轴向不变，在横向对黏性动量方程作中心有限体积离散，壁面采用反对称虚单元，三对角消元。三组等比网格均按 n×n 的二维延拓计数 |
| [02 圆管](cases/02-pipe.json) | Re 500，压降 16 Pa | 圆管充分发展层流，压降按 32 μUL/D² 计算。入口段不适用 |
| [03 热阻](cases/03-heat.json) | 两层平壁、两侧对流，总功率 400 W | 串联热阻解析值，向健康检查输入闭合的合成能流。没有执行耦合求解 |
| [04 烟道测量](cases/04-traverse.json) | 点均值 3，环带面积均值 2.5 m/s | 用环带面积积分轴向速度。重复测量的标准误与独立标准不确定度平方和开根，扩展因子 2 |
| [05 瞬态](cases/05-transient.json) | 后向 Euler 衰减误差随加密降低，稳态判据返回 UNKNOWN | 与 exp(−t/τ) 对比，真实瞬态仍需周期或统计稳定性和时间步验证 |
| [06 缺项](cases/06-missing.json) | 最新 x 速度残差缺失，返回 UNKNOWN | 故障注入。其余数据达标仍不得放行 |

`MET` 仅说明输入序列满足示例判据。相对数值容差为 1e-6，绝对容差为 1e-10。案例中的合成序列、解析基准和数值离散均不构成 Fluent 求解或人工签核。

## 带许可证的独立验收

构建产物用户先按 [随包 QUICKSTART](../QUICKSTART.md) 完成握手；源码用户再执行 [仓库最新安装指南](https://github.com/1liuyue/omp-fluent-mcp-skills/blob/main/INSTALL.md) 的空白连接检查。正式求解应在独立项目用受控事务完成，保留真实网格、case/data 与监控回执。公开示例不依赖个人算例。旧烟囱案例可在 [历史版本](https://github.com/1liuyue/omp-fluent-mcp-skills/tree/dd36bdf/demo) 查阅。
