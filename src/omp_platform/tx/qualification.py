"""Host qualification for compiled operations, independent of task state and grants."""
from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType

from ..store import RunStoreError
from .ir_types import CompiledTransactionPlan, _freeze, _snapshot


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def verify_profile(matrix, *, dimension: int, mode: str) -> None:
    """Execution is SP0-only, even when discovery recognizes a newer release."""
    if not isinstance(matrix, dict):
        raise RunStoreError('operation_not_verified:profile')
    status = matrix.get('profile_status')
    if status not in ('matched_receipts', 'sp0_revalidation_required'):
        raise RunStoreError(f'operation_not_verified:{status or "profile_status"}')
    if (type(dimension) is not int or dimension not in (2, 3)
            or type(matrix.get('dimension')) is not int or matrix['dimension'] != dimension):
        raise RunStoreError('operation_not_verified:dimension')
    if mode not in ('solver', 'meshing') or matrix.get('mode') != mode:
        raise RunStoreError('operation_not_verified:mode')
    if matrix.get('product_version') != '24.2.0':
        raise RunStoreError('operation_not_verified:product_version')
    if type(matrix.get('service_pack')) is not int or matrix['service_pack'] != 0:
        raise RunStoreError('operation_not_verified:service_pack')
    if not _sha256(matrix.get('profile_sha256')):
        raise RunStoreError('operation_not_verified:profile_sha256')
    for key in ('build_id', 'pyfluent_version'):
        value = matrix.get(key)
        if not isinstance(value, str) or value.strip().lower() in ('', 'unknown', 'unavailable'):
            raise RunStoreError('operation_not_verified:' + key)


@dataclass(frozen=True, slots=True)
class OperationDecision:
    """A trial requirement is not an authorization to run or publish a qualification."""

    missing: tuple[str, ...]
    _capabilities: MappingProxyType

    @property
    def capabilities(self) -> dict:
        return _snapshot(self._capabilities)

    @property
    def trial(self) -> bool:
        return bool(self.missing)


_PROFILE_FIELDS = ('product_version', 'service_pack', 'profile_sha256', 'build_id', 'pyfluent_version', 'dimension', 'mode')
_OPERATION_FIELDS = ('operation', 'state', 'available', 'evidence', 'tx_id', 'receipt_sha256', 'qualification_sha256',
                     'path', 'readback', 'values')


def _operation_rows(matrix, required):
    operations = matrix.get('operations')
    if not isinstance(operations, list):
        raise RunStoreError('operation_not_verified:operations')
    rows = {}
    for row in operations:
        if not isinstance(row, dict) or not isinstance(row.get('operation'), str):
            raise RunStoreError('operation_not_verified:operations')
        name = row['operation']
        if name not in required:
            continue
        state = row.get('state')
        verified = state == 'verified_live'
        evidence = row.get('evidence')
        if (name in rows or state not in ('verified_live', 'declared_offline', 'unavailable')
                or row.get('available') is not verified
                or any(type(row[k]) is not type(matrix[k]) or row[k] != matrix[k] for k in _PROFILE_FIELDS if k in row)):
            raise RunStoreError('operation_not_verified:' + name)
        if verified:
            if (matrix['profile_status'] != 'matched_receipts' or not isinstance(evidence, str) or not evidence.strip()
                    or row.get('live_solve', True) is not True or row.get('readback_verified', True) is not True
                    or row.get('last_tested_version', matrix['pyfluent_version']) != matrix['pyfluent_version']
                    or ('tx_id' in row and (not isinstance(row['tx_id'], str) or not row['tx_id'].strip()))
                    or any(not _sha256(row[k]) for k in ('receipt_sha256', 'qualification_sha256') if k in row)):
                raise RunStoreError('operation_not_verified:' + name)
        elif evidence is not None:
            raise RunStoreError('operation_not_verified:' + name)
        rows[name] = row
    absent = required - rows.keys()
    if absent:
        raise RunStoreError('operation_not_verified:' + ','.join(sorted(absent)))
    unavailable = sorted(name for name, row in rows.items() if row['state'] == 'unavailable')
    if unavailable:
        raise RunStoreError('operation_unavailable:' + ','.join(unavailable))
    return rows


def _valid_change(change):
    if not isinstance(change, dict) or len(change) != 1:
        return False
    name, value = next(iter(change.items()))
    return name in ('urf_momentum', 'urf_pressure') and type(value) in (int, float) and 0 < value <= 1


def _relaxation_verified(plan, row, recovery):
    """A measured factor is specific to its coupling. A trial never licenses a recovery."""
    solution = plan.spec_ir.solution
    coupling = solution.get('coupling')
    full = plan.normalized_patch == {'solve_spec': True}
    error = 'recovery_operation_not_verified' if recovery else 'operation_not_verified:set_relaxation'
    if full:
        configured = next((op.params.get('coupling') for op in plan.ops if op.op_type == 'setup_numerics'), None)
        if configured != coupling:
            raise RunStoreError(error)
    measured = None
    if row['available']:
        values = row.get('values')
        if (not isinstance(values, dict) or values.get('coupling') not in ('SIMPLE', 'SIMPLEC')
                or not _valid_change(values.get('parameters'))):
            raise RunStoreError(error)
        if values['coupling'] == coupling:
            measured = values['parameters']
    if any(not _valid_change(step) or step != measured for step in recovery):
        raise RunStoreError('recovery_operation_not_verified')
    for op in plan.ops:
        if op.op_type != 'set_relaxation':
            continue
        params = op.params
        change = {params['name']: params['value']}
        if (not _valid_change(change) or coupling not in ('SIMPLE', 'SIMPLEC')
                or (full and change != solution.get('initial_relaxation'))):
            raise RunStoreError('operation_not_verified:set_relaxation')
        if change != measured:
            return False
    return True


def evaluate_operations(plan: CompiledTransactionPlan, matrix: dict, *, dimension: int) -> OperationDecision:
    """Resolve the exact solver operations against host receipts without reading or granting an interval."""
    verify_profile(matrix, dimension=dimension, mode='solver')
    if plan.spec_ir.source.get('dimension', dimension) != dimension:
        raise RunStoreError('operation_not_verified:dimension')
    required = {op.op_type for op in plan.ops}
    if not required:
        raise RunStoreError('operation_not_verified:empty_plan')
    recovery = [step for op in plan.ops if op.op_type == 'solve_stage'
                for step in (op.params.get('monitor') or {}).get('recovery', ())]
    if recovery:
        required.add('set_relaxation')
    rows = _operation_rows(matrix, required)
    missing = {name for name, row in rows.items() if not row['available']}
    if 'set_relaxation' in rows and not _relaxation_verified(plan, rows['set_relaxation'], recovery):
        missing.add('set_relaxation')
    if missing and plan.normalized_patch not in ({'solve_spec': True}, {'regional_setup': True}):
        raise RunStoreError('operation_not_verified:' + ','.join(sorted(missing)))
    capabilities = {key: matrix[key] for key in _PROFILE_FIELDS}
    capabilities['profile_status'] = ('matched_receipts' if any(row['available'] for row in rows.values())
                                      else 'sp0_revalidation_required')
    capabilities['operations'] = [{k: rows[name][k] for k in _OPERATION_FIELDS if k in rows[name]}
                                  for name in sorted(rows)]
    return OperationDecision(tuple(sorted(missing)), _freeze(capabilities))
