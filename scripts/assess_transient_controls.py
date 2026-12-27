"""Compare verified same-step port histories under a single control change."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from omp_platform.post.transient_controls import compare_controls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--factor", required=True, choices=("cores", "residuals", "window"))
    parser.add_argument("--require-stability", action="store_true",
                        help="Exit 2 unless every paired mean and relative RMS meets the frozen limit")
    args = parser.parse_args()
    result = compare_controls(args.baseline, args.trial, factor=args.factor)
    print(json.dumps(result, indent=2, allow_nan=False))
    if args.require_stability and not all(
        effect[key]["within_limit"] for effect in result["comparisons"].values()
        for key in ("mean", "rms_relative")
    ):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
