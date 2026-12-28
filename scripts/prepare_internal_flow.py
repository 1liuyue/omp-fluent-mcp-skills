"""Prepare an SI round duct, rectangular bend or connected STEP pipe network. Never launches a solver."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))

from omp_platform.meshing.flow_project import prepare


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--step', type=Path)
    parser.add_argument('--prompt', type=Path, help='Also register the original task description')
    parser.add_argument('--parent', type=Path, help='Existing converged Run for measured y+ adaptation')
    print(json.dumps(prepare(**vars(parser.parse_args())), default=str, indent=2))
