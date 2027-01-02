"""Restricted Part 21 proof for the candidate reader. No change to intake verdicts."""
from collections import defaultdict
from decimal import Decimal
from graphlib import TopologicalSorter
import hashlib
import re

from .step_audit import _Records
from ..store import sha256_file

_NUMBER = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:E[+-]?\d+)?"
_REF = r"#[1-9]\d{0,11}"
_BASE = "(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))"
_ANGLES = {"(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))",
           "(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())"}


def _check(condition):
    if not condition:
        raise ValueError("unverified_step_length_context")


def _numeric(value):
    _check(len(value) <= 64 and re.fullmatch(_NUMBER, value))
    if "E" in value:
        _check(abs(int(value.split("E")[1])) <= 308)
    return Decimal(value)


def _entities(path, sha):
    """Share intake's literal/comment masking. Bound the additional proof pass."""
    records, digest = _Records(), hashlib.sha256()
    entities, reverse = {}, defaultdict(list)
    state = "start"
    size = refs = 0
    with path.open("rb") as stream:
        while line := stream.readline(1048577):
            digest.update(line)
            size += len(line)
            _check(size <= 1048576 and stream.tell() <= 128 * 1024**2)
            for record in records.feed(line.decode("ascii")):
                size = len(line)
                if state == "start":
                    _check(record == "ISO-10303-21")
                    state = "header"
                elif state == "header":
                    _check(not record.startswith("#"))
                    if record == "DATA":
                        state = "data"
                elif state == "data" and record == "ENDSEC":
                    state = "footer"
                elif state == "footer":
                    _check(record == "END-ISO-10303-21")
                    state = "end"
                else:
                    _check(state == "data" and len(entities) < 500000)
                    match = re.fullmatch(rf"({_REF})\s*=\s*(.+)", record, re.S)
                    _check(match and match[1] not in entities)
                    key, body = match.groups()
                    _check(not re.search(r"[\w.#]\s+[\w.]", body))
                    body = re.sub(r"\s+", "", body)
                    depth = 0
                    for token in re.finditer(r"[()]|#\d*|" + _NUMBER, body):
                        value = token[0]
                        if value in ("(", ")"):
                            depth += 1 if value == "(" else -1
                            _check(0 <= depth <= 64)
                        elif value.startswith("#"):
                            refs += 1
                            _check(refs <= 2000000 and re.fullmatch(_REF, value))
                            reverse[value].append(key)
                        else:
                            _numeric(value)
                    _check(depth == 0)
                    entities[key] = body
    _check(state == "end" and not records.incomplete() and reverse.keys() <= entities.keys()
           and digest.hexdigest() == sha == sha256_file(path))
    TopologicalSorter(reverse).prepare()
    return entities, reverse


def _si_representations(rows, contexts):
    """Bind every shape's final argument to an actual 3D model context."""
    refs = rf"{_REF}(?:,{_REF})*"
    # _Records masks literals, leaving adjacent tokens for escaped quotes.
    label = r"(?:'[A-Z]*')+"
    shape = re.compile(rf"(?:[A-Z0-9_]+_)?SHAPE_REPRESENTATION\({label},\({refs}\),({_REF})\)")
    model = re.compile(
        rf"\(GEOMETRIC_REPRESENTATION_CONTEXT\(3\)"
        rf"(?:GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT\(\({refs}\)\))?"
        rf"GLOBAL_UNIT_ASSIGNED_CONTEXT\(\({refs}\)\)REPRESENTATION_CONTEXT\({label},{label}\)\)"
    )
    bindings = {}
    validated = set()
    for key, row in rows.items():
        # Assembly relationship entities are links, not shape representations.
        if "SHAPE_REPRESENTATION(" not in row or row.startswith("CONTEXT_DEPENDENT_SHAPE_REPRESENTATION("):
            continue
        match = shape.fullmatch(row)
        _check(match and match[1] in contexts)
        context = match[1]
        if context not in validated:
            _check(model.fullmatch(rows[context]))
            validated.add(context)
        bindings[key] = context
    _check(bindings)
    return bindings


