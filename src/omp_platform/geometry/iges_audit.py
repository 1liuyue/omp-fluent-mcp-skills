"""Strict, read-only intake for ASCII IGES with standard delimiters and explicit units."""
from collections import Counter
import hashlib
from pathlib import Path
import re

from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


_UNITS = {"1": "IN", "2": "MM", "4": "FT", "6": "M", "10": "CM"}
_STRING = re.compile(r"([0-9]{1,8})[Hh]")


def _parameters(text):
    """Hollerith lengths count embedded separators, spaces and record boundaries."""
    fields = []
    pos = 0
    while pos < len(text):
        while pos < len(text) and text[pos] == " ":
            pos += 1
        literal = _STRING.match(text, pos)
        if literal:
            end = literal.end() + int(literal[1])
            value = text[literal.end():end]
            pos = end
            while pos < len(text) and text[pos] == " ":
                pos += 1
        else:
            start = pos
            while pos < len(text) and text[pos] not in ",;":
                pos += 1
            value = text[start:pos].strip()
        if pos >= len(text) or text[pos] not in ",;":
            break
        fields.append((value, bool(literal)))
        if text[pos] == ";":
            if text[pos+1:].strip():
                break
            return fields
        pos += 1
    raise ValueError("invalid_iges_global_record")


def _units(text):
    params = _parameters(text)
    if (len(params) < 15 or params[0] not in (("", False), (",", True))
            or params[1] not in (("", False), (";", True))):
        raise ValueError("unsupported_iges_global_parameters")
    (scale, quoted), (flag, flag_literal), (name, named) = params[12:15]
    if quoted or not re.fullmatch(r"[+]?0*1(?:\.0*)?(?:[DdEe][+-]?0+)?", scale):
        raise ValueError("unconfirmed_iges_model_scale")
    if flag_literal or not named or flag not in _UNITS or name.upper() != _UNITS[flag]:
        raise ValueError("unconfirmed_iges_units")
    return _UNITS[flag].lower()


def _read(path, digest):
    order = "SGDPT"
    counts = Counter()
    header = []
    current = 0
    with path.open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = line.rstrip(b"\r\n")
            if len(row) != 80 or not row.isascii():
                raise ValueError("expected_ascii_iges_records")
            section = chr(row[72])
            if section != order[current]:
                current += 1
                if current >= len(order) or section != order[current]:
                    raise ValueError("invalid_iges_section_order")
            counts[section] += 1
            if not row[73:].lstrip().isdigit() or int(row[73:]) != counts[section]:
                raise ValueError("invalid_iges_sequence")
            if section == "G":
                if len(header) >= 16384:
                    raise ValueError("oversize_iges_header")
                header.append(row[:72].decode("ascii"))
            if section == "T":
                for i, name in enumerate(order[:-1]):
                    field = row[i*8:i*8+8]
                    if (chr(field[0]) != name or not field[1:].lstrip().isdigit()
                            or not counts[name] or int(field[1:]) != counts[name]):
                        raise ValueError("inconsistent_iges_record_count")
    if counts["T"] != 1 or counts["D"] % 2:
        raise ValueError("incomplete_iges_structure")
    return _units("".join(header)), dict(counts)


def audit_iges_file(path):
    path = Path(path).resolve(strict=True)
    expected = sha256_file(path)
    digest = hashlib.sha256()
    audit = dict(path_name=path.name, sha256=expected, length_unit="unknown", format="IGES")
    try:
        unit, counts = _read(path, digest)
    except ValueError as exc:
        return dict(audit, reason=str(exc), verdict=Verdict.BLOCKED.value)
    if digest.hexdigest() != expected:
        raise ValueError("iges_changed_during_audit")
    return dict(audit, length_unit=unit, records=counts, reason="ok", verdict=MECHANICAL_MAX_VERDICT.value)
