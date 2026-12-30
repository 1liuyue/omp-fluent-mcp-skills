"""Typed CaseSpecIR immutable dataclasses, constants, and finite-number guards.

Zero third-party runtime dependencies (stdlib dataclasses only) so Suite A
offline release gates run in bare Python 3.12+ environments.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

LIVE_PYFLUENT_PATCH_KEYS: frozenset[str] = frozenset(
    {
        "iterations",
        "turbulence_model",
        "energy_enabled",
        "boundary",
        "thermal_boundary",
        "velocity_m_s",
        "mass_flow_kg_s",
        "heat_flux_w_m2",
    }
)

CANONICAL_TURBULENCE_MODELS: frozenset[str] = frozenset(
    {
        "laminar",
        "sst-k-omega",
        "k-omega-sst",
        "k-epsilon-realizable",
    }
)


def is_finite_number(value: Any) -> bool:
    """Return True iff value is a finite int/float (excluding bool)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def scan_non_finite(obj: Any, prefix: str = "") -> list[str]:
    """Recursively locate any NaN/Inf float paths in a nested payload."""
    bad: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            bad.extend(scan_non_finite(value, path))
    elif isinstance(obj, (list, tuple)):
        for idx, value in enumerate(obj):
            bad.extend(scan_non_finite(value, f"{prefix}[{idx}]"))
    elif isinstance(obj, float) and not math.isfinite(obj):
        bad.append(prefix or "<root>")
    return bad


def _opt_float(val: Any) -> float | None:
    if val is None:
        return None
    if not is_finite_number(val):
        return None
    return float(val)


def _opt_str(val: Any) -> str | None:
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError('boundary name must be a string')
    return val.strip() or None


@dataclass(frozen=True, slots=True)
class FluidSpec:
    density_kg_m3: float | None = None
    viscosity_pa_s: float | None = None
    specific_heat_j_kg_k: float | None = None
    thermal_conductivity_w_m_k: float | None = None


@dataclass(frozen=True, slots=True)
class RegimeSpec:
    energy: bool = False
    compressible: bool = False
    turbulent: bool = True
    allow_incompressible_mass_check: bool = False


@dataclass(frozen=True, slots=True)
class TolerancesSpec:
    mass_flow_rel_tol: float = 0.02
    heat_load_rel_tol: float = 0.02
    mass_balance_rel_tol: float | None = None
    energy_balance_rel_tol: float | None = None
    energy_balance_abs_tol_w: float | None = None
    yplus_max: float | None = None
    yplus_min: float | None = None


@dataclass(frozen=True, slots=True)
class OperatingPointSpec:
    characteristic_length_m: float | None = None
    target_mass_flow_kg_s: float | None = None
    target_heat_load_w: float | None = None
    inlet_boundary: str | None = None
    heated_boundary: str | None = None


# Only normalized solver inputs cross this seam. Publication preferences, study
# lineage, host/session facts and execution authority belong to the run.
_INTENT_FIELDS = frozenset({
    'schema_version', 'source', 'physics', 'solution', 'execution', 'mesh', 'mesh_profile',
    'mesh_interfaces_mode', 'boundaries', 'bindings', 'materials', 'regions', 'region_bindings',
    'interfaces', 'interface_bindings', 'periodic_pairs', 'sources', 'metrics', 'closed_sections',
    'engineering', 'udf', 'named_expressions', 'entity_groups', 'resolved_entity_groups',
    'reference_values', 'measurements',
})
_LIMITS = ('max_cores', 'max_ram_gb', 'max_wall_seconds', 'min_free_disk_gb')


def _declared_limits(declared: dict) -> MappingProxyType:
    if not isinstance(declared, dict):
        raise ValueError('resource_limits must be an object')
    limits = {k: declared[k] for k in _LIMITS if k in declared}
    for key, value in limits.items():
        if not is_finite_number(value) or value <= 0 or (key in ('max_cores', 'max_wall_seconds') and type(value) is not int):
            raise ValueError(f'invalid resource_limits.{key}')
    return MappingProxyType(limits)


