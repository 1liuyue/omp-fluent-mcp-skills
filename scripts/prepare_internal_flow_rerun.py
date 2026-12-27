"""Freeze three new steady Runs on the same verified grids with a larger iteration cap."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from omp_platform.meshing.network_rerun import prepare_network_rerun


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs=3, help="Frozen mesh Runs, coarse to fine")
    parser.add_argument("--native", type=Path, nargs=3, required=True, help="Matching mesh-check receipts")
    parser.add_argument("--output", type=Path, required=True, help="New study directory outside parent projects")
    parser.add_argument("--iterations", type=int, required=True)
    parser.add_argument("--prompt", type=Path, required=True, help="Study plan to register alongside original prompts")
    print(json.dumps(prepare_network_rerun(**vars(parser.parse_args())), indent=2, allow_nan=False))
