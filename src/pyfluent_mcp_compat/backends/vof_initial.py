"""Guarded VOF initialization from a registered mesh. Never iterate or promote a final solution."""
from __future__ import annotations

import json

from omp_platform.post.vof_readback import audit_initial_pair
from omp_platform.security import resolve_confined_path
from omp_platform.store import sha256_file
from ..vof_native import inspect_case
from ..vof_reopen import _counter
from .regional import _topology, setup_case
from .shared_boundaries import setting_node
from .vof import vof_targets
from .vof_binding import inspect_phase_binding
from .vof_controls import inspect_native_controls
from .vof_cutoff import inspect_cutoff


def _zero(session):
    observed = _counter(session)
    if observed != dict(iterations=0, flow_time_s=0.):
        raise ValueError('vof_nonzero_solver_counters')
    return observed


def _require_order(session, spec):
    binding = inspect_phase_binding(session, spec)
    order = binding['order']
    if order['state'] != 'corroborated' or order['matches_spec'] is not True:
        raise ValueError(f"vof_phase_order_unconfirmed:{order['state']}:{order['residuals']}:{order['outlet_activity']}")
    return binding


def configure_phases(session, spec, guard):
    """Use the runtime phase-domain submenu. A successful TUI return proves no material assignment."""
    expected = vof_targets(spec)
    primary, secondary = expected['primary'], expected['secondary']
    setup = session.settings.setup
    model = setup.models.multiphase
    guard()
    setting_node(model.models, 'vof', True, 'multiphase.models')
    setting_node(model.number_of_phases, 2, True, 'number_of_phases')
    setting_node(setup.general.solver.time, 'steady', True, 'time')
    setting_node(session.settings.solution.methods.p_v_coupling.flow_scheme,
                 spec['solution']['coupling'], True, 'coupling')
    menu = session.tui.define.phases.set_domain_properties
    guard()
    # v242 prompts for the secondary name first. Verify the active roles before assigning materials.
    menu.change_phases_names(secondary, primary)
    _require_order(session, spec)
    # In v242 the generated phase_domains method becomes a dynamic submenu once VOF is enabled.
    domains = menu.phase_domains
    names = {name: name.replace('-', '_') for name in (primary, secondary)}
    if len(set(names.values())) != 2 or not set(names.values()) <= set(dir(domains)):
        raise ValueError('vof_missing_or_ambiguous_phase_menu')
    for name, key in names.items():
        guard()
        getattr(domains, key).material('yes', expected['materials'][name])
    guard()
    vent = setup.boundary_conditions.pressure_outlet[expected['vent']].phase[secondary].multiphase
    setting_node(vent.volume_frac_spec_method, 'Backflow Volume Fraction', True, 'vof.backflow.method')
    setting_node(vent.backflow_volume_fraction.option, 'value', True, 'vof.backflow.option')
    setting_node(vent.backflow_volume_fraction.value, expected['secondary_backflow_fraction'], True,
                 'vof.backflow.value')
    # Only touch the boolean with a known route. The implicit cutoff remains a read-only candidate.
    body = session.rp_vars('implicit-bf?')
    if type(body) is not bool:
        raise ValueError('vof_unknown_body_force')
    if body != spec['vof']['implicit_body_force']:
        guard()
        session.rp_vars('implicit-bf?', spec['vof']['implicit_body_force'])
    if not inspect_native_controls(session, spec)['values_consistent']:
        raise ValueError('vof_native_controls_unconfirmed')


def _binding(session, spec, saved):
    setting_node(session.settings.solution.methods.p_v_coupling.flow_scheme,
                 spec['solution']['coupling'], False, 'coupling')
    binding = _require_order(session, spec)
    if not binding['backflow_matches'] or not binding['properties_match']:
        raise ValueError('vof_backflow_or_properties_mismatch')
    native = inspect_native_controls(session, spec)
    if (not native['values_consistent'] or not saved['steady'] or not saved['values_consistent']
            or native['controls'] != saved['controls']):
        raise ValueError('vof_controls_mismatch')
    hint = saved['phase_order'].get('residual_secondary')
    if hint is not None and hint != binding['order']['roles']['secondary']:
        raise ValueError('vof_saved_residual_conflict')
    zones = saved['saved_zones']
    if not saved['material_names_match'] or not all(zones[k] for k in (
            'complete', 'matches_spec', 'matches_regions', 'matches_domains')):
        raise ValueError('vof_saved_zone_material_mismatch')
    # SP0 can deactivate general.material for a phase thread. Require all named CFF records
    # even when Settings is active, and reject a contradictory Settings observation.
    if set(binding['phase_materials']) != set(zones['materials']):
        raise ValueError('vof_missing_phase_zone')
    for zone, row in binding['phase_materials'].items():
        for phase, name in row.items():
            if name is not None and zones['materials'][zone][phase] != name:
                raise ValueError('vof_live_material_conflict')
    return dict(binding=binding, native=native, domains=saved['phase_domains'], zones=zones)


