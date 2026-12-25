"""Typed CaseSpecIR single-source-of-truth facade re-exporting IR types, precheck, and plan compiler.

Split cleanly into:
- ``ir_types.py``: immutable CaseSpecIR / PatchOp / CompiledTransactionPlan schemas & finite guards
- ``precheck.py``: physical conservation & Fluent 24.2 SP0 API pitfall pre-checks
- ``plan_compiler.py``: deterministic ordered PatchOp & transaction plan compiler
"""
from __future__ import annotations

from .ir_types import (
    CANONICAL_TURBULENCE_MODELS,
    LIVE_PYFLUENT_PATCH_KEYS,
    CaseSpecIR,
    CompiledTransactionPlan,
    FluidSpec,
    OperatingPointSpec,
    PatchOp,
    RegimeSpec,
    TolerancesSpec,
    UnsupportedRoute,
    _opt_float,
    _opt_str,
    is_finite_number,
    regional_execution_issue,
    scan_non_finite,
)
from .plan_compiler import (
    check_execution_route,
    compile_patch_ops,
    compile_transaction_plan,
)
from .precheck import evaluate_precheck

__all__ = [
    "CANONICAL_TURBULENCE_MODELS",
    "LIVE_PYFLUENT_PATCH_KEYS",
    "CaseSpecIR",
    "CompiledTransactionPlan",
    "FluidSpec",
    "OperatingPointSpec",
    "PatchOp",
    "RegimeSpec",
    "TolerancesSpec",
    "UnsupportedRoute",
    "check_execution_route",
    "compile_patch_ops",
    "compile_transaction_plan",
    "evaluate_precheck",
    "is_finite_number",
    "regional_execution_issue",
    "scan_non_finite",
]
