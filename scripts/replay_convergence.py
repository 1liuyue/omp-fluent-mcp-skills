"""Read-only comparison of the current steady defaults against archived single-stage Run batches."""
import argparse
import json
from pathlib import Path

from omp_platform.jobs.convergence import Convergence
from omp_platform.post import parse_fluent_trn
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx.simulation_spec import normalize_project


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
    for row in stage['batches']:
        transcript = resolve_confined_path(store.run_dir / row['transcript'], [store.run_dir], must_exist=True)
        if sha256_file(transcript) != row['sha256'] or row['initial_iteration'] != step or row['completed'] <= 0:
            raise ValueError('inconsistent_batch_history')
        parsed = parse_fluent_trn(transcript)
        step += row['completed']
        if (parsed['divergence_flags'] or parsed['last_coupled_residuals'] != row['last']
                or step != row['last']['iter']):
            raise ValueError('transcript_mismatch')
        if reset or row.get('window_reset'):
            # Preserve the historical settings trajectory. Never pool different control regimes.
            tracker = Convergence.from_spec(spec, 0)
            candidate = None
            later_failures = 0
            restarts.append(step)
        reset = row['decision'] == 'recover'
        result = tracker.sample(row['last']['values'], row['fluxes'], row['age_s'], iteration=step)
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
                window_restarts=restarts, first_residual_pass=first, candidate=candidate, last_sample=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', nargs='+', type=Path)
    print(json.dumps([compare(p) for p in parser.parse_args().runs], indent=2, allow_nan=False))
