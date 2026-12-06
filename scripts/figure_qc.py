"""Check rendered figures against the declared print size and a 300 dpi floor.

NOTE: Frozen stack-legacy single-case DPI checker (see scripts/README.md).
New projects should use ``.omp/skills/fluent-sim-flow/scripts/figure_qc.py``
as the single authoritative figure QC entrypoint.

A figure is only "publication resolution" if the pixel width divided by the width
it will be printed at reaches the floor. Declaring ``dpi`` and ``inches`` in the
scene, then cropping tightly, means the effective dpi must be recomputed from the
final pixels rather than trusted from the render settings.

    python scripts/figure_qc.py --manifest runs/<run>/figures/stack-manifest.json \
        --receipt runs/<run>/figures/render-receipt.json --floor 300

Writes a JSON report next to the receipt and exits 1 when any figure is below the
floor. A clean ``status`` is ``EVIDENCE-COMPLETE``, not a figure-gate ``PASS``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image


def effective_dpi(pixels: int, inches: float) -> float:
    return pixels / inches if inches else 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--floor", type=float, default=300.0)
    parser.add_argument(
        "--tolerance",
        type=float,
        default=0.5,
        help="allow this many dpi below the floor for two-decimal print widths",
    )
    parser.add_argument("--report", default=None)
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    receipt = json.loads(Path(args.receipt).read_text(encoding="utf-8"))
    declared = {
        entry["scene"]["name"]: entry["scene"]
        for entry in manifest.get("scenes", [])
        if isinstance(entry.get("scene"), dict)
    }

    rows = []
    failures = []
    for figure in receipt.get("receipts", []):
        name = figure.get("scene")
        scene = declared.get(name, {})
        # ``inches`` is the render canvas; ``print_inches`` is the width the
        # cropped figure will occupy on the page. DPI is judged on the latter.
        inches = scene.get("print_inches") or scene.get("inches") or []
        if isinstance(inches, (list, tuple)) and len(inches) == 2:
            width_in: float | None = float(inches[0])
            height_in: float | None = float(inches[1])
        elif isinstance(inches, (int, float)):
            width_in = float(inches)
            raw_h = scene.get("print_height_inches")
            height_in = float(raw_h) if isinstance(raw_h, (int, float)) else None
        else:
            width_in = None
            height_in = None
        png = next(
            (Path(path) for path in figure.get("files", []) if str(path).lower().endswith(".png")),
            None,
        )
        if png is None or not png.is_file():
            failures.append({"scene": name, "reason": "no png in receipt"})
            continue
        with Image.open(png) as image:
            width, height = image.size
        dpi_h = effective_dpi(width, width_in) if width_in else None
        dpi_v = effective_dpi(height, height_in) if height_in else None
        ok = dpi_h is not None and dpi_h >= args.floor - args.tolerance
        declared_inches = (
            [width_in, height_in] if (width_in is not None and height_in is not None) else width_in
        )
        row = {
            "scene": name,
            "png": str(png),
            "pixels": [width, height],
            "declared_inches": declared_inches,
            "effective_dpi_horizontal": round(dpi_h, 1) if dpi_h else None,
            "effective_dpi_vertical": round(dpi_v, 1) if dpi_v else None,
            "floor": args.floor,
            "tolerance": args.tolerance,
            "pass": bool(ok),
        }
        rows.append(row)
        if not ok:
            failures.append({"scene": name, "reason": "below dpi floor", "row": row})

    report = {"floor": args.floor, "figures": rows, "failures": failures,
              "status": "EVIDENCE-COMPLETE" if not failures else "FAIL"}
    target = Path(args.report) if args.report else Path(args.receipt).with_name("figure-qc.json")
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
