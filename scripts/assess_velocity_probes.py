"""Read signed velocity components at explicit SI points of a verified steady SST mesh."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from omp_platform.post.velocity_probes import observe_velocity


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--native", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--solution", type=Path)
    parser.add_argument("--bend", action="store_true", help="Interpret the locked plan in rectangular bend coordinates")
    args = parser.parse_args()
    result = observe_velocity(args.run, args.native, args.plan, args.plan_sha256, solution=args.solution,
                              bend=args.bend)
    print(json.dumps(result, indent=2, allow_nan=False))
