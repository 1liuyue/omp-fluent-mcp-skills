"""On-demand API qualification. The caller supplies a session-owning executor and frozen settings."""
from __future__ import annotations

from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import stat
from threading import Event, Thread
import time
from typing import Protocol
from uuid import uuid4

from omp_platform.spec_identity import canonical_digest
from omp_platform.store import RunStore

from .micro_templates import (
    TEMPLATES, MicroTemplate, StructuredMesh, TopologyError, extract_topology_signature,
    generate_mesh, select_template,
)


class Status(StrEnum):
    API_QUALIFIED = "API-QUALIFIED"
    FAILED = "FAILED"
    UNSUPPORTED = "UNSUPPORTED"
    UNAVAILABLE = "UNAVAILABLE"
    TIMEOUT = "TIMEOUT"


class QualificationError(ValueError):
    def __init__(self, code: str, status=Status.FAILED):
        super().__init__(code)
        self.code = code
        self.status = Status(status)
        if self.status == Status.API_QUALIFIED:
            raise ValueError("invalid_error_status")


@dataclass(frozen=True)
class QualificationRequest:
    spec: object  # CaseGraphSpec or compiler snapshot's spec
    host_fingerprint: str
    fluent_build: str
    service_pack: int
    capability_sha256: str
    adapter_sha256: str
    tier1: dict
    mutation_tier: str = "tier1_only"
    # Ordered, audited source bytes matching spec.udf_extensions. Never open caller paths.
    udf_sources: tuple[bytes, ...] = ()
    fluent_family: str = "24.2"
    validation_protocol: str = "micro-readback/1"


@dataclass(frozen=True)
class QualificationResult:
    status: Status
    error_code: str | None = None
    receipt: dict | None = None
    cache_hit: bool = False


def _version(host, sp):
    if type(sp) is not int or sp < 0 or not _digest(host):
        raise QualificationError("MQ_VERSION_UNKNOWN")


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def detect_cross_sp_qualification_drift(previous_receipt: dict, current_request: QualificationRequest) -> dict:
    host, sp = previous_receipt.get("host_fingerprint"), previous_receipt.get("service_pack")
    _version(host, sp)
    _version(current_request.host_fingerprint, current_request.service_pack)
    changed = host != current_request.host_fingerprint or sp != current_request.service_pack
    return dict(cross_sp_host_change=changed, requires_micro_qualification=changed,
                previous_sp=sp, current_sp=current_request.service_pack)


def _spec(request):
    spec = request.spec
    return spec if isinstance(spec, dict) else spec.model_dump(mode="json", exclude_none=True)


def _targets(request):
    spec = _spec(request)
    ops, refs = spec.get("native_settings_ops", []), spec.get("udf_extensions", [])
    if (spec.get("mesh_intent") or {}).get("native_meshing_ops"):
        raise QualificationError("MQ_NOT_EXERCISED", Status.UNSUPPORTED)
    tier = "tier3_udf" if refs else "tier2_extended" if ops else "tier1_only"
    if (tier != request.mutation_tier or not isinstance(request.tier1, dict) or not request.tier1
            or any(value is None for value in request.tier1.values())):
        raise QualificationError("MQ_NOT_EXERCISED")
    paths = set(request.tier1)
    for op in ops:
        path = op["path"]
        if (not isinstance(path, str) or not path or path in paths or op.get("value") is None
                or set(op) != {"path", "value"}):
            raise QualificationError("MQ_INVALID_PLAN")
        paths.add(path)
    hashes = []
    if len(request.udf_sources) != len(refs):
        raise QualificationError("MQ_UDF_MISMATCH")
    for ref, source in zip(refs, request.udf_sources):
        if (not source or not isinstance(source, bytes)
                or hashlib.sha256(source).hexdigest() != ref.get("sha256")):
            raise QualificationError("MQ_UDF_MISMATCH")
        hashes.append(dict(sha256=ref["sha256"], hooks=ref.get("hooks", {})))
    return dict(tier1=request.tier1, tier2=ops, udf=hashes)


