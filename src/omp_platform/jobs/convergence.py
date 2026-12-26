"""Map signed port samples into the shared convergence window."""
from omp_platform.convergence.window import StabilityWindow
from omp_platform.post.solve_evidence import conservation_metrics
from omp_platform.tx.case_spec_ir import is_finite_number


class Convergence:
    @classmethod
    def from_spec(cls, spec, index):
        solution = spec['solution']
        if spec.get('execution') == 'regional_solve':
            from ..tx.regional_setup import regional_contract
            from ..post.regional_balance import RegionalConvergence
            return RegionalConvergence(solution['stages'][index]['monitor'], regional_contract(spec))
        roles = {role: b['zone'] for role, b in spec['bindings'].items()}
        return cls(solution['stages'][index]['monitor'], {
            'conditions': {roles[k]: bc for k, bc in spec['boundaries'].items()},
            'physics': spec['physics'], 'material': spec['fluid'], 'tolerances': spec['tolerances'],
            'reference_values': spec.get('reference_values'), 'operating_point': spec.get('operating_point', {}),
            'dimension': spec.get('source', {}).get('dimension'),
            'roles': roles, 'residual_criteria': solution['residual_criteria']})

    @classmethod
    def for_settings(cls, policy, settings):
        if 'regional' in settings:
            from ..post.regional_balance import RegionalConvergence
            return RegionalConvergence(policy, settings['regional'])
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
        self.spec = {'boundaries': settings['conditions'], 'bindings': {z: {'zone': z} for z in settings['conditions']},
                     'physics': settings['physics'], 'fluid': settings['material'], 'tolerances': settings['tolerances']}
        self.spec.update(reference_values=settings.get('reference_values'), operating_point=settings.get('operating_point', {}),
                         source={'dimension': settings.get('dimension')})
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
        values = {}
        for name, obs in self.observables.items():
            if 'measurement' in obs:
                value = (measurements or {}).get(obs['measurement'])
                if not is_finite_number(value):
                    raise ValueError('invalid_monitored_measurement:' + obs['measurement'])
                values[name] = value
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
