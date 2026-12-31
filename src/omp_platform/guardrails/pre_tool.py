"""Offline, lexical preflight. Never execute a command or dereference event paths."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import posixpath
import re
import shlex
from typing import Any
from urllib.parse import unquote


@dataclass(frozen=True)
class HookDecision:
    allowed: bool
    exit_code: int
    rule_id: str | None
    message: str
    remediation: str


_ALLOW = HookDecision(True, 0, None, "Allowed", "")
_LEDGER = HookDecision(False, 2, "G_PROTECTED_LEDGER_OR_INPUTS",
                       "Immutable input, ledger or unsafe write target.",
                       "Use omp-fluent register-input or omp-fluent recover-tx for reconciliation.")
_BYPASS = HookDecision(False, 2, "G_NO_SOLVER_BYPASS_SCRIPT",
                       "Direct solver access bypasses the controlled job.",
                       "Use omp-fluent solve run or MCP solve_control.")
_FAKE = HookDecision(False, 2, "G_NO_FABRICATED_SOLVER_ARTIFACTS",
                     "Solver evidence cannot be authored directly.",
                     "Use omp-fluent mesh-check, omp-fluent solve run or MCP report_build.")
_DESTROY = HookDecision(False, 2, "G_NO_DESTRUCTIVE_COMMANDS", "Destructive operation.",
                        "Inspect git status and MCP run_status. Use cleanup_run for owned artifacts.")
_RESOURCE = HookDecision(False, 2, "G_RESOURCE_SAFETY_BEFORE_LAUNCH",
                         "Insufficient available memory or orphan solver processes.",
                         "Free RAM and reconcile orphan PIDs. Use omp-fluent stop-task for owned jobs.")
_EXTERNAL = HookDecision(False, 2, "G_NO_UNVERIFIED_EXTERNAL_SUBSTITUTE",
                         "Reserved transaction identity or hand-written Run projection.",
                         "Use omp-fluent ingest-run with the actual external producer.")

_FILES = {"write", "edit", "write_file", "edit_file", "create_file", "multi_edit", "multiedit",
          "apply_patch", "delete_file", "replace", "save_file", "update_file"}
_SHELL = {"bash", "shell", "eval", "run_command", "exec_command", "shell_command",
          "powershell", "execute", "execute_command", "python", "run_code"}
_PROTECTED = re.compile(r"(?:^|/)(?:inputs(?:/|$)|input/spec-snapshot\.json$|\.evidence/(?:state\.db.*|solutions(?:/|$)))")
_ARTIFACT = re.compile(r"/(?:solve/final/(?:final\.(?:cas|dat)[^/]*|reload-receipt\.json)|"
                       r"native-quality\.trn|mesh/quality\.json|result/report\.md)$")
_PROJECTION = re.compile(r"/runs/[^/]+/(?:run|manifest)\.json$")
_DIRECT = re.compile(r"\b(?:from|import)\s+ansys\s*\.\s*fluent\s*\.\s*core\b|"
                     r"\blaunch_fluent\b|\b(?:fluent242adapter|_native)\s*\(|"
                     r"\bclass\s+\w+\s*\([^)]*\b(?:fluent242adapter|_native)\b")
_MUTATION = re.compile(
    r">|(?:^|[\s;&|])(?:rm|rmdir|rd|del|erase|unlink|mv|move|cp|copy|tee|touch|truncate|"
    r"remove-item|set-content|add-content|clear-content|out-file|new-item|copy-item|move-item|"
    r"rename-item|sc|ac|ri|ni|sed\s+-i\S*|dd|chmod|chown|install)\s|"
    r"\.(?:write\w*|unlink|rename|replace|remove|rmtree|copy\w*|move|touch|to_json|to_csv)\s*\(|"
    r"\bopen\s*\([^)]*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]|\b(?:update|insert into|alter table)\b")
_LAUNCH = re.compile(r"\bomp-fluent(?:\.exe)?['\"]?\s+(?:solve\s+run|mesh-check|reopen-check)\b")
_TOKEN = re.compile(r"""['"]([^'"\r\n]+)['"]|([^\s'";&|<>()=,]+)""")


def _normal(value: str) -> str:
    return unquote(value).replace("\\", "/").lower()


def _path(raw, cwd):
    # posixpath handles both syntaxes after slash normalization, even on a different host.
    path = posixpath.normpath(raw if re.match("^[a-z]:/", raw) else posixpath.join(cwd, raw))
    return "/".join(part if part in (".", "..") else part.rstrip(" .") for part in path.split("/"))


def _target(raw: str, cwd: str, *, file_call: bool) -> HookDecision | None:
    path = _path(raw, cwd)
    if "\0" in raw or file_call and (path == ".." or path.startswith("../")):
        return _LEDGER
    if _PROTECTED.search(path):
        return _LEDGER
    if "projects" in path.split("/"):
        if _PROJECTION.search(path):
            return _EXTERNAL
        if _ARTIFACT.search(path):
            return _FAKE
    return None


def _destructive(command: str) -> bool:
    command = command.replace("'", " ").replace('"', " ")
    if re.search(r"\bgit\b[^;&|\n]*\b(?:push\b[^;&|\n]*\s(?:--force|-f)\b|reset\b[^;&|\n]*--hard\b)", command):
        return True
    if "state.db" in command and re.search(r"\b(?:drop\s+table|delete\s+from)\b", command):
        return True
    for part in re.split(r"[;&|\n]", command):
        if (re.search(r"(?:^|\s)(?:rm|rd|rmdir|remove-item|ri|del)\s", part)
                and re.search(r"\s(?:-[a-z]*r[a-z]*|/s)\b", part)
                and re.search(r"""(?:^|[/\s'"])(?:projects|output)(?:$|[/\s'"])""", part)):
            return True
    return False


def _write_targets(command):
    # A read redirected into a scratch file does not mutate its source.
    if re.match(r"^(?:cat|type|get-content|echo|printf)\s", command) and not re.search(r"[|;&$]", command):
        for target in re.finditer(r""">+\s*("[^"]+"|'[^']+'|[^\s>]+)""", command):
            yield target[1].strip("'\"")
        return
    tokens = [token[1] or token[2] for token in _TOKEN.finditer(command)]
    if tokens and tokens[0] in {"cp", "copy", "copy-item"} and not re.search(r"[|;&>]", command):
        tokens = [token for token in tokens if not token.startswith("-")][-1:]
    yield from tokens


def _script(text, cwd, *, inline):
    for part in re.split(r"&&|\|\||[;\n]", text):
        part = part.strip()
        change = re.fullmatch(r"(?:cd|set-location|pushd)\s+(?:/d\s+)?(.+)", part)
        if change:
            cwd = _path(change[1].strip("'\""), cwd)
            continue
        targets = list(_write_targets(part)) if _MUTATION.search(part) else []
        for target in targets:
            blocked = _target(target, cwd, file_call=False)
            if blocked:
                return blocked
        if not _DIRECT.search(part):
            continue
        if inline and re.match(r"^(?:rg|grep|git grep|select-string)\s", part) and not re.search(r"[|$]", part):
            continue
        if (inline and re.match(r"^(?:echo|printf|set-content|add-content)\s", part)
                and not re.search(r"[|$]", part)
                and any(re.search(r"(?:^|/)(src|tests|scripts|demo)/", _path(t, cwd))
                        and "projects" not in _path(t, cwd).split("/") for t in targets)):
            continue
        return _BYPASS
    return None


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


_PATCH_HEADER = re.compile(
    r"^(?:\*\*\* (?:(?:add|update|delete) file|move to):|"
    r"@@:(open|create|new|write|delete|remove|move|rename))[ \t]+(.+)$",
    re.IGNORECASE | re.MULTILINE,
)


def _patch_paths(args):
    # Preserve line starts across argument fields and backslashes in Windows paths.
    for field in _strings(args):
        for directive, raw in _PATCH_HEADER.findall(field):
            paths = [raw]
            if directive.lower() in {"move", "rename"}:
                try:
                    paths = raw.split("->") if "->" in raw else shlex.split(raw, posix=False)
                except ValueError:
                    yield ""  # Malformed quoting is an unsafe target.
                    continue
            for path in paths:
                yield path.strip().strip("'\"")


def evaluate_pre_tool_use(event: dict[str, Any], *, workspace_root: Path | None = None,
                          system_state: dict[str, Any] | None = None,
                          min_free_ram_gb: float = 1.0) -> HookDecision:
    if not isinstance(event, dict):
        raise ValueError("invalid_event")
    name = event.get("tool_name") or event.get("tool") or event.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("invalid_tool")
    name = name.lower().split(".")[-1]
    args = next((event[k] for k in ("tool_input", "arguments", "input") if k in event), None)
    if isinstance(args, str) and args.lstrip().startswith("{"):
        args = json.loads(args)
    if not isinstance(args, (dict, list, str)):
        raise ValueError("invalid_arguments")
    data = args if isinstance(args, dict) else {}
    root = posixpath.normpath(_normal(str(workspace_root or ".")))
    cwd = _path(_normal(str(data.get("cwd") or data.get("workdir") or event.get("cwd") or ".")), root)
    text = _normal(" ".join(_strings(args)))
    file_call = (name in _FILES or bool(re.search(r"(?:write|edit|delete|patch)", name))
                 or name not in _SHELL and bool({"content", "replacement", "new_string"} & data.keys()))
    if file_call:
        paths = [data[k] for k in ("path", "file_path", "filename", "filePath", "target", "target_file") if k in data]
        paths.extend(_patch_paths(args))
        if not paths or any(not isinstance(p, str) or not p.strip() for p in paths):
            return _LEDGER
        for raw in paths:
            path = _normal(raw)
            blocked = _target(path, cwd, file_call=True)
            if blocked:
                return blocked
            full = _path(path, cwd)
            if workspace_root and root != "." and not full.startswith(root.rstrip("/") + "/"):
                return _LEDGER
            if "projects" in full.removeprefix(root.rstrip("/") + "/").split("/"):
                if blocked := _script(text, posixpath.dirname(full), inline=False):
                    return blocked
        return _ALLOW

    if name not in _SHELL and not any(k in data for k in ("command", "cmd", "code")):
        return _ALLOW
    commands = [data[k] for k in ("command", "cmd", "code", "script", "content") if k in data]
    if commands:
        text = _normal("\n".join(" ".join(_strings(c)) for c in commands))
    if not text.strip() or (isinstance(args, dict) and not commands):
        raise ValueError("missing_command")
    if _destructive(text):
        return _DESTROY
    if re.search(r"\bingest-run\b.*?--producer(?:\s+|\s*=\s*)['\"]?cfd_transaction\b", text, re.S):
        return _EXTERNAL
    if blocked := _script(text, cwd, inline=True):
        return blocked
    if _LAUNCH.search(text):
        state = system_state or {}
        ram = state.get("available_ram_gb", min_free_ram_gb)
        if (state.get("orphan_solver_pids") or type(ram) not in (float, int)
                or (isinstance(ram, float) and not math.isfinite(ram)) or ram < min_free_ram_gb):
            return _RESOURCE
    return _ALLOW
