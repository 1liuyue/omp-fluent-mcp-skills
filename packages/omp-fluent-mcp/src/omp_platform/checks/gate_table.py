"""Machine-readable gate contract shared by the package checkers.

The Markdown files stay the human source. ``references/gates.md`` owns gate
identity, premises, groups, verdicts and dependency order; ``references/modes.md``
owns mode floors and mode preconditions. Run-record schema vocabularies
(``RUN_KEYS`` and the enum sets below) live here so ``references/templates.md``,
``lint.py`` and ``validate_run.py`` share one definition.

Parsing failures raise :class:`ContractError` with the file and section that
must be fixed; nothing here guesses a missing gate, premise or mode.
"""
from __future__ import annotations

import re
import sys
from collections import namedtuple
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

from markdown_helpers import parse_sections, parse_table  # noqa: E402

SCHEMA_VERSION = 4
# Bump when a rule change can invalidate old runs (4: versioned workflow steps and delegated authority).
CONTRACT_REVISION = 4

# Adapter inventory kinds: live tools/list, probed client capabilities, or offline reader exposure.
INVENTORY_KINDS = frozenset(
    {"mcp-tools-list", "client-capabilities", "offline-reader"}
)

# Run-record vocabularies, enumerated in references/templates.md and enforced by validate_run.py.
STATUSES = frozenset({"framed", "baselined", "executing", "verified", "delivered", "blocked"})
CONCLUSION_LEVELS = frozenset({"verified", "documented", "unverified"})

# Risk tiers preset premises (wall_bounded -> near_wall_dependence, reference_comparison -> numerical_claim).
RISK_TIERS = frozenset({"fast", "engineering", "delivery"})
TIER_PREMISE_PRESETS: dict[str, dict[str, bool]] = {
    "fast": {"discretization_claim": False},
    "engineering": {"near_wall_dependence": True, "numerical_claim": True},
    "delivery": {"discretization_claim": True, "figures": True, "near_wall_dependence": True, "numerical_claim": True},
}

EVENT_PHASES = frozenset({"frame", "baseline", "execute", "verify", "decide", "recovery", "cleanup"})
TOOL_PHASES = frozenset({"frame", "mesh", "solve", "post", "audit"})
EVIDENCE_LEVELS = frozenset({"L0", "L1", "L2", "L3", "L4a", "L4b", "Delivery"})
STEP_APPROVALS = frozenset({"none", "write-grant", "physical-or-delegated-signoff"})
MUTATING_CAPABILITIES = frozenset({"artifact-write", "mesh-write", "fluent-write"})
RECOVERY_ROUTES = frozenset({"retry-readonly", "rollback-checkpoint", "return-L0", "request-human", "stop"})
OWNER_ROLES = frozenset({"ai-orchestrator", "cfd-runner", "human-operator"})
EVENT_STATUSES = frozenset({"success", "failed", "partial", "unknown", "blocked"})
CHILD_STATUSES = frozenset({"PASS", "FAIL", "UNKNOWN", "BLOCKED"})
ADAPTER_CAPABILITIES = frozenset({
    "live-solver",
    "offline-reader",
    "compare",
    "control-plane",
    "renderer",
    "compatibility",
    "post",
    "other",
})
OUTPUT_KINDS = frozenset({"data", "table", "report", "checkpoint", "log", "other"})
REFERENCE_KINDS = frozenset({"official", "standard", "project", "task", "unverified"})
LOCATIONS = frozenset({"face", "node", "cell", "mixed", "volume"})
OPERATORS = frozenset({"<=", "<", ">=", ">", "==", "!=", "abs<=", "abs<", "between", "in"})
INSPECTION_METHODS = frozenset(
    {"operator-visual", "operator-review", "vision-model", "delegated", "receipt-only"}
)
RESOURCE_LAYERS = frozenset({"host", "solver", "client", "post", "render", "unknown"})
PROCESS_ROLES = frozenset({"solver", "mesher", "client", "post", "renderer", "db", "compare"})
PROBE_RESULTS = frozenset({"PASS", "FAIL", "UNKNOWN"})
RESOURCE_DECISIONS = frozenset({"continue", "restart-from-checkpoint", "block"})

