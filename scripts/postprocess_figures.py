"""Render frozen boundary pressure series and bounded presentation-only cache revisions."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from postprocess_budget import bounded_worker
from probe_cff_pressure import ROOT, file_record, load, save

WORKER = ROOT / 'packages' / 'omp-fluent-mcp' / 'src' / 'omp_platform' / 'render' / 'fluent_viz_worker.py'


def cache_revision(run: Path, manifest: Path, number: int, scene_name: str, key: str, replacement: str, reason: str) -> None:
    if number not in (1, 2, 3) or key not in ('view', 'title', 'cmap', 'zoom') or not reason.strip():
        raise ValueError('choose a presentation-only change and explain the inspection finding; maximum three revisions')
    manifest = manifest.resolve()
    if not manifest.is_relative_to(run):
        raise ValueError('cached manifest must be under the run')
    work = run / 'figures' / f'revision-{number}'
    data = load(manifest)
    matches = [entry for entry in data['scenes'] if entry['scene']['name'] == scene_name]
    if len(matches) != 1:
        raise ValueError(f'scene is absent or ambiguous: {scene_name}')
    work.mkdir(parents=True, exist_ok=False)
    scene = matches[0]['scene']
    before = scene.get(key)
    scene[key] = float(replacement) if key == 'zoom' else replacement
    files = []
    for entry in data['scenes']:
        for row in entry['surfaces']:
            cache = (manifest.parent / row['npz']).resolve()
            if not cache.is_relative_to(run):
                raise ValueError('cached arrays must be under the run')
            files.append(file_record(cache))
            row['npz'] = os.path.relpath(cache, work)
    manifest_path = work / 'manifest.json'
    save(manifest_path, data)
    record = {'stage': number, 'reason': reason, 'source_manifest': file_record(manifest),
              'source_arrays': files, 'parameter_change': {'scene': scene_name, 'key': key, 'before': before, 'after': scene[key]},
              'fields_selections_and_ranges_preserved': True, 'renders': 'render-receipt.json'}
    result = bounded_worker(run, f'revision-{number}', [sys.executable, '-u', str(WORKER), 'render',
                            '--manifest', str(manifest_path), '--out', str(work)], seconds=90)
    record['process_evidence'] = f'raw/revision-{number}.process.json'
    record['process_status'] = 'OK' if result['returncode'] == 0 and not result['stop_reason'] else 'FAIL'
    record['cache_unchanged'] = all(file_record(Path(row['path'])) == row for row in files)
    save(work / 'revision.json', record)
    if record['process_status'] != 'OK' or not record['cache_unchanged']:
        raise RuntimeError(f'cached revision did not finish inside its contract: {work}')
    print(work)


async def plot_boundary(run: Path, op_id: str) -> None:
    from pyfluent_mcp_compat.adapter_plot import render_xy_plot_tool

    out = run / 'figures/xy'
    out.mkdir(parents=True, exist_ok=False)
    result_file = run / 'derived/ops' / op_id / 'result.json'
    result = load(result_file)
    if result['status'] != 'CONSISTENT':
        raise RuntimeError('boundary XY requires mapped and verified face values')
    kwargs = dict(series=[{'source': row['face_table'], 'label': row['surface'].title()} for row in result['samples']],
                  title='Saved inlet and outlet face pressure', xlabel='Local radius', ylabel='Gauge static pressure',
                  x_units='m', y_units='Pa', invert_y=True, formats=['png', 'pdf', 'svg'],
                  x_definition=result['definitions']['xy_x_definition'], y_definition=result['definitions']['pressure_basis'],
                  out_png=str(out / 'boundary-static-pressure.png'), source_run_dir=str(run))
    save(out / 'request.json', kwargs)
    receipt = await render_xy_plot_tool(None, **kwargs)
    save(out / 'render-receipt.json', receipt)
    if receipt['status'] != 'ok':
        raise RuntimeError(f"XY rendering failed: {receipt.get('message')}")
    print(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    actions = parser.add_subparsers(dest='action', required=True)
    xy = actions.add_parser('xy')
    xy.add_argument('--op-id', required=True)
    cache = actions.add_parser('cache')
    cache.add_argument('--manifest', type=Path, required=True)
    cache.add_argument('--round', type=int, choices=(1, 2, 3), required=True)
    cache.add_argument('--scene', required=True)
    cache.add_argument('--key', required=True)
    cache.add_argument('--value', required=True)
    cache.add_argument('--reason', required=True)
    args = parser.parse_args()
    run = args.run.resolve()
    if args.action == 'xy':
        asyncio.run(plot_boundary(run, args.op_id))
    else:
        cache_revision(run, run / args.manifest, args.round, args.scene, args.key, args.value, args.reason)


if __name__ == '__main__':
    main()
