from __future__ import annotations

import math
import re
from typing import Mapping

_VALUE = re.compile(r"^\s*(.+?)\s+([-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?)\s*$")
_UNIT = re.compile(r"\[([^\]]+)\]")
#: A line carrying real content (letters, digits, brackets or parens). Lines
#: without any such token are separator rules like ``----- ----``.
_RULE_TOKEN = re.compile(r"[0-9A-Za-z()\[\]]")
_HEADERS = {
    "area-weighted average",
    "mass-weighted average",
    "volume-weighted average",
    "flux",
    "static pressure",
    "mass flow rate",
    "volume flow rate",
    "total pressure",
    "average of surface vertex values",
}

_NON_FINITE = re.compile(r"(?:nan|[-+]?inf(?:inity)?)", re.IGNORECASE)

_FLUX_OPERATIONS = {"mass_flow_rate", "volume_flow_rate", "flow_rate", "vector_flux", "mass_flow"}

#: Explicit normalisation denominators for a flux balance. A relative imbalance
#: is only ever produced for one of these, never for an implicit default.
DENOMINATOR_MODES = (
    "total-inflow",
    "total-outflow",
    "gross-flow",
    "smallest-boundary",
    "reference",
)

SIGN_CONVENTION = (
    "positive = inflow (into the reported domain); negative = outflow; "
    "the caller owns the sign of every supplied boundary flux"
)

_NOT_DECLARED_DEFINITION = (
    "not declared; no relative imbalance is computed. Declare one of "
    + ", ".join(DENOMINATOR_MODES)
    + " to obtain a denominator and a relative imbalance"
)

_DENOMINATOR_DEFINITIONS = {
    "total-inflow": "total-inflow = sum of the positive-signed boundary fluxes (inflow)",
    "total-outflow": "total-outflow = sum of |negative-signed boundary fluxes| (outflow)",
    "gross-flow": (
        "gross-flow = sum of |boundary flux| over every non-zero boundary "
        "(inflow + outflow magnitudes)"
    ),
    "smallest-boundary": (
        "smallest-boundary = min |boundary flux| over the non-zero boundaries "
        "(opt-in replacement for the former implicit default)"
    ),
    "reference": "reference = caller-supplied positive finite reference value",
}


