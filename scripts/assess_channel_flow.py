"""Compare three immutable Runs with a separately sealed pressure-drop answer."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from omp_platform.post.channel_study import convergence_grid, observe_channel, score_channel
from omp_platform.tx.spec_compiler import _unique_fields
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def assess(runs, registration, sample, pin, answer=None):
    data = registration.read_bytes()
    if hashlib.sha256(data).hexdigest() != pin:
        raise ValueError('registration_changed')
    record = json.loads(data, object_pairs_hook=_unique_fields)
    if not isinstance(record, dict) or not isinstance(record.get('samples'), dict):
        raise ValueError('invalid_channel_registration')
    pins = record['samples'][sample]
    if (len(runs) != 3 or not isinstance(pins, dict) or set(pins) != {'contour','request','answer'}
            or not all(isinstance(v,str) and re.fullmatch('[0-9a-f]{64}',v) for v in pins.values())):
        raise ValueError('invalid_channel_commitment')
    rows = [observe_channel(run,pins) for run in runs]
    grid = convergence_grid(rows)
    if 'criteria' in record:
        mesh = record['criteria']['mesh']
        counts = sorted(r['grid']['ny'] for r in rows)
        requested = sorted(mesh['transverse']*factor for factor in mesh['refinements'])
        if counts != requested or any(r['grid']['stretch'] != mesh['stretch']
                                      or r['grid']['cell_count'] > mesh['max_cells'] for r in rows):
            raise ValueError('registered_channel_grids_mismatch')
    result = dict(sample=sample, registration_sha256=pin, runs=rows, grid=grid,
                  answer_opened=False, verdict=Verdict.UNKNOWN.value)
    if answer is not None:
        score = score_channel(rows,answer,sha256=pins['answer'])
        result.update(answer_opened=True, answer_sha256=pins['answer'], **score)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('registration',type=Path)
    parser.add_argument('sample')
    parser.add_argument('runs',type=Path,nargs=3)
    parser.add_argument('--registration-sha256',required=True)
    parser.add_argument('--answer',type=Path)
    args = parser.parse_args()
    try:
        report = assess(args.runs,args.registration,args.sample,args.registration_sha256,args.answer)
    except (KeyError, ValueError, OSError, TypeError, RuntimeError, ArithmeticError) as exc:
        report = dict(verdict=Verdict.UNKNOWN.value, reason=type(exc).__name__)
    print(json.dumps(report,indent=2,allow_nan=False))
    sys.exit(0 if report['verdict']==MECHANICAL_MAX_VERDICT.value or
             (args.answer is None and 'grid' in report) else 1)
