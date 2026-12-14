"""API-tree search tool backed by ``ansys.fluent.core.search``."""
from __future__ import annotations

import re
import threading
from typing import Any

from .error_receipt import error_envelope, recovery_directive

_HIT_RE = re.compile(
    r"^<(?P<session>[^>]+)>(?P<path>.*?)\s+\((?P<kind>[A-Za-z]+)\)"
    r"(?:\s+\(similarity:\s*(?P<score>[0-9.]+)%\))?$"
)
_LOCK = threading.Lock()


def _run_search(
    pattern: str,
    *,
    language: str,
    match_whole_word: bool,
    match_case: bool,
    api_path: str | None,
) -> list[str]:
    from ansys.fluent.core import config, search

    with _LOCK:
        previous = config.print_search_results
        config.print_search_results = False
        try:
            hits = search(
                pattern,
                language=language,
                match_whole_word=match_whole_word,
                match_case=match_case,
                api_path=api_path,
            )
        finally:
            config.print_search_results = previous
    if hits is None:
        return []
    return [hit if isinstance(hit, str) else str(hit) for hit in hits]


def _parse_hit(raw: str) -> dict[str, Any]:
    match = _HIT_RE.match(raw)
    if match is None:
        return {
            "path": raw,
            "api_path": raw,
            "kind": "unknown",
            "similarity": None,
        }
    score = match.group("score")
    return {
        "path": match.group("path").strip().lstrip("."),
        "api_path": raw,
        "kind": match.group("kind").lower(),
        "similarity": float(score) if score is not None else None,
    }


async def search_api_tool(
    backend: Any,
    *,
    query: str,
    mode: str = "auto",
    language: str = "eng",
    api_path: str | None = None,
    top_k: int = 20,
    match_case: bool = True,
) -> dict[str, Any]:
    """Search the Fluent API tree by semantic, wildcard or whole-word match."""
    del backend
    text = str(query or "").strip()
    if not text:
        return error_envelope(
            error_code="invalid_arguments",
            message="query must be a non-empty string",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
        )
    normalized_mode = str(mode or "auto").strip().lower()
    if normalized_mode not in {"auto", "semantic", "wildcard", "whole_word"}:
        return error_envelope(
            error_code="invalid_arguments",
            message="mode must be one of auto, semantic, wildcard, whole_word",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
        )
    limit = max(1, min(int(top_k), 100))
    mode_used = normalized_mode
    degraded_reason: str | None = None

    try:
        if normalized_mode == "auto":
            try:
                hits = _run_search(
                    text,
                    language=language,
                    match_whole_word=False,
                    match_case=match_case,
                    api_path=api_path,
                )
                mode_used = "semantic"
            except ImportError:
                hits = _run_search(
                    f"*{text}*",
                    language=language,
                    match_whole_word=False,
                    match_case=match_case,
                    api_path=api_path,
                )
                mode_used = "wildcard"
                degraded_reason = "semantic_search_unavailable: nltk missing"
        elif normalized_mode == "semantic":
            hits = _run_search(
                text,
                language=language,
                match_whole_word=False,
                match_case=match_case,
                api_path=api_path,
            )
        elif normalized_mode == "wildcard":
            pattern = text if any(char in text for char in "*?") else f"*{text}*"
            hits = _run_search(
                pattern,
                language=language,
                match_whole_word=False,
                match_case=match_case,
                api_path=api_path,
            )
        else:
            hits = _run_search(
                text,
                language=language,
                match_whole_word=True,
                match_case=match_case,
                api_path=api_path,
            )
    except ImportError as exc:
        return error_envelope(
            error_code="semantic_search_unavailable",
            message=str(exc),
            error_class="unavailable",
            recovery=recovery_directive(
                "fix_arguments",
                hint="pip install 'ansys-fluent-core[search]'",
            ),
            install_hint="pip install 'ansys-fluent-core[search]'",
        )
    except Exception as exc:  # noqa: BLE001 - structured tool error
        return error_envelope(
            error_code="search_failed",
            message=f"{type(exc).__name__}: {exc}",
            error_class="internal",
            recovery=recovery_directive("retry", retryable=True),
        )

    parsed = [_parse_hit(hit) for hit in hits]
    returned = parsed[:limit]
    return {
        "status": "ok",
        "query": text,
        "mode": normalized_mode,
        "mode_used": mode_used,
        "degraded_reason": degraded_reason,
        "total": len(parsed),
        "returned": len(returned),
        "truncated": len(parsed) > limit,
        "hits": returned,
        "source": "ansys.fluent.core.search",
    }


__all__ = ["search_api_tool"]
