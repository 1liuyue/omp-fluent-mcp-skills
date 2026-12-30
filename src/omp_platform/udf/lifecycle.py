"""One-way UDF build, content-addressed publication and independent reopen checks."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from omp_platform.security import resolve_confined_path
from omp_platform.utils import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .ast_sandbox import UdfError, audit_source_bytes, read_regular
from .pe_audit import UdfAbiProfile, audit_binary
from .preprocess import preprocess_source, resolve_preprocessor, run_isolated, validate_build_path

Hook = tuple[str, str, str]


class UdfState(StrEnum):
    STAGED = "STAGED"
    SOURCE_OK = "SOURCE_OK"
    EXPANDED_OK = "EXPANDED_OK"
    BUILT = "BUILT"
    BINARY_OK = "BINARY_OK"
    PROMOTED = "PROMOTED"
    LOAD_VERIFIED = "LOAD_VERIFIED"
    HOOK_VERIFIED = "HOOK_VERIFIED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class UdfAttestation:
    source_sha256: str
    expanded_sha256: str
    preprocessor_config_sha256: str
    toolchain_sha256: str
    binary_sha256: str
    expected_hooks: tuple[Hook, ...]
    exports: tuple[str, ...]
    binary_path: Path


@dataclass(frozen=True)
class HookCheck:
    verdict: Verdict
    error_code: str | None = None


def _hooks(values):
    result = []
    for item in values:
        if isinstance(item, dict):
            item = (item["name"], item["hook_type"], item["target_zone"])
        if (not isinstance(item, (tuple, list)) or len(item) != 3
                or not all(isinstance(s, str) and s.strip() for s in item)):
            raise UdfError("UDF_HOOK_UNREADABLE")
        result.append(tuple(s.strip() for s in item))
    return tuple(result)


def verify_reopened_udf_hooks(expected_hooks, actual_hooks_reader) -> HookCheck:
    try:
        expected = _hooks(expected_hooks)
        actual = _hooks(actual_hooks_reader())
    except Exception:
        return HookCheck(Verdict.UNKNOWN, "UDF_HOOK_UNREADABLE")
    if not expected or Counter(expected) != Counter(actual):
        return HookCheck(Verdict.FAIL, "UDF_HOOK_DRIFT")
    return HookCheck(MECHANICAL_MAX_VERDICT)


def verify_and_load_promoted_udf(attestation: UdfAttestation, binary_path, loader_cb):
    """The caller supplies the frozen attestation, never a manifest from the reopened case."""
    path = Path(binary_path).absolute()
    try:
        if (path != attestation.binary_path or
                sha256(read_regular(path, 64 * 1024**2)).hexdigest() != attestation.binary_sha256):
            raise UdfError("UDF_BINARY_TAMPERED")
    except (ValueError, OSError) as exc:
        raise UdfError("UDF_BINARY_TAMPERED") from exc
    if loader_cb(path) is not True:
        raise UdfError("UDF_LOAD_UNVERIFIED")
    return MECHANICAL_MAX_VERDICT


# Trusted CRT marker only, with no executable code or dependencies.
_MARKER = b"int _fltused = 0;\n"


def _profile_accessors(exe, root, unit):
    """Compile the fixed 24.2 double-precision node ABI separately from audited C."""
    clang = exe.parent.parent
    fluent = clang.parent.parent
    release = fluent / "fluent24.2.0"
    config = release / "win64/3ddp_node"
    library = config / "fl_mpi2420.lib"
    if not (config / "localize.h").is_file() or clang.name.lower() != "clang" or not library.is_file():
        raise UdfError("UDF_ABI_PROFILE_MISSING")
    sdk = clang / "10/Include/10.0.18362.0"
    includes = [config, *sorted(p for p in (release / "src").iterdir() if p.is_dir()),
                *(release / name / "src" for name in ("cortex", "client", "tgrid", "multiport")),
                release / "multiport/mpi_wrapper/src", fluent / "include",
                clang / "MSVC/14.10.25017/include", clang / "x64/lib/clang/10.0.0/include",
                sdk / "shared", sdk / "ucrt", sdk / "um"]
    bridge = b"""#define _UDF 1
