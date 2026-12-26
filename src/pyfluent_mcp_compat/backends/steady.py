"""Version-local Settings adapter for frozen steady-flow operations."""
from __future__ import annotations

from contextlib import contextmanager
import math
import re
from pathlib import Path

from omp_platform.post import parse_fluent_trn
from .measurements import configure_measurements
from .shared_boundaries import apply_wall_momentum, choice_node, same_value, setting_node
from .shared_expressions import apply_named_expressions, apply_scalar_or_expression

_same = same_value
_setting = setting_node
_choice = choice_node


def inlet_mode(momentum, kind, zone, *, write):
    """Only the absolute, boundary-normal scalar modes have a v2 contract."""
    if kind == 'velocity-inlet':
        selectors = {'velocity_specification_method': 'Magnitude, Normal to Boundary'}
    elif kind == 'mass-flow-inlet':
        selectors = {'mass_flow_specification': 'Mass Flow Rate', 'direction_specification': 'Normal to Boundary'}
    else:
        raise ValueError(f'{zone}: not a supported inlet')
    selectors['reference_frame'] = 'Absolute'
    return {key: _choice(getattr(momentum, key), label, write, zone + '.' + key)
            for key, label in selectors.items()}


def _mixture_species_names(mixture) -> list[str]:
    sp = mixture.species
    if hasattr(sp, 'volumetric'):
        vals = sp.volumetric.get_state()
        if vals:
            return list(vals)
    if hasattr(sp, 'volumetric_species') and hasattr(sp.volumetric_species, 'get_object_names'):
        return list(sp.volumetric_species.get_object_names())
    raise ValueError('unavailable_mixture_species_list')


def configure_flow(session, settings, *, write):
    """Use exactly the same queries for post-setup, hot restart and final reload."""
    setup = session.settings.setup
    snapshot = {}

    def observe(node, value, key):
        snapshot[key] = _setting(node, value, write, key)

    def constant(node, value, key):
        observe(node.option, 'constant', key + '.option')
        observe(node.value, value, key)

    physics, mat = settings['physics'], settings['material']
    cells = setup.cell_zone_conditions
    _same('fluid regions', sorted(settings['regions']), sorted(cells.fluid.get_object_names()))
    _same('solid regions', [], list(cells.solid.get_object_names()))
    if write and settings.get('scale_factor'):
        sf = float(settings['scale_factor'])
        dim = int(settings.get('dimension', 3))
        if dim == 2:
            session.settings.mesh.scale(x_scale=sf, y_scale=sf)
        else:
            session.settings.mesh.scale(x_scale=sf, y_scale=sf, z_scale=sf)
        snapshot['scaled_factor'] = sf
    if 'planar' in settings:
        planar = settings['planar']
        snapshot['two_dim_space'] = _choice(setup.general.solver.two_dim_space, 'planar', False, 'two_dim_space')
        snapshot['reference_depth_m'] = _setting(setup.reference_values.depth, planar['reference_depth_m'], False, 'reference_depth_m')
    elif physics.get('two_dim_space') == 'axisymmetric':
        snapshot['two_dim_space'] = _choice(setup.general.solver.two_dim_space, 'axisymmetric', write, 'two_dim_space')
    species = mat.get('species', [])
    reacting = physics.get('reactions') in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
    _flow_models(setup, physics, species, observe, mixture_material=mat.get('fluent_database_mixture'))
    name = mat['name']
    if species:
        if write and not reacting:
            _ensure_species_mixture(session, setup, name, species, energy_enabled=bool(physics['energy']))
        fluid = setup.materials.mixture[name]
        observe(fluid.density.option, mat['density_law'], 'density_law')
        if mat.get('diffusivity_m2_s') is not None:
            observe(fluid.mass_diffusivity.option, 'constant-dilute-appx', 'diffusivity.option')
            observe(fluid.mass_diffusivity.value, mat['diffusivity_m2_s'], 'diffusivity_m2_s')
        if 'turbulent_schmidt' in physics:
            # SP0's Settings turbulent_schmidt selector is a UDF name, not the coefficient.
            _same('Schmidt UDF', 'none', session.rp_vars('udf/viscous/schmidt-fcn').strip('"'))
            value = physics['turbulent_schmidt']
            if write:
                session.rp_vars('species/sct', value)
            _same('species/sct', value, session.rp_vars('species/sct'))
    else:
        fluids = setup.materials.fluid
        if write and name not in fluids.get_object_names():
            fluids.create(name)
        fluid = fluids[name]
        if mat.get('density_law') == 'ideal-gas':
            observe(fluid.density.option, 'ideal-gas', 'density_law')
            if mat.get('molecular_weight_kg_kmol') is not None:
                constant(fluid.molecular_weight, mat['molecular_weight_kg_kmol'], 'molecular_weight_kg_kmol')
        else:
            constant(fluid.density, mat['density_kg_m3'], 'density_kg_m3')
    if mat.get('viscosity_law') == 'sutherland':
        suth = mat.get('sutherland') or {}
        observe(fluid.viscosity.option, 'sutherland', 'viscosity_law')
        observe(fluid.viscosity.sutherland.option, suth.get('option', 'three-coefficient-method'), 'sutherland.option')
        observe(fluid.viscosity.sutherland.reference_viscosity, suth['reference_viscosity_pa_s'], 'sutherland.reference_viscosity')
        observe(fluid.viscosity.sutherland.reference_temperature, suth['reference_temperature_k'], 'sutherland.reference_temperature')
        observe(fluid.viscosity.sutherland.effective_temperature, suth['effective_temperature_k'], 'sutherland.effective_temperature')
    elif mat.get('viscosity_pa_s') is not None:
        constant(fluid.viscosity, mat['viscosity_pa_s'], 'viscosity_pa_s')
    observe(setup.models.energy.enabled, physics['energy'], 'energy')
    if physics['energy']:
        if mat.get('specific_heat_j_kg_k') is not None:
            constant(fluid.specific_heat, mat['specific_heat_j_kg_k'], 'specific_heat_j_kg_k')
        if mat.get('thermal_conductivity_w_m_k') is not None:
            constant(fluid.thermal_conductivity, mat['thermal_conductivity_w_m_k'], 'thermal_conductivity_w_m_k')
    for zone in settings['regions']:
        observe(cells.fluid[zone].general.material, name, f'{zone}.material')
    if settings.get('named_expressions'):
        apply_named_expressions(session, settings['named_expressions'], write=write, observed=snapshot)
    dim = int(settings.get('dimension', 2 if 'planar' in settings or physics.get('two_dim_space') == 'axisymmetric' else 3))
    _flow_boundaries(setup, physics, settings['conditions'], species, write, observe, snapshot, dimension=dim)
    if settings.get('reference_values') or settings.get('measurements'):
        snapshot.update(
            configure_measurements(
                session,
                settings.get('measurements'),
                reference_values=settings.get('reference_values'),
                write=write,
            )
        )
    return snapshot