class FluxBalanceError(ValueError):
    """A caller-actionable input failure in the flux-balance arithmetic."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        next_step: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.next_step = next_step
        self.details: dict[str, object] = dict(details or {})


def _is_non_data_line(line: str) -> bool:
    """Classify true header, separator-rule and unit lines.

    Data rows are kept even when the surface name contains ``[`` or starts
    with ``-``; only lines that carry no value column are excluded here, so a
    legal row never disappears because of its name.
    """
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.lower() in _HEADERS:
        return True
    if _RULE_TOKEN.search(stripped) is None:
        return True  # separator rules such as '----- ----'
    if stripped.endswith("]"):
        return True  # unit lines such as 'Static Pressure [Pa]'
    return False


def parse_surface_integral(text: str, *, operation: str, field: str) -> dict[str, object]:
    """Parse a Fluent surface-integral report; Net is kept apart from boundaries."""
    unit_match = _UNIT.search(text)
    values: list[dict[str, object]] = []
    net: float | None = None
    for line in text.splitlines():
        if _is_non_data_line(line):
            continue
        match = _VALUE.match(line)
        if not match:
            continue
        surface = match.group(1).strip()
        if not surface or surface.lower() in _HEADERS:
            continue
        number = float(match.group(2))
        if surface.lower() == "net":
            if operation in _FLUX_OPERATIONS:
                net = number
            continue
        values.append({"surface": surface, "value": number})
    return {
        "operation": operation,
        "field": field,
        "units": unit_match.group(1) if unit_match else None,
        "values": values,
        "net": net,
        "non_finite_lines": [
            line for line in text.splitlines() if _NON_FINITE.search(line)
        ],
    }


def _resolve_denominator(
    mode: str | None,
    *,
    inflows: Mapping[str, float],
    outflows: Mapping[str, float],
    nonzero: Mapping[str, float],
    reference_value: float | None,
) -> tuple[float | None, str, dict[str, float]]:
    """Return ``(denominator, definition, terms)`` for one declared mode."""
    if mode is None:
        return None, _NOT_DECLARED_DEFINITION, {}

    if mode == "reference":
        if reference_value is None:
            raise FluxBalanceError(
                "denominator='reference' requires an explicit reference_value",
                error_code="invalid_denominator",
                next_step=(
                    "pass reference_value as a positive finite number, or declare "
                    "another denominator from " + ", ".join(DENOMINATOR_MODES)
                ),
                details={"denominator_mode": mode},
            )
        try:
            reference = float(reference_value)
        except (TypeError, ValueError) as exc:
            raise FluxBalanceError(
                f"reference_value is not a number: {reference_value!r}",
                error_code="invalid_denominator",
                next_step="pass reference_value as a positive finite number",
                details={"denominator_mode": mode},
            ) from exc
        if not math.isfinite(reference) or reference <= 0:
            raise FluxBalanceError(
                f"reference_value must be positive and finite, got {reference_value!r}",
                error_code="invalid_denominator",
                next_step="pass reference_value as a positive finite number",
                details={"denominator_mode": mode},
            )
        return reference, _DENOMINATOR_DEFINITIONS[mode], {"reference": reference}

    if reference_value is not None:
        raise FluxBalanceError(
            f"reference_value is only meaningful with denominator='reference', got denominator={mode!r}",
            error_code="invalid_denominator",
            next_step=(
                "drop reference_value, or declare denominator='reference' to use it"
            ),
            details={"denominator_mode": mode},
        )

    if mode == "total-inflow":
        terms = dict(inflows)
        resolved = sum(terms.values()) if terms else None
    elif mode == "total-outflow":
        terms = {name: abs(value) for name, value in outflows.items()}
        resolved = sum(terms.values()) if terms else None
    elif mode == "gross-flow":
        terms = {name: abs(value) for name, value in nonzero.items()}
        resolved = sum(terms.values()) if terms else None
    elif mode == "smallest-boundary":
        terms = {name: abs(value) for name, value in nonzero.items()}
        resolved = min(terms.values()) if terms else None
    else:  # defensive: keep fail-closed for any future mode typo
        raise FluxBalanceError(
            f"unsupported denominator {mode!r}",
            error_code="invalid_denominator",
            next_step="declare one of " + ", ".join(DENOMINATOR_MODES),
            details={"denominator_mode": mode, "allowed": list(DENOMINATOR_MODES)},
        )

    definition = _DENOMINATOR_DEFINITIONS[mode]
    if not terms:
        return None, f"{definition}; no matching boundary flux for this mode", {}
    names = ", ".join(sorted(terms))
    return resolved, f"{definition}; terms: {names}", terms
def _skill_flux_record(parsed: Mapping[str, object]) -> dict[str, object]:
    """Shape the arithmetic result as ``derived/fluxes.json`` fields.

    ``net_difference`` is ``reported_net - recomputed_net``. Callers copy
    ``record`` and do not flip ``reported_net_delta``. Run-only fields
    (``metric_id``, ``flux_set``, ``accuracy``, ``relative_criterion_id``)
    stay with the caller.
    """
    signed = parsed["values"]
    surfaces = [
        {"name": name, "value": value}
        for name, value in signed.items()  # type: ignore[union-attr]
    ]
    reported = parsed["reported_net"]
    recomputed = parsed["net"]
    record: dict[str, object] = {
        "units": parsed["units"],
        "sign_convention": parsed["sign_convention"],
        "surfaces": surfaces,
        "single_sided": parsed["single_sided"],
        "reported_net": reported,
        "recomputed_net": recomputed,
        "relative": parsed["relative_imbalance"],
    }
    if isinstance(reported, (int, float)) and isinstance(recomputed, (int, float)):
        record["net_difference"] = float(reported) - float(recomputed)
    else:
        record["net_difference"] = None
    mode = parsed["denominator_mode"]
    denominator = parsed["denominator"]
    if isinstance(mode, str) and isinstance(denominator, (int, float)):
        record["denominator"] = {
            "mode": mode,
            "definition": parsed["denominator_definition"],
            "value": denominator,
        }
    else:
        record["denominator"] = None
    return record



def parse_flux_balance(
    values: Mapping[str, float],
    *,
    units: str | None = None,
    denominator: str | None = None,
    reference_value: float | None = None,
) -> dict[str, object]:
    """Sum named boundary fluxes without inventing a normalisation denominator.

    A relative imbalance is returned only when the caller explicitly declares
    ``denominator`` and the balance is two-sided. Anything else keeps the signed
    net and reports ``relative_imbalance=None`` with a machine-readable
    ``relative_imbalance_status`` explaining why the ratio is absent.
    """
    all_values: dict[str, float] = {}
    for key, raw in values.items():
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise FluxBalanceError(
                f"boundary flux {key!r} is not numeric: {raw!r}",
                error_code="invalid_flux_value",
                next_step="pass finite numbers in surface_flows",
                details={"boundary": str(key)},
            ) from exc
        if not math.isfinite(number):
            raise FluxBalanceError(
                f"boundary flux {key!r} is not finite: {raw!r}",
                error_code="invalid_flux_value",
                next_step="pass finite numbers in surface_flows",
                details={"boundary": str(key)},
            )
        all_values[str(key)] = number

    mode = None if denominator is None else str(denominator)
    if mode is not None and mode not in DENOMINATOR_MODES:
        raise FluxBalanceError(
            f"unsupported denominator {denominator!r}",
            error_code="invalid_denominator",
            next_step="declare one of " + ", ".join(DENOMINATOR_MODES),
            details={"allowed": list(DENOMINATOR_MODES)},
        )

    reported_net = next(
        (value for key, value in all_values.items() if key.strip().lower() == "net"), None
    )
    signed = {
        key: value for key, value in all_values.items() if key.strip().lower() != "net"
    }
    net = sum(signed.values())

    inflows = {key: value for key, value in signed.items() if value > 0}
    outflows = {key: value for key, value in signed.items() if value < 0}
    nonzero = {key: value for key, value in signed.items() if value != 0}

    if not nonzero:
        single_sided_reason: str | None = "no-nonzero-boundaries"
    elif not inflows:
        single_sided_reason = "no-inflow-boundaries"
    elif not outflows:
        single_sided_reason = "no-outflow-boundaries"
    else:
        single_sided_reason = None

    resolved, definition, terms = _resolve_denominator(
        mode,
        inflows=inflows,
        outflows=outflows,
        nonzero=nonzero,
        reference_value=reference_value,
    )

    if single_sided_reason is not None:
        relative_imbalance: float | None = None
        relative_status = "suppressed-single-sided"
    elif mode is None:
        relative_imbalance = None
        relative_status = "suppressed-denominator-not-declared"
    elif resolved is None:
        relative_imbalance = None
        relative_status = "suppressed-denominator-unavailable"
    elif resolved == 0:
        relative_imbalance = None
        relative_status = "suppressed-zero-denominator"
    else:
        relative_imbalance = abs(net) / resolved
        relative_status = "reported"

    result: dict[str, object] = {
        "units": units,
        "sign_convention": SIGN_CONVENTION,
        "values": signed,
        "boundary_count": len(signed),
        "nonzero_boundary_count": len(nonzero),
        "inflow_count": len(inflows),
        "outflow_count": len(outflows),
        "single_sided": single_sided_reason is not None,
        "single_sided_reason": single_sided_reason,
        "reported_net": reported_net,
        "net": net,
        "denominator_mode": mode,
        "denominator": resolved,
        "denominator_definition": definition,
        "denominator_terms": terms,
        "relative_imbalance": relative_imbalance,
        "relative_imbalance_status": relative_status,
    }
    if reported_net is not None:
        result["reported_net_delta"] = net - reported_net
    result["record"] = _skill_flux_record(result)
    return result
