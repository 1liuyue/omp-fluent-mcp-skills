from __future__ import annotations

import argparse
import asyncio
import json
import re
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

from ._stdio import run_stdio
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
    ApprovedTransactionRequest,
    action_target,
    execute_approved_transaction,
)
from .tool_workflow import MUTATING_SOLVER_TOOLS, WORKFLOW_PHASES
from .tool_registry import (
    COMPAT_ROUTE,
    InvocationMode,
    bind_factory,
    bind_wire_callable,
    capability_specs,
    catalog_entry,
    companion_names,
    local_overrides,
    offline_tool_names,
    server_names,
    validate_binding,
    validate_catalog_bindings,
)
from .tools import companion_domain_tools
from .upstream import register_solve_tools

from omp_fluent_mcp._resources import (
    contract_file as _omp_contract_file,
    data_file as _omp_data_file,
)
from omp_fluent_mcp.tool_profiles import CORE_TOOL_PROFILE, STRICT_ADMIN_TOOLS, VALID_TOOL_PROFILES, visible_names
from omp_fluent_mcp.config import (
    apply_config_to_environment,
    default_config_path,
    load_config,
    resolve_policy_mode,
    resolve_tool_profile,
)

_PITFALLS_CATALOG_PATH = _omp_data_file("pitfalls.json")

#: Concise self-describing instructions shipped with the MCP server so users
#: without custom skills still know the four hard safety floors and tool map.
SERVER_INSTRUCTIONS = """\
Ansys Fluent 2024 R2 (v242) MCP server (`omp-fluent-mcp`).

Enforced safety invariants (apply regardless of which skill or prompt is used):
1. Source geometry, mesh, case, and data files are strictly read-only; write all outputs to a dedicated run directory.
2. Direct `run_code` is disabled; every Fluent write must go through `apply_cfd_transaction` (checkpoint -> execute -> readback -> rollback on failure).
3. Missing fields, failed loaders, and non-finite values (NaN/Inf) are never reported as zero or success.
4. Only close sessions owned by this server (`disconnect`); never kill external Fluent processes or expose `server-info` credentials.

Tool families:
- Session & discovery: `connect`, `disconnect`, `session_status`, `solver_status`, `get_state`, `search_api`, `settings_outline`, `describe_path`, `summarize_setup`
- Meshing: `meshing_status`, `mesh_quality`, `switch_to_solver`
- Fields, monitors & flux: `get_field_data`, `compute_field_reduction`, `get_monitors`, `interrupt_solver`, `compute_flux_balance`, `compute_boundary_flux`
- Offline & rendering (zero Fluent license): `inspect_saved_case`, `audit_step_geometry`, `audit_mesh_h5`, `render_case_figure`
- Composite SOP audits: `cfd_preflight`, `cfd_audit_run`, `cfd_audit_figure`
- Controlled writes: `apply_cfd_transaction`, `validate_code`

Async rule: client tool calls time out after 30 s. While a long operation is running, poll `session_status` only (`operation=` and `state=`); other solver tools return `operation_in_progress`.

Contract documentation resources (read on demand):
- `omp://policy` (active policy mode `standard`|`strict` and active domain tool profile)
- `omp://docs` (index: slugs, headings, char/token estimates for progressive reading)
- `omp://docs/<slug>` (full document) and `omp://docs/<slug>/<section-anchor>` (one section)
- `omp://docs/gates`, `omp://docs/modes`, `omp://docs/steps`, `omp://docs/templates`, `omp://docs/validator-map`
- `fluent://pitfalls/catalog`, `fluent://workflow/phase`, `fluent://session/monitors/tail`
"""


