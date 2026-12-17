from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
from typing import Any, Iterable, Optional

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent
from ansys.fluent.mcp.common.connection_guard import require_connected_result
from ansys.fluent.mcp.common.file_handlers import normalize_path_for_fluent
from ansys.fluent.mcp.common.models import CapabilityInfo
from ansys.fluent.mcp.solve import SolveMCP

from ._upstream_bridge import install_leaf_error_guard, set_backend_tool_inventory
from ._worker_pool import get_worker_pool
from .annotations import companion_annotations_for, official_hint_override_for
from .backend import CompatPyFluentBackend
from .catalog import install_api_help_patch
from .error_receipt import (
    error_envelope,
    error_output_schema,
    from_not_connected,
    persist_error_receipt,
    recovery_directive,
    run_context,
)
from .error_receipt_typed import receipt_guard
from .tool_transaction import (
    action_target,
    apply_cfd_transaction_tool,
    execute_approved_code_action_tool,
)
from .tool_workflow import MUTATING_SOLVER_TOOLS, WORKFLOW_PHASES
from .tool_registry import (
    COMPAT_ROUTE,
    InvocationMode,
    bind_factory,
    capability_specs,
    catalog_entry,
    companion_names,
    local_overrides,
    offline_tool_names,
    server_names,
    validate_binding,
    validate_catalog_bindings,
    with_tool_identity,
)
from .tools import companion_domain_tools
from .upstream import register_solve_tools

from omp_fluent_mcp._resources import data_file as _omp_data_file

_PITFALLS_CATALOG_PATH = _omp_data_file("pitfalls.json")


def _capability_description(spec: Any) -> str:
    """Describe one capability from its binding view, including disclosed effects."""
    description = spec.description or f"advertised by this compat leaf: {spec.name}"
    if spec.side_effects:
        return f"{description} Side effects: {', '.join(spec.side_effects)}."
    return description


def _decode_fluent_report_bytes(raw: bytes) -> tuple[str, str]:
    """Decode Fluent report output as UTF-8 first, then Windows GBK without mojibake."""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", errors="replace"), "gbk+replace"


def set_workflow_phase_binding(server: "CompatSolveMCP"):
    """Canonical factory for the phase-selection server closure."""

    @receipt_guard
    async def set_workflow_phase(
        phase: str = "all",
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        key = str(phase or "all").strip().lower()
        if key not in WORKFLOW_PHASES:
            return error_envelope(
                error_code="invalid_arguments",
                message=f"unknown workflow phase {phase!r}",
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments", hint="pass one of the allowed_phases"
                ),
                allowed_phases=sorted(WORKFLOW_PHASES),
            )
        # Re-enable all registered tools first, then disable only tools outside the phase allowlist.
        # Avoids `only=True`, which could unintentionally hide MCP resources.
        server.enable(components={"tool"})
        all_tool_names = {t.name for t in await server.list_tools()}
        allowlist = WORKFLOW_PHASES[key]
        if allowlist is not None:
            to_disable = all_tool_names - set(allowlist)
            if to_disable:
                server.disable(names=to_disable, components={"tool"})
        server._workflow_phase = key
        visible = sorted(t.name for t in await server.list_tools())
        hidden_mutating = sorted(MUTATING_SOLVER_TOOLS - set(visible))
        if ctx is not None:
            send_notif = getattr(ctx, "send_notification", None)
            if callable(send_notif):
                try:
                    from mcp.types import ToolListChangedNotification

                    await send_notif(ToolListChangedNotification())
                except Exception:  # noqa: BLE001
                    pass
        return {
            "status": "ok",
            "phase": key,
            "visible_tool_count": len(visible),
            "visible_tools": visible,
            "hidden_mutating_tools": hidden_mutating,
        }

    return set_workflow_phase


