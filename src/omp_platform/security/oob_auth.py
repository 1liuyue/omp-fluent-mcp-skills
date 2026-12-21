"""Out-of-band human approval boundary enforcement (HMAC host token & interactive TTY)."""
from __future__ import annotations

import hashlib
import hmac
import os
import sys
from typing import Callable


class OobAuthError(RuntimeError):
    """Raised when an out-of-band CLI approval fails authentication or TTY checks."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def compute_approval_hmac(secret: str, *, action: str, target_id: str, actor: str) -> str:
    """Compute a deterministic HMAC-SHA256 approval token bound to action, target_id, and actor."""
    msg = f"{action.strip()}|{target_id.strip()}|{actor.strip()}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_oob_approval(
    *,
    action: str,
    target_id: str,
    actor: str,
    approval_token: str | None = None,
    require_tty: bool = False,
    interactive_prompt: Callable[[str], str] | None = None,
    stdin_isatty: bool | None = None,
) -> dict[str, str]:
    """Enforce out-of-band human approval policy before executing privileged CLI mutations.

    Modes (highest precedence first):
    1. Host secret mode (``OMP_FLUENT_APPROVAL_SECRET`` is set):
       Requires a valid constant-time HMAC-SHA256 ``approval_token``.
    2. Interactive TTY mode (``require_tty=True`` or ``OMP_FLUENT_REQUIRE_TTY`` in 1/true/yes):
       Requires an interactive terminal and exact human confirmation phrase ``APPROVE <target_id>``.
    3. Default compatibility mode (no host secret & TTY not enforced):
       Permits standard out-of-band CLI execution (``approval_method="oob-cli"``).
    """
    secret = os.environ.get("OMP_FLUENT_APPROVAL_SECRET", "").strip()
    if secret:
        provided = (approval_token or "").strip().lower()
        expected = compute_approval_hmac(secret, action=action, target_id=target_id, actor=actor).lower()
        if not provided or not hmac.compare_digest(provided, expected):
            raise OobAuthError(
                "invalid_approval_token",
                (
                    f"Host approval secret is active; valid --approval-token is required for "
                    f"{action} ({target_id})."
                ),
            )
        return {"approval_method": "oob-hmac-token", "verified_by": "hmac-sha256"}

    env_tty = os.environ.get("OMP_FLUENT_REQUIRE_TTY", "").strip().lower() in {"1", "true", "yes"}
    if require_tty or env_tty:
        is_tty = stdin_isatty if stdin_isatty is not None else bool(getattr(sys.stdin, "isatty", lambda: False)())
        if not is_tty:
            raise OobAuthError(
                "interactive_tty_required",
                (
                    f"Out-of-band {action} requires an interactive human TTY; "
                    "non-interactive shell execution is blocked."
                ),
            )
        expected_phrase = f"APPROVE {target_id.strip()}"
        prompt_fn = interactive_prompt if interactive_prompt is not None else input
        try:
            response = str(prompt_fn(f"Type '{expected_phrase}' to confirm {action} as {actor}: ")).strip()
        except EOFError as exc:
            raise OobAuthError("tty_confirmation_aborted", "No confirmation received on TTY.") from exc
        if response != expected_phrase:
            raise OobAuthError(
                "tty_confirmation_mismatch",
                f"Confirmation phrase did not match expected '{expected_phrase}'.",
            )
        return {"approval_method": "oob-tty", "verified_by": "interactive-tty"}

    return {"approval_method": "oob-cli", "verified_by": "cli-default"}
