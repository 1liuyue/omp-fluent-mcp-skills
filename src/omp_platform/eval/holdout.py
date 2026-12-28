"""Read-only, externally pinned registration, prediction and reveal for CFD cases."""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from ..verdicts import Verdict
from .instruments import Digest, Instrument, Key, PitotSplit, Positive, _Strict, _unique, definition_sha256


Units = {
    "pressure_drop": "Pa", "split": "1", "velocity": "m/s", "skin_friction": "1",
    "pressure_coefficient": "1", "mass_flow": "kg/s",
}


class _Measurement(_Strict):
    """An ordered list covers both ends of a drop or every port used by a split."""

    unit: Key | Literal["m/s", "kg/s"]
    definition_sha256: Digest
    station_sha256s: list[Digest] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_stations(self):
        _unique(self.station_sha256s, "duplicate_measurement_station")
        return self


class Target(_Measurement):
    quantity: Key
    absolute_tolerance: Positive

    @model_validator(mode="after")
    def unit_match(self):
        if Units.get(self.quantity) != self.unit:
            raise ValueError("measurement_unit_mismatch")
        if self.quantity in ("pressure_drop", "split") and len(self.station_sha256s) < 2:
            raise ValueError("incomplete_port_measurement")
        return self


class Source(_Strict):
    family: Key
    protocol_sha256: Digest
    gaps: list[Key]
    excluded_input_station_sha256s: list[Digest] = Field(default_factory=list)


class Registration(_Strict):
    source: Key
    reference_sha256: Digest
    targets: dict[Key, Target] = Field(min_length=1)
    instrument: Instrument | None = None

    def check_instrument(self, protocol, inputs):
        if self.instrument is None:
            return
        if inputs.intersection(self.instrument.stations()):
            raise ValueError("input_station_used_for_validation")
        expected = self.instrument.targets()
        if expected.keys() != self.targets.keys():
            raise ValueError("incomplete_instrument_targets")
        for name, (quantity, stations) in expected.items():
            point = self.targets[name]
            if (point.quantity != quantity or point.station_sha256s != stations
                    or point.definition_sha256 != definition_sha256(self.instrument, name, protocol)):
                raise ValueError("instrument_definition_mismatch")

    @model_validator(mode="after")
    def unique_points(self):
        _unique([t.definition_sha256 for t in self.targets.values()], "duplicate_measurement")
        return self


class Case(_Strict):
    family: Key
    role: Literal["development", "regression", "blind", "delivery"]
    problem_sha256: Digest
    registration: Registration | None = None
    input_station_sha256s: list[Digest] | None = None


class Plan(_Strict):
    sources: dict[Key, Source]
    cases: dict[Key, Case]
    min_cases: int = Field(gt=0)
    min_families: int = Field(gt=0)
    min_experiments: int = Field(gt=0)

    @model_validator(mode="after")
    def check_registration(self):
        _unique([c.problem_sha256 for c in self.cases.values()], "duplicate_problem")
        _unique([s.protocol_sha256 for s in self.sources.values()], "duplicate_source")
        # Shared experimental data may enter through another operating point or a regression fit.
        inputs = set()
        for source in self.sources.values():
            _unique(source.excluded_input_station_sha256s, "duplicate_source_input_station")
            inputs.update(source.excluded_input_station_sha256s)
        has_blind = any(case.role == "blind" for case in self.cases.values())
        for case in self.cases.values():
            if has_blind and case.input_station_sha256s is None:
                raise ValueError("missing_station_partition")
            stations = case.input_station_sha256s or []
            _unique(stations, "duplicate_input_station")
            inputs.update(stations)
        refs = []
        for case in self.cases.values():
            reg = case.registration
            if case.role != "blind":
                if reg is not None:
                    raise ValueError("registration_on_known_case")
                continue
            if not reg or reg.source not in self.sources:
                raise ValueError("missing_registration")
            source = self.sources[reg.source]
            if source.gaps or source.family != case.family:
                raise ValueError("unresolved_reference_conditions")
            if any(inputs.intersection(t.station_sha256s) for t in reg.targets.values()):
                raise ValueError("input_station_used_for_validation")
            reg.check_instrument(source.protocol_sha256, inputs)
            refs.append(reg.reference_sha256)
        _unique(refs, "duplicate_reference")
        return self


