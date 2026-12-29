"""Read-only study membership. A plan pin identifies births, not execution rights."""
from __future__ import annotations

from ..spec_identity import canonical_digest
from ..store import RunStore


def member_identity(store: RunStore, anchor=None, *, required=False) -> dict:
    """Bind an explicit Run to its frozen inputs and verified, published B3 lineage.

    Project input bytes and solver handoffs are checked by their respective owners.
    Legacy Runs have no made-up task identity and cannot populate a new active plan.
    """
    with store.read_snapshot() as view:
        frozen = view.verify_spec_snapshot_integrity()
        pin = frozen.get('snapshot_file_sha256')
        if (not frozen['ok'] or not pin or not frozen.get('input_manifest_sha256')
                or pin != view.get_kv('spec_snapshot_sha256')
                or (anchor is not None and frozen != anchor)):
            raise ValueError('member_snapshot_changed')
        run_id = view.get_run_meta(flush_projections=False)['run_id']
        if run_id != store.run_dir.name:
            raise ValueError('member_run_mismatch')
        binding = view.task_identity()
    if required and binding is None:
        raise ValueError('member_lineage_required')
    keys = ('task_id', 'member_id', 'relationship', 'parent_run_id', 'parent_sha256',
            'study_id', 'point_id', 'budget', 'study_core_seconds', 'point_core_seconds')
    return dict(run_id=run_id, snapshot_sha256=pin, input_manifest_sha256=frozen['input_manifest_sha256'],
                lineage_sha256=canonical_digest(binding) if binding else None,
                **{key: (binding or {}).get(key) for key in keys})


def member_assessment(store: RunStore, *, facts=None) -> dict:
    """Reuse the same FULL evidence for a reopened member and its comparison."""
    from ..post.assessment import assess_facts
    from ..post.facts import read_assessment_facts
    facts = facts or read_assessment_facts(store, depth='full', include_history=True)
    if facts.depth != 'full' or facts.run_dir != store.run_dir:
        raise ValueError('wrong_member_facts')
    member_identity(store, facts.anchor)
    return assess_facts(facts, scope='solve')


def member_usage(stores) -> dict:
    """Aggregate read-only execution timing across explicit study member Runs."""
    from ..store import RunStoreError
    from ..store._lineage import resolve_task
    from ..store._usage import _COSTS, _journal, _totals

    seen_dirs = set()
    rows: list[dict] = []
    seen_attempts: set[tuple[str, str]] = set()
    issues: list[dict[str, str]] = []
    members = 0
    for item in stores:
        store = item if isinstance(item, RunStore) else RunStore(item)
        key = str(store.run_dir.resolve())
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        members += 1
        run_id = store.run_dir.name
        if not store.db_path.is_file():
            issues.append(dict(run_id=run_id, reason='missing_member_database'))
            continue
        try:
            with store.read_snapshot() as view:
                anchor = view.verify_spec_snapshot_integrity()
                if not anchor['ok'] or not anchor.get('anchored'):
                    raise RunStoreError('invalid_spec_snapshot')
                root, binding = resolve_task(view)
                if not binding:
                    raise RunStoreError('legacy_unattributed')
                job = view.get_kv('solve_job')
                executed = bool((job and job.get('state') != 'queued') or view.list_transactions())
                with root.read_snapshot() as rview, rview._connect() as conn:
                    entries, _ = _journal(conn, binding)
            member_rows = [
                r for r in entries.values()
                if r.get('member_id') == binding['member_id'] and r.get('state') not in ('cancelled', 'recovery')
            ]
            if not member_rows:
                issues.append(dict(run_id=run_id, reason='unmeasured_execution' if executed else 'missing_execution_attempt'))
                continue
            for r in member_rows:
                aid = (binding['task_id'], r['attempt_id'])
                if aid not in seen_attempts:
                    seen_attempts.add(aid)
                    rows.append(r)
        except (RunStoreError, ValueError, OSError) as exc:
            issues.append(dict(run_id=run_id, reason=str(exc) if str(exc).isidentifier() else type(exc).__name__))

    unproven_issues = [i for i in issues if i['reason'] != 'missing_execution_attempt']
    settled = [r for r in rows if r['state'] == 'settled']
    delivery_rows = [r for r in settled if r.get('operation') in ('render', 'deliver')]
    measured_tot = _totals(settled, {})
    measured = dict(
        execution_seconds=measured_tot['used']['execution_seconds'],
        active_wall_seconds=measured_tot['used']['wall_seconds'],
        core_seconds=measured_tot['used']['core_seconds'],
        peak_sampled_rss_bytes=measured_tot['used']['peak_sampled_rss_bytes'],
    )
    if unproven_issues:
        return dict(
            state='unproven',
            members=members,
            attempts=len(rows),
            settled_attempts=len(settled),
            execution_seconds=None,
            active_wall_seconds=None,
            core_seconds=None,
            peak_sampled_rss_bytes=None,
            measured=measured,
            reserved=dict.fromkeys(_COSTS),
            delivery=dict(execution_seconds=None, attempts=len(delivery_rows)),
            uncertain_attempts=[r['attempt_id'] for r in rows if r['state'] == 'uncertain'],
            issues=issues,
        )
    try:
        full = _totals(rows, {})
    except RunStoreError as exc:
        issues.append(dict(run_id=next(iter(seen_dirs), ''), reason=str(exc)))
        if members == 1:
            issues[-1]['run_id'] = RunStore(next(iter(seen_dirs))).run_dir.name
        return dict(
            state='unproven',
            members=members,
            attempts=len(rows),
            settled_attempts=len(settled),
            execution_seconds=None,
            active_wall_seconds=None,
            core_seconds=None,
            peak_sampled_rss_bytes=None,
            measured=measured,
            reserved=dict.fromkeys(_COSTS),
            delivery=dict(execution_seconds=None, attempts=len(delivery_rows)),
            uncertain_attempts=[],
            issues=issues,
        )
    has_reserved = bool(full['reserved']['execution_seconds'])
    if full['state'] != 'measured':
        state = 'unproven'
    elif issues or has_reserved or not rows:
        state = 'incomplete'
    else:
        state = 'measured'
    complete = state == 'measured'
    del_tot = _totals(delivery_rows, {})
    return dict(
        state=state,
        members=members,
        attempts=full['attempts'],
        settled_attempts=len(settled),
        execution_seconds=full['used']['execution_seconds'] if complete else None,
        active_wall_seconds=full['used']['wall_seconds'] if complete else None,
        core_seconds=full['used']['core_seconds'] if complete else None,
        peak_sampled_rss_bytes=full['used']['peak_sampled_rss_bytes'] if complete else None,
        measured=measured,
        reserved=full['reserved'],
        delivery=dict(
            execution_seconds=del_tot['used']['execution_seconds'] if complete else None,
            attempts=len(delivery_rows),
        ),
        uncertain_attempts=full['uncertain_attempts'],
        issues=issues,
    )
