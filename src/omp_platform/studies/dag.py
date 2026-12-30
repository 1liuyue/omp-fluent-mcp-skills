"""Offline v4 studies. Each edge patches its parent's raw IR, roots patch the base.

A study owns a single RunStore, planned run directories and immutable input
references. Materialization never launches a solver or grants write authority.
"""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from fractions import Fraction
import json
from pathlib import Path, PureWindowsPath
import re

from ..ir import compile_case_graph
from ..ir.schema import Transition
from ..physics import compute_gci
from ..project import ProjectError, verify_inputs_integrity
from ..security import atomic_write_text, resolve_confined_path
from ..spec_identity import canonical_digest
from ..store import RunStore, sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .experiments import Sampling, propose_next_batch
from .warmstart import assess_warmstart


def _index(token: str, size: int, insert: bool) -> int:
    if insert and token == "-":
        return size
    if not re.fullmatch(r"0|[1-9][0-9]*", token) or int(token) >= size + int(insert):
        raise ValueError(f"invalid_array_index:{token}")
    return int(token)


def apply_ir_patch(spec: dict, patch: list[dict]) -> dict:
    """RFC 6901 pointers with RFC 6902 add/remove/replace, on a private copy."""
    result = deepcopy(spec)
    if not isinstance(patch, list):
        raise ValueError("invalid_ir_patch")
    for item in patch:
        if not isinstance(item, dict) or item.get("op") not in ("add", "replace", "remove"):
            raise ValueError("invalid_patch_operation")
        op, path = item["op"], item.get("path")
        if not isinstance(path, str) or not path.startswith("/") or re.search(r"~(?![01])", path):
            raise ValueError("invalid_json_pointer")
        tokens = [key.replace("~1", "/").replace("~0", "~") for key in path[1:].split("/")]
        if tokens[0] in ("schema_version", "project_slug", "confirmed", "origin"):
            raise ValueError(f"immutable_ir_field:{path}")
        if op != "remove" and "value" not in item:
            raise ValueError("missing_patch_value")
        target = result
        for token in tokens[:-1]:
            if isinstance(target, list):
                target = target[_index(token, len(target), False)]
            elif isinstance(target, dict) and token in target:
                target = target[token]
            else:
                raise ValueError(f"missing_patch_parent:{path}")
        key = tokens[-1]
        if isinstance(target, list):
            key = _index(key, len(target), op == "add")
            if op == "add":
                target.insert(key, deepcopy(item["value"]))
                continue
        elif not isinstance(target, dict) or (op != "add" and key not in target):
            raise ValueError(f"missing_patch_target:{path}")
        if op == "remove":
            del target[key]
        else:
            target[key] = deepcopy(item["value"])
    return result


@dataclass(frozen=True)
class StudyNode:
    node_id: str
    ir_patch: list[dict] = field(default_factory=list)
    parent_node_id: str | None = None
    requested_mode: str = "auto"
    allowed_transitions: tuple[Transition, ...] = ()
    independent_label: str | None = None
    host_fingerprint: str | None = None
    sp: str | None = None
    discovered_zones: dict[str, str] | None = None


def _identifier(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value)
            or value.endswith(".") or PureWindowsPath(value).is_reserved()):
        raise ValueError("invalid_study_or_node_id")
    return value


def _shared_inputs(project: Path, slug: str) -> dict:
    try:
        path = resolve_confined_path("inputs/input_manifest.json", [project], must_exist=True)
        digest = sha256_file(path)
        report = verify_inputs_integrity(project)
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if (report["verdict"] != MECHANICAL_MAX_VERDICT or sha256_file(path) != digest
                or manifest.get("project_slug", slug) != slug):
            raise ValueError("invalid_manifest")
        files = {}
        for entry in manifest["entries"]:
            rel = entry["rel_path"]
            if not rel.startswith("inputs/") or rel in files:
                raise ValueError("invalid_input_path")
            files[rel] = entry["sha256"]
        return dict(input_manifest_sha256=digest, files=files)
    except (OSError, ValueError, TypeError, AttributeError, ProjectError) as exc:
        raise ValueError("shared_input_drift") from exc


