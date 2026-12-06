"""Recover residual history from a Fluent transcript (.trn). No solver needed.

Fluent writes the residual table to its transcript as fixed-width columns:

    iter  continuity  x-velocity  y-velocity  z-velocity      k     epsilon   time/iter
       1  1.0000e+00  1.0701e-03 ...

The solver-side recorder in this project wrote empty residual dicts, so the
transcript is the only surviving evidence. This parser reconstructs it and
reports the G4 checks (level, last-50 behaviour, turbulence clipping events).
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.transcript_core import (  # noqa: E402
    RESIDUAL_HEADER_RE as HEADER,
    RESIDUAL_ROW_RE as ROW,
    STANDARD_RESIDUAL_FIELDS as FIELDS,
    TURB_CLIP_RE as CLIP,
    parse_residual_table as parse,
    summarise_residuals as summarise,
)


def main():
    if len(sys.argv) < 2:
        print("usage: parse_transcript.py <transcript.trn> [run_dir]")
        return 2
    transcript = Path(sys.argv[1]).resolve()
    run = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else transcript.parent
    parsed = parse(transcript)
    if parsed is None:
        print("no residual table found")
        return 1
    rows, clips = parsed
    summary = summarise(rows, clips)
    summary["transcript"] = str(transcript)
    summary["source"] = "recovered from Fluent transcript; not a live monitor"
    target = run / "post"
    target.mkdir(parents=True, exist_ok=True)
    with (target / "residuals_from_transcript.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=["iteration"] + FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    (target / "residuals_from_transcript.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
