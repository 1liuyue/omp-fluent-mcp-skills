# 03 · 本机 Fluent 24.2 SP0 实机配置与体检

[← 上一步：接入 AI 客户端与验收](02-connect-ai-client.md) · [返回安装指南总览](README.md) · [进入使用指南 →](../usage/README.md)

如果你只需要**离线复核已有结果或做论文出图**，可以跳过这一步。  
当你需要让 AI 驱动本机 **Windows Ansys Fluent 2024 R2（24.2.0 SP0）** 真正划网格和求解时，把下面的 Prompt 发给 AI 即可完成实机体检与档案锁定。

---

## 第一步：让 AI 体检本机 Fluent 环境与版本档案

```text
请帮我检查本机是否具备运行 OMP Fluent 实机求解的条件，目前只做体检和预览，不要启动真实求解。

请帮我核查以下内容并用通俗语言汇报：
1. 检查是否已安装连接 Fluent 所需的依赖，以及环境变量 AWP_ROOT242 是否指向本机 Ansys 24.2 安装根目录。
   如果未设置，请帮我搜索常见的 Ansys v242 安装路径，并先给我预览配置方案，等我确认后再写入用户配置。
2. 检查本机是否已有匹配的 Fluent 24.2 SP0 版本档案（profile）。如果尚未建档，请告诉我如何获取本机真实的 Build ID 并帮我完成首次建档与核验（绝不复制别人的档案）。
   若升级后档案提示 profile_hash_drift，请保留旧档，列出变化项，并规划重新建档和 SP0 实机复验。即使工具数量仍为 29 个，检索方式、恢复阶段和报告取舍等可选参数变化也会改变接口哈希。等我另行授权后再进行实机验证，不能把离线校验当作实机通过。
3. 查询当前平台在【三维 / 二维】模式下哪些求解操作已通过实机验证（verified_live），区分“已实测支持”和“仅离线声明”。
4. 告诉我如果现在要跑第一个公开实机算例，还缺什么前提条件。不要暴露任何许可服务器地址或敏感端口信息。
```

### 你应当了解的三条实机边界

- **目标版本**：当前实机自动求解面向 Windows 上的 **Ansys Fluent 2024 R2（24.2.0 SP0）**。
- **已验证物理范围**：优先面向已实测验证的**稳态、压力基、单流体**（含传热、非反应多组分/示踪剂）工况；瞬态、多相或化学反应流等高阶功能需先经 `api_discover` 核对实测状态，不能默认已自动打通。
- **许可唯一判据**：只有实际的功能签出探针返回 `PROBE_PASS`，才代表许可就绪。
- `doctor --check-license --run-dir <Run路径>` 会启动真实单核求解器并计费；仅无对应任务时省略 `--run-dir`。`product_version` 和 `build_id` 来自原生查询，不从 Profile 回填。Build 无法确认时不能据此建立实机身份。`UNKNOWN / exit` 表示退出条件未满足，不等于许可被拒；SDK 退出应答不能替代进程树退出证据。先按[退出核验说明](../usage/03-verify-recover-and-figures.md)处理，不能用重启探针代替核销。

---

## 第二步：如果本机 Fluent 许可报错怎么办？

如果体检或后续连接时遇到 `ansyslmd` 退出、`-95`、`Invalid host` 或无法签出许可，**不要手改系统文件或把许可端点粘贴进公开文档**，直接发送下面这段话让 AI 按 `ansys-license-recovery` 技能排障：

```text
我本机的 Fluent 无法正常签出许可，现象是【简要描述报错，不要粘贴服务器密钥或原始敏感端点】。
请使用 ansys-license-recovery 技能做只读诊断：
1. 排查是本机 FlexNet 服务未启动、ansyslmd 进程退出、端口冲突还是主机名解析异常。
2. 先向我说明故障根因和最小可逆恢复方案，等我同意后再执行最小修复。
3. 修复后运行带超时的 Fluent 功能签出探针，以返回 PROBE_PASS 作为唯一就绪判据（不设 HashMismatch 阻断门禁）。
4. 全程绝不把任何原始许可端点或敏感日志写入仓库文件。
```

> 想了解该技能的完整工作机制，请查看 [Skills · ansys-license-recovery](../skills/ansys-license-recovery.md)。

---

## 下一步做什么？

- **想先跑通一个公开小算例练手**：前往 [Demo 专属提示词库](../../demo/prompts/README.md)，复制「基础流场、传热与混合」类别下的 `01-mixing-elbow` 或 `03-parametric-static-mixer` 演练 Prompt。
- **准备直接算自己的工程项目**：前往 [使用指南](../usage/README.md)，按自然语言 5 步闭环推进你的第一个项目。

---

<details>
<summary>手动排障参考：Fluent 环境与版本档案核查命令</summary>

在仓库根目录的 PowerShell 中：

```powershell
$py = '.\.venv\Scripts\python.exe'
$cli = '.\.venv\Scripts\omp-fluent.exe'

& $cli doctor --json
$env:AWP_ROOT242
& $py demo/run_pyfluent_demos.py --offline
& $cli profile status

# 首次建档、更换本机构建版本或核实接口变化并备份旧档后执行：
$build = Read-Host '本机 24.2.0 SP0 的真实 Build ID'
& $cli profile generate --ansys-root $env:AWP_ROOT242 --build-id $build
& $cli profile verify
```

`profile verify` 默认仅裁决锁是否一致。`operation_evidence.verified` 按维度和操作列出实机 Run，空表不代表可求解。验收时用 `& $cli profile verify --require-operation 2:load_mesh --require-operation 3:verify_species` 指定实际所需操作；缺一项即返回非零。相同配置重复生成不改锁；锁、Build 或客户端改变后须重新实测，不能改写旧回执的哈希。

**多区域资格与普通操作分开核验。** `& $cli profile regress <Run路径> [其他Run路径...]` 只读回放已登记独立参考值的终解，不启动 Fluent。加 `--publish` 仅在本批全部通过时合并登记；空列表不允许发布。`& $cli profile regress` 重新检查全部已登记组合，失败或没有证据均返回非零。用 `& $cli profile verify --require-regional <完整signature>` 要求指定组合，可重复，并可与 `--require-operation` 并用。

计划登记区域资格时，提交前核实独立参考已冻结且原 Job 已在匹配主机上完成受控求解并具备完整冷重载回读证据。常规自主任务可在机器护栏与资源预算内直接试算，但不能以试算成功代替独立参考回放或区域资格。

`api_discover(capabilities=true, dimension=3, query="regional")` 的 `regional_qualifications.scopes` 列出当前可回放的实测范围与 Run ID。`operations` 仍描述通用操作，不因个别基准通过而扩大授权或覆盖范围。相同组合不等于任意几何都已验证。索引 `regional-evidence.json` 只保存本机路径、维度和回放摘要，不替代台账；移走原始 Run、改动终解或丢失原生质量报告会使对应资格失效。换主机或锁漂移后，先归档旧索引，再用新实测 Run 重新登记，不改写旧回执。

如需写入本机用户配置（默认 `%APPDATA%\omp-fluent\config.toml`），可先用 `& $cli config --dry-run --ansys-root $env:AWP_ROOT242` 预览，按需补充 `--freecad-exe` 与 `--pvpython` 路径。

</details>