def apply_cfd_transaction_binding(server: "CompatSolveMCP"):
    """Canonical factory for the transaction server closure."""

    @receipt_guard
    async def apply_cfd_transaction(
        run_dir: Optional[str] = None,
        step_id: Optional[str] = None,
        capability: Optional[str] = None,
        patch_code: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        expected_readback: Optional[dict[str, Any]] = None,
        verification_probe: Optional[dict[str, Any]] = None,
        verify_iters: int = 0,
        monitor_sets: Optional[list[str]] = None,
        rollback_on: Optional[list[str]] = None,
        write_scope: str = "solution",
        snapshot_dir: Optional[str] = None,
        reason: Optional[str] = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        result = await apply_cfd_transaction_tool(
            server.backend,
            run_dir=run_dir,
            step_id=step_id,
            capability=capability,
            patch_code=patch_code,
            idempotency_key=idempotency_key,
            expected_readback=expected_readback,
            verification_probe=verification_probe,
            verify_iters=verify_iters,
            monitor_sets=monitor_sets,
            rollback_on=rollback_on,
            write_scope=write_scope,
            snapshot_dir=snapshot_dir,
            reason=reason,
            ctx=ctx,
        )
        return result

    return apply_cfd_transaction


def find_named_object_binding(server: "CompatSolveMCP"):
    """Canonical factory for the local override of ``find_named_object``."""

    @receipt_guard
    async def find_named_object(name: str) -> list[dict[str, Any]] | dict[str, Any]:
        return await server.backend.find_named_object(name)

    return find_named_object


def find_api_binding(server: "CompatSolveMCP"):
    """Canonical factory for the local override of ``find_api``."""

    @receipt_guard
    async def find_api(
        query: str,
        top_k: int = 10,
        kinds: Optional[list[str]] = None,
        under: Optional[str] = None,
        compact: bool = False,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        hits = await server.backend.find_api(
            query,
            top_k=top_k,
            kinds=kinds,
            under=under,
        )
        if not compact:
            return hits
        return [
            {
                "path": hit.get("path"),
                "kind": hit.get("kind"),
                "score": hit.get("score"),
                "summary": str(
                    hit.get("docstring") or hit.get("description") or ""
                ).strip().split("\n", 1)[0][:160],
            }
            for hit in hits
        ]

    return find_api


def summarize_setup_binding(server: "CompatSolveMCP"):
    """Canonical factory for the local override of ``summarize_setup``."""

    @receipt_guard
    async def summarize_setup() -> dict[str, Any]:
        tmp_file = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
        tmp_file.close()
        tmp = normalize_path_for_fluent(tmp_file.name)
        fp = Path(tmp)
        try:
            snippet = (
                f"session.settings.results.report.summary(write_to_file=True, file_name={tmp!r})"
            )
            result = require_connected_result(await server.backend.run_code(snippet))
            status = getattr(result, "status", "")
            if status != "ok":
                err = (
                    getattr(result, "stderr", None)
                    or getattr(result, "message", None)
                    or "summary command failed"
                )
                return error_envelope(
                    error_code="report_failed",
                    message="summary command failed; inspect details.diagnostic",
                    error_class="internal",
                    recovery=recovery_directive("retry", retryable=True),
                    details={"diagnostic": {"stderr": err}},
                )
            content = ""
            encoding = "utf-8"
            if fp.exists():
                content, encoding = _decode_fluent_report_bytes(fp.read_bytes())
            return {"summary": content or "(no output)", "encoding": encoding}
        finally:
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass

    return summarize_setup


class CompatSolveMCP(SolveMCP):
    """Official SolveMCP with version-aware grounding and bounded comparison."""

    def __init__(self, *, expose_tools: Iterable[str] | None = None, **kwargs: Any) -> None:
        install_api_help_patch()
        validate_catalog_bindings()
        install_leaf_error_guard(receipt_guard)
        self._workflow_phase: str = "all"
        self._surface_registrations: set[str] = set()
        backends = kwargs.pop("backends", None) or {"pyfluent": CompatPyFluentBackend()}
        super().__init__(expose_tools=expose_tools, backends=backends, **kwargs)
        self._register_phase_and_transaction_tools()
        self._register_compat_resources()
        self._validate_surface_bindings()
        self._ensure_error_output_schemas()
        # Advertise the real surface on every backend so session_status answers
        # "what can this server do" without a second tools/list handshake. The
        # inventory is projected from the same bindings the tools are registered
        # from; it is never a second hand-written tool table.
        offline = offline_tool_names()
        inventory = [
            CapabilityInfo(
                name=spec.name,
                description=_capability_description(spec),
                available=True,
                requires_connection=spec.name not in offline,
            )
            for spec in sorted(capability_specs(), key=lambda spec: spec.name)
        ]
        for backend in self._backends.values():
            set_backend_tool_inventory(backend, inventory)

    def _ensure_error_output_schemas(self) -> None:
        """Make every constrained output schema also accept the error envelope."""
        error_schema = error_output_schema()
        provider = getattr(self, "_local_provider", None)
        components = getattr(provider, "_components", None)
        if not isinstance(components, dict):
            return
        for key, tool in list(components.items()):
            if not str(key).startswith("tool:"):
                continue
            schema = getattr(tool, "output_schema", None)
            if not isinstance(schema, dict):
                continue
            if schema.get("additionalProperties") is True and not schema.get("required"):
                continue
            original_branch = {"type": "object"}
            if isinstance(schema.get("properties"), dict):
                original_branch["properties"] = schema["properties"]
            if isinstance(schema.get("required"), list):
                original_branch["required"] = schema["required"]
            wrapped = {
                key_name: value
                for key_name, value in schema.items()
                if key_name != "required"
            }
            wrapped["type"] = "object"
            wrapped["anyOf"] = [original_branch, error_schema]
            try:
                tool.output_schema = wrapped
            except Exception:  # noqa: BLE001 - leave schema unchanged if immutable
                continue

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any):
        """Reject phase-hidden tools on the actual tools/call path, not only tools/list."""
        allowlist = WORKFLOW_PHASES.get(self._workflow_phase)
        if allowlist is not None and name not in allowlist:
            payload = error_envelope(
                error_code="phase_tool_hidden",
                message=(
                    f"tool {name!r} is hidden in workflow phase {self._workflow_phase!r}; "
                    "call set_workflow_phase to change the active phase"
                ),
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="call set_workflow_phase with an allowed phase",
                ),
                tool=name,
                route=COMPAT_ROUTE,
                phase=self._workflow_phase,
            )
            payload = persist_error_receipt(
                payload, run_dir=run_context(arguments)
            )
            return ToolResult(
                structured_content=payload,
                content=[TextContent(type="text", text=json.dumps(payload))],
                is_error=True,
            )
        return await super().call_tool(name, arguments, **kwargs)

    def _not_connected(self, tool_name: str, *, reason: str | None = None) -> dict[str, Any]:
        """Project the canonical not_connected envelope with legacy recovery fields."""
        payload = super()._not_connected(tool_name, reason=reason)
        return from_not_connected(payload, tool=tool_name, route=COMPAT_ROUTE)

    def _claim_tool_name(self, name: str) -> None:
        """Fail closed on uncatalogued or duplicate registrations."""
        if catalog_entry(name) is None:
            raise ValueError(f"tool {name!r} is not in the catalog")
        if name in self._surface_registrations:
            raise ValueError(f"tool {name!r}: duplicate registration on compat leaf")
        self._surface_registrations.add(name)

    def _register_server_binding(self, name: str) -> None:
        """Register a catalogued server/override factory on this leaf."""
        spec, handler = bind_factory(name, self)
        self._claim_tool_name(name)
        self.tool(name=name, description=spec.description)(handler)

    def _validate_surface_bindings(self) -> None:
        """Every owned binding this leaf must register was actually registered."""
        required = set(companion_names()) | set(server_names())
        required |= {
            name for name, _upstream, _kind in local_overrides() if name in self.exposed_tools
        }
        missing = sorted(required - self._surface_registrations)
        if missing:
            raise LookupError(
                f"tool {missing[0]!r}: required binding was not registered on compat leaf"
            )

    def _register_one_domain_tool(self, tool: Any) -> None:
        """Register a domain tool, injecting a backend only for backend-injected ones.

        Upstream always calls ``handler(backend, **kwargs)`` and drops the
        leading parameter from the wire schema. That is correct for domain
        tools whose leading parameter is ``backend`` and wrong for standalone
        tools whose leading parameter is a wire value such as ``run_dir``.
        """
        name = tool.spec.name
        self._claim_tool_name(name)
        mode = getattr(tool, "invocation_mode", InvocationMode.BACKEND_INJECTED)
        if mode is InvocationMode.BACKEND_INJECTED:
            validate_binding(name, tool.handler, mode)
            return super()._register_one_domain_tool(tool)
        if mode is not InvocationMode.STANDALONE:
            raise ValueError(
                f"tool {name!r}: invocation mode {getattr(mode, 'value', mode)!r} "
                f"cannot be registered as a domain tool"
            )
        validate_binding(name, tool.handler, mode)
        if tool.requires_live_session:
            raise ValueError(
                f"tool {name!r}: a standalone binding cannot require a live session"
            )
        self._register_standalone_domain_tool(tool)

    def _register_standalone_domain_tool(self, tool: Any) -> None:
        """Bind a standalone handler with its full wire schema and no backend."""
        from inspect import Parameter, Signature, signature
        from typing import get_type_hints

        from ansys.fluent.mcp.common.host import set_resolved_annotations

        spec = tool.spec
        name = spec.name
        handler = tool.handler
        canonical = handler
        while getattr(canonical, "__wrapped__", None) is not None:
            canonical = canonical.__wrapped__
        try:
            resolved_hints = get_type_hints(canonical, include_extras=True)
        except Exception:  # noqa: BLE001 - fall back to the declared annotations
            resolved_hints = {}

        sig = signature(handler)
        public_params: list[Any] = []
        for param in sig.parameters.values():
            if param.kind in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD):
                raise ValueError(
                    f"tool {name!r}: standalone parameter {param.name!r} must be "
                    f"keyword-only with an annotation, got kind={param.kind.name}"
                )
            if param.annotation is Parameter.empty:
                raise ValueError(
                    f"tool {name!r}: standalone parameter {param.name!r} is missing "
                    f"a type annotation required by the wire schema"
                )
            public_params.append(
                param.replace(annotation=resolved_hints.get(param.name, param.annotation))
            )
        return_annotation = resolved_hints.get("return", sig.return_annotation)
        public_sig = Signature(public_params, return_annotation=return_annotation)

        async def _standalone_impl(**kwargs: Any) -> Any:
            return await handler(**kwargs)

        annotations = {param.name: param.annotation for param in public_params}
        if return_annotation is not Signature.empty:
            annotations["return"] = return_annotation
        _standalone_impl.__signature__ = public_sig  # type: ignore[attr-defined]
        _standalone_impl.__name__ = name
        _standalone_impl.__qualname__ = f"CompatSolveMCP._standalone.{name}"
        _standalone_impl.__doc__ = spec.description
        set_resolved_annotations(_standalone_impl, annotations)

        guarded = with_tool_identity(
            receipt_guard(_standalone_impl), tool=name, route=COMPAT_ROUTE
        )
        guarded.__signature__ = public_sig  # type: ignore[attr-defined]
        set_resolved_annotations(guarded, annotations)
        self.tool(name=name, description=spec.description)(guarded)

    def _register_phase_and_transaction_tools(self) -> None:
        self._register_server_binding("set_workflow_phase")
        self._register_server_binding("apply_cfd_transaction")

    def _register_compat_resources(self) -> None:
        @self.resource("fluent://session/monitors/tail", mime_type="application/json")
        async def monitors_tail_resource() -> str:
            """Bounded tail of live solver monitor sets (or honest not_connected)."""
            if not self.backend.is_connected():
                hint = "Call connect, then read this resource again."
                payload = error_envelope(
                    error_code="not_connected",
                    message="No live solve session is attached; monitor tail is unavailable.",
                    error_class="unavailable",
                    recovery=recovery_directive(
                        "reconnect", retryable=True, next_tool="connect", hint=hint
                    ),
                    details={"monitor_sets": {}},
                    tool="fluent://session/monitors/tail",
                    route=COMPAT_ROUTE,
                    monitor_sets={},
                    retryable=True,
                    next_tool="connect",
                    next_tool_args=None,
                    hint=hint,
                )
                return json.dumps(payload, indent=2)
            res = await self.backend.get_monitors()
            return json.dumps(res, indent=2, default=str)

        @self.resource("fluent://pitfalls/catalog", mime_type="application/json")
        def pitfalls_catalog_resource() -> str:
            """Canonical CFD & Fluent pitfalls catalog (omp_platform/data/pitfalls.json)."""
            if _PITFALLS_CATALOG_PATH.is_file():
                return _PITFALLS_CATALOG_PATH.read_text(encoding="utf-8")
            return json.dumps({"pitfalls": [], "note": "catalog not found"}, indent=2)

        @self.resource("fluent://workflow/phase", mime_type="application/json")
        def workflow_phase_resource() -> str:
            """Active workflow phase, allowed phases, and warm worker pool telemetry."""
            return json.dumps(
                {
                    "active_phase": self._workflow_phase,
                    "allowed_phases": sorted(WORKFLOW_PHASES),
                    "worker_pool": get_worker_pool().stats(),
                },
                indent=2,
            )

    def tool_annotations_for(self, tool_name: str | None) -> dict[str, bool] | None:
        """Return truthful behavior hints, overrides first.

        Uses the official extension point instead of the package-level
        ``LEAF_TOOL_ANNOTATIONS`` map, which must stay untouched. Official
        overrides win (``screenshot`` is not read-only; ``simulation_report``
        writes files), then the companion table (the replacement
        ``compare_files`` is not read-only), then the official classification.
        """
        override = official_hint_override_for(tool_name)
        if override is not None:
            return override
        companion = companion_annotations_for(tool_name)
        if companion is not None:
            return companion
        return super().tool_annotations_for(tool_name)

    def _tool_run_code(self) -> None:
        """Register run_code as an explicit rejection before solver contact."""
        self._claim_tool_name("run_code")

        @self.tool(
            name="run_code",
            description=(
                "Disabled. Direct public run_code is not a Fluent Write path and is rejected "
                "before solver contact; Fluent Writes require an Approved Transaction via "
                "apply_cfd_transaction. Use dedicated read-only tools for inspection."
            ),
        )
        @receipt_guard
        async def run_code(code: str) -> dict[str, Any]:
            del code
            return error_envelope(
                error_code="run_code_disabled",
                message=(
                    "Direct public run_code is disabled; Fluent Writes require an Approved "
                    "Transaction via apply_cfd_transaction."
                ),
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments",
                    next_tool="apply_cfd_transaction",
                    hint=(
                        "use dedicated read-only tools for inspection or apply_cfd_transaction "
                        "with run_dir, step_id, capability, patch_code, idempotency_key and "
                        "expected_readback/verification_probe"
                    ),
                ),
                approved_transaction_required=True,
            )

    def _tool_find_named_object(self) -> None:
        self._register_server_binding("find_named_object")

    def _tool_find_api(self) -> None:
        self._register_server_binding("find_api")

    def _register_tools(self) -> None:
        register_solve_tools(self, companion_domain_tools())

    def _tool_summarize_setup(self) -> None:
        self._register_server_binding("summarize_setup")

    def _tool_simulation_report(self) -> None:
        self._register_server_binding("simulation_report")


