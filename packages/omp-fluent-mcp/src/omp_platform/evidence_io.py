"""Strict JSON evidence writes confined to an explicit run directory."""
from __future__ import annotations

import contextlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading
from dataclasses import dataclass
from typing import Any, Iterator


class ArtifactCollisionError(ValueError):
    """Structured error raised when one canonical ID claims two artifact identities."""

    error_code = "artifact_collision"

    def __init__(
        self,
        canonical_id: str,
        existing: Any,
        requested: Any,
        message: str | None = None,
    ) -> None:
        self.canonical_id = canonical_id
        self.existing = existing
        self.requested = requested
        self.error = {
            "status": "error",
            "error_code": self.error_code,
            "canonical_id": canonical_id,
            "existing": existing,
            "requested": requested,
            "message": message
            or (
                f"canonical_id {canonical_id!r} is already registered for "
                f"{existing!r}; refusing to reuse it for {requested!r}"
            ),
        }
        super().__init__(self.error["message"])


class CommitIntent:
    """Explicit idempotency contract for one commit against a run's evidence."""

    REPLACE_CURRENT = "replace-current"
    NEW_VERSION = "new-version"
    IDEMPOTENT_KEY = "idempotent-key"
    ALL = frozenset({REPLACE_CURRENT, NEW_VERSION, IDEMPOTENT_KEY})


_RUN_LOCKS: dict[Path, threading.RLock] = {}
_RUN_LOCKS_GUARD = threading.Lock()
_LOCK_DEPTH = threading.local()

try:  # pragma: no cover - platform-specific import
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
try:  # pragma: no cover - platform-specific import
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX
    _msvcrt = None


def run_lock(run_dir: str | Path) -> threading.RLock:
    """Return the process-wide reentrant lock shared by one run's producers."""
    key = Path(run_dir).expanduser().resolve()
    with _RUN_LOCKS_GUARD:
        return _RUN_LOCKS.setdefault(key, threading.RLock())


@contextlib.contextmanager
def exclusive_file_lock(lock_path: str | Path) -> Iterator[None]:
    """Serialize threads and processes through a dedicated lock file."""
    resolved = Path(lock_path).expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with run_lock(resolved):
        depths = getattr(_LOCK_DEPTH, "files", None)
        if depths is None:
            depths = _LOCK_DEPTH.files = {}
        key = str(resolved)
        if depths.get(key):
            depths[key] += 1
            try:
                yield
            finally:
                depths[key] -= 1
            return
        depths[key] = 1
        try:
            with resolved.open("a+b") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                    os.fsync(handle.fileno())
                handle.seek(0)
                if _msvcrt is not None:
                    _msvcrt.locking(handle.fileno(), _msvcrt.LK_LOCK, 1)
                elif _fcntl is not None:
                    _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    handle.seek(0)
                    if _msvcrt is not None:
                        _msvcrt.locking(handle.fileno(), _msvcrt.LK_UNLCK, 1)
                    elif _fcntl is not None:
                        _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
        finally:
            depths[key] -= 1


@contextlib.contextmanager
def _exclusive_run_lock(run_dir: Path) -> Iterator[None]:
    """Serialize producers in different processes through a run-owned lock file.

    Legacy runs have no ``.evidence`` control tree and are read-only to the Store;
    they need no cross-process evidence lock.
    """
    evidence = run_dir / ".evidence"
    if not evidence.is_dir():
        yield
        return
    with exclusive_file_lock(evidence / ".run.lock"):
        yield


@contextlib.contextmanager
def run_transaction(run_dir: str | Path) -> Iterator[None]:
    """Hold one run's manifest/current load-modify-write critical section.

    The in-process lock is reentrant so a Store commit can call RunLayout helpers
    without self-deadlocking; the OS lock is taken only by the outermost frame.
    """
    resolved = Path(run_dir).expanduser().resolve()
    key = str(resolved)
    with run_lock(resolved):
        depths = getattr(_LOCK_DEPTH, "runs", None)
        if depths is None:
            depths = _LOCK_DEPTH.runs = {}
        if depths.get(key):
            depths[key] += 1
            try:
                yield
            finally:
                depths[key] -= 1
            return
        depths[key] = 1
        try:
            with _exclusive_run_lock(resolved):
                yield
        finally:
            depths[key] -= 1


def resolve_run_dir(run_dir: str | Path) -> Path:
    """Resolve an existing run directory and reject filesystem-root targets."""
    target = Path(run_dir).expanduser().resolve()
    if not target.is_dir():
        raise NotADirectoryError(f"run_dir must be an existing directory: {target}")
    if target == Path(target.anchor):
        raise ValueError("run_dir must not be a filesystem root")
    return target


def _version_number(version: str) -> int:
    try:
        return int(str(version).lstrip("v"))
    except ValueError:
        return 0


@dataclass(frozen=True)
class ArtifactRead:
    """Structured result of a typed artifact read.

    ``status`` is one of the class constants below. ``data`` carries the decoded
    value only when ``status == OK``; otherwise ``error`` explains the failure.
    """

    OK = "ok"
    MISSING = "missing"
    EMPTY = "empty"
    INVALID_JSON = "invalid_json"
    NON_FINITE = "non_finite"
    PATH_ESCAPE = "path_escape"
    INVALID_ENCODING = "invalid_encoding"

    status: str
    path: str | None = None
    data: Any = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == self.OK


