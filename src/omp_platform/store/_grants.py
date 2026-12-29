"""Autonomous execution scope and emergency stop mixin for RunStore.

Simulations execute autonomously within frozen resource/path/input guardrails without
requiring human out-of-band grant activation. Explicit read-only locks and emergency
`stop-task` fences remain enforceable.
"""
from __future__ import annotations

import json
from typing import Any

from ._lineage import _authority, _family, request_stop, resolve_task, stop_receipt
from ._schema import RunStoreError, utc_now

AUTONOMOUS_ACTIONS: tuple[str, ...] = ("read", "mesh", "solve", "qualify", "recover", "udf", "deliver")


def grant_allows(
    grant: dict[str, Any] | None,
    required_actions: str | tuple[str, ...] | list[str] | set[str] | None = None,
    *,
    grant_id: str | None = None,
) -> bool:
    """Pure write-permission predicate: rejects None, read-only locks, mismatched grant_id, or missing actions."""
    if not grant or grant.get("scope") == "read-only":
        return False
    if grant_id is not None and grant_id != "autonomous" and grant.get("grant_id") != grant_id:
        return False
    if not required_actions:
        return True
    needed = {required_actions} if isinstance(required_actions, str) else set(required_actions)
    return needed <= set(grant.get("allow_actions") or ())


def _autonomous_grant() -> dict[str, Any]:
    return {
        "grant_id": "autonomous",
        "scope": "autonomous",
        "allow_actions": list(AUTONOMOUS_ACTIONS),
        "status": "active",
        "grantor": "autonomous-task",
        "approval_method": "autonomous",
    }


