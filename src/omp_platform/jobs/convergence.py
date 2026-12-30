"""Map signed port samples into the shared convergence window."""
from omp_platform.convergence.criteria import joint_monitor, measured_targets
from omp_platform.convergence.window import StabilityWindow
from omp_platform.post.solve_evidence import _balance_limits, conservation_metrics
from omp_platform.tx.case_spec_ir import is_finite_number
from omp_platform.tx.far_field import far_field_reference


def monitor_settings(spec, index):
    stage = spec["execution"]["stages"][index]
    boundaries = spec["expanded_boundaries"]
    roles = {role: bc["zone"] for role, bc in boundaries.items()}
    physics = spec["physics"]
    limits = spec["acceptance"]["relative_tolerances"]
    species = physics["species"]
    return dict(
        measurements={name: dict(absolute_tol=obs["monitor_tol"]) if "monitor_tol" in obs else {}
                      for name, obs in spec["observations"].items()},
        graph={key: spec[key] for key in ('expanded_boundaries', 'physics', 'acceptance', 'materials',
                                          'topology', 'characteristic_length', 'source', 'sources') if key in spec},
        conditions={bc["zone"]: dict(bc["values"], kind=bc["kind"]) for bc in boundaries.values()},
        physics=dict(physics["flow"], energy=physics["thermal"]["enabled"]),
        material=dict(species=species["components"] if species["enabled"] else []),
        tolerances=_balance_limits(spec),
        roles=roles, residual_criteria=stage["monitor"]["residual_limits"],
        extra_reports=sorted({(roles[obs[key]], obs["field"])
                              for obs in stage["monitor"]["observables"].values()
                              for key in ("role", "reference_role") if key in obs
                              if obs["field"] in ("pressure_pa", "speed_m_s")}))


class Convergence:
    @classmethod
    def from_spec(cls, spec, index):
        return cls.for_settings(spec["execution"]["stages"][index]["monitor"], monitor_settings(spec, index))

    @classmethod
    def for_settings(cls, policy, settings):
        policy = joint_monitor(policy, settings.get('measurements', {}))
        return cls(policy, settings)

    def __init__(self, policy, settings):
        criteria = settings.get('residual_criteria', {})
        if 'policy_version' in policy:
            if policy['policy_version'] not in (2, 3) or criteria != policy['residual_limits']:
                raise ValueError('inconsistent_frozen_residual_policy')
            self.policy = policy
        else:
            # Existing unversioned receipts must replay under the original stricter-of-two rule.
            limits = {k: min(v, criteria.get(k, v)) for k, v in policy['residual_limits'].items()}
            self.policy = dict(policy, residual_limits=limits)
            self.policy.pop('min_span_iterations', None)
        self.spec = settings["graph"]
        self.tolerances = settings['tolerances']
        self.roles = settings.get('roles', {})
        self.observables = policy.get('observables', {})
        monitored = {'mass_flow:' + z: (policy['absolute_tol_kg_s'], policy['relative_tol'])
                     for z, bc in settings['conditions'].items() if bc['kind'] not in ('symmetry', 'axis', 'wall')}
        monitored.update({'target:' + name: (obs['absolute_tol'], obs['relative_tol'])
                          for name, obs in self.observables.items()})
        self.window = StabilityWindow(self.policy, monitored)

    def sample(self, residuals, fluxes, age_s, *, iteration=None, measurements=None):
        if not is_finite_number(age_s) or not 0 <= age_s <= self.policy['max_sample_age_s']:
            raise ValueError('missing_or_stale_residuals')
        if iteration is None:
            if 'policy_version' in self.policy:
                raise ValueError('missing_iteration')
            iteration = self.window.history[-1][0] + 1 if self.window.history else 1
        if self.spec['physics'].get('flow', {}).get('solver') == 'none':
            from ..post.conservation import solid_heat_metrics
            metrics = solid_heat_metrics(self.spec, fluxes)
            measurements = fluxes['metrics']
        else:
            metrics = conservation_metrics(self.spec, fluxes)
        balances = {}
        for name, value in metrics.items():
            if name == 'total_enthalpy_balance_rel_err':
                if value is None:
                    raise ValueError(f'missing_balance_evidence:{name}')
                balances[name] = (value, self.tolerances.get('energy_balance_rel_tol', 0.01))
                continue
            if name.startswith('species:'):
                if value is None and 'species_absolute_tol_kg_s' in self.tolerances:
                    continue
                key = 'species_balance_rel_tol'
            elif name.startswith('absolute:'):
                key = 'species_absolute_tol_kg_s'
            else:
                key = name.replace('_err', '_tol')
            if value is None or key not in self.tolerances:
                raise ValueError(f'missing_balance_evidence:{name}')
            balances[name] = (value, self.tolerances[key])
        rates = {'mass_flow:' + z: v['mass_flow_kg_s'] for z, v in fluxes.items() if 'mass_flow_kg_s' in v}
        values = measured_targets(self.observables, measurements)
        for name, obs in self.observables.items():
            if 'measurement' in obs:
                continue
            sample = fluxes[self.roles[obs['role']]]
            value = sample['fractions'][obs['species']] if obs['field'] == 'mass_fraction' else sample[obs['field']]
            if not is_finite_number(value):
                raise ValueError('nan_or_inf')
            if 'reference_role' in obs:
                ref = fluxes[self.roles[obs['reference_role']]]['pressure_pa']
                if not is_finite_number(ref):
                    raise ValueError('nan_or_inf')
                value -= ref
            values[name] = value
        rates.update({'target:' + name: value for name, value in values.items()})
        result = self.window.observe(iteration, residuals, balances, rates)
        return dict(result, metrics=metrics, observables=values)
