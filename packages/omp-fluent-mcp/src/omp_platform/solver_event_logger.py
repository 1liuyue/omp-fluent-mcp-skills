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
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omp_platform._primitives import utc_now as _utc_now
from omp_platform.evidence_io import run_transaction


def next_event_seq(events_path: Path, *, floor: int = 0) -> int:
    """Return the next monotonic sequence number for an append-only events.jsonl."""
    max_seq = max(0, int(floor))
    count = 0
    if events_path.is_file():
        try:
            lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            count += 1
            try:
                rec = json.loads(line)
                val = rec.get("seq") if isinstance(rec, dict) else None
                if isinstance(val, int) and not isinstance(val, bool) and val > max_seq:
                    max_seq = val
            except json.JSONDecodeError:
                pass
    return max(max_seq, count) + 1


class SolverEventLogger:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        evidence = self.run_dir / ".evidence"
        self.path = (evidence if evidence.is_dir() else self.run_dir) / "events.jsonl"
        self._seq = self._next_seq() - 1

    def _next_seq(self) -> int:
        return next_event_seq(self.path)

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
        with run_transaction(self.run_dir):
            self._seq = self._next_seq()
            record: dict[str, Any] = {
                "seq": self._seq,
                "utc": _utc_now(),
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
            with self.path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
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