# Resources that can carry a declared abort threshold in run.json.limits.abort.
RESOURCE_ABORT_METRICS = frozenset({"memory", "commit", "disk"})

# Denominator modes: ``reference`` is an external scale; the rest recompute from signed surfaces.
DENOMINATOR_MODES = frozenset({
    "total-inflow",
    "total-outflow",
    "gross-flow",
    "smallest-boundary",
    "reference",
})
# Conservation PASS accepts flux-report/dpf-reconstruction only; surface-integral caps at EVIDENCE-COMPLETE.
FLUX_ACCURACY = frozenset({"flux-report", "surface-integral", "dpf-reconstruction"})
CONSERVATION_PASS_ACCURACY = frozenset({"flux-report", "dpf-reconstruction"})
CONSERVATION_EVIDENCE_ACCURACY = frozenset({"flux-report", "surface-integral", "dpf-reconstruction"})

# Required-key contracts for run.json blocks; validate_run.py rejects any missing key.
RUN_KEYS = (
    "schema_version",
    "run_id",
    "created_utc",
    "contract_revision",
    "mode",
    "objective",
    "authorization",
    "physics",
    "limits",
    "premises",
    "environment",
    "adapters",
    "references",
    "metrics",
    "criteria",
    "inputs",
    "child_runs",
    "comparisons",
    "gates_declared",
    "status",
    "conclusion_level",
)
ENVIRONMENT_KEYS = (
    "solver",
    "client",
    "compatibility",
    "profile",
    "host",
    "schema_version",
    "schema_service_pack",
    "schema_service_pack_source",
    "schema_service_pack_evidence",
    "session_evidence",
    "license_evidence",
)
ADAPTER_KEYS = (
    "id",
    "capability",
    "route",
    "inventory_kind",
    "inventory_utc",
    "inventory_names",
    "probe_evidence",
)
PROFILE_KEYS = ("id", "fingerprint")

PACKAGE = Path(__file__).resolve().parents[1]
_CONTRACTS_DIR = PACKAGE / "data" / "contracts"
GATES_PATH = _CONTRACTS_DIR / "gates.md"
MODES_PATH = _CONTRACTS_DIR / "modes.md"
STEPS_PATH = _CONTRACTS_DIR / "steps.md"

_SEPARATOR = re.compile(r":?-{3,}:?")
_GATE_COLUMNS = ("id", "gate", "premise id", "pass criterion", "minimum evidence")
_PREMISE_COLUMNS = ("premise id", "premise", "detect from")
_GROUP_COLUMNS = ("group", "members")
_VERDICT_COLUMNS = ("verdict", "meaning", "allowed transition")
_MODE_COLUMNS = ("mode", "minimum gates")
_PRECONDITION_COLUMNS = ("mode", "baseline precondition")
_STEP_COLUMNS = ("id", "lifecycle phase", "tool phases", "evidence levels", "input roles", "evidence", "gates", "approval", "mutating capabilities", "recovery route", "completion predicate", "owner role")
class ContractError(ValueError):
    """Raised when the package's Markdown gate contract is malformed."""
@dataclass(frozen=True)
class Gate:
    """One gate definition parsed from ``references/gates.md``."""

    id: str
    name: str
    premise_id: str
    criterion: str
    evidence: str
Step = namedtuple("Step", "id lifecycle_phase tool_phases evidence_levels input_roles evidence gates approval mutating recovery completion owner")
@dataclass(frozen=True)
class Contract:
    """Parsed gate, premise, verdict, mode and workflow-step contract."""

    gates: dict[str, Gate]
    steps: dict[str, Step]
    premises: dict[str, str]
    groups: dict[str, frozenset[str]]
    mode_floors: dict[str, frozenset[str]]
    mode_preconditions: dict[str, str]
    verdicts: tuple[str, ...]
    dependency_stages: tuple[tuple[str, ...], ...]

    @property
    def dependency_order(self) -> tuple[str, ...]:
        """The blocking order flattened from the peer stages."""
        return tuple(gate for stage in self.dependency_stages for gate in stage)

    def upstream(self, gate_id: str) -> frozenset[str]:
        """Return gates in strictly earlier stages; peers never block each other."""
        earlier: set[str] = set()
        for stage in self.dependency_stages:
            if gate_id in stage:
                return frozenset(earlier)
            earlier.update(stage)
        return frozenset()

    def gate(self, gate_id: str) -> Gate:
        try:
            return self.gates[gate_id]
        except KeyError as exc:
            raise ContractError(f"unknown gate id {gate_id!r}") from exc

    def floor(self, mode: str) -> frozenset[str]:
        try:
            return self.mode_floors[mode]
        except KeyError as exc:
            raise ContractError(
                f"unknown mode {mode!r}; known modes: {sorted(self.mode_floors)}"
            ) from exc