def _identity(request, template, signature, targets):
    _version(request.host_fingerprint, request.service_pack)
    if (request.fluent_family != "24.2" or not isinstance(request.fluent_build, str)
            or request.fluent_build.strip().lower() in ("", "unknown", "unavailable")):
        raise QualificationError("MQ_VERSION_UNKNOWN")
    if (not _digest(request.capability_sha256) or not _digest(request.adapter_sha256)
            or not isinstance(request.validation_protocol, str) or not request.validation_protocol.strip()
            or type(template.revision) is not int or template.revision < 1):
        raise QualificationError("MQ_INVALID_IDENTITY")
    if not template.matches(signature):
        raise TopologyError("MQ_TOPOLOGY_MISMATCH")
    return dict(namespace="micro-qualification/1", host_fingerprint=request.host_fingerprint,
                fluent_family=request.fluent_family, fluent_build=request.fluent_build,
                service_pack=request.service_pack, topology_template=template.kind.value,
                template_revision=template.revision, topology_sha256=signature.topology_sha256,
                capability_sha256=request.capability_sha256, mutation_tier=request.mutation_tier,
                tier1_sha256=canonical_digest(request.tier1),
                tier2_plan_sha256=canonical_digest(dict(ops=targets["tier2"])),
                udf_sha256=canonical_digest(dict(sources=targets["udf"])),
                adapter_sha256=request.adapter_sha256, validation_protocol=request.validation_protocol)


def build_cache_key(request: QualificationRequest, template: MicroTemplate) -> str:
    signature = extract_topology_signature(request.spec)
    return canonical_digest(_identity(request, template, signature, _targets(request)))


class QualificationSink(Protocol):
    def record(self, receipt: dict) -> None: ...


class RunStoreQualificationSink:
    def __init__(self, store: RunStore):
        self.store = store

    def record(self, receipt):
        fields = {name: receipt[name] for name in ("qual_id", "host_fingerprint", "cache_key",
                                                   "topology_template", "mutation_tier", "status", "verified_utc")}
        try:
            row = self.store.record_micro_qualification(receipt=receipt, **fields)
        except sqlite3.IntegrityError:
            # The v4 uniqueness constraint also covers a concurrent hot hit.
            rows = self.store.list_micro_qualifications(host_fingerprint=fields["host_fingerprint"])
            row, = (r for r in rows if r["cache_key"] == fields["cache_key"])
        if (any(row[k] != v for k, v in fields.items()) or row["receipt_sha256"] != canonical_digest(receipt)
                or canonical_digest(json.loads(row["receipt_json"])) != row["receipt_sha256"]):
            raise QualificationError("MQ_RECORD_FAILED")


@dataclass(frozen=True)
class Lease:
    cache_key: str
    owner_id: str
    fencing_token: int


_SCHEMA = """
CREATE TABLE IF NOT EXISTS qualification_cache(
    cache_key TEXT PRIMARY KEY, host_fingerprint TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
    receipt_json TEXT NOT NULL, verified_utc TEXT NOT NULL, protocol_version TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS qualification_lease(
    cache_key TEXT PRIMARY KEY, owner_id TEXT NOT NULL, fencing_token INTEGER NOT NULL, expires_utc REAL NOT NULL);
"""


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise QualificationError("MQ_TIMEOUT", Status.TIMEOUT)
    return seconds


def _validate_receipt(receipt, identity, key, simulated):
    stamp = datetime.fromisoformat(receipt["verified_utc"])
    steps = receipt["steps"]
    expected = dict(identity, cache_key=key, status=Status.API_QUALIFIED.value,
                    qual_id=receipt["qual_id"], verified_utc=receipt["verified_utc"],
                    simulated=simulated, steps=steps)
    if (stamp.tzinfo != timezone.utc or not re.fullmatch("[0-9a-f]{32}", receipt["qual_id"])
            or type(steps) is not int or not 2 <= steps <= 5
            or canonical_digest(expected) != canonical_digest(receipt)):
        raise QualificationError("MQ_CACHE_CORRUPT")


