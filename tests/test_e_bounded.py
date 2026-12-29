"""E4 / E3-14: one writer through claim, stop, segment publication and handoff.

`python -m tests.test_e_bounded` emits the finite graph summary (stdlib only).
`python -m unittest tests.test_e_bounded` also replays selected schedules on SQLite.
Set OMP_E_SHOW_RECEIPTS=1 to emit their JSON receipts on stdout.
The graph starts at one frozen, queued J, one active Grant and two unique candidate
IDs. Each edge linearizes ONE RunStore call, not a whole Saga. RPC denotes only
verify_execution_interval, not an external effect. Clocks stay fixed except for a
jump to the lease deadline. One owner may die; a surviving process can still send
the old ID. At most two claims and two restartable segment commits. No new Grant,
heartbeats, compensation, identity corruption, external process or liveness claims.
"""
from collections import Counter, deque
from dataclasses import dataclass, replace
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch


@dataclass(frozen=True)
class _State:
    phase: str = 'queued'            # solve_job.state
    claims: str = ''                 # task_owner:* in order; length = generation
    owner: str = ''                  # solve_job.worker
    dead: str = ''                   # observed process exit, not a timeout
    expired: bool = False            # now >= lease_until
    revoked: bool = False            # revoke_active_grant + task stop, sticky
    pending: str = ''                # task_tx:* pinned to current unique worker
    committed: str = ''              # worker IDs of committed J:part:n prefix


def _actions(s):
    for actor in 'AB':
        yield actor + '.claim'
        if len(s.committed) < 2:
            yield actor + '.begin'
        if s.pending:
            yield actor + '.rpc'
            if actor != s.dead:  # commit_execution authenticates the process, not an ID argument.
                yield actor + '.commit'
    yield 'pause'
    yield 'resume'
    yield 'reconcile'
    if not s.revoked:
        yield 'revoke'
    if s.owner and s.owner != s.dead:
        if not s.expired:
            yield 'expire'
        if not s.dead:
            yield 'exit'


def _step(s, action, omit=None):
    """A denial names a self-loop. Omit one guard ONLY in a negative control."""
    actor, _, op = action.rpartition('.')
    if op == 'exit':
        return replace(s, dead=s.owner)
    if op == 'expire':
        return replace(s, expired=True)
    if op == 'revoke':
        return replace(s, revoked=True)
    if op == 'reconcile':
        if not s.owner or s.phase not in ('running', 'paused'):
            return 'no_lease'
        if s.owner != s.dead:
            return 'live_owner'
        if s.pending:
            return replace(s, phase='unknown-interrupted')
        if s.committed:
            return replace(s, phase='resumable', owner='')
        return replace(s, phase='blocked')
    if s.revoked and not (op == 'commit' and omit == 'grant'):
        return 'revoked'
    if op == 'pause':
        return replace(s, phase='paused') if s.phase in ('queued', 'running') else 'not_pausable'
    if op == 'resume':
        if s.phase == 'resumable' or s.phase == 'paused' and not s.owner:
            return replace(s, phase='queued')
        if s.phase != 'paused':
            return 'not_resumable'
        if s.expired or s.owner == s.dead:
            return 'lost_lease'
        return replace(s, phase='running')
    if op == 'claim':
        if s.pending:
            return 'unresolved'
        if s.phase != 'queued' and not (omit == 'exclusive' and s.phase == 'running'):
            return 'not_queued'
        if actor in s.claims and omit != 'generation':
            return 'identity_reused'
        return replace(s, phase='running', owner=actor, expired=False, claims=s.claims + actor)
    if s.phase != 'running' and not (omit == 'pause' and op == 'commit' and s.phase == 'paused'):
        return 'not_running'
    if actor != s.owner or actor == s.dead:
        return 'wrong_owner'
    if s.expired and not (op == 'commit' and omit == 'lease'):
        return 'expired'
    if op == 'begin':
        return 'unresolved' if s.pending else replace(s, pending=actor)
    if op == 'rpc':
        return s
    if op == 'commit' and s.pending == actor:
        return replace(s, pending='', committed=s.committed + actor)
    raise AssertionError(action)


