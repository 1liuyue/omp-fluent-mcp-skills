"""Gate verdict, review trail, and domain claim checks for Validator."""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any
from gate_table import INSPECTION_METHODS, STATUSES
from evidence_checks import GATE_EVIDENCE_HINTS, _reject_constant
from evidence_checks.conservation import ConservationCheck
from evidence_checks.convergence import SOLVE_OUTCOMES
from evidence_checks.field_comparison import declaration_gaps
from evidence_checks.grid_series import grid_series_gaps, quantitative_claims
from evidence_checks.mesh_wall import MeshWallCheck
from evidence_checks.numbers import _is_int, _is_number
from evidence_checks.setup_plausibility import decisions_from_reviews, pre_solve_disposition
class _GatesMixin:
    def validate_gates(self) -> None:
        data = self._read_json("gates.json")
        if not isinstance(data, dict):
            return
        self._need_keys(data, ("contract_revision", "gates"), "gates.json")
        revision = data.get("contract_revision")
        if _is_int(revision) and self.contract_revision is not None:
            if revision != self.contract_revision:
                self.add(
                    "contract.revision",
                    "gates.json",
                    f"contract_revision {revision} != run.json {self.contract_revision}",
                )
        entries = data.get("gates")
        if not isinstance(entries, list):
            self.add("schema.type", "gates.json", "'gates' must be a list")
            return
        seen: set[str] = set()
        for index, entry in enumerate(entries):
            item = f"gates.json.gates[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "gate entry must be an object")
                continue
            name = self._need_str(entry, "name", item)
            if name is not None:
                if name in seen:
                    self.add("schema.duplicate", item, f"duplicate gate verdict {name!r}")
                seen.add(name)
                self.gates[name] = entry
                if name not in self.contract.gates:
                    self.add("gate.unknown", item, f"unknown gate id {name!r}")
            self._need_str(entry, "premise", item)
            criterion_ids = self._strings(entry.get("criterion_ids"), item, "criterion_ids")
            criteria = self.run.get("criteria") or []
            known_criteria = {
                criterion.get("id")
                for criterion in criteria
                if isinstance(criterion, dict)
            }
            for criterion_id in criterion_ids:
                if criterion_id not in known_criteria:
                    self.add(
                        "gate.criterion-dangling",
                        item,
                        f"criterion id {criterion_id!r} is not in run.json.criteria",
                    )
            verdict = entry.get("verdict")
            if verdict not in self.contract.verdicts:
                self.add(
                    "gate.verdict",
                    item,
                    f"verdict must be one of {list(self.contract.verdicts)}",
                )
            reason = self._need_str(entry, "reason", item, allow_empty=True)
            observed = entry.get("observed")
            if not isinstance(observed, dict):
                self.add("schema.type", item, "'observed' must be an object")
            else:
                self._need_keys(observed, ("value", "units", "window"), item)
                if observed.get("value") is not None and not _is_number(observed.get("value")):
                    self.add("schema.type", item, "'observed.value' must be a finite number or null")
                self._need_str(observed, "units", item, allow_empty=True)
                self._need_str(observed, "window", item, allow_empty=True)
            evidence = self._strings(entry.get("evidence"), item, "evidence")
            for raw in evidence:
                self._relative_file(raw, item, "gate evidence")
            evaluated = self._need_utc(entry, "evaluated_utc", item)
            if (
                evaluated is not None
                and self.created is not None
                and evaluated < self.created
            ):
                self.add(
                    "time.order",
                    item,
                    "evaluated_utc predates run.json created_utc; stale verdict",
                )
            accepted_by = self._nullable_str(entry, "accepted_by", item)
            consequence = self._nullable_str(entry, "consequence", item)
            if verdict == "FAIL-ACCEPTED":
                if not accepted_by:
                    self.add("gate.acceptance", item, "FAIL-ACCEPTED needs accepted_by")
                if not consequence:
                    self.add("gate.acceptance", item, "FAIL-ACCEPTED needs consequence")
            else:
                if accepted_by is not None:
                    self.add("gate.acceptance", item, "only FAIL-ACCEPTED may set accepted_by")
                if consequence is not None:
                    self.add("gate.acceptance", item, "only FAIL-ACCEPTED may set consequence")
            approver = self._nullable_str(entry, "approver", item)
            approval_method = self._nullable_str(entry, "approval_method", item)
            if verdict == "PASS":
                if not approver:
                    self.add("gate.approver", item, "PASS needs a named approver")
                if approval_method not in INSPECTION_METHODS or approval_method == "receipt-only":
                    self.add(
                        "gate.approver",
                        item,
                        "PASS needs an approval_method in "
                        f"{sorted(INSPECTION_METHODS - {'receipt-only'})}",
                    )
            else:
                if approver is not None:
                    self.add("gate.approver", item, "only PASS may set approver")
                if approval_method is not None:
                    self.add("gate.approver", item, "only PASS may set approval_method")
            if verdict in {"PASS", "EVIDENCE-COMPLETE", "FAIL", "FAIL-ACCEPTED"} and not evidence:
                self.add("gate.evidence", item, f"{verdict} needs at least one evidence path")
            if verdict in {"UNKNOWN", "N/A", "BLOCKED"} and not reason:
                self.add("gate.reason", item, f"{verdict} needs a reason")
            self._check_gate_specifics(name, entry, item)

        if self.declared:
            missing = sorted(self.declared - seen)
            extra = sorted(seen - self.declared)
            if missing:
                self.add(
                    "gate.undeclared-missing",
                    "gates.json",
                    f"declared gates without a verdict: {missing}",
                )
            if extra:
                self.add(
                    "gate.undeclared-extra",
                    "gates.json",
                    f"verdicts for gates not declared in run.json: {extra}",
                )
        self._check_review_trail()

    def _check_gate_specifics(self, name: str | None, entry: dict[str, Any], item: str) -> None:
        verdict = entry.get("verdict")
        if name is None or verdict not in {"PASS", "EVIDENCE-COMPLETE"}:
            return
        signed = verdict == "PASS"
        evidence = self._strings(entry.get("evidence"), item, "evidence")
        normalized = {self._norm_path(raw) for raw in evidence}
        hint = GATE_EVIDENCE_HINTS.get(name)
        if hint is not None and hint not in normalized:
            self.add(
                "gate.evidence-artifact",
                item,
                f"{verdict} for {name} must cite {hint}",
            )
        if name == "conservation":
            if not entry.get("criterion_ids"):
                self.add("gate.criterion", item, f"Conservation {verdict} needs criterion ids")
            ConservationCheck(add=self.add, relative_file=self._relative_file,
                              load_json=self._load_json_rel, strings=self._strings).check(
                item, evidence, entry.get("criterion_ids"), signed=signed,
                criteria=self.criteria, hint=hint, normalize=self._norm_path,
            )
        if name == "environment":
            self._check_environment_pass(item)
        if name == "resource_capacity" and self.resource_abort_count == 0:
            self.add(
                "gate.resource-abort",
                item,
                "Resource capacity PASS needs at least one positive memory, commit, "
                "or disk abort threshold with units and an action",
            )
        if name == "delivery":
            status = self.run.get("status")
            conclusion = self.run.get("conclusion_level")
            if signed and status not in {"delivered", "verified"}:
                self.add(
                    "gate.delivery",
                    item,
                    "Delivery PASS requires status 'delivered' or 'verified'",
                )
            if signed and conclusion not in {"verified", "documented"}:
                self.add(
                    "gate.delivery",
                    item,
                    "Delivery PASS requires conclusion_level 'verified' or 'documented'",
                )
        if name == "figure_table_integrity" and signed:
            checked = 0
            for figure in self.figures:
                if figure.get("inspected") is not True:
                    self.add(
                        "gate.figure",
                        item,
                        f"figure {figure.get('path')!r} is not inspected",
                    )
                else:
                    checked += 1
            for output in self.outputs:
                if output.get("kind") == "table":
                    if output.get("inspected") is not True:
                        self.add(
                            "gate.figure",
                            item,
                            f"table {output.get('path')!r} is not inspected",
                        )
                    else:
                        checked += 1
            needed = {
                "xy": {"variable": "a declared y quantity"},
                "mesh": {"view": "a declared view"},
            }
            for index, figure in enumerate(self.figures):
                kind = figure.get("kind")
                if kind not in {"contour", "vector", "mesh", "stack", "xy"}:
                    continue  # published figures without kind predate this contract
                where = f"outputs.json.figures[{index}].kind"
                if not str(figure.get("selection") or "").strip():
                    self.add("gate.figure.kind", where, f"{kind} needs a declared selection")
                fields = dict(needed.get(kind, {"units": "units or a dimensionless definition",
                                                "location": "a valid location"}))
                for key, reason in fields.items():
                    value = figure.get(key)
                    if not str(value or "").strip() or (
                        key == "location" and value not in {"face", "node", "cell", "mixed", "volume"}
                    ):
                        self.add("gate.figure.kind", where, f"{kind} needs {reason}")
            if checked == 0:
                self.add(
                    "gate.figure",
                    item,
                    "Figure/table PASS needs at least one inspected figure or table",
                )
        if name == "reference_consistency" and not self.reference_ids:
            self.add(
                "gate.reference",
                item,
                "Reference consistency PASS needs a non-empty reference registry",
            )
        if name == "mesh":
            self._check_mesh_pass(item, evidence)
        if name == "wall_resolution":
            self._check_wall_resolution_pass(item, evidence)
        if name == "convergence":
            self._check_convergence_claim(item, evidence)
        if name == "reference_consistency":
            self._check_reference_artifacts(item, evidence)
        if name == "grid_independence":
            self._check_grid_claim(item)
        if name == "delivery":
            self._check_quantitative_delivery(item)

    def _check_environment_pass(self, item: str) -> None:
        self._env_checker().check_environment_pass(
            item,
            run=self.run,
            adapter_inventory=self.adapter_inventory,
            has_live_adapter=self.has_live_adapter,
            is_live_mode=self._is_live_mode(),
        )

    def _is_live_mode(self) -> bool:
        """A solving mode necessarily runs a solver: resume, fresh-solve, or a
        study with such a child."""
        if self.mode in {"resume", "fresh-solve"}:
            return True
        return self.mode == "study" and bool(self.child_modes & {"resume", "fresh-solve"})

    def _requires_review_trail(self) -> bool:
        """Formal writes and a study that contains them. audit and post-only do not."""
        write_modes = {"setup", "mesh", "resume", "fresh-solve"}
        if self.mode in write_modes:
            return True
        return self.mode == "study" and bool(self.child_modes & write_modes)

    def _claims_closure(self) -> bool:
        if self.run.get("status") in {"verified", "delivered"}:
            return True
        if self.run.get("conclusion_level") == "verified":
            return True
        delivery = self.gates.get("delivery")
        return isinstance(delivery, dict) and delivery.get("verdict") == "PASS"

    def _check_review_trail(self) -> None:
        if not self._requires_review_trail() or not self._claims_closure():
            return
        location = "reviews/decision_audit_trail.md"
        path = self.run_dir / "reviews" / "decision_audit_trail.md"
        if not path.is_file():
            self.add(
                "review.trail-missing",
                location,
                "write-mode closure requires reviews/decision_audit_trail.md "
                "from review_archive.py summarize; only cfd-runner may have written Fluent",
            )
            return
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            self.add("review.trail-missing", location, f"cannot read the decision audit trail: {exc}")
            return
        if not text.strip():
            self.add(
                "review.trail-empty",
                location,
                "reviews/decision_audit_trail.md is empty",
            )
            return
        if "cfd-runner" not in text:
            self.add(
                "review.trail-writer",
                location,
                "the decision audit trail must name cfd-runner; that role holds the Fluent write",
            )

    def _load_json_rel(self, raw: str) -> Any | None:
        """Parse a run-relative JSON file already known to exist; None on error."""
        try:
            text = (self.run_dir / Path(raw.replace("\\", "/"))).read_text(encoding="utf-8")
            return json.loads(text, parse_constant=_reject_constant)
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    def _check_source_ref(self, raw: Any, location: str, label: str) -> None:
        """A source reference is a run-relative file or an explicit input:<role>."""
        if isinstance(raw, str) and raw.startswith("input:"):
            role = raw[len("input:"):].strip()
            roles = {
                entry.get("role") for entry in self.inputs if isinstance(entry, dict)
            }
            if not role or role not in roles:
                self.add(
                    "source.input-ref",
                    location,
                    f"{label} {raw!r} must name a declared input role as input:<role>",
                )
            return
        self._relative_file(raw, location, label)

    def _cited_object(self, item: str, evidence: list[str], hint: str, code: str):
        target = next(
            (raw for raw in evidence if self._norm_path(raw) == hint),
            None,
        )
        if target is None:
            return None
        payload = self._load_json_rel(target)
        if not isinstance(payload, dict):
            if payload is not None:
                self.add(code, item, f"{hint} must be an object")
            return None
        return payload

    def _check_mesh_pass(self, item: str, evidence: list[str]) -> None:
        """Require a complete sizing readback. Do not judge the sizes."""
        MeshWallCheck(add=self.add, cited_object=self._cited_object).check_mesh_pass(
            item, evidence, GATE_EVIDENCE_HINTS["mesh"]
        )

    def _check_wall_resolution_pass(self, item: str, evidence: list[str]) -> None:
        """Require per-zone coverage. Do not judge the y+ range."""
        MeshWallCheck(add=self.add, cited_object=self._cited_object).check_wall_resolution_pass(
            item, evidence, GATE_EVIDENCE_HINTS["wall_resolution"]
        )

    def _check_convergence_claim(self, item: str, evidence: list[str]) -> None:
        hint = GATE_EVIDENCE_HINTS["convergence"]
        cited = {self._norm_path(raw) for raw in evidence}
        if hint in cited:
            payload = self._cited_object(item, evidence, hint, "convergence.evidence")
        else:
            payload = self._load_json_rel(hint)
        if not isinstance(payload, dict) or "solve_outcome" not in payload:
            self.add(
                "convergence.solve-outcome",
                item,
                "derived/convergence_check.json is missing solve_outcome",
            )
            return
        outcome = payload.get("solve_outcome")
        if outcome not in SOLVE_OUTCOMES:
            self.add(
                "convergence.solve-outcome",
                item,
                f"illegal solve_outcome {outcome!r}",
            )
            return
        if outcome != "converged":
            self.add(
                "convergence.solve-outcome",
                item,
                f"{outcome} cannot support EVIDENCE-COMPLETE or PASS",
            )

    def _check_reference_artifacts(self, item: str, evidence: list[str]) -> None:
        cited = {self._norm_path(raw) for raw in evidence}
        cross = "derived/reference_crosscheck.json"
        field = "derived/field_comparison.json"
        if cross not in cited and field not in cited:
            self.add(
                "reference.comparison",
                item,
                "a quoted reference or field error needs derived/reference_crosscheck.json "
                "or derived/field_comparison.json",
            )
            return
        if field not in cited:
            return
        payload = self._load_json_rel(field)
        gaps = declaration_gaps(payload)
        if gaps:
            self.add(
                "reference.declaration",
                item,
                "field comparison missing " + ", ".join(gaps),
            )

    def _quantitative(self) -> list[dict[str, Any]]:
        return quantitative_claims(self.run.get("quantitative_claims"))

    def _grid_gaps(self) -> list[str]:
        claims = self._quantitative()
        if not claims:
            return []
        return grid_series_gaps(claims, self._load_json_rel("derived/grid_series.json"))

    def _check_grid_claim(self, item: str) -> None:
        gaps = self._grid_gaps()
        if not self._quantitative():
            gaps = grid_series_gaps(
                [{"kind": "drag", "metric_id": "grid-declared"}],
                self._load_json_rel("derived/grid_series.json"),
            )
            gaps = [gap for gap in gaps if not gap.startswith("target change")]
        if gaps:
            self.add("grid.series", item, "; ".join(gaps))

    def _check_quantitative_delivery(self, item: str) -> None:
        gaps = self._grid_gaps()
        if gaps:
            self.add(
                "delivery.grid-series",
                item,
                "drag, separation or heat-load delivery needs a mesh series with recorded "
                "target changes: " + "; ".join(gaps),
            )
        for idx, entry in enumerate(self.run.get("input_provenance") or []):
            if (
                isinstance(entry, dict)
                and entry.get("tier") == "C"
                and entry.get("sensitivity") == "high"
                and not entry.get("sensitivity_evidence")
            ):
                param = entry.get("parameter") or f"#{idx}"
                self.add(
                    "provenance.c-high-unverified",
                    item,
                    f"Class-C high-sensitivity input {param!r} requires sensitivity_evidence before Delivery PASS",
                )

    def _check_setup_authorization(self) -> None:
        required = (
            self.mode == "fresh-solve"
            and self.run.get("status") in {"executing", "verified", "delivered"}
        )
        relative = "derived/setup_plausibility.json"
        path = self.run_dir / "derived" / "setup_plausibility.json"
        if not path.is_file():
            if required:
                self.add(
                    "setup.missing",
                    relative,
                    "a fresh-solve that has started needs setup_plausibility.json before iteration",
                )
            return
        payload = self._load_json_rel(relative)
        if not isinstance(payload, dict):
            self.add("setup.missing", relative, "setup_plausibility.json must be an object")
            return
        observed: dict[str, Any] = {}
        for finding in payload.get("findings") or []:
            if isinstance(finding, dict) and finding.get("variable"):
                observed[str(finding["variable"])] = finding.get("observed")
        before = dict(observed)
        disposition = pre_solve_disposition(payload, decisions_from_reviews(self.run_dir), observed)
        if disposition["observed"] != before:
            self.add("setup.mutated", relative, "plausibility check must not change read-back values")
        if not disposition["allowed"]:
            self.add(
                "setup.decision",
                relative,
                "major plausibility findings need an approved or escalated-to-human decision; "
                "values stay unchanged: " + ", ".join(disposition["uncovered"]),
            )
