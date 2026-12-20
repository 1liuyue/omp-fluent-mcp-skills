"""Saga compensating transactions and physical spec compiler."""
from .saga import SagaError, SagaExecutor, compute_preview_sha256
from .spec_compiler import (
    SPEC_SNAPSHOT_SCHEMA_VERSION,
    check_spec_drift,
    freeze_spec_snapshot,
    precheck_transaction,
    reconcile_post_solve,
)

__all__ = [
    "SPEC_SNAPSHOT_SCHEMA_VERSION",
    "SagaError",
    "SagaExecutor",
    "check_spec_drift",
    "compute_preview_sha256",
    "freeze_spec_snapshot",
    "precheck_transaction",
    "reconcile_post_solve",
]