@dataclass(frozen=True, slots=True, init=False)
class CaseSpecIR:
    """Normalized, immutable representation of a frozen physical specification."""

    fluid: FluidSpec
    regime: RegimeSpec
    tolerances: TolerancesSpec
    operating_point: OperatingPointSpec
    raw_target_mass_flow: Any
    raw_target_heat_load: Any
    raw_density: Any
    _extras: MappingProxyType
    limits: MappingProxyType

    def __init__(self, fluid: FluidSpec = FluidSpec(), regime: RegimeSpec = RegimeSpec(),
                 tolerances: TolerancesSpec = TolerancesSpec(), operating_point: OperatingPointSpec = OperatingPointSpec(),
                 raw_target_mass_flow=None, raw_target_heat_load=None, raw_density=None, extras: dict | None = None,
                 *, compiled_graph: dict | None = None):
        values = {} if extras is None else extras
        intent = {k: v for k, v in values.items() if k in _INTENT_FIELDS}
        if "schema_version" in intent:
            raise ValueError("versioned simulation inputs require CaseGraph IR v4 compilation")
        if compiled_graph is not None:
            from ..jobs.supervision import resource_limits
            if extras is not None or compiled_graph.get("schema_version") != 4 or not (
                    compiled_graph.get("confirmed") and "expanded_boundaries" in compiled_graph):
                raise ValueError("confirmed compiled graph required")
            intent = {key: compiled_graph[key] for key in (
                "schema_version", "source", "physics", "execution", "expanded_boundaries", "materials",
                "topology", "observations", "sources", "acceptance", "mesh_intent", "named_expressions",
                "resolved_entity_groups", "udf_extensions", "native_settings_ops"
            ) if key in compiled_graph}
            values = {"resource_limits": resource_limits(compiled_graph)}
        # Keep raw scalars for UNKNOWN prechecks, never an arbitrary object graph.
        for value in (raw_target_mass_flow, raw_target_heat_load, raw_density):
            if value is not None and type(value) not in (str, int, float, bool):
                raise ValueError('expected a scalar mass flow, heat load or fluid density')
        object.__setattr__(self, 'fluid', fluid)
        object.__setattr__(self, 'regime', regime)
        object.__setattr__(self, 'tolerances', tolerances)
        object.__setattr__(self, 'operating_point', operating_point)
        object.__setattr__(self, 'raw_target_mass_flow', raw_target_mass_flow)
        object.__setattr__(self, 'raw_target_heat_load', raw_target_heat_load)
        object.__setattr__(self, 'raw_density', raw_density)
        object.__setattr__(self, '_extras', _freeze(intent, section='intent'))
        object.__setattr__(self, 'limits', _declared_limits(values.get('resource_limits', {})))

    @property
    def schema_version(self) -> int:
        return self._extras.get('schema_version', 1)

    @property
    def execution(self) -> dict | None:
        return _snapshot(self._extras.get('execution'))

    @property
    def source(self) -> dict:
        return _snapshot(self._extras.get('source')) or {}

    @property
    def physics(self) -> dict:
        return _snapshot(self._extras.get('physics')) or {}

    @property
    def solution(self) -> dict:
        return _snapshot(self._extras.get('solution')) or {}

    @property
    def material(self) -> dict:
        return _snapshot(self._extras.get('material_spec')) or {}

    @property
    def balance_limits(self) -> dict:
        return _snapshot(self._extras.get('balance_limits')) or {}

    @property
    def extras(self) -> dict[str, Any]:
        """Detached JSON projection for consumers of the full physical contract."""
        return _snapshot(self._extras)

    @classmethod
    def from_raw(cls, spec: dict[str, Any] | "CaseSpecIR") -> "CaseSpecIR":
        if isinstance(spec, cls):
            return spec
        if not isinstance(spec, dict):
            raise ValueError("spec must be a dict or CaseSpecIR")

        for section in ("fluid", "regime", "tolerances", "operating_point"):
            if section in spec and not isinstance(spec[section], dict):
                raise ValueError(f"{section} must be an object")
        for key, value in spec.get("regime", {}).items():
            if key in RegimeSpec.__dataclass_fields__ and not isinstance(value, bool):
                raise ValueError(f"regime.{key} must be boolean")
        for key, value in spec.get("tolerances", {}).items():
            if key in TolerancesSpec.__dataclass_fields__:
                if value is None and key not in {"mass_flow_rel_tol", "heat_load_rel_tol"}:
                    continue
                if not is_finite_number(value) or value < 0:
                    raise ValueError(f"tolerances.{key} must be finite and non-negative")
        fluid_raw = spec.get("fluid", {})
        regime_raw = spec.get("regime", {})
        tol_raw = spec.get("tolerances", {})
        op_raw = spec.get("operating_point", {})

        raw_mdot = spec.get("target_mass_flow_kg_s")
        if raw_mdot is None:
            raw_mdot = op_raw.get("target_mass_flow_kg_s")

        raw_q = spec.get("target_heat_load_w")
        if raw_q is None:
            raw_q = op_raw.get("target_heat_load_w")

        inlet_b = _opt_str(spec.get("inlet_boundary") or op_raw.get("inlet_boundary"))
        heated_b = _opt_str(spec.get("heated_boundary") or op_raw.get("heated_boundary"))

        return cls(
            fluid=FluidSpec(
                density_kg_m3=_opt_float(fluid_raw.get("density_kg_m3")),
                viscosity_pa_s=_opt_float(fluid_raw.get("viscosity_pa_s")),
                specific_heat_j_kg_k=_opt_float(fluid_raw.get("specific_heat_j_kg_k")),
                thermal_conductivity_w_m_k=_opt_float(fluid_raw.get("thermal_conductivity_w_m_k")),
            ),
            regime=RegimeSpec(
                energy=bool(regime_raw.get("energy", False)),
                compressible=bool(regime_raw.get("compressible", False)),
                turbulent=bool(regime_raw.get("turbulent", True)),
                allow_incompressible_mass_check=bool(regime_raw.get("allow_incompressible_mass_check", False)),
            ),
            tolerances=TolerancesSpec(
                mass_flow_rel_tol=float(tol_raw.get("mass_flow_rel_tol", 0.02)),
                heat_load_rel_tol=float(tol_raw.get("heat_load_rel_tol", 0.02)),
                mass_balance_rel_tol=_opt_float(tol_raw.get("mass_balance_rel_tol")),
                energy_balance_rel_tol=_opt_float(tol_raw.get("energy_balance_rel_tol")),
                energy_balance_abs_tol_w=_opt_float(tol_raw.get('energy_balance_abs_tol_w')),
                yplus_max=_opt_float(tol_raw.get("yplus_max")),
                yplus_min=_opt_float(tol_raw.get("yplus_min")),
            ),
            operating_point=OperatingPointSpec(
                characteristic_length_m=_opt_float(op_raw.get("characteristic_length_m")),
                target_mass_flow_kg_s=_opt_float(raw_mdot),
                target_heat_load_w=_opt_float(raw_q),
                inlet_boundary=inlet_b,
                heated_boundary=heated_b,
            ),
            raw_target_mass_flow=raw_mdot,
            raw_target_heat_load=raw_q,
            raw_density=fluid_raw.get("density_kg_m3"),
            extras=spec,
        )


