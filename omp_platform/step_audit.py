"""L1 STEP Geometry Pre-flight Audit & Non-Destructive ASCII Cleaner.

Audits ISO-10303-21 STEP files before Fluent Meshing import:
- Header/footer structural integrity
- Non-ASCII byte detection (common Fluent Meshing import failure cause on Windows)
- Length unit detection (METRE / MILLI / INCH)
- Topology entity inventory (MANIFOLD_SOLID_BREP, CLOSED_SHELL, OPEN_SHELL, ADVANCED_FACE)
- Non-destructive ASCII sanitization to a new output path
"""
from __future__ import annotations

import hashlib
import re
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .verdicts import EVIDENCE_COMPLETE, FAIL

_ENTITY_RE = re.compile(r"#(\d+)\s*=\s*([A-Z0-9_]+)\s*\(")
_SCHEMA_RE = re.compile(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", re.IGNORECASE)
_SI_UNIT_RE = re.compile(r"SI_UNIT\s*\(\s*(\.[A-Z]+\.|\$)\s*,\s*\.METRE\.\s*\)", re.IGNORECASE)
_NON_ASCII_RUN_RE = re.compile(rb"[\x80-\xff]+")


@dataclass
class StepAuditReport:
    path: str
    size_bytes: int
    sha256: str
    has_iso_header: bool
    has_iso_footer: bool
    schema: str | None
    detected_length_units: list[str]
    non_ascii_line_count: int
    non_ascii_sample_lines: list[int]
    entity_count: int
    topology_counts: dict[str, int]
    watertight_hint: str  # "SOLID_CLOSED" | "OPEN_SHELL_RISK" | "NO_SOLID_FOUND"
    issues: list[str]
    verdict: str  # "EVIDENCE-COMPLETE" | "WARN" | "FAIL"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def audit_step_file(path: str | Path) -> StepAuditReport:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"STEP file not found: {src}")

    raw = src.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    size_bytes = len(raw)

    non_ascii_lines: list[int] = []
    for lineno, raw_line in enumerate(raw.splitlines(), start=1):
        try:
            raw_line.decode("ascii")
        except UnicodeDecodeError:
            non_ascii_lines.append(lineno)

    text = raw.decode("utf-8", errors="replace")
    has_header = "ISO-10303-21;" in text[:512]
    has_footer = "END-ISO-10303-21;" in text[-512:]

    schema_match = _SCHEMA_RE.search(text[:4096])
    schema = schema_match.group(1) if schema_match else None

    units: list[str] = []
    for m in _SI_UNIT_RE.finditer(text):
        prefix = m.group(1)
        units.append("METRE" if prefix == "$" else f"{prefix.strip('.')}_METRE")
    units = sorted(set(units))

    topo_keys = (
        "MANIFOLD_SOLID_BREP",
        "BREP_WITH_VOIDS",
        "CLOSED_SHELL",
        "OPEN_SHELL",
        "ADVANCED_FACE",
        "SHELL_BASED_SURFACE_MODEL",
    )
    topo_counts = {k: 0 for k in topo_keys}
    entity_count = 0
    for m in _ENTITY_RE.finditer(text):
        entity_count += 1
        etype = m.group(2)
        if etype in topo_counts:
            topo_counts[etype] += 1

    issues: list[str] = []
    if not has_header or not has_footer:
        issues.append("Missing ISO-10303-21 header or END-ISO-10303-21 footer (truncated STEP file).")
    if non_ascii_lines:
        issues.append(
            f"Found {len(non_ascii_lines)} non-ASCII lines (e.g. {non_ascii_lines[:5]}); "
            "run clean_step_ascii() before Fluent Meshing import."
        )
    if topo_counts["OPEN_SHELL"] > 0 or topo_counts["SHELL_BASED_SURFACE_MODEL"] > 0:
        watertight_hint = "OPEN_SHELL_RISK"
        issues.append(
            f"Detected OPEN_SHELL={topo_counts['OPEN_SHELL']}, "
            f"SHELL_BASED_SURFACE_MODEL={topo_counts['SHELL_BASED_SURFACE_MODEL']}: verify watertightness."
        )
    elif topo_counts["MANIFOLD_SOLID_BREP"] > 0 or topo_counts["CLOSED_SHELL"] > 0:
        watertight_hint = "SOLID_CLOSED"
    else:
        watertight_hint = "NO_SOLID_FOUND"
        issues.append("No MANIFOLD_SOLID_BREP or CLOSED_SHELL found; check CAD export settings.")

    if not units:
        issues.append("No SI_UNIT(..., .METRE.) declaration found; verify CAD units on import.")

    if not has_header or not has_footer or entity_count == 0:
        verdict = FAIL
    elif issues:
        verdict = "WARN"
    else:
        verdict = EVIDENCE_COMPLETE

    return StepAuditReport(
        path=str(src),
        size_bytes=size_bytes,
        sha256=sha256,
        has_iso_header=has_header,
        has_iso_footer=has_footer,
        schema=schema,
        detected_length_units=units,
        non_ascii_line_count=len(non_ascii_lines),
        non_ascii_sample_lines=non_ascii_lines[:10],
        entity_count=entity_count,
        topology_counts=topo_counts,
        watertight_hint=watertight_hint,
        issues=issues,
        verdict=verdict,
    )


def clean_step_ascii(src: str | Path, dst: str | Path) -> dict[str, Any]:
    """Write an ASCII-safe copy of a STEP file without touching the read-only source."""
    src_path = Path(src).expanduser().resolve()
    dst_path = Path(dst).expanduser().resolve()
    if src_path == dst_path:
        raise ValueError("Refusing to overwrite source STEP file; choose a distinct output path.")
    if not src_path.is_file():
        raise FileNotFoundError(f"STEP file not found: {src_path}")

    before = audit_step_file(src_path)
    raw = src_path.read_bytes()
    replaced_runs = 0
    replaced_bytes = 0

    def _replace_run(match: re.Match[bytes]) -> bytes:
        nonlocal replaced_runs, replaced_bytes
        chunk = match.group(0)
        replaced_runs += 1
        replaced_bytes += len(chunk)
        tag = f"u{zlib.crc32(chunk) & 0xFFFF:04x}"
        return tag.encode("ascii")

    cleaned_bytes = _NON_ASCII_RUN_RE.sub(_replace_run, raw)

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(cleaned_bytes)
    after = audit_step_file(dst_path)
    topology_match = before.topology_counts == after.topology_counts
    return {
        "source": str(src_path),
        "output": str(dst_path),
        "replaced_non_ascii_runs": replaced_runs,
        "replaced_non_ascii_bytes": replaced_bytes,
        "output_non_ascii_line_count": after.non_ascii_line_count,
        "output_verdict": after.verdict if topology_match else FAIL,
        "brep_manifest": {
            "source_sha256": before.sha256,
            "output_sha256": after.sha256,
            "topology_match": topology_match,
            "before_topology": before.topology_counts,
            "after_topology": after.topology_counts,
        },
    }
