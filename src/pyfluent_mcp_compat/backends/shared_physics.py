"""Live flow model, chemistry and boundary settings for the common setup path."""
from __future__ import annotations

from .shared_boundaries import apply_wall_momentum, choice_node as _choice, same_value as _same
from .shared_expressions import apply_scalar_or_expression, boundary_value


def energy_options(models, *, write):
    """Verify pressure-based total energy terms after ideal-gas material binding."""
    def heating_nodes():
        for parent, name in ((models.viscous.options, 'viscous_heating'),
                             (models.energy, 'viscous_dissipation')):
            if parent.is_active():
                node = getattr(parent, name)
                if node.is_active():
                    yield name, node

    if write:
        for _, node in heating_nodes():
            if node.get_state() is not True and not node.is_read_only():
                node.set_state(True)
    result = {name: node.get_state() for name, node in heating_nodes()}
    if not result or any(value is not True for value in result.values()):
        raise ValueError(f'viscous_heating_unverified:{result!r}')
    for name in ('pressure_work', 'kinetic_energy', 'inlet_diffusion'):
        node = getattr(models.energy, name)
        if node.is_active():
            value = node.get_state()
            _same(name, True, value)
            result[name] = value
    return result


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
        if sst := physics.get('sst_options'):
            options = visc.options
            curvature = options.curvature_correction
            observe(getattr(curvature, 'enabled', curvature), sst['curvature_correction'], 'sst.curvature_correction')
            observe(options.production_kato_launder_enabled, sst['production_kato_launder'], 'sst.production_kato_launder')
            observe(options.production_limiter.enabled, sst['production_limiter'], 'sst.production_limiter')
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


def _flow_boundaries(setup, physics, conditions, species, write, observe, snapshot, *, dimension: int = 3, cells=None, guard=None, vof=False):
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
        if guard:
            guard()
        kind = condition['kind']
        if kind not in groups:
            group = getattr(setup.boundary_conditions, kind.replace('-', '_'))
            groups[kind] = group, set(group.get_object_names() if hasattr(group, 'get_object_names') else group)
        group, names = groups[kind]
        if zone not in names:
            raise ValueError(f'{zone}: missing {kind} boundary')
        if kind != 'wall' or 'owner' not in condition:
            snapshot[zone + '.kind'] = kind
        bc = group[zone]
        if kind in ('symmetry', 'axis'):
            continue
        if vof:
            bc = bc.phase['mixture']
        if kind == 'wall':
            owner = condition.get('owner')
            if owner is None or cells[owner]['kind'] == 'fluid':
                apply_wall_momentum(bc, zone, condition, dimension=dimension, write=write, observed=snapshot)
            thermal_key = zone + ('.thermal_condition' if owner is None else '.thermal')
            if 'heat_flux_w_m2' in condition:
                snapshot[thermal_key] = _choice(bc.thermal.thermal_condition, 'heat flux', write, zone)
                snapshot[zone + '.heat_flux_w_m2'] = apply_scalar_or_expression(
                    bc.thermal.heat_flux.value, boundary_value(condition, 'heat_flux_w_m2'),
                    write=write, key=zone + '.heat_flux_w_m2')
            elif 'temperature_k' in condition:
                snapshot[thermal_key] = _choice(bc.thermal.thermal_condition, 'temperature', write, zone)
                observe(bc.thermal.temperature.value, condition['temperature_k'], zone + '.temperature_k')
            elif 'heat_transfer_coefficient_w_m2_k' in condition:
                snapshot[thermal_key] = _choice(bc.thermal.thermal_condition, 'convection', write, zone)
                for attr, key in (('heat_transfer_coeff', 'heat_transfer_coefficient_w_m2_k'),
                                  ('free_stream_temp', 'ambient_temperature_k')):
                    observe(getattr(bc.thermal, attr).value, condition[key], zone + '.' + key)
            elif owner is not None and physics['energy']:
                raise ValueError(f'{zone}: thermal wall condition required')
            continue
        if kind == 'pressure-far-field':
            snapshot[zone + '.gauge_pressure_pa'] = apply_scalar_or_expression(
                bc.momentum.gauge_pressure.value, boundary_value(condition, 'gauge_pressure_pa'),
                write=write, key=zone + '.gauge_pressure_pa'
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
                getattr(bc.momentum, attr).value, boundary_value(condition, field), write=write, key=zone + '.' + field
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
