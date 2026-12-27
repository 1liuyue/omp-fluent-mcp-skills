"""Report implemented v2 capabilities, cold replay, live readback and independent validation."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from omp_platform.eval.qualification import qualification_report
from pyfluent_mcp_compat.profile import DEFAULT_PROFILE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--dimension", type=int, required=True, choices=(2, 3))
    parser.add_argument("--delegated", action="store_true", help="Include explicitly delegated oob-cli evidence")
    args = parser.parse_args()
    result = qualification_report(DEFAULT_PROFILE, args.runs, dimension=args.dimension, delegated=args.delegated)
    print(json.dumps(result, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
