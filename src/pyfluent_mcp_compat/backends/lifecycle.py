"""Observe only a locally launched Fluent session. Never signal a process by PID."""
from __future__ import annotations

import os
import time

import psutil

from omp_platform.store._external import begin_exposure, exit_observation


def _observe(session, prior=()):
    """Snapshot SDK roots and visible descendants, retaining earlier observations."""
    observed = {row['pid']: row['process_start'] for row in prior}
    try:
        props = session.connection_properties
        roots = (props.fluent_host_pid, props.cortex_pid)
        if any(type(pid) is not int or pid <= 0 or pid == os.getpid() for pid in roots):
            return None
        for pid in set(roots):
            root = psutil.Process(pid)
            for proc in (root, *root.children(recursive=True)):
                created = proc.create_time()
                if observed.setdefault(proc.pid, created) != created:
                    return None
    except (AttributeError, TypeError, ValueError, OverflowError, OSError, psutil.Error):
        return None
    return [dict(pid=pid, process_start=started) for pid, started in observed.items()]


def _wait_descendants(processes, deadline):
    """PyFluent waits for host and Cortex only. Spend the remaining timeout on known children."""
    for identity in processes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        try:
            proc = psutil.Process(identity['pid'])
            if proc.create_time() != identity['process_start']:
                return
            proc.wait(timeout=remaining)
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            return  # The final kernel observation, not a wait result, decides.


class SessionLifetime:
    def launch(self, launcher, **kwargs):
        self.exposure = begin_exposure()
        try:
            session = launcher(**kwargs)
        except BaseException:
            # An exception is not proof that the launcher spawned nothing.
            self.exposure.publish(state='unverified', incomplete=True)
            raise
        processes = _observe(session)
        try:
            self.exposure.publish(state='connected', processes=processes)
        except BaseException:
            # No handle has escaped to the caller yet. The persisted starting
            # barrier stays armed even if best-effort shutdown also fails.
            try:
                session.exit()
            finally:
                raise
        return session

    def close(self, session, wait=15):
        exposure = self.exposure
        prior = exposure.fact.get('processes') or []
        current = _observe(session, prior)
        try:
            # The process can exit between the RPC and disconnect. A vanished
            # SDK object must not erase an earlier, now conclusively absent tree.
            incomplete = current is None and exit_observation(exposure.fact)[0] != 'exited'
            exposure.publish(state='closing', processes=current or prior, incomplete=incomplete)
        finally:
            try:
                session.exit()
            except Exception:  # SDK can raise after sending the request, including transport failure.
                acknowledged = False
            else:
                acknowledged = True
        waited = False
        deadline = time.monotonic() + wait
        if acknowledged:
            try:
                waited = session.wait_process_finished(wait=wait) is True
            except Exception:  # Optional SDK wait accelerates observation; it is not the proof.
                pass
        state, proof = exit_observation(exposure.fact)
        if waited and state == 'alive':
            _wait_descendants(exposure.fact['processes'], deadline)
            state, proof = exit_observation(exposure.fact)
        if proof:
            exposure.publish(state='exited', proof=proof, acknowledged=acknowledged)
        else:
            exposure.publish(state='unverified', acknowledged=acknowledged)
        receipt = {key: exposure.fact[key] for key in ('host', 'boot', 'processes')} if proof else None
        return dict(exited=bool(proof), exit_requested=True, exit_acknowledged=acknowledged,
                    process_state=state, wait_confirmed=waited, exit_proof=receipt)
