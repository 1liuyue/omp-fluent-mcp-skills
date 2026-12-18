# 按故障发生阶段排查

| 现象 | 第一次检查 | 继续条件 |
| --- | --- | --- |
| 找不到 omp-fluent.exe | 用虚拟环境 python -m omp_fluent_mcp.cli --help，核对 pip show omp-fluent-mcp | 两者来自同一环境 |
| 握手失败 | 运行 doctor --target offline --server toolkit --handshake。核对命令、参数、工作目录、stdout 的 JSON-RPC 和 stderr 日志 | 实际清单与可见性预期吻合 |
| 配置写入报已有文件 | 不传 --out 输出新配置，再合并服务条目 | 不覆盖同一文件中的其他服务 |
| WinError 623 | 用 diagnose_fluent_startup 记录 stage 和 winerror，检查原生进程能否创建、DLL 加载、终端隔离和版本路径 | 原生空白启动成功后再查 MCP。不据此判断许可故障 |
| 许可证未签出 | 保留脱敏的拒绝原因，核对服务与席位。优先联系许可管理员 | 实际签出证据。不要强杀进程或修改共享许可 |
| profile 过期 | 核对清单、构建号、服务包、生成树及摘要 | 重做匹配验证并核对 mutations_allowed |
| operation_in_progress | 只轮询 session_status，观察 operation 和 state，等 receipt | 无在途操作，取得完整回执 |
| 缺场或数值非法 | 核对 case/data、面名、单位和监控序号。中文 transcript 按 GBK 解码 | 有可信来源再重新核算。缺失不填零 |
| 图验收失败 | 查看预览、同量对比色标、裁剪范围、单位和审图记录 | 每个面板复核并通过 figure_acceptance |

提交问题前参考 [SUPPORT.md](../SUPPORT.md)。
