"""Decisions over successive measured batches of one fixed equation set."""
from collections import deque
import math
from statistics import fmean

from omp_platform.post.solve_evidence import conservation_metrics


class Convergence:
    def __init__(self, policy, settings):
        criteria = settings.get('residual_criteria', {})
        self.policy = {**policy, 'residual_limits': {k: min(v, criteria.get(k, v))
                                                     for k,v in policy['residual_limits'].items()}}
        self.spec = {'boundaries': settings['conditions'], 'bindings': {z: {'zone': z} for z in settings['conditions']},
                     'physics': settings['physics'], 'fluid': settings['material']}
        self.tolerances = settings['tolerances']
        self.observables = {name: (settings['roles'][obs['role']], obs)
                            for name, obs in policy.get('observables', {}).items()}
        self.history = deque(maxlen=2 * policy['window'])
        self.streak = 0

    def sample(self, residuals, fluxes, age_s):
        cfg = self.policy
        limits = cfg['residual_limits']
        if set(residuals) != set(limits) or not 0 <= age_s <= cfg['max_sample_age_s']:
            raise ValueError('missing_or_stale_residuals')
        if any(not math.isfinite(x) or x < 0 for x in residuals.values()):
            raise ValueError('nan_or_inf')
        score = max(residuals[k] / limit for k, limit in limits.items())
        metrics = conservation_metrics(self.spec, fluxes)
        valid = True
        for name, value in metrics.items():
            if name.startswith('species:'):
                if value is None and 'species_absolute_tol_kg_s' in self.tolerances:
                    continue
                key = 'species_balance_rel_tol'
            elif name.startswith('absolute:'):
                key = 'species_absolute_tol_kg_s'
            else:
                key = name.removesuffix('err') + 'tol'
            if value is None or key not in self.tolerances:
                raise ValueError(f'missing_balance_evidence:{name}')
            valid &= value <= self.tolerances[key]
        rates = {z: v['mass_flow_kg_s'] for z, v in fluxes.items() if 'mass_flow_kg_s' in v}
        values = {}
        for name, (zone, obs) in self.observables.items():
            sample = fluxes[zone]
            value = sample['fractions'][obs['species']] if obs['field'] == 'mass_fraction' else sample[obs['field']]
            if not math.isfinite(value):
                raise ValueError('nan_or_inf')
            values[name] = value
        if not math.isfinite(score):
            raise ValueError('nan_or_inf')
        self.history.append((score, rates, values))
        result = {'decision': 'continue', 'metrics': metrics, 'residual_ratio': score, 'balanced': valid,
                  'observables': values}
        n = cfg['window']
        if len(self.history) < 2*n:
            return result
        def settled(window, absolute, relative):
            previous, current = fmean(window[:n]), fmean(window[n:])
            tol = absolute + relative * abs(previous)
            return abs(previous-current) <= tol and max(window[n:])-min(window[n:]) <= tol

        stable = all(settled([r[z] for _, r, _ in self.history], cfg['absolute_tol_kg_s'], cfg['relative_tol'])
                     for z in rates)
        for name, (_, obs) in self.observables.items():
            stable &= settled([v[name] for _, _, v in self.history], obs['absolute_tol'], obs['relative_tol'])
        self.streak = self.streak+1 if score <= 1 and valid and stable else 0
        result.update(stable=stable, consecutive=self.streak)
        scores = [s for s, _, _ in self.history]
        result.update(previous_ratio=fmean(scores[:n]), current_ratio=fmean(scores[n:]))
        if self.streak >= cfg['consecutive']:
            result['decision'] = 'converged'
        elif (cfg['recovery'] and min(scores) > 1 and
              result['current_ratio'] >= (1 - cfg.get('stagnation_drop', 0.)) * result['previous_ratio']):
            result['decision'] = 'recover'
        return result
