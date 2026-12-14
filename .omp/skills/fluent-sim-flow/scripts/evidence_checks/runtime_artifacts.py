"""Outputs, events, resource_status, inputs, and closure checks for Validator."""
from __future__ import annotations
import hashlib, json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from gate_table import EVENT_PHASES, EVENT_STATUSES, PROCESS_ROLES, PROBE_RESULTS, RESOURCE_ABORT_METRICS, RESOURCE_DECISIONS, RESOURCE_LAYERS
from evidence_checks import _is_absolute_path, _parse_utc, _reject_constant
from evidence_checks.numbers import _is_int, _is_number
from evidence_checks.outputs import OutputsCheck

class _RuntimeArtifactsMixin:
    def validate_outputs(self) -> None:
        self.outputs, self.figures = OutputsCheck(
            add=self.add,
            read_json=self._read_json,
            need_keys=self._need_keys,
            need_str=self._need_str,
            need_bool=self._need_bool,
            need_utc=self._need_utc,
            strings=self._strings,
            relative_file=self._relative_file,
            check_source_ref=self._check_source_ref,
        ).validate(contract_revision=self.contract_revision, metric_ids=self.metric_ids)

    def validate_events(self) -> None:
        path = self._artifact_path("events.jsonl")
        location = "events.jsonl"
        if not path.is_file():
            self.add("file.missing", location, "events.jsonl is required")
            return
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            self.add("file.read", location, f"cannot read events.jsonl: {exc}")
            return
        lines = [line for line in text.splitlines() if line.strip()]
        if not lines:
            self.add("events.empty", location, "events.jsonl has no events")
            return
        seen: set[int] = set()
        previous = 0
        previous_utc: datetime | None = None
        for line_no, line in enumerate(lines, start=1):
            item = f"{location}:{line_no}"
            try:
                event = json.loads(line, parse_constant=_reject_constant)
            except (json.JSONDecodeError, ValueError) as exc:
                self.add("events.json", item, f"invalid JSON: {exc}")
                continue
            if not isinstance(event, dict):
                self.add("events.json", item, "event must be an object")
                continue
            stamp = self._need_utc(event, "utc", item)
            if stamp is not None:
                if previous_utc is not None and stamp < previous_utc:
                    self.add(
                        "events.order",
                        item,
                        "event utc must not decrease as seq increases",
                    )
                previous_utc = stamp
            seq = self._need_int(event, "seq", item, minimum=1)
            if seq is not None:
                if seq <= previous:
                    self.add("events.seq", item, "seq must be strictly increasing")
                if seq in seen:
                    self.add("events.seq", item, f"duplicate seq {seq}")
                previous = max(previous, seq)
            if event.get("phase") not in EVENT_PHASES:
                self.add("events.phase", item, f"phase must be one of {sorted(EVENT_PHASES)}")
            self._need_str(event, "action", item)
            mutating = self._need_bool(event, "mutating", item)
            status = event.get("status")
            if status not in EVENT_STATUSES:
                self.add("events.status", item, f"status must be one of {sorted(EVENT_STATUSES)}")
            retry_of = event.get("retry_of")
            if retry_of is not None:
                if not _is_int(retry_of) or retry_of <= 0:
                    self.add("events.retry", item, "retry_of must be an earlier seq")
                elif retry_of not in seen:
                    self.add("events.retry", item, f"retry_of {retry_of} does not exist")
            if mutating and status == "success":
                for key in ("target", "before", "after", "reason", "readback"):
                    value = event.get(key)
                    if not isinstance(value, str) or not value.strip():
                        self.add(
                            "events.mutation-record",
                            item,
                            f"a successful mutating event needs {key}",
                        )
            checkpoint = event.get("checkpoint")
            if isinstance(checkpoint, str) and checkpoint.strip():
                self._relative_file(checkpoint, item, "event checkpoint")
            if seq is not None:
                seen.add(seq)

    def validate_resource_status(self) -> None:
        path = self._artifact_path("resource_status.json")
        if not path.is_file():
            return
        data = self._read_json("resource_status.json")
        if not isinstance(data, dict):
            return
        location = "resource_status.json"
        if data.get("layer") not in RESOURCE_LAYERS:
            self.add("schema.enum", location, f"layer must be one of {sorted(RESOURCE_LAYERS)}")
        if data.get("decision") not in RESOURCE_DECISIONS:
            self.add(
                "schema.enum",
                location,
                f"decision must be one of {sorted(RESOURCE_DECISIONS)}",
            )
        probe = data.get("probe")
        if not isinstance(probe, dict):
            self.add("schema.type", location, "'probe' must be an object")
        elif probe.get("result") not in PROBE_RESULTS:
            self.add(
                "schema.enum",
                f"{location}.probe",
                f"result must be one of {sorted(PROBE_RESULTS)}",
            )
        if "observed_utc" in data:
            self._need_utc(data, "observed_utc", location)
        processes = data.get("processes")
        if not isinstance(processes, list):
            self.add("schema.type", location, "'processes' must be a list")
        else:
            for index, process in enumerate(processes):
                item = f"{location}.processes[{index}]"
                if not isinstance(process, dict):
                    self.add("schema.type", item, "process must be an object")
                    continue
                if process.get("role") not in PROCESS_ROLES:
                    self.add("schema.enum", item, f"role must be one of {sorted(PROCESS_ROLES)}")
                self._need_bool(process, "owned", item)
        licenses = data.get("licenses")
        if licenses is not None and not isinstance(licenses, list):
            self.add("schema.type", location, "'licenses' must be a list")
        host = data.get("host")
        if isinstance(host, dict):
            for key, value in host.items():
                if value is not None and not _is_number(value):
                    self.add(
                        "schema.type",
                        f"{location}.host",
                        f"{key} must be a finite number or null",
                    )

    def check_inputs(self) -> None:
        for index, entry in enumerate(self.inputs):
            item = f"run.json.inputs[{index}]"
            raw_path = entry.get("path")
            if not isinstance(raw_path, str) or not _is_absolute_path(raw_path):
                continue
            path = Path(raw_path)
            if not path.is_file():
                self.add("input.missing", item, f"input does not exist: {raw_path!r}")
                continue
            stat = path.stat()
            size = entry.get("size")
            if not _is_int(size):
                self.add(
                    "input.size",
                    item,
                    "recorded size is unknown; record metadata before claiming Inputs",
                )
            elif stat.st_size != size:
                self.add(
                    "input.size",
                    item,
                    f"size changed: recorded {size}, found {stat.st_size}",
                )
            recorded_mtime = _parse_utc(entry.get("mtime_utc"))
            if recorded_mtime is None:
                self.add(
                    "input.mtime",
                    item,
                    "recorded mtime is not an ISO-8601 timestamp; record metadata "
                    "before claiming Inputs",
                )
            else:
                actual_mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                if abs((actual_mtime - recorded_mtime).total_seconds()) > 1.0:
                    self.add(
                        "input.mtime",
                        item,
                        f"mtime changed: recorded {entry.get('mtime_utc')}, "
                        f"found {actual_mtime.isoformat()}",
                    )
            digest = entry.get("sha256")
            if isinstance(digest, str) and digest:
                actual = hashlib.sha256()
                try:
                    with path.open("rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            actual.update(chunk)
                except OSError as exc:
                    self.add("input.read", item, f"cannot hash input: {exc}")
                    continue
                if actual.hexdigest() != digest.lower():
                    self.add("input.hash", item, "sha256 changed")

    def check_premise_consistency(self) -> None:
        for name, entry in self.gates.items():
            definition = self.contract.gates.get(name)
            if definition is None:
                continue
            verdict = entry.get("verdict")
            if definition.premise_id == "always":
                if verdict == "N/A":
                    self.add(
                        "premise.verdict",
                        f"gates.json:{name}",
                        "a core gate is always applicable and cannot be N/A",
                    )
                continue
            value = self.premises.get(definition.premise_id)
            if value is False and verdict != "N/A":
                self.add(
                    "premise.verdict",
                    f"gates.json:{name}",
                    f"premise {definition.premise_id!r} is false, so the verdict must be N/A",
                )
            if value is True and verdict == "N/A":
                self.add(
                    "premise.verdict",
                    f"gates.json:{name}",
                    f"premise {definition.premise_id!r} is true, so N/A contradicts run.json",
                )
            if value is None and verdict in {"PASS", "EVIDENCE-COMPLETE"}:
                self.add(
                    "premise.verdict",
                    f"gates.json:{name}",
                    f"an undetermined premise cannot support {verdict}",
                )

    def check_dependency_consistency(self) -> None:
        """Upstream FAIL/UNKNOWN/BLOCKED/MISSING blocks a downstream positive verdict."""
        for name, entry in self.gates.items():
            if entry.get("verdict") not in {"PASS", "EVIDENCE-COMPLETE"}:
                continue
            for upstream in sorted(self.contract.upstream(name)):
                if upstream not in self.declared:
                    continue
                upstream_entry = self.gates.get(upstream)
                verdict = (
                    str(upstream_entry.get("verdict")) if upstream_entry else "MISSING"
                )
                if upstream_entry is None or verdict in {"FAIL", "UNKNOWN", "BLOCKED"}:
                    self.add(
                        "gate.dependency",
                        f"gates.json:{name}",
                        f"{name} is {entry.get('verdict')} while upstream {upstream} is {verdict}; "
                        "upstream failure blocks dependent claims, and peers never "
                        "carry each other",
                    )

    def closure(self) -> dict[str, Any]:
        open_gates: list[dict[str, str]] = []
        for name in sorted(self.declared):
            entry = self.gates.get(name)
            if entry is None:
                open_gates.append({"name": name, "verdict": "MISSING"})
                continue
            verdict = str(entry.get("verdict"))
            if verdict not in {"PASS", "N/A"}:
                open_gates.append({"name": name, "verdict": verdict})
        delivery_entry = self.gates.get("delivery")
        delivery = delivery_entry.get("verdict") if isinstance(delivery_entry, dict) else None
        closed = not open_gates and delivery == "PASS"
        return {
            "closed": closed,
            "delivery": delivery,
            "open_gates": open_gates,
            "gates": [
                {"name": name, "verdict": (self.gates.get(name) or {}).get("verdict")}
                for name in sorted(self.declared)
            ],
        }
