# 第十二阶段 · 三维内流复审

2026-12-28。第一轮已把归档任务、三档几何和网格检查、六个已求解 Run 的数据、实验隔离、独立图件和中文复审记录串到同一个命令中。它支持已经冻结的等温、不可压、三维 SST 管网。后续已增加[受限中文工况和三档建网](phase12-network-setup.md)。授权求解、首次瞬态初值准备和正式交付仍需联调。第十、十一阶段暂缓。

## 复审如何工作

1. 先将原始任务登记到三档网格项目的 `inputs/prompts`。输入清单中同一摘要须唯一，内容非空。对已有 Run 只能核对原先登记的任务。计划和报告引用摘要，不复制用户原话。
2. 每个网格 Run 必须已有冻结的 STEP、网格和离散化记录。按粗、中、细指定顺序。程序读取台账，核对 STEP、网格、几何、边界条件、棱柱列和原生 `mesh-check`。三档网格逐级细化，等效尺度比至少 1.3。几何体积 GCI 只反映几何逼近。
3. 稳态使用同网格的已完成 Run，可以和网格 Run 不同。核对每个求解事务的授权方式、预览、终解回执、面场、守恒、y⁺、振荡与回流诊断。按量检查迭代散布、渐近区、网格变化和流动 GCI。跨核比较保留诊断结果，阻止网格无关性通过。
4. 每档时间步减半，步数加倍。瞬态使用二阶隐式和相同的物理采样时刻，步长变化前后的重启文件必须相同。初始 CAS、DAT 和单元数须唯一命中三档稳态中的同一个终解。对照流体、工况、区域、边界、求解器和空间离散，允许声明的稳态转瞬态。用同一时钟对比均值、相对 RMS、半窗漂移，再看五个块、相关性与有效样本数。该路径尚未执行三种网格上的完整瞬态交叉矩阵。
5. 读取原始时序后，逐档导出舍弃初段后的 CSV。分流比逐时刻按各出口净流量求得。程序回读 CSV，重新计算时间加权均值、RMS、分块和自相关。图件按每组相对 RMS 差最大的响应选取。图宽 85 mm，PDF 嵌入 8 pt 字体，同时输出 SVG、600 dpi PNG、灰度校样和图表 CSV。相对尺度无法确定时不为该组绘制确定的比较图。
6. 重建期间再次校验原项目、台账、终态、时间历史和网格回执。所有检查通过后才将暂存目录发布到一个新目录。复核时从原 Run 重算、重绘，逐文件比对外部固定的清单摘要。绘图库版本和字体变化可能影响逐字节比对。

## 使用方式

索引是 UTF-8 JSON，原始字节摘要需独立固定。只使用 `--root` 下显式列出的路径。以下示例中的名称和摘要均需要换成实际值。

```json
{
  "version": 1,
  "role": "regression",
  "prompt_sha256": "<原始任务文件的 SHA-256>",
  "grids": [
    {"mesh": "coarse/runs/grid0", "native": "receipts/grid0.json", "steady": "seed/runs/seed0"},
    {"mesh": "medium/runs/grid1", "native": "receipts/grid1.json", "steady": "medium/runs/grid1"},
    {"mesh": "fine/runs/grid2", "native": "receipts/grid2.json", "steady": "fine/runs/grid2"}
  ],
  "time_steps": ["t0/runs/first", "t1/runs/second", "t2/runs/third"]
}
```

```text
omp-fluent workflow plan INDEX --root ROOT --request-sha256 INDEX_PIN
omp-fluent workflow replay INDEX --root ROOT --request-sha256 INDEX_PIN --plan-sha256 PLAN_PIN --output NEW_DIR
omp-fluent workflow verify INDEX --root ROOT --request-sha256 INDEX_PIN --plan-sha256 PLAN_PIN --output NEW_DIR --manifest-sha256 MANIFEST_PIN --require-numerical --require-experiment
```