def refuse_existing_report_export(
    action: str, output_path: str | None
) -> dict[str, Any] | None:
    """Refuse exports that would replace an existing file or directory."""
    if action not in {"export_html", "export_pdf", "export_pptx"} or output_path is None:
        return None
    target = Path(output_path).expanduser()
    if not target.exists():
        return None
    return error_envelope(
        error_code="output_exists",
        message=f"refusing to overwrite existing path: {target}",
        error_class="precondition",
        recovery=recovery_directive(
            "fix_arguments",
            hint="choose a new output_path or an explicit overwrite strategy",
        ),
    )





def simulation_report_binding(server: "CompatSolveMCP"):
    """Canonical factory for the local override of ``simulation_report``."""

    @receipt_guard
    async def simulation_report(
        action: str = "list",
        report_name: str = "default-report",
        output_path: Optional[str] = None,
        run_dir: Optional[str] = None,
        step_id: Optional[str] = None,
        capability: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        expected_readback: Optional[dict[str, Any]] = None,
        verification_probe: Optional[dict[str, Any]] = None,
        verify_iters: int = 0,
        monitor_sets: Optional[list[str]] = None,
        rollback_on: Optional[list[str]] = None,
        write_scope: str = "settings",
        snapshot_dir: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> dict[str, Any]:
        action = (action or "list").strip().lower()
        valid = {"generate", "export_html", "export_pdf", "export_pptx", "list"}
        if action not in valid:
            return error_envelope(
                error_code="invalid_action",
                message=f"invalid action {action!r}",
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments", hint="choose one of valid_actions"
                ),
                valid_actions=sorted(valid),
            )
        refused = refuse_existing_report_export(action, output_path)
        if refused is not None:
            return refused
        if action == "list":
            snippet = (
                "session.settings.results.report.simulation_reports.list_simulation_reports()"
            )
        elif action == "generate":
            snippet = (
                "session.settings.results.report.simulation_reports"
                f".generate_simulation_report(report_name={report_name!r})"
            )
            out = None
        elif action == "export_html":
            out = normalize_path_for_fluent(output_path or tempfile.mkdtemp(prefix="fluent_report_"))
            snippet = (
                "session.settings.results.report.simulation_reports"
                ".export_simulation_report_as_html("
                f"report_name={report_name!r}, output_dir={out!r})"
            )
        elif action == "export_pdf":
            if output_path is None:
                handle = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                handle.close()
                output_path = handle.name
            out = normalize_path_for_fluent(output_path)
            snippet = (
                "session.settings.results.report.simulation_reports"
                ".export_simulation_report_as_pdf("
                f"report_name={report_name!r}, file_name={out!r})"
            )
        else:
            if output_path is None:
                handle = tempfile.NamedTemporaryFile(suffix=".pptx", delete=False)
                handle.close()
                output_path = handle.name
            out = normalize_path_for_fluent(output_path)
            snippet = (
                "session.settings.results.report.simulation_reports"
                ".export_simulation_report_as_pptx("
                f"report_name={report_name!r}, file_name={out!r})"
            )
        if action == "generate":
            payload = await execute_approved_code_action_tool(
                server.backend,
                patch_code=snippet,
                target=action_target(
                    "simulation_report", "generate", report_name=report_name
                ),
                reason=reason or f"simulation_report generate {report_name}",
                run_dir=run_dir,
                step_id=step_id,
                capability=capability,
                idempotency_key=idempotency_key,
                expected_readback=expected_readback,
                verification_probe=verification_probe,
                verify_iters=verify_iters,
                monitor_sets=monitor_sets,
                rollback_on=rollback_on,
                write_scope=write_scope,
                snapshot_dir=snapshot_dir,
            )
            if payload.get("status") != "ok":
                return payload
            execution = payload.get("execution")
            stdout = (
                execution.get("stdout") if isinstance(execution, dict) else None
            ) or None
            return {
                **payload,
                "action": "generate",
                "report_name": report_name,
                "output_path": None,
                "stdout": stdout,
                "note": "Simulation report generate committed via Approved Transaction.",
            }
        result = require_connected_result(await server.backend.run_code(snippet))
        if getattr(result, "status", "") != "ok":
            return error_envelope(
                error_code="report_failed",
                message=f"simulation report {action} failed",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                details={
                    "diagnostic": {
                        "stderr": getattr(result, "stderr", None) or "",
                        "upstream_error_code": getattr(result, "error_code", None),
                    }
                },
            )
        if action == "list":
            return {
                "reports": getattr(result, "return_value", None),
                "stdout": getattr(result, "stdout", "") or None,
            }
        return {
            "action": action,
            "report_name": report_name,
            "output_path": None if action == "generate" else out,
            "stdout": getattr(result, "stdout", "") or None,
            "note": f"Simulation report {action} completed.",
        }

    return simulation_report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omp-pyfluent-mcp")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    return parser


def launcher(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    server = CompatSolveMCP()
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport="http", host=args.host, port=args.port)


if __name__ == "__main__":
    launcher()