class Attempt(_Strict):
    case: Key
    number: int = Field(gt=0)
    receipt_sha256: Digest
    failure: Key | None = None
    predictions: dict[Key, float] | None = None
    probe_pressures_pa: dict[Digest, float] | None = None

    @model_validator(mode="after")
    def require_result(self):
        if self.failure is not None and self.probe_pressures_pa is not None:
            raise ValueError("failed_attempt_with_samples")
        if (self.failure is None) == (self.predictions is None):
            raise ValueError("require_failure_or_predictions")
        return self


class Ledger(_Strict):
    plan_sha256: Digest
    attempts: list[Attempt]


class Retests(_Strict):
    first_ledger_sha256: Digest
    attempts: list[Attempt] = Field(min_length=1)


class Observation(_Measurement):
    value: float
    reported_absolute_error: Positive


class Reference(_Strict):
    problem_sha256: Digest
    observations: dict[Key, Observation] = Field(min_length=1)


def _object(pairs):
    _unique([name for name, _ in pairs], "duplicate_json_key")
    return dict(pairs)


def _bound(path, digest, model):
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("file_does_not_match_external_pin")
    return model.model_validate(json.loads(raw, object_pairs_hook=_object))


def _check_attempts(plan, ledger):
    _unique([item.receipt_sha256 for item in ledger.attempts], "reused_attempt_receipt")
    counts = {}
    for a in ledger.attempts:
        case = plan.cases.get(a.case)
        if not case or case.role != "blind" or a.number != counts.get(a.case, 0) + 1:
            raise ValueError("unregistered_or_unordered_attempt")
        if a.predictions is not None:
            if a.predictions.keys() != case.registration.targets.keys():
                raise ValueError("incomplete_predictions")
            instrument = case.registration.instrument
            if instrument is None and a.probe_pressures_pa is not None:
                raise ValueError("unregistered_instrument")
            if instrument is not None:
                reduced = instrument.reduce(a.probe_pressures_pa)
                if reduced != a.predictions:
                    raise ValueError("prediction_disagrees_with_probes")
            for key, value in a.predictions.items():
                if case.registration.targets[key].quantity == "split" and not 0 <= value <= 1:
                    raise ValueError("invalid_discharge_fraction")
        counts[a.case] = a.number
    return counts


def _score(attempt, case, ref):
    row = dict(case=attempt.case, number=attempt.number, receipt_sha256=attempt.receipt_sha256)
    if attempt.failure:
        return dict(**row, outcome="failed", failure=attempt.failure)
    if ref is None:
        return dict(**row, outcome="sealed")
    targets = case.registration.targets
    if ref.problem_sha256 != case.problem_sha256 or targets.keys() != ref.observations.keys():
        raise ValueError("different_problem_or_points")
    points = {}
    for name, target in targets.items():
        observed = ref.observations[name]
        if ((observed.definition_sha256, observed.unit) != (target.definition_sha256, target.unit)
                or observed.station_sha256s != target.station_sha256s
                or target.quantity == "split" and not 0 <= observed.value <= 1):
            raise ValueError("incompatible_observation")
        error = abs(attempt.predictions[name] - observed.value)
        if not math.isfinite(error):
            raise ValueError("nonfinite_error")
        points[name] = dict(absolute_error=error, unit=target.unit,
                            within_tolerance=error <= target.absolute_tolerance,
                            within_reported_error=error <= observed.reported_absolute_error)
    instrument = case.registration.instrument
    if isinstance(instrument, PitotSplit):
        instrument.check_published([o.value for o in ref.observations.values()])
    ok = all(p["within_tolerance"] for p in points.values())
    return dict(**row, outcome="within_tolerance" if ok else "outside_tolerance", points=points)