def strip_code(cell: str) -> str:
    """Remove Markdown code ticks and surrounding whitespace from a cell."""
    return cell.strip().strip("`").strip()
def normalize_id(text: str) -> str:
    """Normalize a display gate name into the contract id form."""
    text = strip_code(text).lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")
def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]
def _sections(text: str) -> dict[str, list[str]]:
    return parse_sections(text)
def _section_lines(sections: Mapping[str, list[str]], prefix: str, source: str) -> list[str]:
    matches = [name for name in sections if name.lower().startswith(prefix.lower())]
    if len(matches) != 1:
        raise ContractError(
            f"{source}: expected one '## {prefix}' section, found {matches or 'none'}"
        )
    return sections[matches[0]]
def _table(
    lines: list[str], columns: tuple[str, ...], source: str
) -> list[dict[str, str]]:
    try:
        return parse_table(lines, columns, source=source)
    except ValueError as exc:
        raise ContractError(str(exc)) from exc
def _split_items(text: str) -> list[str]:
    return [item for item in re.split(r"[,\s+]+", text.strip()) if item]
def parse_gates(text: str) -> dict[str, Gate]:
    """Parse the core and conditional gate tables into id-keyed definitions."""
    sections = _sections(text)
    gates: dict[str, Gate] = {}
    for prefix in ("Core gates", "Conditional gates"):
        rows = _table(_section_lines(sections, prefix, "gates.md"), _GATE_COLUMNS, "gates.md")
        for row in rows:
            gate_id = strip_code(row["id"])
            if not gate_id or not re.fullmatch(r"[a-z][a-z0-9_]*", gate_id):
                raise ContractError(f"gates.md: invalid gate id {gate_id!r}")
            if gate_id in gates:
                raise ContractError(f"gates.md: duplicate gate id {gate_id!r}")
            gate = Gate(
                id=gate_id,
                name=strip_code(row["gate"]),
                premise_id=strip_code(row["premise id"]),
                criterion=strip_code(row["pass criterion"]),
                evidence=strip_code(row["minimum evidence"]),
            )
            if not gate.name or not gate.premise_id or not gate.criterion or not gate.evidence:
                raise ContractError(f"gates.md: gate {gate_id!r} has an empty cell")
            gates[gate_id] = gate
    if not gates:
        raise ContractError("gates.md: no gates parsed")
    return gates
def parse_premises(text: str) -> dict[str, str]:
    """Parse the premise detection table into premise id -> detection rule."""
    sections = _sections(text)
    rows = _table(
        _section_lines(sections, "Premise detection", "gates.md"),
        _PREMISE_COLUMNS,
        "gates.md",
    )
    premises: dict[str, str] = {}
    for row in rows:
        premise_id = strip_code(row["premise id"])
        if not premise_id:
            raise ContractError("gates.md: empty premise id")
        if premise_id in premises:
            raise ContractError(f"gates.md: duplicate premise id {premise_id!r}")
        premises[premise_id] = strip_code(row["detect from"])
    if not premises:
        raise ContractError("gates.md: no premises parsed")
    return premises
def parse_groups(text: str, gates: Mapping[str, Gate]) -> dict[str, frozenset[str]]:
    """Parse named gate groups; members must resolve to known gate ids."""
    sections = _sections(text)
    rows = _table(
        _section_lines(sections, "Gate groups", "gates.md"), _GROUP_COLUMNS, "gates.md"
    )
    groups: dict[str, frozenset[str]] = {}
    for row in rows:
        name = strip_code(row["group"])
        if not name:
            raise ContractError("gates.md: empty gate group name")
        members = frozenset(_split_items(row["members"]))
        if not members:
            raise ContractError(f"gates.md: gate group {name!r} has no members")
        unknown = sorted(members - set(gates))
        if unknown:
            raise ContractError(f"gates.md: gate group {name!r} names unknown gates {unknown}")
        groups[name] = members
    if not groups:
        raise ContractError("gates.md: no gate groups parsed")
    return groups