class _Array(tuple):
    """Distinguish JSON lists from tuples (e.g. zone/observable report keys)."""

    __slots__ = ()


# Keys here are names, not schema fields. This includes validated native mesh
# task arguments (e.g. Fluent's Context) and user-selected role/observable names.
_NAMED_MAPS = frozenset({
    'boundaries', 'bindings', 'materials', 'regions', 'region_bindings', 'interfaces',
    'interface_bindings', 'periodic_pairs', 'sources', 'metrics', 'measurements', 'entity_groups',
    'resolved_entity_groups', 'named_expressions', 'observables', 'boundary_updates', 'prior_conditions',
    'residual_criteria', 'residual_limits', 'residual_sources', 'drag_kg_m3_s',
    'observations', 'expanded_boundaries', 'selectors', 'args', 'args_sequence', 'child_args',
})
_RUNTIME_FIELDS = frozenset({
    'grant', 'grant_id', 'allow_actions', 'pid', 'worker_pid', 'lease', 'lease_id', 'job_id',
    'session', 'session_id', 'host', 'context', 'store', 'journal', 'run_id', 'tx_id',
    'resource_limits', 'budget', 'live_budget', 'remaining_s', 'remaining_wall_seconds',
})


def _freeze(value, *, section=None):
    """Own a canonical immutable tree. Only intent fields have physical-name restrictions."""
    if isinstance(value, dict):
        if section is not None and section not in _NAMED_MAPS:
            if any(not isinstance(key, str) or key.casefold() in _RUNTIME_FIELDS for key in value):
                raise ValueError(f'runtime field in physical intent: {section}')
        return MappingProxyType({
            key: _freeze(value[key], section=key if section is not None else None)
            for key in sorted(value)
        })
    if isinstance(value, list):
        return _Array(_freeze(item, section=section) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze(item, section=section) for item in value)
    if section is not None and type(value) in (float, int) and not is_finite_number(value):
        raise ValueError(f'non-finite physical value: {section}')
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise ValueError('expected a physical value, not a runtime object')


