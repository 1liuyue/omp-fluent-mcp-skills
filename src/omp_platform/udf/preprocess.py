"""Isolated, reproducible preprocessing of a closed set of Fluent C headers."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import threading

from omp_platform.security import build_minimal_env
from omp_platform.utils import sha256_file
from .ast_sandbox import (
    NUMERIC, UdfError, _SIGNATURES, audit_expanded_c_ast, audit_source_bytes, clean_directives,
)

# A trusted ABI adapter supplies the numeric accessors at link time. Never
# substitute fabricated field values or a fake face count into the audited unit.
_HEADERS = {
    "udf.h": "\n".join(
        f"#define {kind}({','.join(params)}) {fmt.format(*params)}"
        for kind, fmt in _SIGNATURES.items()
        for params in ["NCTDE" if kind == "DEFINE_SOURCE" else "NAB"]
    ) + """
#define real double
#define face_t int
#define cell_t int
#define begin_f_loop(f,t) for ((f)=0; (f)<udf_face_count(t); ++(f))
#define end_f_loop(f,t) ;
#define F_PROFILE(f,t,i) udf_profile(t,i)[f]
#define MAX(a,b) fmax((a),(b))
#define MIN(a,b) fmin((a),(b))
""" + "".join(f"#define {n}(c,t) udf_{n}(c,t)\n" for n in sorted(NUMERIC) if n.startswith(("C_", "F_")) and n != "F_PROFILE"),
    "float.h": "#define DBL_MAX 1.7976931348623157e308\n#define FLT_MAX 3.402823466e38F\n",
    "math.h": "#define M_PI 3.14159265358979323846\n",
}


@dataclass(frozen=True)
class ExpandedTranslationUnit:
    expanded_source: str
    expanded_sha256: str
    preprocessor_config_sha256: str
    source_sha256: str
    entries: tuple[tuple[str, str], ...]


def resolve_preprocessor(tool=None) -> Path:
    if tool is None:
        root = os.getenv("AWP_ROOT242")
        bundled = Path(root) / "fluent/ntbin/clang/bin/clang-cl.exe" if root else None
        tool = bundled if bundled and bundled.is_file() else shutil.which("clang-cl" if os.name == "nt" else "gcc")
    if not tool or not Path(tool).is_absolute() or not Path(tool).is_file():
        raise UdfError("UDF_PREPROCESSOR_UNAVAILABLE")
    return Path(tool).resolve()


def validate_build_path(path):
    raw = str(Path(path).absolute())
    if len(raw) > 180 or not raw.isascii() or any(ch.isspace() for ch in raw):
        raise UdfError("S2_BUILD_PATH_INVALID")


def _limits():
    import resource
    for kind, size in ((resource.RLIMIT_CPU, 20), (resource.RLIMIT_AS, 2 * 1024**3),
                       (resource.RLIMIT_FSIZE, 64 * 1024**2), (resource.RLIMIT_NOFILE, 128)):
        resource.setrlimit(kind, (size, size))


def _windows_job(proc):
    import win32job
    import win32api

    job = win32job.CreateJobObject(None, "")
    info_class = win32job.JobObjectExtendedLimitInformation
    info = win32job.QueryInformationJobObject(job, info_class)
    info["BasicLimitInformation"].update(
        LimitFlags=(win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
                    | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS),
        ActiveProcessLimit=8,
    )
    info["JobMemoryLimit"] = 1024**3
    win32job.SetInformationJobObject(job, info_class, info)
    handle = win32api.OpenProcess(0x0100 | 0x0001 | 0x0800, False, proc.pid)
    win32job.AssignProcessToJobObject(job, handle)
    if ctypes.windll.ntdll.NtResumeProcess(ctypes.c_void_p(int(handle))) != 0:
        raise UdfError("UDF_SANDBOX_UNAVAILABLE")
    return job


def run_isolated(command, cwd: Path, timeout=25) -> bytes:
    """Only trusted tool executables. Start suspended until Windows containment is in force."""
    windows = os.name == "nt"
    validate_build_path(cwd)
    try:
        env = build_minimal_env(base_env={k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ},
                                extra={"TEMP": str(cwd), "TMP": str(cwd), "TMPDIR": str(cwd),
                                       "PATH": str(Path(command[0]).parent)})
        if not env or not Path(command[0]).is_absolute():
            raise UdfError("UDF_SANDBOX_UNAVAILABLE")
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=0x08000004 if windows else 0,
                              start_new_session=not windows, preexec_fn=None if windows else _limits) as proc:
            job = None

            def terminate():
                if windows:
                    if job:
                        import win32job
                        win32job.TerminateJobObject(job, 1)
                    else:
                        proc.kill()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

            timer = threading.Timer(timeout, terminate)
            try:
                if windows:
                    job = _windows_job(proc)
                timer.start()
                output = proc.stdout.read(4 * 1024**2 + 1)
                if len(output) > 4 * 1024**2 or proc.wait(timeout=timeout):
                    raise UdfError("UDF_TOOL_FAILED")
                return output
            finally:
                timer.cancel()
                if timer.ident:
                    timer.join()
                terminate()
                if job:
                    job.Close()
    except UdfError:
        raise
    except Exception as exc:
        raise UdfError("UDF_SANDBOX_UNAVAILABLE") from exc


def preprocess_source(source: str, *, tool=None, entries=()) -> ExpandedTranslationUnit:
    """Second barrier, also usable independently for adversarial macro probes."""
    exe = resolve_preprocessor(tool)
    if not entries:
        entries = audit_source_bytes(source.encode()).entries
    text = clean_directives(source, allow_macros=True)
    flags = (["/nologo", "/TC", "/EP", "/X", "/Iinclude"] if exe.stem.lower() == "clang-cl"
             else ["-E", "-P", "-nostdinc", "-Iinclude", "-x", "c"])
    config = dict(flags=flags, tool=sha256_file(exe), headers=_HEADERS,
                  directives=[line.strip() for line in text.splitlines() if line.lstrip().startswith("#")])
    digest = sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            validate_build_path(root / "include/float.h")
            inc = root / "include"
            inc.mkdir()
            for name, content in _HEADERS.items():
                header = inc / name
                header.write_bytes(content.encode())
                header.chmod(0o444)
            inc.chmod(0o555)
            try:
                (root / "input.c").write_bytes(text.encode())
                raw = run_isolated([str(exe), *flags, "input.c"], root)
                expanded = raw.decode("utf-8").replace("\r\n", "\n")
                if sha256_file(exe) != config["tool"]:
                    raise UdfError("UDF_TOOLCHAIN_CHANGED")
            finally:
                inc.chmod(0o700)
                for name in _HEADERS:
                    (inc / name).chmod(0o600)
    except (OSError, UnicodeError) as exc:
        raise UdfError("UDF_SANDBOX_UNAVAILABLE") from exc
    audit = audit_expanded_c_ast(expanded, entries=entries)
    if audit.violations:
        raise UdfError(audit.violations[0])
    return ExpandedTranslationUnit(expanded, audit.source_sha256, digest, sha256(source.encode()).hexdigest(),
                                   audit.entries)
