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
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ["continuity", "x-velocity", "y-velocity", "z-velocity", "k", "epsilon"]
HEADER = re.compile(r"^\s*iter\s+continuity\s+x-velocity", re.M)
ROW = re.compile(r"^\s*(\d+)\s+" + r"\s+".join([r"([-+0-9.]+e[-+]\d+)"] * 6) + r"\s", re.M)
CLIP = re.compile(r"turbulent viscosity limited to viscosity ratio of ([\d.e+]+) in (\d+) cells")


def parse(path):
    text = path.read_bytes().decode("latin-1")
    if not HEADER.search(text):
        return None
    rows = []
    for match in ROW.finditer(text):
        iteration = int(match.group(1))
        values = [float(match.group(i)) for i in range(2, 8)]
        rows.append(dict(iteration=iteration, **dict(zip(FIELDS, values))))
    clips = [(float(a), int(b)) for a, b in CLIP.findall(text)]
    return rows, clips


def summarise(rows, clips):
    tail = rows[-50:] if len(rows) >= 50 else rows
    summary = {"iterations_parsed": len(rows), "final": rows[-1] if rows else None,
               "turbulence_clipping_events": len(clips),
               "max_clipped_cells": max((c for _, c in clips), default=0)}
    for field in FIELDS:
        series = [row[field] for row in tail]
        summary[f"{field}_min_last50"] = min(series) if series else None
        summary[f"{field}_non_increasing_last50"] = all(
            series[i] <= series[i - 1] * 1.05 for i in range(1, len(series))) if len(series) > 1 else None
    final = rows[-1] if rows else {}
    summary["continuity_below_1e-3"] = bool(final.get("continuity", 1) < 1e-3)
    summary["all_fields_below_1e-3"] = all(final.get(f, 1) < 1e-3 for f in FIELDS)
    return summary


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
