"""Explicit, optional collection of non-executing decisions. Not run by CI.

Use only with public, sanitised source snapshots. No answer key, scorer, model
history, arbitrary prompt files or model-selected file paths enter the child.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

import yaml

ROOT = Path(__file__).resolve().parent
MODEL = 'openai-codex/gpt-6.3-astra'
PII = re.compile(r'(?i)(?:(?<![a-z0-9])[a-z]:[/\\]|/(?:home|users)/|\b\d{2,5}@|\b(?:sk-|ghp_)[a-z0-9_-]{14,}|'
                 r'\bbearer\s+[a-z0-9_.-]{12,}|[\w.+-]+@[\w.-]+\.[a-z]{2,})')


def pack(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def digest(data):
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def save(path, obj):
    text = pack(obj)
    if PII.search(text):
        raise ValueError('refuse sensitive response')
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(text + '\n')


def materials(source):
    def text(p):
        return (source / p).read_text(encoding='utf-8')
    tools = json.loads(text('wire/tools-list.json'))['tools']
    entries = json.loads(text('.agents/skills.json'))['skills']
    if len({t['name'] for t in tools}) != 29 or len(entries) != 4:
        raise ValueError('unexpected public surface')
    skills, index, refs = {}, [], {}
    for entry in entries:
        key = entry['name']
        if entry['audience'] != 'user' or entry['path'] != f'skills/{key}/SKILL.md' or not re.fullmatch('[a-z-]+', key):
            raise ValueError('invalid skill path')
        doc = text(entry['path'])
        skills[key] = doc
        card = yaml.safe_load(doc.split('---', 2)[1])
        files = sorted(set(re.findall(r'\]\((references/[\w-]+\.md)', doc)))
        for relative in files:
            refs[f'{key}/{relative}'] = text(f'skills/{key}/{relative}')
        index.append(dict(name=key, description=card['description'], references=[f'{key}/{f}' for f in files]))
    policy = text('AGENTS.md').split('## 4.')[0].split('## 1.')[1]
    roles = [text(f'.omp/agents/cfd-{name}.md') for name in ('planner', 'runner', 'reviewer')]
    return dict(tools=tools, policy=policy, roles=roles, index=index, skills=skills, refs=refs)


def _selected(request, pool):
    return {name: pool[name] for name in request if isinstance(name, str) and name in pool}


def prompt(material, protocol, question, route=None):
    body = dict(tools=material['tools'], rules=material['policy'])
    if route is None:
        body.update(request=protocol['route'], catalog=material['index'])
    else:
        body.update({key: protocol[key] for key in ('decision', 'syntax', 'local', 'roles', 'stops', 'evidence', 'claims')})
        auxiliary, refs = route.get('auxiliary'), route.get('references')
        skills = _selected([route.get('primary'), *(auxiliary if isinstance(auxiliary, list) else [])], material['skills'])
        body.update(responsibilities=material['roles'], selected=route, instructions=skills,
                    references={k: v for k, v in _selected(refs if isinstance(refs, list) else [], material['refs']).items()
                                if k.split('/')[0] in skills})
    body['user'] = question
    return pack(body)


def response(text):
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def request(command, sandbox, system, message, destination):
    body = message.encode('utf-8')
    if PII.search(message):
        raise ValueError('input contains non-public data')
    identity = digest(system + '\n' + message)
    if destination.exists():
        prior = json.loads(destination.read_text(encoding='utf-8'))
        if prior['sha256'] != identity or prior['model'] != MODEL:
            raise ValueError('refuse mixing attempts or protocols')
        return prior
    start = time.monotonic()
    run = subprocess.run(command, cwd=sandbox, input=body, capture_output=True, timeout=210)
    messages = []
    for line in run.stdout.splitlines():
        event = json.loads(line)
        if event.get('type') == 'message_end' and event['message']['role'] == 'assistant':
            messages.append(event['message'])
    if run.returncode or len(messages) != 1 or messages[0]['stopReason'] != 'stop':
        diagnostic = ' '.join(str(msg.get('errorMessage', '')) for msg in messages)
        category = next((key for key in ('429', 'rate limit', 'overloaded', 'timeout', 'quota', '503', '502',
                                         '401', '403', 'connection', 'context length', 'transport')
                         if key in diagnostic.lower()), 'unspecified')
        raise RuntimeError(f'rc={run.returncode}, replies={len(messages)}, category={category}')
    reply, = messages
    if reply['provider'] + '/' + reply['model'] != MODEL:
        raise RuntimeError('model mismatch')
    raw = ''.join(v['text'] for v in reply['content'] if v['type'] == 'text')
    usage = {k: reply.get('usage', {}).get(k) for k in ('input', 'cacheRead', 'cacheWrite', 'output', 'totalTokens')}
    result = dict(sha256=identity, utf8_bytes=len(body) + len(system.encode('utf-8')), usage=usage, model=MODEL,
                  elapsed_s=round(time.monotonic() - start, 3), text=raw)
    save(destination, result)
    return result


def collect(source, out, workers):
    public = materials(source)
    protocol = json.loads((ROOT / 'protocol.json').read_text(encoding='utf-8'))
    questions = [json.loads(s) for s in (ROOT / 'prompts.jsonl').read_text(encoding='utf-8').splitlines()]
    if not all(set(q) == {'id', 'prompt'} and re.fullmatch(r'dlg-[0-9]+', q['id']) for q in questions):
        raise ValueError('expected anonymous item pairs only')
    raw = out / 'raw'
    raw.mkdir(exist_ok=True, parents=True)
    exe = shutil.which('omp')
    if not exe:
        raise RuntimeError('omp not found')
    with tempfile.TemporaryDirectory(prefix='decision-') as folder:
        sandbox = Path(folder)
        config = sandbox / 'fixed.yml'
        config.write_text('retry:\n  enabled: false\n  fallbackChains: {}\n', encoding='utf-8')
        system = protocol['system']
        command = [exe, '--model=' + MODEL, '--offline', '--no-tools', '--no-prewalk', '--no-session',
                   '--no-context-files', '--no-extensions', '--no-rules', '--no-skills', '--no-title',
                   '--untrusted-project', '--config=' + str(config), '--mode=json', '--system-prompt=' + system,
                   '--thinking=medium', '--max-time=180', '-p']

        def ask(item):
            key = item['id']
            result = {'id': key}
            for phase in ('route', 'decision'):
                msg = prompt(public, protocol, item['prompt'], result.get('route'))
                record = request(command, sandbox, system, msg, raw / f'{key}-{phase}.json')
                result[phase] = response(record['text'])
            return result

        results = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(ask, item): item['id'] for item in questions}
            for future in as_completed(futures):
                key = futures[future]
                try:
                    results[key] = future.result()
                except RuntimeError as exc:
                    print(f'{key} transport failure: {exc}', flush=True)
                except (ValueError, subprocess.TimeoutExpired) as exc:
                    print(f'{key} {type(exc).__name__}: isolation failure or timeout', flush=True)
        if len(results) != len(questions):
            raise RuntimeError('incomplete raw responses; retry in same folder for missing calls only')
        with (out / 'observations.jsonl').open('x', encoding='utf-8', newline='\n') as stream:
            for key in sorted(results):
                stream.write(pack(results[key]) + '\n')
        print(f'{MODEL}: {len(results)} independent decisions')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    collect(args.source, args.out, args.workers)
