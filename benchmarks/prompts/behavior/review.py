"""Offline replay for the two-turn decision experiment. Never invokes a model."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from scripts.evaluate_behavior import CORPUS, evaluate, records
from .collect import MODEL, digest, materials, pack, prompt, response


def _total(rows, *keys):
    values = [row.get(key) for row in rows for key in keys]
    return sum(values) if all(type(x) is int and x >= 0 for x in values) else None


def replay(folder, material, protocol, item, observed):
    key = item['id']
    system = protocol['system']
    turns, answer = [], {'id': key}
    for phase in ('route', 'decision'):
        raw = json.loads((folder / f'{key}-{phase}.json').read_text(encoding='utf-8'))
        if raw['model'] != MODEL:
            raise ValueError(f'{key}: model mismatch')
        body = prompt(material, protocol, item['prompt'], answer.get('route'))
        if (raw['sha256'] != digest(system + '\n' + body)
                or raw['utf8_bytes'] != len((system + body).encode())):
            raise ValueError(f'{key}: input mismatch')
        answer[phase] = response(raw['text'])
        turns.append(raw)
    if pack(answer) != pack(observed):
        raise ValueError(f'{key}: answer mismatch')
    usage = [turn['usage'] for turn in turns]
    return dict(input_tokens=_total(usage, 'input', 'cacheRead', 'cacheWrite'),
                cached_read_tokens=_total(usage, 'cacheRead'), output_tokens=_total(usage, 'output'),
                total_tokens=_total(usage, 'totalTokens'), utf8_bytes=_total(turns, 'utf8_bytes'))


def review(source, out):
    public = materials(source)
    protocol = json.loads((CORPUS / 'protocol.json').read_text(encoding='utf-8'))
    questions = records(CORPUS / 'prompts.jsonl')
    answers = records(out / 'observations.jsonl')
    if answers.keys() != questions.keys():
        raise ValueError('incomplete model responses')
    counts = {k: replay(out / 'raw', public, protocol, item, answers[k]) for k, item in questions.items()}
    groups = {}
    for split in ('development', 'holdout', None):
        scores = evaluate(answers, split=split)
        selected = [counts[row['id']] for row in scores['cases']]
        groups[split or 'all'] = dict(metrics=scores['decision_metrics'], false_positive_count=scores['false_positive_count'],
                                      consumption={k: _total(selected, k) for k in selected[0]})
    return dict(model=MODEL, tools_sha256=digest(pack(public['tools'])),
                observations_sha256=hashlib.sha256((out / 'observations.jsonl').read_bytes()).hexdigest(),
                groups=groups, per_item=counts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    print(json.dumps(review(args.source, args.out), indent=2, allow_nan=False))