def _violation(before, action, after):
    """Independent safety monitor over accepted edges, including RPC self-loops."""
    if after.claims != before.claims:
        if before.owner or before.pending or before.revoked:
            return 'overlapping claim'
        if len(set(after.claims)) != len(after.claims):
            return 'old identity rebound'
    issued = not before.pending and after.pending
    published = after.committed != before.committed
    if issued or published or action.endswith('.rpc'):
        if (before.revoked or before.expired or before.phase != 'running'
                or before.owner == before.dead or action[0] != before.owner):
            return 'write outside live interval'
        if not issued and before.pending != before.owner:
            return 'wrong transaction owner'


def _explore(omit=None):
    """Breadth-first to the fixed point; retain first (shortest) witnesses."""
    frontier = deque([(_State(), ())])
    seen = {_State()}
    accepted, rejected, witnesses = Counter(), Counter(), {}
    while frontier:
        s, prefix = frontier.popleft()
        for action in _actions(s):
            result = _step(s, action, omit)
            if isinstance(result, str):
                rejected[result] += 1
                if result not in witnesses:
                    witnesses[result] = prefix + (action,)
                continue
            accepted[action] += 1
            if failure := _violation(s, action, result):
                return dict(violation=failure, trace=prefix + (action,))
            if result not in seen:
                seen.add(result)
                frontier.append((result, prefix + (action,)))
    return dict(states=len(seen), accepted=accepted.total(), rejected=rejected.total(),
                edges=accepted.total() + rejected.total(), accepted_by_action=accepted,
                rejected_by_reason=rejected, shortest_rejections=witnesses, violation=None)


_CONTROLS = {
    'exclusive': ('A.claim', 'B.claim'),
    'pause': ('A.claim', 'A.begin', 'pause', 'A.commit'),
    'grant': ('A.claim', 'A.begin', 'revoke', 'A.commit'),
    'lease': ('A.claim', 'A.begin', 'expire', 'A.commit'),
    'generation': ('A.claim', 'A.begin', 'A.commit', 'exit', 'reconcile', 'resume', 'A.claim'),
}


class BoundedOwnership(unittest.TestCase):
    def test_live_interval_and_identity_fence(self):
        result = _explore()
        self.assertIsNone(result['violation'], result)
        for guard, trace in _CONTROLS.items():
            with self.subTest(guard=guard):
                self.assertEqual(_explore(guard)['trace'], trace)
                state = _State()
                for action in trace[:-1]:
                    state = _step(state, action)
                    self.assertIsInstance(state, _State)
                self.assertIsInstance(_step(state, trace[-1]), str)


_LIMIT = 20


def _invoke(run, action, now, *, barrier=None):
    """Exactly one production edge; no substitute for permissions, guards or transactions."""
    from omp_platform.store import RunStore, RunStoreError

    store = RunStore(run)
    actor, _, op = action.rpartition('.')
    if barrier:
        conn, start = barrier
        conn.send('armed')
        if not start.wait(_LIMIT):
            raise TimeoutError('concurrent claim barrier')
    with patch('time.time', return_value=now):
        try:
            if op == 'revoke':
                store.revoke_active_grant(reason='stop during solve')
            elif op == 'begin':
                # Always request a fresh key, not the idempotent replay of a pending row.
                n = len(store.list_transactions())
                _, replay = store.begin_transaction(layer='solve', idempotency_key=f'J:part:{n}',
                    preview_sha256='P', request={'segment': n}, worker=actor)
                if replay:
                    raise AssertionError('unexpected replay')
            elif op == 'rpc':
                store.verify_execution_interval(store.get_kv('solve_job')['grant_id'], ['solve'], worker=actor)
            elif op == 'commit':
                tx, = store.has_unresolved_transactions()
                n = len(store.list_transactions()) - 1
                store.commit_execution(tx['tx_id'], readback=dict(segment=n, resume_ref=f'C{n}',
                                       elapsed_s=n + 1, restartable=True))
            else:
                store.transition_solve_job('J', op, worker=actor)
        except RunStoreError as exc:
            return str(exc)
    return None


def _recv(conn):
    if not conn.poll(_LIMIT):
        raise TimeoutError('worker pipe barrier')
    return conn.recv()


