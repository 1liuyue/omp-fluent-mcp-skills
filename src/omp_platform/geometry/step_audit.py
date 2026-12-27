"""Streaming STEP geometry audit (units, entities, non-ASCII detection) and safe copy cleaner."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from omp_platform.store.run_store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

_ENTITY_TOKENS = (
    "MANIFOLD_SOLID_BREP",
    "BREP_WITH_VOIDS",
    "CLOSED_SHELL",
    "OPEN_SHELL",
    "ADVANCED_FACE",
)
_ENTITY = re.compile(r"\b(" + "|".join(_ENTITY_TOKENS) + r")\s*\(")
_SPECIAL = re.compile(r"/\*|\*/|'|;")


class _Records:
    """Read complete Part 21 statements, ignoring literals and comments across physical lines."""

    def __init__(self):
        self.parts = []
        self.comment = self.quoted = False
        self.literal = ""

    def _append(self, text):
        if self.quoted:
            # Only exact conversion-unit names can affect the audit.
            self.literal = (self.literal + text)[:16]
        elif not self.comment:
            self.parts.append(text)

    def feed(self, line):
        start = 0
        for token in _SPECIAL.finditer(line):
            self._append(line[start:token.start()])
            start = token.end()
            mark = token.group()
            if self.comment:
                if mark == "*/":
                    self.comment = False
            elif mark == "'":
                if self.quoted:
                    value = self.literal.upper()
                    self.parts.append("'" + (value if value in ("INCH", "FOOT") else "") + "'")
                    self.literal = ""
                self.quoted = not self.quoted
            elif self.quoted:
                self._append(mark)
            elif mark == "/*":
                self.comment = True
                self.parts.append(" ")
            elif mark == ";":
                yield "".join(self.parts).strip().upper()
                self.parts.clear()
            else:
                self.parts.append(mark)
        self._append(line[start:])

    def incomplete(self):
        return self.comment or self.quoted or bool("".join(self.parts).strip())


def _detect_units(text_chunk: str) -> list[str]:
    upper = text_chunk.upper()
    found: list[str] = []
    if re.search(r"\bSI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)", upper):
        found.append("mm")
    if re.search(r"\bSI_UNIT\s*\(\s*\.CENTI\.\s*,\s*\.METRE\.\s*\)", upper):
        found.append("cm")
    if re.search(r"\bSI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.\s*\)", upper):
        found.append("m")
    if re.search(r"\bCONVERSION_BASED_UNIT\s*\(\s*'INCH'\s*,", upper):
        found.append("inch")
    if re.search(r"\bCONVERSION_BASED_UNIT\s*\(\s*'FOOT'\s*,", upper):
        found.append("ft")
    return found


def _detect_unit(text_chunk: str) -> str | None:
    units = _detect_units(text_chunk)
    return units[0] if units else None


def audit_step_file(step_path: str | Path, *, max_non_ascii_samples: int = 10) -> dict[str, Any]:
    """Audit a STEP file read-only without mutating the source."""
    path = Path(step_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"STEP file not found: {path}")

    parsed = hashlib.sha256()
    file_size = path.stat().st_size
    has_iso_header = False
    detected_units: list[str] = []
    entity_counts = {tok: 0 for tok in _ENTITY_TOKENS}
    non_ascii_lines: list[dict[str, Any]] = []
    non_ascii_total = 0

    records = _Records()
    first = True
    with path.open("rb") as stream:
        for line_no, raw_line in enumerate(stream, start=1):
            parsed.update(raw_line)
            has_non_ascii = any(b >= 128 for b in raw_line)
            if has_non_ascii:
                non_ascii_total += 1
                if len(non_ascii_lines) < max_non_ascii_samples:
                    non_ascii_lines.append(
                        {
                            "line": line_no,
                            "preview": raw_line.decode("utf-8", errors="replace").strip()[:120],
                        }
                    )

            for record in records.feed(raw_line.decode("latin-1")):
                if first:
                    has_iso_header = record == "ISO-10303-21"
                    first = False
                if not re.match(r"^#\d+\s*=", record):
                    continue
                if "UNIT" in record:
                    for unit in _detect_units(record):
                        if unit not in detected_units:
                            detected_units.append(unit)
                for match in _ENTITY.finditer(record):
                    entity_counts[match[1]] += 1

    digest = parsed.hexdigest()
    if path.stat().st_size != file_size or sha256_file(path) != digest:
        raise ValueError("step_changed_during_audit")

    if len(detected_units) > 1:
        detected_unit = "mixed"
    elif len(detected_units) == 1:
        detected_unit = detected_units[0]
    else:
        detected_unit = "unknown"

    open_shell_only = (
        entity_counts.get("OPEN_SHELL", 0) > 0
        and entity_counts.get("MANIFOLD_SOLID_BREP", 0) == 0
        and entity_counts.get("CLOSED_SHELL", 0) == 0
    )

    pitfalls: list[str] = []
    if non_ascii_total > 0:
        pitfalls.append("PF-MESH-NONASCII-STEP")
    if entity_counts.get("BREP_WITH_VOIDS", 0) > 0:
        pitfalls.append("PF-MESH-BREP-VOIDS")
    if len(detected_units) > 1:
        pitfalls.append("PF-MESH-MIXED-UNITS")
    if open_shell_only:
        pitfalls.append("PF-MESH-OPEN-SHELL-ONLY")

    if file_size == 0:
        verdict = Verdict.FAIL
        reason = "empty_step_file"
    elif not has_iso_header:
        verdict = Verdict.FAIL
        reason = "missing_iso_10303_21_header"
    elif non_ascii_total > 0:
        verdict = Verdict.FAIL
        reason = "non_ascii_characters_detected"
    elif records.incomplete():
        verdict = Verdict.FAIL
        reason = "incomplete_step_record"
    elif len(detected_units) > 1:
        verdict = Verdict.FAIL
        reason = "mixed_length_units_detected"
    elif open_shell_only:
        verdict = Verdict.BLOCKED
        reason = "open_shell_only_no_solid_body"
    elif detected_unit == "unknown":
        verdict = Verdict.UNKNOWN
        reason = "unconfirmed_length_unit"
    else:
        verdict = MECHANICAL_MAX_VERDICT
        reason = "ok"

    return {
        "verdict": verdict.value,
        "reason": reason,
        "path_name": path.name,
        "size_bytes": file_size,
        "sha256": digest,
        "has_iso_10303_21_header": has_iso_header,
        "length_unit": detected_unit,
        "detected_units": detected_units,
        "entities": entity_counts,
        "non_ascii_line_count": non_ascii_total,
        "non_ascii_samples": non_ascii_lines,
        "pitfalls": pitfalls,
    }


def clean_step_non_ascii(src_path: str | Path, dst_path: str | Path) -> dict[str, Any]:
    """Write an ASCII-sanitized copy of a STEP file to dst_path without mutating src_path."""
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    if src == dst:
        raise ValueError("clean_step_non_ascii refuses to overwrite source STEP in-place")
    if any(part.casefold() == "inputs" for part in dst.parts):
        raise ValueError("immutable_inputs")
    if not src.is_file():
        raise FileNotFoundError(f"Source STEP not found: {src}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    replaced_bytes = 0
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    try:
        with src.open("rb") as fin, os.fdopen(fd, "wb") as fout:
            for raw_line in fin:
                out_buf = bytearray()
                for b in raw_line:
                    if b >= 128:
                        out_buf.append(ord("_"))
                        replaced_bytes += 1
                    else:
                        out_buf.append(b)
                fout.write(out_buf)
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp_name, dst)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return {
        "source_sha256": sha256_file(src),
        "cleaned_sha256": sha256_file(dst),
        "replaced_bytes": replaced_bytes,
    }
