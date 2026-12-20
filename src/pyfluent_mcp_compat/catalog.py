"""Single source of truth for flat, 100% annotation-pure MCP tool metadata (M0 spine)."""
from __future__ import annotations

from dataclasses import dataclass

VALID_LAYERS: tuple[str, ...] = ("env", "frame", "mesh", "solve", "post", "deliver", "all")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    layer: str
    access: str  # "R" | "C" | "W" | "A" | "D"
    read_only_hint: bool
    destructive_hint: bool
    description: str
    allowed_layers: tuple[str, ...] = ()


M0_CATALOG: tuple[ToolSpec, ...] = (
    ToolSpec("env_probe", "env", "R", True, False, "Probe host capabilities, Python runtime, and current session_id."),
    ToolSpec("run_status", "frame", "R", True, False, "Read run metadata, gates, artifacts, and transaction state."),
    ToolSpec("create_run", "frame", "W", False, False, "Initialize a new SQLite-backed run directory.", ("frame", "all")),
    ToolSpec("set_workflow_phase", "frame", "C", False, False, "Set active workflow layer for (session_id, run_id)."),
    ToolSpec(
        "grant_manage",
        "frame",
        "A",
        False,
        False,
        "Propose a pending Permission Grant (with challenge_nonce) or revoke an active grant. Cannot self-approve.",
        ("frame", "all"),
    ),
    ToolSpec("connect", "frame", "C", False, False, "Connect to a solver backend session."),
    ToolSpec("disconnect", "frame", "C", False, False, "Disconnect the owned solver backend session."),
    ToolSpec(
        "cfd_transaction",
        "solve",
        "W",
        False,
        False,
        "Run dry_run preview or Saga compensating write against the connected solver.",
        ("mesh", "solve", "all"),
    ),
    ToolSpec(
        "solve_control",
        "solve",
        "W",
        False,
        False,
        "Save/reload case-data snapshots and control solver lifecycle.",
        ("solve", "all"),
    ),
    ToolSpec(
        "report_build",
        "deliver",
        "W",
        False,
        False,
        "Build offline Markdown evidence report from state.db and register artifact.",
        ("deliver", "all"),
    ),
)

CATALOG_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in M0_CATALOG}