def _snapshot(value):
    if isinstance(value, MappingProxyType):
        return {key: _snapshot(item) for key, item in value.items()}
    if isinstance(value, _Array):
        return [_snapshot(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_snapshot(item) for item in value)
    return value


@dataclass(frozen=True, slots=True, init=False)
class PatchOp:
    """Single ordered solver mutation compiled from a transaction patch."""

    op_type: str
    order: int
    _params: MappingProxyType
    boundary: str | None

    def __init__(self, op_type: str, order: int, params: dict[str, Any], boundary: str | None = None):
        object.__setattr__(self, 'op_type', op_type)
        object.__setattr__(self, 'order', order)
        object.__setattr__(self, '_params', _freeze(params))
        object.__setattr__(self, 'boundary', boundary)

    @property
    def params(self) -> dict[str, Any]:
        return _snapshot(self._params)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "op_type": self.op_type,
            "order": self.order,
            "params": self.params,
        }
        if self.boundary is not None:
            out["boundary"] = self.boundary
        return out


@dataclass(frozen=True, slots=True, init=False)
class CompiledTransactionPlan:
    """Own the execution facts; no operation can escape a failed or incomplete check."""

    spec_ir: CaseSpecIR
    ops: tuple[PatchOp, ...]
    _normalized_patch: MappingProxyType
    _expected_readback: MappingProxyType
    _precheck: MappingProxyType
    _boundary_areas: MappingProxyType

    def __init__(self, spec_ir: CaseSpecIR, normalized_patch: dict, ops: list[PatchOp] | tuple[PatchOp, ...],
                 expected_readback: dict, precheck: dict, boundary_areas: dict):
        evidence = _freeze(precheck)
        ready = evidence['overall_verdict'] in (MECHANICAL_MAX_VERDICT.value, Verdict.NOT_APPLICABLE.value)
        object.__setattr__(self, 'spec_ir', spec_ir)
        object.__setattr__(self, 'ops', tuple(ops) if ready else ())
        object.__setattr__(self, '_normalized_patch', _freeze(normalized_patch))
        object.__setattr__(self, '_expected_readback', _freeze(expected_readback))
        object.__setattr__(self, '_precheck', evidence)
        object.__setattr__(self, '_boundary_areas', _freeze(boundary_areas))

    @property
    def normalized_patch(self) -> dict[str, Any]:
        return _snapshot(self._normalized_patch)

    @property
    def expected_readback(self) -> dict[str, Any]:
        return _snapshot(self._expected_readback)

    @property
    def precheck(self) -> dict[str, Any]:
        return _snapshot(self._precheck)

    @property
    def boundary_areas(self) -> dict[str, float]:
        return _snapshot(self._boundary_areas)

    @property
    def limits(self) -> MappingProxyType:
        return self.spec_ir.limits

    def bind_mesh(self, cad: dict, sizing: dict) -> CompiledTransactionPlan:
        """Materialize CAD evidence without editing the frozen recipe or precheck."""
        if len(self.ops) != 1 or self.ops[0].op_type != 'build_mesh':
            raise ValueError('CAD binding requires a build_mesh plan')
        op = self.ops[0]
        params = op.params
        params['cad'] = cad
        bound = PatchOp(op.op_type, op.order, params, op.boundary)
        return CompiledTransactionPlan(self.spec_ir, self.normalized_patch, (bound,), self.expected_readback,
                                       dict(self.precheck, mesh_sizing=sizing), self.boundary_areas)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "compiled_ops": [op.to_dict() for op in self.ops],
            "expected_readback": self.expected_readback,
            "precheck": self.precheck,
            "boundary_areas": self.boundary_areas,
        }


class UnsupportedRoute(ValueError):
    def __init__(self, issues: list[dict[str, str]]) -> None:
        self.issues = issues
        super().__init__('; '.join(f"{i['field']}: {i['message']}" for i in issues))
