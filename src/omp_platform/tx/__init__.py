"""Saga compensating transactions and typed CaseSpecIR physical spec compiler."""
from .case_spec_ir import (
    CANONICAL_TURBULENCE_MODELS,
    LIVE_PYFLUENT_PATCH_KEYS,
    CaseSpecIR,
    CompiledTransactionPlan,
    FluidSpec,
    OperatingPointSpec,
    PatchOp,
    RegimeSpec,
    TolerancesSpec,
    compile_patch_ops,
    compile_transaction_plan,
)
from .binding import compute_preview_sha256
from .saga import SagaError, SagaExecutor
from .spec_compiler import (
    SPEC_SNAPSHOT_SCHEMA_VERSION,
    check_spec_drift,
    freeze_spec_snapshot,
    precheck_transaction,
    reconcile_post_solve,
)

__all__ = [
    "CANONICAL_TURBULENCE_MODELS",
    "LIVE_PYFLUENT_PATCH_KEYS",
    "SPEC_SNAPSHOT_SCHEMA_VERSION",
    "CaseSpecIR",
    "CompiledTransactionPlan",
    "FluidSpec",
    "OperatingPointSpec",
    "PatchOp",
    "RegimeSpec",
    "SagaError",
    "SagaExecutor",
    "TolerancesSpec",
    "check_spec_drift",
    "compile_patch_ops",
    "compile_transaction_plan",
    "compute_preview_sha256",
    "freeze_spec_snapshot",
    "precheck_transaction",
    "reconcile_post_solve",
]
