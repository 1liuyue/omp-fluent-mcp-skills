"""Read-only SP0 checks for a VOF setup. No model selection, TUI calls or solver execution."""
from __future__ import annotations

from omp_platform.tx.vof import compile_patch
from .shared_boundaries import same_value
from .vof_binding import inspect_phase_binding
from .vof_controls import inspect_native_controls


def vof_targets(spec):
    """Bind logical phases to explicit named domains. Never infer a phase index from collection order."""
    vof = spec['vof']
    primary, secondary = vof['primary'], vof['secondary']
    return dict(primary=primary, secondary=secondary,
                materials={name: spec['materials'][name]['name'] for name in (primary, secondary)},
                fluid_zones=sorted(spec['region_bindings'].values()),
                vent=spec['bindings'][vof['vent']]['zone'],
                secondary_backflow_fraction=1. - vof['primary_backflow_fraction'],
                register=compile_patch(spec)['cell_register'])


def _require(node, expected, label):
    if hasattr(node, 'is_active') and node.is_active() is not True:
        raise ValueError('inactive_vof_setting:' + label)
    value = node.get_state()
    if isinstance(expected, list):
        if not isinstance(value, (list, tuple)) or len(value) != len(expected):
            raise ValueError('invalid_vof_vector:' + label)
        for i, (a, b) in enumerate(zip(expected, value, strict=True)):
            same_value(f'{label}[{i}]', a, b)
    else:
        same_value(label, expected, value)
    return value


def inspect_vof_setup(session, spec):
    """Check native properties exposed by v242 after initialization, without claiming live qualification."""
    expected = vof_targets(spec)
    setup = session.settings.setup
    model = setup.models.multiphase
    _require(model.models, 'vof', 'multiphase.models')
    _require(model.number_of_phases, 2, 'number_of_phases')
    cells = setup.cell_zone_conditions.fluid
    same_value('vof.fluid_zones', expected['fluid_zones'], sorted(cells.get_object_names()))
    materials = {}
    for zone in expected['fluid_zones']:
        phases = cells[zone].phase
        names = phases.get_object_names()
        materials[zone] = {}
        for name, material in expected['materials'].items():
            if name not in names:
                raise ValueError(f'missing_vof_phase:{zone}:{name}')
            materials[zone][name] = _require(phases[name].general.material, material, f'{zone}.{name}.material')
    outlet = setup.boundary_conditions.pressure_outlet[expected['vent']]
    secondary = expected['secondary']
    if secondary not in outlet.phase.get_object_names():
        raise ValueError('missing_vof_backflow_phase')
    backflow = outlet.phase[secondary].multiphase.backflow_volume_fraction
    _require(backflow.option, 'value', 'backflow.option')
    observed = _require(backflow.value, expected['secondary_backflow_fraction'], 'backflow.value')
    register = expected['register']
    registers = session.settings.solution.cell_registers
    if register['name'] not in registers.get_object_names():
        raise ValueError('missing_vof_cell_register')
    kind = registers[register['name']].type
    _require(kind.option, register['type']['option'], 'register.type')
    box = {key: _require(getattr(kind.hexahedron, key), value, 'register.' + key)
           for key, value in register['type']['hexahedron'].items()}
    native = inspect_native_controls(session, spec)
    if native['model'] != 'vof':
        raise ValueError('vof_model_changed_during_readback')
    binding = inspect_phase_binding(session, spec)
    if binding['order']['state'] == 'conflict' or binding['order']['matches_spec'] is False:
        raise ValueError('vof_phase_order_mismatch')
    pending = ['patched_cell_fractions']
    if binding['order']['matches_spec'] is not True:
        pending.append('primary_phase_order')
    if not binding['binding_matches']:
        pending.append('phase_binding')
    for name, row in native['controls'].items():
        if row['state'] in ('invalid', 'mismatch'):
            raise ValueError('vof_native_control_mismatch:' + name)
        if row['state'] != 'match':
            pending.append('implicit_body_force' if name == 'implicit_body_force' else 'vof_' + name)
    return dict(scope='vof_partial_settings_readback', phase_materials=materials,
                secondary_backflow_fraction=observed, box=box, qualified=False,
                native_controls=native, phase_binding=binding, unverified=pending)
