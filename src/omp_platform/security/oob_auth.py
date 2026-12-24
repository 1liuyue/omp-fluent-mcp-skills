"""Out-of-band human approval boundary enforcement (HMAC host token & interactive TTY)."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import sys
import time
from typing import Any, Callable


class OobAuthError(RuntimeError):
    """Raised when an out-of-band CLI approval fails authentication or TTY checks."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def compute_approval_hmac(
    secret: str,
    *,
    action: str,
    target_id: str,
    actor: str,
    run_id: str = "",
    nonce: str = "",
    issued_at: int | None = None,
) -> str:
    """Compute a deterministic HMAC-SHA256 approval token bound to action, run_id, target_id, actor, and optional nonce/timestamp."""
    fields: list[Any] = [action.strip(), run_id.strip(), target_id.strip(), actor.strip()]
    if nonce.strip() or issued_at is not None:
        fields.extend([nonce.strip(), int(issued_at) if issued_at is not None else ""])
    canonical = json.dumps(fields, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_oob_approval(
    *,
    action: str,
    target_id: str,
    actor: str,
    run_id: str = "",
    approval_token: str | None = None,
    nonce: str = "",
    issued_at: int | None = None,
    max_age_seconds: int = 3600,
    require_tty: bool = False,
    require_hmac_ttl: bool = False,
    interactive_prompt: Callable[[str], str] | None = None,
    stdin_isatty: bool | None = None,
) -> dict[str, str]:
    """Enforce out-of-band human approval policy before executing privileged CLI mutations.

    Modes (highest precedence first):
    1. Host secret mode (``OMP_FLUENT_APPROVAL_SECRET`` is set):
       Requires a valid constant-time HMAC-SHA256 ``approval_token`` bound to ``run_id``
       (and optional ``nonce`` / ``issued_at`` TTL window).
    2. Interactive TTY mode (``require_tty=True`` or ``OMP_FLUENT_REQUIRE_TTY`` in 1/true/yes):
       Requires an interactive terminal and exact human confirmation phrase ``APPROVE <target_id>``.
    3. Default compatibility mode (no host secret & TTY not enforced):
       Permits standard out-of-band CLI execution (``approval_method="oob-cli"``), attaching a
       ``hardening_note`` field on non-interactive stdin.
    """
    strict_oob = os.environ.get("OMP_FLUENT_STRICT_OOB", "").strip().lower() in {"1", "true", "yes"}
    secret = os.environ.get("OMP_FLUENT_APPROVAL_SECRET", "").strip()
    if secret:
        env_ttl = os.environ.get("OMP_FLUENT_REQUIRE_HMAC_TTL", "").strip().lower() in {"1", "true", "yes"}
        enforce_ttl = require_hmac_ttl or env_ttl or strict_oob
        if enforce_ttl and issued_at is None:
            raise OobAuthError(
                "approval_timestamp_required",
                (
                    f"OMP_FLUENT_REQUIRE_HMAC_TTL is active; --issued-at timestamp is required for "
                    f"{action} ({target_id})."
                ),
            )
        if issued_at is not None:
            if (
                isinstance(max_age_seconds, bool)
                or not isinstance(max_age_seconds, (int, float))
                or not math.isfinite(float(max_age_seconds))
                or float(max_age_seconds) <= 0.0
            ):
                raise OobAuthError(
                    "invalid_approval_window",
                    f"Approval max_age_seconds must be a positive finite number, got {max_age_seconds!r}.",
                )
            if (
                isinstance(issued_at, bool)
                or not isinstance(issued_at, (int, float))
                or not math.isfinite(float(issued_at))
            ):
                raise OobAuthError(
                    "invalid_approval_timestamp",
                    f"Approval token issued_at for {action} ({target_id}) must be a finite numeric timestamp.",
                )
            age_s = time.time() - float(issued_at)
            if not math.isfinite(age_s) or age_s > float(max_age_seconds) or age_s < -60.0:
                raise OobAuthError(
                    "approval_token_expired",
                    (
                        f"Approval token timestamp for {action} ({target_id}) is outside the "
                        f"{max_age_seconds}s validity window. Issue a fresh token and retry."
                    ),
                )
        provided = (approval_token or "").strip().lower()
        expected = compute_approval_hmac(
            secret,
            action=action,
            target_id=target_id,
            actor=actor,
            run_id=run_id,
            nonce=nonce,
            issued_at=issued_at,
        ).lower()
        if not provided or not hmac.compare_digest(provided, expected):
            scope_hint = f" on run '{run_id.strip()}'" if run_id.strip() else ""
            raise OobAuthError(
                "invalid_approval_token",
                (
                    f"Host approval secret is active; valid --approval-token is required for "
                    f"{action} ({target_id}){scope_hint}. "
                    "Run this command from your host terminal with a matching HMAC token."
                ),
            )
        return {"approval_method": "oob-hmac-token", "verified_by": "hmac-sha256"}

    env_tty = os.environ.get("OMP_FLUENT_REQUIRE_TTY", "").strip().lower() in {"1", "true", "yes"}
    if require_tty or env_tty or strict_oob:
        is_tty = stdin_isatty if stdin_isatty is not None else bool(getattr(sys.stdin, "isatty", lambda: False)())
        if not is_tty:
            raise OobAuthError(
                "interactive_tty_required",
                (
                    f"Out-of-band {action} requires an interactive human TTY; "
                    "non-interactive shell execution is blocked. Open a local terminal and re-run."
                ),
            )
        expected_phrase = f"APPROVE {target_id.strip()}"
        prompt_fn = interactive_prompt if interactive_prompt is not None else input
        run_hint = f" [run={run_id.strip()}]" if run_id.strip() else ""
        try:
            response = str(prompt_fn(f"Type '{expected_phrase}' to confirm {action}{run_hint} as {actor}: ")).strip()
        except EOFError as exc:
            raise OobAuthError("tty_confirmation_aborted", "No confirmation received on TTY.") from exc
        if response != expected_phrase:
            raise OobAuthError(
                "tty_confirmation_mismatch",
                f"Confirmation phrase did not match expected '{expected_phrase}'.",
            )
        return {"approval_method": "oob-tty", "verified_by": "interactive-tty"}

    is_tty = stdin_isatty if stdin_isatty is not None else bool(getattr(sys.stdin, "isatty", lambda: False)())
    result = {"approval_method": "oob-cli", "verified_by": "cli-default"}
    if not is_tty:
        result["hardening_note"] = (
            "Executed in compatibility oob-cli mode on non-interactive stdin; "
            "set OMP_FLUENT_REQUIRE_TTY=1 or OMP_FLUENT_APPROVAL_SECRET for strict human approval."
        )
    return result