def assess_holdout(plan_file, plan_sha256, *, ledger_file=None, ledger_sha256=None, revealed=None,
                   retest_file=None, retest_sha256=None):
    """Validate every frozen prediction before opening any explicitly released measurements.

    External custodians control the pins and publication order. File digests do not
    establish custody, experimental independence or physical acceptance.
    """
    plan = _bound(plan_file, plan_sha256, Plan)
    if (ledger_file is None) != (ledger_sha256 is None):
        raise ValueError("prediction_ledger_requires_external_pin")
    ledger = (_bound(ledger_file, ledger_sha256, Ledger) if ledger_file is not None
              else Ledger(plan_sha256=plan_sha256, attempts=[]))
    if ledger.plan_sha256 != plan_sha256:
        raise ValueError("ledger_for_another_plan")
    counts = _check_attempts(plan, ledger)
    if any(a.number != 1 for a in ledger.attempts):
        raise ValueError("first_ledger_must_exclude_retests")
    if (retest_file is None) != (retest_sha256 is None):
        raise ValueError("retests_require_external_pin")
    registered = {k for k, c in plan.cases.items() if c.role == "blind"}
    if retest_file is not None:
        repeats = _bound(retest_file, retest_sha256, Retests)
        if set(counts) != registered or repeats.first_ledger_sha256 != ledger_sha256:
            raise ValueError("retests_require_original_round")
        ledger = Ledger(plan_sha256=plan_sha256, attempts=ledger.attempts + repeats.attempts)
        _check_attempts(plan, ledger)
    revealed = revealed or {}
    # Do not expose another condition from a shared campaign to an unfinished first round.
    if revealed and (set(counts) != registered or not set(revealed) <= registered):
        raise ValueError("first_round_incomplete_or_unregistered_reveal")
    # A failed attempt counts in the denominator but provides nothing to score.
    # Keep its file sealed until a separately pinned attempt actually predicts.
    predicted = {a.case for a in ledger.attempts if a.predictions is not None}
    refs = {k: _bound(path, plan.cases[k].registration.reference_sha256, Reference)
            for k, path in revealed.items() if k in predicted}
    first, retests = [], []
    for a in ledger.attempts:
        result = _score(a, plan.cases[a.case], refs.get(a.case))
        (first if a.number == 1 else retests).append(result)
    scored = [row for row in first if row["outcome"] in ("within_tolerance", "outside_tolerance")]
    compared = [plan.cases[row["case"]] for row in scored]
    groups = {c.registration.source for c in compared}
    families = {c.family for c in compared}
    within = sum(r["outcome"] == "within_tolerance" for r in first)
    pending = sorted(registered - counts.keys())
    complete = bool(first) and not pending and all(row["outcome"] != "sealed" for row in first)
    coverage = (len(compared) >= plan.min_cases and len(families) >= plan.min_families
                and len(groups) >= plan.min_experiments)
    return dict(scope="experimental_comparison_only", plan_sha256=plan_sha256, ledger_sha256=ledger_sha256,
                retest_sha256=retest_sha256, sources=len(plan.sources), candidate_families=len({s.family for s in plan.sources.values()}),
                roles={role: sum(c.role == role for c in plan.cases.values())
                       for role in ("development", "regression", "blind", "delivery")},
                registered=len(registered), pending=pending, first_round=first, retests=retests,
                first_round_failures=sum(r["outcome"] in ("failed", "outside_tolerance") for r in first),
                compared=len(compared), compared_families=len(families), compared_experiments=len(groups),
                first_round_within_tolerance=within, first_round_fraction=within/len(registered) if complete else None,
                coverage_met=coverage, first_round_finalized=complete, physical_verdict=Verdict.UNKNOWN.value)
