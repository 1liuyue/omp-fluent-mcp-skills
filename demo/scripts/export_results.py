"""Export a demo run's derived snapshots into ``demo/results/`` portably.

The live run summary keeps absolute paths (evidence truth).  The committed
snapshot is a human-facing copy: every repo-local absolute path is rewritten
to a POSIX path relative to the repo root so the file is machine-independent.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "demo" / "results"
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def _portable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _portable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_portable(item) for item in value]
    if isinstance(value, str) and (_DRIVE.match(value) or value.startswith("/")):
        try:
            path = Path(value).resolve()
            if path.is_relative_to(ROOT):
                return path.relative_to(ROOT).as_posix()
        except (OSError, ValueError):
            pass
    return value


def export(run_dir: Path) -> list[Path]:
    run_dir = run_dir.expanduser().resolve()
    pairs = (
        ("simulation_summary.json", "stack_small_summary.json"),
        ("run_config.json", "stack_small_run_config.json"),
    )
    RESULTS.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for source_name, target_name in pairs:
        source = run_dir / "derived" / source_name
        data = json.loads(source.read_text(encoding="utf-8"))
        target = RESULTS / target_name
        target.write_text(
            json.dumps(_portable(data), indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="demo run directory to export")
    args = parser.parse_args(argv)
    for path in export(args.run_dir):
        print("[export]", path.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
