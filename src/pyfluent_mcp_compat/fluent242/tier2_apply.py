"""Guarded Tier 2 steps for use inside a checkpointed Saga."""
from __future__ import annotations

from copy import deepcopy
import math
from typing import Protocol

from omp_platform.ir.tier2_guard import guard_tier2_path
from omp_platform.store import RunStore
from .api_tree import current_tree, validate_ops


class Tier2Backend(Protocol):
    """The caller owns the checkpoint and supplies the full frozen Tier 1 mapping."""

    host_fingerprint: str

    def read(self, path: str): ...
    def apply_tier1(self, frozen: dict) -> None: ...
    def write(self, path: str, value) -> None: ...
    def rollback(self) -> bool | None: ...


class Tier2Error(RuntimeError):
    def __init__(self, code: str, paths=()):
        super().__init__(code)
        self.code = code
        self.mutated_paths = sorted(paths)
        self.rollback_unverified = False
        self.rollback_readback = {}


def _same(expected, actual):
    # Missing, non-finite and bool-as-number readbacks cannot prove an invariant.
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and expected.keys() == actual.keys()
                and all(_same(v, actual[k]) for k, v in expected.items()))
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(expected) == len(actual)
                and all(_same(a, b) for a, b in zip(expected, actual)))
    if type(expected) in (float, int) and type(actual) in (float, int):
        if type(expected) is type(actual) is int:
            return expected == actual
        try:
            left, right = float(expected), float(actual)
        except OverflowError:
            return False
        return (math.isfinite(left) and math.isfinite(right)
                and math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-15))
    return type(expected) in (bool, str) and type(actual) is type(expected) and expected == actual


def _read(backend, paths):
    result = {}
    for path in paths:
        try:
            result[path] = deepcopy(backend.read(path))
        except Exception:
            # Keep collecting evidence. Every absent key fails comparison.
            continue
    return result


def _changed(expected, observed):
    return [key for key, value in expected.items() if key not in observed or not _same(value, observed[key])]


def _verify_both(backend, tier1, tier2):
    first = _read(backend, tier1)
    second = _read(backend, tier2)
    if changed := _changed(tier1, first):
        raise Tier2Error("tier2_mutated_tier1_state", changed)
    if changed := _changed(tier2, second):
        raise Tier2Error("tier2_readback_mismatch", changed)
    return dict(tier1_readback=first, tier2_readback=second, mutation_tier="tier2_extended",
                requires_micro_qualification=True, requires_heterogeneous_review=True,
                host_fingerprint=backend.host_fingerprint)


def apply_tier2_with_guards(backend: Tier2Backend, tier1: dict, ops, api_tree, *,
                            store: RunStore | None = None) -> dict:
    """Apply only against a current host-local tree. Any post-write error compensates."""
    tree = current_tree(api_tree)
    if tree.host_fingerprint != backend.host_fingerprint or tree._lock_digest is None:
        raise ValueError("api_tree_required_for_tier2")
    validated = validate_ops(ops, tree)
    if not validated or not tier1:
        raise ValueError("missing_frozen_settings")
    frozen = deepcopy(tier1)
    targets = {}
    for op in validated:
        guard_tier2_path(op.path)
        if op.path in frozen:
            raise ValueError(f"shadowed_by_tier1_primitive: {op.path}")
        targets[op.path] = deepcopy(op.value)

    paths = [*frozen, *targets]
    before = _read(backend, paths)
    if len(before) != len(paths) or _changed(before, before):
        raise Tier2Error("checkpoint_readback_failed")
    if store is not None:
        # Record the risk before the first write. A rollback cannot erase the attempt.
        store.set_v4_metadata(ir_schema_version=4, mutation_tier="tier2_extended",
                              host_fingerprint=tree.host_fingerprint)
    try:
        backend.apply_tier1(deepcopy(frozen))
        baseline = _read(backend, frozen)
        if changed := _changed(frozen, baseline):
            raise Tier2Error("tier1_baseline_mismatch", changed)
        # Fail closed if the lock/tree changed during Tier 1.
        current_tree(tree)
        if backend.host_fingerprint != tree.host_fingerprint:
            raise Tier2Error("host_fingerprint_mismatch")
        for path, value in targets.items():
            backend.write(path, deepcopy(value))
        evidence = _verify_both(backend, baseline, targets)
        return dict(evidence, before=before, tier1_baseline=baseline, tier2_expected=targets)
    except BaseException as exc:
        error = exc if isinstance(exc, Tier2Error) else Tier2Error("tier2_apply_failed")
        try:
            response = backend.rollback()
            restored = response is None or response is True
        except Exception:
            restored = False
        error.rollback_readback = _read(backend, paths)
        error.rollback_unverified = not restored or bool(_changed(before, error.rollback_readback))
        if error.rollback_unverified:
            error.args = (error.code + ": rollback_unverified",)
        if error is exc:
            raise
        raise error from exc


def verify_tier2_cold_reload(backend: Tier2Backend, evidence: dict) -> dict:
    """The caller supplies a freshly reopened backend. Recheck both frozen layers."""
    if backend.host_fingerprint != evidence["host_fingerprint"]:
        raise Tier2Error("host_fingerprint_mismatch")
    if not evidence["tier1_baseline"] or not evidence["tier2_expected"]:
        raise Tier2Error("missing_frozen_settings")
    return _verify_both(backend, evidence["tier1_baseline"], evidence["tier2_expected"])
