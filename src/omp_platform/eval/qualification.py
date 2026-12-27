"""Scope capability evidence to one dimension, host profile and an explicit set of runs."""
from __future__ import annotations

from pathlib import Path

from ..tx.capabilities import CAPABILITY_REGISTRY
from ..store import sha256_file
from ..verdicts import Verdict


def _matrix(results, dimension):
    """Only exact verified operations can populate a row, never an entire case."""
    if type(dimension) is not int or dimension not in (2, 3):
        raise ValueError("invalid_dimension")
    seen = set()
    proofs = {}
    for result in results:
        digest = result["receipt_sha256"]
        if (result["dimension"] != dimension or result["mode"] != "solver"
                or result["readback_verified"] is not True or result["live_solve"] is not True
                or not digest or digest in seen or not result["operations"]):
            raise ValueError("invalid_or_duplicate_operation_proof")
        seen.add(digest)
        for key in result["operations"]:
            proofs.setdefault(key, []).append(digest)
    rows = []
    for cap in CAPABILITY_REGISTRY:
        supported = (dimension in cap.dimensions and 2 in cap.schema_versions and cap.wave_status == "implemented")
        evidence = proofs.pop(cap.qualification_key, [])
        if evidence and not supported:
            raise ValueError("operation_outside_declared_scope")
        rows.append(dict(capability_id=cap.capability_id, operation=cap.qualification_key, implemented=supported,
                         tested="cold_replay" if evidence else Verdict.UNKNOWN.value,
                         live="native_readback" if evidence else Verdict.UNKNOWN.value,
                         independent_experiment=Verdict.UNKNOWN.value, receipts=evidence))
    if proofs:
        raise ValueError("unmapped_operation")
    return rows


def qualification_report(lock, runs, *, dimension, delegated=False):
    """Check existing live receipts without publishing to the host qualification index."""
    from pyfluent_mcp_compat.operation_qualification import qualify_operations

    path = Path(lock).resolve(strict=True)
    before = sha256_file(path)
    if not runs:
        raise ValueError("explicit_runs_required")
    report = qualify_operations(path, [Path(p).resolve(strict=True) for p in runs],
                                publish=False, delegated=delegated)
    if (before != sha256_file(path) or report["published"] is not False
            or len(report["results"]) != len(runs) or report["scope"] != "operation_readback"):
        raise ValueError("changed_profile_or_incomplete_replay")
    return dict(scope="explicit_v2_operation_readback", profile_sha256=before, dimension=dimension,
                published=False, results=report["results"], matrix=_matrix(report["results"], dimension))
