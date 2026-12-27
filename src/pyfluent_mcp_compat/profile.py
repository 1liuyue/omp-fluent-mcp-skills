"""Fluent 24.2 SP0 runtime profile generator, verifier, and honest 4-axis compatibility status."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omp_platform.security import atomic_write_json as _atomic_write_json
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx.case_spec_ir import CANONICAL_TURBULENCE_MODELS
from omp_platform.utils import utc_now_iso as _utc_now
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .operation_qualification import FAR_FIELD_CONTRACT, FAR_FIELD_READBACKS, READBACKS


@dataclass(frozen=True)
class FluentProfileSpec:
    """Versioned Fluent host profile specification."""

    product_version: str
    service_pack: int
    profile_id: str
    env_var: str
    official_support: str


SUPPORTED_FLUENT_PROFILES: dict[tuple[str, int], FluentProfileSpec] = {
    ("24.2.0", 0): FluentProfileSpec(
        product_version="24.2.0",
        service_pack=0,
        profile_id="fluent-242-sp0-host",
        env_var="AWP_ROOT242",
        official_support="unsupported-below-sp05",
    ),
    ("24.2.0", 5): FluentProfileSpec(
        product_version="24.2.0",
        service_pack=5,
        profile_id="fluent-242-sp05-host",
        env_var="AWP_ROOT242",
        official_support="supported",
    ),
    ("25.1.0", 0): FluentProfileSpec(
        product_version="25.1.0",
        service_pack=0,
        profile_id="fluent-251-sp0-host",
        env_var="AWP_ROOT251",
        official_support="supported",
    ),
    ("25.2.0", 0): FluentProfileSpec(
        product_version="25.2.0",
        service_pack=0,
        profile_id="fluent-252-sp0-host",
        env_var="AWP_ROOT252",
        official_support="supported",
    ),
}


def resolve_fluent_profile(product_version: str = "24.2.0", service_pack: int = 0) -> FluentProfileSpec:
    """Resolve a declared Fluent (product_version, service_pack) pair against the supported registry."""
    if isinstance(service_pack, bool) or not isinstance(service_pack, int):
        raise ValueError(f"unsupported_fluent_version:{product_version}:sp{service_pack}")
    key = (str(product_version).strip(), service_pack)
    spec = SUPPORTED_FLUENT_PROFILES.get(key)
    if spec is None:
        raise ValueError(f"unsupported_fluent_version:{key[0]}:sp{key[1]}")
    return spec


def _detect_pyfluent_version() -> str:
    try:
        return importlib.metadata.version("ansys-fluent-core")
    except importlib.metadata.PackageNotFoundError:
        return "unavailable"


def _hash_string(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def generate_profile(
    output_dir: str | Path,
    *,
    ansys_root: str | Path | None = None,
    expected_tools_path: str | Path | None = None,
    build_id: str | None = None,
    product_version: str = "24.2.0",
    service_pack: int = 0,
) -> dict[str, Any]:
    """Generate a host-local `profile-lock.json` for a registered Fluent version with honest 4-axis reporting."""
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    spec = resolve_fluent_profile(product_version, service_pack)
    root_str = str(ansys_root) if ansys_root else os.environ.get(spec.env_var)
    root_exists = bool(root_str and Path(root_str).is_dir())
    root_digest = _hash_string(str(Path(root_str).resolve()).lower()) if root_exists and root_str else "unavailable"

    pyfluent_ver = _detect_pyfluent_version()
    expected_tools_sha = "unavailable"
    if expected_tools_path and Path(expected_tools_path).is_file():
        expected_tools_sha = sha256_file(expected_tools_path)

    runtime_compat = "host-detected-unprobed" if (root_exists and pyfluent_ver != "unavailable") else "offline-only"

    lock_payload: dict[str, Any] = {
        "schema_version": 1,
        "profile_id": spec.profile_id,
        "generated_utc": _utc_now(),
        "source": {
            "product_version": spec.product_version,
            "service_pack": spec.service_pack,
            "build_id": build_id or "unknown",
            "ansys_root_present": root_exists,
            "ansys_root_sha256": root_digest,
        },
        "client": {
            "python": sys.version.split()[0],
            "ansys-fluent-core": pyfluent_ver,
        },
        "compatibility": {
            "official_support": spec.official_support,
            "runtime_compatibility": runtime_compat,
            "api_parity": "verified-offline-surface" if expected_tools_sha != "unavailable" else "unknown",
            "mcp_parity": "29-flat-pure-tools",
        },
        "digests": {
            "expected_tools_sha256": expected_tools_sha,
        },
    }

    lock_path = out_dir / "profile-lock.json"
    # The raw file digest binds every live receipt. A timestamp alone must not rotate it.
    if lock_path.is_file():
        try:
            previous = json.loads(lock_path.read_bytes())
        except ValueError:
            previous = None
        if (isinstance(previous, dict) and isinstance(previous.get('generated_utc'), str)
                and previous == dict(lock_payload, generated_utc=previous['generated_utc'])):
            return {'status': 'unchanged', 'lock_path': str(lock_path), 'profile': previous}
    _atomic_write_json(lock_path, lock_payload)
    return {
        "status": "generated",
        "lock_path": str(lock_path),
        "profile": lock_payload,
    }


def _verify_lock(
    lock_path: str | Path,
    *,
    client_version: str,
    expected_tools_path: str | Path | None = None,
) -> dict[str, Any]:
    """Verify `profile-lock.json` integrity and detect expected-tools hash drift.

    Note: Checks API/tool-surface profile lock hashes only; NEVER blocks on license file HashMismatch.
    """
    path = Path(lock_path).resolve()
    if not path.is_file():
        return {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "profile_lock_missing",
            "lock_path": str(path),
        }

    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode('utf-8'))
    except ValueError as exc:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": f"invalid_json:{exc}",
            "lock_path": str(path),
        }

    if not isinstance(data, dict) or not all(isinstance(data.get(k), dict) for k in ("compatibility", "digests")):
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "missing_required_sections",
            "lock_path": str(path),
        }

    if str(data.get("profile_id", "")).endswith("example-template"):
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "template_lock_cannot_be_used_as_verified_host_profile",
            "lock_path": str(path),
        }

    drift_reasons: list[str] = []
    source, client = data.get("source"), data.get("client")
    profile_spec: FluentProfileSpec | None = None
    if isinstance(source, dict) and isinstance(client, dict):
        pv = source.get("product_version")
        sp = source.get("service_pack")
        if isinstance(pv, str) and isinstance(sp, int) and not isinstance(sp, bool):
            profile_spec = SUPPORTED_FLUENT_PROFILES.get((pv, sp))
    if profile_spec is None or data.get("profile_id") != profile_spec.profile_id:
        drift_reasons.append("unsupported_host_profile")
    elif client.get("ansys-fluent-core") != client_version:
        drift_reasons.append("pyfluent_version_drift")
    if expected_tools_path is not None and not Path(expected_tools_path).is_file():
        drift_reasons.append("expected_tools_missing")
    if expected_tools_path and Path(expected_tools_path).is_file():
        live_sha = sha256_file(expected_tools_path)
        locked_sha = str(data.get("digests", {}).get("expected_tools_sha256", ""))
        if locked_sha != live_sha:
            drift_reasons.append(f"expected_tools_sha256_drift:locked={locked_sha}:live={live_sha}")

    if drift_reasons:
        categories: list[str] = []
        if any(r.startswith("expected_tools") for r in drift_reasons):
            categories.append("tool_surface_contract")
        if any(r in {"unsupported_host_profile", "pyfluent_version_drift"} for r in drift_reasons):
            categories.append("solver_environment")
        remediation = (
            "Run `omp-fluent profile generate` to refresh tool-surface lock, then re-verify SP0 receipts."
            if categories == ["tool_surface_contract"]
            else "Environment or PyFluent version changed; regenerate profile lock and re-run SP0 live qualification."
        )
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "profile_hash_drift",
            "drift_details": drift_reasons,
            "drift_categories": categories,
            "remediation": remediation,
            "lock_path": str(path),
        }

    return {
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "reason": "profile_lock_consistent",
        "lock_path": str(path),
        "profile_sha256": hashlib.sha256(raw).hexdigest(),
        "source": source,
        "compatibility": data["compatibility"],
    }


def profile_status(lock_path: str | Path) -> dict[str, Any]:
    """Return concise status of a profile-lock.json file."""
    path = Path(lock_path).resolve()
    if not path.is_file():
        return {"exists": False, "valid": False, "lock_path": str(path), "compatibility": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"exists": True, "valid": False, "error": f"invalid_json:{exc}", "lock_path": str(path)}
    return {
        "exists": True,
        "valid": isinstance(data, dict),
        "lock_path": str(path),
        "profile_id": data.get("profile_id") if isinstance(data, dict) else None,
        "generated_utc": data.get("generated_utc") if isinstance(data, dict) else None,
        "compatibility": data.get("compatibility") if isinstance(data, dict) else None,
        "digests": data.get("digests") if isinstance(data, dict) else None,
    }


DEFAULT_PROFILE = Path(".omp/runtime/pyfluent-profiles/v242-sp0/profile-lock.json")

# Operation name -> live setting, observation, supported values. Declarations are NOT probes.
_OPERATIONS = {
    "setup_energy": ("setup.models.energy.enabled", "get_state", [False, True]),
    "setup_turbulence": ("setup.models.viscous.model", "model and submodel", sorted(CANONICAL_TURBULENCE_MODELS)),
    "set_velocity_inlet": ("setup.boundary_conditions.velocity_inlet", "momentum.velocity.value", "m/s"),
    "set_mass_flow_inlet": ("setup.boundary_conditions.mass_flow_inlet", "momentum.mass_flow_rate.value", "kg/s"),
    "set_wall_heat_flux": ("setup.boundary_conditions.wall", "thermal.heat_flux.value", "W/m²"),
    "run_iterations": ("solution.run_calculation.iterate", "iteration counter", "positive integer"),
    "set_relaxation": ("solution.controls.under_relaxation", "get_state", ["momentum", "pressure"]),
    "load_mesh": ("file.read_mesh", "cell zones and boundary names", [".msh", ".msh.h5"]),
    "load_case_data": ("file.read_case_data", "paired hashes and active fields", ".cas.h5 + .dat.h5"),
    "configure_flow": ("setup", "models, materials, regions and named boundaries", "frozen settings"),
    "verify_setup": ("setup", "resume compatibility", "frozen settings"),
    "verify_species": ("setup.materials.mixture", "ordered mixture species", "nonreacting"),
    "setup_numerics": ("solution.methods", "criteria and coupling", "steady"),
    "initialize": ("solution.initialization", "solution available", ["hybrid", "standard"]),
    "solve_stage": ("solution.run_calculation.iterate", "residual history", "bounded steps"),
    "save_verify": ("file.write_case_data", "reload, fields and surface reports", "CFF"),
    "load_case": ("file.read_case", "cell zones and boundary names", ".cas.h5"),
    'regional_setup': ('setup.cell_zone_conditions', 'regional topology, settings and reloaded Case', 'setup only'),
}


def record_qualification(store: RunStore, lock: Path = DEFAULT_PROFILE) -> None:
    """Publish only operations exercised by a committed production transaction with intact outputs."""
    artifacts = {r['role']: r for r in store.list_artifacts() if not r['pruned']}
    for role in ('final_case', 'final_data', 'reload_receipt', 'qualification'):
        artifact = artifacts[role]
        if sha256_file(store.run_dir / artifact['rel_path']) != artifact['sha256']:
            raise ValueError(f'Qualification evidence changed: {role}')
    report = json.loads((store.run_dir / artifacts['qualification']['rel_path']).read_bytes())
    if (report.get('live_solve') is not True or report.get('verdict') != MECHANICAL_MAX_VERDICT.value
            or report['run_id'] != store.get_run_meta(flush_projections=False)['run_id']
            or report['profile_sha256'] != sha256_file(lock) or not store.verify_spec_snapshot_integrity()['ok']):
        raise ValueError('No qualifying live evidence for this host')
    tx = next((t for t in store.list_transactions() if t['tx_id'] == report['tx_id'] and t['status'] == 'committed'), None)
    if not tx or not json.loads(tx['readback_json']).get('final_verified'):
        raise ValueError('Missing verified transaction')
    request = json.loads(tx['request_json'])
    host = request['context']['capabilities']
    if host['profile_sha256'] != report['profile_sha256'] or host['pyfluent_version'] != _detect_pyfluent_version():
        raise ValueError('Host changed after execution')
    if any(op['op_type'] == 'regional_setup' for op in request['compiled_ops']):
        raise ValueError('Regional solves require scoped profile regression')
    path = lock.with_name('operation-evidence.json')
    binding = {k: host[k] for k in ('profile_sha256', 'pyfluent_version', 'build_id')}
    rows = {}
    if path.is_file():
        previous = json.loads(path.read_bytes())
        if all(previous.get(k) == v for k, v in binding.items()):
            rows = {(r['operation'], r['dimension'], r['mode']): r for r in previous['operations']}
    for op in request['compiled_ops']:
        if report.get('operation_only') and op['op_type'] != report['operation_only']:
            continue
        key = (op['op_type'], host['dimension'], host['mode'])
        if key[0] == 'set_relaxation':
            receipt = json.loads((store.run_dir / artifacts['reload_receipt']['rel_path']).read_bytes())
            actual = receipt['methods']['adjustment']
            if (actual['name'] != op['params']['name'] or actual['observed'] != op['params']['value']
                    or actual['observed'] == actual['before']):
                raise ValueError('No verified relaxation adjustment')
        rows[key] = {'operation': key[0], 'dimension': key[1], 'mode': key[2], 'run_id': report['run_id'],
                     'tx_id': tx['tx_id'], 'tested_utc': report['tested_utc'], 'live_solve': True,
                     'readback_verified': True, 'qualification_sha256': artifacts['qualification']['sha256']}
        if key[0] == 'set_relaxation':
            rows[key]['parameters'] = {actual['name']:actual['observed']}
            rows[key]['coupling'] = receipt['methods']['coupling']
    _atomic_write_json(path, {**binding, 'operations': list(rows.values())})


def _receipts(lock, check, client):
    if check['verdict'] != MECHANICAL_MAX_VERDICT.value:
        return check['reason'], {}
    source = check['source']
    profile_spec = SUPPORTED_FLUENT_PROFILES.get((source.get('product_version'), source.get('service_pack')))
    env_var = profile_spec.env_var if profile_spec is not None else 'AWP_ROOT242'
    host = os.environ.get(env_var)
    if (not host or not Path(host).is_dir() or not source.get('ansys_root_present')
            or source.get('ansys_root_sha256') != _hash_string(str(Path(host).resolve()).lower())):
        return 'host_unavailable_or_changed', {}
    build = source.get('build_id')
    if not build or build == 'unknown' or client == 'unavailable':
        return 'build_or_client_unknown', {}
    try:
        evidence = json.loads(lock.with_name('operation-evidence.json').read_bytes())
    except FileNotFoundError:
        return 'operation_evidence_missing', {}
    except (ValueError, OSError):
        return 'operation_evidence_unreadable', {}
    if not isinstance(evidence, dict) or not isinstance(evidence.get('operations'), list):
        return 'operation_evidence_invalid', {}
    for key, expected in (('profile_sha256', check['profile_sha256']), ('build_id', build), ('pyfluent_version', client)):
        if evidence.get(key) != expected:
            return key + '_mismatch', {}
    probes = {}
    for row in evidence['operations']:
        if not isinstance(row, dict):
            return 'operation_evidence_invalid', {}
        dim, op = row.get('dimension'), row.get('operation')
        if (type(dim) is not int or dim not in (2, 3) or row.get('mode') != 'solver'
                or not isinstance(op, str) or (op not in _OPERATIONS and op not in READBACKS) or (dim, op) in probes):
            return 'operation_evidence_invalid', {}
        if op in READBACKS and (not row.get('tx_id') or any(
            not isinstance(row.get(key), str) or len(row[key]) != 64 or any(c not in '0123456789abcdef' for c in row[key])
            for key in ('receipt_sha256', 'physical_sha256')
        )):
            return 'operation_evidence_invalid', {}
        if op in READBACKS and (row.get('approval_method') not in ('oob-tty', 'oob-hmac-token', 'oob-cli')
                                or any(row.get(k) not in ('FAIL', 'UNKNOWN', MECHANICAL_MAX_VERDICT.value)
                                       for k in ('case_verdict', 'flux_verdict'))):
            return 'operation_evidence_invalid', {}
        if op in READBACKS and row.get('approval_method') == 'oob-cli' and any(
                row.get(k) != MECHANICAL_MAX_VERDICT.value for k in ('case_verdict', 'flux_verdict')):
            return 'operation_evidence_invalid', {}
        probes[dim, op] = row
    return 'binding_matched', probes


def _verified(row):
    if row.get("operation") in FAR_FIELD_READBACKS and row.get("readback_contract") != FAR_FIELD_CONTRACT:
        return False
    return (row.get('live_solve') is True and row.get('readback_verified') is True
            and all(isinstance(row.get(k), str) and row[k].strip() for k in ('tested_utc', 'run_id')))


def _profile_inspection(lock, expected_tools_path):
    client = _detect_pyfluent_version()
    check = _verify_lock(lock, client_version=client, expected_tools_path=expected_tools_path)
    reason, probes = _receipts(lock, check, client)
    verified = {f'{dim}:{op}': row['run_id'] for (dim, op), row in probes.items() if _verified(row)}
    source_info = check.pop('source', {}) or {}
    check.update(
        scope='profile_lock',
        build_id=source_info.get('build_id'),
        product_version=source_info.get('product_version', '24.2.0'),
        service_pack=source_info.get('service_pack', 0),
        pyfluent_version=client,
        operation_evidence=dict(
            reason=reason,
            verified=verified,
            status='matched_receipts' if verified else 'sp0_revalidation_required',
        ),
    )
    return check, probes


def verify_profile(lock_path: str | Path, *, expected_tools_path: str | Path | None = None,
                   require_operations: tuple[str, ...] = (), require_regional: tuple[str, ...] = ()) -> dict[str, Any]:
    """Check the lock separately from named dimension:operation solver qualifications."""
    lock = Path(lock_path).resolve()
    if (require_operations or require_regional) and expected_tools_path is None:
        expected_tools_path = lock.with_name('expected-tools.json')
    check, _ = _profile_inspection(lock, expected_tools_path)
    if require_operations:
        check['scope'] = 'required_solver_operations'
        missing = sorted(set(require_operations) - check['operation_evidence']['verified'].keys())
        check['missing_operations'] = missing
        if check['verdict'] == MECHANICAL_MAX_VERDICT.value:
            check['reason'] = 'sp0_revalidation_required' if missing else 'required_operations_verified'
            if missing:
                check['verdict'] = Verdict.BLOCKED.value
    if require_regional:
        from .regional_qualification import regression
        report = regression(lock)
        check['scope'] = 'required_qualifications'
        verified = {row['signature']: row['run_id'] for row in report['results']
                    if row['verdict'] == MECHANICAL_MAX_VERDICT.value}
        check['regional_evidence'] = dict(verified=verified, reason=report.get('reason'))
        check['missing_regional'] = sorted(set(require_regional) - verified.keys())
        if check['verdict'] == MECHANICAL_MAX_VERDICT.value:
            if check['missing_regional']:
                check.update(verdict=Verdict.BLOCKED.value, reason='sp0_revalidation_required')
            else:
                check['reason'] = 'required_qualifications_verified'
    return check


def capability_matrix(lock: Path, *, dimension: int, mode: str, backend_status: str,
                      include_capabilities: bool = False) -> dict[str, Any]:
    """Read host-owned SP0 probe receipts; never accept verification supplied by a tool caller."""
    if type(dimension) is not int or dimension not in (2, 3):
        raise ValueError('dimension must be 2 or 3')
    check, probes = _profile_inspection(lock, lock.with_name('expected-tools.json'))
    client = check['pyfluent_version']
    reason = check['operation_evidence']['reason']
    if check['verdict'] == MECHANICAL_MAX_VERDICT.value and reason not in ('host_unavailable_or_changed', 'build_or_client_unknown'):
        reason = 'sp0_revalidation_required'
    rows = []
    operations = dict(_OPERATIONS)
    if include_capabilities:
        # Discovery-only receipts must not invalidate a queued transaction preview.
        operations.update({key: ('final_reload', readback, 'operation only') for key, readback in READBACKS.items()})
    for operation, (path, readback, values) in operations.items():
        row = probes.get((dimension, operation), {}) if mode == 'solver' else {}
        verified = backend_status == 'available' and _verified(row)
        if verified:
            reason = 'matched_receipts'
        state = "verified_live" if verified else "declared_offline"
        if mode != "solver" or backend_status == "unavailable" or row.get("readback_verified") is False:
            state = "unavailable"
        if operation == 'set_relaxation' and verified:
            values = {'parameters':row.get('parameters', {}), 'coupling':row.get('coupling')}
        rows.append({"operation": operation, "path": path, "values": values, "readback": readback,
                     "state": state, "available": verified, "evidence": row.get("run_id") if verified else None,
                     "last_tested_utc": row.get("tested_utc") if verified else None,
                     "last_tested_version": client if verified else None})
        if include_capabilities and operation in FAR_FIELD_READBACKS and row:
            rows[-1]["readback_recheck_required"] = row.get("readback_contract") != FAR_FIELD_CONTRACT
        if include_capabilities and operation in READBACKS and verified:
            rows[-1].update(case_verdict=row.get('case_verdict'), flux_verdict=row.get('flux_verdict'),
                            tx_id=row.get('tx_id'), receipt_sha256=row.get('receipt_sha256'),
                            dimension=dimension, mode=mode)
    return {"profile_sha256": check.get('profile_sha256'), "profile_status": reason,
            "build_id": check['build_id'], "product_version": check.get('product_version', '24.2.0'),
            "service_pack": check.get('service_pack', 0), "pyfluent_version": client,
            "dimension": dimension, "mode": mode, "operations": rows,
            "license_status": Verdict.UNKNOWN.value, "license_requires": "PROBE_PASS"}
