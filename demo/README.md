# Demo 独立演示域

所有演示算例严格与 `projects/` 隔离，临时运行产物一律写入 `demo/.runs/`（`.gitignore`）。

- `cases/tier-a-offline/`：零 Fluent、CI 必跑的 6 项离线验证算例（将于 P6 落位）。
- `cases/tier-b-live-viz/`：v1.0 核心实时/出图算例（`laminar-channel-exact`、`mixing-elbow-species`、`figures-suite`，将于 P6 落位）。