class QualificationCache:
    """Each operation opens a new short-lived connection. Retain expired rows for monotonic tokens."""

    def __init__(self, root, host_fingerprint, *, deadline=None, cache_file=None, read_only=False):
        if not _digest(host_fingerprint):
            raise QualificationError("MQ_VERSION_UNKNOWN")
        # The injected root is trusted. All descendants have fixed names or a validated digest.
        self.path = (Path(cache_file).absolute() if cache_file is not None else
                     Path(root).absolute() / host_fingerprint / "micro-qualify-cache.sqlite")
        self._check_path()
        self.read_only = read_only
        if read_only:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db(deadline) as db:
            db.executescript(_SCHEMA)

    def _check_path(self):
        # Resolving a not-yet-created leaf races concurrent directory creation on Windows.
        for path in (*reversed(self.path.parents), self.path):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if (stat.S_ISLNK(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise QualificationError("MQ_CACHE_UNSAFE")

    @contextmanager
    def _db(self, deadline, *, write=False):
        self._check_path()
        timeout = 5. if deadline is None else _remaining(deadline)
        location = self.path.as_uri() + "?mode=ro" if self.read_only else self.path
        with closing(sqlite3.connect(location, timeout=timeout, uri=self.read_only)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if deadline is not None:
                _remaining(deadline)

    def builds(self):
        """Build candidates only. A hit still requires the full host and receipt checks."""
        with self._db(None) as db:
            rows = db.execute("SELECT DISTINCT json_extract(receipt_json, '$.fluent_build') FROM qualification_cache")
            return [row[0] for row in rows]

    def lookup(self, identity, simulated, *, deadline=None):
        key = canonical_digest(identity)
        with self._db(deadline) as db:
            row = db.execute("SELECT * FROM qualification_cache WHERE cache_key=?", (key,)).fetchone()
        if row is None:
            return None
        try:
            receipt = json.loads(row["receipt_json"])
            _validate_receipt(receipt, identity, key, simulated)
            if (not isinstance(row["receipt_json"], str)
                    or hashlib.sha256(row["receipt_json"].encode()).hexdigest() != row["receipt_sha256"]
                    or row["host_fingerprint"] != identity["host_fingerprint"]
                    or row["verified_utc"] != receipt["verified_utc"]
                    or row["protocol_version"] != identity["validation_protocol"]
                    or row["receipt_sha256"] != canonical_digest(receipt)):
                raise ValueError
            return receipt
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise QualificationError("MQ_CACHE_CORRUPT") from exc

    def acquire(self, key: str, ttl_s: float, *, deadline=None) -> Lease | None:
        owner = uuid4().hex
        with self._db(deadline, write=True) as db:
            now = time.time()
            if deadline is not None:
                ttl_s = min(ttl_s, _remaining(deadline))
            row = db.execute("""
                INSERT INTO qualification_lease VALUES (?, ?, 1, ?)
                ON CONFLICT(cache_key) DO UPDATE SET owner_id=excluded.owner_id,
                    fencing_token=fencing_token+1, expires_utc=excluded.expires_utc
                WHERE expires_utc <= ? RETURNING fencing_token""", (key, owner, now + ttl_s, now)).fetchone()
            return Lease(key, owner, row[0]) if row else None

    def release(self, lease, *, deadline=None):
        with self._db(deadline, write=True) as db:
            db.execute("""UPDATE qualification_lease SET expires_utc=0
                          WHERE cache_key=? AND owner_id=? AND fencing_token=?""",
                       (lease.cache_key, lease.owner_id, lease.fencing_token))

    def publish(self, lease, identity, receipt, simulated, *, deadline=None, register=None):
        with self._db(deadline, write=True) as db:
            row = db.execute("""SELECT expires_utc FROM qualification_lease
                                WHERE cache_key=? AND owner_id=? AND fencing_token=?""",
                             (lease.cache_key, lease.owner_id, lease.fencing_token)).fetchone()
            if not row or row[0] <= time.time() or canonical_digest(identity) != lease.cache_key:
                raise QualificationError("MQ_LEASE_LOST")
            _validate_receipt(receipt, identity, lease.cache_key, simulated)
            db.execute("INSERT INTO qualification_cache VALUES (?,?,?,?,?,?)",
                       (lease.cache_key, identity["host_fingerprint"], canonical_digest(receipt),
                        json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        receipt["verified_utc"], identity["validation_protocol"]))
            if register:
                register(receipt)
            if row[0] <= time.time():
                raise QualificationError("MQ_LEASE_LOST")
            db.execute("UPDATE qualification_lease SET expires_utc=0 WHERE cache_key=?", (lease.cache_key,))


class MicroExecutor(Protocol):
    """One independent session per supplied id. Cleanup must cancel even an in-flight start.

    A live adapter owns Saga/guarded application and must return the ordered writes actually
    exercised, plus independent observations in the same {tier1, tier2, udf} format.
    """
    def start(self, session_id: str, mesh: StructuredMesh) -> tuple[str, str, int]: ...
    def configure(self, session_id: str, request: QualificationRequest) -> dict: ...
    def readback(self, session_id: str) -> dict: ...
    def solve(self, session_id: str, steps: int) -> int: ...
    def cold_reload(self, session_id: str) -> dict: ...
    def cleanup(self, session_id: str) -> None: ...


class FakeMicroExecutor:
    """Offline only. Use an isolated cache root. Simulated receipts cannot satisfy live requests."""

    def __init__(self, host_fingerprint, fluent_build, service_pack, *, delays=None, skip_path=None):
        self.version = host_fingerprint, fluent_build, service_pack
        self.delays = delays or {}
        self.skip_path = skip_path
        self.sessions = {}
        self.started = []
        self.cleaned = []

    def start(self, session_id, mesh):
        mesh.validate()
        self.started.append(session_id)
        self.sessions[session_id] = {}
        time.sleep(self.delays.get("start", 0))
        return self.version

    def configure(self, session_id, request):
        time.sleep(self.delays.get("configure", 0))
        applied = deepcopy(_targets(request))
        applied["tier2"] = [op for op in applied["tier2"] if op["path"] != self.skip_path]
        self.sessions[session_id].update(applied)
        return applied

    def readback(self, session_id):
        return deepcopy(self.sessions[session_id])

    def solve(self, session_id, steps):
        time.sleep(self.delays.get("solve", 0))
        return steps

    def cold_reload(self, session_id):
        time.sleep(self.delays.get("cold_reload", 0))
        return json.loads(json.dumps(self.sessions[session_id], allow_nan=False))

    def cleanup(self, session_id):
        self.sessions.pop(session_id, None)
        self.cleaned.append(session_id)


def _bounded(call, deadline, *, cleanup=False):
    """Never join a blocked driver on timeout. Only the waiting caller can publish evidence."""
    done = Event()
    result = []
    errors = []

    def run():
        try:
            result.append(call())
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    if not cleanup:
        _remaining(deadline)
    Thread(target=run, daemon=True).start()
    if not done.wait(_remaining(deadline)):
        raise QualificationError("MQ_TIMEOUT", Status.TIMEOUT)
    _remaining(deadline)
    if errors:
        raise errors[0]
    return result[0]


def _probe(executor, request, mesh, targets, deadline):
    session_id = uuid4().hex
    expected = canonical_digest(targets)
    # Reserve cancellation dispatch inside the same budget, including on coarse Windows timers.
    stop = deadline - min(.04, .05 * _remaining(deadline))

    def execute():
        _remaining(stop)
        version = executor.start(session_id, mesh)
        _remaining(stop)
        if (version != (request.host_fingerprint, request.fluent_build, request.service_pack)
                or type(version[2]) is not int):
            raise QualificationError("MQ_VERSION_MISMATCH")
        applied = executor.configure(session_id, deepcopy(request))
        _remaining(stop)
        if not isinstance(applied, dict) or canonical_digest(applied) != expected:
            raise QualificationError("MQ_NOT_EXERCISED")
        if canonical_digest(executor.readback(session_id)) != expected:
            raise QualificationError("MQ_READBACK_MISMATCH")
        _remaining(stop)
        steps = executor.solve(session_id, 3)
        _remaining(stop)
        if type(steps) is not int or steps != 3:
            raise QualificationError("MQ_SOLVE_FAILED")
        if canonical_digest(executor.cold_reload(session_id)) != expected:
            raise QualificationError("MQ_COLD_RELOAD_MISMATCH")
        return steps

    try:
        return _bounded(execute, stop)
    except OSError as exc:
        raise QualificationError("MQ_EXECUTOR_UNAVAILABLE", Status.UNAVAILABLE) from exc
    finally:
        # Dispatch even if scheduling exhausted the reserve. Never grant a fresh budget.
        try:
            _bounded(lambda: executor.cleanup(session_id), deadline, cleanup=True)
        except Exception as exc:
            _remaining(deadline)
            raise QualificationError("MQ_CLEANUP_FAILED") from exc


def qualify(request: QualificationRequest, executor: MicroExecutor, *, sink: QualificationSink | None = None,
            cache_root: str | Path | None = None, cache_file: Path | None = None,
            timeout_s: float = 30.0, templates=TEMPLATES) -> QualificationResult:
    """One wall-clock budget, including lease contention and registration. No implicit simulator."""
    started = time.monotonic()
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        return QualificationResult(Status.TIMEOUT, "MQ_TIMEOUT")
    deadline = started + timeout_s

    def register(receipt):
        if sink is not None:
            try:
                _bounded(lambda: sink.record(deepcopy(receipt)), deadline)
            except Exception as exc:
                _remaining(deadline)
                raise QualificationError("MQ_RECORD_FAILED") from exc

    try:
        request = deepcopy(request)
        signature = extract_topology_signature(request.spec)
        template = select_template(signature, templates)
        targets = _targets(request)
        identity = _identity(request, template, signature, targets)
        key = canonical_digest(identity)
        simulated = isinstance(executor, FakeMicroExecutor)
        if simulated and cache_root is None:
            raise QualificationError("MQ_SIMULATION_ROOT_REQUIRED")
        cache = QualificationCache(cache_root or ".omp/runtime/profiles", request.host_fingerprint,
                                   deadline=deadline, cache_file=cache_file)
        while True:
            receipt = cache.lookup(identity, simulated, deadline=deadline)
            if receipt:
                register(receipt)
                return QualificationResult(Status.API_QUALIFIED, receipt=receipt, cache_hit=True)
            lease = cache.acquire(key, _remaining(deadline), deadline=deadline)
            if lease:
                break
            time.sleep(min(.02, _remaining(deadline)))

        release = True
        try:
            # A previous owner can have committed between our lookup and acquisition.
            receipt = cache.lookup(identity, simulated, deadline=deadline)
            if receipt:
                register(receipt)
                return QualificationResult(Status.API_QUALIFIED, receipt=receipt, cache_hit=True)
            steps = _probe(executor, request, generate_mesh(signature), targets, deadline)
            receipt = dict(identity, cache_key=key, qual_id=uuid4().hex, status=Status.API_QUALIFIED.value,
                           steps=steps, simulated=simulated, verified_utc=datetime.now(timezone.utc).isoformat())
            cache.publish(lease, identity, receipt, simulated, deadline=deadline, register=register)
            release = False
            return QualificationResult(Status.API_QUALIFIED, receipt=receipt)
        except QualificationError as exc:
            # Lease expiry already coincides with the deadline. Never enqueue another
            # synchronous disk flush on the timeout path after cancelling the driver.
            release = exc.status != Status.TIMEOUT
            raise
        finally:
            if release and time.monotonic() < deadline:
                cache.release(lease, deadline=deadline)
    except TopologyError as exc:
        return QualificationResult(Status.UNSUPPORTED, str(exc))
    except QualificationError as exc:
        return QualificationResult(exc.status, exc.code)
    except (sqlite3.Error, OSError) as exc:
        if time.monotonic() >= deadline:
            return QualificationResult(Status.TIMEOUT, "MQ_TIMEOUT")
        if getattr(exc, "sqlite_errorcode", 0) & 0xff in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return QualificationResult(Status.FAILED, "MQ_CACHE_CORRUPT")
        return QualificationResult(Status.UNAVAILABLE, "MQ_CACHE_UNAVAILABLE")
    except Exception:
        return QualificationResult(Status.FAILED, "MQ_EXECUTION_FAILED")