def parse_verdicts(text: str) -> tuple[str, ...]:
    """Parse the verdict state machine in table order."""
    sections = _sections(text)
    rows = _table(
        _section_lines(sections, "Verdict state machine", "gates.md"),
        _VERDICT_COLUMNS,
        "gates.md",
    )
    values = tuple(strip_code(row["verdict"]) for row in rows)
    if not values or len(set(values)) != len(values):
        raise ContractError("gates.md: verdict table is empty or has duplicates")
    return values
def parse_dependency(text: str, gates: Mapping[str, Gate]) -> tuple[tuple[str, ...], ...]:
    """Parse the backticked dependency chain into ordered peer stages.

    Each ``{peer, peer}`` token becomes one stage; a single gate is a stage of
    one. Gates inside the same stage are peers and never block each other.
    """
    sections = _sections(text)
    lines = "\n".join(_section_lines(sections, "Dependency order", "gates.md"))
    match = re.search(r"`([^`]*→[^`]*)`", lines)
    if not match:
        raise ContractError("gates.md: dependency order line with '->' not found")
    stages: list[tuple[str, ...]] = []
    for token in re.split(r"\s*→\s*", match.group(1)):
        token = token.strip()
        if token.startswith("{") and token.endswith("}"):
            members = tuple(_split_items(token[1:-1]))
        elif token:
            members = (token,)
        else:
            continue
        stages.append(members)
    order = [gate for stage in stages for gate in stage]
    unknown = sorted(set(order) - set(gates))
    if unknown:
        raise ContractError(f"gates.md: dependency order names unknown gates {unknown}")
    return tuple(stages)
def parse_modes(
    text: str,
    gates: Mapping[str, Gate],
    groups: Mapping[str, frozenset[str]],
) -> tuple[dict[str, frozenset[str]], dict[str, str]]:
    """Parse mode floors and mode preconditions from ``references/modes.md``."""
    sections = _sections(text)
    rows = _table(_section_lines(sections, "Modes", "modes.md"), _MODE_COLUMNS, "modes.md")
    floors: dict[str, frozenset[str]] = {}
    for row in rows:
        mode = strip_code(row["mode"])
        if not mode:
            raise ContractError("modes.md: empty mode name")
        if mode in floors:
            raise ContractError(f"modes.md: duplicate mode {mode!r}")
        floor: set[str] = set()
        for token in _split_items(row["minimum gates"]):
            token = strip_code(token)
            if token in groups:
                floor.update(groups[token])
            elif token in gates:
                floor.add(token)
            else:
                raise ContractError(
                    f"modes.md: mode {mode!r} references unknown gate or group {token!r}"
                )
        if not floor:
            raise ContractError(f"modes.md: mode {mode!r} has an empty gate floor")
        floors[mode] = frozenset(floor)
    if not floors:
        raise ContractError("modes.md: no modes parsed")

    precondition_rows = _table(
        _section_lines(sections, "Mode preconditions", "modes.md"),
        _PRECONDITION_COLUMNS,
        "modes.md",
    )
    preconditions: dict[str, str] = {}
    for row in precondition_rows:
        mode = strip_code(row["mode"])
        if mode in preconditions:
            raise ContractError(f"modes.md: duplicate precondition for {mode!r}")
        text_value = strip_code(row["baseline precondition"])
        if not text_value:
            raise ContractError(f"modes.md: empty precondition for {mode!r}")
        preconditions[mode] = text_value
    return floors, preconditions
def parse_steps(text: str) -> dict[str, Step]:
    """Parse the workflow-step table into id-keyed definitions."""
    rows = _table(_section_lines(_sections(text), "Steps", "steps.md"), _STEP_COLUMNS, "steps.md")
    steps: dict[str, Step] = {}
    for row in rows:
        step_id = strip_code(row["id"])
        if not re.fullmatch(r"[a-z][a-z0-9_]*", step_id) or step_id in steps:
            raise ContractError(f"steps.md: invalid or duplicate step id {step_id!r}")
        steps[step_id] = Step(
            step_id, strip_code(row["lifecycle phase"]), tuple(_split_items(row["tool phases"])),
            tuple(_split_items(row["evidence levels"])), tuple(_split_items(row["input roles"])),
            tuple(_split_items(row["evidence"])), tuple(_split_items(row["gates"])),
            strip_code(row["approval"]), tuple(_split_items(row["mutating capabilities"])),
            strip_code(row["recovery route"]), strip_code(row["completion predicate"]), strip_code(row["owner role"]),
        )
    if not steps:
        raise ContractError("steps.md: no steps parsed")
    return steps
