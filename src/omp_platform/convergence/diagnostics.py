"""Version 3 advisory diagnostics for uninterrupted, measured steady samples."""
from collections import deque
import math
from statistics import fmean


def _is_log_divergence(series):
    """Detect both strict monotonic and sawtooth exponential divergence in log10 space."""
    if len(series) < 4 or any(not math.isfinite(v) or v <= 0 for v in series) or series[-1] <= 1:
        return False, 0.0
    logs = [math.log10(v) for v in series]
    gain = logs[-1] - logs[0]
    if gain < 1.0:
        return False, gain
    if all(y > x for x, y in zip(series, series[1:])):
        return True, gain
    mid = len(series) // 2
    a, b = series[:mid], series[mid:]
    log_a, log_b = logs[:mid], logs[mid:]
    return (fmean(log_b) - fmean(log_a) >= 0.4 and max(b) >= 2.0 * max(a) and min(b) >= min(a)), gain


def _swings(series, threshold):
    """Count direction changes after excursions of at least threshold, including slow cycles."""
    low = high = series[0]
    direction = changes = 0
    for value in series[1:]:
        low, high = min(low, value), max(high, value)
        if direction != 1 and value - low >= threshold:
            changes += int(direction != 0)
            direction, high = 1, value
        elif direction != -1 and high - value >= threshold:
            changes += int(direction != 0)
            direction, low = -1, value
    return changes


def _shape(series, tolerance=None):
    middle = len(series) // 2
    a, b = series[:middle], series[middle:]
    previous, current = fmean(a), fmean(b)
    first, last = max(a) - min(a), max(b) - min(b)
    threshold = .1 * fmean(series) if tolerance is None else tolerance
    turns = _swings(series, threshold) if threshold > 0 else 0
    stats = dict(previous=previous, current=current, minimum=min(series), maximum=max(series),
                 previous_range=first, current_range=last, previous_peak=max(a), current_peak=max(b),
                 reversals=turns, excursion_threshold=threshold)
    # Reject isolated spikes, strongly decaying transients and sub-tolerance noise.
    sustained = (turns >= 3 and _swings(a, threshold) >= 1 and _swings(b, threshold) >= 1
                 and last >= .6 * first
                 and stats['maximum'] - stats['minimum'] >= 2 * threshold)
    if tolerance is None:
        sustained = sustained and max(b) >= .7 * max(a)
    return stats, sustained


class TrendWindow:
    """Ratios are per equation. Only joint, aligned evidence may indicate false convergence."""

    def __init__(self, policy):
        self.required = max(6, 2 * policy['window'])
        self.span = policy.get('min_span_iterations', 0)
        self.drop = policy.get('stagnation_drop', .02)
        self.history = deque()
        self.conflicts = {}

    def observe(self, iteration, ratios, values, row=None):
        history = self.history
        history.append((iteration, ratios, dict(values)))
        while len(history) > self.required and iteration - history[1][0] >= self.span:
            history.popleft()
        span = iteration - history[0][0]
        ready = len(history) >= self.required and span >= self.span
        evidence = {}
        checks = row.get('stability', {}) if row else {}
        if ready:
            for name in ratios:
                series = [r[name] for _, r, _ in history]
                if max(series) <= 1:
                    continue
                stats, cycles = _shape(series)
                low, high = stats['minimum'], stats['maximum']
                before, after = stats['previous'], stats['current']
                diverging, log_gain = _is_log_divergence(series)
                if diverging:
                    stats['log10_gain'] = log_gain
                    signal = 'divergence'
                elif cycles:
                    signal = 'oscillation'
                elif (low > 1 and high - low <= .1 * before
                      and abs(after - before) <= self.drop * before):
                    signal = 'stagnation'
                else:
                    continue
                evidence.setdefault(signal, {})['residual:' + name] = stats
            for name, check in checks.items():
                if not check['stable']:
                    stats, cycles = _shape([v[name] for _, _, v in history], check['tolerance'])
                    if cycles:
                        evidence.setdefault('oscillation', {})[name] = stats

        # A single bad sample or an incomplete stability window is not a persistent contradiction.
        failures = {'balance:' + k: v for k, v in row['balance_failures'].items()} if row else {}
        failures.update({k: v for k, v in checks.items() if not v['stable']})
        self.conflicts = ({k: self.conflicts.get(k, 0) + 1 for k in failures}
                          if row and row['residual_ratio'] <= 1 else {})
        for name, count in self.conflicts.items():
            if count >= 3:
                evidence.setdefault('false_convergence', {})[name] = dict(failures[name], consecutive=count)
        signals = [k for k in ('divergence', 'oscillation', 'false_convergence', 'stagnation') if k in evidence]
        return dict(signals=signals, evidence=evidence, trend_ready=ready, samples=len(history),
                    span_iterations=span, first_iteration=history[0][0], iteration=iteration,
                    advisory_only=True)


def monitor_diagnosis(row, *, job_state=None):
    """Expose the final decision after study gates, never turn a diagnostic into acceptance."""
    if not row or not row.get('diagnosis'):
        return dict(state='unknown', signals=[], advisory_only=True)
    diagnosis = row['diagnosis']
    state = row['decision']
    if state == 'continue':
        state = 'stabilizing' if row['residual_ratio'] <= 1 else 'monitoring'
    if 'iteration_limit' in row['reasons']:
        state = 'iteration_limit'
    if job_state in ('blocked', 'unknown-interrupted', 'resumable', 'interrupting'):
        state = job_state
    return dict(diagnosis, state=state, reasons=row['reasons'], memory=row.get('diagnostic_memory'))
