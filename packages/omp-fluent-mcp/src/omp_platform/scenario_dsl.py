"""Compact authoring DSL pilot compiled to canonical apply_cfd_transaction requests.

This is a scut-comsol-inspired flow interface: a few line-oriented statements
compile to the full MCP request (patch_code + expected_readback + metadata) and a
stable SHA-256 request hash. Validation is offline and deterministic; nothing here
touches Fluent, the filesystem, or an Approved Transaction.

Flow (one-based lines; blank lines and `#` comments ignored):
    @revision 0
    @step execute_solve
    @capability fluent-write
    @idempotency demo-001
    @write_scope solution
    @reason tighten solver controls
    set solution.methods.pressure_velocity_coupling = "SIMPLE"
    set solution.controls.iterations = 500
    expect solution.methods = "new"

`set` paths are relative to `session.settings`; values are JSON literals (finite
numbers, strings, booleans, null, arrays, objects). `expect` entries become
`expected_readback`. Invalid lines return `{line, stage, message, repair}`.
"""
from __future__ import annotations

import hashlib
import json
import keyword
import math
import re
from typing import Any

DSL_SCHEMA = "scenario-flow-dsl/1"
_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_ALLOWED_WRITE_SCOPES = frozenset({"settings", "setup", "solution", "mesh", "case"})


def _valid_settings_path(path: str) -> bool:
    if not _PATH_RE.fullmatch(path) or path.startswith("session."):
        return False
    for segment in path.split("."):
        if not segment.isidentifier() or keyword.iskeyword(segment) or segment.startswith("__"):
            return False
    return True
_DIRECTIVE_FIELDS = {
    "step": "step_id",
    "capability": "capability",
    "idempotency": "idempotency_key",
    "write_scope": "write_scope",
    "reason": "reason",
}


def _error(line: int, stage: str, message: str, hint: str) -> dict[str, Any]:
    return {
        "line": line,
        "stage": stage,
        "message": message,
        "repair": {"kind": "replace_line", "fields": [f"line {line}"], "hint": hint},
    }


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant {value!r} is not allowed")