def validate_contract(contract: Contract) -> list[str]:
    """Return every cross-reference problem in a parsed contract."""
    problems: list[str] = []
    gates = contract.gates
    if not gates:
        problems.append("gates.md: no gates")

    duplicate_names = sorted(
        {gate.name for gate in gates.values() if [g.name for g in gates.values()].count(gate.name) > 1}
    )
    if duplicate_names:
        problems.append(f"gates.md: duplicate gate display names {duplicate_names}")

    core = {gate.id for gate in gates.values() if gate.premise_id == "always"}
    if not core:
        problems.append("gates.md: no gate has premise id 'always'")
    for gate in gates.values():
        if gate.premise_id == "always":
            continue
        if gate.premise_id not in contract.premises:
            problems.append(
                f"gates.md: gate {gate.id!r} names unknown premise {gate.premise_id!r}"
            )
    used_premises = {gate.premise_id for gate in gates.values() if gate.premise_id != "always"}
    for premise_id in contract.premises:
        if premise_id not in used_premises:
            problems.append(f"gates.md: premise {premise_id!r} triggers no gate")

    for group, members in contract.groups.items():
        if group in gates:
            problems.append(f"gates.md: group name {group!r} collides with a gate id")
        if not members:
            problems.append(f"gates.md: group {group!r} is empty")

    for mode, floor in contract.mode_floors.items():
        unknown = sorted(floor - set(gates))
        if unknown:
            problems.append(f"modes.md: mode {mode!r} floor names unknown gates {unknown}")
        if not core.issubset(floor):
            missing = sorted(core - floor)
            problems.append(f"modes.md: mode {mode!r} floor omits core gates {missing}")
    if set(contract.mode_preconditions) != set(contract.mode_floors):
        problems.append(
            "modes.md: mode preconditions do not cover exactly the declared modes; "
            f"missing={sorted(set(contract.mode_floors) - set(contract.mode_preconditions))}, "
            f"extra={sorted(set(contract.mode_preconditions) - set(contract.mode_floors))}"
        )

    order = list(contract.dependency_order)
    if len(order) != len(set(order)):
        problems.append("gates.md: dependency order repeats a gate")
    missing_order = sorted(set(gates) - set(order))
    if missing_order:
        problems.append(f"gates.md: dependency order omits gates {missing_order}")

    for required in ("PASS", "N/A"):
        if required not in contract.verdicts:
            problems.append(f"gates.md: verdict table lacks {required!r}")
    for step in contract.steps.values():
        checks = (
            ((step.lifecycle_phase,), EVENT_PHASES - {"recovery", "cleanup"}, "lifecycle phase"),
            ((step.approval,), STEP_APPROVALS, "approval"),
            ((step.recovery,), RECOVERY_ROUTES, "recovery route"),
            ((step.owner,), OWNER_ROLES, "owner role"),
            (step.tool_phases, TOOL_PHASES, "tool phase"),
            (step.evidence_levels, EVIDENCE_LEVELS, "evidence level"),
            (step.mutating, MUTATING_CAPABILITIES, "mutating capability"),
            (step.gates, set(gates), "gate"),
        )
        for values, allowed, label in checks:
            if unknown := sorted(set(values) - allowed):
                problems.append(f"steps.md: {step.id!r} has unknown {label} {unknown}")
        if not step.input_roles or not step.evidence or not step.completion:
            problems.append(f"steps.md: {step.id!r} has empty input, evidence or completion")
    covered = {gate for step in contract.steps.values() for gate in step.gates}
    if missing := sorted(set(gates) - covered):
        problems.append(f"steps.md: gates not covered by any step {missing}")
    return problems
