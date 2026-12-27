"""Read-only comparison of the current steady defaults against archived single-stage Run batches."""
import argparse
import json
import math
from pathlib import Path

from omp_platform.convergence.diagnostics import TrendWindow
from omp_platform.jobs.convergence import Convergence
from omp_platform.memory.incidents import recall_diagnosis
from omp_platform.post import parse_fluent_trn
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx.simulation_spec import normalize_project


def scan_transcript(path, limits):
    """Screen individual uninterrupted steady segments. No conservation or stop inference."""
    if not isinstance(limits, dict) or not limits or any(
            type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in limits.values()):
        raise ValueError('explicit_positive_residual_limits_required')
    previous = tracker = episode = None
    segments = ready = 0
    incidents = []

    def sample(record):
        nonlocal previous, tracker, episode, segments, ready
        step, values = record['iter'], record['values']
        if (not values or not values.keys() <= limits.keys() or len(values) != len(record['columns'])
                or min(values.values()) < 0):
            raise ValueError('invalid_residual_columns_or_values')
        if not previous or step != previous['iter'] + 1 or previous['columns'] != record['columns']:
            tracker = TrendWindow(dict(window=2, min_span_iterations=50))
            segments += 1
            episode = None
        ratios = {k: v / limits[k] for k, v in values.items()}
        if not all(math.isfinite(x) for x in ratios.values()):
            raise ValueError('nonfinite_ratio')
        diagnosis = tracker.observe(step, ratios, {})
        ready += int(diagnosis['trend_ready'])
        episode = recall_diagnosis(None, diagnosis, episode)
        if episode and episode['onset']:
            incidents.append(dict(segment=segments, diagnosis=diagnosis, memory=episode))
        previous = record

    digest = sha256_file(path)
    parsed = parse_fluent_trn(path, on_residual=sample)
    if digest != sha256_file(path):
        raise ValueError('changed_transcript')
    invalid = bool(parsed['divergence_flags'])
    return dict(sha256=digest, residual_only=True, assumed_limits=limits, segments=segments,
                rows=parsed['residual_row_count'], ready_windows=ready, false_convergence='unknown',
                status='divergence_flag' if invalid else 'screened' if ready else 'insufficient_history',
                incidents=[] if invalid else incidents)


def compare(run_dir):
    store = RunStore(run_dir)
    receipt, evidence = verified_solution(store, verify_fields=True)
    path = store.run_dir / 'input/spec-snapshot.json'
    digest = sha256_file(path)
    if digest != store.get_kv('spec_snapshot_sha256'):
        raise ValueError('snapshot_mismatch')
    archive = json.loads(path.read_bytes())
    if 'study_point' in archive['spec'] or len(receipt['stages']) != 1:
        raise ValueError('requires independent, single-stage run without separate study gates')
    stage, = receipt['stages']
    raw = archive['source_spec']
    solution = raw['solution']
    old = solution['stages'][0].get('monitor') or {}
    if not stage.get('batches'):
        raise ValueError('requires recorded batches')
    # Counterfactual on the same trajectory. Do not alter the frozen Run or its acceptance tolerances.
    solution.pop('residual_criteria', None)
    solution['stages'][0]['monitor'] = {
        k: old[k] for k in ('batch_iterations', 'max_sample_age_s', 'observables') if k in old}
    spec, _ = normalize_project(raw)
    tracker = Convergence.from_spec(spec, 0)
    start = step = stage['initial_iteration']
    candidate = first = None
    reset = False
    restarts = []
    later_failures = 0
    episode = None
    incidents = []
    for row in stage['batches']:
        transcript = resolve_confined_path(store.run_dir / row['transcript'], [store.run_dir], must_exist=True)
        if sha256_file(transcript) != row['sha256'] or row['initial_iteration'] != step or row['completed'] <= 0:
            raise ValueError('inconsistent_batch_history')
        parsed = parse_fluent_trn(transcript)
        step += row['completed']
        last = parsed['last_coupled_residuals'] or parsed['last_species_residual']
        if (parsed['divergence_flags'] or last != row['last']
                or step != row['last']['iter']):
            raise ValueError('transcript_mismatch')
        if reset or row.get('window_reset'):
            # Preserve the historical settings trajectory. Never pool different control regimes.
            tracker = Convergence.from_spec(spec, 0)
            episode = None
            candidate = None
            later_failures = 0
            restarts.append(step)
        reset = row['decision'] == 'recover'
        result = tracker.sample(row['last']['values'], row['fluxes'], row['age_s'], iteration=step, measurements=row.get('measurements'))
        episode = recall_diagnosis(store, result['diagnosis'], episode)
        if episode and episode['onset']:
            incidents.append(dict(diagnosis=result['diagnosis'], memory=episode,
                                  historical_decision=row['decision'], metrics=result['metrics']))
        if result['residual_ratio'] <= 1 and first is None:
            first = dict(completed=step-start, metrics=result['metrics'], targets=result['observables'])
        if candidate and result['decision'] != 'converged':
            later_failures += 1
        if not reset and result['decision'] == 'converged' and candidate is None:
            candidate = dict(completed=step-start, metrics=result['metrics'], targets=result['observables'])
    if reset or step - start != stage['completed'] or stage['last'] != row['last']:
        raise ValueError('inconsistent_terminal_step')
    if candidate:
        candidate['absolute_delta'] = {k: abs(v-result['observables'][k]) for k,v in candidate['targets'].items()}
        candidate['subsequent_nonpassing_samples'] = later_failures
    return dict(run_id=store.run_dir.name, snapshot_sha256=digest, evidence=evidence,
                comparison_only=True, scaling_readback=receipt['methods'].get('residual_basis'),
                tested_policy=tracker.policy, original_completed=stage['completed'], original_stop=stage['stop'],
                window_restarts=restarts, first_residual_pass=first, candidate=candidate, last_sample=result,
                incidents=incidents)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', type=Path)
    parser.add_argument('--transcript-limits', type=json.loads,
                        help='Screen steady .trn files only, with an explicit JSON map of equation limits')
    args = parser.parse_args()
    results = [compare(p) if args.transcript_limits is None else scan_transcript(p, args.transcript_limits)
               for p in args.paths]
    print(json.dumps(results, indent=2, allow_nan=False))
