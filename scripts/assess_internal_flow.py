"""Recheck completed 3D Runs on disk. Print predictions or compare sealed observations and references."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))

from omp_platform.post.internal_flow import observe_internal_flow
from omp_platform.post.internal_reference import committed, compare_geometry, score_experiment


def assess(runs, *, reference=None, reference_sha256=None, prediction_sha256=None):
    predictions = [observe_internal_flow(path) for path in runs]
    data = json.dumps(predictions, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()
    digest = hashlib.sha256(data).hexdigest()
    if not any((reference,reference_sha256,prediction_sha256)):
        return dict(predictions=predictions, prediction_sha256=digest)
    if not reference or not reference_sha256 or digest != prediction_sha256:
        raise ValueError('expected_matching_observation_and_reference_hashes')
    answer = committed(reference,reference_sha256)
    if all(p['fit'] for p in predictions):
        score = score_experiment(predictions, answer)
    else:
        trial, = predictions
        if 'bend' in trial['grid']:
            raise ValueError('bend_probes_require_a_locked_survey')
        score = dict(recognition=compare_geometry(trial['grid']['geometry'], answer),
                     wall_resolved=trial['wall_resolved'], mass_error=trial['mass_error'])
    return dict(prediction_sha256=digest, reference_sha256=reference_sha256, score=score)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--reference-sha256')
    parser.add_argument('--prediction-sha256')
    parser.add_argument('--grid-receipts', type=Path, nargs=3, help='Three native mesh-check receipts, coarse to fine')
    parser.add_argument('--bend', action='store_true', help='Check a three-level rectangular bend with native inventories')
    parser.add_argument('--steady-solutions', type=Path, nargs=3, help='Matching steady runs, coarse to fine')
    parser.add_argument('--seed-receipt', type=Path, help='Inspect a single steady terminal state')
    parser.add_argument('--seed-solution', type=Path, help='Use a distinct completed Run on the exact seed mesh')
    parser.add_argument('--seed-series', action='store_true', help='Include wall samples and batch continuity history')
    parser.add_argument('--transition-review', action='store_true', help='Review steady trends before a transient study')
    parser.add_argument('--layer-budget', nargs=2, type=int, metavar=('MAX_LAYERS', 'MAX_CELLS'),
                        help='Request fixed-depth prism advice for a verified seed')
    args = vars(parser.parse_args())
    flows = args.pop('steady_solutions')
    bend = args.pop('bend')
    if bend and (flows or not args['grid_receipts']):
        parser.error('Bend preflight requires --grid-receipts without --steady-solutions')
    if flows and not args['grid_receipts']:
        parser.error('Steady comparisons require --grid-receipts')
    native = args.pop('grid_receipts')
    seed = args.pop('seed_receipt')
    solution = args.pop('seed_solution')
    series = args.pop('seed_series')
    transition = args.pop('transition_review')
    budget = args.pop('layer_budget')
    if (solution or series or budget or transition) and not seed:
        parser.error('Seed diagnostics and advice require --seed-receipt')
    if seed:
        if len(args['runs']) != 1 or native or any(args[k] for k in (
                'reference', 'reference_sha256', 'prediction_sha256')):
            parser.error('A seed diagnostic requires a single mesh Run without reference data')
        from omp_platform.post.network_flow import network_seed
        result = network_seed(args['runs'][0], seed, solution, include_series=series, layer_budget=budget,
                              transition=transition)
    elif native:
        from omp_platform.post.network_grid import network_grid_study
        if any(args[k] for k in ('reference', 'reference_sha256', 'prediction_sha256')):
            parser.error('Grid preflight cannot be used to score an experimental reference')
        if bend:
            from omp_platform.post.bend_grid import bend_grid_study
            result = bend_grid_study(args['runs'], native)
        elif flows:
            from omp_platform.post.network_flow import network_flow_study
            result = network_flow_study(args['runs'], native, flows)
        else:
            result = network_grid_study(args['runs'], native)
    else:
        result = assess(**args)
    print(json.dumps(result, indent=2, allow_nan=False))