def _verify_refs(value, files):
    """Cover source, data, profiles, chemkin and UDF references."""
    if isinstance(value, dict):
        for key, digest in (("rel_path", "sha256"), ("data_rel_path", "data_sha256")):
            if isinstance(value.get(key), str) and digest in value and files.get(value[key]) != value[digest]:
                raise ValueError(f"shared_input_drift:{value[key]}")
        for item in value.values():
            _verify_refs(item, files)
    elif isinstance(value, list):
        for item in value:
            _verify_refs(item, files)


@dataclass
class StudyDAG:
    study_id: str
    base_spec: dict
    nodes: list[StudyNode]

    def topological_order(self) -> list[str]:
        """Kahn order with ties resolved by declaration order."""
        _identifier(self.study_id)
        children = {}
        seen = set()
        for node in self.nodes:
            name = _identifier(node.node_id)
            if name.casefold() in seen:
                raise ValueError(f"duplicate_node_id:{name}")
            seen.add(name.casefold())
            children[name] = []
        if not children:
            raise ValueError("empty_study")
        ready = deque()
        for node in self.nodes:
            parent = node.parent_node_id
            if parent is None:
                ready.append(node.node_id)
            elif parent not in children:
                raise ValueError(f"unknown_parent:{parent}")
            else:
                children[parent].append(node.node_id)
        order = []
        while ready:
            name = ready.popleft()
            order.append(name)
            ready.extend(children[name])
        if len(order) != len(children):
            raise ValueError("study_cycle")
        return order

    def preflight(self) -> dict[str, dict]:
        """Validate the complete plan in memory, including required transitions."""
        order = self.topological_order()
        nodes = {node.node_id: node for node in self.nodes}
        plan = {}
        seen = set()
        for name in order:
            node = nodes[name]
            parent = nodes.get(node.parent_node_id)
            previous = plan[parent.node_id]["spec"] if parent else None
            raw = apply_ir_patch(previous if parent else self.base_spec, node.ir_patch)
            snapshot = compile_case_graph(raw, discovered_zones=node.discovered_zones)
            frozen = snapshot["spec"]
            source = frozen["source"]
            # The compiler intentionally excludes grid identity from physical_sha256.
            label = node.independent_label
            if label is not None and (not isinstance(label, str) or not label.strip()):
                raise ValueError("invalid_independent_label")
            intent = (snapshot["physical_sha256"], source["sha256"], source.get("data_sha256"),
                      canonical_digest(frozen.get("mesh_intent", {})), label.strip() if label else None)
            if intent in seen:
                raise ValueError(f"duplicate_physical_intent:{name}")
            seen.add(intent)
            audit = assess_warmstart(
                previous, raw, requested_mode=node.requested_mode, allowed_transitions=node.allowed_transitions,
                parent_host_fingerprint=parent.host_fingerprint if parent else node.host_fingerprint,
                child_host_fingerprint=node.host_fingerprint,
                parent_sp=parent.sp if parent else node.sp, child_sp=node.sp,
            )
            audit.update(spec_sha256=snapshot["spec_sha256"], physical_sha256=snapshot["physical_sha256"],
                         binding_sha256=snapshot["binding_sha256"], independent_label=label)
            plan[name] = dict(spec=raw, snapshot=snapshot, warmstart_audit=audit)
        return plan

    def materialize(self, project_dir: str | Path) -> RunStore:
        """Create a new study ledger only after every node and input validates."""
        plan = self.preflight()
        plan_digest = canonical_digest(asdict(self))
        project = Path(project_dir).resolve()
        shared = _shared_inputs(project, self.base_spec["project_slug"])
        for item in plan.values():
            _verify_refs(item["snapshot"]["spec"], shared["files"])
        directory = resolve_confined_path(f"studies/{self.study_id}", [project])
        directory.mkdir(parents=True, exist_ok=False)
        store = RunStore(directory)
        store.init_run(decision="new", run_id=self.study_id)
        store.bind_study(dict(study_id=self.study_id, shared_inputs=shared, plan_sha256=plan_digest,
                              specs={name: row["snapshot"]["spec_sha256"] for name, row in plan.items()}))
        nodes = {node.node_id: node for node in self.nodes}
        for name, item in plan.items():
            node = nodes[name]
            run = resolve_confined_path(f"runs/{name}", [directory])
            run.mkdir(parents=True, exist_ok=False)
            atomic_write_text(run / "case-graph.json", json.dumps(item["spec"], sort_keys=True, allow_nan=False))
            audit = dict(item["warmstart_audit"], shared_inputs=shared)
            store.upsert_study_node(node_id=name, study_id=self.study_id, run_id=name,
                                    parent_node_id=node.parent_node_id, ir_patch=node.ir_patch,
                                    warmstart_mode=audit["mode"], warmstart_audit=audit, status="pending")
        self.read_nodes(project)
        return store

    def read_nodes(self, project_dir: str | Path) -> list[dict]:
        """Recheck the pinned manifest and node IR before reuse, including after a reopen."""
        project = Path(project_dir).resolve()
        directory = resolve_confined_path(f"studies/{_identifier(self.study_id)}", [project], must_exist=True)
        store = RunStore(directory)
        definition = store.get_kv("study")
        if not definition or definition.get("plan_sha256") != canonical_digest(asdict(self)):
            raise ValueError("study_definition_changed")
        shared = _shared_inputs(project, self.base_spec["project_slug"])
        if shared != definition["shared_inputs"]:
            raise ValueError("shared_input_drift")
        rows = {row["node_id"]: row for row in store.list_study_nodes(study_id=self.study_id)}
        order = self.topological_order()
        if set(rows) != set(order) or set(rows) != definition["specs"].keys():
            raise ValueError("study_node_set_changed")
        for node in self.nodes:
            name = node.node_id
            row = rows[name]
            audit = json.loads(row["warmstart_audit_json"])
            if (row["parent_node_id"] != node.parent_node_id or row["run_id"] != name
                    or row["ir_patch_sha256"] != canonical_digest(node.ir_patch)
                    or json.loads(row["ir_patch_json"]) != node.ir_patch
                    or row["warmstart_mode"] != audit.get("mode")):
                raise ValueError("study_lineage_drift")
            if audit.get("shared_inputs") != shared:
                raise ValueError("shared_input_drift")
            path = resolve_confined_path(f"runs/{name}/case-graph.json", [directory], must_exist=True)
            digest = canonical_digest(json.loads(path.read_text(encoding="utf-8")))
            if digest != definition["specs"][name] or digest != audit.get("spec_sha256"):
                raise ValueError("study_spec_drift")
        return [rows[name] for name in order]


