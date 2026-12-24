"""Deterministic Fluent DEFINE_SOURCE library; no user text enters generated C."""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ..security import resolve_confined_path
from ..store import sha256_file
from .simulation_spec import _Strict


class SourceLaws(_Strict):
    energy_regions: list[str] = Field(default_factory=list)
    drag_kg_m3_s: dict[str, Annotated[float, Field(gt=0)]] = Field(default_factory=dict)


Digest = Annotated[str, StringConstraints(pattern='^[a-f0-9]{64}$')]


class CompiledSources(SourceLaws):
    template: Literal['source-v1']
    rel_path: Literal['inputs/udf/omp_sources.c']
    sha256: Digest
    dependencies: dict[str, Digest]


def compiler_probe():
    """Compilation is only run in a solver transaction; this is a file probe."""
    base = os.getenv('AWP_ROOT242')
    if not base:
        return dict(status='unavailable', missing=['AWP_ROOT242'])
    root = Path(base)/'fluent'
    files = ['fluent24.2.0/src/udf/' + name for name in ('udf.h', 'sconstruct.udf', 'scons_builtin.bat')]
    files += ['ntbin/clang/bin/' + name for name in ('clang-cl.exe', 'lld-link.exe')]
    missing = [name for name in files if not (root/name).is_file() or not (root/name).stat().st_size]
    if missing:
        return dict(status='unavailable', missing=missing)
    return dict(status='ok', dependencies={name: sha256_file(root/name) for name in files})


def render_sources(spec, laws):
    heat = laws['energy_regions']
    drag = laws['drag_kg_m3_s']
    roles = sorted(set(heat) | drag.keys())
    if not roles or len(set(heat)) != len(heat) or not set(roles) <= spec['regions'].keys():
        raise ValueError('udf: require unique declared region targets')
    lines = ['#include "udf.h"']
    hooks = {}
    for index, role in enumerate(roles):
        zone = spec['region_bindings'][role]
        terms = {}
        if role in heat:
            values = [s['power_density_w_m3'] for s in spec['sources'].values()
                      if s['region'] == role and s['kind'] == 'energy']
            if not values or not math.isfinite(sum(values)):
                raise ValueError('udf: require a finite registered heat source for ' + role)
            terms['energy'] = ('0.0', repr(math.fsum(values)))
        if role in drag:
            if spec['regions'][role]['kind'] != 'fluid':
                raise ValueError('udf: drag requires a fluid region')
            coefficient = float(drag[role])
            if not math.isfinite(coefficient) or coefficient <= 0:
                raise ValueError('udf: invalid resistance')
            for axis, component in zip('xyz'[:spec['source']['dimension']], 'UVW'):
                terms[axis+'-momentum'] = (repr(-coefficient), f'dS[eqn] * C_{component}(c,t)')
        hooks[zone] = {}
        for equation, (derivative, value) in terms.items():
            name = f"omp_{index}_{equation.replace('-', '_')}"
            hooks[zone][equation] = name
            lines.extend([f'DEFINE_SOURCE({name}, c, t, dS, eqn)', '{',
                          f'    dS[eqn] = {derivative};', f'    return {value};', '}'])
    return ('\n'.join(lines)+'\n').encode('ascii'), hooks


def source_definition(spec, recipe):
    laws = SourceLaws.model_validate(recipe).model_dump()
    content, _ = render_sources(spec, laws)
    probe = compiler_probe()
    if probe['status'] != 'ok':
        raise ValueError('udf_compiler_unavailable:' + ','.join(probe['missing']))
    return dict(laws, template='source-v1', rel_path='inputs/udf/omp_sources.c',
                sha256=hashlib.sha256(content).hexdigest(), dependencies=probe['dependencies']), content


def emit_source(project, recipe, out):
    import json
    from .simulation_spec import normalize_project
    from .spec_compiler import _unique_fields
    if (not project or not recipe or not out or out.name != 'omp_sources.c'
            or 'inputs' in {part.lower() for part in out.resolve().parts}):
        raise ValueError('Supply --project, --recipe and a new --out omp_sources.c outside inputs')
    spec, _ = normalize_project(json.loads(project.read_bytes(), object_pairs_hook=_unique_fields))
    if spec.get('schema_version') != 3 or 'udf' in spec or spec['source']['kind'] != 'mesh':
        raise ValueError('Require v3 mesh intent without udf')
    cfg, content = source_definition(spec, json.loads(recipe.read_bytes(), object_pairs_hook=_unique_fields))
    hooks = validated_hooks(dict(spec, udf=cfg))
    with out.open('xb') as stream:
        stream.write(content)
    return dict(status='ok', udf=cfg, hooks=hooks, path=str(out))


