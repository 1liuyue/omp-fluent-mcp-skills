"""Measured iterations only. Never infer additional samples from a requested batch size."""
from collections import deque
import math
from statistics import fmean

from .diagnostics import TrendWindow


def _finite(x):
    return type(x) in (int, float) and math.isfinite(x)


class StabilityWindow:
    """One uninterrupted numerical regime. Start a new instance after a settings change."""

    def __init__(self, policy, tolerances):
        self.policy = policy
        self.tolerances = tolerances
        self.history = deque()
        self.trends = TrendWindow(policy)
        self.streak = 0

    def observe(self, iteration, residuals, balances, values):
        cfg = self.policy
        limits = cfg['residual_limits']
        if type(iteration) is not int or iteration < 0 or self.history and iteration <= self.history[-1][0]:
            raise ValueError('non_increasing_iteration')
        if not limits or set(residuals) != set(limits):
            raise ValueError('missing_or_stale_residuals')
        if not all(_finite(x) and x > 0 for x in limits.values()):
            raise ValueError('invalid_residual_limit')
        if not all(_finite(x) and x >= 0 for x in residuals.values()):
            raise ValueError('nan_or_inf')
        if not balances or not all(_finite(x) and x >= 0 and _finite(t) and t >= 0 for x, t in balances.values()):
            raise ValueError('missing_balance_evidence')
        if (not values or values.keys() != self.tolerances.keys()
                or not all(_finite(x) for x in values.values())):
            raise ValueError('missing_or_invalid_observables')
        ratios = {key: residuals[key] / limit for key, limit in limits.items()}
        score = max(ratios.values())
        if not math.isfinite(score):
            raise ValueError('nan_or_inf')
        failed = {k: dict(value=v, limit=t) for k, (v, t) in balances.items() if v > t}
        reasons = []
        if score > 1:
            reasons.append('residuals')
        if failed:
            reasons.append('conservation')
        history = self.history
        history.append((iteration, score, dict(values)))
        span = cfg.get('min_span_iterations', 0)
        minimum = 2 * cfg['window']
        while len(history) > minimum and iteration - history[1][0] >= span:
            history.popleft()
        actual = iteration - history[0][0]
        result = dict(decision='continue', residual_ratio=score, balanced=not failed, reasons=reasons,
                      residual_failures={k: dict(value=residuals[k], limit=limits[k]) for k in ratios if ratios[k] > 1},
                      balance_failures=failed, span_iterations=actual, required_span=span,
                      samples=len(history), required_samples=minimum, required_consecutive=cfg['consecutive'],
                      consecutive=0)
        if len(history) < minimum or actual < span:
            reasons.append('collecting_window')
            result['diagnosis'] = self.trends.observe(iteration, ratios, values, result)
            return result

        middle = len(history) // 2
        checks = {}
        for name, (absolute, relative) in self.tolerances.items():
            series = [sample[name] for _, _, sample in history]
            previous = fmean(series[:middle])
            current = series[middle:]
            tol = absolute + relative * abs(previous)
            drift = abs(previous - fmean(current))
            spread = max(current) - min(current)
            if not all(map(math.isfinite, (tol, drift, spread))):
                raise ValueError('nonfinite_window')
            checks[name] = dict(drift=drift, range=spread, tolerance=tol, stable=max(drift, spread) <= tol)
        stable = all(c['stable'] for c in checks.values())
        if not stable:
            reasons.append('unstable_observables')
        self.streak = self.streak + 1 if not reasons else 0
        scores = [r for _, r, _ in history]
        result.update(stable=stable, stability=checks, consecutive=self.streak,
                      previous_ratio=fmean(scores[:middle]), current_ratio=fmean(scores[middle:]))
        diagnosis = result['diagnosis'] = self.trends.observe(iteration, ratios, values, result)
        # Replay the historical recovery rule for older snapshots only.
        plateau = (diagnosis['signals'] == ['stagnation'] and all(
            'residual:' + k in diagnosis['evidence']['stagnation'] for k, v in ratios.items() if v == score))
        if self.streak >= cfg['consecutive']:
            result['decision'] = 'converged'
            reasons.append('all_checks_passed')
        elif (cfg.get('recovery') and (cfg.get('policy_version') != 3 or plateau) and min(scores) > 1 and
              result['current_ratio'] >= (1 - cfg.get('stagnation_drop', 0.)) * result['previous_ratio']):
            result['decision'] = 'recover'
            reasons.append('stagnation')
        elif not reasons:
            reasons.append('collecting_consecutive')
        return result
