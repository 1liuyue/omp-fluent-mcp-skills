"""Field comparison with a frozen error definition.

Every call must declare interpolation, mask, normalization, units and the
reference source. The only implemented normalization is ``l2_over_ref``
(``||e||_2 / ||ref||_2`` on the mask). Arrays must already be aligned; this
function does not interpolate.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

NORMALIZATION = "l2_over_ref"
NORMALIZATION_DEFINITION = "||e||_2/||ref||_2"


def field_comparison(
    *,
    values: Sequence[float],
    reference: Sequence[float],
    units: str,
    interpolation: str,
    mask: str | Sequence[bool],
    normalization: str,
    reference_source: str,
) -> dict[str, Any]:
    missing = [
        name for name, value in (
            ("units", units),
            ("interpolation", interpolation),
            ("mask", mask),
            ("normalization", normalization),
            ("reference_source", reference_source),
        ) if value is None or (isinstance(value, str) and not value.strip())
    ]
    if missing:
        raise ValueError("field comparison missing declaration: " + ", ".join(missing))
    if normalization != NORMALIZATION:
        raise ValueError(
            f"unsupported normalization {normalization!r}; freeze {NORMALIZATION} ({NORMALIZATION_DEFINITION})"
        )
    if len(values) != len(reference):
        raise ValueError("aligned arrays required; apply interpolation before comparison")
    flags = _mask(mask, len(values))
    selected = [(float(v), float(r)) for v, r, keep in zip(values, reference, flags) if keep]
    if not selected:
        raise ValueError("mask selects no cells")
    if any(not math.isfinite(v) or not math.isfinite(r) for v, r in selected):
        raise ValueError("field comparison values must be finite")
    ref_norm = math.sqrt(sum(r * r for _, r in selected))
    if ref_norm == 0.0:
        raise ValueError("reference L2 norm is zero; relative field error is undefined")
    err_norm = math.sqrt(sum((v - r) ** 2 for v, r in selected))
    true_count = sum(1 for flag in flags if flag)
    return {
        "schema_version": 1,
        "normalization": NORMALIZATION,
        "normalization_definition": NORMALIZATION_DEFINITION,
        "interpolation": interpolation,
        "mask": "all" if mask == "all" else {"true": true_count, "false": len(flags) - true_count},
        "units": units,
        "reference_source": reference_source,
        "n": len(selected),
        "absolute_l2": err_norm,
        "reference_l2": ref_norm,
        "relative_l2": err_norm / ref_norm,
    }



def declaration_gaps(payload: Any) -> list[str]:
    """Names still required before a saved field comparison can be cited."""
    if not isinstance(payload, dict):
        return ["field comparison must be an object"]
    gaps: list[str] = []
    for key in ("interpolation", "mask", "units", "reference_source"):
        value = payload.get(key)
        if value is None or (isinstance(value, str) and not str(value).strip()):
            gaps.append(key)
    normalization = payload.get("normalization")
    if not isinstance(normalization, str) or not normalization.strip():
        gaps.append("normalization")
    elif normalization != NORMALIZATION:
        gaps.append(f"normalization must be {NORMALIZATION}")
    return gaps

def _mask(mask: str | Sequence[bool], n: int) -> list[bool]:
    if mask == "all":
        return [True] * n
    if isinstance(mask, str) or len(mask) != n:
        raise ValueError("mask must be 'all' or a bool sequence the same length as the field")
    flags = [bool(item) for item in mask]
    if len(flags) != n:
        raise ValueError("mask length does not match the field")
    return flags