def validated_hooks(spec):
    cfg = spec['udf']
    if spec.get('schema_version') != 3 or spec.get('execution') != 'regional_solve' or not spec.get('mesh_profile'):
        raise ValueError('udf requires monitored regional_solve with a native mesh quality gate')
    content, hooks = render_sources(spec, cfg)
    if hashlib.sha256(content).hexdigest() != cfg['sha256'] or not cfg['dependencies']:
        raise ValueError('udf_source_template_mismatch')
    return hooks


def check_udf_build_path(path: str | Path, *, max_length: int = 180) -> Path:
    """Reject Windows-hostile UDF compile directories (spaces, non-ASCII, or near-MAX_PATH lengths)."""
    resolved = Path(path).resolve()
    text = str(resolved)
    if not text.isascii():
        raise ValueError(f'udf_build_path_non_ascii:{text}')
    if any(ch.isspace() for ch in text):
        raise ValueError(f'udf_build_path_contains_whitespace:{text}')
    if len(text) > max_length:
        raise ValueError(f'udf_build_path_too_long:{len(text)}>{max_length}')
    return resolved


def verify_source(project, spec, *, check_tools=False):
    cfg = spec['udf']
    validated_hooks(spec)
    path = resolve_confined_path(project/cfg['rel_path'], [project], must_exist=True)
    check_udf_build_path(path.parent)
    if sha256_file(path) != cfg['sha256']:
        raise ValueError('udf_source_changed')
    if check_tools and compiler_probe().get('dependencies') != cfg['dependencies']:
        raise ValueError('udf_compiler_unavailable_or_changed')
    return path


def library_name(spec):
    return 'libomp' + spec['udf']['sha256'][:12]


def binary_hashes(run, spec):
    lib = library_name(spec)
    variants = [f"{spec['source']['dimension']}ddp_{side}" for side in ('host', 'node')]
    cfg = spec['udf']
    dependencies = cfg['dependencies']
    # SP0's streamed log can omit SCons stdout. Verify the actual per-target
    # compiler launcher and build recipe, not the presence of a banner.
    inputs = {'scons.bat': dependencies['fluent24.2.0/src/udf/scons_builtin.bat'],
              'SConstruct': dependencies['fluent24.2.0/src/udf/sconstruct.udf'],
              'omp_sources.c': cfg['sha256']}
    result = {}
    for variant in variants:
        root = run/'_fluent_cwd'/lib/'win64'/variant
        for name, digest in inputs.items():
            if sha256_file(resolve_confined_path(root/name, [run], must_exist=True)) != digest:
                raise ValueError(f'udf_build_input_changed:{variant}:{name}')
        path = resolve_confined_path(root/'libudf.dll', [run], must_exist=True)
        if not path.stat().st_size:
            raise ValueError('empty_udf_binary')
        result[variant] = sha256_file(path)
    return result


def verify_library(run, spec, evidence):
    verify_source(run.parent.parent, spec)
    staged = resolve_confined_path(run/'_fluent_cwd'/'omp_sources.c', [run], must_exist=True)
    log = resolve_confined_path(run/evidence['log'], [run], must_exist=True)
    loaded = resolve_confined_path(log.with_name('udf-load.trn'), [run], must_exist=True)
    hooks = validated_hooks(spec)
    symbols = {fn for terms in hooks.values() for fn in terms.values()}
    if (sha256_file(loaded) != evidence['load_log_sha256'] or
            not symbols <= {line.strip() for line in loaded.read_text('ascii', errors='replace').splitlines()}):
        raise ValueError('udf_export_evidence_changed')
    if (evidence['source_sha256'] != spec['udf']['sha256'] or sha256_file(staged) != evidence['source_sha256']
            or evidence['dependencies'] != spec['udf']['dependencies'] or evidence['library'] != library_name(spec)
            or evidence['binaries'] != binary_hashes(run, spec) or not log.stat().st_size
            or sha256_file(log) != evidence['log_sha256']):
        raise ValueError('udf_library_evidence_changed')


def verify_reload(run, spec, methods):
    verify_library(run, spec, methods['udf_build'])
    audits = methods['settings_audit']
    if (not audits or audits[0]['phase'] != 'post_model_setup' or audits[-1]['phase'] != 'final_reload'
            or methods.get('udf_fresh_session') is not True):
        raise ValueError('missing_udf_restart')
    _, hooks = render_sources(spec, spec['udf'])
    expected = {f'{zone}.{equation}.udf': name + '::' + library_name(spec)
                for zone, terms in hooks.items() for equation, name in terms.items()}
    for snapshot in [methods['regional_settings'], *(row['observed_setup'] for row in audits)]:
        actual = {key: value for key, value in snapshot.items() if key.endswith('.udf')}
        if actual != expected:
            raise ValueError('udf_hook_drift:' + str(sorted(actual.items() ^ expected.items())))
        for key in expected:
            prefix = key.removesuffix('.udf')
            if snapshot.get(prefix+'.count') != 1 or str(snapshot.get(prefix+'.option')).lower() != 'udf':
                raise ValueError('udf_hook_drift:' + prefix)
