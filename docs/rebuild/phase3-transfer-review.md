# 第三阶段复审 · 陌生文件与跨算例迁移

## 主线集成复核

2026-12-27 UTC。以下原始复审及机读回执保留当时的实现摘要与判定。集成时复核 A、B 两批 5 次尝试的逐行结果摘要、复测关联及 B 批两次封存评分，均与原记录相符。B07 缺少 Case 引用，仍计为未知，封存评分仍未通过。此次复核读取已有回执，未重新取得 19 对外部原文件。

主线把 9 个公开规格的 144 个重绑定变体纳入自动化测试。迁移工具在新回执中记录物理投影版本，检查逐项 ID、类型、分组及顺序，允许旧版未封存的首测记录关联复测。外部 CFF 只读检查要求文件自包含。合成样本与已经公开的答案只能用于回归。

## 原始复审

2026-12-26 UTC。工作区基线为 `67b99cc` 加当时的未提交改动。详见[可核对的回执](phase3-transfer-receipt.json)，其中保留外部样本清单、逐项输入哈希、判据、第三方读取结果、首测与复测记录、评分、发布门禁和安装包摘要。

**结论**　19 对外部 Case/Data 最终有 13 对通过指定字段检查、1 对只完成部分检查、5 对无法判定。第二批首测 6 对通过、1 对未知，整批未通过。可以确认对多相、分区和混合流固文件的处理能力有所提升。现有证据不足以证明陌生项目从几何建模到物理验收都能自主完成。

## 测试独立性与范围

