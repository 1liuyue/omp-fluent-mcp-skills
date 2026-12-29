"""Offline stand-in for the host probe, not for any operation policy."""
from copy import deepcopy

from pyfluent_mcp_compat.profile import _OPERATIONS


def host_matrix(*_args, dimension=3, mode='solver', **_kwargs):
    return dict(dimension=dimension, mode=mode, profile_status='matched_receipts', service_pack=0,
                build_id='isolated-SP0', product_version='24.2.0', profile_sha256='f' * 64,
                pyfluent_version='0.27.0', operations=[
                    dict(operation=key, path=path, readback=readback, values=deepcopy(values),
                         state='verified_live', available=True, evidence='offline-' + key,
                         last_tested_utc='2025-10-01T10:01:00Z')
                    for key, (path, readback, values) in _OPERATIONS.items()])
