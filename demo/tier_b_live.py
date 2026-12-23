"""Fresh, operator-approved public regression runs through the production MCP dispatcher."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import tempfile

from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.profile import record_qualification
from pyfluent_mcp_compat.server import OmpMcpServer
if __package__:
    from .tier_b_inputs import prepare_project
else:
    from tier_b_inputs import prepare_project

ROOT = Path(__file__).resolve().parent


def _call(server, name, **args):
    result = server.call_tool(name, args)
    if result['status'] not in ('ok', 'preview', 'committed'):
        raise ValueError(f'{name}: {result}')
    return result


def prepare(variant=False):
    output = ROOT / '.runs'
    output.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='m1-', dir=output))
    server = OmpMcpServer(allowed_roots=[root])
    proposals = []
    for i, definition in enumerate(sorted((ROOT / 'tier-b').glob('0[12]-*')), 1):
        project = prepare_project(root, definition, variant=variant)
        # Isolated native-stop qualification. Do not inherit this tight regression into engineering runs.
        path = project / 'project.json'
        raw = json.loads(path.read_bytes())
        raw['solution']['stages'][0]['monitor'] = None
        if raw['source']['dimension'] == 2:
            raw['solution']['residual_criteria'] = dict.fromkeys(('continuity', 'x-velocity', 'y-velocity'), 1e-10)
            raw['origin'] = 'Native analytic profile regression only: tight flow residuals for reference comparison'
        path.write_text(json.dumps(raw, indent=2), encoding='utf-8')
        run = project / 'runs' / f'{root.name}-b0{i}'
        args = {'run_dir': str(run)}
        _call(server, 'create_run', **args, decision='Qualification of frozen public regression')
        _call(server, 'set_workflow_phase', **args, layer='frame')
        proposal = server.call_tool('grant_manage', {**args, 'action': 'propose', 'scope': 'write-approved',
                                                       'allow_actions': ['solve', 'qualify']})
        if proposal['status'] != 'pending-human':
            raise ValueError(proposal)
        proposals.append({'run_dir': str(run), 'command': proposal['approval_command'] + ' --require-tty'})
    return {'status': 'pending-human', 'runs': proposals}


def assess(run, spec, receipt):
    if __package__:
        from .run_tier_b import _channel_metrics
    else:
        from run_tier_b import _channel_metrics
    final = run / 'solve' / 'final'
    reference = run.parent.parent / 'inputs' / 'reference'
    scenario = json.loads((reference / 'scenario.json').read_text(encoding='utf-8'))
    tol = json.loads((reference / 'tolerances.json').read_text(encoding='utf-8'))
    for kind in ('cas', 'dat'):
        if receipt[kind + '_sha256'] != sha256_file(final / f'final.{kind}.h5'):
            raise ValueError('Artifact hash mismatch')
    by_role = {role: receipt['fluxes'][binding['zone']] for role, binding in spec['bindings'].items()
               if spec['boundaries'][role]['kind'] not in ('wall', 'symmetry')}
    for role, row in by_role.items():
        flow = row['mass_flow_kg_s']
        incoming = spec['boundaries'][role]['kind'].endswith('inlet')
        if not math.isfinite(flow) or (flow <= 0 if incoming else flow >= 0):
            raise ValueError(f'Invalid signed mass flow: {role}')
    if scenario['case_id'].startswith('01-'):
        metrics = _channel_metrics(scenario, {'mass_flow': {'inlet_kg_s': by_role['inlet']['mass_flow_kg_s'],
            'outlet_kg_s': by_role['outlet']['mass_flow_kg_s']}}, final / 'final.cas.h5', final / 'final.dat.h5', reference)
        limits = {'u_max_rel_err': tol['u_max_rel_err_max'], 'dp_dx_rel_err': tol['dp_dx_rel_err_max']}
    else:
        species = scenario.get('validation', {}).get('tracked_species')
        if not species:
            candidates = [name for name in spec['fluid']['species'] if all(
                spec['boundaries'][role]['mass_fractions'][name] == config['species_0_mass_fraction']
                for role, config in scenario['inlets'].items())]
            if len(candidates) != 1:
                raise ValueError('Cannot identify a unique tracked species from frozen inlet conditions')
            species = candidates[0]
        if species not in receipt['pair']['species']:
            raise ValueError('Missing tracked species')
        flows = [r['mass_flow_kg_s'] for r in by_role.values()]
        traced = []
        for role, row in by_role.items():
            fraction = row['fractions'][species]
            if not 0 <= fraction <= 1:
                raise ValueError(f'{role}: invalid mass fraction')
            if row['mass_flow_kg_s'] > 0 and not math.isclose(
                    fraction, spec['boundaries'][role]['mass_fractions'][species], abs_tol=1e-8):
                raise ValueError(f'{role}: inlet fraction mismatch')
            traced.append(row['mass_flow_kg_s'] * fraction)
        injected = math.fsum(x for x in traced if x > 0)
        if not injected > 0:
            raise ValueError('No injected species flux')
        metrics = {'mass_balance_rel_err': abs(math.fsum(flows)) / math.fsum(x for x in flows if x > 0),
                   'species_balance_rel_err': abs(math.fsum(traced)) / injected}
        limits = {'species_balance_rel_err': tol['species_balance_rel_tol']}
    limits['mass_balance_rel_err'] = tol['mass_balance_rel_tol']
    passed = all(math.isfinite(v) for v in metrics.values()) and all(metrics[k] <= limit for k, limit in limits.items())
    return {'case': scenario['case_id'], 'metrics': metrics, 'limits': limits, 'stages': receipt['stages'],
            'verdict': (Verdict.EVIDENCE_COMPLETE if passed else Verdict.FAIL).value}


def live(run: Path):
    run = run.resolve()
    if not run.is_relative_to(ROOT / '.runs') or run.parent.name != 'runs':
        raise ValueError('Use an isolated prepared Tier B run')
    server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[run.parent.parent])
    args = {'run_dir': str(run)}
    status = _call(server, 'run_status', **args)
    grant = status['active_grant']
    if not grant or not {'solve', 'qualify'} <= set(grant['allow_actions']) or grant['scope'] == 'read-only':
        raise ValueError(f'{run.name}: pending out-of-band solve + qualify approval')
    if status['artifacts'] or any(row['status'] != 'rolled_back' or not (row['checkpoint_ref'] or '').startswith('empty-owned:')
                                  for row in status['transactions']):
        raise ValueError('Require a fresh run or verified restoration to the empty owned baseline')
    attempt = len(status['transactions']) + 1
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok']:
        raise ValueError('Invalid snapshot')
    spec = integrity['spec']
    _call(server, 'set_workflow_phase', **args, layer='solve')
    tx = {**args, 'patch': {'solve_spec': True}}
    _call(server, 'cfd_transaction', **tx, dry_run=True)
    try:
        _call(server, 'connect', **args, cores=1, mode='solver')
        preview = _call(server, 'cfd_transaction', **tx, dry_run=True)
        committed = _call(server, 'cfd_transaction', **tx, idempotency_key=f'{run.name}-{attempt}',
                          preview_sha256=preview['preview_sha256'])
    finally:
        if server.backend.connected:
            closed = _call(server, 'disconnect')
            if not closed['exited']:
                raise ValueError('Solver shutdown not confirmed')
    receipt = json.loads((run / 'solve/final/reload-receipt.json').read_text(encoding='utf-8'))
    result = assess(run, spec, receipt)
    result.update(run_id=run.name, live_solve=True, tx_id=committed['tx_id'],
                  tested_utc=datetime.now(timezone.utc).isoformat(),
                  profile_sha256=preview['context']['capabilities']['profile_sha256'])
    path = run / 'solve' / 'qualification.json'
    path.write_text(json.dumps(result, indent=2, allow_nan=False), encoding='utf-8')
    store.register_artifact(path=path, role='qualification', producer='tier_b')
    if result['verdict'] == Verdict.EVIDENCE_COMPLETE.value:
        record_qualification(store)
    return result