def _reject_nonfinite(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite number is not allowed")
    if isinstance(value, list):
        return [_reject_nonfinite(item) for item in value]
    if isinstance(value, dict):
        return {key: _reject_nonfinite(item) for key, item in value.items()}
    return value


def _read_value(raw: str) -> Any:
    value = json.loads(raw, parse_constant=_reject_constant)
    return _reject_nonfinite(value)


def _py_literal(value: Any) -> str:
    if value is None:
        return "None"
    if value is True:
        return "True"
    if value is False:
        return "False"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_py_literal(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(
            f"{json.dumps(str(key), ensure_ascii=False)}: {_py_literal(item)}"
            for key, item in value.items()
        )
        return "{" + items + "}"
    raise TypeError(f"unsupported literal type {type(value).__name__}")


def _parse_directive_value(raw: str) -> str:
    if raw.startswith('"') or raw.startswith("["):
        parsed = _read_value(raw)
        if not isinstance(parsed, str) or not parsed.strip():
            raise ValueError("directive value must be a non-empty string")
        return parsed
    value = raw.strip()
    if not value:
        raise ValueError("directive value must be non-empty")
    return value


def compile_scenario_flow(
    text: str,
    *,
    run_dir: str,
    revision: int | None = None,
    idempotency_key: str | None = None,
    step_id: str | None = None,
    capability: str | None = None,
    write_scope: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Compile DSL text to a canonical ``apply_cfd_transaction`` request.

    Explicit keyword arguments override inline ``@directive`` values.
    """
    source_bytes = text.encode("utf-8")
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    draft_id = f"flow-{source_sha[:12]}"
    errors: list[dict[str, Any]] = []
    directives: dict[str, Any] = {}
    assignments: list[tuple[int, str, Any]] = []
    expected: dict[str, Any] = {}
    expected_lines: dict[str, int] = {}

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            body = line[1:].strip()
            parts = body.split(None, 1)
            if len(parts) != 2 or not parts[1].strip():
                errors.append(
                    _error(
                        line_number,
                        "directive",
                        f"malformed directive {line!r}",
                        "use '@revision N' or '@step|capability|idempotency|write_scope|reason VALUE'",
                    )
                )
                continue
            name, raw_value = parts[0], parts[1].strip()
            try:
                if name == "revision":
                    if "revision" in directives:
                        raise ValueError("duplicate directive @revision")
                    if not re.fullmatch(r"\d+", raw_value):
                        raise ValueError("revision must be a non-negative integer")
                    directives["revision"] = int(raw_value)
                elif name in _DIRECTIVE_FIELDS:
                    field = _DIRECTIVE_FIELDS[name]
                    if field in directives:
                        raise ValueError(f"duplicate directive @{name}")
                    directives[field] = _parse_directive_value(raw_value)
                else:
                    raise ValueError(
                        f"unknown directive @{name}; allowed: @revision, "
                        + ", ".join(f"@{key}" for key in _DIRECTIVE_FIELDS)
                    )
            except ValueError as exc:
                errors.append(
                    _error(
                        line_number,
                        "directive",
                        str(exc),
                        f"replace @{name} with a valid directive/value",
                    )
                )
            continue

        match = re.match(r"^(set|expect)\s+(.*)$", line)
        if not match:
            errors.append(
                _error(
                    line_number,
                    "syntax",
                    f"unknown statement {line!r}",
                    "use 'set <path> = <json>' or 'expect <path> = <json>'",
                )
            )
            continue
        verb, rest = match.group(1), match.group(2)
        if "=" not in rest:
            errors.append(
                _error(
                    line_number,
                    "syntax",
                    f"{verb} requires '<path> = <value>'",
                    "add ' = <json>' after the settings path",
                )
            )
            continue
        path, raw_value = (part.strip() for part in rest.split("=", 1))
        if not _valid_settings_path(path):
            errors.append(
                _error(
                    line_number,
                    "path",
                    f"invalid settings path {path!r}",
                    "use a relative dotted path such as solution.controls.iterations (no session. prefix)",
                )
            )
            continue
        if not raw_value:
            errors.append(
                _error(line_number, "value", f"missing value for {path!r}", "provide a JSON literal")
            )
            continue
        try:
            value = _read_value(raw_value)
        except (json.JSONDecodeError, ValueError) as exc:
            errors.append(
                _error(line_number, "value", f"invalid JSON literal for {path!r}: {exc}", "use a finite JSON literal")
            )
            continue
        if verb == "set":
            assignments.append((line_number, path, value))
        else:
            if path in expected:
                errors.append(
                    _error(
                        line_number,
                        "duplicate",
                        f"duplicate expect for {path!r} (first at line {expected_lines[path]})",
                        "remove one expect line for this path",
                    )
                )
                continue
            expected[path] = value
            expected_lines[path] = line_number

    if not assignments:
        errors.append(
            _error(1, "request", "flow has no set statements", "add at least one 'set <path> = <json>' line")
        )
    if not expected:
        errors.append(
            _error(1, "request", "flow has no expect statements", "add at least one 'expect <path> = <json>' line")
        )

    resolved: dict[str, Any] = {
        "revision": directives.get("revision"),
        "idempotency_key": directives.get("idempotency_key"),
        "step_id": directives.get("step_id"),
        "capability": directives.get("capability"),
        "write_scope": directives.get("write_scope"),
        "reason": directives.get("reason"),
    }
    overrides = {
        "revision": revision,
        "idempotency_key": idempotency_key,
        "step_id": step_id,
        "capability": capability,
        "write_scope": write_scope,
        "reason": reason,
    }
    for key, value in overrides.items():
        if value is not None:
            resolved[key] = value
    if resolved["revision"] is not None and (
        isinstance(resolved["revision"], bool)
        or not isinstance(resolved["revision"], int)
        or resolved["revision"] < 0
    ):
        errors.append(
            _error(1, "directive", "revision must be a non-negative integer", "pass a non-negative integer revision")
        )
    if resolved["write_scope"] is not None:
        normalized_scope = str(resolved["write_scope"]).strip().lower()
        if normalized_scope not in _ALLOWED_WRITE_SCOPES:
            errors.append(
                _error(
                    1,
                    "directive",
                    f"invalid write_scope {resolved['write_scope']!r}",
                    f"choose one of {sorted(_ALLOWED_WRITE_SCOPES)}",
                )
            )
        else:
            resolved["write_scope"] = normalized_scope
    if not str(run_dir or "").strip():
        errors.append(
            _error(1, "request", "run_dir must be a non-empty path", "pass a non-empty run_dir")
        )

    if errors:
        errors.sort(key=lambda item: (int(item["line"]), item["stage"]))
        return {
            "schema": DSL_SCHEMA,
            "status": "invalid",
            "draft_id": draft_id,
            "source_sha256": source_sha,
            "errors": errors,
            "request_hash": None,
            "request": None,
        }

    patch_lines = [
        f"session.settings.{path} = {_py_literal(value)}" for _line, path, value in assignments
    ]
    patch_code = "\n".join(patch_lines)
    expected_readback = {path: value for path, value in expected.items()}
    arguments: dict[str, Any] = {
        "run_dir": str(run_dir),
        "step_id": resolved["step_id"] or "execute_solve",
        "capability": resolved["capability"] or "fluent-write",
        "idempotency_key": resolved["idempotency_key"] or f"{draft_id}-{resolved['revision'] or 0}",
        "patch_code": patch_code,
        "expected_readback": expected_readback,
        "write_scope": resolved["write_scope"] or "solution",
    }
    if resolved["revision"] is not None:
        arguments["revision"] = resolved["revision"]
    if resolved["reason"]:
        arguments["reason"] = resolved["reason"]
    canonical = {"tool": "apply_cfd_transaction", "arguments": arguments}
    canonical_json = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    request_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    return {
        "schema": DSL_SCHEMA,
        "status": "ok",
        "draft_id": draft_id,
        "source_sha256": source_sha,
        "request_hash": request_hash,
        "request_json": canonical_json,
        "request": canonical,
        "compiled": {
            "patch_code": patch_code,
            "expected_readback": expected_readback,
            "line_map": [
                {"source_line": line, "patch_line": index + 1, "path": path}
                for index, (line, path, _value) in enumerate(assignments)
            ],
        },
    }


def patch_scenario_flow(text: str, operations: list[dict[str, Any]]) -> str:
    """Apply line-oriented repair operations to DSL text (one-based original line numbers)."""
    trailing_newline = text.endswith("\n")
    lines = text.splitlines()
    indexed: list[tuple[int, int, str, str]] = []
    appends: list[str] = []
    for order, operation in enumerate(operations):
        kind = operation.get("op")
        line_number = operation.get("line")
        replace_text = str(operation.get("text", ""))
        if kind == "append":
            appends.append(replace_text)
            continue
        if kind not in {"replace", "delete", "insert"}:
            raise ValueError(f"unsupported line patch operation {kind!r}")
        if not isinstance(line_number, int) or isinstance(line_number, bool):
            raise ValueError("line patch operations require an integer line number")
        if kind == "replace" and not 1 <= line_number <= len(lines):
            raise ValueError(f"replace line {line_number} is outside 1..{len(lines)}")
        if kind == "delete" and not 1 <= line_number <= len(lines):
            raise ValueError(f"delete line {line_number} is outside 1..{len(lines)}")
        if kind == "insert" and not 1 <= line_number <= len(lines) + 1:
            raise ValueError(f"insert line {line_number} is outside 1..{len(lines) + 1}")
        indexed.append((line_number, order, kind, replace_text))
    # Apply from bottom to top so earlier 1-based line numbers remain valid across a batch.
    for line_number, _order, kind, replace_text in sorted(indexed, key=lambda item: (-item[0], item[1])):
        if kind == "replace":
            lines[line_number - 1] = replace_text
        elif kind == "delete":
            del lines[line_number - 1]
        elif kind == "insert":
            lines.insert(line_number - 1, replace_text)
    lines.extend(appends)
    result = "\n".join(lines)
    return result + ("\n" if trailing_newline and result else "")
