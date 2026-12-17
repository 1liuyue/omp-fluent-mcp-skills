"""Validate the portable fluent-sim-flow package using only the standard library.

The Markdown contract is parsed by ``gate_table.py``; this module checks package
shape, reference closure, JSON examples, script dependencies and text hygiene.
It never launches Fluent, DPF or Workbench.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

from omp_platform.checks.markdown_helpers import parse_sections, parse_table, section, strip_cell  # noqa: E402
from omp_platform.checks.gate_table import (  # noqa: E402
    ADAPTER_CAPABILITIES,
    ADAPTER_KEYS,
    CHILD_STATUSES,
    CONCLUSION_LEVELS,
    DENOMINATOR_MODES,
    ENVIRONMENT_KEYS,
    EVENT_PHASES,
    EVENT_STATUSES,
    FLUX_ACCURACY,
    INVENTORY_KINDS,
    INSPECTION_METHODS,
    LOCATIONS,
    OPERATORS,
    OUTPUT_KINDS,
    PROCESS_ROLES,
    PROFILE_KEYS,
    PROBE_RESULTS,
    RESOURCE_DECISIONS,
    RESOURCE_ABORT_METRICS,
    RESOURCE_LAYERS,
    REFERENCE_KINDS,
    RUN_KEYS,
    STATUSES,
    SCHEMA_VERSION,
    Contract,
    ContractError,
    default_contract,
    normalize_id,
    required_gates,
)

PACKAGE = Path(__file__).resolve().parents[1]
SKILL = PACKAGE / "SKILL.md"
REFS = PACKAGE / "references"
SCRIPTS = PACKAGE / "scripts"

JSON_BLOCK = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)
FRONTMATTER_NAME = "fluent-sim-flow"
TEXT_SUFFIXES = {".md", ".json", ".jsonl", ".py", ".txt"}

# Enumerated vocabularies that references/templates.md must declare exactly as
# the shared schema constants define them.
ENUM_CONSTANTS = {
    "status": STATUSES,
    "conclusion_level": CONCLUSION_LEVELS,
    "adapter_capability": ADAPTER_CAPABILITIES,
    "output_kind": OUTPUT_KINDS,
    "reference_kind": REFERENCE_KINDS,
    "location": LOCATIONS,
    "operator": OPERATORS,
    "inspection_method": INSPECTION_METHODS,
    "event_phase": EVENT_PHASES,
    "event_status": EVENT_STATUSES,
    "child_status": CHILD_STATUSES,
    "resource_layer": RESOURCE_LAYERS,
    "process_role": PROCESS_ROLES,
    "probe_result": PROBE_RESULTS,
    "resource_decision": RESOURCE_DECISIONS,
    "resource_abort_metric": RESOURCE_ABORT_METRICS,
    "denominator_mode": DENOMINATOR_MODES,
    "flux_accuracy": FLUX_ACCURACY,
}

# Patterns are assembled where a literal token would match this file itself.
NON_PORTABLE = (
    (r"\b[A-Za-z]:[\\/]", "absolute Windows path"),
    (r"\\\\[A-Za-z0-9._-]+\\", "UNC path"),
    (r"(?<![A-Za-z0-9])/(?:home|Users|mnt|opt|usr)/", "absolute POSIX path"),
    (r"\." + "venv" + r"\b", "virtual environment path"),
    ("site" + "-packages", "installed package path"),
    (r"\bAWP" + r"_ROOT\w*", "product root variable"),
    ("Program" + r"\s+Files", "fixed program-directory path"),
    (r"\bv\d{3}\b", "fixed product release directory"),
    (r"\b(?:19|20)\d{2}\s*R\d\b", "fixed product release"),
    (r"\bSP\d+\b", "fixed service pack"),
    (r"\b\d+\.\d+\.\d+\b", "fixed package version"),
    (r"\b2[0-9]\.\d\b", "fixed product version"),
    ("repo" + "-instance", "dangling project adapter reference"),
    ("TO" + "DO", "unfinished marker"),
    ("FIX" + "ME", "unfinished marker"),
    (r"\b\d+\s+(?:unique\s+)?tools\b", "fixed tool count"),
    (r"\b\d+-tool\b", "fixed tool count"),
)


def text_files() -> list[Path]:
    files: list[Path] = []
    for path in PACKAGE.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix.lower() in TEXT_SUFFIXES:
            files.append(path)
    return sorted(files)


def _add(problems: list[dict[str, str]], code: str, location: str, message: str) -> None:
    problems.append({"code": code, "location": location, "message": message})


def rel(path: Path) -> str:
    return path.relative_to(PACKAGE).as_posix()


def load(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, prefix: str) -> list[str]:
    return section(text, prefix)


def _table(
    text: str,
    prefix: str,
    columns: tuple[str, ...],
    problems: list[dict[str, str]],
    location: str,
) -> list[dict[str, str]]:
    lines = _section(text, prefix)
    if not lines:
        _add(problems, 'section.missing', location, f"missing '## {prefix}' section")
        return []
    try:
        return parse_table(lines, columns, source=location)
    except ValueError as exc:
        message = str(exc)
        if "header lacks columns" in message:
            code = "table.header"
        elif "row has" in message:
            code = "table.row"
        else:
            code = "table.missing"
        _add(problems, code, location, message)
        return []


def _strip(value: str) -> str:
    return strip_cell(value)


def _frontmatter(text: str) -> dict[str, str] | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next((index for index in range(1, len(lines)) if lines[index].strip() == "---"), None)
    if end is None:
        return None
    data: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line.startswith((" ", "\t")) or ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip()
    return data


def _resolve_markdown(token: str, source: Path) -> Path | None:
    token = token.split("#", 1)[0].strip()
    if not token or token.startswith(("http://", "https://")):
        return None
    if token.startswith("references/"):
        candidates = [PACKAGE / token]
    elif "/" in token:
        candidates = [PACKAGE / token, source.parent / token]
    else:
        candidates = [source.parent / token, PACKAGE / token, REFS / token]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        resolved = candidate.resolve()
        try:
            resolved.relative_to(PACKAGE)
        except ValueError:
            continue
        return resolved
    return None


def _json_examples(text: str) -> list[tuple[int, Any]]:
    examples: list[tuple[int, Any]] = []
    for index, match in enumerate(JSON_BLOCK.finditer(text), start=1):
        try:
            examples.append((index, json.loads(match.group(1))))
        except json.JSONDecodeError:
            examples.append((index, None))
    return examples


def _enum(text: str, key: str) -> list[str] | None:
    match = re.search(rf"- `{re.escape(key)}` = `([^`]+)`", text)
    if not match:
        return None
    return [item for item in match.group(1).split("|") if item]


def _scan_scripts(problems: list[dict[str, str]]) -> list[str]:
    scripts = sorted(SCRIPTS.rglob("*.py"))
    local = {path.relative_to(SCRIPTS).parts[0].removesuffix(".py") for path in scripts}
    stdlib = set(sys.stdlib_module_names)
    for path in scripts:
        try:
            tree = ast.parse(load(path), filename=str(path))
        except SyntaxError as exc:
            _add(problems, 'script.syntax', rel(path), f'cannot parse: {exc}')
            continue
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    roots.add(node.module.split(".")[0])
        third_party = sorted(roots - stdlib - local - {"omp_platform"})
        if third_party:
            _add(problems, 'script.dependency', rel(path), f'non-stdlib imports: {third_party}')
    return [path.relative_to(SCRIPTS).as_posix() for path in scripts]


BUDGET_PATH = PACKAGE / "budget.json"
TOOL_SCRIPTS = frozenset({
    "viz.py",
    "figure_qc.py",
    "diagnose_transcript.py",
    "cfd_calc.py",
    "review_archive.py",
    "init_run.py",
})


def _check_growth_budget(problems: list[dict[str, str]]) -> dict[str, Any]:
    """Enforce the declared audit-growth cap; a bump is a reviewed decision."""
    try:
        payload = json.loads(BUDGET_PATH.read_text(encoding="utf-8"))
        limits = payload["limits"]
        max_refs = int(limits["max_reference_files"])
        max_lines = int(limits["max_script_lines_total"])
        max_core = int(limits["max_core_script_lines"]) if "max_core_script_lines" in limits else None
        max_tool = int(limits["max_tool_script_lines"]) if "max_tool_script_lines" in limits else None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _add(problems, 'budget.unreadable', rel(BUDGET_PATH), f'budget.json must be readable with both limits: {exc}')
        return {}
    ref_count = len(list(REFS.glob("*.md")))
    core_script_lines = 0
    tool_script_lines = 0
    for path in SCRIPTS.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        rel_script = path.relative_to(SCRIPTS).as_posix()
        if rel_script in TOOL_SCRIPTS:
            tool_script_lines += line_count
        else:
            core_script_lines += line_count
    script_lines = core_script_lines + tool_script_lines
    if ref_count > max_refs:
        _add(problems, 'budget.references', rel(BUDGET_PATH), f'{ref_count} references exceed cap {max_refs}; delete prose or review a bump')
    if script_lines > max_lines:
        _add(problems, 'budget.script-lines', rel(BUDGET_PATH), f'{script_lines} script lines exceed cap {max_lines}; a new check must delete equal prose or be a test')
    if max_core is not None and core_script_lines > max_core:
        _add(problems, 'budget.core-script-lines', rel(BUDGET_PATH), f'{core_script_lines} core script lines exceed cap {max_core}; delete prose or review a bump')
    if max_tool is not None and tool_script_lines > max_tool:
        _add(problems, 'budget.tool-script-lines', rel(BUDGET_PATH), f'{tool_script_lines} tool script lines exceed cap {max_tool}; delete prose or review a bump')
    caps: dict[str, int] = {"references": max_refs, "script_lines": max_lines}
    if max_core is not None:
        caps["core_script_lines"] = max_core
    if max_tool is not None:
        caps["tool_script_lines"] = max_tool
    return {
        "reference_files": ref_count,
        "script_lines": script_lines,
        "core_script_lines": core_script_lines,
        "tool_script_lines": tool_script_lines,
        "caps": caps,
    }




def _check_skill_and_references(skill: str, contract: Contract | None, problems: list[dict[str, str]]) -> int:
    front = _frontmatter(skill)
    if front is None:
        _add(problems, 'skill.frontmatter', 'SKILL.md', 'missing frontmatter')
    else:
        if front.get("name") != FRONTMATTER_NAME:
            _add(problems, 'skill.name', 'SKILL.md', f'frontmatter name must be {FRONTMATTER_NAME!r}')
        description = front.get("description", "")
        if not description or description in {">", "|"}:
            _add(problems, 'skill.description', 'SKILL.md', 'model-invoked skill needs a non-empty description')
        if "disable-model-invocation" in front:
            _add(problems, 'skill.invocation', 'SKILL.md', 'this skill must stay model-invoked')
    if len(skill.splitlines()) > 100:
        _add(problems, 'skill.length', 'SKILL.md', f'{len(skill.splitlines())} lines exceeds the 100-line budget')

    reference_rows = _table(
        skill,
        "Reference loading",
        ("file", "read when", "owns"),
        problems,
        "SKILL.md",
    )
    listed = {_strip(row["file"]) for row in reference_rows}
    present = {f"references/{path.name}" for path in REFS.glob("*.md")}
    if listed != present:
        _add(problems, 'reference.parity', 'SKILL.md', f'unlinked={sorted(present - listed)}, missing={sorted(listed - present)}')
    for row in reference_rows:
        if not row.get("read when", "").strip() or not row.get("owns", "").strip():
            _add(problems, 'reference.row', 'SKILL.md', f"reference {_strip(row['file'])!r} needs 'Read when' and 'Owns'")

    if contract is not None:
        gate_rows = _table(
            skill, "Gate applicability", ("gate", "applies when"), problems, "SKILL.md"
        )
        skill_gates: set[str] = set()
        for row in gate_rows:
            for part in row["gate"].split(","):
                skill_gates.add(normalize_id(part))
        if skill_gates != set(contract.gates):
            _add(problems, 'gate.parity', 'SKILL.md', f'skill-only={sorted(skill_gates - set(contract.gates))}, reference-only={sorted(set(contract.gates) - skill_gates)}')
    return len(present)


def _check_template_enums(contract: Contract | None, problems: list[dict[str, str]]) -> None:
    templates = load(REFS / "templates.md")
    mode_enum = _enum(templates, "mode")
    verdict_enum = _enum(templates, "verdict")
    schema_enum = _enum(templates, "schema_version")
    inventory_enum = _enum(templates, "inventory_kind")
    if (
        mode_enum is None
        or verdict_enum is None
        or schema_enum is None
        or inventory_enum is None
    ):
        _add(problems, 'template.enums', 'references/templates.md', 'missing mode, verdict, schema_version or inventory_kind enumeration')
    else:
        if schema_enum != [str(SCHEMA_VERSION)]:
            _add(problems, 'schema.version', 'references/templates.md', f'schema_version enum {schema_enum} != {SCHEMA_VERSION}')
        if set(inventory_enum) != set(INVENTORY_KINDS):
            _add(problems, 'inventory.parity', 'references/templates.md', f'template inventory_kind {sorted(inventory_enum)} != contract {sorted(INVENTORY_KINDS)}')
        if contract is not None:
            if set(mode_enum) != set(contract.mode_floors):
                _add(problems, 'mode.parity', 'references/templates.md', f'template modes {sorted(mode_enum)} != contract modes {sorted(contract.mode_floors)}')
            if set(verdict_enum) != set(contract.verdicts):
                _add(problems, 'verdict.parity', 'references/templates.md', f'template verdicts {sorted(verdict_enum)} != contract verdicts {sorted(contract.verdicts)}')

    for key, constant in ENUM_CONSTANTS.items():
        declared = _enum(templates, key)
        if declared is None:
            _add(problems, 'template.enums', 'references/templates.md', f'missing `{key}` enumeration')
        elif set(declared) != set(constant):
            _add(problems, 'enum.parity', 'references/templates.md', f'{key} {sorted(declared)} != schema {sorted(constant)}')


def _check_json_examples(contract: Contract | None, problems: list[dict[str, str]]) -> None:
    examples_by_file: dict[Path, list[tuple[int, Any]]] = {}
    for path in sorted(REFS.glob("*.md")):
        examples = _json_examples(load(path))
        examples_by_file[path] = examples
        for index, value in examples:
            if value is None:
                _add(problems, 'json.example', rel(path), f'json block {index} does not parse')

    run_examples = [
        value
        for examples in examples_by_file.values()
        for _, value in examples
        if isinstance(value, dict) and "schema_version" in value and "premises" in value
    ]
    if not run_examples:
        _add(problems, 'template.run', 'references/templates.md', 'no run.json example with schema_version and premises')
    elif contract is not None:
        example = run_examples[0]
        premises = example.get("premises")
        declared = example.get("gates_declared")
        mode = example.get("mode")
        if isinstance(premises, dict) and set(premises) != set(contract.premises):
            _add(problems, 'premise.parity', 'references/templates.md', f'run example premises {sorted(premises)} != contract premises {sorted(contract.premises)}')
        if (
            isinstance(premises, dict)
            and isinstance(declared, list)
            and isinstance(mode, str)
            and mode in contract.mode_floors
        ):
            try:
                required = required_gates(mode, premises, contract)
            except ContractError as exc:
                _add(problems, 'premise.parity', 'references/templates.md', str(exc))
            else:
                missing = sorted(required - set(declared))
                if missing:
                    _add(problems, 'template.gates', 'references/templates.md', f'run example gates_declared misses {missing}')
        for name in declared if isinstance(declared, list) else []:
            if name not in contract.gates:
                _add(problems, 'template.gates', 'references/templates.md', f'run example declares unknown gate {name!r}')
        adapters = example.get("adapters")
        if not isinstance(adapters, list) or not adapters:
            _add(problems, 'template.adapters', 'references/templates.md', 'run example adapters must be a non-empty list')
        else:
            for index, adapter in enumerate(adapters):
                location = f"references/templates.md adapters[{index}]"
                if not isinstance(adapter, dict):
                    _add(problems, 'template.adapters', location, 'adapter example must be an object')
                    continue
                if adapter.get("inventory_kind") not in INVENTORY_KINDS:
                    _add(problems, 'template.adapters', location, f'inventory_kind must be one of {sorted(INVENTORY_KINDS)}')
                stamp = adapter.get("inventory_utc")
                if not isinstance(stamp, str) or not stamp.strip():
                    _add(problems, 'template.adapters', location, 'inventory_utc must be a non-empty string')
                names = adapter.get("inventory_names")
                if (
                    not isinstance(names, list)
                    or not names
                    or not all(isinstance(name, str) and name.strip() for name in names)
                ):
                    _add(problems, 'template.adapters', location, 'inventory_names must be a non-empty list of strings')
                digest = adapter.get("inventory_sha256")
                if digest is not None and (
                    not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
                ):
                    _add(problems, 'template.adapters', location, 'inventory_sha256 must be 64 hex characters or null')
        if set(example) != set(RUN_KEYS):
            _add(problems, 'template.run-keys', 'references/templates.md', f'run example keys {sorted(example)} != schema keys {sorted(RUN_KEYS)}')
        environment = example.get("environment")
        if not isinstance(environment, dict) or set(environment) != set(ENVIRONMENT_KEYS):
            _add(problems, 'template.run-keys', 'references/templates.md', f'environment example keys must be {sorted(ENVIRONMENT_KEYS)}')
        elif set(environment.get("profile") or {}) != set(PROFILE_KEYS):
            _add(problems, 'template.run-keys', 'references/templates.md', f'profile example keys must be {sorted(PROFILE_KEYS)}')
        for index, adapter in enumerate(adapters):
            if not isinstance(adapter, dict):
                continue
            missing = sorted(set(ADAPTER_KEYS) - set(adapter))
            if missing:
                _add(problems, 'template.adapters', f'references/templates.md adapters[{index}]', f'adapter example misses schema keys {missing}')

    gate_examples = [
        value
        for examples in examples_by_file.values()
        for _, value in examples
        if isinstance(value, dict) and isinstance(value.get("gates"), list)
    ]
    if contract is not None:
        for example in gate_examples:
            for entry in example.get("gates", []):
                if not isinstance(entry, dict):
                    continue
                if entry.get("name") not in contract.gates:
                    _add(problems, 'template.gate-name', 'references/templates.md', f"unknown gate name {entry.get('name')!r}")
                if entry.get("verdict") not in contract.verdicts:
                    _add(problems, 'template.gate-verdict', 'references/templates.md', f"unknown verdict {entry.get('verdict')!r}")


def _check_markdown_links(problems: list[dict[str, str]]) -> None:
    for path in [SKILL] + sorted(REFS.glob("*.md")):
        text = load(path)
        if text.count("```") % 2:
            _add(problems, 'markdown.fence', rel(path), 'unbalanced code fence')
        headings = [line.lower() for line in text.splitlines() if line.startswith("## ")]
        duplicates = sorted({heading for heading in headings if headings.count(heading) > 1})
        if duplicates:
            _add(problems, 'markdown.heading', rel(path), f'duplicate headings {duplicates}')
        tokens = set(re.findall(r"`([^`\n]+\.md)`", text))
        tokens.update(
            match.group(1).split("#", 1)[0]
            for match in re.finditer(r"\[[^\]]*\]\(([^)\s]+\.md(?:#[^)]*)?)\)", text)
        )
        for token in sorted(tokens):
            if token.startswith(("http://", "https://")):
                continue
            if _resolve_markdown(token, path) is None:
                _add(problems, 'reference.dangling', rel(path), f'cannot resolve markdown reference {token!r}')


def _check_license_contract(problems: list[dict[str, str]]) -> None:
    license_md = load(REFS / "license-recovery.md")
    contract_path = REFS / "license-recovery-contract.json"
    try:
        license_contract = json.loads(load(contract_path))
    except (OSError, json.JSONDecodeError) as exc:
        _add(problems, 'license.contract', rel(contract_path), f'cannot parse: {exc}')
    else:
        returns = license_contract.get("returns")
        status_match = re.search(r'"status":\s*"([^"]+)"', license_md)
        if not isinstance(returns, dict) or status_match is None:
            _add(problems, 'license.contract', rel(contract_path), 'returns or documented status line is missing')
        else:
            documented = {item for item in status_match.group(1).split("|") if item}
            if set(returns) != documented:
                _add(problems, 'license.status', rel(contract_path), f'contract returns {sorted(returns)} != documented {sorted(documented)}')
            for status, item in returns.items():
                if not isinstance(item, dict):
                    _add(problems, 'license.return', rel(contract_path), f'return {status!r} must be an object')
                    continue
                functional = item.get("functional_recovery")
                if functional is not None and not isinstance(functional, bool):
                    _add(problems, 'license.return', rel(contract_path), f'return {status!r} functional_recovery must be bool or null')
                if not isinstance(item.get("parent_transition"), str) or not item["parent_transition"]:
                    _add(problems, 'license.return', rel(contract_path), f'return {status!r} needs parent_transition')
            adapter = license_contract.get("adapter")
            if not isinstance(adapter, str) or adapter not in license_md:
                _add(problems, 'license.adapter', rel(contract_path), 'adapter token is not documented in license-recovery.md')
            for section in ("probe_invariants", "resume_invariants"):
                invariants = license_contract.get(section)
                if not isinstance(invariants, dict) or not invariants:
                    _add(problems, 'license.invariants', rel(contract_path), f'{section} must be a non-empty object')
                elif not all(isinstance(value, bool) for value in invariants.values()):
                    _add(problems, 'license.invariants', rel(contract_path), f'{section} values must be booleans')


def _check_text_hygiene(problems: list[dict[str, str]]) -> None:
    for path in text_files():
        data = path.read_bytes()
        location = rel(path)
        if data.startswith(b"\xef\xbb\xbf") or b"\xef\xbb\xbf" in data:
            _add(problems, 'text.bom', location, 'file contains a BOM')
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            _add(problems, 'text.encoding', location, f'not valid UTF-8: {exc}')
            continue
        for pattern, label in NON_PORTABLE:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                _add(problems, 'text.non-portable', location, f'{label}: {match.group(0)!r}')



def validate() -> dict[str, Any]:
    problems: list[dict[str, str]] = []
    try:
        contract = default_contract()
    except ContractError as exc:
        contract = None
        _add(problems, 'contract.invalid', rel(REFS), str(exc))
    skill = load(SKILL)
    ref_count = _check_skill_and_references(skill, contract, problems)
    _check_template_enums(contract, problems)
    _check_json_examples(contract, problems)
    _check_markdown_links(problems)
    _check_license_contract(problems)
    _check_text_hygiene(problems)
    script_names = _scan_scripts(problems)
    budget = _check_growth_budget(problems)
    return {
        "status": "PASS" if not problems else "FAIL",
        "problems": problems,
        "summary": {
            "skill_lines": len(skill.splitlines()),
            "references": ref_count,
            "gates": len(contract.gates) if contract is not None else 0,
            "modes": len(contract.mode_floors) if contract is not None else 0,
            "verdicts": len(contract.verdicts) if contract is not None else 0,
            "schema_version": SCHEMA_VERSION,
            "scripts": script_names,
            "budget": budget,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="lint.py", description="Validate the portable fluent-sim-flow package."
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="write the JSON report here; refused inside the skill package and "
        "refused over an existing file unless --force-report",
    )
    parser.add_argument(
        "--force-report",
        action="store_true",
        help="allow --report to overwrite an existing file",
    )
    args = parser.parse_args()

    if args.report is None and args.force_report:
        print("lint.py: --force-report requires --report", file=sys.stderr)
        return 1
    if args.report is not None:
        resolved = args.report.resolve()
        try:
            resolved.relative_to(PACKAGE)
        except ValueError:
            pass
        else:
            print(
                "lint.py: --report must be outside the skill package to keep it portable",
                file=sys.stderr,
            )
            return 1
        if resolved.exists() and not args.force_report:
            print(
                "lint.py: --report target exists; pass --force-report to overwrite",
                file=sys.stderr,
            )
            return 1

    result = validate()
    if args.report is not None:
        try:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(
                json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"lint.py: cannot write report: {exc}", file=sys.stderr)
            return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
