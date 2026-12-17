"""Run manifest schema checks (run.json) for Validator."""
from __future__ import annotations
import hashlib, re
from typing import Any
from gate_table import CHILD_STATUSES, CONCLUSION_LEVELS, ContractError, LOCATIONS, OPERATORS, REFERENCE_KINDS, RESOURCE_ABORT_METRICS, RISK_TIERS, RUN_KEYS, STATUSES, CONTRACT_REVISION, SCHEMA_VERSION, STEPS_PATH, required_gates
from evidence_checks import _is_absolute_path, permission_grant_problems
from evidence_checks.environment import EnvironmentCheck
from evidence_checks.numbers import _is_int, _is_number
class _RunSchemaMixin:
    def validate_run(self) -> None:
        data = self._read_json("run.json")
        if not isinstance(data, dict):
            return
        self.run = data
        self.contract_revision = self._need_int(data, "contract_revision", "run.json", minimum=1)
        if not _is_int(data.get("schema_version")) or data.get("schema_version") != SCHEMA_VERSION:
            self.add(
                "schema.version",
                "run.json",
                f"schema_version must be {SCHEMA_VERSION}",
            )
        elif self.contract_revision is not None and self.contract_revision != CONTRACT_REVISION:
            relation = "stale" if self.contract_revision < CONTRACT_REVISION else "future"
            self.add(f"contract.{relation}", "run.json",
                     f"recorded contract_revision {self.contract_revision}; current is {CONTRACT_REVISION}")
            return
        self._need_keys(data, RUN_KEYS, "run.json")
        if "steps" in data or "steps_sha256" in data:
            expected_steps = [{key: list(value) if isinstance(value, tuple) else value for key, value in step._asdict().items()} for step in self.contract.steps.values()]
            if data.get("steps") != expected_steps:
                self.add("workflow.steps-stale", "run.json.steps", "frozen workflow steps do not match the current contract")
            expected_hash = hashlib.sha256(STEPS_PATH.read_bytes()).hexdigest()
            if data.get("steps_sha256") != expected_hash:
                self.add("workflow.steps-hash-stale", "run.json.steps_sha256", "frozen workflow-step hash does not match references/steps.md")
        self._need_str(data, "run_id", "run.json")
        self.created = self._need_utc(data, "created_utc", "run.json")
        mode = data.get("mode")
        if not isinstance(mode, str) or mode not in self.contract.mode_floors:
            self.add(
                "mode.unknown",
                "run.json",
                f"mode must be one of {sorted(self.contract.mode_floors)}",
            )
        else:
            self.mode = mode
        policy_mode = data.get("policy_mode")
        if policy_mode is not None and policy_mode not in {"standard", "strict"}:
            self.add(
                "schema.enum",
                "run.json.policy_mode",
                "policy_mode must be 'standard' or 'strict' when recorded",
            )
        status = data.get("status")
        if status not in STATUSES:
            self.add("schema.enum", "run.json", f"status must be one of {sorted(STATUSES)}")
        conclusion = data.get("conclusion_level")
        if conclusion not in CONCLUSION_LEVELS:
            self.add(
                "schema.enum",
                "run.json",
                f"conclusion_level must be one of {sorted(CONCLUSION_LEVELS)}",
            )
        risk_tier = data.get("risk_tier")
        if risk_tier is not None and risk_tier not in RISK_TIERS:
            self.add("schema.enum", "run.json.risk_tier", f"risk_tier must be one of {sorted(RISK_TIERS)}")
        elif risk_tier == "fast" and conclusion == "verified":
            self.add("tier.fast-ceiling", "run.json.risk_tier", "risk_tier 'fast' cannot sign conclusion_level 'verified'")
        elif risk_tier in {"engineering", "delivery"} and not data.get("input_provenance"):
            self.add("provenance.empty-for-tier", "run.json.input_provenance", f"risk_tier {risk_tier!r} requires a non-empty input_provenance")
        objective = data.get("objective")
        if not isinstance(objective, dict):
            self.add("schema.type", "run.json", "'objective' must be an object")
        else:
            self._need_str(objective, "decision", "run.json.objective")
            self._strings(objective.get("deliverables"), "run.json.objective", "deliverables")
        authorization = data.get("authorization")
        if not isinstance(authorization, dict):
            self.add("schema.type", "run.json", "'authorization' must be an object")
        else:
            self._strings(authorization.get("mutations"), "run.json.authorization", "mutations")
            ownership = authorization.get("session_ownership")
            if ownership not in {"owned", "attached"}:
                self.add(
                    "schema.enum",
                    "run.json.authorization",
                    "session_ownership must be 'owned' or 'attached'",
                )
            self._need_bool(authorization, "exit_permission", "run.json.authorization")
            if authorization.get("grant") is not None:
                for problem in permission_grant_problems(data):
                    self.add("authorization.grant", "run.json.authorization.grant", problem)
        physics = data.get("physics")
        if not isinstance(physics, dict):
            self.add("schema.type", "run.json", "'physics' must be an object")
        else:
            if physics.get("time") not in {"steady", "transient"}:
                self.add(
                    "schema.enum",
                    "run.json.physics",
                    "physics.time must be 'steady' or 'transient'",
                )
            self._strings(physics.get("models"), "run.json.physics", "models")
            self._strings(physics.get("phases"), "run.json.physics", "phases")
        limits = data.get("limits")
        if not isinstance(limits, dict):
            self.add("schema.type", "run.json", "'limits' must be an object")
        else:
            self._need_int(limits, "cores", "run.json.limits", minimum=1)
            self._need_int(limits, "max_iterations", "run.json.limits", minimum=0)
            self._need_int(limits, "max_time_steps", "run.json.limits", minimum=0)
            self._need_int(limits, "checkpoint_every", "run.json.limits", minimum=0)
            abort_limits = limits.get("abort")
            if "abort" not in limits:
                self.add(
                    "schema.missing-key",
                    "run.json.limits",
                    "missing required key 'abort'",
                )
            elif not isinstance(abort_limits, list):
                self.add("schema.type", "run.json.limits", "'abort' must be a list")
            else:
                for index, abort in enumerate(abort_limits):
                    abort_item = f"run.json.limits.abort[{index}]"
                    if not isinstance(abort, dict):
                        self.add("schema.type", abort_item, "abort threshold must be an object")
                        continue
                    self._need_keys(
                        abort,
                        ("metric", "threshold", "units", "action"),
                        abort_item,
                    )
                    metric = abort.get("metric")
                    threshold = abort.get("threshold")
                    units = abort.get("units")
                    action = abort.get("action")
                    valid = True
                    if metric not in RESOURCE_ABORT_METRICS:
                        self.add(
                            "schema.enum",
                            abort_item,
                            f"metric must be one of {sorted(RESOURCE_ABORT_METRICS)}",
                        )
                        valid = False
                    if not _is_number(threshold) or float(threshold) <= 0.0:
                        self.add(
                            "schema.type",
                            abort_item,
                            "threshold must be a positive finite number",
                        )
                        valid = False
                    if not isinstance(units, str) or not units.strip():
                        self.add("schema.type", abort_item, "units must be a non-empty string")
                        valid = False
                    if not isinstance(action, str) or not action.strip():
                        self.add("schema.type", abort_item, "action must be a non-empty string")
                        valid = False
                    if valid:
                        self.resource_abort_count += 1
        self._validate_premises(data.get("premises"))
        self._validate_environment(data.get("environment"))
        self._validate_adapters(data.get("adapters"))
        self._validate_references(data.get("references"))
        self._validate_metrics(data.get("metrics"))
        self._validate_criteria(data.get("criteria"))
        self._validate_inputs(data.get("inputs"))
        if "input_provenance" in data:
            self._validate_provenance(data.get("input_provenance"))
        self._validate_children(data.get("child_runs"))
        self._validate_comparisons(data.get("comparisons"))
        self._validate_declared(data.get("gates_declared"))
        if self.mode is not None and self.premises:
            try:
                required = required_gates(self.mode, self.premises, self.contract)
            except ContractError as exc:
                self.add("contract.invalid", "run.json", str(exc))
            else:
                missing = sorted(required - self.declared)
                if missing:
                    self.add(
                        "contract.gate-floor",
                        "run.json",
                        f"declared gates miss the mode floor or a triggered premise: {missing}",
                    )
        if status == "verified" and conclusion != "verified":
            self.add(
                "contract.status",
                "run.json",
                "status 'verified' requires conclusion_level 'verified'",
            )
        if conclusion == "verified" and status not in {"verified", "delivered"}:
            self.add(
                "contract.status",
                "run.json",
                "conclusion_level 'verified' requires status 'verified' or 'delivered'",
            )
    def _validate_premises(self, value: Any) -> None:
        location = "run.json.premises"
        if not isinstance(value, dict):
            self.add("schema.type", location, "'premises' must be an object")
            return
        expected = set(self.contract.premises)
        present = set(value)
        missing = sorted(expected - present)
        extra = sorted(present - expected)
        if missing:
            self.add("premise.missing", location, f"missing premises {missing}")
        if extra:
            self.add("premise.unknown", location, f"unknown premises {extra}")
        clean: dict[str, bool | None] = {}
        for key, item in value.items():
            if not isinstance(item, bool) and item is not None:
                self.add(
                    "schema.type",
                    location,
                    f"premise {key!r} must be true, false or null",
                )
                continue
            clean[key] = item
        self.premises = clean
    def _env_checker(self) -> EnvironmentCheck:
        return EnvironmentCheck(
            add=self.add,
            need_keys=self._need_keys,
            need_str=self._need_str,
            need_utc=self._need_utc,
            nullable_str=self._nullable_str,
            strings=self._strings,
            relative_file=self._relative_file,
        )
    def _validate_environment(self, value: Any) -> None:
        self._env_checker().validate_environment(value)
    def _validate_adapters(self, value: Any) -> None:
        self.adapter_inventory, self.has_live_adapter = self._env_checker().validate_adapters(
            value, created=self.created
        )
    def _validate_references(self, value: Any) -> None:
        location = "run.json.references"
        if not isinstance(value, list):
            self.add("schema.type", location, "'references' must be a list")
            return
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "reference must be an object")
                continue
            self._need_keys(
                entry, ("id", "value", "units", "location", "source", "kind"), item
            )
            ref_id = self._need_str(entry, "id", item)
            if ref_id is not None:
                if ref_id in self.reference_ids:
                    self.add("schema.duplicate", item, f"duplicate reference id {ref_id!r}")
                self.reference_ids.add(ref_id)
            if not _is_number(entry.get("value")):
                self.add("schema.type", item, "'value' must be a finite number")
            self._need_str(entry, "units", item)
            self._need_str(entry, "location", item)
            self._need_str(entry, "source", item)
            if entry.get("kind") not in REFERENCE_KINDS:
                self.add("schema.enum", item, f"kind must be one of {sorted(REFERENCE_KINDS)}")
    def _validate_metrics(self, value: Any) -> None:
        location = "run.json.metrics"
        if not isinstance(value, list):
            self.add("schema.type", location, "'metrics' must be a list")
            return
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "metric must be an object")
                continue
            self._need_keys(
                entry,
                ("id", "field", "entity", "location", "time", "averaging", "units"),
                item,
            )
            metric_id = self._need_str(entry, "id", item)
            if metric_id is not None:
                if metric_id in self.metric_ids:
                    self.add("schema.duplicate", item, f"duplicate metric id {metric_id!r}")
                self.metric_ids.add(metric_id)
            for key in ("field", "entity", "time", "averaging", "units"):
                self._need_str(entry, key, item)
            if entry.get("location") not in LOCATIONS:
                self.add("schema.enum", item, f"location must be one of {sorted(LOCATIONS)}")
            if "reference_id" not in entry:
                self.add("schema.missing-key", item, "missing required key 'reference_id'")
            elif entry["reference_id"] is not None and entry["reference_id"] not in self.reference_ids:
                self.add(
                    "reference.dangling",
                    item,
                    f"reference_id {entry['reference_id']!r} is not in run.json.references",
                )
    def _validate_criteria(self, value: Any) -> None:
        location = "run.json.criteria"
        if not isinstance(value, list):
            self.add("schema.type", location, "'criteria' must be a list")
            return
        seen: set[str] = set()
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "criterion must be an object")
                continue
            self._need_keys(
                entry,
                ("id", "metric_id", "operator", "threshold", "window_or_denominator", "source"),
                item,
            )
            criterion_id = self._need_str(entry, "id", item)
            if criterion_id is not None:
                if criterion_id in seen:
                    self.add("schema.duplicate", item, f"duplicate criterion id {criterion_id!r}")
                seen.add(criterion_id)
                self.criteria[criterion_id] = entry
            metric_id = entry.get("metric_id")
            if metric_id not in self.metric_ids:
                self.add(
                    "criterion.dangling",
                    item,
                    f"metric_id {metric_id!r} is not in run.json.metrics",
                )
            if entry.get("operator") not in OPERATORS:
                self.add("schema.enum", item, f"operator must be one of {sorted(OPERATORS)}")
            operator = entry.get("operator")
            threshold = entry.get("threshold")
            if operator == "between":
                if (
                    not isinstance(threshold, list)
                    or len(threshold) != 2
                    or not all(_is_number(bound) for bound in threshold)
                    or float(threshold[0]) > float(threshold[1])
                ):
                    self.add(
                        "schema.type",
                        item,
                        "'threshold' for 'between' must be [min, max] with finite numbers",
                    )
            elif operator == "in":
                if (
                    not isinstance(threshold, list)
                    or not threshold
                    or not all(_is_number(item_value) for item_value in threshold)
                ):
                    self.add(
                        "schema.type",
                        item,
                        "'threshold' for 'in' must be a non-empty list of finite numbers",
                    )
            elif not _is_number(threshold):
                self.add("schema.type", item, "'threshold' must be a finite number")
            self._need_str(entry, "window_or_denominator", item)
            self._need_str(entry, "source", item)
    def _validate_inputs(self, value: Any) -> None:
        location = "run.json.inputs"
        if not isinstance(value, list) or not value:
            self.add("schema.type", location, "'inputs' must be a non-empty list")
            return
        self.inputs = [entry for entry in value if isinstance(entry, dict)]
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "input must be an object")
                continue
            self._need_keys(entry, ("role", "path", "size", "mtime_utc", "sha256"), item)
            self._need_str(entry, "role", item)
            path = self._need_str(entry, "path", item)
            if path is not None and not _is_absolute_path(path):
                self.add("input.relative", item, "input path must be absolute")
            size = entry.get("size")
            if not _is_int(size) or size < 0:
                self.add(
                    "schema.type",
                    item,
                    "'size' must be a non-negative integer; an unrecorded size "
                    "cannot support an Inputs verdict",
                )
            self._need_utc(entry, "mtime_utc", item)
            digest = self._nullable_str(entry, "sha256", item)
            if digest is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                self.add("schema.type", item, "'sha256' must be 64 hex characters or null")
    def _validate_children(self, value: Any) -> None:
        location = "run.json.child_runs"
        if not isinstance(value, list):
            self.add("schema.type", location, "'child_runs' must be a list")
            return
        seen: set[str] = set()
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "child run must be an object")
                continue
            self._need_keys(
                entry, ("run_id", "mode", "status", "contract", "evidence", "reason"), item
            )
            run_id = self._need_str(entry, "run_id", item)
            if run_id is not None:
                if run_id in seen:
                    self.add("schema.duplicate", item, f"duplicate child run id {run_id!r}")
                seen.add(run_id)
            self.child_ids = seen
            child_mode = entry.get("mode")
            if child_mode not in self.contract.mode_floors:
                self.add("schema.enum", item, "child mode is not a declared mode")
            elif isinstance(child_mode, str):
                self.child_modes.add(child_mode)
            status = entry.get("status")
            if status not in CHILD_STATUSES:
                self.add("schema.enum", item, f"child status must be one of {sorted(CHILD_STATUSES)}")
            self._need_str(entry, "contract", item)
            evidence = entry.get("evidence")
            if evidence is not None:
                self._relative_file(evidence, item, "child evidence")
            reason = self._nullable_str(entry, "reason", item)
            if status in {"UNKNOWN", "BLOCKED"} and not reason:
                self.add(
                    "child.reason",
                    item,
                    "an UNKNOWN or BLOCKED child run needs a reason",
                )
    def _validate_comparisons(self, value: Any) -> None:
        location = "run.json.comparisons"
        if not isinstance(value, list):
            self.add("schema.type", location, "'comparisons' must be a list")
            return
        seen: set[str] = set()
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "comparison must be an object")
                continue
            self._need_keys(
                entry, ("id", "runs", "fixed", "varied", "metric_ids", "evidence"), item
            )
            comp_id = self._need_str(entry, "id", item)
            if comp_id is not None:
                if comp_id in seen:
                    self.add("schema.duplicate", item, f"duplicate comparison id {comp_id!r}")
                seen.add(comp_id)
            runs = self._strings(entry.get("runs"), item, "runs")
            if len(runs) < 2:
                self.add("comparison.runs", item, "a comparison needs at least two runs")
            known_runs = {self.run.get("run_id")} | self.child_ids
            for run_id in runs:
                if run_id not in known_runs:
                    self.add(
                        "comparison.dangling",
                        item,
                        f"run id {run_id!r} is neither this run nor a declared child",
                    )
            self._strings(entry.get("fixed"), item, "fixed")
            self._strings(entry.get("varied"), item, "varied")
            metric_ids = self._strings(entry.get("metric_ids"), item, "metric_ids")
            for metric_id in metric_ids:
                if metric_id not in self.metric_ids:
                    self.add("comparison.dangling", item, f"unknown metric id {metric_id!r}")
            evidence = self._strings(entry.get("evidence"), item, "evidence")
            for raw in evidence:
                self._relative_file(raw, item, "comparison evidence")
    def _validate_declared(self, value: Any) -> None:
        location = "run.json.gates_declared"
        names = self._strings(value, location, "gates_declared")
        for name in names:
            if name not in self.contract.gates:
                self.add("gate.unknown", location, f"unknown gate id {name!r}")
        if len(names) != len(set(names)):
            self.add("schema.duplicate", location, "gates_declared repeats a gate")
        self.declared = set(names)
    def _validate_provenance(self, value: Any) -> None:
        loc = "run.json.input_provenance"
        if not isinstance(value, list):
            self.add("schema.type", loc, "'input_provenance' must be a list")
            return
        for idx, entry in enumerate(value):
            item = f"{loc}[{idx}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "provenance entry must be an object")
                continue
            self._need_keys(entry, ("parameter", "tier", "source", "sensitivity"), item)
            self._need_str(entry, "parameter", item)
            self._need_str(entry, "source", item)
            if entry.get("tier") not in {"A", "B", "C"}:
                self.add("schema.enum", item, "tier must be 'A', 'B', or 'C'")
            if entry.get("sensitivity") not in {"low", "medium", "high"}:
                self.add("schema.enum", item, "sensitivity must be 'low', 'medium', or 'high'")
            ev = entry.get("sensitivity_evidence")
            if ev is not None:
                if not isinstance(ev, str) or not ev.strip():
                    self.add("schema.type", item, "sensitivity_evidence must be a non-empty string or null")
                else:
                    self._relative_file(ev, item, "sensitivity evidence")
            dp = entry.get("dimensionless_proof")
            if entry.get("tier") == "C":
                if not isinstance(dp, str) or not dp.strip():
                    self.add("provenance.c-missing-proof", item, "Class-C input requires a non-empty dimensionless_proof")
            elif dp is not None and (not isinstance(dp, str) or not dp.strip()):
                self.add("schema.type", item, "dimensionless_proof must be a non-empty string or null")
