"""Validate one run directory's evidence closure without Fluent or physics judgement."""
from __future__ import annotations
import argparse, json, sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
if __package__ in (None, '') and str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate_table import CONTRACT_REVISION, SCHEMA_VERSION, Contract, ContractError, default_contract
from evidence_checks import _is_absolute_path, _parse_utc, _reject_constant, artifact_path, current_version, evidence_dir
from evidence_checks.gates import _GatesMixin
from evidence_checks.numbers import _is_int
from evidence_checks.run_schema import _RunSchemaMixin
from evidence_checks.runtime_artifacts import _RuntimeArtifactsMixin
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_STRUCTURAL = 2
EXIT_UNCLOSED = 3
EXIT_STALE = 4
class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")
@dataclass(frozen=True)
class Finding:
    code: str
    location: str
    message: str
    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "location": self.location, "message": self.message}
def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
class Validator(_RunSchemaMixin, _GatesMixin, _RuntimeArtifactsMixin):
    """Collect structural findings for one run directory."""
    def __init__(self, run_dir: Path, contract: Contract) -> None:
        self.run_dir = run_dir.resolve()
        self.evidence_dir = evidence_dir(self.run_dir)
        self.current_version = current_version(self.run_dir)
        self.contract = contract
        self.findings: list[Finding] = []
        self.parsed_files: set[Path] = set()
        self.run: dict[str, Any] = {}
        self.mode: str | None = None
        self.premises: dict[str, bool | None] = {}
        self.declared: set[str] = set()
        self.gates: dict[str, dict[str, Any]] = {}
        self.metric_ids: set[str] = set()
        self.criteria: dict[str, dict[str, Any]] = {}
        self.resource_abort_count = 0
        self.reference_ids: set[str] = set()
        self.inputs: list[dict[str, Any]] = []
        self.outputs: list[dict[str, Any]] = []
        self.figures: list[dict[str, Any]] = []
        self.child_ids: set[str] = set()
        self.child_modes: set[str] = set()
        self.adapter_inventory = False
        self.contract_revision: int | None = None
        self.has_live_adapter = False
        self.created: datetime | None = None
    def add(self, code: str, location: str, message: str) -> None:
        self.findings.append(Finding(code, location, message))
    def _artifact_path(self, raw: str) -> Path:
        return artifact_path(self.run_dir, raw)
    def _read_json(self, name: str) -> Any:
        path = self.evidence_dir / name
        if not path.is_file():
            self.add("file.missing", name, f"required file {name!r} is missing")
            return None
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            self.add("file.read", name, f"cannot read {name!r}: {exc}")
            return None
        try:
            return json.loads(text, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            self.add("json.invalid", name, f"invalid JSON: {exc}")
            return None
    def _need_keys(self, mapping: dict[str, Any], keys: tuple[str, ...], location: str) -> None:
        for key in keys:
            if key not in mapping:
                self.add("schema.missing-key", location, f"missing required key {key!r}")
    def _need_str(
        self,
        mapping: dict[str, Any],
        key: str,
        location: str,
        *,
        allow_empty: bool = False,
    ) -> str | None:
        value = mapping.get(key)
        if not isinstance(value, str) or (not allow_empty and not value.strip()):
            self.add("schema.type", location, f"{key!r} must be a non-empty string")
            return None
        return value
    def _need_bool(self, mapping: dict[str, Any], key: str, location: str) -> bool | None:
        value = mapping.get(key)
        if not isinstance(value, bool):
            self.add("schema.type", location, f"{key!r} must be a boolean")
            return None
        return value
    def _need_int(
        self,
        mapping: dict[str, Any],
        key: str,
        location: str,
        *,
        minimum: int | None = None,
    ) -> int | None:
        value = mapping.get(key)
        if not _is_int(value) or (minimum is not None and value < minimum):
            self.add("schema.type", location, f"{key!r} must be an integer >= {minimum}")
            return None
        return value
    def _nullable_str(
        self, mapping: dict[str, Any], key: str, location: str
    ) -> str | None:
        if key not in mapping:
            self.add("schema.missing-key", location, f"missing required key {key!r}")
            return None
        value = mapping[key]
        if value is not None and not isinstance(value, str):
            self.add("schema.type", location, f"{key!r} must be a string or null")
            return None
        return value
    def _need_utc(
        self, mapping: dict[str, Any], key: str, location: str
    ) -> datetime | None:
        """Require an ISO-8601 timestamp with an explicit timezone offset."""
        value = mapping.get(key)
        if key not in mapping:
            self.add("schema.missing-key", location, f"missing required key {key!r}")
            return None
        stamp = _parse_utc(value)
        if stamp is None:
            self.add(
                "time.invalid",
                location,
                f"{key!r} must be ISO-8601 with an explicit timezone offset",
            )
        return stamp
    def _strings(self, value: Any, location: str, label: str) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            self.add("schema.type", location, f"{label} must be a list of strings")
            return []
        return value
    def _relative_file(
        self, raw: Any, location: str, label: str
    ) -> Path | None:
        if not isinstance(raw, str) or not raw.strip():
            self.add("path.invalid", location, f"{label} must be a non-empty relative path")
            return None
        candidate = Path(raw.replace("\\", "/"))
        if candidate.is_absolute() or candidate.drive or candidate.root:
            self.add("path.absolute", location, f"{label} must be relative to the run directory")
            return None
        resolved = self._artifact_path(candidate.as_posix()).resolve()
        if not resolved.is_relative_to(self.run_dir):
            self.add("path.escape", location, f"{label} escapes the run directory: {raw!r}")
            return None
        if not resolved.is_file():
            self.add("path.missing", location, f"{label} does not exist: {raw!r}")
            return None
        if resolved.stat().st_size == 0:
            self.add("path.empty", location, f"{label} is empty: {raw!r}")
            return None
        self._parse_payload(resolved, location)
        return resolved
    def _parse_payload(self, path: Path, location: str) -> None:
        if path in self.parsed_files:
            return
        suffix = path.suffix.lower()
        if suffix not in {".json", ".jsonl"}:
            return
        self.parsed_files.add(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            self.add("file.read", location, f"cannot read evidence {path.name!r}: {exc}")
            return
        try:
            if suffix == ".json":
                json.loads(text, parse_constant=_reject_constant)
            else:
                for line_no, line in enumerate(text.splitlines(), start=1):
                    if line.strip():
                        json.loads(line, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            self.add("evidence.invalid-json", location, f"{path.name} is not valid JSON: {exc}")
    @staticmethod
    def _norm_path(raw: str) -> str:
        return raw.replace("\\", "/").lstrip("./")
    def run_all(self, check_inputs: bool) -> dict[str, Any]:
        self.validate_run()
        if self.findings and self.findings[-1].code in {"contract.stale", "contract.future"}:
            stale = self.findings[-1].code == "contract.stale"
            return self._result("STALE" if stale else "FAIL", EXIT_STALE if stale else EXIT_STRUCTURAL,
                                False, None, ["Evidence rules were not applied to this revision."])
        self.validate_outputs()
        self.validate_resource_status()
        self.validate_gates()
        self._check_setup_authorization()
        self.validate_events()
        if check_inputs:
            self.check_inputs()
        self.check_premise_consistency()
        self.check_dependency_consistency()
        closure = self.closure()
        notes = [
            "validate_run checks evidence closure only; it does not judge CFD physics correctness.",
            "An UNCLOSED result is a usable handover, not a successful verification exit.",
        ]
        if self.run.get("conclusion_level") == "verified" and not closure["closed"]:
            self.add(
                "contract.verified-unclosed",
                "run.json",
                "conclusion_level is 'verified' while declared gates remain open",
            )
        if self.run.get("status") == "verified" and not closure["closed"]:
            self.add(
                "contract.verified-unclosed",
                "run.json",
                "status is 'verified' while declared gates remain open",
            )
        if self.findings:
            status, code = "FAIL", EXIT_STRUCTURAL
        elif not closure["closed"]:
            status, code = "UNCLOSED", EXIT_UNCLOSED
        elif not check_inputs:
            status, code = "UNCLOSED", EXIT_UNCLOSED
            notes.append(
                "inputs were not rechecked with --check-inputs; a closed run without "
                "that recheck never exits 0"
            )
        else:
            status, code = "PASS", EXIT_OK
        return self._result(status, code, check_inputs, closure, notes)
    def _result(self, status: str, code: int, check_inputs: bool,
                closure: Any, notes: list[str]) -> dict[str, Any]:
        return {
            "status": status, "exit_code": code, "run_dir": str(self.run_dir),
            "checked_utc": _utc_now(), "schema_version": SCHEMA_VERSION,
            "contract_revision": CONTRACT_REVISION, "mode": self.mode,
            "inputs_rechecked": check_inputs,
            "structural_problems": [finding.as_dict() for finding in self.findings],
            "closure": closure, "physics_judgement": "not-performed", "notes": notes,
        }
def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
    except ValueError:
        return False
    return True
def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        prog="validate_run.py",
        description="Validate one run directory's evidence closure (no Fluent, no physics judgement).",
    )
    parser.add_argument("run_dir", type=Path, help="run directory containing run.json")
    parser.add_argument(
        "--check-inputs",
        action="store_true",
        help="recheck recorded input size, mtime and sha256 against the files on disk; "
        "without this flag a closed run is reported UNCLOSED and never exits 0",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="write the JSON report here; refused inside the run directory and "
        "refused over an existing file unless --force-report",
    )
    parser.add_argument(
        "--force-report",
        action="store_true",
        help="allow --report to overwrite an existing file",
    )
    args = parser.parse_args(argv)
    if not args.run_dir.is_dir():
        print(f"validate_run.py: not a directory: {args.run_dir}", file=sys.stderr)
        return EXIT_USAGE
    run_dir = args.run_dir.resolve()
    if args.report is None and args.force_report:
        print("validate_run.py: --force-report requires --report", file=sys.stderr)
        return EXIT_USAGE
    if args.report is not None:
        report_path = args.report.resolve()
        if _is_within(report_path, run_dir):
            print(
                "validate_run.py: --report must be outside the run directory; "
                "validation never writes run content",
                file=sys.stderr,
            )
            return EXIT_USAGE
        if report_path.exists() and not args.force_report:
            print(
                "validate_run.py: --report target exists; pass --force-report to overwrite",
                file=sys.stderr,
            )
            return EXIT_USAGE
    try:
        contract = default_contract()
    except ContractError as exc:
        print(f"validate_run.py: package gate contract is invalid: {exc}", file=sys.stderr)
        return EXIT_STRUCTURAL
    result = Validator(run_dir, contract).run_all(args.check_inputs)
    if args.report is not None:
        try:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(
                json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"validate_run.py: cannot write report: {exc}", file=sys.stderr)
            return EXIT_USAGE
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result["exit_code"])
if __name__ == "__main__":
    raise SystemExit(main())
