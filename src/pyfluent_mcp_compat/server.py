"""M0 stable-surface MCP server core (with optional official `mcp` stdio binding)."""
from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Sequence

from omp_platform.post import build_offline_report
from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx import SagaError, SagaExecutor, precheck_transaction
from omp_platform.verdicts import Verdict

from .backends import FakeFluentBackend
from .catalog import M0_CATALOG
from .layers import check_layer_access, validate_layer_name


class OmpMcpServer:
    """Session-isolated, stable-surface MCP tool dispatcher."""

    def __init__(
        self,
        *,
        session_id: str | None = None,
        backend: FakeFluentBackend | None = None,
        allowed_roots: Sequence[str | Path] | None = None,
    ) -> None:
        self.session_id = session_id or f"stdio-{os.getpid()}-{secrets.token_hex(4)}"
        self.backend = backend or FakeFluentBackend()
        self.allowed_roots = list(allowed_roots) if allowed_roots is not None else None

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the stable tools/list catalog with pure MCP ToolAnnotations."""
        return [
            {
                "name": spec.name,
                "description": f"[{spec.layer}/{spec.access}] {spec.description}",
                "annotations": {
                    "readOnlyHint": spec.read_only_hint,
                    "destructiveHint": spec.destructive_hint,
                },
            }
            for spec in M0_CATALOG
        ]

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        run_dir = args.get("run_dir")
        if run_dir is not None and self.allowed_roots is not None:
            try:
                run_dir = str(resolve_confined_path(str(run_dir), self.allowed_roots, must_exist=False))
                args["run_dir"] = run_dir
            except PathSecurityError as exc:
                return {"status": "error", "error_code": "path_security_error", "message": str(exc)}

        store: RunStore | None = None
        if run_dir and name != "create_run":
            candidate = RunStore(run_dir)
            if candidate.db_path.is_file():
                store = candidate

        blocked = check_layer_access(tool_name=name, session_id=self.session_id, store=store)
        if blocked is not None:
            return blocked

        try:
            if name == "env_probe":
                return {
                    "status": "ok",
                    "session_id": self.session_id,
                    "python": sys.version.split()[0],
                    "backend_connected": self.backend.connected,
                }
            if name == "create_run":
                target = RunStore(args["run_dir"])
                meta = target.init_run(
                    decision=str(args.get("decision", "unspecified")),
                    run_id=args.get("run_id"),
                    parent_run_id=args.get("parent_run_id"),
                    parent_checkpoint_sha256=args.get("parent_checkpoint_sha256"),
                )
                return {"status": "ok", "run_meta": meta}
            if name == "run_status":
                if store is None:
                    return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
                return {
                    "status": "ok",
                    "session_id": self.session_id,
                    "active_layer": store.get_session_layer(self.session_id),
                    "run_meta": store.get_run_meta(),
                    "active_grant": store.get_active_grant(),
                    "gates": store.list_gates(),
                    "transactions": store.list_transactions(),
                    "artifacts": store.list_artifacts(),
                }
            if name == "set_workflow_phase":
                if store is None:
                    return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
                layer = validate_layer_name(str(args["layer"]))
                res = store.set_session_layer(self.session_id, layer)
                return {"status": "ok", **res}
            if name == "grant_manage":
                if store is None:
                    return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
                action = str(args.get("action", "propose")).strip().lower()
                if action == "propose":
                    res = store.propose_grant(
                        scope=str(args.get("scope", "write-approved")),
                        allow_actions=args.get("allow_actions"),
                        proposed_by=f"mcp:{self.session_id}",
                    )
                    return {"status": "ok", **res}
                if action == "revoke":
                    res = store.revoke_active_grant(reason=str(args.get("reason", "mcp_revoke")))
                    return {"status": "ok", **res}
                return {
                    "status": "error",
                    "error_code": "self_approval_forbidden",
                    "message": "MCP cannot activate grants; use out-of-band `omp-fluent grant approve`.",
                }
            if name == "connect":
                return {"status": "ok", **self.backend.connect()}
            if name == "disconnect":
                return {"status": "ok", **self.backend.disconnect()}
            if name == "cfd_transaction":
                if store is None:
                    return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
                executor = SagaExecutor(store, self.backend)
                layer = store.get_session_layer(self.session_id)
                patch_scope = str(args.get("patch_scope", layer)).strip().lower()
                if layer == "mesh" and patch_scope != "mesh":
                    return {
                        "status": "error",
                        "error_code": "layer_blocked",
                        "message": f"cfd_transaction in L2 (mesh) forbids patch_scope={patch_scope!r}.",
                        "session_id": self.session_id,
                        "active_layer": layer,
                        "suggested_layer": "solve",
                    }
                patch = dict(args.get("patch") or {})
                spec_snap_path = store.run_dir / "input" / "spec-snapshot.json"
                if spec_snap_path.is_file():
                    snap_data = json.loads(spec_snap_path.read_text(encoding="utf-8"))
                    spec_obj = snap_data.get("spec") if isinstance(snap_data, dict) else None
                    if isinstance(spec_obj, dict):
                        pre = precheck_transaction(
                            spec_obj,
                            patch,
                            boundary_areas=args.get("boundary_areas"),
                        )
                        if pre["overall_verdict"] == Verdict.BLOCKED.value:
                            return {
                                "status": "error",
                                "error_code": "spec_precheck_blocked",
                                "message": "Patch violates frozen physical specification snapshot.",
                                "spec_precheck": pre,
                            }
                expected = args.get("expected_readback")
                if args.get("dry_run", False):
                    return executor.dry_run(layer=layer, patch=patch, expected_readback=expected)
                return executor.execute(
                    idempotency_key=str(args["idempotency_key"]),
                    layer=layer,
                    patch=patch,
                    preview_sha256=str(args["preview_sha256"]),
                    expected_readback=expected,
                    simulate_crash_after_apply=bool(args.get("simulate_crash_after_apply", False)),
                )
            if name == "solve_control":
                if store is None:
                    return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
                grant = store.get_active_grant()
                if grant is None or grant["scope"] == "read-only" or "solve" not in grant["allow_actions"]:
                    return {
                        "status": "error",
                        "error_code": "permission_denied",
                        "message": "Active out-of-band Permission Grant allowing 'solve' is required for solve_control.",
                    }
                action = str(args.get("action", "")).strip().lower()
                if action == "save_reload":
                    cas, dat = self.backend.save_case_data(store.run_dir / "solve" / "final")
                    reloaded = self.backend.reload_case_data(cas, dat)
                    art_cas = store.register_artifact(path=cas, role="final_case", producer="solve_control")
                    art_dat = store.register_artifact(path=dat, role="final_data", producer="solve_control")
                    receipt = store.run_dir / "solve" / "final" / "reload-receipt.json"
                    receipt.write_text(
                        json.dumps({"schema_version": 1, "reloaded": True, **reloaded}, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    art_rcpt = store.register_artifact(path=receipt, role="reload_receipt", producer="solve_control")
                    return {
                        "status": "ok",
                        "reloaded": reloaded,
                        "artifacts": [art_cas, art_dat, art_rcpt],
                    }
                return {"status": "error", "error_code": "invalid_action", "message": f"Unsupported action: {action}"}
            if name == "report_build":
                if store is None:
                    return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
                return build_offline_report(store.run_dir)
            return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled tool: {name}"}
        except SagaError as exc:
            return {"status": "error", "error_code": exc.code, "message": str(exc)}
        except (RunStoreError, KeyError, ValueError, RuntimeError) as exc:
            return {"status": "error", "error_code": "tool_error", "message": str(exc)}


def launcher() -> int:
    """Entrypoint for `omp-pyfluent-mcp` (binds to official `mcp` SDK stdio transport)."""
    try:
        import mcp.server.fastmcp  # type: ignore[import-not-found]
    except ImportError:
        print(
            "Official `mcp` SDK is not installed in this interpreter. Install via `pip install -e .` inside `.venv`.",
            file=sys.stderr,
        )
        return 2
    _ = mcp.server.fastmcp
    print("omp-pyfluent-mcp stdio transport ready (full 29-tool binding lands in P4).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(launcher())