def _ensure_species_mixture(session, setup, name: str, species: list[str], *, energy_enabled: bool) -> None:
    """Configure non-reacting mixture species via verified PF-SPECIES-VOLUMETRIC-CAR TUI recipe when needed."""
    mixtures = setup.materials.mixture
    existing = set(mixtures.get_object_names()) if hasattr(mixtures, 'get_object_names') else set()
    if name in existing or not existing:
        try:
            current = list(mixtures[name].species.volumetric.get_state())
            if current == list(species):
                return
        except Exception:
            if name in existing and not hasattr(session, 'tui'):
                raise
    tui = getattr(session, 'tui', None)
    if tui is None:
        raise ValueError(f'mixture_not_configured:{name}:{species}')
    base = name if name in existing else ('mixture-template' if 'mixture-template' in existing else next(iter(sorted(existing)), 'mixture-template'))
    args = [base, name, 'yes', str(len(species)), *species, '0', '0', 'no', 'no', 'no', 'no', 'no', 'no']
    if name != base:
        # Creating a distinct mixture name adds a final "Overwrite <base>? [no]" prompt in Fluent TUI.
        args.append('no')
    tui.define.materials.change_create(*args)
    # TUI mixture creation auto-enables energy in Fluent 24.2 SP0; restore declared state immediately.
    setup.models.energy.enabled.set_state(bool(energy_enabled))
    actual = list(mixtures[name].species.volumetric.get_state())
    _same('species order', list(species), actual)


def _fluent_time_value(time_mode: str, transient_formulation: str | None = None) -> str:
    if time_mode == 'transient':
        formulation = transient_formulation or 'second-order-implicit'
        return 'unsteady-1st-order' if formulation == 'first-order-implicit' else 'unsteady-2nd-order'
    return 'steady'


def _flow_models(setup, physics, species, observe, *, mixture_material: str | None = None):
    model = physics['turbulence']
    visc = setup.models.viscous
    observe(setup.general.solver.type, physics['solver'], 'solver')
    time_value = _fluent_time_value(physics['time_mode'], physics.get('transient_formulation'))
    observe(setup.general.solver.time, time_value, 'time')
    observe(setup.general.operating_conditions.operating_pressure, physics['operating_pressure_pa'], 'operating_pressure_pa')
    observe(visc.model, {'sst-k-omega': 'k-omega', 'k-epsilon-realizable': 'k-epsilon', 'spalart-allmaras': 'spalart-allmaras'}.get(model, model), 'turbulence')
    if model == 'sst-k-omega':
        observe(visc.k_omega_model, 'sst', 'k_omega_model')
    elif model == 'k-epsilon-realizable':
        observe(visc.k_epsilon_model, 'realizable', 'k_epsilon_model')
        if physics.get('enhanced_wall'):
            wall = visc.near_wall_treatment.wall_treatment
            choices = [v for v in wall.allowed_values() if 'enhanced' in v.lower()]
            if len(choices) != 1:
                raise ValueError(f'ambiguous enhanced wall treatment: {wall.allowed_values()}')
            observe(wall, choices[0], 'enhanced_wall')
    observe(setup.models.species.model.option, 'species-transport' if species else 'off', 'species')
    reactions = physics.get('reactions')
    if species and reactions in ('eddy-dissipation', 'finite-rate-eddy-dissipation'):
        observe(setup.models.species.reactions.enable_volumetric_reactions, True, 'volumetric_reactions')
        if mixture_material:
            observe(setup.models.species.model.material, mixture_material, 'mixture_material')
        observe(setup.models.species.turb_chem_interaction_model, reactions, 'turb_chem_interaction')


