from __future__ import annotations
import json
from typing import Any

ALLOWED_STATUSES = frozenset({"PASS", "PASS-SIDE-EFFECT", "INTERFACE-VERIFIED", "UNKNOWN", "FAIL", "N/A"})

_BRANCH_SPECS: dict[str, str] = {
    "metadata": "runtime compatibility",
    "basic-solve": "runtime compatibility",
    "transient": "branch smoke",
    "meshing": "branch smoke",
    "species": "branch smoke",
    "radiation": "branch smoke",
    "multiphase": "branch smoke",
    "rotating-zone": "branch smoke",
    "parametric-study": "branch smoke",
}


def _normalise(value: Any) -> tuple[str, dict[str, Any] | None]:
    if isinstance(value, dict):
        status = str(value.get("status", "UNKNOWN")).upper()
        evidence = value.get("evidence")
        return status, evidence if isinstance(evidence, dict) else None
    return str(value).upper(), None


def capability_matrix(observed: dict[str, Any]) -> dict[str, dict[str, Any]]:
    matrix: dict[str, dict[str, Any]] = {}
    for name, scope in _BRANCH_SPECS.items():
        status, evidence = _normalise(observed.get(name, "UNKNOWN"))
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"unsupported capability status {status!r} for {name!r}")
        entry: dict[str, Any] = {"scope": scope, "status": status}
        if evidence is not None:
            entry["evidence"] = evidence
        matrix[name] = entry
    matrix["physical-qualification"] = {"scope": "engineering claim", "status": "UNKNOWN"}
    return matrix


def _ok(result: Any) -> bool:
    return isinstance(result, dict) and result.get("status") == "ok"


def _toggle_branch(entry: dict[str, Any]) -> dict[str, Any]:
    """Judge a branch by enable -> readback -> revert -> readback evidence."""
    if entry.get("error"):
        return {"status": "FAIL", "evidence": {"error": entry["error"]}}
    if "allowed" in entry and entry.get("target") is not None:
        if entry["target"] not in entry.get("allowed", []):
            return {"status": "FAIL", "evidence": {"reason": "target not in allowed values"}}
    if not isinstance(entry.get("apply"), dict):
        return {"status": "UNKNOWN", "evidence": {"reason": "branch not attempted"}}
    if not _ok(entry.get("apply")):
        return {"status": "FAIL", "evidence": {"reason": "apply failed", "apply": entry.get("apply")}}
    if entry.get("after") == entry.get("before"):
        return {"status": "FAIL", "evidence": {"reason": "readback unchanged after apply"}}
    revert = entry.get("revert", entry.get("revert_status"))
    if not _ok(revert):
        return {"status": "FAIL", "evidence": {"reason": "revert failed", "revert": revert}}
    if entry.get("material_after") is not None and entry.get("material_after") != entry.get("material_before"):
        return {
            "status": "PASS-SIDE-EFFECT",
            "evidence": {
                "reason": "revert changed zone material; reload the case instead of relying on the toggle",
                "material_before": entry.get("material_before"),
                "material_after": entry.get("material_after"),
                "before": entry.get("before"),
                "after": entry.get("after"),
                "reverted": entry.get("reverted"),
            },
        }
    if entry.get("reverted") != entry.get("before"):
        return {
            "status": "FAIL",
            "evidence": {
                "reason": "revert readback mismatch",
                "expected": entry.get("before"),
                "observed": entry.get("reverted"),
            },
        }
    return {
        "status": "PASS",
        "evidence": {
            "before": entry.get("before"),
            "after": entry.get("after"),
            "reverted": entry.get("reverted"),
        },
    }


def _multiphase_branch(entry: dict[str, Any]) -> dict[str, Any]:
    if entry.get("error"):
        return {"status": "FAIL", "evidence": {"error": entry["error"]}}
    allowed = entry.get("allowed") or []
    if not allowed:
        return {"status": "UNKNOWN", "evidence": {"reason": "no allowed values observed"}}
    if not isinstance(entry.get("apply"), dict):
        return {"status": "INTERFACE-VERIFIED", "evidence": {"allowed_values": allowed, "enabled": False}}
    if not _ok(entry.get("apply")):
        return {"status": "FAIL", "evidence": {"reason": "apply failed", "apply": entry.get("apply")}}
    if entry.get("after") == entry.get("before"):
        return {"status": "FAIL", "evidence": {"reason": "readback unchanged after apply"}}
    if not _ok(entry.get("reload")) or entry.get("reloaded") != entry.get("before"):
        return {
            "status": "FAIL",
            "evidence": {
                "reason": "case reload did not restore the original model",
                "reloaded": entry.get("reloaded"),
                "reload": entry.get("reload"),
            },
        }
    return {
        "status": "PASS",
        "evidence": {
            "before": entry.get("before"),
            "after": entry.get("after"),
            "reloaded": entry.get("reloaded"),
            "recovery": "case reload",
        },
    }


def statuses_from_probe(probe: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Derive branch statuses from a live probe dump without manual editing."""
    out: dict[str, dict[str, Any]] = {}
    for branch in ("radiation", "rotating-zone", "species"):
        entry = probe.get(branch)
        out[branch] = _toggle_branch(entry) if isinstance(entry, dict) else {"status": "UNKNOWN"}
    study = probe.get("parametric-study")
    if not isinstance(study, dict) or study.get("error"):
        out["parametric-study"] = (
            {"status": "FAIL", "evidence": {"error": study["error"]}}
            if isinstance(study, dict)
            else {"status": "UNKNOWN"}
        )
    elif _ok(study.get("initialize")) and study.get("study_names"):
        out["parametric-study"] = {
            "status": "PASS",
            "evidence": {"study_names": study["study_names"], "current": study.get("current")},
        }
    elif _ok(study.get("initialize")):
        out["parametric-study"] = {"status": "FAIL", "evidence": {"reason": "no study created"}}
    else:
        out["parametric-study"] = {"status": "FAIL", "evidence": {"initialize": study.get("initialize")}}
    multi = probe.get("multiphase")
    out["multiphase"] = _multiphase_branch(multi) if isinstance(multi, dict) else {"status": "UNKNOWN"}
    return out


def merge_matrix(base: dict[str, Any], derived: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Merge derived branch results into a matrix document without dropping other evidence."""
    doc = json.loads(json.dumps(base or {}))
    caps = doc.setdefault("capabilities", {})
    for name, entry in derived.items():
        scope = entry.get("scope") or _BRANCH_SPECS.get(name, "branch smoke")
        merged = {"status": entry.get("status", "UNKNOWN"), "scope": scope}
        if entry.get("evidence") is not None:
            merged["evidence"] = entry["evidence"]
        caps[name] = merged
    doc["capabilities"] = {k: caps[k] for k in sorted(caps, key=lambda n: (n != "metadata", n))}
    return doc
