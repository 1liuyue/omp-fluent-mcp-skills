"""Human-in-the-loop workflow controls: run, grant, signoff and promotion."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import sys
from typing import Any

from .error_receipt import error_envelope, recovery_directive
from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore, RunLayout, run_transaction  # noqa: E402
from omp_platform.gate_evaluator import read_gate_state  # noqa: E402
from omp_platform.human_summary import refresh_human_views  # noqa: E402
from omp_platform.permission_grant import create_grant, revoke_grant  # noqa: E402
from omp_platform.signoff import (  # noqa: E402
    build_delegated_pass,
    build_signoff,
    validate_signoff,
)

PERMISSION_OPTIONS = (
    {
        "scope": "read-only",
        "label": "只读检查",
        "description": "AI 可读取文件、运行离线检查与后处理；不修改 Fluent、网格或 case/data，不迭代。",
    },
    {
        "scope": "write-approved",
        "label": "批准写操作",
        "description": "AI 可执行授权范围内的 Fluent 写操作与有界迭代；物理结论、FAIL-ACCEPTED 和最终 PASS 仍需人工签核。",
    },
    {
        "scope": "full-delegation",
        "label": "全权委托",
        "description": "AI 可连续执行写操作、验证、出图与交付，并可出具 Delegated PASS；授权仅对当前 run 有效。",
    },
)
_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _invalid(code: str, message: str, **projection: Any) -> dict[str, Any]:
    return error_envelope(
        error_code=code,
        message=message,
        error_class="precondition",
        recovery=recovery_directive("fix_arguments"),
        **projection,
    )


def _confirm(
    code: str, message: str, *, confirm_with: dict[str, Any] | None = None
) -> dict[str, Any]:
    return error_envelope(
        error_code=code,
        message=message,
        error_class="permission",
        recovery=recovery_directive(
            "confirm",
            confirm_with=confirm_with
            or {
                "action": "confirm",
                "confirmation": "GRANT",
            },
            hint="requires explicit named-human confirmation",
        ),
    )


def _internal(code: str, message: str, exc: BaseException) -> dict[str, Any]:
    denied = isinstance(exc, PermissionError)
    return error_envelope(
        error_code=code,
        message=message,
        error_class="permission" if denied else "internal",
        recovery=recovery_directive(
            "escalate_human" if denied else "fix_arguments",
            retryable=False,
        ),
    )


def _valid_name(value: str) -> bool:
    return 2 <= len(value) <= 20 and _NAME_RE.fullmatch(value) is not None


def _load_gates(run_dir: str | Path) -> tuple[RunArtifactStore, dict[str, Any]]:
    store = RunArtifactStore(run_dir)
    doc = json.loads(store.path_for("gates.json").read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("gates"), list):
        raise ValueError("gates.json must contain a gates list")
    return store, doc


async def create_run_tool(
    runs_dir: str,
    *,
    case: str,
    task: str,
    mode: str,
    decision: str,
    inputs: list[str] | None = None,
    deliverables: list[str] | None = None,
    tier: str | None = None,
    time_model: str = "steady",
    with_reviews: bool = False,
    adapter_probe: str | None = None,
    adapter_inventory_kind: str = "mcp-tools-list",
) -> dict[str, Any]:
    """Create a named run and return the three-option permission prompt."""
    if not _valid_name(case) or not _valid_name(task):
        return _invalid(
            "invalid_run_name",
            "case and task must be 2-20 lowercase letters, digits or hyphens",
        )
    base = Path(runs_dir).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    target = base / f"{case}-{task}-{now:%m%d-%H%M}"
    if target.exists():
        target = base / f"{case}-{task}-{now:%m%d-%H%M%S}"
    if target.exists():
        return _invalid("run_exists", f"run directory already exists: {target}")
    try:
        summary = init_run(
            target,
            mode=mode,
            tier=tier,
            decision=decision,
            deliverables=deliverables,
            time_model=time_model,
            with_reviews=with_reviews,
            inputs=inputs,
            adapter_probe=Path(adapter_probe) if adapter_probe else None,
            adapter_inventory_kind=adapter_inventory_kind,
        )
    except (ValueError, FileExistsError, OSError) as exc:
        return _internal("run_create_failed", str(exc), exc)
    refresh_human_views(target, runs_dir=base)
    return {
        "status": "ok",
        **summary,
        "permission_prompt": "请选择本次仿真任务的 AI 权限：",
        "permission_options": list(PERMISSION_OPTIONS),
        "next_tool": "request_permission_grant",
    }


async def request_permission_grant_tool(
    run_dir: str,
    *,
    action: str = "request",
    scope: str | None = None,
    grantor: str | None = None,
    confirmation: str | None = None,
) -> dict[str, Any]:
    """Request a human Permission Grant, or record an explicitly confirmed grant."""
    if action == "request":
        return {
            "status": "pending",
            "permission_prompt": "请选择本次仿真任务的 AI 权限：",
            "permission_options": list(PERMISSION_OPTIONS),
            "confirm_with": {"action": "confirm", "scope": "<selected scope>", "grantor": "<human name>", "confirmation": "GRANT"},
        }
    if action != "confirm":
        return _invalid("invalid_action", "action must be 'request' or 'confirm'")
    if confirmation != "GRANT" or not grantor or not scope:
        return _confirm(
            "permission_unconfirmed",
            "a named human grantor, scope and confirmation='GRANT' are required",
            confirm_with={
                "action": "confirm",
                "confirm_key": "GRANT",
                "requires": ["grantor", "scope", "confirmation"],
            },
        )
    try:
        grant = create_grant(run_dir, grantor=grantor, scope=scope)
    except (ValueError, PermissionError, OSError) as exc:
        return _internal("permission_denied", str(exc), exc)
    return {"status": "granted", "grant": grant}


async def approve_gate_tool(
    run_dir: str,
    *,
    gate: str,
    action: str = "request",
    verdict: str = "PASS",
    approver: str | None = None,
    confirmation: str | None = None,
    accepted_by: str | None = None,
    consequence: str | None = None,
    delegated: bool = False,
    ai_approver: str | None = None,
) -> dict[str, Any]:
    """Request or record a Physical PASS, FAIL-ACCEPTED or Delegated PASS."""
    try:
        store = RunArtifactStore(run_dir)
    except (OSError, ValueError) as exc:
        return error_envelope(
            error_code="gates_unavailable",
            message=str(exc),
            error_class="unavailable",
            recovery=recovery_directive("fix_arguments"),
        )
    with run_transaction(store.run_dir):
        try:
            store, doc = _load_gates(store.run_dir)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return error_envelope(
                error_code="gates_unavailable",
                message=str(exc),
                error_class="unavailable",
                recovery=recovery_directive("fix_arguments"),
            )
        entry = next((item for item in doc["gates"] if isinstance(item, dict) and item.get("name") == gate), None)
        if not isinstance(entry, dict):
            return _invalid("unknown_gate", f"gate {gate!r} is not declared")
        if action == "request":
            return {
                "status": "pending",
                "gate": gate,
                "current_verdict": entry.get("verdict"),
                "evidence": entry.get("evidence") or [],
                "criterion_ids": entry.get("criterion_ids") or [],
                "observed": entry.get("observed"),
                "confirm_with": {"action": "confirm", "verdict": verdict, "confirmation": "APPROVE" if verdict == "PASS" else "ACCEPT"},
            }
        if action != "confirm":
            return _invalid("invalid_action", "action must be 'request' or 'confirm'")
        if verdict not in {"PASS", "FAIL-ACCEPTED"}:
            return _invalid(
                "invalid_verdict", "approve_gate only records PASS or FAIL-ACCEPTED"
            )

        updated = dict(entry)
        if delegated:
            if verdict != "PASS" or not ai_approver:
                return _invalid(
                    "invalid_delegation",
                    "delegated approval only applies to PASS and needs ai_approver",
                )
            if entry.get("verdict") not in {"EVIDENCE-COMPLETE", "PASS"}:
                return _invalid(
                    "gate_not_ready",
                    f"gate {gate!r} is {entry.get('verdict')!r}, not EVIDENCE-COMPLETE",
                )
            try:
                signoff = build_delegated_pass(run_dir, updated, ai_approver=ai_approver)
            except (ValueError, PermissionError, OSError) as exc:
                return _internal("permission_denied", str(exc), exc)
            updated.update({"verdict": "PASS", "approver": ai_approver, "approval_method": "delegated", "signoff": signoff})
        elif verdict == "PASS":
            if confirmation != "APPROVE" or not approver:
                return _confirm(
                    "approval_unconfirmed",
                    "Physical PASS needs a named approver and confirmation='APPROVE'",
                    confirm_with={
                        "action": "confirm",
                        "confirm_key": "APPROVE",
                        "requires": ["approver", "confirmation"],
                    },
                )
            if entry.get("verdict") not in {"EVIDENCE-COMPLETE", "PASS"}:
                return _invalid(
                    "gate_not_ready",
                    f"gate {gate!r} is {entry.get('verdict')!r}, not EVIDENCE-COMPLETE",
                )
            signoff = build_signoff(run_dir, updated, approver=approver, approval_method="operator-review")
            updated.update({"verdict": "PASS", "approver": approver, "approval_method": "operator-review", "signoff": signoff})
        else:
            if confirmation != "ACCEPT" or not accepted_by or not consequence:
                return _confirm(
                    "acceptance_unconfirmed",
                    "FAIL-ACCEPTED needs accepted_by, consequence and confirmation='ACCEPT'",
                    confirm_with={
                        "action": "confirm",
                        "confirm_key": "ACCEPT",
                        "requires": ["accepted_by", "consequence", "confirmation"],
                    },
                )
            if entry.get("verdict") != "FAIL":
                return _invalid(
                    "gate_not_ready",
                    f"gate {gate!r} is {entry.get('verdict')!r}, not FAIL",
                )
            signoff = build_signoff(
                run_dir,
                updated,
                approver=accepted_by,
                approval_method="operator-review",
                accepted_by=accepted_by,
                consequence=consequence,
            )
            updated.update(
                {
                    "verdict": "FAIL-ACCEPTED",
                    "approver": None,
                    "approval_method": None,
                    "accepted_by": accepted_by,
                    "consequence": consequence,
                    "signoff": signoff,
                }
            )
        problems = validate_signoff(run_dir, updated)
        if problems:
            return error_envelope(
                error_code="signoff_invalid",
                message="; ".join(problems),
                error_class="permission",
                recovery=recovery_directive(
                    "escalate_human",
                    hint="repair the version-bound signoff fields before retrying",
                ),
            )
        doc["gates"] = [updated if item is entry else item for item in doc["gates"]]
        store.write_json("gates.json", doc)
        state = read_gate_state(run_dir)
        layout = RunLayout(run_dir)
        if state["closure"]["closed"] and not layout.legacy:
            # A FAIL-ACCEPTED delivery clears its structural blocker but never closes
            # the run, so current.json stays pending until canonical closure is true.
            current = layout._load_current()
            layout.write_current(
                str(current.get("result_version") or "v1"),
                case_path=current.get("case_path"),
                dat_path=current.get("dat_path"),
                signoff_status="signed",
            )
    refresh_human_views(store.run_dir, runs_dir=store.run_dir.parent)
    return {
        "status": "approved",
        "gate": updated,
        "closure": state["closure"],
        "overall": state["overall"],
    }


async def revoke_grant_tool(run_dir: str) -> dict[str, Any]:
    """Revoke the active Permission Grant immediately."""
    try:
        grant = revoke_grant(run_dir)
    except (ValueError, PermissionError, OSError) as exc:
        return _internal("revoke_failed", str(exc), exc)
    return {"status": "revoked", "grant": grant}


async def promote_round_tool(
    run_dir: str,
    *,
    version: str,
    case_path: str,
    dat_path: str,
) -> dict[str, Any]:
    """Promote one result version only after every declared gate is mechanically closed."""
    if re.fullmatch(r"v[1-9][0-9]*", version) is None:
        return _invalid("invalid_version", "version must be v1, v2, ...")
    try:
        current_number = int(RunLayout(run_dir).current_version[1:])
    except (TypeError, ValueError) as exc:
        return _invalid(
            "invalid_current_version",
            f"current result version is malformed: {exc}",
        )
    if int(version[1:]) < current_number:
        return _invalid(
            "version_not_forward",
            f"refusing to promote {version} behind current v{current_number}",
        )
    try:
        store = RunArtifactStore(run_dir)
    except (OSError, ValueError) as exc:
        return error_envelope(
            error_code="gates_unavailable",
            message=str(exc),
            error_class="unavailable",
            recovery=recovery_directive("fix_arguments"),
        )
    with run_transaction(store.run_dir):
        try:
            store, doc = _load_gates(store.run_dir)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return error_envelope(
                error_code="gates_unavailable",
                message=str(exc),
                error_class="unavailable",
                recovery=recovery_directive("fix_arguments"),
            )
        state = read_gate_state(run_dir)
        if not state["closure"]["closed"]:
            open_gates = [
                f"{gate['name']}={gate['verdict']}" for gate in state["closure"]["open_gates"]
            ]
            if state["closure"]["delivery"] != "PASS" and not any(
                gate["name"] == "delivery" for gate in state["closure"]["open_gates"]
            ):
                open_gates.append(f"delivery={state['closure']['delivery']}")
            return _invalid(
                "version_not_ready",
                f"open gates block promotion: {', '.join(open_gates) or 'no declared gates'}",
            )
        for entry in doc["gates"]:
            if isinstance(entry, dict) and entry.get("verdict") in {"PASS", "FAIL-ACCEPTED"}:
                problems = validate_signoff(run_dir, entry)
                if problems:
                    return error_envelope(
                        error_code="signoff_invalid",
                        message=f"{entry.get('name')}: {'; '.join(problems)}",
                        error_class="permission",
                        recovery=recovery_directive(
                            "escalate_human",
                            hint="repair the version-bound signoff fields before promoting",
                        ),
                    )
        try:
            copied = RunLayout(run_dir).promote_version(version, case_path, dat_path)
        except (ValueError, OSError) as exc:
            return _internal("promote_failed", str(exc), exc)
    refresh_human_views(store.run_dir, runs_dir=store.run_dir.parent)
    return {
        "status": "promoted",
        "result_version": version,
        "case_path": copied["case_path"],
        "dat_path": copied["dat_path"],
        "closure": state["closure"],
        "overall": state["overall"],
    }


__all__ = [
    "approve_gate_tool",
    "create_run_tool",
    "promote_round_tool",
    "request_permission_grant_tool",
    "revoke_grant_tool",
]