def _patch(session, field, guard):
    solution = session.settings.solution
    guard()
    solution.initialization.standard_initialize()
    _zero(session)
    guard()
    # The SP0 TUI consumes two string literals. Unquoted tokens enter its expression reader.
    session.tui.define.custom_field_functions.define(json.dumps(field['name']), json.dumps(field['formula']))
    guard()
    solution.initialization.patch.calculate_patch(**field['command'])
    return _zero(session)


def initialize_case(session, plan, run, guard, native_check):
    spec = plan.spec_ir.extras
    guard()
    reference = plan.ops[2].params['reference']
    counters = dict(loaded=_zero(session))
    result = setup_case(session, plan, run, guard, native_check)
    root = resolve_confined_path(run / 'setup' / 'physics' / guard.tx_id, [run], must_exist=True)
    configured = inspect_case(root / 'configured.cas.h5', spec)
    if configured['hashes']['case'] != result['configured_case_sha256']:
        raise ValueError('vof_configured_case_changed')
    before = _binding(session, spec, configured)
    counters['configured'] = _zero(session)
    cutoff = inspect_cutoff(session, before['native']['controls'], root)
    if cutoff['state'] not in {'value_corroborated', 'ambiguous_defaults', 'candidate_only'}:
        raise ValueError('vof_cutoff_conflict')
    field = plan.ops[2].params['field_patch']
    counters['patched'] = _patch(session, field, guard)
    guard()
    case, data = root / 'initial.cas.h5', root / 'initial.dat.h5'
    session.settings.file.write_case_data(file_name=str(case))
    counters['saved'] = _zero(session)
    saved = inspect_case(case, spec, data=data)
    fields = saved['phase_fields']
    if not fields['properties_match'] or not fields['closure_within_tolerance']:
        raise ValueError('vof_initial_field_properties_or_closure')
    topology, _, _ = _topology(case, spec['source'], plan.ops[1].params)
    if topology != result['regional_topology']:
        raise ValueError('vof_initial_topology_changed')
    groups = tuple(fields['fields'][before['binding']['order']['roles'][role]]['group']
                   for role in ('primary', 'secondary'))
    audit = audit_initial_pair(case, groups, spec, reference)
    guard()
    session.settings.file.read_case_data(file_name=str(case))
    if session.application_runtime.is_solution_data_available() is not True:
        raise ValueError('vof_missing_reloaded_data')
    counters['reloaded'] = _zero(session)
    after = _binding(session, spec, saved)
    if before != after:
        raise ValueError('vof_phase_binding_changed')
    if (saved['hashes'] != dict(case=audit['case_sha256'], data=audit['data_sha256'])
            or sha256_file(case) != audit['case_sha256'] or sha256_file(data) != audit['data_sha256']):
        raise ValueError('vof_initial_files_changed')
    audit.update(scope='initialization_only', group_mapping_source='active_equation_outlet_and_cff_domains')
    counters['verified'] = _zero(session)
    return dict(result, phase_assignment_verified=True, volume_fraction_patch_verified=True,
                phase_inventory_verified=True, zero_steps_verified=True, qualified=False,
                initial_case_sha256=audit['case_sha256'], initial_data_sha256=audit['data_sha256'],
                vof_initial=dict(**after, counters=counters, cutoff=cutoff, fields=fields, patch=audit,
                                 field_patch=field, separating_planes_m=reference['separating_planes_m'],
                                 live_zone_materials_confirmed=after['binding']['material_names_match'],
                                 unverified=['cutoff_mapping', 'solver_qualification']))