def _flow_boundaries(setup, physics, conditions, species, write, observe, snapshot, *, dimension: int = 3):
    groups = {}
    if write:
        for zone, condition in conditions.items():
            if condition['kind'] == 'axis' and condition.get('convert_from_kind') == 'symmetry':
                sym_names = set(setup.boundary_conditions.symmetry.get_object_names())
                if zone in sym_names:
                    before_axis = set(setup.boundary_conditions.axis.get_object_names())
                    setup.boundary_conditions.set_zone_type(zone_list=[zone], new_type='axis')
                    after_axis = set(setup.boundary_conditions.axis.get_object_names())
                    if zone not in after_axis:
                        added = sorted(after_axis - before_axis)
                        if len(added) == 1:
                            setup.boundary_conditions.axis[added[0]].rename(zone)
    for zone, condition in conditions.items():
        kind = condition['kind']
        if kind not in groups:
            group = getattr(setup.boundary_conditions, kind.replace('-', '_'))
            groups[kind] = group, set(group.get_object_names())
        group, names = groups[kind]
        if zone not in names:
            raise ValueError(f'{zone}: missing {kind} boundary')
        snapshot[zone + '.kind'] = kind
        bc = group[zone]
        if kind in ('symmetry', 'axis'):
            continue
        if kind == 'wall':
            apply_wall_momentum(bc, zone, condition, dimension=dimension, write=write, observed=snapshot)
            if 'heat_flux_w_m2' in condition:
                snapshot[zone + '.thermal_condition'] = _choice(bc.thermal.thermal_condition, 'heat flux', write, zone)
                snapshot[zone + '.heat_flux_w_m2'] = apply_scalar_or_expression(
                    bc.thermal.heat_flux.value, condition['heat_flux_w_m2'], write=write, key=zone + '.heat_flux_w_m2'
                )
            elif 'temperature_k' in condition:
                snapshot[zone + '.thermal_condition'] = _choice(bc.thermal.thermal_condition, 'temperature', write, zone)
                observe(bc.thermal.temperature.value, condition['temperature_k'], zone + '.temperature_k')
            continue
        if kind == 'pressure-far-field':
            snapshot[zone + '.gauge_pressure_pa'] = apply_scalar_or_expression(
                bc.momentum.gauge_pressure.value, condition['gauge_pressure_pa'], write=write, key=zone + '.gauge_pressure_pa'
            )
            observe(bc.momentum.mach_number.value, condition['mach_number'], zone + '.mach_number')
            fdir = condition['flow_direction']
            dir_node = bc.momentum.flow_direction
            if hasattr(dir_node, 'get_size'):
                if write and dir_node.get_size() != len(fdir):
                    dir_node.resize(size=len(fdir))
                _same(zone + '.flow_direction_count', len(fdir), dir_node.get_size())
                for axis, comp in enumerate(fdir):
                    observe(dir_node[axis].value, float(comp), f'{zone}.flow_direction_{axis}')
            else:
                if write:
                    dir_node.set_state([float(c) for c in fdir])
                actual_dir = dir_node.get_state()
                if not isinstance(actual_dir, (list, tuple)) or len(actual_dir) != len(fdir):
                    raise ValueError(f'{zone}.flow_direction: expected {fdir!r}, observed {actual_dir!r}')
                for axis, (exp_c, obs_c) in enumerate(zip(fdir, actual_dir, strict=True)):
                    _same(f'{zone}.flow_direction_{axis}', float(exp_c), float(obs_c))
                snapshot[zone + '.flow_direction'] = [float(c) for c in actual_dir]
            if physics['energy']:
                observe(bc.thermal.temperature.value, condition['temperature_k'], zone + '.temperature_k')
            if 'turbulence_intensity' in condition or 'viscosity_ratio' in condition:
                turb = bc.turbulence
                selector = turb.turbulence_specification
                if 'turbulence_intensity' in condition and 'viscosity_ratio' in condition:
                    options = [v for v in selector.allowed_values() if 'intensity' in v.lower() and 'viscosity' in v.lower()]
                    if len(options) != 1:
                        raise ValueError(f'{zone}: turbulence intensity/viscosity-ratio method ambiguous')
                    observe(selector, options[0], zone + '.turbulence')
                    observe(turb.turbulent_intensity, condition['turbulence_intensity'], zone + '.turbulence_intensity')
                    observe(turb.turbulent_viscosity_ratio, condition['viscosity_ratio'], zone + '.viscosity_ratio')
                elif 'turbulence_intensity' in condition and 'hydraulic_diameter_m' in condition:
                    options = [v for v in selector.allowed_values() if 'intensity' in v.lower() and 'hydraulic' in v.lower()]
                    if len(options) != 1:
                        raise ValueError(f'{zone}: turbulence intensity/hydraulic-diameter method ambiguous')
                    observe(selector, options[0], zone + '.turbulence')
                    observe(turb.turbulent_intensity, condition['turbulence_intensity'], zone + '.turbulence_intensity')
                    observe(turb.hydraulic_diameter, condition['hydraulic_diameter_m'], zone + '.hydraulic_diameter_m')
                elif 'viscosity_ratio' in condition:
                    options = [v for v in selector.allowed_values() if 'viscosity' in v.lower() and 'ratio' in v.lower() and 'intensity' not in v.lower()]
                    if len(options) != 1:
                        raise ValueError(f'{zone}: turbulent viscosity ratio method ambiguous')
                    observe(selector, options[0], zone + '.turbulence')
                    tvr = getattr(turb, 'turbulent_viscosity_ratio', None)
                    tvr_prof = getattr(turb, 'turbulent_viscosity_ratio_profile', None)
                    if tvr is not None and (not hasattr(tvr, 'is_active') or tvr.is_active()):
                        observe(tvr, condition['viscosity_ratio'], zone + '.viscosity_ratio')
                    elif tvr_prof is not None and (not hasattr(tvr_prof, 'is_active') or tvr_prof.is_active()):
                        observe(tvr_prof.value, condition['viscosity_ratio'], zone + '.viscosity_ratio')
                    else:
                        raise ValueError(f'{zone}: turbulent_viscosity_ratio node inactive')
            continue
        outlet = kind == 'pressure-outlet'
        if kind in ('velocity-inlet', 'mass-flow-inlet'):
            snapshot[zone + '.selectors'] = inlet_mode(bc.momentum, kind, zone, write=write)
        if physics['energy']:
            temperature = {'velocity-inlet': 'temperature', 'mass-flow-inlet': 'total_temperature',
                           'pressure-inlet': 'total_temperature',
                           'pressure-outlet': 'backflow_total_temperature'}[kind]
            observe(getattr(bc.thermal, temperature).value, condition['temperature_k'], zone + '.temperature_k')
        field, attr = {'velocity-inlet': ('velocity_m_s', 'velocity'),
                       'mass-flow-inlet': ('mass_flow_kg_s', 'mass_flow_rate'),
                       'pressure-inlet': ('total_pressure_pa', 'gauge_total_pressure'),
                       'pressure-outlet': ('gauge_pressure_pa', 'gauge_pressure')}[kind]
        if field in ('velocity_m_s', 'total_pressure_pa', 'gauge_pressure_pa'):
            snapshot[zone + '.' + field] = apply_scalar_or_expression(
                getattr(bc.momentum, attr).value, condition[field], write=write, key=zone + '.' + field
            )
        else:
            observe(getattr(bc.momentum, attr).value, condition[field], zone + '.' + field)
        if kind == 'pressure-inlet' and 'supersonic_initial_gauge_pressure_pa' in condition:
            observe(
                bc.momentum.supersonic_or_initial_gauge_pressure.value,
                condition['supersonic_initial_gauge_pressure_pa'],
                zone + '.supersonic_initial_gauge_pressure_pa',
            )
        if 'turbulence_intensity' in condition:
            turb = bc.turbulence
            selector = turb.turbulence_specification
            prefix = 'backflow_' if outlet else ''
            if 'hydraulic_diameter_m' in condition:
                options = [v for v in selector.allowed_values() if 'intensity' in v.lower() and 'hydraulic' in v.lower()]
                if len(options) != 1:
                    raise ValueError(f'{zone}: turbulence intensity/hydraulic-diameter method ambiguous')
                observe(selector, options[0], zone + '.turbulence')
                observe(getattr(turb, prefix + 'turbulent_intensity'), condition['turbulence_intensity'], zone + '.turbulence_intensity')
                observe(getattr(turb, prefix + 'hydraulic_diameter'), condition['hydraulic_diameter_m'], zone + '.hydraulic_diameter_m')
            else:
                options = [v for v in selector.allowed_values() if 'intensity' in v.lower() and 'viscosity' in v.lower()]
                if len(options) != 1:
                    raise ValueError(f'{zone}: turbulence intensity/viscosity method ambiguous')
                observe(selector, options[0], zone + '.turbulence')
                for param, key in [('turbulent_intensity', 'turbulence_intensity'), ('turbulent_viscosity_ratio', 'viscosity_ratio')]:
                    observe(getattr(turb, prefix + param), condition[key], zone + '.' + key)
        elif 'viscosity_ratio' in condition:
            turb = bc.turbulence
            selector = turb.turbulence_specification
            prefix = 'backflow_' if outlet else ''
            options = [v for v in selector.allowed_values() if 'viscosity' in v.lower() and 'ratio' in v.lower() and 'intensity' not in v.lower()]
            if len(options) != 1:
                raise ValueError(f'{zone}: turbulent viscosity ratio method ambiguous')
            observe(selector, options[0], zone + '.turbulence')
            tvr = getattr(turb, prefix + 'turbulent_viscosity_ratio', None)
            tvr_prof = getattr(turb, prefix + 'turbulent_viscosity_ratio_profile', None)
            if tvr is not None and (not hasattr(tvr, 'is_active') or tvr.is_active()):
                observe(tvr, condition['viscosity_ratio'], zone + '.viscosity_ratio')
            elif tvr_prof is not None and (not hasattr(tvr_prof, 'is_active') or tvr_prof.is_active()):
                observe(tvr_prof.value, condition['viscosity_ratio'], zone + '.viscosity_ratio')
            else:
                raise ValueError(f'{zone}: turbulent_viscosity_ratio node inactive')
        if species:
            fractions = bc.species.backflow_species_mass_fraction if outlet else bc.species.species_mass_fraction
            _same(zone + '.transported_species', species[:-1], list(fractions.get_object_names()))
            for sp in species[:-1]:
                observe(fractions[sp].value, condition['mass_fractions'][sp], zone + '.fraction.' + sp)


