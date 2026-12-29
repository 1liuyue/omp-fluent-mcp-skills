# SP0：分清声明、主机实测、试算与许可

## 查当前主机，不借用其他维度或历史记录

- Fluent 24.2 SP0 的 `official_support=unsupported-below-sp05` 描述厂商支持，不能据此判断本机操作。`env_probe()` 看会话与后端，显式给 `config_path`、`profile_lock_path` 才查对应摘要；`api_discover(path="settings.setup.boundary_conditions.velocity_inlet.*.momentum")` 可查字段，不能证明本工况启用。
- 按冻结维度和模式查询，例如 `api_discover(capabilities=true, mode="solver", dimension=3)`。逐个所需操作核对 `state`、`available`、`evidence` 对应的 Run 和回读范围，不传 `verified`。只有匹配的 `verified_live` 才能称该操作实测。单项成功不代表整套物理模型、所有维度或区域组合通过。
- `omp-fluent profile verify` 核对锁；需要指定资格时加 `--require-operation <维度>:<操作>` 或 `--require-regional <签名>`，检查 `missing_operations` 或 `missing_regional`。构建、客户端、工具清单或锁漂移，停用旧资格，交主机维护重新验证；重生成锁本身不是实测。仅在维护任务中对明确指定的受控 Run 用 `profile qualify`（操作）或 `profile regress`（区域）回放。`--publish` 会写主机索引，不是普通复核。

## 预览未实测操作时

`declared_offline` 只说明声明存在。Python 依据真实操作、Profile 和执行绑定决定能否试算。明确的执行任务由 Runner 按范围自动准入，核对 `solve`、`qualify` 和其他必需动作。v2 整体 `solve_spec` 可能要已有试算区间才能预览，查 `context.qualification_grant`；v3 `regional_setup` 或区域 `solve_spec` 查 `context.unverified_operations`；有阶段要求再查 `stage_qualifications`。允许试算也要如实标注未实测项，不能直接晋升资格。

`operation_unavailable`、不匹配的回执、缺强制动作或宿主拒绝就停。零散补丁不能借整体试算放行；恢复要求同耦合、同松弛参数和值已实测。`qualify` 不替代 `recover`、编译 UDF 的独立控制或人工物理签核。

## 许可另判

能力矩阵的 `license_status=UNKNOWN` 不是签出失败。许可就绪只认功能签出 `PROBE_PASS`，保留 `HashMismatch` 原记录但不作许可门禁；反过来探针成功也不消除 Profile 漂移。仅实算范围内确有必要才用 `omp-fluent doctor --check-license --run-dir <run_dir>`，单列 `resource_usage`，失败转 `ansys-license-recovery`。只读、离线或干跑不探测签出。

若出现版本相关报错，先按[记忆查询](memory-flywheel.md)查脱敏错误：Watertight 子任务和参数缓存、通量报告区名、离散格式回读、二维 `SV_Y` 分片或 Windows 转录编码。对照当前 SDK 和原始字节，不把旧卡中的私有 API 当作写入通道。
