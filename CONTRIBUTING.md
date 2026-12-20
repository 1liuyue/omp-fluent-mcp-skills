# Contributing to OMP Fluent

1. Keep `src/`, `scripts/`, `skills/`, `memory/`, and figure templates **100% universal** — never hardcode project slugs, Windows absolute paths, UNC paths, license endpoints, or `server-info` files.
2. Import all verdict literals from `omp_platform.verdicts.Verdict` (never hardcode verdict strings in `src/`).
3. If you modify `src/pyfluent_mcp_compat/catalog.py`, run `py -3.12 scripts/check_tool_surface.py --sync` to update derived artifacts.
4. Before submitting a PR, ensure both commands exit 0:
   ```powershell
   py -3.12 scripts/check_all.py --group all
   git diff --check
   ```