def load_contract(
    gates_path: Path = GATES_PATH,
    modes_path: Path = MODES_PATH,
    steps_path: Path = STEPS_PATH,
) -> Contract:
    """Read and validate the Markdown contract; raise on any inconsistency."""
    try:
        gates_text = gates_path.read_text(encoding="utf-8")
        modes_text = modes_path.read_text(encoding="utf-8")
        steps_text = steps_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"cannot read gate contract: {exc}") from exc

    gates = parse_gates(gates_text)
    contract = Contract(
        gates=gates,
        steps=parse_steps(steps_text),
        premises=parse_premises(gates_text),
        groups=parse_groups(gates_text, gates),
        mode_floors={},
        mode_preconditions={},
        verdicts=parse_verdicts(gates_text),
        dependency_stages=parse_dependency(gates_text, gates),
    )
    floors, preconditions = parse_modes(modes_text, gates, contract.groups)
    contract = Contract(
        gates=contract.gates,
        steps=contract.steps,
        premises=contract.premises,
        groups=contract.groups,
        mode_floors=floors,
        mode_preconditions=preconditions,
        verdicts=contract.verdicts,
        dependency_stages=contract.dependency_stages,
    )
    problems = validate_contract(contract)
    if problems:
        raise ContractError("; ".join(problems))
    return contract
_DEFAULT: Contract | None = None
def default_contract() -> Contract:
    """Return the package contract, parsed once per process."""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = load_contract()
    return _DEFAULT
def gate_ids(contract: Contract | None = None) -> tuple[str, ...]:
    """Return every declared gate id in sorted order."""
    return tuple(sorted((contract or default_contract()).gates))
def premise_ids(contract: Contract | None = None) -> tuple[str, ...]:
    """Return every conditional premise id in sorted order."""
    return tuple(sorted((contract or default_contract()).premises))
def gate_groups(contract: Contract | None = None) -> dict[str, frozenset[str]]:
    """Return named gate groups as a copy."""
    return dict((contract or default_contract()).groups)
def verdicts(contract: Contract | None = None) -> tuple[str, ...]:
    """Return the verdict state machine in declared order."""
    return (contract or default_contract()).verdicts
def dependency_order(contract: Contract | None = None) -> tuple[str, ...]:
    """Return the blocking order flattened from the peer stages."""
    return (contract or default_contract()).dependency_order
def mode_preconditions(contract: Contract | None = None) -> dict[str, str]:
    """Return mode -> baseline precondition as a copy."""
    return dict((contract or default_contract()).mode_preconditions)
def mode_floor(mode: str, contract: Contract | None = None) -> frozenset[str]:
    """Return the minimum declared gate set for one mode."""
    return (contract or default_contract()).floor(mode)
def gates_for_premises(
    premises: Mapping[str, bool | None],
    contract: Contract | None = None,
) -> frozenset[str]:
    """Return gates required by core plus every true or undetermined premise.

    A missing premise is treated as undetermined (fail-closed), so a caller
    cannot omit a key to avoid declaring a gate.
    """
    contract = contract or default_contract()
    unknown = sorted(set(premises) - set(contract.premises))
    if unknown:
        raise ContractError(
            f"unknown premise ids {unknown}; known premises: {sorted(contract.premises)}"
        )
    required = {gate.id for gate in contract.gates.values() if gate.premise_id == "always"}
    for gate in contract.gates.values():
        if gate.premise_id == "always":
            continue
        if premises.get(gate.premise_id) is not False:
            required.add(gate.id)
    return frozenset(required)
def required_gates(
    mode: str,
    premises: Mapping[str, bool | None],
    contract: Contract | None = None,
) -> frozenset[str]:
    """Return the mode floor union every premise-triggered gate."""
    contract = contract or default_contract()
    return contract.floor(mode) | gates_for_premises(premises, contract)
def tier_premises(tier: str, premises: Mapping[str, bool | None], contract: Contract | None = None) -> dict[str, bool | None]:
    """Return premises with a risk tier's preset applied to declared premises."""
    contract = contract or default_contract()
    if tier not in RISK_TIERS:
        raise ContractError(f"unknown tier {tier!r}; choose from {sorted(RISK_TIERS)}")
    return {**premises, **{k: v for k, v in TIER_PREMISE_PRESETS[tier].items() if k in contract.premises}}