def _markdown_doc_sections_with_spans(text: str) -> list[dict[str, Any]]:
    """Parse all markdown headings (ignoring fenced code blocks) with line spans."""
    lines = text.splitlines()
    headings: list[tuple[int, int, str]] = []
    in_fence = False
    for index, line in enumerate(lines):
        if re.match(r"^\s*```", line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))

    sections: list[dict[str, Any]] = []
    seen_anchors: dict[str, int] = {}
    for pos, (start, level, title) in enumerate(headings):
        end = len(lines)
        for next_start, next_level, _ in headings[pos + 1 :]:
            if next_level <= level:
                end = next_start
                break
        base_anchor = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or f"section-{pos + 1}"
        count = seen_anchors.get(base_anchor, 0) + 1
        seen_anchors[base_anchor] = count
        anchor = base_anchor if count == 1 else f"{base_anchor}-{count}"
        body = "\n".join(lines[start:end]).strip()
        sections.append(
            {
                "level": level,
                "title": title,
                "anchor": anchor,
                "lines": end - start,
                "chars": len(body),
                "estimated_tokens": max(1, len(body) // 4),
                "_start": start,
                "_end": end,
            }
        )
    return sections


def _markdown_doc_sections(text: str) -> list[dict[str, Any]]:
    """Split a markdown document into heading-level sections with stable anchors."""
    return [
        {k: v for k, v in section.items() if not k.startswith("_")}
        for section in _markdown_doc_sections_with_spans(text)
    ]


def _contract_doc_section(slug: str, anchor: str) -> str:
    if slug not in _CONTRACT_DOC_SLUGS:
        return (
            f"# Unknown document `{slug}`\n\n"
            f"Available documents: {', '.join(_CONTRACT_DOC_SLUGS)}\n"
        )
    path = _omp_contract_file(f"{slug}.md")
    if not path.is_file():
        return f"# {slug}\n\nContract document not found.\n"
    text = path.read_text(encoding="utf-8")
    wanted = anchor.strip().lower()
    lines = text.splitlines()
    sections = _markdown_doc_sections_with_spans(text)
    for section in sections:
        if section["anchor"] == wanted:
            return "\n".join(lines[section["_start"] : section["_end"]]).strip() + "\n"
    anchors = ", ".join(section["anchor"] for section in sections)
    return f"# Section `{anchor}` not found in `{slug}`\n\nAvailable sections: {anchors}\n"

_CONTRACT_DOC_SLUGS = ("gates", "modes", "steps", "templates", "validator-map")


def _capability_description(spec: Any) -> str:
    """Describe one capability from its binding view, including disclosed effects."""
    description = spec.description or f"advertised by this compat leaf: {spec.name}"
    if spec.side_effects:
        return f"{description} Side effects: {', '.join(spec.side_effects)}."
    return description


from omp_platform._primitives import decode_fluent_text as _decode_fluent_report_bytes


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
        async with server._phase_lock:
            # Re-enable all registered tools first, then disable only tools outside the phase allowlist.
            # Avoids `only=True`, which could unintentionally hide MCP resources.
            server.enable(components={"tool"})
            all_tool_names = {t.name for t in await server.list_tools()}
            allowlist = WORKFLOW_PHASES[key]
            profile_allowed = server._profile_allowed_tools()
            effective_allowed: set[str] | None = None
            if allowlist is not None and profile_allowed is not None:
                effective_allowed = set(allowlist) & set(profile_allowed)
            elif allowlist is not None:
                effective_allowed = set(allowlist)
            elif profile_allowed is not None:
                effective_allowed = set(profile_allowed)
            if effective_allowed is not None:
                to_disable = all_tool_names - effective_allowed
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
        revision: Optional[int] = None,
        reason: Optional[str] = None,
        dry_run: bool = False,
        preview_sha256: Optional[str] = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        if dry_run or preview_sha256 is not None:
            from .tool_transaction import _validate_request
            from omp_platform.workflow.planning import digest

            resolved, missing, errors = _validate_request(
                run_dir=run_dir, step_id=step_id, capability=capability, patch_code=patch_code,
                idempotency_key=idempotency_key, expected_readback=expected_readback,
                verification_probe=verification_probe, monitor_sets=monitor_sets,
                verify_iters=verify_iters, rollback_on=rollback_on, write_scope=write_scope,
                snapshot_dir=snapshot_dir,
            )
            if resolved is None:
                return error_envelope(error_code="invalid_arguments", message="Invalid preview request",
                                      error_class="precondition", missing=missing, details=errors,
                                      recovery=recovery_directive("fix_arguments"))
            fingerprint = digest(dict(request={**resolved, "triggers": sorted(resolved["triggers"])},
                                      snapshot_dir=snapshot_dir, revision=revision, reason=reason,
                                      policy=server._policy_mode))
            if preview_sha256 is not None and preview_sha256 != fingerprint:
                return error_envelope(error_code="invalid_arguments", message="Stale preview digest",
                                      error_class="precondition", recovery=recovery_directive("fix_arguments"))
            if dry_run:
                return dict(status="ok", dry_run=True, preview_sha256=fingerprint, authorized=False,
                            validation="request-shape-only", step_id=step_id, capability=capability,
                            write_scope=write_scope, expected_readback=expected_readback,
                            verification_probe=verification_probe, verify_iters=verify_iters)
        outcome = await execute_approved_transaction(
            ApprovedTransactionRequest(
                backend=server.backend,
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
                policy_mode=server._policy_mode,
                revision=revision,
            )
        )
        return outcome.payload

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

    def __init__(
        self,
        *,
        expose_tools: Iterable[str] | None = None,
        policy: str | None = None,
        tool_profile: str | None = None,
        **kwargs: Any,
    ) -> None:
        install_api_help_patch()
        validate_catalog_bindings()
        install_leaf_error_guard(receipt_guard)
        self._workflow_phase: str = "all"
        self._phase_lock: asyncio.Lock = asyncio.Lock()
        self._report_export_locks: dict[tuple[int, Path], asyncio.Lock] = {}
        self._policy_mode: str = resolve_policy_mode(policy, default="strict")
        self._tool_profile: str = resolve_tool_profile(tool_profile, default="full")
        self._surface_registrations: set[str] = set()
        backends = kwargs.pop("backends", None) or {"pyfluent": CompatPyFluentBackend()}
        kwargs.setdefault("instructions", SERVER_INSTRUCTIONS)
        super().__init__(expose_tools=expose_tools, backends=backends, **kwargs)
        self._register_phase_and_transaction_tools()
        self._register_compat_resources()
        self._validate_surface_bindings()
        self._ensure_error_output_schemas()
        self._apply_profile_visibility()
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
        """Reject phase- or profile-hidden tools on the actual tools/call path."""
        allowlist = WORKFLOW_PHASES.get(self._workflow_phase)
        profile_allowed = self._profile_allowed_tools()
        phase_hidden = allowlist is not None and name not in allowlist
        profile_hidden = profile_allowed is not None and name not in profile_allowed
        if phase_hidden or profile_hidden:
            if profile_hidden:
                error_code = "profile_tool_hidden"
                message = (
                    f"tool {name!r} is hidden by tool profile {self._tool_profile!r} "
                    f"and policy {self._policy_mode!r}"
                )
                hint = (
                    "use tool_profile='full' (and policy 'strict' for formal-only tools) "
                    "to expose this tool"
                )
            else:
                error_code = "phase_tool_hidden"
                message = (
                    f"tool {name!r} is hidden in workflow phase {self._workflow_phase!r}; "
                    "call set_workflow_phase to change the active phase"
                )
                hint = "call set_workflow_phase with an allowed phase"
            payload = error_envelope(
                error_code=error_code,
                message=message,
                error_class="precondition",
                recovery=recovery_directive("fix_arguments", hint=hint),
                tool=name,
                route=COMPAT_ROUTE,
                phase=self._workflow_phase,
                policy_mode=self._policy_mode,
                tool_profile=self._tool_profile,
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
        from ansys.fluent.mcp.common.host import set_resolved_annotations

        spec = tool.spec
        name = spec.name
        guarded = bind_wire_callable(
            tool.handler,
            tool=name,
            route=COMPAT_ROUTE,
            error_guard=lambda fn, _name=name: receipt_guard(
                fn, tool=_name, route=COMPAT_ROUTE
            ),
            invocation_mode=InvocationMode.STANDALONE,
            name=name,
            qualname=f"CompatSolveMCP._standalone.{name}",
            doc=spec.description,
        )
        annotations = dict(getattr(guarded, "__annotations__", {}) or {})
        set_resolved_annotations(guarded, annotations)
        self.tool(name=name, description=spec.description)(guarded)

    def _all_registered_tool_names(self) -> set[str]:
        """Return every tool name registered on this server (upstream + companion + server)."""
        names = set(self._surface_registrations)
        provider = getattr(self, "_local_provider", None)
        components = getattr(provider, "_components", None)
        if isinstance(components, dict):
            for key, comp in components.items():
                if str(key).startswith("tool:"):
                    tname = getattr(comp, "name", None)
                    if isinstance(tname, str) and tname:
                        names.add(tname)
        return names

    def _profile_allowed_tools(self) -> frozenset[str] | None:
        """Return the tool allowlist imposed by ``tool_profile`` and ``policy_mode``, or None for all."""
        if self._tool_profile == "full" and self._policy_mode == "strict":
            return None
        return visible_names(self._all_registered_tool_names(), self._policy_mode, self._tool_profile)

    def _apply_profile_visibility(self) -> None:
        allowed = self._profile_allowed_tools()
        if allowed is None:
            return
        to_disable = self._all_registered_tool_names() - set(allowed)
        if to_disable:
            self.disable(names=to_disable, components={"tool"})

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
            """Active workflow phase, policy mode, tool profile, and warm worker pool telemetry."""
            return json.dumps(
                {
                    "active_phase": self._workflow_phase,
                    "policy_mode": self._policy_mode,
                    "tool_profile": self._tool_profile,
                    "allowed_phases": sorted(WORKFLOW_PHASES),
                    "worker_pool": get_worker_pool().stats(),
                },
                indent=2,
            )

        @self.resource("omp://docs", mime_type="application/json")
        def docs_index_resource() -> str:
            """Index of contract docs with heading-level sections and token estimates."""
            documents = []
            for _slug in _CONTRACT_DOC_SLUGS:
                path = _omp_contract_file(f"{_slug}.md")
                if not path.is_file():
                    continue
                text = path.read_text(encoding="utf-8")
                sections = _markdown_doc_sections(text)
                documents.append(
                    {
                        "slug": _slug,
                        "uri": f"omp://docs/{_slug}",
                        "title": sections[0]["title"] if sections else _slug,
                        "chars": len(text),
                        "estimated_tokens": max(1, len(text) // 4),
                        "sections": sections,
                    }
                )
            return json.dumps(
                {
                    "docs": documents,
                    "howto": "Read omp://docs/<slug> for the full document or omp://docs/<slug>/<anchor> for one section.",
                },
                indent=2,
            )

        @self.resource("omp://policy", mime_type="application/json")
        def policy_resource() -> str:
            """Active governance policy mode, tool profile, enforced invariants, and contract doc URIs."""
            return json.dumps(
                {
                    "policy_mode": self._policy_mode,
                    "tool_profile": self._tool_profile,
                    "enforced_invariants": [
                        "read-only source geometry/mesh/case/data",
                        "writes isolated to a run directory via apply_cfd_transaction (checkpoint -> readback -> rollback)",
                        "non-finite or missing field data never reported as zero or success",
                        "owned session cleanup only; never kill unrelated processes or expose server-info credentials",
                    ],
                    "available_docs": [f"omp://docs/{slug}" for slug in _CONTRACT_DOC_SLUGS],
                    "docs_index": "omp://docs",
                    "docs_section_template": "omp://docs/{slug}/{anchor}",
                },
                indent=2,
            )

        @self.resource("omp://docs/{slug}/{anchor}", mime_type="text/markdown")
        def contract_doc_section_resource(slug: str, anchor: str) -> str:
            """Read one heading section of a contract document on demand."""
            return _contract_doc_section(slug, anchor)

        @self.resource("omp://memory/index", mime_type="application/json")
        def memory_index_resource() -> str:
            """L0 compact catalog of core CFD memory cards (with projection counts)."""
            from omp_platform.memory_store import list_index

            return json.dumps(list_index(), ensure_ascii=False, indent=2)

        @self.resource("omp://memory/index/{layer}", mime_type="application/json")
        def memory_index_layer_resource(layer: str) -> str:
            """L0 catalog slice for one layer: core, pitfall, glossary, contract, or all."""
            from omp_platform.memory_store import INDEX_LAYERS, list_index

            key = str(layer or "core").strip().lower()
            if key not in INDEX_LAYERS:
                return json.dumps(
                    error_envelope(
                        error_code="invalid_arguments",
                        message=f"unknown memory index layer {layer!r}",
                        error_class="precondition",
                        recovery=recovery_directive(
                            "fix_arguments",
                            hint=f"choose one of {list(INDEX_LAYERS)}",
                        ),
                        tool="omp://memory/index/{layer}",
                        route=COMPAT_ROUTE,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            return json.dumps(list_index(layer=key), ensure_ascii=False, indent=2)

        @self.resource("omp://memory/pack/{stage}", mime_type="application/json")
        def memory_pack_resource(stage: str) -> str:
            """L1 token-bounded memory pack for one simulation stage (max_tokens=800)."""
            from omp_platform.memory_store import DEFAULT_MAX_TOKENS, resolve_pack

            return json.dumps(
                resolve_pack({"stage": stage}, max_tokens=DEFAULT_MAX_TOKENS),
                ensure_ascii=False,
                indent=2,
            )

        @self.resource("omp://memory/card/{card_id}", mime_type="application/json")
        def memory_card_resource(card_id: str) -> str:
            """L2 full JSON for one memory card (or projected pitfall) by exact ID."""
            from omp_platform.memory_store import get_card

            card = get_card(card_id)
            if card is None:
                return json.dumps(
                    error_envelope(
                        error_code="memory_card_not_found",
                        message=f"memory card {card_id!r} not found",
                        error_class="precondition",
                        recovery=recovery_directive(
                            "fix_arguments",
                            hint="read omp://memory/index to list valid card IDs",
                        ),
                        tool="omp://memory/card/{card_id}",
                        route=COMPAT_ROUTE,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            return json.dumps(card, ensure_ascii=False, indent=2)

        for _slug in _CONTRACT_DOC_SLUGS:
            def _make_doc_reader(doc_slug: str):
                def _read_doc() -> str:
                    path = _omp_contract_file(f"{doc_slug}.md")
                    if path.is_file():
                        return path.read_text(encoding="utf-8")
                    return f"# {doc_slug}\n\nContract document not found.\n"

                _read_doc.__name__ = f"omp_doc_{doc_slug.replace('-', '_')}"
                _read_doc.__doc__ = f"Canonical contract document: {doc_slug}.md"
                return _read_doc

            self.resource(f"omp://docs/{_slug}", mime_type="text/markdown")(_make_doc_reader(_slug))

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





def _report_export_lock(server: "CompatSolveMCP", output_path: Optional[str]) -> Optional[asyncio.Lock]:
    if not output_path:
        return None
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, Path(output_path).expanduser().resolve())
    locks = server._report_export_locks
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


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
            payload = (
                await execute_approved_transaction(
                    ApprovedTransactionRequest(
                        backend=server.backend,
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
                        policy_mode=server._policy_mode,
                    )
                )
            ).payload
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
        export_lock = (
            _report_export_lock(server, output_path)
            if action in {"export_html", "export_pdf", "export_pptx"} and output_path
            else None
        )
        if export_lock is not None:
            async with export_lock:
                refused = refuse_existing_report_export(action, output_path)
                if refused is not None:
                    return refused
                result = require_connected_result(await server.backend.run_code(snippet))
        else:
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
    parser.add_argument("--policy", choices=("standard", "strict"), default=None)
    parser.add_argument("--tool-profile", choices=sorted(VALID_TOOL_PROFILES), default=None)
    return parser


def launcher(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    config_path = default_config_path()
    cfg = load_config(config_path)
    if cfg is not None:
        apply_config_to_environment(cfg)
    server = CompatSolveMCP(
        policy=resolve_policy_mode(args.policy, config_path=config_path),
        tool_profile=resolve_tool_profile(args.tool_profile, config_path=config_path),
    )
    if args.transport == "stdio":
        run_stdio(server)
    else:
        server.run(transport="http", host=args.host, port=args.port)


if __name__ == "__main__":
    launcher()
