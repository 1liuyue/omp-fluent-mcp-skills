# OMP Fluent 独立演示算例库（`demo/`）

本目录与真实工程项目目录 `projects/` **完全隔离**，专用于能力演示与自动化验收。所有运行输出统一落盘至 `demo/.runs/`（已被 `.gitignore` 忽略）。

## Tier A：零许可离线体验（6 个案例，无需 Fluent）

一键运行全部 Tier A 离线演示：

```powershell
py -3.12 demo/run_tier_a.py
```

| 编号 | 目录 | 演示能力 |
| --- | --- | --- |
| A01 | `tier-a/01-step-geometry-audit` | STEP 只读审计、非 ASCII 检出（`PF-MESH-NONASCII-STEP`）与 ASCII 清洗副本 |
| A02 | `tier-a/02-mesh-quality-and-bbox` | 按工况 `MeshProfile` 质量门禁、负体积硬阻断与 `bbox_raw`/`coord_unit` 诚实报告 |
| A03 | `tier-a/03-offline-field-reduction` | 不截断 3D 矢量分量的先切片采样与分块 `finite_stats`（含 `NaN`/`Inf` 诚实统计） |
| A04 | `tier-a/04-gci-and-yplus-audit` | 互斥 5 区间 $y^+$ 核验、严格 $1 \le p \le 2$ GCI 计算与超界降级 `sensitivity_only` |
| A05 | `tier-a/05-pitfall-recall-flywheel` | L0/L1/L2 记忆召回、Fluent 24.2 SP0 踩坑正则匹配与隔离区蒸馏/晋级飞轮 |
| A06 | `tier-a/06-figure-audit-qc` | 9 套通用组合图配方、纯白/ROI 空白拦截、文本框碰撞检测与共享色标一致性审计 |

## Tier B：Fluent 实算核心验收案（v1.0，3 个案例）

需本机已安装 Ansys Fluent 24.2 SP0、通过 `omp-fluent profile verify` 且许可探针 `PROBE_PASS`：

- **依赖环境**：`ansys-fluent-core`（`[fluent]`）、`h5py`、`numpy`、`matplotlib`、`Pillow`（`pyvista` / `pvpython` / `gmsh` 为可选增强，缺失时诚实报 `unavailable`）。
- **快速自检 / 运行**：
  ```powershell
  # 零许可环境与参数预检
  python demo/run_tier_b.py --dry-run
  # 依赖就绪检查，不启动 Fluent，不把旧回执计作实算
  python demo/run_tier_b.py
  # 离线复核 B01/B02：校验 Case/Data 摘要，读取场并用历史通量回执重新计算守恒
  python demo/run_tier_b.py --verify-existing
  # 新建公开输入并提议两个隔离 Run 的 solve+qualify 授权，人工独立执行输出的 CLI 指令
  python demo/run_tier_b.py --prepare
  # 首次实测：按上一步输出的路径逐个执行（或用 --prepare-variant 生成改名/改密度变体）
  python demo/run_tier_b.py --live <run_dir>
  # 双案例实测门禁，未批准、无回执或物理指标越限都返回非零
  python scripts/verify_release_gates.py --suite B --mode live --run-dir <run_1> --run-dir <run_2>
  ```

| 编号 | 目录 | 物理验证目标 |
| --- | --- | --- |
| B01 | `tier-b/01-laminar-channel-exact` | 2D 平行板充分发展层流解析解 $u(y)=\frac{3}{2}\bar{U}[1-(2y/H)^2]$ 验证 |
| B02 | `tier-b/02-mixing-elbow-species` | 3D 混合弯管双组分稳态湍流、质量守恒与 `SV_Y` 离线 `h5py` 读取 |
| B03 | `tier-b/03-figures-suite` | 单图 + `geometry_locator_sections` / `multi_branch_shared_colorbar` 科研图组与溯源清单 |

> **v1.1 后续扩展规划**：`rotating-mrf`（旋转机械 MRF）与 `recovery-drill`（受控发散自动恢复演练）。
