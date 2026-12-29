"""SP0 compiler adapter. The worker owns the Fluent cwd, not the Python cwd."""
from __future__ import annotations

from contextlib import contextmanager
from threading import Event

from omp_platform.security import resolve_confined_path
from omp_platform.store import sha256_file
from omp_platform.tx.udf import binary_hashes, library_name, validated_hooks, verify_library, verify_source
from .steady import _choice, _same, _setting


@contextmanager
def _capture(session, path, guard, symbols=()):
    # SP0 reports Done once for host and once for node. Do not stop at the first line.
    missing = set(symbols) or {'omp_sources.c'}
    complete = Event()

    def observe(chunk):
        for line in chunk.splitlines():
            if not symbols and 'omp_sources.c' in line:
                missing.discard('omp_sources.c')
            missing.discard(line.strip())
            if not missing and line.strip() == 'Done.':
                complete.set()

    stream = session.transcript
    guard()
    stream.start(file_name=str(path), write_to_stdout=False)
    try:
        callback = stream.register_callback(observe)
        try:
            yield
            if not complete.wait(timeout=10):
                raise ValueError(f'udf_incomplete_transcript:{path.name}:{sorted(missing)}')
        finally:
            stream.unregister_callback(callback)
    finally:
        guard.check_owner()
        stream.stop()


def compile_and_load(session, run, spec, guard):
    guard()
    source = verify_source(run.parent.parent, spec, check_tools=True)
    work = resolve_confined_path(run/'_fluent_cwd', [run], must_exist=True)
    lib = library_name(spec)
    staged = work/'omp_sources.c'
    if (work/lib).exists() or staged.exists():
        # A retry after a verified empty rollback starts a new solver, but the
        # old compiler outputs still exist. Retain them with their original log.
        previous = guard.udf_retry()
        if (not staged.is_file() or resolve_confined_path(staged, [work]) != staged
                or sha256_file(staged) != spec['udf']['sha256']
                or resolve_confined_path(work/lib, [work]) != work/lib):
            raise ValueError('udf_library_already_exists')
        archive = resolve_confined_path(run/'setup/physics'/previous/'build', [run])
        guard()
        archive.mkdir(exist_ok=False)
        if (work/lib).exists():
            (work/lib).rename(archive/lib)
        staged.rename(archive/staged.name)
    guard()
    with staged.open('xb') as stream:
        stream.write(source.read_bytes())
    digest = sha256_file(staged)
    if digest != spec['udf']['sha256']:
        raise ValueError('udf_staged_source_changed')
    root = resolve_confined_path(run/'setup/physics'/guard.tx_id, [run], must_exist=True)
    log, load = root/'udf-compile.trn', root/'udf-load.trn'
    api = session.tui.define.user_defined
    guard()
    api.use_built_in_compiler('yes')
    with _capture(session, log, guard):
        guard()
        api.compiled_functions('compile', lib, 'yes', staged.name, '', '')
    guard()
    binaries = binary_hashes(run, spec)
    verify_source(run.parent.parent, spec, check_tools=True)
    symbols = {fn for terms in validated_hooks(spec).values() for fn in terms.values()}
    with _capture(session, load, guard, symbols):
        guard()
        api.compiled_functions('load', lib)
    guard()
    evidence = dict(library=lib, source_sha256=digest, dependencies=spec['udf']['dependencies'], binaries=binaries,
                    log=log.relative_to(run).as_posix(), log_sha256=sha256_file(log), load_log_sha256=sha256_file(load))
    verify_library(run, spec, evidence)
    return evidence


def bind_sources(cell, zone, power, cfg, observed, guard):
    hooks = cfg['hooks'].get(zone, {})
    enabled = bool(hooks) or power is not None
    observed[zone+'.sources'] = _setting(cell.sources.enable, enabled, guard, zone+'.sources')
    if not enabled:
        return
    terms = cell.sources.terms
    required = set(hooks)
    if power is not None:
        required.add('energy')
    available = set(terms.get_object_names())
    if not required <= available:
        raise ValueError(f'udf_missing_equations:{zone}:{sorted(required-available)}')
    for equation in sorted(available):
        rows = terms[equation]
        key = f'{zone}.{equation}'
        if equation not in required:
            _same(key+'.count', 0, rows.get_size())
            continue
        if guard is not None:
            guard()
            rows.resize(size=1)
        observed[key+'.count'] = rows.get_size()
        _same(key+'.count', 1, observed[key+'.count'])
        term = rows[0]
        if equation in hooks:
            target = hooks[equation] + '::' + cfg['library']
            observed[key+'.option'] = _choice(term.option, 'udf', guard, key+'.option')
            if target not in term.udf.allowed_values():
                raise ValueError('udf_function_unavailable:' + target)
            observed[key+'.udf'] = _setting(term.udf, target, guard, key+'.udf')
        else:
            observed[key+'.option'] = _choice(term.option, 'value', guard, key+'.option')
            observed[zone+'.power_density_w_m3'] = _setting(term.value, power, guard, key+'.value')


def fresh_session(backend, plan, methods, guard):
    """Guard the library before closing the solver and immediately before loading the Case."""
    run = backend._explicit_work_dir
    spec = plan.spec_ir.extras
    guard()
    verify_library(run, spec, methods['udf_build'])
    session = restart_solver(backend, plan, guard)
    verify_library(run, spec, methods['udf_build'])
    return session


def restart_solver(backend, plan, guard):
    """Replace only the owned solver, preserving transaction checkpoints and source provenance."""
    old = backend._require_session()
    guard()
    result = backend.close_session(wait=30)
    if result['exited'] is not True or result['wait_confirmed'] is not True:
        raise ValueError('solver_exit_unverified')
    guard()
    backend.connect()
    guard()
    session = backend._require_session()
    matrix = guard.host
    if (session is old or session.get_fluent_version().value != matrix['product_version']
            or str(session.application_runtime.get_build_info().build_id) != matrix['build_id']
            or session.health_check.is_serving is not True):
        raise ValueError('solver_restart_host_mismatch')
    guard()
    return session