def numerics(session, params):
    sol = session.settings.solution
    basis = None
    if 'residual_scaling' in params:
        basis = dict(scaling=params['residual_scaling'], normalize=params['normalize_residuals'])
        # Never reinterpret an imported case's normalization history by changing its scaling.
        # However, an imported case with convergence checks disabled ('none') may enable 'absolute'.
        opts = sol.monitor.residual.options
        if opts.criterion_type.get_state() == 'none':
            _setting(opts.criterion_type, 'absolute', True, 'residual criterion')
        verify_residual_basis(opts.get_state(), basis)
    if 'coupling' in params:
        _setting(sol.methods.p_v_coupling.flow_scheme, params['coupling'], True, 'coupling')
    if 'flux_type' in params:
        ft_parent = sol.methods.flux_type.dbns_cases
        ft_node = getattr(ft_parent, 'flux_type', ft_parent)
        _choice(ft_node, params['flux_type'], True, 'flux_type')
    if 'courant_number' in params:
        _setting(sol.controls.courant_number, float(params['courant_number']), True, 'courant_number')
    if 'pseudo_time_method' in params:
        ptm = sol.methods.pseudo_time_method.formulation
        if hasattr(ptm, 'allowed_values'):
            _choice(ptm, params['pseudo_time_method'], True, 'pseudo_time_method')
        else:
            _setting(ptm, params['pseudo_time_method'], True, 'pseudo_time_method')
    for name, criterion in params['residual_criteria'].items():
        eq = sol.monitor.residual.equations[name]
        _setting(eq.monitor, True, True, f'{name}.monitor')
        _setting(eq.check_convergence, True, True, f'{name}.check_convergence')
        _setting(eq.absolute_criteria, criterion, True, name)
    return read_controls(session, basis)


