"""Loaded only from the offline harness's private PYTHONPATH, never shipped.

Keep the original unittest, spawn, SDK stdio and CLI entry points. Only replace
OS account discovery. A missing fixture must abort instead of touching the host.
"""
import os

try:
    from tests.workstation import isolated_workstation

    isolated_workstation(os.environ['OMP_OFFLINE_TEST_ACCOUNT']).start()
except Exception as exc:
    raise SystemExit(f'offline workstation setup failed: {exc}') from exc
