"""Audit a pinned CFD holdout plan, optionally followed by a frozen ledger and explicit releases."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from omp_platform.eval.holdout import assess_holdout
from omp_platform.verdicts import Verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--ledger-sha256")
    parser.add_argument("--retests", type=Path)
    parser.add_argument("--retest-sha256")
    parser.add_argument("--reveal", nargs=2, action="append", default=[], metavar=("CASE", "REFERENCE"))
    args = parser.parse_args()
    if len(dict(args.reveal)) != len(args.reveal):
        parser.error("Duplicate reference release")
    try:
        result = assess_holdout(args.plan, args.plan_sha256, ledger_file=args.ledger,
                                ledger_sha256=args.ledger_sha256, revealed=dict(args.reveal),
                                retest_file=args.retests, retest_sha256=args.retest_sha256)
    except (ValueError, OSError) as exc:
        # Never echo validation inputs from an unverified reference.
        print(json.dumps(dict(status="rejected", error=type(exc).__name__, physical_verdict=Verdict.UNKNOWN.value)))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