def verify_residual_basis(options, expected):
    values = options.get('residual_values', {})
    scale = values.get('scale_residuals')
    local = values.get('compute_local_scale')
    if scale is False:
        scaling = 'unscaled'
    elif scale is True and local is False:
        scaling = 'global'
    elif scale is True and local is True:
        scaling = values.get('reporting_option')
    else:
        raise ValueError('missing_residual_scaling')
    _same('residual scaling', expected['scaling'], scaling)
    _same('residual normalization', expected['normalize'], options.get('normalize'))
    _same('residual criterion', 'absolute', options.get('criterion_type'))
    _same('residual transcript', True, options.get('print'))
    return dict(scaling=scaling, normalize=options['normalize'], criterion=options['criterion_type'],
                compute_local_scale=local, print=options['print'])


def read_controls(session, basis=None):
    sol = session.settings.solution
    relaxation = {}
    for name in ('p_v_controls', 'relaxation_factor', 'under_relaxation', 'pseudo_time_explicit_relaxation_factor'):
        node = getattr(sol.controls, name)
        if node.is_active():
            relaxation[name] = node.get_state()
    cn = getattr(sol.controls, 'courant_number', None)
    if cn is not None and hasattr(cn, 'is_active') and cn.is_active():
        relaxation['courant_number'] = cn.get_state()
    if not relaxation:
        raise ValueError('No applicable relaxation controls available')
    criteria = sol.monitor.residual.equations.get_state()
    return {**({'residual_basis': verify_residual_basis(sol.monitor.residual.options.get_state(), basis)}
               if basis else {}),
            'coupling': sol.methods.p_v_coupling.flow_scheme.get_state() if sol.methods.p_v_coupling.is_active() else None,
            'equations': sol.controls.equations.get_state(),
            'discretization': sol.methods.discretization_scheme.get_state(), 'relaxation': relaxation,
            'residual_criteria': criteria}