def _worker(conn, start, root):
    from tests.workstation import isolated_workstation

    with conn, isolated_workstation(root), patch.object(tempfile, 'tempdir', str(root)):
        while (request := _recv(conn)) is not None:
            if request == 'exit':
                os._exit(23)
            run, action, now, race = request
            conn.send(_invoke(run, action, now, barrier=(conn, start) if race else None))


def _close(proc, conn):
    conn.close()
    if proc.is_alive():
        proc.terminate()
        proc.join(5)
    if proc.is_alive():
        proc.kill()
    proc.join(5)
    proc.close()


class SqliteOwnership(unittest.TestCase):
    def setUp(self):
        from tests.workstation import isolated_workstation

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_workstation(self.root))
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.root)))
        ctx = multiprocessing.get_context('spawn')
        self.start = ctx.Event()
        self.workers = {}
        self.receipts = {}
        for label in 'AB':
            conn, child = ctx.Pipe()
            proc = ctx.Process(target=_worker, args=(child, self.start, self.root))
            proc.start()
            child.close()
            self.addCleanup(_close, proc, conn)
            self.workers[label] = proc, conn

    def _queued(self, name):
        from tests._assessment_run import freeze, queue

        store = freeze(self.root / name)
        queue(store)
        self.run = store.run_dir
        self.now = time.time()
        self.state = _State()
        self.log = self.receipts[name] = []
        self._check()

    def _check(self):
        """Reopen the ledger at each barrier. Segment evidence never equals a terminal solution."""
        from omp_platform.store import RunStore

        with RunStore(self.run).read_snapshot() as store:
            self._check_snapshot(store)

    def _check_snapshot(self, store):
        job = store.get_kv('solve_job')
        s = self.state
        self.assertEqual((job['state'], job.get('worker', ''), job.get('generation', 0)),
                         (s.phase, s.owner, len(s.claims)))
        self.assertEqual(store.get_active_grant() is None, s.revoked)
        task = store.task_status()
        self.assertEqual(bool(task['stop']), s.revoked)
        self.assertFalse(task['external_holds'])
        self.assertEqual(task['budget']['attempts'], 0)
        pins = [store.get_kv('task_owner:' + actor) for actor in s.claims]
        for generation, pin in enumerate(pins, 1):
            actor = s.claims[generation - 1]
            self.assertEqual((pin['generation'], pin['worker'], pin['pid'], pin['grant_id']),
                             (generation, actor, self.workers[actor][0].pid, job['grant_id']))
        if s.owner:
            self.assertEqual({key: job[key] for key in pins[-1]}, pins[-1])
            self.assertEqual(self.now >= job['lease_until'], s.expired)
        txs = store.list_transactions()
        expected = ['committed'] * len(s.committed)
        if s.pending:
            expected.append('unknown-interrupted' if s.phase == 'unknown-interrupted' else 'pending')
        self.assertEqual([tx['outcome'] for tx in txs], expected)
        for i, tx in enumerate(txs):
            self.assertEqual(tx['idempotency_key'], f'J:part:{i}')
            pin = store.get_kv('task_tx:' + tx['tx_id'])
            actor = (s.committed + s.pending)[i]
            self.assertEqual(pin, pins[s.claims.index(actor)])
        if s.committed:
            self.assertEqual(job['last_committed_tx'], txs[len(s.committed) - 1]['tx_id'])
        self.assertFalse(store.has_committed_solution())
        with store._connect() as db:
            events = [tuple(row) for row in db.execute(
                "SELECT seq,action,status FROM events WHERE action IN "
                "('solve_job:claim','revoke_grant','tx_pending','tx_finalize') ORDER BY seq")]
        self.assertEqual(sum(action == 'solve_job:claim' for _, action, _ in events), len(pins))
        if s.revoked:
            self.assertEqual(events[-1][1], 'revoke_grant')
        self.snapshot = job, txs, events

    def _observe(self, action, denial):
        result = _step(self.state, action)
        before = self.snapshot
        self.assertEqual(denial is None, isinstance(result, _State), (self.log, action, denial, result))
        if denial is None:
            self.state = result
        else:
            expected = {
                'revoked': 'execution_interval_changed|Missing or changed solve grant|task_stopped',
                'wrong_owner': 'lost_worker_lease',
                'expired': 'lost_worker_lease',
                'lost_lease': 'lost_worker_lease',
                'live_owner': 'Live owner',
                'identity_reused': 'worker_id_reused',
                'not_running': 'worker_paused|execution_interval_changed',
                'unresolved': 'unresolved solver work',
            }
            self.assertRegex(denial, expected[result])
        self._check()
        if denial:
            self.assertEqual(self.snapshot, before, action)
        job, txs, events = self.snapshot
        self.log.append(dict(action=action, rejection=denial, state=job['state'], owner=job.get('worker'),
                             generation=job.get('generation'), tx=[t['status'] for t in txs],
                             events=events[len(before[2]):]))

    def _play(self, *actions):
        for action in actions:
            denial = None
            if action == 'expire':
                self.now = self.snapshot[0]['lease_until']
            elif action == 'exit':
                proc, conn = self.workers[self.state.owner]
                conn.send('exit')
                proc.join(_LIMIT)
                self.assertEqual(proc.exitcode, 23)
            elif '.' in action:
                # B also submits the delayed A credential after A's proved exit.
                _, conn = self.workers['B' if action[0] == self.state.dead else action[0]]
                conn.send((self.run, action, self.now, False))
                denial = _recv(conn)
            else:
                denial = _invoke(self.run, action, self.now)
            self._observe(action, denial)

    def _race(self, *, stop):
        self.start.clear()
        for actor, (_, conn) in self.workers.items():
            conn.send((self.run, actor + '.claim', self.now, True))
        for _, conn in self.workers.values():
            self.assertEqual(_recv(conn), 'armed')
        self.start.set()
        if stop:
            self.assertIsNone(_invoke(self.run, 'revoke', self.now))
        replies = {a: _recv(conn) for a, (_, conn) in self.workers.items()}
        winners = [a for a, reason in replies.items() if reason is None]
        self.assertLessEqual(len(winners), 1)
        # A successful claim must linearize before the stop. Check the actual event order too.
        for actor in winners:
            self.state = _step(self.state, actor + '.claim')
        if stop:
            self.state = _step(self.state, 'revoke')
        for actor, reason in replies.items():
            if reason is not None:
                self.assertIsInstance(_step(self.state, actor + '.claim'), str)
                self.assertRegex(reason, 'already claimed|Missing or changed solve grant|task_stopped' if stop else 'already claimed')
        self._check()
        self.log.append(dict(barrier='claims+revoke' if stop else 'claims', replies=replies,
                             events=self.snapshot[2]))
        if not stop:
            winner, = winners
            return winner

    def test_claim_stop_and_late_writes(self):
        self._queued('concurrent_stop')
        self._race(stop=True)
        self._play('A.claim', 'B.claim', 'A.begin', 'B.begin')

        self._queued('paused_stop')
        owner = self._race(stop=False)
        other = 'B' if owner == 'A' else 'A'
        self._play(owner + '.begin', other + '.rpc', other + '.commit', owner + '.rpc',
                   'pause', owner + '.commit', owner + '.rpc', 'resume', owner + '.rpc',
                   'pause', 'revoke', 'resume', owner + '.rpc', owner + '.commit', other + '.claim')

        self._queued('revoked')
        self._play(*_CONTROLS['grant'], 'A.rpc', 'B.claim')

        self._queued('expired')
        self._play(*_CONTROLS['lease'], 'A.rpc', 'reconcile', 'B.claim', 'pause', 'resume')

        self._queued('handoff')
        self._play(*_CONTROLS['generation'], 'B.claim', 'A.begin', 'B.begin', 'A.rpc', 'B.rpc', 'B.commit')
        self.assertEqual(self.snapshot[0]['resume_tx'], self.snapshot[1][0]['tx_id'])
        proc, conn = self.workers['B']
        conn.send(None)
        proc.join(_LIMIT)
        self.assertEqual(proc.exitcode, 0)
        if os.getenv('OMP_E_SHOW_RECEIPTS') == '1':
            print(json.dumps(self.receipts, sort_keys=True, allow_nan=False))


if __name__ == '__main__':
    print(json.dumps(dict(graph=_explore(), controls={k: _explore(k) for k in _CONTROLS}), sort_keys=True))