class _GrantsMixin:
    """Execution stop checks, optional read-only locks, and autonomous execution interval helpers."""

    @staticmethod
    def _execution_stopped(conn) -> bool:
        return bool(conn.execute("""
            SELECT 1 FROM events
            WHERE action IN ('solve_job:interrupt','solve_control:interrupt','revoke_grant')
            LIMIT 1
        """).fetchone())

    def require_task_not_stopped(self, anchor: dict) -> None:
        """Honor explicit emergency stop requests across linked Runs."""
        root, lineage = resolve_task(self)
        if lineage:
            stop = stop_receipt(root, lineage)
            if stop:
                raise RunStoreError(stop["scope"] + "_stopped")
        with self._connect() as conn:
            if self._execution_stopped(conn):
                raise RunStoreError("task_stopped")
        if lineage and not lineage["legacy_runs"]:
            return
        if next(self._matching_task_ledgers(anchor, self._execution_stopped), None) is not None:
            raise RunStoreError("task_stopped")

    def task_status(self) -> dict[str, Any]:
        root, binding = resolve_task(self)
        stop = stop_receipt(root, binding) if binding else None
        if not binding and self.db_path.is_file():
            with self._connect() as db:
                if self._execution_stopped(db):
                    stop = dict(scope="legacy_run", state="requested")
        status = {
            k: (binding or {}).get(k)
            for k in ("task_id", "member_id", "relationship", "parent_run_id",
                      "parent_instruction_id", "study_id", "point_id")
        }
        holds = self.external_holds()
        return dict(
            status,
            identity="bound" if binding else "legacy_unattributed",
            mode="autonomous",
            stop=stop,
            executable=False if stop or holds else True,
            external_holds=holds,
            budget=self.task_usage(),
        )

    def _matching_task_ledgers(self, anchor: dict, relevant):
        from pathlib import Path

        runs = self.run_dir.parent
        if runs.name != "runs" or not anchor.get("physical_sha256"):
            return
        binding = self.task_identity()
        paths = map(Path, binding["legacy_runs"]) if binding else runs.iterdir()
        for path in paths:
            if path == self.run_dir:
                continue
            db = path / ".evidence" / "state.db"
            if not db.is_file():
                if binding:
                    raise RunStoreError("task_identity_unavailable")
                continue
            if db.resolve() != db:
                raise RunStoreError("unsafe_sibling_run_path")
            other = type(self)(path)
            with other._connect() as conn:
                if not relevant(conn):
                    continue
            snapshot = path / "input" / "spec-snapshot.json"
            if snapshot.resolve() != snapshot:
                raise RunStoreError("unsafe_sibling_run_path")
            previous = other.verify_spec_snapshot_integrity()
            if not previous["ok"]:
                raise RunStoreError("task_identity_unavailable")
            if binding or _family(previous) == _family(anchor):
                yield other

    def revoke_active_grant(self, *, reason: str = "operator_stop", stop_scope: str | None = None) -> dict[str, Any]:
        """Record an emergency stop fence for this Run / study / task."""
        from ._coordination import execution_fence

        now = utc_now()
        with execution_fence():
            stop = request_stop(self, reason, scope=stop_scope)
            with self._connect(write=True) as conn:
                row = conn.execute("SELECT grant_id FROM grants WHERE status = 'active' LIMIT 1").fetchone()
                target = row["grant_id"] if row else "autonomous"
                if row is not None:
                    conn.execute(
                        "UPDATE grants SET status = 'revoked', revoked_utc = ? WHERE grant_id = ?",
                        (now, target),
                    )
                conn.execute(
                    """INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                       VALUES (?, 'frame', 'revoke_grant', ?, 1, 'revoked', ?)""",
                    (now, target, json.dumps({"reason": reason, "stop_scope": stop_scope})),
                )
                conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return {"status": "revoked", "grant_id": target, "reason": reason, **({"stop": stop} if stop else {})}

    def allows_write(
        self,
        required_actions: str | tuple[str, ...] | list[str] | set[str] | None = None,
        *,
        grant_id: str | None = None,
    ) -> bool:
        """Return True iff the Run is not stopped/read-only and permits the requested write action(s)."""
        return grant_allows(self.get_active_grant(), required_actions, grant_id=grant_id)

    def require_current_grant(self, grant_id: str, required_actions) -> None:
        if not self.allows_write(required_actions, grant_id=grant_id):
            raise RunStoreError("execution_interval_changed")

    def verify_execution_interval(self, grant_id: str, required_actions, *, worker: str | None = None) -> None:
        """Verify live stop/halted/budget/owner guards at an RPC boundary."""
        with self.read_snapshot() as view:
            anchor = view.verify_spec_snapshot_integrity()
            if not anchor["ok"]:
                raise RunStoreError("invalid_spec_snapshot")
            if anchor.get("anchored"):
                view.require_task_not_stopped(anchor)
            view.require_current_grant(grant_id, required_actions)
            if worker:
                view.verify_execution_owner(worker, running=True)
            if (view.get_recovery_state() or {}).get("halted"):
                raise RunStoreError("recovery_halted")
        if self.execution_meter is not None:
            self.execution_meter.check()

    def is_read_only(self) -> bool:
        """Return True when an explicit active read-only lock is present on this Run."""
        if not self.db_path.is_file():
            return False
        with self._connect(write=False) as conn:
            return bool(
                conn.execute(
                    "SELECT 1 FROM grants WHERE status = 'active' AND scope = 'read-only' LIMIT 1"
                ).fetchone()
            )

    def lock_read_only(self, *, reason: str = "operator_lock", operator: str = "operator") -> dict[str, Any]:
        """Place an explicit read-only lock on this Run, blocking all mutating MCP/CLI/worker writes."""
        from ._coordination import execution_fence
        import secrets

        clean_reason = reason.strip()
        if not clean_reason:
            raise RunStoreError("lock_reason_required")
        clean_operator = operator.strip() or "operator"
        now = utc_now()
        grant_id = f"ro-{secrets.token_hex(6)}"
        nonce = secrets.token_hex(8)
        with execution_fence(), self._connect(write=True) as conn:
            conn.execute(
                "UPDATE grants SET status = 'revoked', revoked_utc = ? WHERE status = 'active'",
                (now,),
            )
            conn.execute(
                """INSERT INTO grants
                   (grant_id, scope, allow_actions_json, status, challenge_nonce,
                    proposed_by, grantor, approval_method, created_utc, activated_utc)
                   VALUES (?, 'read-only', ?, 'active', ?, ?, ?, 'explicit-lock', ?, ?)""",
                (grant_id, json.dumps(["read"]), nonce, clean_operator, clean_operator, now, now),
            )
            conn.execute(
                """INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                   VALUES (?, 'frame', 'lock_read_only', ?, 1, 'active', ?)""",
                (now, grant_id, json.dumps({"reason": clean_reason, "operator": clean_operator})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return {"status": "locked", "scope": "read-only", "grant_id": grant_id, "reason": clean_reason}

    def get_active_grant(self) -> dict[str, Any] | None:
        """Return None if stopped; else active explicit DB grant (e.g. read-only lock) or autonomous grant."""
        with self._connect(write=False) as conn:
            if self._execution_stopped(conn):
                return None
            has_lineage = bool(
                self._table_exists(conn, "run_kv")
                and conn.execute("SELECT 1 FROM run_kv WHERE key = 'task_lineage' LIMIT 1").fetchone()
            )
            row = conn.execute("SELECT * FROM grants WHERE status = 'active' LIMIT 1").fetchone()
        if has_lineage:
            try:
                root, binding, _ = _authority(self)
                if binding and stop_receipt(root, binding):
                    return None
            except RunStoreError:
                return None
        if row is not None:
            out = dict(row)
            out["allow_actions"] = json.loads(out.pop("allow_actions_json"))
            return out
        return _autonomous_grant()

    def has_activated_grant(self) -> bool:
        with self._connect(write=False) as conn:
            return bool(conn.execute("SELECT 1 FROM grants WHERE activated_utc IS NOT NULL LIMIT 1").fetchone())

    def qualification_method(self, job: dict) -> str | None:
        if not job:
            return None
        if job.get("grant_id") == "autonomous":
            return "autonomous"
        with self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT approval_method FROM grants WHERE grant_id = ?",
                (job.get("grant_id"),),
            ).fetchone()
        return str(row[0]) if row and row[0] else "autonomous"