def summarize_study_dag(dag: StudyDAG, rows: list[dict]) -> dict:
    """Count against the plan. Missing or unrecognized states remain pending."""
    order = dag.topological_order()
    states = dict.fromkeys(order, "pending")
    reported = set()
    for row in rows:
        name = row["node_id"]
        if row.get("study_id", dag.study_id) != dag.study_id or name not in states or name in reported:
            raise ValueError("invalid_study_result")
        reported.add(name)
        states[name] = row["status"]
    completed = sum(status == "completed" for status in states.values())
    failed = sum(status == "failed" for status in states.values())
    pending = len(order) - completed - failed
    if failed:
        verdict = Verdict.FAIL
    elif "blocked" in states.values():
        verdict = Verdict.BLOCKED
    elif pending:
        verdict = Verdict.UNKNOWN
    else:
        verdict = MECHANICAL_MAX_VERDICT
    return dict(total_nodes=len(order), completed_nodes=completed, failed_nodes=failed,
                pending_nodes=pending, denominator_intact=True, statuses=states, verdict=verdict)


def _positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError("expected_positive_number")
    return Fraction(str(value))


def grid_study_nodes(sizes_m: list[float], *, path: str = "/mesh_intent/sizing/max_size_m") -> list[StudyNode]:
    """Plan a coarse-to-fine chain, declaring interpolation on each refinement."""
    sizes = [_positive(size) for size in sizes_m]
    if len(sizes) < 3 or any(a <= b for a, b in zip(sizes, sizes[1:])):
        raise ValueError("expected_coarse_to_fine_grids")
    return [StudyNode(f"grid-{i}", [dict(op="replace", path=path, value=size)],
                      parent_node_id=f"grid-{i-1}" if i else None,
                      allowed_transitions=("mesh_interpolation_restart",) if i else ())
            for i, size in enumerate(sizes_m)]