def verify_settings(session, settings, methods, phase, *, params=None, final=False):
    """Pin applicable implicit defaults after setup; only declared stage/URF deltas are allowed."""
    from copy import deepcopy
    if 'regional' in settings:
        from .regional import _settings
        snapshot = _settings(session, settings, settings['regional']['dimension'], None, write=False)
        if snapshot != methods['regional_settings']:
            raise ValueError('regional_settings_drift:' + phase)
    else:
        snapshot = configure_flow(session, settings, write=False)
    observed = read_controls(session, settings.get('residual_basis'))
    if 'residual_basis' in settings:
        verify_residual_criteria(observed['residual_criteria'], settings['residual_criteria'])
    species = settings.get('material', {}).get('species')
    visc = session.settings.setup.models.viscous
    model = settings['physics'].get('turbulence')
    wall = visc.near_wall_treatment.wall_treatment.get_state() if model=='k-epsilon-realizable' else None
    observed['wall_treatment'] = wall
    if species:
        mixture = session.settings.setup.materials.mixture[settings['material']['name']]
        _same('species order', species, _mixture_species_names(mixture))
        if model!='laminar':
            _same('Schmidt UDF', 'none', session.rp_vars('udf/viscous/schmidt-fcn').strip('"'))
            observed['schmidt'] = session.rp_vars('species/sct')
            if not 0 < observed['schmidt'] < math.inf:
                raise ValueError('invalid_schmidt')
    if params and params.get('monitor'):
        equations = observed['equations']
        if 'regional' in settings and settings['physics']['solver'] == 'conduction':
            if not equations or equations.get('temperature') is not True or equations.get('flow') is not False:
                raise ValueError('disabled_monitored_equations')
        elif not equations or not all(equations.values()):
            raise ValueError('disabled_monitored_equations')
        for name in params['monitor']['residual_limits']:
            if observed['residual_criteria'].get(name, {}).get('monitor') is not True:
                raise ValueError('unmonitored_equation:'+name)
    audits = methods.setdefault('settings_audit', [])
    expected = deepcopy(audits[-1]['controls']) if audits else {k:methods[k] for k in observed if k in methods}
    check_controls(expected, observed, methods, phase, params, final)
    audits.append(dict(phase=phase, controls=observed, observed_setup=snapshot))


def verify_residual_criteria(observed, expected):
    for name, limit in expected.items():
        row = observed.get(name, {})
        for key in ('monitor', 'check_convergence'):
            _same(name + '.' + key, True, row.get(key))
        value = row.get('absolute_criteria')
        if type(value) not in (float, int) or not math.isclose(limit, value, rel_tol=1e-12):
            raise ValueError(f'{name}.absolute_criteria: expected {limit}, observed {value}')


def check_controls(expected, observed, methods, phase, params, final):
    if params:
        for key in ('equations','discretization'):
            if params[key]:
                expected[key].update(params[key])
        if params.get('relaxation'):
            expected['relaxation']['under_relaxation'].update(params['relaxation'])
    changes = {}
    if 'adjustment' in methods:
        adj = methods['adjustment']
        changes[adj['name']] = adj['observed']
    for item in methods.get('recoveries', ()):
        changes.update(item['change'])
    for name, value in changes.items():
        field = {'urf_pressure':'pressure','urf_momentum':'mom'}[name]
        expected['relaxation']['under_relaxation'][field] = value
    for key, value in expected.items():
        if observed[key] != value:
            raise ValueError(f'settings_drift:{phase}:{key}: {value!r} -> {observed[key]!r}')
    if final and 'first-order-upwind' in observed['discretization'].values():
        bad = sorted(k for k, v in observed['discretization'].items() if v == 'first-order-upwind')
        raise ValueError(f'first_order_final_not_allowed:{bad}')


_BC_UPDATE_NODES: dict[tuple[str, str], tuple[str, str]] = {
    ('pressure-outlet', 'gauge_pressure_pa'): ('momentum', 'gauge_pressure'),
    ('pressure-far-field', 'gauge_pressure_pa'): ('momentum', 'gauge_pressure'),
    ('pressure-inlet', 'total_pressure_pa'): ('momentum', 'gauge_total_pressure'),
    ('velocity-inlet', 'velocity_m_s'): ('momentum', 'velocity'),
    ('wall', 'heat_flux_w_m2'): ('thermal', 'heat_flux'),
}


def apply_boundary_updates(session, boundary_updates: dict, *, write: bool = True, settings: dict | None = None) -> list[dict]:
    """Apply allowlisted scalar/expression boundary updates and return exact before/after receipts."""
    setup = session.settings.setup
    transitions: list[dict] = []
    for zone, upd in sorted(boundary_updates.items()):
        kind = upd['kind']
        group = getattr(setup.boundary_conditions, kind.replace('-', '_'))
        bc = group[zone]
        for field in ('gauge_pressure_pa', 'total_pressure_pa', 'velocity_m_s', 'heat_flux_w_m2'):
            if field not in upd:
                continue
            mapping = _BC_UPDATE_NODES.get((kind, field))
            if mapping is None:
                raise ValueError(f'unsupported_boundary_update:{zone}:{kind}:{field}')
            section, attr = mapping
            node = getattr(getattr(bc, section), attr).value
            before = node.get_state()
            after = apply_scalar_or_expression(node, upd[field], write=write, key=f'{zone}.{field}')
            transitions.append(
                {
                    'transition': 'bc_expression_update' if isinstance(upd[field], str) else 'bc_scalar_update',
                    'zone': zone,
                    'role': upd.get('role'),
                    'field': field,
                    'before': before,
                    'after': after,
                }
            )
            if settings is not None and zone in settings.get('conditions', {}):
                settings['conditions'][zone][field] = upd[field]
                if isinstance(upd.get('expressions'), dict) and field in upd['expressions']:
                    settings['conditions'][zone].setdefault('expressions', {})[field] = upd['expressions'][field]
    return transitions