#include <global.h>
#include <entity.h>
#include <mem.h>
int udf_face_count(void *p) { Thread *t = (Thread *)p; return THREAD_N_ELEMENTS(t); }
double *udf_profile(void *p, int i) { Thread *t = (Thread *)p; return &F_PROFILE(0,t,i); }
"""
    prototypes = b"int udf_face_count(void *);\ndouble *udf_profile(void *, int);\n"
    (root / "access.c").write_bytes(bridge)
    source = prototypes + unit.expanded_source.encode()
    (root / "profile.i").write_bytes(source)
    command = [str(exe), "/nologo", "/c", "/O2", "/Gy", "/X", "/DUDF_NT", "/DWIN64", "/DUDF_EXPORTING",
               *("/I" + str(p) for p in includes), "access.c"]
    run_isolated(command, root)
    return library, {"access.c": sha256(bridge).hexdigest(), "profile.i": sha256(source).hexdigest(),
                     "access.obj": sha256_file(root / "access.obj"), str(library): sha256_file(library)}


def _compile(unit, exe, root, platform):
    windows = platform == "windows"
    if windows != (os.name == "nt"):
        raise UdfError("UDF_SANDBOX_UNAVAILABLE")
    target = root / ("libudf.dll" if windows else "libudf.so")
    validate_build_path(target)
    audited = root / "unit.i"
    audited.write_bytes(unit.expanded_source.encode())
    extra = {}
    if windows:
        linker = exe.with_name("lld-link.exe")
        if exe.name.lower() != "clang-cl.exe" or not linker.is_file():
            raise UdfError("UDF_SANDBOX_UNAVAILABLE")
        (root / "marker.i").write_bytes(_MARKER)
        if any(kind == "DEFINE_PROFILE" for _, kind in unit.entries):
            library, extra = _profile_accessors(exe, root, unit)
        source = "profile" if extra else "unit"
        commands = [
            [str(exe), "/nologo", "/c", source + ".i", "marker.i"],
            [str(linker), "/dll", "/noentry", "/nodefaultlib", "/timestamp:0", "/out:" + target.name,
             *["/export:" + name for name, _ in unit.entries], source + ".obj", "marker.obj",
             *(["access.obj", str(library)] if extra else [])],
        ]
    else:
        # Entry names have passed the source and expanded C identifier checks.
        exports = " ".join(f"{name};" for name, _ in unit.entries)
        script = f"{{ global: {exports} local: *; }};\n".encode("ascii")
        (root / "exports.map").write_bytes(script)
        extra["exports.map"] = sha256(script).hexdigest()
        commands = [[str(exe), "-nostdlib", "-shared", "-fPIC", "-Wl,-z,defs",
                     "-Wl,--version-script=exports.map", "-x", "cpp-output", "unit.i", "-o", target.name]]

    def fingerprint():
        parts = [(sha256_file(Path(tool)), flags) for tool, *flags in commands]
        if extra:
            parts.append(sorted(extra.items()))
        return sha256(json.dumps(parts).encode() + (_MARKER if windows else b"")).hexdigest()

    digest = fingerprint()
    for command in commands:
        if (sha256_file(audited) != unit.expanded_sha256 or (windows and (root / "marker.i").read_bytes() != _MARKER)
                or any(sha256_file(root / name) != expected for name, expected in extra.items())):
            raise UdfError("UDF_EXPANDED_TAMPERED")
        run_isolated(command, root)
    if fingerprint() != digest or sha256_file(audited) != unit.expanded_sha256:
        raise UdfError("UDF_TOOLCHAIN_CHANGED")
    return target, digest


def _publish(project, data, unit, binary, report, tools, hooks):
    dest = resolve_confined_path("inputs/udf", [project])
    dest.mkdir(parents=True, exist_ok=True)
    final = dest / report.binary_sha256
    if final.exists():
        raise UdfError("UDF_ALREADY_PROMOTED")
    evidence = UdfAttestation(unit.source_sha256, unit.expanded_sha256, unit.preprocessor_config_sha256,
                              tools, report.binary_sha256, hooks, report.exports, final / binary.name)
    with TemporaryDirectory(dir=dest) as staging:
        folder = Path(staging)
        artifact = folder / binary.name
        artifact.write_bytes(read_regular(binary, 64 * 1024**2))
        if sha256_file(artifact) != evidence.binary_sha256:
            raise UdfError("UDF_BINARY_TAMPERED")
        (folder / "source.c").write_bytes(data)
        (folder / "unit.i").write_bytes(unit.expanded_source.encode())
        (folder / "attestation.json").write_text(json.dumps(asdict(evidence), default=str, sort_keys=True),
                                                  encoding="utf-8")
        for path in folder.iterdir():
            path.chmod(0o444)
        folder.rename(final)
    return evidence


class UdfLifecycle:
    """A failed instance cannot retry or advance. No public transition accepts a built file."""

    def __init__(self):
        self._state = UdfState.STAGED
        self._attestation = None

    @property
    def state(self):
        return self._state

    def _require(self, expected):
        if self.state != expected:
            self._state = UdfState.REJECTED
            raise UdfError("UDF_INVALID_TRANSITION")

    def promote(self, project_root, source_path, *, expected_hooks, profile=None, tool=None):
        self._require(UdfState.STAGED)
        try:
            if Path(source_path).suffix.lower() != ".c":
                raise UdfError("S2_EXTERNAL_BINARY_DENIED")
            if not isinstance(profile, UdfAbiProfile):
                raise UdfError("UDF_ABI_PROFILE_MISSING")
            project = Path(project_root).absolute()
            work = resolve_confined_path("work/udf", [project], must_exist=True)
            path = resolve_confined_path(source_path, [work], must_exist=True)
            validate_build_path(path)
            data = read_regular(path)
            audit = audit_source_bytes(data)
            if audit.violations or not audit.entries:
                raise UdfError(audit.violations[0] if audit.violations else "S2_ENTRY_DENIED")
            hooks = _hooks(expected_hooks)
            if {(name, kind) for name, kind, _ in hooks} != set(audit.entries):
                raise UdfError("UDF_HOOK_DRIFT")
            self._state = UdfState.SOURCE_OK
            exe = resolve_preprocessor(tool)
            unit = preprocess_source(data.decode("utf-8"), tool=exe, entries=audit.entries)
            if unit.source_sha256 != audit.source_sha256 or unit.entries != audit.entries:
                raise UdfError("UDF_EXPANDED_TAMPERED")
            self._state = UdfState.EXPANDED_OK
            with TemporaryDirectory(dir=work) as tmp:
                binary, tools = _compile(unit, exe, Path(tmp), profile.platform)
                self._state = UdfState.BUILT
                report = audit_binary(binary, profile)
                if set(report.exports) != {name for name, _ in audit.entries}:
                    raise UdfError("UDF_EXPORT_MISMATCH")
                self._state = UdfState.BINARY_OK
                if read_regular(path) != data:
                    raise UdfError("S2_FILE_CHANGED")
                self._attestation = _publish(project, data, unit, binary, report, tools, hooks)
            self._state = UdfState.PROMOTED
            return self._attestation
        except UdfError:
            self._state = UdfState.REJECTED
            raise
        except Exception as exc:
            self._state = UdfState.REJECTED
            raise UdfError("UDF_SANDBOX_UNAVAILABLE") from exc

    def load(self, loader_cb):
        self._require(UdfState.PROMOTED)
        try:
            verify_and_load_promoted_udf(self._attestation, self._attestation.binary_path, loader_cb)
            self._state = UdfState.LOAD_VERIFIED
        except Exception:
            self._state = UdfState.REJECTED
            raise

    def verify_hooks(self, actual_hooks_reader):
        self._require(UdfState.LOAD_VERIFIED)
        check = verify_reopened_udf_hooks(self._attestation.expected_hooks, actual_hooks_reader)
        self._state = UdfState.REJECTED if check.error_code else UdfState.HOOK_VERIFIED
        return check


def promote_udf(project_root, source_path, *, expected_hooks, profile=None, tool=None) -> UdfAttestation:
    return UdfLifecycle().promote(project_root, source_path, expected_hooks=expected_hooks, profile=profile, tool=tool)
