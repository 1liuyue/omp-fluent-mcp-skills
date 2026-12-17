"""CLI wrapper for normalizing solver flux/report-definition artifacts into metrics_bus.json."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MCP_COMPAT_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(MCP_COMPAT_SRC) not in sys.path:
    sys.path.insert(0, str(MCP_COMPAT_SRC))

from pyfluent_mcp_compat.metrics_bus import (  # noqa: E402
    build_metrics_bundle,
    from_boundary_flux_receipt,
    normalize_report_definition_result,
    parse_flux_report_file,
    write_metrics_bus,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build structured double-precision metrics_bus.json.")
    parser.add_argument("--flux-file", type=Path, default=None, help="Fluent mass-flow file output path")
    parser.add_argument("--flux-receipt", type=Path, default=None, help="Saved compute_boundary_flux receipt JSON")
    parser.add_argument("--report-def-json", type=Path, default=None, help="Saved report_definitions.compute JSON")
    parser.add_argument("--metric-name", default="mass_flow", help="Metric name label")
    parser.add_argument("--units", default="kg/s", help="Units label for report-def JSON")
    parser.add_argument("--case-ref", default=None, help="Optional case/data identifier")
    parser.add_argument("--out", type=Path, default=None, help="Optional output metrics_bus.json path")
    args = parser.parse_args(argv)

    entries: list[dict[str, Any]] = []
    if args.flux_file is not None:
        entries.append(parse_flux_report_file(args.flux_file.resolve(), metric_name=args.metric_name))
    if args.flux_receipt is not None:
        receipt = json.loads(args.flux_receipt.resolve().read_text(encoding="utf-8"))
        entries.append(from_boundary_flux_receipt(receipt, metric_name=args.metric_name))
    if args.report_def_json is not None:
        raw_def = json.loads(args.report_def_json.resolve().read_text(encoding="utf-8"))
        entries.append(
            normalize_report_definition_result(raw_def, metric_name=args.metric_name, units=args.units)
        )

    if not entries:
        parser.error("provide at least one of --flux-file, --flux-receipt, or --report-def-json")

    bundle = build_metrics_bundle(entries, case_ref=args.case_ref)
    if args.out is not None:
        write_metrics_bus(bundle, args.out)
    print(json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0 if bundle["finite_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