输入来自 [Ansys example-data](https://github.com/ansys/example-data)，固定 [Git 树](https://api.github.com/repos/ansys/example-data/git/trees/f23145746df5a2711d5144bdcecf2bdca01bcdf4)。逐文件核对 Git LFS SHA-256 或 Git blob，另记本地 SHA-256。19 对均有不同的联合内容摘要，与上轮登记的 48 对历史输入无重复。压气机有版本及相邻步变体，两份排气系统文件的网格规模相同，弯管也有多个相关变体。不能据此推算 19 类独立工况的成功率。

首批在查看外部数据前冻结实现。第二批在首轮修复后冻结实现，在运行本项目评测器前，使用 [PyFluent 离线读取器](https://github.com/ansys/pyfluent/blob/main/doc/source/user_guide/offline/data_file.rst) 0.45.1 获取维度、内部 Case 引用、结果域和选定字段清单，并锁定答案摘要。外部发布方提供文件，测试者自行选样、执行和评分。没有独立保管人隔离输入或独立物理解答，仍未满足[真实盲测要求](general-cfd-automation-plan.md#L56)。

`fields_valid` 只代表所检查字段符合结构、覆盖和数值要求。对 14 对可读文件独立比对的字段范围为可用的 `SV_P/U/V/W/T/K/D/O/Y/VOF`。相数记录采用 Fluent 文件中的 `phase-*` 结果域数，包含混合域，不等于物理介质数。读取器的一致性不能证明数值解正确、物理收敛或可安全续算。

| 批次 | 通过指定字段 | 部分 | 未知 | 错配拒绝 |
| --- | ---: | ---: | ---: | ---: |
| A 首次，原实现 | 6 | 0 | 6 | 0 |
| A 修复后，原 12 对 | 7 | 1 | 4 | 0 |
| B 首次，修复后新增 7 对 | 6 | 0 | 1 | 0 |
| 最终实现，A 与 B 原样复测 | 13 | 1 | 5 | 0 |

- A 首次的 6 对中，T12 只检查了基础场。修复后检查了组分质量分数的有限性、上下界和逐单元总和。未绑定组分顺序，保留 `partial`。
- T05、T09 曾把不同域中同一网格的区域声明当作重复。修复后分别读到 3、4 个结果域，按全局单元 ID 对齐分片并检查体积分数闭合。体积分数、质量分数的范围容差为 1×10⁻⁸，求和容差为 1×10⁻⁶。B01 的独立涡旋文件也通过了这一流程。
- T03 的 `Origin` 和 T04 的 `Version` 不一致。T10、T11、B07 缺少 Case 引用。未从同名文件推断配对，也没有改写文件。外部数据没有明确引用其他 Case 的样本，错配拒绝另由合成反例覆盖。
- B07 在独立读取时已标为引用缺失。预登记要求单列未知。封存评分使用精确拒绝作为负对照，实际为 `unknown`，按评分规则计 1 个错误，0 次正确拒绝，0 次误放，`passed=false`。没有改答案或从分母移除。A 首次使用旧脚本，没有预封存答案，不能追补为封存盲测。
- A、B 的最终复测都关联上一轮回执。除耗时外，逐条结果与各自上一轮一致。首次记录没有被替换。

## 修复与回归

| 方面 | 核验行为 | 尚缺的证据 |
| --- | --- | --- |
| U1 绑定 | 2D、3D 和瞬态规格同步变更来源路径、哈希、区域 ID、名称与顺序，物理意图及阶段保持一致，绑定摘要变化 | 未跨主机实算 |
| U2 单位 | 米与毫米、非零 Pa 与 kPa 等价。未知单位和重复缩放按既有门禁阻断 | 未实测所有 CAD 导入器 |
| U3 成员 | 拒绝重复测量角色、未知排除项和角色与区域混淆。不同相可复用同一网格，同相冲突仍拒绝 | 未覆盖任意拓扑自动识别 |
| U4 坐标 | 复核力方向、力矩轴及中心、三个坐标面的方向与位置。拒绝 2D 面内力矩轴与混用的力和力矩参数。极端向量先缩放，正常量级保留原有摘要 | 未实际旋转整个网格、重力及坐标系求解 |
| U5 模型 | 比较无能量层流、热 RANS、组分 RANS 的残差方程与测量目标，并校验多相和组分文件 | 无外部误差容差或网格独立性证明 |
| U6 输入 | 区分网格、Case、配对文件和待建网格配方。仅编译 `build_mesh` 的任务计为 `mesh_required`。外部多相读取未授予单相续算资格 | 未启动 Fluent |
| U7 安装 | 新建虚拟环境只安装 wheel 与核心依赖，用隔离解释器运行 9 份公开规格和 19 对外部文件。拒绝加载仓库源码、脚本、私有项目和旧 Run，结果一致 | 仅本机 Windows 和 Python 3.12.10 |

另用固定随机种子 `126240` 对 9 个公开规格各构造 16 个变体，共 144 项。打乱边界顺序和名称，在 v2 中重排 Zone ID，同步更新组选择器，替换源路径和哈希，把特征长度换算为毫米。144 项全部保持物理意图与原判定，绑定摘要全部变化。原先被拦截的规格应继续拦截。这些是变体回归，不增加陌生样本数量。

9 份原始公开规格中，01、02、03、04、09 通过离线求解计划检查。06 需要建网格。05 和 07 的监控预算不足，08 缺少监控。原规格原样保留。跨算例正向测试另在 08 的内存副本中显式加入监控。未调整其他会话的实算配置。

上一阶段的 48 对已登记历史文件逐个核对原摘要，34 对指定字段通过、14 对部分可读。去重后 25 对通过、14 对部分可读，判定没有变化。按原哈希复核 44 份终解重载回执，26 份 `EVIDENCE-COMPLETE`、15 份 `UNKNOWN`、3 份 `FAIL`，整案判定和守恒判定没有变化。其余没有该哈希的归档及正在写入的 Run 不纳入本轮。未扫描新项目，未启动或关闭求解器，未激活授权、发布资格或签发物理通过。

## 全量复审

新增 24 项回归，涉及[封存与复测](../../tests/test_blind_transfer.py)、[外部文件](../../tests/test_external_cff_transfer.py)和[跨算例行为](../../tests/test_cross_case_transfer.py)。首次全量回归暴露两份旧规格因向量归一化舍入变化而出现摘要漂移。保留普通数值原有计算顺序后按旧基准复核，未重写物理摘要基准。

最终在 555 个文件的隔离快照上运行 `python scripts/verify_release_gates.py --suite A --workers 1`。此前三路、两路并行时，平面和区域网格测试分别触发可用内存保护，保留原有阈值后按单路重跑。最终 5 项门禁全部通过。共发现 537 项测试，535 项直接通过，2 项跳过。演示子测试由独立的 6 案例离线门禁覆盖，Windows 目录联接测试在工作区临时目录单独运行并通过。

`python scripts/verify_release_gates.py --suite B --mode probe` 返回 `READY_FOR_LICENSED_RUN`，仅记录主机可用性。没有将预检、已有回执或文件读取晋级为新的实机资格。

## 独立保管者如何复现

[评测入口](../../scripts/verify_transfer.py)支持公开回归和分离保管流程。下面的 `$Pin` 代表保管人单独传递并预先登记的摘要。清单每项仅有 `id`、`group`、`kind`、`path`，路径相对 `--root`。规格用 `spec`，Case/Data 用 `pair` 并指向 Data。保管人只把清单、输入、封存文件和独立登记的摘要交给评测方，答案留到评分时揭示。

```powershell
# 评测方先冻结实现
python scripts/verify_transfer.py freeze evidence/first

# 保管人在独立环境按事先确定的判据封存并登记输出的摘要
$Pin = python scripts/verify_transfer.py seal custody manifest.json --root inputs --answers answers.json

# 评测方
python scripts/verify_transfer.py run evidence/first manifest.json --root inputs --seal custody/seal.json --seal-sha256 $Pin

# 评分方在取得完整回执后揭示答案
python scripts/verify_transfer.py score evidence/first answers.json --seal-sha256 $Pin

# 修复后在同一个评测父目录下保留复测关联
python scripts/verify_transfer.py freeze evidence/retest
python scripts/verify_transfer.py run evidence/retest manifest.json --root inputs --seal custody/seal.json --seal-sha256 $Pin --retest-of evidence/first
python scripts/verify_transfer.py score evidence/retest answers.json --seal-sha256 $Pin
```

答案按 ID 映射。规格可指定 `"compiled"` 或 `"mesh_required"`，外部文件可指定 `{"dimension":3,"phase_count":1}`，必要时附 `unverified_fields`。负例要求 `{"reject":"精确原因"}`。未知不会记为正确拒绝，部分匹配不会计入完整通过。脚本在同一父目录内按封存样本集合独占登记首次尝试，能发现同名替换、结果截断、复测更换输入及部分重复送测。它无法验证保管人身份，也无法防止有权重写整份记录的人更换评测目录。实机盲测仍需外部独立保管、冻结容差与预算、绑定 Run 的带外授权和独立参考验收。
