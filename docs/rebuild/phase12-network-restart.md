# 第十二阶段 · 从稳态终解到三档瞬态

## 适用范围

`workflow restart` 读取[三维内流计划](phase12-network-setup.md)中已完成的三个稳态 Run。它核验终解、逐面通量、守恒、壁面分辨率、末窗、求解事务和原始授权，再从指定的一对 CAS 与 DAT 生成三个新项目。三个项目保留相同物性、边界、空间离散、残差限值和资源上限，采用二阶隐式瞬态与 `resume`。原稳态目录和既有时间步索引保持原样。命令不启动求解、不激活 Grant、不签发物理通过。

## 操作

先固定无时间步的索引及 `workflow plan` 的摘要。用候选 Run 的已验证终解回执 SHA-256 选定初始场。以下示例中的摘要和 Run 名称需要换成相应的值。新文件自身也须按原始字节固定 SHA-256。

```json
{
  "version": 1,
  "campaign": {"path": "steady/campaign.json", "sha256": "<steady_index_sha256>"},
  "seed_run_id": "<run_id>",
  "receipt_sha256": "<reload_receipt_sha256>",
  "mode": "converged",
  "clock": {
    "time_step_s": 0.003,
    "stride": 2,
    "burn_in_intervals": 54,
    "window_intervals": 525,
    "max_iter_per_step": 50,
    "mean_rel_tol": 0.02
  }
}
```

```text
omp-fluent workflow restart REQUEST --root ROOT --request-sha256 REQUEST_PIN --plan-sha256 STEADY_PLAN_PIN --output ROOT/time
omp-fluent workflow plan ROOT/time/campaign.json --root ROOT --request-sha256 NEW_CAMPAIGN_PIN
```

`--output` 必须是根目录内、各项目外的全新位置。只有三档均已冻结并回读、两份源文件和原计划通过复核、三个 Run 均无授权和作业时才发布新索引。中途失败的目录保留以便追查。生成的 `restart.json` 记录申请摘要、初始场、诊断和采样时钟。新索引的摘要为 `campaign_sha256`。下一步用新的 `plan_sha256` 执行 `schedule`，时间步的磁盘参考须采用相同物理的已完成瞬态。求解需要独立激活 `solve` 和 `qualify`。执行完毕再按[复现说明](phase12-network-review.md)独立重放。

|模式|资格与限制|
|---|---|
|`converged`|稳态联合停止通过、没有阻断项。|
|`diagnostic`|仅开发或回归。唯一阻断项为迭代次数耗尽，保留原未收敛结论。|
|`startup_reversal`|仅开发或回归。达到联合停止，只有首批出现回流警告，后续无重置、无警告，末尾两个独立长窗均通过守恒且没有异常信号。首批警告仍计入稳态和网格复审。|

三种模式都要求终态所有出口逆流质量通量为零。边界层、守恒、初始场来源不明或缺失数据均不可放行。收敛性和统计量由各自的后处理重新判定。

初始时间步逐档减半，步数和输出间隔所含步数逐档加倍。三档在相同物理时刻采样，首尾端点均计入。暖机时长至少覆盖一次估计换流时间，统计窗至少两次并含至少 8 个样本。换流时间采用实际网格体积除以所有入口的给定法向速度与网格端口面积乘积之和。五个分块的计划条件还需统计窗至少覆盖十次换流、至少 35 个采样间隔。实算后的库存、内迭代、自相关、分块和抽稀检验仍可能不合格。

## 磁盘和权限

准备阶段逐档检查磁盘预留量和剩余初始场副本大小。求解前按 `--disk-reference` 重新估算高频保存需求，进入槽后由 Worker 再检。外部暂存、并发写入、压缩差异与重试不在预测内。

`workflow schedule` 与 `workflow advance` 可显式增加 `--prune-obsolete-segments`。前者只预检，后者在求解完成后调用已有的检查点治理。作业绑定的 Grant 须额外包含 `deliver`。仅清理该 Run 已验证、无依赖的旧分段，保护终解、最新恢复点、续算引用、研究测量和瞬态时刻场。未指定时不清理。若求解已完成但清理回执缺失或失败，命令保留 `completed_one`，同时报告 `retention.status=unconfirmed`、`requirements_met=false` 和退出码 2。禁止据此重提交同一求解。

独立的定额清理可先运行 `omp-fluent cleanup-run RUN --target-free-gb GB --keep-latest N` 预演。目标为磁盘空闲总量，单位为十进制 GB。核验模式同时保留无批次的初始化分段和台账中最后 N 个恢复点，至少保留一个。文件修改时间只会增加保留范围。若经验证的可回收量不足以达到目标，`--apply` 在删除前返回 `insufficient_reclaimable_space`。预演不改变授权，实施前须重新核验 Run、依赖、磁盘和当前的 `deliver` 权限。预估不含并发写入。

## 归档工况联调

采用已揭盲的旧版 C 中档 94,316 单元，使用 `startup_reversal`。首批存在回流记录，后续无同类警告，第 660 步达到稳态联合停止。两段长窗复查覆盖 450 至 550 及 560 至 660 步。联合停止只由最后 640、650、660 步连续达标确定，不能外推到整个长窗。终态两出口逆流均为零。网格级警告保留。此项与新网格四核实算分开登记。

|档次|时间步 / s|步数|每批步数|预计新增文件 / MB|
|---|---:|---:|---:|---:|
|1|0.003|1158|2|110.04|
|2|0.0015|2316|4|111.87|
|3|0.00075|4632|8|114.57|

三档均为四核设置，计划暖机 0.324 s、每 0.006 s 采样、统计窗 3.15 s、526 个端点。估计换流时间 0.306018 s。两次独立命令复算计划得到相同摘要。普通重启所需动作为 `solve` 与 `qualify`，本次调度预检指定了 `--prune-obsolete-segments`，因此另需 `deliver`。三份项目均无激活权限，预检按预期拦截。上述数字为三份已冻结规格和磁盘估计，尚无这一组瞬态解。见[回执](phase12-network-restart.json)。
