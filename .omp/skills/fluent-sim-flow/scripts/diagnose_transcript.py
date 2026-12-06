"""Portable Fluent transcript parser and structured error locator (stdlib only).

Reads Fluent transcript files using GBK by default (with UTF-8 fallback),
dynamically parses arbitrary residual tables across 2D/3D and turbulence/energy
models, and extracts structured failure signatures mapped to recovery rows.

Usage:
    python diagnose_transcript.py <transcript.trn> [--out PATH] [--csv PATH] [--encoding gbk]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

HEADER_RE = re.compile(r"^\s*iter\s+(?P<cols>.+?)\s*$", re.IGNORECASE)
NUM_RE = re.compile(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?$")

AMG_DIV_RE = re.compile(r"divergence\s+detected\s+in\s+amg\s+solver(?:\s*:\s*([^\r\n]+))?", re.IGNORECASE)
FPE_RE = re.compile(r"(?:floating\s+point\s+exception|error:\s*floating\s+point)", re.IGNORECASE)
NEG_VOL_RE = re.compile(r"negative\s+cell\s+volume", re.IGNORECASE)
REVERSED_RE = re.compile(r"reversed\s+flow\s+in\s+(\d+)\s+faces?\s+on\s+([^\r\n.;]+)", re.IGNORECASE)
CLIP_RE = re.compile(
    r"turbulent\s+viscosity\s+limited\s+to\s+viscosity\s+ratio\s+of\s+"
    r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s+in\s+(\d+)\s+cells?",
    re.IGNORECASE,
)
PM_BOUNDARIES_RE = re.compile(r"pm/boundaries", re.IGNORECASE)
UNBOUND_RE = re.compile(r"unbound\s+variable", re.IGNORECASE)
LICENSE_RE = re.compile(
    r"(?:ansys\s+license\s+manager\s+error|failover\s+feature|"
    r"licensed\s+number\s+of\s+users\s+already\s+reached|no\s+such\s+feature\s+exists|"
    r"unexpected\s+license\s+problem|shared_web_license_server)",
    re.IGNORECASE,
)
STAIR_STEP_RE = re.compile(r"stair-?stepping.*?(\d+)\s+locations?", re.IGNORECASE)
BOI_LABELS_RE = re.compile(
    r"failed\s+to\s+update\s+task\s+[\"']Create Local Refinement Regions[\"'][^\r\n]*Labels",
    re.IGNORECASE,
)
TASK_FAIL_RE = re.compile(r"failed\s+to\s+update\s+task\s+[\"']([^\"']+)[\"']", re.IGNORECASE)


def decode_transcript(path: Path, preferred: str = "gbk") -> tuple[str, str]:
    raw = path.read_bytes()
    for enc in (preferred, "utf-8"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode(preferred, errors="replace"), f"{preferred}+replace"


def parse_residuals(text: str) -> tuple[list[str], list[dict[str, Any]]]:
    fields: list[str] = []
    rows: list[dict[str, Any]] = []
    seen_fields: list[str] = []

    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            cols: list[str] = []
            for tok in header.group("cols").split():
                low = tok.lower()
                if low in {"time/iter", "time", "iter"}:
                    break
                cols.append(tok)
            if cols:
                fields = cols
                for name in cols:
                    if name not in seen_fields:
                        seen_fields.append(name)
            continue
        if not fields:
            continue
        parts = line.split()
        if len(parts) < 1 + len(fields) or not parts[0].isdigit():
            continue
        tokens = parts[1 : 1 + len(fields)]
        if not all(NUM_RE.match(tok) for tok in tokens):
            continue
        try:
            vals = [float(tok) for tok in tokens]
        except ValueError:
            continue
        row: dict[str, Any] = {"iteration": int(parts[0])}
        for col, val in zip(fields, vals):
            row[col] = val if math.isfinite(val) else None
        rows.append(row)
    return seen_fields, rows


def extract_signatures(text: str) -> list[dict[str, Any]]:
    sigs: list[dict[str, Any]] = []

    def _add(code: str, severity: str, count: int, recovery_ref: str,
             entities: list[str] | None = None, **extra: Any) -> None:
        sigs.append({"code": code, "severity": severity, "count": count,
                     "entities": entities or [], **extra, "recovery_ref": recovery_ref})

    if amg := AMG_DIV_RE.findall(text):
        _add("divergence_amg", "blocker", len(amg),
             "references/recovery.md#divergence-or-non-finite-field",
             sorted({m.strip() for m in amg if m.strip()}))
    if fpe := FPE_RE.findall(text):
        _add("floating_point_exception", "blocker", len(fpe),
             "references/recovery.md#divergence-or-non-finite-field")
    if neg := NEG_VOL_RE.findall(text):
        _add("negative_cell_volume", "blocker", len(neg),
             "references/recovery.md#invalid-mesh-or-topology")
    if PM_BOUNDARIES_RE.search(text) and UNBOUND_RE.search(text):
        _add("unbound_pm_boundaries", "major", len(PM_BOUNDARIES_RE.findall(text)),
             "references/gates.md#conservation", ["pm/boundaries"],
             hint="Omit inactive physics= on results.report.fluxes.* or use compute_boundary_flux.")
    if lic := LICENSE_RE.findall(text):
        _add("license_checkout_failed", "blocker", len(lic), "references/license-recovery.md")
    if rev := REVERSED_RE.findall(text):
        _add("reversed_flow", "major", len(rev),
             "references/recovery.md#reversed-flow",
             sorted({z.strip() for _, z in rev if z.strip()}),
             max_faces=max(int(n) for n, _ in rev))
    if clip := CLIP_RE.findall(text):
        _add("turbulence_clipping", "major", len(clip),
             "references/recovery.md#turbulence-clipping",
             max_cells=max(int(c) for _, c in clip),
             max_ratio=max(float(r) for r, _ in clip))
    if boi_labels := BOI_LABELS_RE.findall(text):
        _add("meshing_boi_missing_labels", "blocker", len(boi_labels),
             "references/recovery.md#meshing-workflow-and-boundary-layer",
             ["Create Local Refinement Regions"],
             hint="Set CreationMethod='Box' and SizeRelativeLength='Directly specify coordinates', then AddChildAndUpdate().")
    elif task_fails := TASK_FAIL_RE.findall(text):
        _add("meshing_task_failed", "major", len(task_fails),
             "references/recovery.md#meshing-workflow-and-boundary-layer",
             sorted({t.strip() for t in task_fails if t.strip()}))
    if stair := STAIR_STEP_RE.findall(text):
        max_loc = max(int(n) for n in stair)
        if max_loc > 0:
            _add("boundary_layer_stair_stepping", "minor", len(stair),
                 "references/recovery.md#meshing-workflow-and-boundary-layer",
                 max_locations=max_loc)
    return sigs


def diagnose(path: Path, *, encoding: str = "gbk") -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    text, enc_used = decode_transcript(path, preferred=encoding)
    fields, rows = parse_residuals(text)
    signatures = extract_signatures(text)

    tail = rows[-50:] if len(rows) >= 50 else rows
    trends: dict[str, dict[str, Any]] = {}
    stalled: list[str] = []
    non_finite_seen = False

    for field in fields:
        series = [row[field] for row in tail if field in row]
        if any(v is None for v in series):
            non_finite_seen = True
        finite = [float(v) for v in series if v is not None]
        if not finite:
            trends[field] = {"final": None, "min_last50": None, "non_increasing_last50": None}
            continue
        non_inc = (
            all(finite[i] <= finite[i - 1] * 1.05 for i in range(1, len(finite)))
            if len(finite) > 1
            else None
        )
        # Heuristic stall detection: >=20 tail rows and last value did not drop by >5% vs tail start while >1e-4
        stall = bool(len(finite) >= 20 and finite[-1] > 1e-4 and finite[-1] >= finite[0] * 0.95)
        if stall:
            stalled.append(field)
        trends[field] = {
            "final": finite[-1],
            "min_last50": min(finite),
            "max_last50": max(finite),
            "non_increasing_last50": non_inc,
            "stall_hint": stall,
        }

    if non_finite_seen:
        signatures.append(
            {
                "code": "non_finite_residual",
                "severity": "blocker",
                "count": 1,
                "entities": [],
                "recovery_ref": "references/recovery.md#divergence-or-non-finite-field",
            }
        )

    summary = {
        "schema_version": 1,
        "tool": "diagnose_transcript.py",
        "transcript": str(path),
        "encoding_used": enc_used,
        "source": "recovered from solver transcript; not a live monitor",
        "residual_fields": fields,
        "iterations_parsed": len(rows),
        "first_iteration": rows[0]["iteration"] if rows else None,
        "last_iteration": rows[-1]["iteration"] if rows else None,
        "final": rows[-1] if rows else None,
        "trends": trends,
        "stall_detected": bool(stalled),
        "stalled_fields": stalled,
        "signatures": signatures,
        "suggested_recovery_rows": sorted({s["recovery_ref"] for s in signatures}),
    }
    return summary, fields, rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse a Fluent transcript and locate structured solver faults.")
    parser.add_argument("transcript", type=Path, help="path to transcript (.trn) file")
    parser.add_argument("--out", type=Path, default=None, help="optional JSON output path")
    parser.add_argument("--csv", type=Path, default=None, help="optional residual CSV output path")
    parser.add_argument("--encoding", default="gbk", help="preferred decoding (default: gbk)")
    args = parser.parse_args(argv)

    path = args.transcript.expanduser().resolve()
    if not path.is_file():
        print(json.dumps({"status": "error", "message": f"transcript not found: {path}"}), file=sys.stderr)
        return 2

    summary, fields, rows = diagnose(path, encoding=args.encoding)
    if args.csv and rows:
        csv_path = args.csv.expanduser().resolve()
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=["iteration", *fields])
            writer.writeheader()
            writer.writerows(rows)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    if args.out:
        out_path = args.out.expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
