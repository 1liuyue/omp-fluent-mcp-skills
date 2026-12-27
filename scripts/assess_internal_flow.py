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
        score = dict(recognition=compare_geometry(trial['grid']['geometry'], answer),
                     wall_resolved=trial['wall_resolved'], mass_error=trial['mass_error'])
    return dict(prediction_sha256=digest, reference_sha256=reference_sha256, score=score)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--reference-sha256')
    parser.add_argument('--prediction-sha256')
    print(json.dumps(assess(**vars(parser.parse_args())), indent=2, allow_nan=False))