def resolve_units(path, audit):
    """An inch conversion base must never double as a model length unit."""
    sha = audit["sha256"]
    unit = audit["length_unit"]
    if audit["reason"] == "ok" and unit in ("m", "mm", "cm"):
        # An unrecognised conversion name must not fall back to its base SI declaration.
        rows, _ = _entities(path, sha)
        prefix = {"m": "$", "mm": ".MILLI.", "cm": ".CENTI."}[unit]
        expected = _BASE.replace(".MILLI.", prefix)
        lengths = {k for k, row in rows.items() if "LENGTH_UNIT(" in row}
        _check(lengths and all(rows[k] == expected for k in lengths))
        contexts = {}
        for key, row in rows.items():
            if "GEOMETRIC_REPRESENTATION_CONTEXT(3)" in row or "GLOBAL_UNIT_ASSIGNED_CONTEXT" in row:
                assignment = re.findall(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\(\(([^()]*)\)\)", row)
                _check(len(assignment) == 1)
                selected = [k for k in assignment[0].split(",") if k in lengths]
                _check(len(selected) == 1)
                contexts[key] = selected[0]
        _check(set(contexts.values()) == lengths)
        bindings = _si_representations(rows, contexts)
        return dict(status="verified", method="step_declaration", model_unit=unit,
                    contexts=contexts, representation_contexts=bindings, sha256=sha)
    _check(audit["reason"] == "mixed_length_units_detected"
           and set(audit["detected_units"]) == {"inch", "mm"}
           and "PF-MESH-OPEN-SHELL-ONLY" not in audit["pitfalls"])
    rows, users = _entities(path, sha)
    contexts = [k for k, v in rows.items()
                if "GLOBAL_UNIT_ASSIGNED_CONTEXT" in v or "GEOMETRIC_REPRESENTATION_CONTEXT(3)" in v]
    _check(len(contexts) == 1)
    context = contexts[0]
    model = re.fullmatch(
        rf"\(GEOMETRIC_REPRESENTATION_CONTEXT\(3\)(?:GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT\(\(({_REF})\)\))?"
        rf"GLOBAL_UNIT_ASSIGNED_CONTEXT\(\(({_REF}(?:,{_REF})*)\)\)REPRESENTATION_CONTEXT\('[A-Z]*','[A-Z]*'\)\)",
        rows[context])
    _check(model)
    uncertainty, units = model.groups()
    ids = units.split(",")
    _check(len(set(ids)) == len(ids))
    lengths = [k for k in ids if rows[k] not in _ANGLES]
    _check(len(lengths) == 1)
    inch = lengths[0]
    definition = re.fullmatch(
        rf"\(CONVERSION_BASED_UNIT\('INCH',({_REF})\)LENGTH_UNIT\(\)NAMED_UNIT\(({_REF})\)\)", rows[inch])
    _check(definition)
    measure, dimensions = definition.groups()
    exponents = re.fullmatch(r"DIMENSIONAL_EXPONENTS\(([^()]+)\)", rows[dimensions])
    _check(exponents and [_numeric(x) for x in exponents[1].split(",")] == [1, 0, 0, 0, 0, 0, 0])
    conversion = re.fullmatch(rf"LENGTH_MEASURE_WITH_UNIT\(LENGTH_MEASURE\(({_NUMBER})\),({_REF})\)",
                              rows[measure])
    _check(conversion and _numeric(conversion[1]) == Decimal("25.4"))
    base = conversion[2]
    _check(rows[base] == _BASE and users[base] == [measure] and users[measure] == [inch])
    allowed = [context]
    if uncertainty:
        accuracy = re.fullmatch(
            rf"UNCERTAINTY_MEASURE_WITH_UNIT\(LENGTH_MEASURE\(({_NUMBER})\),{inch},'',''\)", rows[uncertainty])
        _check(accuracy and _numeric(accuracy[1]) > 0 and users[uncertainty] == [context])
        allowed.append(uncertainty)
    _check(sorted(users[inch]) == sorted(allowed))
    representations = []
    for k, row in rows.items():
        if re.match(r"(?:[A-Z_]+_)?SHAPE_REPRESENTATION\(", row):
            _check(row.endswith("," + context + ")"))
            representations.append(k)
        if k not in {context, inch, measure, base, uncertainty} and row not in _ANGLES:
            _check(not re.search(r"LENGTH_UNIT\(|CONVERSION_BASED_UNIT\(|SI_UNIT\(|MEASURE_WITH_UNIT\(", row))
    _check(representations)
    return dict(status="verified", method="conversion_only_length_context", model_unit="inch",
                conversion_unit="mm", scale_to_m_numerator=127, scale_to_m_denominator=5000,
                conversion_only=True, sha256=sha, context=context, representations=representations,
                model_entity=inch, measure=measure, dimensions=dimensions, conversion_base=base,
                value=conversion[1], uncertainty=uncertainty, other_length_declarations=[])