class _NonFiniteJSON(ValueError):
    """Internal marker distinguishing non-finite JSON constants from syntax errors."""


def _contains_non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_contains_non_finite(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_non_finite(item) for item in value)
    return False


class RunLayout:
    """Resolve human-facing and machine-evidence paths for one run."""

    CONTROL_FILES = frozenset({"run.json", "gates.json", "events.jsonl", "resource_status.json", "validation_receipt.json", "outputs.json", "manifest.json", "current.json"})

    def __init__(self, run_dir: str | Path) -> None:
        self.run_dir = resolve_run_dir(run_dir)
        self.evidence_dir = self.run_dir / ".evidence"
        self.legacy = not self.evidence_dir.is_dir()

    def _load_current(self) -> dict[str, Any]:
        path = self.evidence_dir / "current.json"
        if not path.is_file():
            return {"result_version": "v1"}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"result_version": "v1"}
        return payload if isinstance(payload, dict) else {"result_version": "v1"}

    @property
    def current_version(self) -> str:
        value = self._load_current().get("result_version", "v1")
        return value if isinstance(value, str) and value else "v1"

    def control_path(self, name: str) -> Path:
        if Path(name).name != name:
            raise ValueError(f"control filename must be plain: {name!r}")
        return (self.run_dir if self.legacy else self.evidence_dir) / name

    def version_dir(self, version: str | None = None) -> Path:
        version = version or self.current_version
        return self.run_dir if self.legacy else self.evidence_dir / version

    def evidence_path(self, filename: str, version: str | None = None, *, mkdir: bool = True) -> Path:
        if Path(filename).name != str(filename) or str(filename) in {".", ".."}:
            raise ValueError(f"evidence filename must be a plain filename: {filename!r}")
        base = self.version_dir(version)
        target = base / "derived" if self.legacy else base / "evidence"
        if mkdir:
            target.mkdir(parents=True, exist_ok=True)
        return target / filename

    def map_path(self, rel_path: str | Path, version: str | None = None, *, mkdir: bool = True) -> Path:
        rel = Path(str(rel_path))
        if rel.is_absolute() or rel.drive or rel.root:
            raise ValueError(f"artifact path must be relative to run_dir: {rel_path!r}")
        if self.legacy or not rel.parts:
            return self.run_dir / rel
        first, rest = rel.parts[0], rel.parts[1:]
        version = version or self.current_version
        if first in self.CONTROL_FILES:
            return self.evidence_dir / rel
        if first == "derived":
            return self.evidence_path(Path(*rest), version, mkdir=mkdir)
        if first == "raw":
            return self.version_dir(version) / "receipts" / Path(*rest)
        if first == "figures":
            return self.run_dir / "results" / version / "figures" / Path(*rest)
        if first == "qa":
            return self.version_dir(version) / "qa" / Path(*rest)
        if first == "reviews":
            return self.evidence_dir / "reviews" / Path(*rest)
        if first in {"logs", "checkpoints"}:
            return self.evidence_dir / first / Path(*rest)
        return self.run_dir / rel

    def create_version(self, version: str) -> Path:
        if self.legacy:
            raise ValueError("legacy runs cannot create result versions")
        target = self.version_dir(version)
        for name in ("evidence", "figures", "qa", "receipts"):
            (target / name).mkdir(parents=True, exist_ok=True)
        (self.run_dir / "results" / version / "figures").mkdir(parents=True, exist_ok=True)
        (self.run_dir / "results" / version / "tables").mkdir(parents=True, exist_ok=True)
        return target

    def next_version(self) -> str:
        if self.legacy:
            return "v1"
        numbers = []
        for path in self.evidence_dir.glob("v*"):
            if path.is_dir() and path.name[1:].isdigit():
                numbers.append(int(path.name[1:]))
        return f"v{max(numbers, default=0) + 1}"

    def write_current(
        self,
        version: str,
        *,
        case_path: str | None = None,
        dat_path: str | None = None,
        signoff_status: str = "pending-signoff",
    ) -> Path:
        if self.legacy:
            raise ValueError("legacy runs cannot use current.json")
        with run_transaction(self.run_dir):
            if _version_number(version) < _version_number(self.current_version):
                raise ValueError(f"refusing to move current result version backwards: {self.current_version} -> {version}")
            manifest_path = self.evidence_dir / "manifest.json"
            # Read the manifest before touching current.json: a corrupt manifest
            # must fail closed without leaving a half-advanced result version.
            manifest = self.load_manifest() if manifest_path.is_file() else None
            payload = self._load_current()
            payload.update(
                {
                    "schema": "run-layout/1",
                    "result_version": version,
                    "signoff_status": signoff_status,
                    "updated_utc": _utc_now(),
                }
            )
            if case_path is not None:
                payload["case_path"] = case_path
            if dat_path is not None:
                payload["dat_path"] = dat_path
            written = atomic_write_json(self.evidence_dir / "current.json", payload)
            if manifest is not None:
                manifest.setdefault("current", {}).update(
                    {
                        "result_version": version,
                        "signoff_status": signoff_status,
                        **({"case_path": case_path} if case_path is not None else {}),
                        **({"dat_path": dat_path} if dat_path is not None else {}),
                    }
                )
                self.write_manifest(manifest)
            return written

    def load_manifest(self) -> dict[str, Any]:
        """Load the manifest for a mutation; corruption fails closed.

        A corrupt manifest must never be replaced by a fresh empty document on
        the next write, because that would silently destroy registered evidence.
        """
        path = self.evidence_dir / "manifest.json"
        if not path.is_file():
            return {"schema": "run-layout/1", "run_name": self.run_dir.name, "artifacts": {}}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"refusing to overwrite unreadable manifest.json: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("manifest.json must contain a JSON object")
        return payload

    def read_manifest(self) -> dict[str, Any]:
        """Compatibility read for listings; a corrupt manifest degrades to empty."""
        try:
            return self.load_manifest()
        except ValueError:
            return {"schema": "run-layout/1", "run_name": self.run_dir.name, "artifacts": {}}

    def write_manifest(self, manifest: dict[str, Any]) -> Path:
        if self.legacy:
            raise ValueError("legacy runs cannot use manifest.json")
        with run_transaction(self.run_dir):
            return atomic_write_json(self.evidence_dir / "manifest.json", manifest)

    def register_artifact(
        self,
        canonical_id: str,
        rel_path: str | Path,
        *,
        kind: str,
        step: str,
        producer: str,
        sources: Iterable[str] = (),
        inspected: bool = False,
        supersedes: str | None = None,
        version: str | None = None,
        identity: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(canonical_id, str) or not canonical_id:
            raise ValueError("canonical_id must be a non-empty string")
        incoming_identity = identity or artifact_identity(rel_path, kind)
        physical = self.map_path(rel_path, version)
        with run_transaction(self.run_dir):
            manifest = self.load_manifest()
            artifacts = manifest.setdefault("artifacts", {})
            existing = artifacts.get(canonical_id)
            if isinstance(existing, dict):
                existing_identity = existing.get("identity")
                if existing_identity is not None and existing_identity != incoming_identity:
                    raise ArtifactCollisionError(
                        canonical_id, existing_identity, incoming_identity
                    )
            entry = {
                "identity": incoming_identity,
                "kind": kind,
                "step": step,
                "result_version": version or self.current_version,
                "path": physical.relative_to(self.run_dir).as_posix(),
                "sha256": _sha256_file(physical),
                "producer": producer,
                "sources": list(sources),
                "inspected": bool(inspected),
                "supersedes": supersedes,
            }
            artifacts[canonical_id] = entry
            self.write_manifest(manifest)
            return entry

    def promote_version(self, version: str, case_path: str | Path, dat_path: str | Path) -> dict[str, str]:
        if self.legacy:
            raise ValueError("legacy runs cannot promote result versions")
        with run_transaction(self.run_dir):
            if _version_number(version) < _version_number(self.current_version):
                raise ValueError(f"refusing to promote result version backwards: {self.current_version} -> {version}")
            self.create_version(version)
            case_dir = self.run_dir / "case"
            case_dir.mkdir(parents=True, exist_ok=True)
            copied = {}
            for key, source in (("case_path", Path(case_path)), ("dat_path", Path(dat_path))):
                source = source.resolve()
                target = case_dir / source.name
                if source != target.resolve():
                    shutil.copy2(source, target)
                copied[key] = target.relative_to(self.run_dir).as_posix()
            self.write_current(version, **copied)
            for canonical_id, key in (("case", "case_path"), ("data", "dat_path")):
                self.register_artifact(canonical_id, copied[key], kind="data", step="execute_solve", producer="promote_version", version=version)
            manifest = self.load_manifest()
            manifest["current"] = {"result_version": version, "signoff_status": "pending-signoff", **copied}
            self.write_manifest(manifest)
            return copied


from ._primitives import sha256_file as _sha256_file, utc_now as _utc_now


def find_run_root(path: str | Path) -> Path | None:
    """Return the nearest run root containing run.json, or None."""
    candidate = Path(path).expanduser().resolve()
    for root in (candidate, *candidate.parents):
        if (root / ".evidence" / "run.json").is_file() or (root / "run.json").is_file():
            return root
    return None

def resolve_result_output_dir(out_dir: str | Path) -> tuple[Path, str | None]:
    """Resolve a run-owned figure directory, allocating v2+ on re-render."""
    target = Path(out_dir).expanduser().resolve()
    root = find_run_root(target)
    if root is None:
        return target, None
    layout = RunLayout(root)
    if layout.legacy:
        return target, None
    with run_transaction(root):
        try:
            relative = target.relative_to(root)
        except ValueError:
            return target, None
        parts = relative.parts
        if len(parts) >= 3 and parts[0] == "results" and parts[1].startswith("v") and parts[2] == "figures":
            version = parts[1]
            target = root / "results" / version / "figures"
        else:
            version = layout.current_version
            target = root / "results" / version / "figures"
        if _version_number(version) <= _version_number(layout.current_version):
            if version != layout.current_version or (target.exists() and any(target.iterdir())):
                version = layout.next_version()
                target = root / "results" / version / "figures"
        layout.create_version(version)
        if version != layout.current_version:
            current = layout._load_current()
            layout.write_current(
                version,
                case_path=current.get("case_path"),
                dat_path=current.get("dat_path"),
                signoff_status="pending-signoff",
            )
        return target, version

def _atomic_write_bytes(target: Path, data: bytes) -> Path:
    """Replace target with bytes through a same-directory fsynced temp file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def atomic_write_text(target: Path, text: str) -> Path:
    """Replace target with text through a same-directory fsynced temp file."""
    return _atomic_write_bytes(target, text.encode("utf-8"))


def _serialize_artifact(payload: Any, format: str) -> bytes:
    """Serialize one artifact exactly as its commit will persist it."""
    if format == "json":
        return (json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    if format == "jsonl":
        lines = [json.dumps(record, ensure_ascii=False, allow_nan=False) for record in payload]
        return "".join(f"{line}\n" for line in lines).encode("utf-8")
    if format == "text":
        return str(payload).encode("utf-8")
    raise ValueError(f"unsupported artifact format: {format!r}")


def atomic_write_json(path: str | Path, payload: Any) -> Path:
    """Atomically write strict, finite JSON without leaving partial evidence."""
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    return atomic_write_text(Path(path), text)


_SAFE_RECEIPT_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
)


class ReceiptConflictError(ValueError):
    """Structured error raised when a receipt ID already holds different content."""

    error_code = "receipt_conflict"

    def __init__(
        self,
        receipt_id: str,
        existing_path: str,
        *,
        existing_sha256: str | None = None,
        message: str | None = None,
    ) -> None:
        self.receipt_id = receipt_id
        self.existing_path = existing_path
        self.existing_sha256 = existing_sha256
        self.error = {
            "status": "error",
            "error_code": self.error_code,
            "receipt_id": receipt_id,
            "existing_path": existing_path,
            **({"existing_sha256": existing_sha256} if existing_sha256 else {}),
            "message": message
            or (
                f"receipt {receipt_id!r} already exists with different content at "
                f"{existing_path}"
            ),
        }
        super().__init__(self.error["message"])


def _tool_slug(tool: str) -> str:
    slug = "".join(char if char in _SAFE_RECEIPT_CHARS else "-" for char in str(tool))
    return slug.strip(".-")[:40].strip(".-") or "tool"


def artifact_identity(rel_path: str | Path, kind: str) -> str:
    """Return a stable ``kind:locator`` manifest key for one logical artifact.

    Producers that do not carry their own canonical ID use this identity instead
    of a bare filename stem, so ``derived/a.json`` and ``figures/a.png`` can never
    claim the same manifest entry.
    """
    locator = Path(str(rel_path)).as_posix()
    if (
        not locator
        or locator.startswith("/")
        or ".." in Path(locator).parts
        or Path(locator).drive
    ):
        raise ValueError(f"invalid artifact locator for identity: {rel_path!r}")
    return f"{_tool_slug(str(kind))}:{locator}"


def _receipt_id(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value.startswith(".")
        or len(value) > 120
        or any(char not in _SAFE_RECEIPT_CHARS for char in value)
    ):
        raise ValueError(f"receipt_id must be a safe plain filename, got {value!r}")
    return value


def _canonical_receipt(
    payload: Any,
    *,
    tool: str,
    receipt_id: str | None,
    ephemeral: bool,
) -> tuple[str, str]:
    """Return the stable receipt ID and deterministic strict-JSON body."""
    if not isinstance(payload, dict):
        raise ValueError("receipt payload must be a JSON object")
    import hashlib

    identity = json.dumps(
        {"tool": tool, "payload": payload, "ephemeral": bool(ephemeral)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    rid = (
        _receipt_id(receipt_id)
        if receipt_id is not None
        else f"receipt-{_tool_slug(tool)}-{digest[:16]}"
    )
    body = {**payload, "tool": tool, "receipt_id": rid, "ephemeral": bool(ephemeral)}
    text = (
        json.dumps(body, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)
        + "\n"
    )
    return rid, text


def ephemeral_receipt_dir() -> Path:
    """Process-private receipt home for receipts with no run; never formal evidence."""
    override = os.environ.get("OMP_EPHEMERAL_RECEIPT_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path(tempfile.gettempdir()) / f"omp-evidence-ephemeral-{os.getpid()}"


def commit_ephemeral_receipt(
    payload: Any,
    *,
    tool: str,
    receipt_id: str | None = None,
) -> dict[str, Any]:
    """Persist an explicitly ephemeral receipt outside any run directory."""
    rid, text = _canonical_receipt(
        payload, tool=tool, receipt_id=receipt_id, ephemeral=True
    )
    data = text.encode("utf-8")
    directory = ephemeral_receipt_dir()
    target = directory / f"{rid}.json"
    if target.exists():
        if target.is_file() and target.read_bytes() == data:
            return {
                "receipt_id": rid,
                "canonical_id": rid,
                "path": str(target),
                "physical_path": str(target),
                "locator": str(target),
                "sha256": _sha256_file(target),
                "result_version": None,
                "ephemeral": True,
                "duplicate": True,
            }
        existing_sha = _sha256_file(target) if target.is_file() else None
        raise ReceiptConflictError(
            rid, str(target), existing_sha256=existing_sha
        )
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, text)
    return {
        "receipt_id": rid,
        "canonical_id": rid,
        "path": str(target),
        "physical_path": str(target),
        "locator": str(target),
        "sha256": _sha256_file(target),
        "result_version": None,
        "ephemeral": True,
        "duplicate": False,
    }


class RunArtifactStore:
    """Single writer for every artifact that belongs to one resolved run directory.

    Every path is resolved against ``run_dir`` and rejected when it escapes it, so
    callers can never scatter evidence outside the run they are closing. JSON writes
    are strict (``allow_nan=False``) and land through an fsynced atomic replace, so a
    rejected payload or an interrupted write leaves no partial evidence behind.
    """

    def __init__(self, run_dir: str | Path) -> None:
        self.run_dir = resolve_run_dir(run_dir)
        self.layout = RunLayout(self.run_dir)
        self._outputs: list[dict[str, Any]] = []

    @property
    def legacy(self) -> bool:
        """True when the run predates ``.evidence`` and is read-only to the Store."""
        return self.layout.legacy

    @property
    def current_version(self) -> str:
        """The run's current Result Version label."""
        return self.layout.current_version

    def allocate_version(self, rel_path: str | Path) -> str:
        """Return the Result Version a commit of this artifact targets.

        Rewriting an artifact that already exists allocates the next version so
        the prior bytes stay intact; a first write stays in the current version.
        Nothing is mutated here: ``current.json`` advances only when the commit
        itself succeeds.
        """
        if self.layout.legacy:
            return "v1"
        return (
            self.layout.next_version()
            if self.path_for(rel_path).is_file()
            else self.layout.current_version
        )

    def path_for(self, rel_path: str | Path, *, version: str | None = None) -> Path:
        """Resolve one run-relative artifact path and reject absolute or escaping paths."""
        rel = Path(str(rel_path))
        if rel.is_absolute() or rel.drive or rel.root:
            raise ValueError(f"artifact path must be relative to run_dir: {rel_path!r}")
        target = self.layout.map_path(rel, version, mkdir=False).resolve()
        try:
            target.relative_to(self.run_dir)
        except ValueError as exc:
            raise ValueError(f"artifact path escapes run_dir: {rel_path!r}") from exc
        return target

    def _read_target(self, rel_path: str | Path) -> tuple[Path | None, str, ArtifactRead | None]:
        """Resolve a read target without raising; return a structured path-escape result on failure."""
        rel = Path(str(rel_path))
        locator = rel.as_posix()
        if rel.is_absolute() or rel.drive or rel.root:
            return None, locator, ArtifactRead(
                ArtifactRead.PATH_ESCAPE, locator, error="artifact path must be relative to run_dir"
            )
        try:
            target = self.path_for(rel).resolve()
        except ValueError as exc:
            return None, locator, ArtifactRead(ArtifactRead.PATH_ESCAPE, locator, error=str(exc))
        return target, locator, None

    def read_text(self, rel_path: str | Path) -> ArtifactRead:
        """Read one UTF-8 text artifact with structured missing/empty/escape results."""
        target, locator, error = self._read_target(rel_path)
        if error is not None:
            return error
        if target is None:
            return ArtifactRead(ArtifactRead.PATH_ESCAPE, locator, error="artifact path escapes run_dir")
        if not target.is_file():
            return ArtifactRead(ArtifactRead.MISSING, locator, error="artifact file does not exist")
        raw = target.read_bytes()
        if not raw:
            return ArtifactRead(ArtifactRead.EMPTY, locator, error="artifact file is empty")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return ArtifactRead(
                ArtifactRead.INVALID_ENCODING, locator, error=f"artifact is not valid UTF-8: {exc}"
            )
        return ArtifactRead(ArtifactRead.OK, locator, data=text)

    def _parse_json(self, text: str, locator: str) -> ArtifactRead:
        def reject_constant(value: str) -> Any:
            raise _NonFiniteJSON(value)

        try:
            data = json.loads(text, parse_constant=reject_constant)
        except _NonFiniteJSON as exc:
            return ArtifactRead(
                ArtifactRead.NON_FINITE, locator, error=f"non-finite JSON constant: {exc}"
            )
        except (json.JSONDecodeError, ValueError) as exc:
            return ArtifactRead(ArtifactRead.INVALID_JSON, locator, error=f"invalid JSON: {exc}")
        if _contains_non_finite(data):
            return ArtifactRead(ArtifactRead.NON_FINITE, locator, error="non-finite float in JSON")
        return ArtifactRead(ArtifactRead.OK, locator, data=data)

    def read_json(self, rel_path: str | Path) -> ArtifactRead:
        """Read one strict JSON artifact with structured failure results."""
        text = self.read_text(rel_path)
        if not text.ok:
            return text
        return self._parse_json(text.data, str(text.path))

    def read_jsonl(self, rel_path: str | Path) -> ArtifactRead:
        """Read one finite JSONL artifact as a list of records with structured results."""
        text = self.read_text(rel_path)
        if not text.ok:
            return text
        lines = [line for line in str(text.data).splitlines() if line.strip()]
        if not lines:
            return ArtifactRead(ArtifactRead.EMPTY, text.path, error="no JSONL records")
        records: list[Any] = []
        for line in lines:
            parsed = self._parse_json(line, str(text.path))
            if not parsed.ok:
                return parsed
            records.append(parsed.data)
        return ArtifactRead(ArtifactRead.OK, text.path, data=records)

    def commit_artifact(
        self,
        rel_path: str | Path,
        payload: Any,
        *,
        canonical_id: str,
        kind: str = "artifact",
        step: str = "unknown",
        producer: str = "unknown",
        sources: Iterable[str] = (),
        metric_ids: Iterable[str] = (),
        units: str = "1",
        inspected: bool = False,
        version: str | None = None,
        new_version: bool = False,
        format: str = "json",
        intent: str = CommitIntent.REPLACE_CURRENT,
    ) -> dict[str, Any]:
        """Atomically write one artifact and register it in the run's evidence.

        ``intent`` declares the idempotency contract explicitly:

        * ``replace-current`` overwrites the same canonical key in its current
          Result Version (the ordinary re-audit / re-render path);
        * ``new-version`` allocates a fresh Result Version and never overwrites
          an older version's bytes;
        * ``idempotent-key`` returns the existing entry unchanged when the key
          already holds these exact bytes, and fails closed on any conflicting
          identity or content.

        The artifact bytes are written first, then the outputs index and manifest
        are registered, and only then is ``current.json`` advanced. Any failure
        leaves the current Result Version unchanged. Legacy runs are read-only.
        """
        if self.layout.legacy:
            raise ValueError("legacy runs are read-only; commit_artifact is unavailable")
        if format not in {"json", "text", "jsonl"}:
            raise ValueError(f"unsupported artifact format: {format!r}")
        if intent not in CommitIntent.ALL:
            raise ValueError(f"unsupported commit intent: {intent!r}")
        if new_version:
            intent = CommitIntent.NEW_VERSION
        locator = Path(str(rel_path)).as_posix()
        incoming_identity = artifact_identity(rel_path, kind)
        data = _serialize_artifact(payload, format)

        with run_transaction(self.run_dir):
            current = self.layout.current_version
            if intent == CommitIntent.IDEMPOTENT_KEY:
                duplicate = self._idempotent_existing(
                    canonical_id, incoming_identity, data
                )
                if duplicate is not None:
                    return {**duplicate, "intent": intent, "duplicate": True}
            if intent == CommitIntent.NEW_VERSION:
                allocated = self.layout.next_version()
                if version is not None and version != allocated:
                    raise ValueError(
                        f"new-version intent cannot target explicit version {version!r}; "
                        f"the next version is {allocated}"
                    )
                target_version = allocated
            elif version is None:
                target_version = current
            elif _version_number(version) < _version_number(current):
                raise ValueError(
                    f"refusing to commit artifact to an older result version: {current} -> {version}"
                )
            else:
                target_version = version

            # 1. Write the artifact into the target version first. A rejected payload
            #    (for example non-finite JSON) raises here, before any registration or
            #    current.json mutation, so the run's current Result Version is untouched.
            physical = self.path_for(rel_path, version=target_version)
            _atomic_write_bytes(physical, data)

            # 2. Register the outputs entry next. A corrupt outputs.json fails closed
            #    here before the manifest is touched, and its bytes are preserved.
            output_entry: dict[str, Any] = {
                "kind": kind,
                "path": locator,
                "producer": producer,
                "sources": list(sources),
                "metric_ids": list(metric_ids),
                "units": units,
                "inspected": bool(inspected),
            }
            self._persist_output(output_entry)
            self._outputs.append(output_entry)

            # 3. Register the manifest entry.
            entry = self.layout.register_artifact(
                canonical_id,
                rel_path,
                kind=kind,
                step=step,
                producer=producer,
                sources=sources,
                inspected=inspected,
                version=target_version,
                identity=incoming_identity,
            )

            # 4. Advance the current Result Version last, after every write succeeded.
            if target_version != current:
                self.layout.create_version(target_version)
                self.layout.write_current(target_version, signoff_status="pending-signoff")
            return {
                "path": locator,
                "physical_path": physical.relative_to(self.run_dir).as_posix(),
                "sha256": entry["sha256"],
                "result_version": target_version,
                "canonical_id": canonical_id,
                "intent": intent,
                "duplicate": False,
            }

    def _idempotent_existing(
        self,
        canonical_id: str,
        incoming_identity: str,
        data: bytes,
    ) -> dict[str, Any] | None:
        """Return the registered entry when one key already holds these exact bytes."""
        manifest = self.layout.load_manifest()
        artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
        existing = artifacts.get(canonical_id)
        if not isinstance(existing, dict):
            return None
        existing_identity = existing.get("identity")
        if existing_identity is not None and existing_identity != incoming_identity:
            raise ArtifactCollisionError(
                canonical_id, existing_identity, incoming_identity
            )
        existing_rel = str(existing.get("path") or "")
        target = (self.run_dir / existing_rel).resolve()
        try:
            target.relative_to(self.run_dir)
        except ValueError as exc:
            raise ValueError(
                f"manifest artifact path escapes run_dir: {existing_rel!r}"
            ) from exc
        if not target.is_file():
            raise ValueError(
                f"manifest artifact {canonical_id!r} points to missing evidence: {existing_rel!r}"
            )
        if target.read_bytes() != data:
            raise ArtifactCollisionError(
                canonical_id,
                existing_identity or existing_rel,
                {"identity": incoming_identity, "sha256": _sha256_file(target)},
                f"idempotent-key {canonical_id!r} already holds different content",
            )
        return {
            "path": str(existing.get("path") or ""),
            "physical_path": str(existing.get("path") or ""),
            "sha256": _sha256_file(target),
            "result_version": existing.get("result_version") or self.layout.current_version,
            "canonical_id": canonical_id,
        }

    def commit_receipt(
        self,
        payload: Any,
        *,
        tool: str,
        receipt_id: str | None = None,
        producer: str | None = None,
        step: str = "receipt",
        sources: Iterable[str] = (),
        metric_ids: Iterable[str] = (),
        units: str = "1",
        ephemeral: bool = False,
        intent: str = CommitIntent.IDEMPOTENT_KEY,
    ) -> dict[str, Any]:
        """Commit one versioned receipt and register manifest/outputs.

        The receipt ID is a stable content hash unless the caller supplies one.
        ``idempotent-key`` (the default) returns an existing identical receipt
        without overwriting it, while different content for the same ID raises
        :class:`ReceiptConflictError`. ``replace-current`` permits an explicit
        overwrite; ``new-version`` is rejected because receipts are immutable.
        Ephemeral receipts are marked as such and never touch run evidence.
        """
        if self.layout.legacy:
            raise ValueError("legacy runs are read-only; commit_receipt is unavailable")
        if intent not in {CommitIntent.IDEMPOTENT_KEY, CommitIntent.REPLACE_CURRENT}:
            raise ValueError(f"unsupported receipt commit intent: {intent!r}")
        if ephemeral:
            return commit_ephemeral_receipt(payload, tool=tool, receipt_id=receipt_id)
        rid, text = _canonical_receipt(
            payload, tool=tool, receipt_id=receipt_id, ephemeral=False
        )
        data = text.encode("utf-8")
        with run_transaction(self.run_dir):
            manifest = self.layout.load_manifest()
            artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
            existing = artifacts.get(rid)
            if existing is not None:
                existing_rel = str(existing.get("path") or "")
                existing_target = (self.run_dir / existing_rel).resolve()
                try:
                    existing_target.relative_to(self.run_dir)
                except ValueError as exc:
                    raise ValueError(
                        f"manifest receipt path escapes run_dir: {existing_rel!r}"
                    ) from exc
                if not existing_target.is_file():
                    raise ValueError(
                        f"manifest receipt {rid!r} points to missing evidence: {existing_rel!r}"
                    )
                if intent == CommitIntent.IDEMPOTENT_KEY and existing_target.read_bytes() != data:
                    raise ReceiptConflictError(
                        rid,
                        existing_rel,
                        existing_sha256=_sha256_file(existing_target),
                    )
                if intent == CommitIntent.IDEMPOTENT_KEY:
                    return {
                        "receipt_id": rid,
                        "canonical_id": rid,
                        "path": existing_rel,
                        "physical_path": existing_rel,
                        "locator": f"raw/{rid}.json",
                        "sha256": _sha256_file(existing_target),
                        "result_version": existing.get("result_version") or self.layout.current_version,
                        "ephemeral": False,
                        "duplicate": True,
                        "intent": intent,
                    }

            locator = f"raw/{rid}.json"
            physical = self.path_for(locator)
            existed_before = physical.exists()
            duplicate = False
            if existed_before:
                if (
                    not physical.is_file()
                    or (
                        intent == CommitIntent.IDEMPOTENT_KEY
                        and physical.read_bytes() != data
                    )
                ):
                    existing_sha = _sha256_file(physical) if physical.is_file() else None
                    raise ReceiptConflictError(
                        rid,
                        physical.relative_to(self.run_dir).as_posix(),
                        existing_sha256=existing_sha,
                    )
                duplicate = True
            _atomic_write_bytes(physical, data)

            outputs_path = self.layout.control_path("outputs.json")
            outputs_existed = outputs_path.exists()
            outputs_prev = outputs_path.read_bytes() if outputs_existed else None
            outputs_len = len(self._outputs)
            outputs_written = False
            try:
                physical_rel = physical.relative_to(self.run_dir).as_posix()
                effective_producer = producer or tool
                output_entry: dict[str, Any] = {
                    "kind": "report",
                    "path": physical_rel,
                    "producer": effective_producer,
                    "sources": list(sources),
                    "metric_ids": list(metric_ids),
                    "units": units,
                    "inspected": False,
                }
                self._persist_output(output_entry)
                outputs_written = True
                self._outputs.append(output_entry)
                entry = self.layout.register_artifact(
                    rid,
                    locator,
                    kind="receipt",
                    step=step,
                    producer=effective_producer,
                    sources=sources,
                    inspected=False,
                    version=self.layout.current_version,
                    identity=artifact_identity(locator, "receipt"),
                )
            except BaseException:
                if outputs_written:
                    del self._outputs[outputs_len:]
                    try:
                        if outputs_existed and outputs_prev is not None:
                            _atomic_write_bytes(outputs_path, outputs_prev)
                        elif not outputs_existed:
                            outputs_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not existed_before:
                    try:
                        physical.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            return {
                "receipt_id": rid,
                "canonical_id": rid,
                "path": physical_rel,
                "physical_path": physical_rel,
                "locator": locator,
                "sha256": entry["sha256"],
                "result_version": entry["result_version"],
                "ephemeral": False,
                "duplicate": duplicate,
                "intent": intent,
            }

    def _persist_output(self, entry: dict[str, Any]) -> None:
        """Append one output entry to outputs.json, deduplicated by locator.

        A missing outputs.json initializes a fresh document. Any existing file
        that is empty, invalid or carries non-finite values fails closed so the
        committed evidence is never reset to an empty document. The whole
        read-modify-write is serialized so direct ``register_output`` callers
        cannot lose another producer's entry.
        """
        with run_transaction(self.run_dir):
            path = self.layout.control_path("outputs.json")
            read = self.read_json("outputs.json")
            if read.status == ArtifactRead.MISSING:
                doc: dict[str, Any] = {}
            elif not read.ok:
                raise ValueError(
                    f"refusing to overwrite unreadable outputs.json ({read.status}): {read.error}"
                )
            elif not isinstance(read.data, dict):
                raise ValueError("outputs.json must contain a JSON object")
            else:
                doc = dict(read.data)
            outputs = doc.get("outputs")
            outputs = [item for item in outputs if isinstance(item, dict)] if isinstance(outputs, list) else []
            outputs = [item for item in outputs if item.get("path") != entry["path"]]
            outputs.append(dict(entry))
            doc["outputs"] = outputs
            atomic_write_json(path, doc)

    def write_json(self, rel_path: str | Path, payload: Any) -> Path:
        """Atomically persist one finite JSON artifact at a run-relative path."""
        return atomic_write_json(self.path_for(rel_path), payload)

    def write_derived(self, filename: str, payload: Any) -> Path:
        """Persist one finite JSON artifact under the run's current evidence directory."""
        return atomic_write_json(self.layout.evidence_path(filename), payload)

    def write_manifest(self, manifest: dict[str, Any]) -> Path:
        return self.layout.write_manifest(manifest)

    def register_artifact(self, canonical_id: str, rel_path: str | Path, **kwargs: Any) -> dict[str, Any]:
        return self.layout.register_artifact(canonical_id, rel_path, **kwargs)

    def promote_version(self, version: str, case_path: str | Path, dat_path: str | Path) -> dict[str, str]:
        return self.layout.promote_version(version, case_path, dat_path)

    def append_jsonl(self, rel_path: str | Path, record: Any) -> Path:
        """Append one finite JSON line, flushing and fsyncing before returning."""
        with run_transaction(self.run_dir):
            target = self.path_for(rel_path)
            line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
            return target

    def write_text_atomic(self, rel_path: str | Path, text: str) -> Path:
        """Atomically persist non-JSON text (CSV, logs) at a run-relative path."""
        return atomic_write_text(self.path_for(rel_path), text)

    def register_output(
        self,
        rel_path: str | Path,
        *,
        kind: str,
        producer: str,
        sources: Iterable[str],
        metric_ids: Iterable[str] = (),
        units: str = "1",
        inspected: bool = False,
        step: str = "unknown",
        canonical_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Register one existing artifact for the outputs manifest; absent files are not listed.

        Without an explicit canonical ID the entry is keyed by path+kind identity,
        never by a filename stem, so artifacts sharing a stem cannot overwrite one
        another in the manifest.
        """
        if not self.path_for(rel_path).is_file():
            return None
        locator = Path(str(rel_path)).as_posix()
        entry = {
            "kind": kind,
            "path": locator,
            "producer": producer,
            "sources": list(sources),
            "metric_ids": list(metric_ids),
            "units": units,
            "inspected": bool(inspected),
        }
        self._outputs.append(entry)
        if not self.layout.legacy:
            self._persist_output(entry)
            self.layout.register_artifact(
                canonical_id or artifact_identity(locator, kind),
                rel_path,
                kind=kind,
                step=step,
                producer=producer,
                sources=sources,
                inspected=inspected,
            )
        return entry

    @property
    def outputs(self) -> list[dict[str, Any]]:
        """The artifacts registered so far, in registration order."""
        return list(self._outputs)