def study_gci(dag: StudyDAG, sizes_m: dict[str, float], values: dict[str, float]) -> list[dict]:
    """Compute every consecutive triplet, retaining gaps and invalid convergence."""
    plan = dag.preflight()
    if len(plan) < 3 or sizes_m.keys() != plan.keys() or not values.keys() <= plan.keys():
        raise ValueError("invalid_grid_series")
    if len({row["snapshot"]["physical_sha256"] for row in plan.values()}) != 1:
        raise ValueError("incomparable_grid_physics")
    grids = {(row["spec"]["source"]["sha256"], canonical_digest(row["snapshot"]["spec"].get("mesh_intent", {})))
             for row in plan.values()}
    if len(grids) != len(plan):
        raise ValueError("duplicate_grid")
    sizes = {key: _positive(value) for key, value in sizes_m.items()}
    names = sorted(sizes, key=sizes.get, reverse=True)
    results = []
    for coarse, medium, fine in zip(names, names[1:], names[2:]):
        r21 = float(sizes[medium] / sizes[fine])
        r32 = float(sizes[coarse] / sizes[medium])
        ids = [coarse, medium, fine]
        result = compute_gci(*(values.get(key) for key in ids), r21=r21, r32=r32)
        results.append(dict(result, node_ids=ids, r21=r21, r32=r32))
    return results


def time_step_nodes(spec: dict, time_steps_s: list[float], *, stage: int = 0) -> list[StudyNode]:
    """Hold the selected transient stage's physical duration exactly fixed."""
    stages = spec["execution"]["stages"]
    if (spec["physics"]["flow"]["time_mode"] != "transient" or type(stage) is not int
            or not 0 <= stage < len(stages) or not time_steps_s):
        raise ValueError("invalid_transient_study")
    base = stages[stage]
    duration = _positive(base.get("time_step_s")) * _positive(base.get("steps"))
    nodes = []
    for i, dt in enumerate(time_steps_s):
        count = duration / _positive(dt)
        if count.denominator != 1:
            raise ValueError("nonintegral_steps_for_duration")
        patch = [dict(op="replace", path=f"/execution/stages/{stage}/{key}", value=value)
                 for key, value in (("time_step_s", dt), ("steps", int(count)))]
        nodes.append(StudyNode(f"time-{i}", patch))
    return nodes


def _batch(points, paths, parent_node_id):
    nodes = []
    for point in points:
        if paths.keys() != point["values"].keys() or len(set(paths.values())) != len(paths):
            raise ValueError("invalid_variable_paths")
        patch = [dict(op="replace", path=paths[key], value=point["values"][key]) for key in sorted(paths)]
        nodes.append(StudyNode(point["name"], patch, parent_node_id))
    return nodes


def doe_nodes(sampling: Sampling, variables: dict, objectives: dict, paths: dict[str, str], *,
              parent_node_id: str | None = None) -> tuple[list[StudyNode], dict]:
    """Map the accepted design to arbitrary pointers and retain rejected draws."""
    points, report = sampling.generate(variables, objectives)
    return _batch(points, paths, parent_node_id), report


def bo_nodes(paths: dict[str, str], *, parent_node_id: str | None = None, **options) -> tuple[list[StudyNode], dict]:
    """Preserve proposal provenance, including any surrogate fallback."""
    report = propose_next_batch(**options)
    return _batch(report["candidates"], paths, parent_node_id), report
