"""Suite B-mini: compact 6-case Fluent 24.2 SP0 regression smoke harness aligned 1:1 with official demos.

Covers the real solver behaviors that fake-backend unit tests cannot exercise:
1. Multi-core (2 cores) preview_sha256 parity (`01-mixing-elbow` / v2)
2. Declarative translational periodicity + 14-region CHT (`02-conjugate-heat-transfer` / v3 L2 & L3)
3. Imported case `criterion_type='none'` -> `'absolute'` upgrade (`03-parametric-static-mixer` / v2)
4. 2D axisymmetric reacting combustion + `symmetry->axis` + `mm->m` scaling (`04-species-transport` / v2)
5. Conformal 5-zone `fluid-continuity` + `PorousMedium(laminar_zone=True)` + auto 2nd-order `k`/`epsilon` + v3 `convergence_dashboard` (`05-catalytic-converter` / v3)
6. Declarative 17-step Fault-Tolerant Meshing `mesh_then_solve` (`06-exhaust-system-ftm` / v2)

Default `--preflight` mode runs zero-license compilation & dry-run governance checks.
`--prepare <root>` freezes smoke projects and emits out-of-band human grant approval commands
(never self-approves Permission Grants).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for p in (str(ROOT), str(SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

from demo.pyfluent_cases import prepare_case_project, prepare_live_run
from omp_platform.project import check_project
from omp_platform.spec_identity import identity_fields


def build_smoke_suite(root: Path, *, mode: str) -> dict[str, Any]:
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}

    cases = [
        ("multicore_v2", "01-mixing-elbow", "smoke-01-multicore", "spec.json"),
        ("periodic_cht_l2_v3", "02-conjugate-heat-transfer", "smoke-02-cht-l2", "mesh_spec.json"),
        ("periodic_cht_l3_v3", "02-conjugate-heat-transfer", "smoke-02-cht-l3", "spec.json"),
        ("imported_case_numerics", "03-parametric-static-mixer", "smoke-03-numerics", "spec.json"),
        ("axisymmetric_combustion_v2", "04-species-transport", "smoke-04-combustion", "spec.json"),
        ("conformal_porous_ke_v3", "05-catalytic-converter", "smoke-05-porous-v3", "spec.json"),
        ("ftm_mesh_then_solve_v2", "06-exhaust-system-ftm", "smoke-06-ftm", "spec.json"),
    ]
    for key, case_id, slug, spec_file in cases:
        proj = prepare_case_project(root, case_id, slug=slug, spec_filename=spec_file)
        if key == "conformal_porous_ke_v3":
            raw = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            raw["solution"]["stages"][0].pop("discretization", None)
            raw["figures"] = ["convergence_dashboard"]
            (proj / "project.json").write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        checked = check_project(proj)
        if mode == "prepare":
            prep = prepare_live_run(proj, decision=f"Suite B-mini smoke: {key}", run_prefix="smoke-")
            results[key] = {"case_id": case_id, "spec": spec_file, "checked": checked, "prepared": prep}
        else:
            results[key] = {
                "case_id": case_id,
                "spec": spec_file,
                "route": checked["route"],
                "required_actions": checked["required_actions"],
                **identity_fields(checked),
            }

    return {"schema_version": 2, "suite": "B-mini", "mode": mode, "status": "PASS", "checks": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Suite B-mini 6-case Fluent 24.2 SP0 regression smoke.")
    parser.add_argument("--prepare", type=Path, help="Freeze live smoke runs under this directory (emits OOB approval commands).")
    args = parser.parse_args(argv)
    if args.prepare:
        out = build_smoke_suite(args.prepare, mode="prepare")
    else:
        with TemporaryDirectory() as tmp:
            out = build_smoke_suite(Path(tmp), mode="preflight")
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
