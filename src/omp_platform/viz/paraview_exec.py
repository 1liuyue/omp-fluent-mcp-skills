"""Offline pvbatch/1 driver. Only the operator selects the executable and root."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path, PureWindowsPath
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
from typing import Literal

import numpy as np
from PIL import Image
from pydantic import StrictInt, model_validator

from omp_platform.jobs.batch_runner import _attach_windows_job_object, _close_windows_job_object
from omp_platform.security import PathSecurityError, atomic_copy_file, build_minimal_env, resolve_confined_path
from omp_platform.store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .audit import check_image_content, effective_dpi
from .vizspec import Digest, Frozen, Name, Positive, digest

_WORKER = Path(__file__).with_name("_pv_worker.py").resolve()


def _safe(value):
    if any(c in value for c in ";&|`\r\n\x00"):
        raise ValueError("PV_UNSAFE_ARGUMENT")


class PVBatch(Frozen):
    schema_version: Literal["pvbatch/1"] = "pvbatch/1"
    input_path: Name
    output_png: Name
    field_name: Name
    association: Literal["POINTS", "CELLS"] = "POINTS"
    title: str = ""
    width_pt: Positive = 288
    height_pt: Positive = 216
    dpi: StrictInt = 600
    direct_rgb: bool = False
    camera: tuple[float, float] | None = None
    frame: tuple[float, float, Positive] | None = None

    @model_validator(mode="after")
    def validate_arguments(self):
        for arg in (self.input_path, self.output_png, self.field_name):
            _safe(arg)
        for arg in (self.input_path, self.output_png):
            path = PureWindowsPath(arg)
            if path.anchor or ".." in path.parts or ":" in arg or path.is_reserved():
                raise ValueError("PV_PATH_ESCAPE")
        if not self.output_png.lower().endswith(".png"):
            raise ValueError("PV_INVALID_OUTPUT")
        if (self.dpi < 1 or self.dpi > 4800 or math.prod(self.resolution) > 64_000_000
                or max(self.resolution) > 32768):
            raise ValueError("PV_INVALID_RESOLUTION")
        return self

    @property
    def resolution(self):
        return tuple(math.ceil(v*self.dpi/72) for v in (self.width_pt, self.height_pt))


class PVProbe(Frozen):
    state: Literal["available", "unavailable"] = "unavailable"
    verdict: Verdict = Verdict.UNKNOWN
    executable: str | None = None
    reason: str | None = None


class PVReceipt(Frozen):
    state: Literal["unavailable", "failed", "rendered"]
    verdict: Verdict
    reason: str | None = None
    returncode: int | None = None
    batch_sha256: Digest
    input_sha256: Digest | None = None
    image_sha256: Digest | None = None
    output_png: str | None = None
    pixels: tuple[int, int] | None = None
    dpi_effective: float | None = None
    camera_state: dict | None = None


def probe_pvpython(custom_path=None) -> PVProbe:
    """Honor the same machine-local executable selection during discovery and execution."""
    if custom_path is None:
        try:
            from omp_fluent_mcp.config import load_config
            custom_path = load_config().pvpython or None
        except ImportError:
            pass
        except (ValueError, OSError):
            return PVProbe(reason="PV_INVALID_CONFIG")
    candidate = shutil.which("pvpython") if custom_path is None else str(custom_path)
    if candidate is None:
        return PVProbe(reason="PV_UNAVAILABLE")
    try:
        _safe(candidate)
    except ValueError:
        return PVProbe(reason="PV_INVALID_EXECUTABLE")
    path = Path(candidate)
    if not path.is_absolute():
        found = shutil.which(candidate) if path.name == candidate else None
        if not found:
            return PVProbe(reason="PV_INVALID_EXECUTABLE")
        path = Path(found)
    if (not path.is_file() or not os.access(path, os.X_OK)
            or (os.name == "nt" and path.suffix.lower() != ".exe")):
        return PVProbe(reason="PV_INVALID_EXECUTABLE")
    if os.name == "nt":
        import ctypes
        binary_type = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetBinaryTypeW(str(path.resolve()), ctypes.byref(binary_type)):
            return PVProbe(reason="PV_INVALID_EXECUTABLE")
    return PVProbe(state="available", verdict=MECHANICAL_MAX_VERDICT, executable=str(path.resolve()))


def _confine(path, root):
    try:
        return resolve_confined_path(path, [root])
    except (PathSecurityError, OSError) as exc:
        raise ValueError("PV_PATH_ESCAPE") from exc


def _run(executable, job, timeout_s):
    # New process group on POSIX, kill-on-close Job on Windows. No inherited pipes
    # that could keep communicate() blocked after the renderer has been killed.
    proc = subprocess.Popen([executable, str(_WORKER), "--job", str(job)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            shell=False, cwd=_WORKER.parent, start_new_session=os.name != "nt",
                            env=build_minimal_env(extra={"PV_OFFSCREEN": "1", "PYTHONNOUSERSITE": "1"}))
    handle = _attach_windows_job_object(proc.pid)
    try:
        if os.name == "nt" and not handle:
            raise OSError("PV_JOB_UNAVAILABLE")
        return proc.wait(timeout=timeout_s)
    finally:
        _close_windows_job_object(handle)
        if proc.poll() is None:
            if os.name != "nt":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.kill()
            proc.wait()


def execute_pvbatch(batch: PVBatch, root, *, custom_path=None, timeout_s=120.) -> PVReceipt:
    batch = PVBatch.model_validate(batch.model_dump() if isinstance(batch, PVBatch) else batch)
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("PV_INVALID_TIMEOUT")
    base = Path(root).resolve(strict=True)
    source = _confine(batch.input_path, base)
    dest = _confine(batch.output_png, base)
    if source == dest:
        raise ValueError("PV_PATH_ESCAPE")
    probe = probe_pvpython(custom_path)
    identity = digest(batch.model_dump())
    if not probe.executable:
        return PVReceipt(state="unavailable", verdict=Verdict.UNKNOWN, reason=probe.reason, batch_sha256=identity)

    def failed(reason, code=None):
        return PVReceipt(state="failed", verdict=Verdict.FAIL, reason=reason,
                         batch_sha256=identity, returncode=code)

    if not source.is_file():
        return failed("PV_INPUT_MISSING")
    original = sha256_file(source)
    with TemporaryDirectory(dir=base) as temp:
        stage = Path(temp)
        png = stage / "output.png"
        job = stage / "batch.json"
        payload = dict(batch.model_dump(), input_path=str(source), output_png=str(png),
                       resolution=batch.resolution)
        job.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            code = _run(probe.executable, job, timeout_s)
        except subprocess.TimeoutExpired:
            return failed("PV_TIMEOUT")
        except OSError:
            return failed("PV_INVALID_EXECUTABLE")
        if code:
            return failed("PV_EXIT_NONZERO", code)
        if not _confine(png, stage).is_file():
            return failed("PV_OUTPUT_MISSING", code)
        try:
            with Image.open(png) as image:
                dpi = effective_dpi(image.size, batch.width_pt, batch.height_pt)
                if image.format != "PNG" or image.size != batch.resolution or dpi < batch.dpi:
                    return failed("PV_INVALID_RESOLUTION", code)
                if check_image_content(np.asarray(image.convert("RGBA")))["verdict"] != MECHANICAL_MAX_VERDICT:
                    return failed("PV_BLANK_IMAGE", code)
        except (ValueError, OSError):
            return failed("PV_INVALID_IMAGE", code)
        if sha256_file(source) != original:
            return failed("PV_INPUT_CHANGED", code)
        state = None
        if batch.frame:
            try:
                state = json.loads((stage / "camera.json").read_bytes())
                actual = [*state["center"][:2], state["parallel_scale"]]
                if not np.allclose(actual, batch.frame, rtol=1.e-7, atol=1.e-13):
                    return failed("PV_CAMERA_DRIFT", code)
            except (OSError, KeyError, TypeError, ValueError):
                return failed("PV_CAMERA_MISSING", code)
        sha = sha256_file(png)
        atomic_copy_file(png, _confine(dest, base))
        if sha256_file(dest) != sha:
            return failed("PV_OUTPUT_CHANGED", code)
        return PVReceipt(state="rendered", verdict=MECHANICAL_MAX_VERDICT, returncode=code,
                         input_sha256=original, batch_sha256=identity, output_png=batch.output_png,
                         image_sha256=sha, pixels=batch.resolution, dpi_effective=dpi, camera_state=state)
