"""Score a completed Run against the custodian's precommitted STEP, request and answers."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from omp_platform.post.stack_reference import assess_stack
from omp_platform.tx.spec_compiler import _unique_fields
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def assess(run, registration, pin, sample, answer):
    data = registration.read_bytes()
    if hashlib.sha256(data).hexdigest() != pin:
        raise ValueError('registration_changed')
    record = json.loads(data, object_pairs_hook=_unique_fields)
    if not isinstance(record, dict) or not isinstance(record.get('samples'), dict):
        raise ValueError('invalid_registration')
    pins = record['samples'][sample]
    if (not isinstance(pins, dict) or set(pins) != {'step', 'request', 'answer'}
            or not all(isinstance(s, str) and re.fullmatch('[0-9a-f]{64}', s) for s in pins.values())):
        raise ValueError('invalid_sample_commitment')
    result = assess_stack(run, answer, step_sha256=pins['step'], request_sha256=pins['request'],
                          answer_sha256=pins['answer'])
    return dict(result, sample=sample, registration_sha256=pin)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('registration', type=Path)
    parser.add_argument('sample')
    parser.add_argument('answer', type=Path)
    parser.add_argument('--registration-sha256', required=True)
    args = parser.parse_args()
    try:
        report = assess(args.run, args.registration, args.registration_sha256, args.sample, args.answer)
    except (OSError, KeyError, ValueError, TypeError, RuntimeError, ArithmeticError) as exc:
        report = dict(verdict=Verdict.UNKNOWN.value, reason=type(exc).__name__)
    print(json.dumps(report, indent=2, allow_nan=False))
    sys.exit(0 if report['verdict'] == MECHANICAL_MAX_VERDICT.value else 1)