def apply_restart_transitions(session, settings: dict, methods: dict | None = None) -> list[dict]:
    """Apply explicitly allowlisted case_data restart transitions before read-only verify_setup."""
    allowed = set(settings.get('allowed_transitions') or ())
    if not allowed:
        return []
    setup = session.settings.setup
    transitions: list[dict] = []
    if 'steady_to_transient' in allowed:
        target = _fluent_time_value(
            settings['physics']['time_mode'],
            settings['physics'].get('transient_formulation'),
        )
        before = setup.general.solver.time.get_state()
        if before != target:
            if before != 'steady' or not target.startswith('unsteady-'):
                raise ValueError(f'invalid_steady_to_transient_transition:{before}->{target}')
            setup.general.solver.time.set_state(target)
            after = setup.general.solver.time.get_state()
            _same('restart.time_mode', target, after)
            transitions.append({'transition': 'steady_to_transient', 'before': before, 'after': after})
    if 'bc_expression_update' in allowed:
        if settings.get('named_expressions'):
            apply_named_expressions(session, settings['named_expressions'], write=True)
        updates: dict[str, dict] = {}
        for zone, cond in settings.get('conditions', {}).items():
            expr_fields = cond.get('expressions') or {}
            if not expr_fields:
                continue
            entry = {'kind': cond['kind']}
            for field in expr_fields:
                if field in cond:
                    entry[field] = cond[field]
            if len(entry) > 1:
                updates[zone] = entry
        if updates:
            transitions.extend(apply_boundary_updates(session, updates, write=True, settings=None))
    if methods is not None and transitions:
        methods.setdefault('restart_transitions', []).extend(transitions)
    return transitions


def apply_stage(session, params, *, settings=None, methods=None):
    sol = session.settings.solution
    stage_transitions: list[dict] = []
    if params.get('time_mode'):
        target_mode = params['time_mode']
        formulation = params.get('transient_formulation') or (
            (settings or {}).get('physics', {}).get('transient_formulation')
        )
        target_fluent = _fluent_time_value(target_mode, formulation)
        time_node = session.settings.setup.general.solver.time
        before = time_node.get_state()
        if before != target_fluent:
            time_node.set_state(target_fluent)
            after = time_node.get_state()
            _same('stage.time_mode', target_fluent, after)
            stage_transitions.append(
                {
                    'transition': 'steady_to_transient' if before == 'steady' and target_mode == 'transient' else 'time_mode_switch',
                    'before': before,
                    'after': after,
                }
            )
        if settings is not None:
            settings['physics'] = dict(settings['physics'], time_mode=target_mode)
            if formulation is not None:
                settings['physics']['transient_formulation'] = formulation
            elif target_mode == 'transient':
                settings['physics'].setdefault('transient_formulation', 'second-order-implicit')
    if params.get('boundary_updates'):
        stage_transitions.extend(apply_boundary_updates(session, params['boundary_updates'], write=True, settings=settings))
    if methods is not None and stage_transitions:
        methods.setdefault('stage_transitions', []).extend(stage_transitions)
    if params.get('relaxation'):
        group = sol.controls.under_relaxation
        if not group.is_active() or not params['relaxation'].keys() <= group.get_state().keys():
            raise ValueError('unavailable_stage_relaxation')
        group.set_state(params['relaxation'])
        readback = group.get_state()
        for key, value in params['relaxation'].items():
            _same('stage.relaxation.'+key, value, readback[key])
    for key, group in [('equations', sol.controls.equations), ('discretization', sol.methods.discretization_scheme)]:
        values = params[key]
        if values:
            current = group.get_state()
            missing = sorted(set(values) - set(current))
            if missing:
                raise ValueError(f'unknown_{key}_keys:{missing}:available={sorted(current)}')
            if any(current.get(name) != value for name, value in values.items()):
                group.set_state(values)
            observed = group.get_state()
            for name, value in values.items():
                _same(name, value, observed[name])


def run_stage(session, params, output: Path, *, collect=True):
    sol = session.settings.solution
    # Only the new iteration window, without connection details or launch banner.
    if output.exists():
        raise ValueError('Refusing to overwrite existing transcript')
    session.transcript.start(file_name=str(output), write_to_stdout=False)
    try:
        if params.get('time_step_s') is not None and params.get('num_time_steps') is not None:
            sol.run_calculation.transient_controls.time_step_size.set_state(float(params['time_step_s']))
            sol.run_calculation.dual_time_iterate(
                time_step_count=int(params['num_time_steps']),
                max_iter_per_step=int(params.get('max_iter_per_step', 20)),
            )
        else:
            sol.run_calculation.iterate(iter_count=params['iterations'])
        if not session.application_runtime.is_solution_data_available():
            raise ValueError('Solver produced no solution data')
    finally:
        session.transcript.stop()
    if collect:
        return stage_result(output, params['iterations'])


