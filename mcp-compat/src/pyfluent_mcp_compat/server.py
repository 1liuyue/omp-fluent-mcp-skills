from __future__ import annotations

import argparse
from pathlib import Path
import tempfile
from typing import Any, Iterable, Optional

from ansys.fluent.mcp.common.connection_guard import require_connected_result
from ansys.fluent.mcp.common.errors import typed_guard
from ansys.fluent.mcp.common.file_handlers import normalize_path_for_fluent
from ansys.fluent.mcp.common.models import CapabilityInfo
from ansys.fluent.mcp.solve import SolveMCP
from ansys.fluent.mcp.solve.lib.domain_tools import get_solve_domain_tools

from .annotations import companion_annotations_for, official_hint_override_for
from .backend import CompatPyFluentBackend
from .catalog import install_api_help_patch
from .tools import companion_domain_tools
from .upstream import register_solve_tools


def _decode_fluent_report_bytes(raw: bytes) -> tuple[str, str]:
    """Decode Fluent report output as UTF-8 first, then Windows GBK without mojibake."""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", errors="replace"), "gbk+replace"


class CompatSolveMCP(SolveMCP):
    """Official SolveMCP with version-aware grounding and bounded comparison."""

    def __init__(self, *, expose_tools: Iterable[str] | None = None, **kwargs: Any) -> None:
        install_api_help_patch()
        backends = kwargs.pop("backends", None) or {"pyfluent": CompatPyFluentBackend()}
        super().__init__(expose_tools=expose_tools, backends=backends, **kwargs)
        # Advertise the real surface on every backend so session_status answers
        # "what can this server do" without a second tools/list handshake.
        names = set(self._exposed)
        try:
            names |= {tool.spec.name for tool in get_solve_domain_tools()}
        except Exception:  # noqa: BLE001 - inventory is best-effort, never fatal
            pass
        companions = list(companion_domain_tools())
        names |= {tool.spec.name for tool in companions}
        offline = {tool.spec.name for tool in companions if not tool.requires_live_session}
        inventory = [
            CapabilityInfo(
                name=name,
                description="advertised by this compat leaf",
                available=True,
                requires_connection=name not in offline,
            )
            for name in sorted(names)
        ]
        for backend in self._backends.values():
            backend._tool_inventory = inventory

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

    def _tool_find_named_object(self) -> None:
        @self.tool(
            name="find_named_object",
            description=(
                "Resolve a symbolic name across every named-object collection. "
                "Returns matches or a structured error payload."
            ),
        )
        @typed_guard
        async def find_named_object(
            name: str,
        ) -> list[dict[str, Any]] | dict[str, Any]:
            return await self.backend.find_named_object(name)

    def _tool_find_api(self) -> None:
        @self.tool(
            name="find_api",
            description=(
                "Retrieve candidate Fluent settings APIs from the configured "
                "catalog. Returns ranked hits or a structured error payload."
            ),
        )
        @typed_guard
        async def find_api(
            query: str,
            top_k: int = 10,
            kinds: Optional[list[str]] = None,
            under: Optional[str] = None,
            compact: bool = False,
        ) -> list[dict[str, Any]] | dict[str, Any]:
            hits = await self.backend.find_api(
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

    def _register_tools(self) -> None:
        register_solve_tools(self, companion_domain_tools())

    def _tool_summarize_setup(self) -> None:
        """Register ``summarize_setup`` with UTF-8/GBK decoding on Windows Fluent."""

        @self.tool(
            name="summarize_setup",
            description=(
                "Return the full solver setup summary — models, "
                "materials, boundary conditions, solver settings, "
                "discretization schemes, and limits — in a single "
                "call. Equivalent to Fluent's Report > Summary. "
                "Use this FIRST when the user asks 'show me my "
                "setup' or 'what is configured?'. Read-only."
            ),
        )
        @typed_guard
        async def summarize_setup() -> dict[str, Any]:
            tmp_file = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
            tmp_file.close()
            tmp = normalize_path_for_fluent(tmp_file.name)
            fp = Path(tmp)
            try:
                snippet = (
                    f"session.settings.results.report.summary(write_to_file=True, file_name={tmp!r})"
                )
                result = require_connected_result(await self.backend.run_code(snippet))
                status = getattr(result, "status", "")
                if status != "ok":
                    err = (
                        getattr(result, "stderr", None)
                        or getattr(result, "message", None)
                        or "summary command failed"
                    )
                    return {"error": err}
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



def refuse_existing_report_export(action: str, output_path: str | None) -> dict[str, str] | None:
    """Refuse exports that would replace an existing file or directory."""
    if action not in {"export_html", "export_pdf", "export_pptx"} or output_path is None:
        return None
    target = Path(output_path).expanduser()
    if not target.exists():
        return None
    return {
        "error": f"refusing to overwrite existing path: {target}",
        "error_code": "output_exists",
    }





def _install_simulation_report(server: CompatSolveMCP) -> None:
    @server.tool(
        name="simulation_report",
        description=(
            "Generate or export a rich simulation report from "
            "the connected solver session. Actions:\n"
            "  • generate — create a named simulation report.\n"
            "  • export_html — export an existing report as HTML. An existing output_path is refused.\n"
            "  • export_pdf — export as PDF. An existing output_path is refused.\n"
            "  • export_pptx — export as PowerPoint. An existing output_path is refused.\n"
            "  • list — list previously generated reports.\n"
            "Returns the output path or report list."
        ),
    )
    @typed_guard
    async def simulation_report(
        action: str = "list",
        report_name: str = "default-report",
        output_path: Optional[str] = None,
    ) -> dict[str, Any]:
        action = (action or "list").strip().lower()
        valid = {"generate", "export_html", "export_pdf", "export_pptx", "list"}
        if action not in valid:
            return {"error": f"invalid action {action!r}", "valid_actions": sorted(valid)}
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
        result = require_connected_result(await server.backend.run_code(snippet))
        if getattr(result, "status", "") != "ok":
            return {"error": getattr(result, "stderr", None) or f"{action} failed"}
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


# Rebind after the class body so the method override is the one registration uses.
def _tool_simulation_report(self: CompatSolveMCP) -> None:
    _install_simulation_report(self)


CompatSolveMCP._tool_simulation_report = _tool_simulation_report  # type: ignore[method-assign]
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
