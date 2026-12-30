"""Zero-license preflight of six public CaseGraph IR v4 projects and their mesh intents."""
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
        ("multicore_v4", "01-mixing-elbow", "smoke-01-multicore", "spec.json"),
        ("periodic_cht_l2_v4", "02-conjugate-heat-transfer", "smoke-02-cht-l2", "mesh_spec.json"),
        ("periodic_cht_l3_v4", "02-conjugate-heat-transfer", "smoke-02-cht-l3", "spec.json"),
        ("imported_case_numerics", "03-parametric-static-mixer", "smoke-03-numerics", "spec.json"),
        ("axisymmetric_combustion_v4", "04-species-transport", "smoke-04-combustion", "spec.json"),
        ("conformal_porous_ke_v4", "05-catalytic-converter", "smoke-05-porous-v4", "spec.json"),
        ("ftm_case_solve_v4", "06-exhaust-system-ftm", "smoke-06-ftm", "spec.json"),
    ]
    for key, case_id, slug, spec_file in cases:
        proj = prepare_case_project(root, case_id, slug=slug, spec_filename=spec_file)
        if key == "conformal_porous_ke_v4":
            raw = json.loads((proj / "project.json").read_bytes())
            if raw["execution"]["discretization"]["epsilon"] != "second-order-upwind":
                raise ValueError("missing second order turbulence scheme")
            raw["figures"] = [{"macro": "convergence_dashboard"}]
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
    parser.add_argument("--prepare", type=Path, help="Freeze and preview live smoke runs without executing them.")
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
