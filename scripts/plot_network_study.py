"""Plot audited grid and port summaries as independent single-column figures."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from omp_platform.viz.network_plots import (
    digest, finish_figure, pressure_lines, print_entry, series_figure, setup_plot,
)


def render(studies, out, pressure):
    if not 1 <= len(studies) <= 3 or len({k for k,_,_ in studies})!=len(studies):
        raise ValueError("one_to_three_unique_studies_required")
    setup_plot(out)
    volumes, manifest = [], dict(inputs=[], figures={}, pressure=pressure, smoothing=False)
    for i,(label, mesh, study) in enumerate(studies, 1):
        grid, data = [json.loads(p.read_bytes()) for p in (mesh,study)]
        if (grid["scope"]!="mesh_preflight_only" or len(grid["levels"])!=3 or len(data["levels"])!=3
                or data["verdict"]!="EVIDENCE-COMPLETE"):
            raise ValueError("missing_grid_or_time_evidence")
        manifest["inputs"].append(dict(label=label, grid=digest(mesh), study=digest(study)))
        volumes.append((label, [r["h_m"]*1000 for r in grid["levels"]],
                        [r["volume_relative_error"]*100 for r in grid["levels"]]))
        lines = pressure_lines(data["levels"], pressure)
        name = "pressure-"+str(i)
        manifest["figures"][name] = series_figure(out, name, lines, "Time block", "Pressure drop RMS (Pa)", True)
    manifest["figures"]["volume"] = series_figure(out, "volume", volumes, "Grid spacing, h (mm)",
                                                  "Relative volume error (%)")
    (out/"manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", nargs=3, action="append", required=True, metavar=("LABEL","GRID","STATS"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pressure", required=True, help="drop_pa:<inlet>:<outlet>")
    args = parser.parse_args()
    if not args.pressure.startswith("drop_pa:"):
        parser.error("Expected a pressure-drop key")
    render([(k,Path(g),Path(s)) for k,g,s in args.study], args.out, args.pressure)
