"""Out-of-band Permission Grant lifecycle mixin for RunStore."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import Any

from ._schema import RunStoreError, utc_now


class _GrantsMixin:
    """Permission Grant proposal, out-of-band activation, revocation, and audit lookup."""

    def propose_grant(
        self,
        *,
        scope: str,
        allow_actions: list[str] | None = None,
        proposed_by: str = "mcp-agent",
    ) -> dict[str, Any]:
        if scope not in {"read-only", "write-approved", "full-delegation"}:
            raise RunStoreError(f"Invalid grant scope: {scope!r}")
        now = utc_now()
        grant_id = f"grant-{secrets.token_hex(4)}"
        nonce = secrets.token_hex(6)
        actions = allow_actions or (["read"] if scope == "read-only" else ["read", "mesh", "solve", "deliver"])
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO grants (
                    grant_id, scope, allow_actions_json, status, challenge_nonce,
                    proposed_by, created_utc
                ) VALUES (?, ?, ?, 'pending-human', ?, ?, ?)
                """,
                (grant_id, scope, json.dumps(actions), nonce, proposed_by, now),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'propose_grant', ?, 0, 'pending-human', ?)
                """,
                (now, grant_id, json.dumps({"scope": scope, "allow_actions": actions})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {
            "grant_id": grant_id,
            "scope": scope,
            "allow_actions": actions,
            "status": "pending-human",
            "challenge_nonce": nonce,
            "approval_command": f'omp-fluent grant approve "{self.run_dir}" --nonce {nonce} --grantor <your-name>',
        }

    def approve_grant_oob(
        self,
        *,
        nonce: str,
        grantor: str,
        approval_method: str = "oob-cli",
        nonce_ttl_seconds: int | None = 3600,
    ) -> dict[str, Any]:
        """Out-of-band human approval of a pending Permission Grant with nonce TTL enforcement."""
        if not grantor or not grantor.strip():
            raise RunStoreError("grantor must be a non-empty human identifier")
        method = approval_method.strip() or "oob-cli"
        now_dt = datetime.now(timezone.utc)
        now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM grants WHERE challenge_nonce = ? AND status = 'pending-human'",
                (nonce,),
            ).fetchone()
            if row is None:
                raise RunStoreError(f"No pending grant matching nonce {nonce!r}")
            if nonce_ttl_seconds is not None and nonce_ttl_seconds > 0:
                created_raw = str(row["created_utc"])
                try:
                    created_dt = datetime.strptime(created_raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                age_s = (now_dt - created_dt).total_seconds()
                if age_s < -60.0:
                    raise RunStoreError(
                        f"Grant challenge nonce {nonce!r} has a future creation timestamp (age {age_s:.0f}s); "
                        "refusing approval."
                    )
                if age_s > float(nonce_ttl_seconds):
                    raise RunStoreError(
                        f"Grant challenge nonce {nonce!r} expired (age {age_s:.0f}s > TTL {nonce_ttl_seconds}s); "
                        "propose a fresh grant."
                    )
            grant_id = str(row["grant_id"])
            conn.execute(
                "UPDATE grants SET status = 'revoked', revoked_utc = ? WHERE status = 'active'",
                (now,),
            )
            conn.execute(
                "UPDATE grants SET status = 'active', grantor = ?, approval_method = ?, activated_utc = ? WHERE grant_id = ?",
                (grantor.strip(), method, now, grant_id),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'approve_grant_oob', ?, 1, 'active', ?)
                """,
                (
                    now,
                    grant_id,
                    json.dumps({"grantor": grantor.strip(), "scope": row["scope"], "approval_method": method}),
                ),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {
            "grant_id": grant_id,
            "scope": str(row["scope"]),
            "status": "active",
            "grantor": grantor.strip(),
            "approval_method": method,
            "activated_utc": now,
        }

    def revoke_active_grant(self, *, reason: str = "revoked") -> dict[str, Any]:
        now = utc_now()
        with self._connect(write=True) as conn:
            cur = conn.execute(
                "UPDATE grants SET status = 'revoked', revoked_utc = ? WHERE status = 'active'",
                (now,),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'revoke_grant', 'grants', 1, 'revoked', ?)
                """,
                (now, json.dumps({"revoked_count": cur.rowcount, "reason": reason})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {"revoked_count": cur.rowcount, "status": "revoked"}

    def get_active_grant(self) -> dict[str, Any] | None:
        with self._connect(write=False) as conn:
            row = conn.execute("SELECT * FROM grants WHERE status = 'active' LIMIT 1").fetchone()
            if row is None:
                return None
            out = dict(row)
            out["allow_actions"] = json.loads(out.pop("allow_actions_json"))
            return out

    def has_qualification_approval(self, job: dict, *, udf: bool = False) -> bool:
        """Historical qualification evidence, never authorization for a new write."""
        return self.qualification_method(job, udf=udf) in {"oob-tty", "oob-hmac-token"}

    def qualification_method(self, job: dict, *, udf: bool = False) -> str | None:
        required = {"solve", "qualify", "udf"} if udf else {"solve", "qualify"}
        return self._grant_method(job, required)

    def solve_approval_method(self, job: dict) -> str | None:
        """Historical provenance of a solve only. This cannot confer qualification."""
        return self._grant_method(job, {"solve"})

    def _grant_method(self, job: dict, required: set[str]) -> str | None:
        """Return recorded provenance for the exact permission interval of a finished job."""
        with self._connect(write=False) as conn:
            row = conn.execute(
                """SELECT g.allow_actions_json, g.approval_method FROM grants g
                JOIN events e ON e.target=g.grant_id AND e.action='approve_grant_oob'
                AND e.status='active' AND e.utc=g.activated_utc
                WHERE g.grant_id=?
                AND g.scope IN ('write-approved','full-delegation') AND g.activated_utc<=?
                AND (g.revoked_utc IS NULL OR g.revoked_utc>=?)""",
                (job["grant_id"], job["created_utc"], job["updated_utc"]),
            ).fetchone()
        return row[1] if row is not None and required <= set(json.loads(row[0])) else None
