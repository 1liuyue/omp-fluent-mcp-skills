# 从计划到交接

客户端先取 `tools/list`，再发送 `{"action":"describe_workflow_actions","params":{}}` 给 `cfd_preflight`，获得当前扩展 action 的签名。各 action 通过对应工具的 `params` 传参。[可执行示例](../../skills/fluent-sim-flow/references/workflow-examples.md)。

| 阶段 | 接口 | 判断与处置 |
| --- | --- | --- |
| 建立基线 | cfd_preflight → operating_scales、compare_setup、estimate_simulation_cost | 统一 SI，成本使用本机每百万单元每步标定。留出启动和后处理余量 |
| 冻结请求 | plan_simulation → validate_simulation_plan | 稳态输入按角色绑定 SHA-256，续算要求 case 和 data。设置或契约漂移须重新计划 |
| 预览事务 | apply_cfd_transaction 的 dry_run | 只校验请求结构。核对 preview_sha256，真实操作仍须权限、检查点和读回。预览无法证明目标路径在活会话中有效 |
| 执行与等候 | session_status | 操作忙时只轮询，完成后读 receipt。客户端超时不能推断失败。异常时保留原错误与回滚状态 |
| 复核 | cfd_audit_run → get_simulation_health、get_convergence_report | 检查输入序列截止迭代与间隔。数据来自调用者，需要另核监控源及证据文件 |
| 续接 | next_step、explain_failure | 只接受同计划且有序的连续回执。PENDING 等待下一环节，RECOVERY 要求复核，STOP 停止，REVIEW 转交审批 |
| 交付 | generate_simulation_report、validate-run | 摘要与机械校验分别记录。结论由具名人员复核 |

## 读懂健康检查

所有连续窗口里按方程取最大残差。物理监控取各窗口及全段的最大相对极差 `(max−min)/|mean|`。均值为零时无法按相对指标判断。接近零或周期摆动的量应另设经确认的绝对容差或统计判据。流入为正，流出为负。质量或能量相对误差为 `|in+out| / ((|in|+|out|)/2)`。能量检查应由调用方显式配置，包含源项与壁面通量，忽略能量项不会自动核验热平衡。

- INVALID 表示符号、有限性或数值非法，应停下诊断。
- UNKNOWN 表示缺项、序列过短、时间不连续或稳态判据不适用。
- UNMET 表示存在已测超限项。先查趋势和预算。
- MET 仅代表声明的检查项达到阈值。独立验证和收敛范围判断仍需完成。

## 证据与职责

正式 fresh-solve、resume、网格或物理改动应按仓库的审查流程交接。只有 cfd-runner 执行授权事务。规划器和 next_step 只投影提供的证据，不调度进程。历史检索仅过滤显式传入的记录。参数研究只生成设计点，逐个检查工况与预算后才能执行。

图套件先 dry_run，再暂存预览。投稿前完成逐面板检查，并运行 `python -m omp_platform.render.figure_acceptance <run_dir>`。退出非零仅可交接。详见[可视化约定](../../skills/fluent-sim-flow/references/visualization.md)。
