"""Zero-license runner for all 6 Tier A offline demo cases (outputs strictly into demo/.runs/tier-a/)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.memory import MemoryStore
from omp_platform.meshing import evaluate_mesh_quality
from omp_platform.physics import audit_yplus, compute_gci
from omp_platform.post import finite_stats, sample_vector_rows
from omp_platform.viz import (
    audit_figure_manifest,
    check_image_content,
    check_shared_colorbar_consistency,
    check_text_bbox_collisions,
    render_figure_contract,
)

DEMO_DIR = ROOT / "demo"
RUNS_OUT = DEMO_DIR / ".runs" / "tier-a"


def run_all_tier_a() -> dict[str, Any]:
    RUNS_OUT.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}

    # A01: STEP geometry audit & ASCII cleaning
    a01_step = DEMO_DIR / "tier-a" / "01-step-geometry-audit" / "inputs" / "sample_duct.step"
    a01_clean = RUNS_OUT / "01-step-geometry-audit" / "sample_duct_ascii.step"
    raw_audit = audit_step_file(a01_step)
    clean_step_non_ascii(a01_step, a01_clean)
    clean_audit = audit_step_file(a01_clean)
    results["01-step-geometry-audit"] = {
        "raw_verdict": raw_audit["verdict"],
        "raw_pitfalls": raw_audit["pitfalls"],
        "cleaned_verdict": clean_audit["verdict"],
        "length_unit": clean_audit["length_unit"],
    }

    # A02: Mesh quality profile & negative volume hard block
    a02_cfg = json.loads((DEMO_DIR / "tier-a" / "02-mesh-quality-and-bbox" / "scenario.json").read_text(encoding="utf-8"))
    results["02-mesh-quality-and-bbox"] = {
        "healthy_mesh": evaluate_mesh_quality(a02_cfg["healthy_metrics"], profile=a02_cfg["profile"]),
        "negative_volume_mesh": evaluate_mesh_quality(a02_cfg["negative_volume_metrics"], profile=a02_cfg["profile"]),
    }

    # A03: Vector sampling & chunked finite stats
    vec = np.array([[1.0, 2.0, 3.0], [4.0, float("nan"), 6.0], [7.0, 8.0, 9.0]], dtype=np.float64)
    results["03-offline-field-reduction"] = {
        "vector_sample_limit_1": sample_vector_rows(vec, limit=1),
        "finite_stats": finite_stats(vec, chunk_size=2),
    }

    # A04: y+ bands & strict GCI
    a04_cfg = json.loads((DEMO_DIR / "tier-a" / "04-gci-and-yplus-audit" / "scenario.json").read_text(encoding="utf-8"))
    results["04-gci-and-yplus-audit"] = {
        "yplus": audit_yplus(a04_cfg["yplus_samples"], wall_treatment="low_re"),
        "gci_valid": compute_gci(**a04_cfg["gci_second_order"]),
        "gci_out_of_range": compute_gci(**a04_cfg["gci_high_order"]),
    }

    # A05: Memory L1 recall & pitfall lookup
    mem = MemoryStore(ROOT / "memory")
    results["05-pitfall-recall-flywheel"] = {
        "l1_yplus_hits": [item["id"] for item in mem.recall_l1(stage="L2", query="y+", top_k=3)],
        "pitfall_hits": [item["id"] for item in mem.recall_pitfalls(error_text="unbound variable pm/boundaries", top_k=2)],
    }

    # A06: Deterministic figure QC & manifest provenance
    a06_dir = RUNS_OUT / "06-figure-audit-qc"
    white_img = np.full((64, 64, 3), 255, dtype=np.uint8)
    grad_img = np.zeros((64, 64, 3), dtype=np.uint8)
    grad_img[:, :, 0] = np.linspace(0, 255, 64, dtype=np.uint8)[None, :]
    recipe_out = render_figure_contract(
        a06_dir,
        figure_id="demo_sections",
        template="geometry_locator_sections",
        backend="auto",
        panel_data=[[0.0, 5.0, 12.0], [1.0, 8.0, 15.0]],
    )
    results["06-figure-audit-qc"] = {
        "all_white_check": check_image_content(white_img),
        "gradient_check": check_image_content(grad_img),
        "collision_check": check_text_bbox_collisions(
            [
                {"label": "(a)", "x0": 10, "y0": 10, "x1": 40, "y1": 25},
                {"label": "title", "x0": 30, "y0": 15, "x1": 80, "y1": 35},
            ]
        ),
        "colorbar_clip_check": check_shared_colorbar_consistency([(0.0, 12.0), (1.0, 15.0)], (0.0, 12.0)),
        "colorbar_ok_check": check_shared_colorbar_consistency([(0.0, 12.0), (1.0, 15.0)], (0.0, 15.0)),
        "manifest_audit": audit_figure_manifest(recipe_out["manifest_path"]),
    }

    summary_path = RUNS_OUT / "tier_a_summary.json"
    summary_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"status": "ok", "summary_path": str(summary_path), "case_count": len(results), "results": results}


def main() -> int:
    out = run_all_tier_a()
    print(json.dumps({"status": out["status"], "case_count": out["case_count"], "summary_path": out["summary_path"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
