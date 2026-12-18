"""Case snapshot, journal control and resilient checkpoint/rollback mixin."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import os
import re
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ansys.fluent.mcp.common.errors import (
    BackendUnavailableError,
    InvalidArgumentsError,
    NotConnectedError,
    UpstreamError,
)
from ansys.fluent.mcp.common.validation import validate_python_source

from .catalog import choose_catalog_policy
from .contracts import (
    _WORKFLOW_METHODS,
    _calls_attr,
    contract_error,
    contract_violations,
    contract_warnings,
)
from .error_receipt import error_envelope, recovery_directive
from .upstream import arm_solver_adoption, is_detached


def _file_info(path: Path) -> tuple[int, str]:
    with path.open("rb") as stream:
        return path.stat().st_size, hashlib.file_digest(stream, "sha256").hexdigest()


def _path_probe_error(exc: BaseException) -> dict[str, Any]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "error_code": "path_probe_failed",
        "error_class": "probe",
        "exists": None,
        "is_active": None,
    }


class SnapshotResilienceMixin:
    async def capture_snapshot(
        self, *, out_file: str, overwrite: bool = False
    ) -> dict[str, Any]:
        """Capture the current setup into a new case file."""
        from pathlib import Path

        from ansys.fluent.core import CaseSnapshot

        from ._paths import fluent_path_error
        from .serialization import jsonable

        path_error = fluent_path_error(out_file, role="out_file")
        if path_error is not None:
            return path_error
        path = Path(out_file).expanduser()
        if path.exists() and not overwrite:
            return error_envelope(
                error_code="snapshot_output_exists",
                message=f"snapshot output already exists: {path}",
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments", hint="choose a new out_file or overwrite=True"
                ),
                out_file=str(path),
            )
        solver = self._require()

        def run() -> dict[str, Any]:
            snapshot = CaseSnapshot.from_session(solver)
            try:
                saved = snapshot.save(path)
                version = jsonable(snapshot.fluent_version)
            finally:
                snapshot.close()
            size, digest = _file_info(Path(saved))
            return {
                "status": "ok",
                "action": "capture",
                "out_file": str(saved),
                "source": "session",
                "fluent_version": version,
                "size": size,
                "sha256": digest,
            }

        try:
            async with self._lifecycle.track("case_snapshot_capture") as finish:
                result = await self._run_thread(run)
                finish(result)
                return result
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return error_envelope(
                error_code="snapshot_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

    async def apply_snapshot(
        self, *, case_file: str, include_mesh: bool = True
    ) -> dict[str, Any]:
        """Apply a saved case snapshot to the current solver session."""
        from pathlib import Path

        from ansys.fluent.core import CaseSnapshot

        path = Path(case_file).expanduser()
        if not path.is_file():
            return error_envelope(
                error_code="input_missing",
                message=f"snapshot case file does not exist: {path}",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
                case_file=str(path),
            )
        solver = self._require()

        def run() -> dict[str, Any]:
            snapshot = CaseSnapshot.from_file(path)
            try:
                snapshot.apply_to(solver, include_mesh=include_mesh)
            finally:
                snapshot.close()
            return {
                "status": "ok",
                "action": "apply",
                "applied": True,
                "case_file": str(path),
                "include_mesh": bool(include_mesh),
            }

        try:
            async with self._lifecycle.track("case_snapshot_apply") as finish:
                result = await self._run_thread(run)
                finish(result)
                if result.get("status") == "ok":
                    self._case_path = str(path)
                return result
        except ValueError as exc:
            message = str(exc)
            return error_envelope(
                error_code=(
                    "snapshot_zone_mismatch"
                    if "zone" in message.lower()
                    else "snapshot_incompatible"
                ),
                message=message,
                error_class="validation",
                recovery=recovery_directive("fix_arguments"),
            )
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return error_envelope(
                error_code="snapshot_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

    async def journal_control(
        self,
        *,
        action: str,
        file_name: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Start, stop or inspect the session Python journal."""
        from pathlib import Path

        from ._paths import fluent_path_error

        solver = self._require()
        verb = str(action or "").strip().lower()
        if verb == "start":
            if not file_name:
                return error_envelope(
                    error_code="invalid_arguments",
                    message="start requires file_name",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                )
            path_error = fluent_path_error(file_name, role="file_name")
            if path_error is not None:
                return path_error
            if self._journal_state is not None:
                return error_envelope(
                    error_code="journal_already_active",
                    message="a journal is already active",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                    journal=dict(self._journal_state),
                )
            path = Path(file_name).expanduser()
            if path.exists() and not overwrite:
                return error_envelope(
                    error_code="journal_exists",
                    message=f"journal file already exists: {path}",
                    error_class="precondition",
                    recovery=recovery_directive(
                        "fix_arguments", hint="choose a new file_name or overwrite=True"
                    ),
                    file_name=str(path),
                )

            def start() -> dict[str, Any]:
                solver.journal.start(str(path))
                self._journal_state = {
                    "file_name": str(path),
                    "started_utc": datetime.now(timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                }
                return {"status": "ok", "action": "start", **self._journal_state}

            async with self._lifecycle.track("journal_start") as finish:
                result = await self._run_thread(start)
                finish(result)
                return result
        if verb == "stop":
            if self._journal_state is None:
                return error_envelope(
                    error_code="journal_not_active",
                    message="no journal is active",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                )

            def stop() -> dict[str, Any]:
                solver.journal.stop()
                state = dict(self._journal_state or {})
                self._journal_state = None
                path = Path(state.get("file_name", ""))
                if path.is_file():
                    size, digest = _file_info(path)
                    state.update(
                        {"size": size, "sha256": digest}
                    )
                return {"status": "ok", "action": "stop", **state}

            async with self._lifecycle.track("journal_stop") as finish:
                result = await self._run_thread(stop)
                finish(result)
                return result
        if verb == "status":
            state = dict(self._journal_state or {})
            path = Path(state.get("file_name", "")) if state else None
            if path is not None and path.is_file():
                state["size"] = path.stat().st_size
            return {"status": "ok", "action": "status", "active": bool(state), **state}
        return error_envelope(
            error_code="invalid_arguments",
            message="action must be start, stop or status",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
        )

    async def resilient_control(
        self,
        *,
        action: str,
        name: str | None = None,
        timeout: float | None = None,
        clear_events: bool = False,
        resync: bool = True,
    ) -> dict[str, Any]:
        """Inspect or control resilient mode on the current solver."""
        from ansys.fluent.core.resilient import is_resilient

        from .serialization import jsonable

        solver = self._require()
        verb = str(action or "").strip().lower()
        if verb == "status":
            if not is_resilient(solver):
                return {
                    "status": "ok",
                    "resilient": False,
                    "hint": (
                        "connect with connect_kwargs={'resilient_mode': True, "
                        "'resilient_pool_size': 1}"
                    ),
                }
            resilient = solver.resilient
            config = resilient.config
            last = resilient.last_outcome
            try:
                journal_ops = len(resilient.journal)
            except Exception:  # noqa: BLE001 - journal may be unavailable
                journal_ops = None
            pool_obj = getattr(resilient, "pool", None)
            standbys = getattr(pool_obj, "standbys", None)
            active_sess = getattr(resilient, "active_session", None)
            return {
                "status": "ok",
                "resilient": True,
                "enabled": bool(getattr(resilient, "enabled", True)),
                "config": jsonable(config),
                "checkpoints": [item.to_dict() for item in resilient.checkpoints],
                "last_outcome": last.to_dict() if last is not None else None,
                "pool_size": getattr(getattr(config, "pool", None), "size", None),
                "standby_count": len(standbys) if standbys is not None else 0,
                "failover_active": bool(active_sess is not None and active_sess is not solver),
                "journal_ops": journal_ops,
            }
        if verb == "events":
            events = list(self._resilient_events)
            if clear_events:
                self._resilient_events.clear()
            return {"status": "ok", "events": events, "returned": len(events)}
        if not is_resilient(solver):
            return error_envelope(
                error_code="resilient_not_enabled",
                message="resilient mode is not enabled on this session",
                error_class="precondition",
                recovery=recovery_directive(
                    "reconnect",
                    retryable=True,
                    hint="reconnect with resilient_mode=True",
                ),
            )
        resilient = solver.resilient

        def run() -> dict[str, Any]:
            if verb == "checkpoint":
                if not name:
                    return error_envelope(
                        error_code="invalid_arguments",
                        message="checkpoint requires name",
                        error_class="precondition",
                        recovery=recovery_directive("fix_arguments"),
                    )
                return {
                    "status": "ok",
                    "action": "checkpoint",
                    "checkpoint": resilient.checkpoint(name).to_dict(),
                }
            if verb == "rollback":
                return {
                    "status": "ok",
                    "action": "rollback",
                    "checkpoint": resilient.rollback(name).to_dict(),
                }
            if verb == "undo":
                return {"status": "ok", "action": "undo", "operation": jsonable(resilient.undo())}
            if verb == "redo":
                return {"status": "ok", "action": "redo", "operation": jsonable(resilient.redo())}
            if verb == "wait_for_standbys":
                in_sync = bool(resilient.wait_for_standbys(timeout))
                resync_info = None
                if not in_sync and resync:
                    checkpoint = resilient.checkpoint("auto-resync")
                    in_sync = bool(resilient.wait_for_standbys(timeout))
                    resync_info = {
                        "checkpoint": checkpoint.to_dict(),
                        "in_sync_after": in_sync,
                    }
                return {
                    "status": "ok",
                    "action": "wait_for_standbys",
                    "in_sync": in_sync,
                    "ready_for_failover": in_sync,
                    "resync": resync_info,
                    "warning": None if in_sync else "standby_out_of_sync",
                }
            if verb == "journal":
                script = resilient.journal.to_script()
                return {
                    "status": "ok",
                    "action": "journal",
                    "journal_ops": len(resilient.journal),
                    "script_preview": script[-8000:] if isinstance(script, str) else str(script)[-8000:],
                }
            if verb == "disable":
                resilient.disable()
                return {"status": "ok", "action": "disable", "resilient": False}
            return error_envelope(
                error_code="invalid_arguments",
                message=(
                    "action must be status, checkpoint, rollback, undo, redo, "
                    "wait_for_standbys, events, journal or disable"
                ),
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )

        try:
            async with self._lifecycle.track(f"resilient_{verb}") as finish:
                result = await self._run_thread(run)
                finish(result)
                return result
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return error_envelope(
                error_code="resilient_control_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