def stage_result(output: Path, limit: int):
    record = parse_fluent_trn(output)
    last = record['last_coupled_residuals'] or record['last_species_residual']
    if record['divergence_flags']:
        raise ValueError('nan_or_inf' if any('non_finite' in str(x) for x in record['divergence_flags']) else 'divergence')
    if not last:
        raise ValueError('Missing residual history')
    # Fluent may print a pre-existing row at restart. Only a decrease in the remaining
    # iteration counter demonstrates actual work in this stage.
    row = re.compile(r'^\s*(\d+)\s+.+\s+\d+:\d+:\d+\s+(\d+)\s*$')
    stop = re.compile(r'^\s*!\s*(\d+)\s+solution is converged')
    previous = None
    remaining = limit
    converged_at = None
    with output.open(encoding='utf-8', errors='replace') as stream:
        for line in stream:
            low = line.lower()
            if 'negative cell volume' in low or 'negative volume detected' in low:
                raise ValueError('negative_cell_volume')
            if 'license lost' in low or 'license connection lost' in low:
                raise ValueError('license_lost')
            if match := stop.match(line):
                converged_at = int(match[1])
            if match := row.match(line):
                index, left = map(int, match.groups())
                if (left < 0 or remaining - left not in (0, 1)
                        or (previous is not None and index - previous != remaining - left)):
                    raise ValueError('Inconsistent Fluent iteration progress')
                previous, remaining = index, left
    completed = limit - remaining
    converged = previous is not None and previous == converged_at
    if previous != last['iter'] or completed <= 0 or (remaining and not converged):
        raise ValueError('Incomplete iteration history without verified convergence')
    return {'completed': completed, 'initial_iteration': previous - completed, 'last': last,
            'stop': 'converged' if converged else 'iteration_limit', 'pathology': record['pathology_warnings']}


def surface_fluxes(session, settings):
    with surface_reports(session, settings) as sample:
        return sample()


@contextmanager
def surface_reports(session, settings):
    """Reuse native definitions inside one Saga segment. Remove before any case export."""
    if 'regional' in settings:
        from .regional_reports import regional_reports
        with regional_reports(session, settings['regional']) as sample:
            yield sample
        return
    reports = session.settings.solution.report_definitions
    mapping = {}
    created = []
    energy = settings['physics']['energy']
    scale = settings['planar']['integral_scale'] if 'planar' in settings else 1.
    try:
        for zone, bc in settings['conditions'].items():
            if bc['kind'] in ('symmetry', 'axis'):
                continue
            if energy:
                key = f'omp_heat_{len(mapping)}'
                if key in reports.flux.get_object_names():
                    raise ValueError(f'Existing report conflict: {key}')
                report = reports.flux.create(key)
                created.append((reports.flux, key))
                _setting(report.report_type, 'flux-heattransfer', True, zone + '.report_type')
                report.boundaries.set_state([zone])
                mapping[key] = (zone, 'heat_rate_w', None)
            if bc['kind'] == 'wall':
                continue
            fields = [('mass_flow_kg_s', None)]
            for target, label in settings.get('extra_reports', ()):
                if zone == target:
                    fields.append((label, {'pressure_pa': 'pressure', 'speed_m_s': 'velocity-magnitude'}[label]))
            if energy:
                fields.append(('temperature_k', 'temperature'))
            fields.extend(('fractions', name) for name in settings['material'].get('species', []))
            for label, field in fields:
                key = f'omp_surface_{len(mapping)}'
                if key in reports.surface.get_object_names():
                    raise ValueError(f'Existing report conflict: {key}')
                report = reports.surface.create(key)
                created.append((reports.surface, key))
                report.report_type.set_state('surface-massavg' if field else 'surface-massflowrate')
                if field:
                    report.field.set_state(field)
                report.surface_names.set_state([zone])
                mapping[key] = (zone, label, field)
        names = list(mapping)

        def sample():
            values = {}
            for row in reports.compute(report_defs=names):
                values.update(row)
            result = {}
            for key, (zone, label, field) in mapping.items():
                if key not in values or not len(values[key]) or values[key][0] is None:
                    raise LookupError('missing_surface_sample')
                value = float(values[key][0])
                if label in ('mass_flow_kg_s', 'heat_rate_w'):
                    value *= scale
                if not math.isfinite(value):
                    raise ValueError('nan_or_inf')
                entry = result.setdefault(zone, {'fractions': {}})
                if label == 'fractions':
                    entry[label][field] = value
                else:
                    entry[label] = value
            return result

        yield sample
    finally:
        for group, key in reversed(created):
            del group[key]
