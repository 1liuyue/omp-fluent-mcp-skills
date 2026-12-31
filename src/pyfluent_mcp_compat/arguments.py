"""Validate the original JSON object before opening a Run or touching a session."""
from __future__ import annotations

from functools import cache
import math
from typing import Any

from jsonschema import Draft202012Validator, validators

from .catalog import CATALOG_BY_NAME

# Draft 2020-12 normally treats 2.0 as an integer. The execution APIs require an actual int.
_Validator = validators.extend(Draft202012Validator, type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
    'integer', lambda checker, value: type(value) is int))


@cache
def _validator(name):
    return _Validator(CATALOG_BY_NAME[name].parameters)


def _json_value(value):
    """Also check open object fields (e.g. expected_readback) and decoded 1e999."""
    if isinstance(value, dict):
        return all(isinstance(k, str) and _json_value(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_json_value(v) for v in value)
    if isinstance(value, str):
        return '\x00' not in value
    if type(value) is bool:
        return True
    if type(value) in (int, float):
        try:
            return math.isfinite(value)
        except OverflowError:
            return False
    return False


def _invalid(code='invalid_arguments', field=None, rule='type'):
    # A rejected value, an unexpected property name, or a validator message can contain secrets.
    return dict(status='error', error_code=code, field=field, constraint=rule,
                message='Input does not match the tool contract.',
                next_step='Use tools/list. Supply the required fields for this action and omit unused options.')


def _code(name, field):
    if name == 'connect' and field in {'mode', 'cores', 'dimension'}:
        return 'invalid_session_config'
    return {
        ('cfd_transaction', 'patch'): 'invalid_patch',
        ('cfd_transaction', 'boundary_areas'): 'invalid_patch',
        ('cfd_transaction', 'expected_readback'): 'invalid_readback',
        ('solve_control', 'action'): 'invalid_action',
        ('approve_gate', 'gate_id'): 'unknown_evidence_gate',
        ('memory_query', 'ranking'): 'invalid_ranking',
        ('memory_query', 'mode'): 'invalid_mode',
        ('validation_audit', 'mode'): 'invalid_mode',
        ('cleanup_run', 'dry_run'): 'invalid_cleanup_policy',
        ('cleanup_run', 'keep_latest_checkpoints'): 'invalid_keep_count',
    }.get((name, field), 'invalid_arguments')


def validate_arguments(name: str, args: dict[str, Any]) -> dict | None:
    """Return a public rejection, or None. No default injection or SDK coercion."""
    spec = CATALOG_BY_NAME.get(name)
    if spec is None:
        return _invalid('unknown_tool', rule='tool_name')
    if not isinstance(args, dict):
        return _invalid()
    if name == 'recovery_diagnose' and 'commit' in args:
        return dict(status='error', error_code='read_only_tool',
                    next_step='Review the frozen recovery policy. Diagnosis never authorizes a write.')
    props = spec.parameters['properties']
    if args.keys() - props.keys():
        return _invalid(rule='additionalProperties')
    missing = next((k for k in spec.parameters['required'] if k not in args), None)
    if missing:
        return _invalid(field=missing, rule='required')
    try:
        for key, value in args.items():
            if not _json_value(value):
                return _invalid(_code(name, key), key, 'non_null_finite_json')
        violation = next(_validator(name).iter_errors(args), None)
    except RecursionError:
        return _invalid(rule='nesting')
    if violation:
        field = next(iter(violation.path), None)
        return _invalid(_code(name, field), field, violation.validator)
    if spec.variants:
        selector = 'action' if 'action' in props else 'mode'
        value = args.get(selector, props[selector].get('default'))
        required, allowed = spec.variants[value]
        for key in required:
            if key not in args:
                return _invalid(field=key, rule='required_for_' + value)
        for key in args:
            if key != selector and key not in required and key not in allowed:
                return _invalid(field=key, rule='not_applicable_to_' + value)
    if name == 'cfd_transaction' and not args.get('dry_run'):
        for key in ('preview_sha256', 'idempotency_key'):
            if key not in args:
                return _invalid(field=key, rule='required_for_commit')
    if name == 'mesh_audit':
        if args.get('profile') == 'low_re_feedback' and set(args) != {'profile', 'run_dir'}:
            return _invalid(field='profile', rule='low_re_feedback_requires_run_only')
        if 'declared_unit' in args and 'h5_path' not in args:
            return _invalid(field='declared_unit', rule='requires_h5_path')
        if 'profile' in args and args['profile'] != 'low_re_feedback':
            from omp_platform.meshing import MESH_PROFILES
            if args['profile'] not in MESH_PROFILES:
                return _invalid(field='profile', rule='unregistered_mesh_profile')
    if name == 'figure_render':
        from omp_platform.viz.templates import COMPOSITE_TEMPLATES, SINGLE_FIGURE_TYPES
        template = args.get('template', 'contour_2d')
        if template not in SINGLE_FIGURE_TYPES and template not in COMPOSITE_TEMPLATES:
            return _invalid(field='template', rule='unsupported_template')
        if '..' in args['figure_id']:
            return _invalid(field='figure_id', rule='unsafe_name')
    if name == 'figure_audit' and len(args.keys() & {'figure_path', 'manifest_path'}) != 1:
        return _invalid(rule='exactly_one_path')
    if name == 'field_extract':
        if 'values' in args:
            if args.keys() - {'values', 'sample_limit'}:
                return _invalid(rule='exclusive_values')
        elif 'run_dir' in args:
            if args.keys() & {'cas_path', 'dat_path', 'observations', 'reference_values', 'planar_depth_m'}:
                return _invalid(rule='exclusive_run')
        elif not {'cas_path', 'dat_path', 'observations'} <= args.keys() or args.get('cross_check'):
            return _invalid(rule='explicit_pair_or_run_required')
    if name == 'field_extract' and args.get('values'):
        first = args['values'][0]
        width = len(first) if isinstance(first, list) else None
        if any((len(row) if isinstance(row, list) else None) != width for row in args['values']):
            return _invalid(field='values', rule='rectangular_rows')
    return None