`plan` 可列零到三个已冻结的瞬态 Run，输出 `missing_time_levels`。它检查计划，不承诺求解完成。完整重放要求三个时间步。输出目录的父目录应已存在，且输出必须位于根目录内、项目和台账外。报告位于 `review.md`，原始复审数据见 `evidence.json`、`window-1.csv` 至 `window-3.csv`，图件在 `figures/`。

默认退出码 0 表示所请求的计划、复算或复现操作成功。指定 `--require-numerical` 后，稳态质量、流动网格、时间步、相对 RMS 与长窗统计需全部通过。指定 `--require-experiment` 后，本工况须有首轮独立对照且在工程容差内。任一指定条件不满足，退出码为 2，保留 `requirements_met=false`。输入不全或回执失配会返回 `blocked`。程序不会激活 Grant、启动求解、清理 Run 或签发物理通过。

## 实验隔离

仅 `role=blind` 的索引可含 `trial`。其中 `plan` 和 `plan_sha256` 指向保管人事先固定的盲测登记，`case` 指定工况，`stations` 映射端口区名到测站摘要，`responses` 映射目标名到 `drop_pa:入口:出口` 或 `split:出口`。最小步长 Run 的物理摘要须匹配登记工况。各目标的 `definition_sha256` 用 `omp_platform.studies.workflow.digest` 计算，输入对象包括下列字段。

|字段|绑定内容|
|---|---|
|method|`time_mean_of_port_metric_v1`|
|metric|上述响应键|
|station_sha256s|压降按入口、出口排列。分流比先列分子所在出口，再按区名列其余全部出口|
|protocol_sha256|保管人预先登记的测量协议摘要|
|snapshot_sha256|最小步长 Run 的快照文件摘要|

未显式揭盲时只输出首轮候选预测。拟比较时，在新的输出目录中使用 `--ledger FIRST --ledger-sha256 FIRST_PIN --release REFERENCE`。首轮预测须与从当前数据推导的响应及回执逐项相符，完整首轮台账、测站隔离、文件承诺检查仍由原盲测逻辑执行。校验摘要无法证明保管顺序，须由独立保管人控制登记、提交及揭盲顺序。复测仍通过独立盲测工具单列。测压环、Pitot 平面和点速度与端面统计口径不同，不能用端面数据替代。两套已知管网不进入独立评分。

## 原始档案回放

|指标|管网 B|管网 C|
|---|---:|---:|
|达到稳态停止条件|0/3|1/3|
|最大稳态质量不平衡|0.117926%|0.000605209%|
|通过流动网格判据|0/12|0/8|
|时间步组请求核数|4、4、4|1、1、1|
|均值最大相对差|0.02539%|0.009585%|
|RMS 最大相对差|3.10927%|27.0700%|
|每个步长的回流警告批次|86/86|0/54|
|长窗、独立实验和物理验收|未达到|未达到|

B 中档稳态守恒超限。C 只有中档达到稳态停止条件，仍有流动警告。两组的稳态核数组合均为 1、4、4。两份报告可复现，要求数值与独立实验均合格时，两个命令均按预期退出 2。每组重建 36 个清单内文件。8 张独立图的彩色与灰度版本均已目检，96 个作图数据点逐项核对。另按导出时刻和原值用梯形积分、分块边界线性插值及直接逐滞后相乘复核了 3,618 个值、72 组统计量、300 个分块与 120 组相关性结果。详见[复审回执](phase12-network-receipt.json)。

## 回归记录

82 项专项测试通过。另用实际归档执行 7 项反例，摘要不符、路径越界、任务不匹配、重复成员、混用两组管网、盲测未登记和在计划阶段请求揭盲均被拦截。

本地 Suite A 五项门禁通过。854 项单元测试中 853 项直接通过，唯一跳过的 `tests.test_p6_viz_and_demos.TestP6VizAndDemos.test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 与 9 案离线演示重复。关闭跳过开关后单独复跑通过。回执另列专项测试、全量测试、独立复测及两页中文校样的摘要。
