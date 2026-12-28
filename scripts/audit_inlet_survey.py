"""Recompute a pinned inlet survey from the two authorized worksheets, without loading any scoring data."""
import argparse
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from omp_platform.eval.inlet_survey import audit_inlet
from omp_platform.verdicts import Verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--workbook", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit_inlet(args.plan, args.plan_sha256, args.source, args.protocol, args.workbook)
    except (KeyError, TypeError, ValueError, OSError, ArithmeticError, ParseError, BadZipFile, RuntimeError) as exc:
        print(json.dumps(dict(status="rejected", error=type(exc).__name__, physical_verdict=Verdict.UNKNOWN.value)))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
