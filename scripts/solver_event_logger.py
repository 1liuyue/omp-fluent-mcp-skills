"""Standardized append-only ``events.jsonl`` producer for Fluent solver runs (P2-1).

Emits schema-consistent adaptive stabilization & checkpoint telemetry consumed
live by ``scripts/sim_dashboard_server.py`` (Stage 04) and audit scripts:
- ``checkpoint_save``
- ``checkpoint_rollback``
- ``urf_step_down`` (single-variable stability trial, recording before/after)
- ``dt_halve`` (adaptive time-step halving for transient runs)
- ``linear_tol_schedule`` (explore 1e-2 -> converge 1e-4)

Strictly append-only inside the run directory; never mutates source cases.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class SolverEventLogger:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        evidence = self.run_dir / ".evidence"
        self.path = (evidence if evidence.is_dir() else self.run_dir) / "events.jsonl"
        self._seq = self._existing_count()

    def _existing_count(self) -> int:
        if not self.path.is_file():
            return 0
        return sum(1 for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip())

    def emit(
        self,
        *,
        phase: str,
        action: str,
        target: str,
        before: Any = None,
        after: Any = None,
        units: str = "",
        status: str = "OK",
        mutating: bool = False,
        readback: Any = None,
        checkpoint: str | None = None,
        reason: str = "",
        iteration: int | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        record: dict[str, Any] = {
            "seq": self._seq,
            "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "phase": phase,
            "action": action,
            "target": target,
            "before": before,
            "after": after,
            "units": units,
            "status": status,
            "mutating": bool(mutating),
            "readback": readback,
            "checkpoint": checkpoint,
            "reason": reason,
            "iteration": iteration,
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record

    def checkpoint_save(self, *, checkpoint: str, iteration: int, reason: str = "") -> dict[str, Any]:
        return self.emit(
            phase="execute",
            action="checkpoint_save",
            target="checkpoint.save",
            after=checkpoint,
            units="iter",
            mutating=True,
            checkpoint=checkpoint,
            iteration=iteration,
            reason=reason,
        )

    def checkpoint_rollback(self, *, from_iter: int, to_checkpoint: str, reason: str) -> dict[str, Any]:
        return self.emit(
            phase="recovery",
            action="checkpoint_rollback",
            target="solver.state.checkpoint",
            before=f"iter-{from_iter}",
            after=to_checkpoint,
            units="iter",
            status="WARN",
            mutating=True,
            checkpoint=to_checkpoint,
            iteration=from_iter,
            reason=reason,
        )

    def urf_step_down(
        self, *, equation: str, before: float, after: float, checkpoint: str, reason: str, readback: float | None = None
    ) -> dict[str, Any]:
        return self.emit(
            phase="recovery",
            action="urf_step_down",
            target=f"solver.urf.{equation}",
            before=before,
            after=after,
            units="dimensionless",
            mutating=True,
            readback=readback,
            checkpoint=checkpoint,
            reason=reason,
        )

    def dt_halve(
        self, *, before_s: float, after_s: float, checkpoint: str, reason: str, readback: float | None = None
    ) -> dict[str, Any]:
        return self.emit(
            phase="recovery",
            action="dt_halve",
            target="solver.transient.dt",
            before=before_s,
            after=after_s,
            units="s",
            mutating=True,
            readback=readback,
            checkpoint=checkpoint,
            reason=reason,
        )

    def linear_tol_schedule(
        self, *, phase_label: str, before: float, after: float, iteration: int, reason: str
    ) -> dict[str, Any]:
        return self.emit(
            phase=phase_label,
            action="linear_tol_schedule",
            target="solver.linear_solver.relTol",
            before=before,
            after=after,
            units="dimensionless",
            mutating=True,
            iteration=iteration,
            reason=reason,
        )
