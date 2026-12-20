# 物理模型选型与工程量级核算（`references/physics.md`）

1. **求解前强制量级核算**：调用 `physics_check(velocity_m_s=..., length_m=..., density_kg_m3=..., viscosity_pa_s=...)` 计算 $Re$、$Ma$、动压、首层网格高度 $h_0$ 与入口湍流量。
2. **可压缩性红线**：当 `compressible_warning=True`（$Ma \ge 0.3$）时，禁止沿用恒密度等温假设直接求解。
3. **冻结物理规格预检**：运行目录存在 `input/spec-snapshot.json` 时，`cfd_transaction` 自动核对质量流量与热负荷守恒，超差直接阻断并返回精确 `repairs`。
4. **按需查记忆**：调用 `memory_query(mode="l2", card_id="omp-public/selectors/turbulence-model-selector")`。
