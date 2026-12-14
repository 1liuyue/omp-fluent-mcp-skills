"""Rebuild projects/<slug>/runs/INDEX.md from existing run directories."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.run_index import rebuild_run_index  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild the human run index for one project.")
    parser.add_argument("runs_dir", type=Path, help="projects/<slug>/runs directory")
    args = parser.parse_args(argv)
    try:
        path = rebuild_run_index(args.runs_dir)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": "ok", "index": str(path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
