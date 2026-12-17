"""L2 Host Resource & Windows Commit Memory Pre-flight Probe.

Measures real host RAM, Windows CommitLimit / CommitTotal / CommitAvailable,
CPU count, and target drive free disk space using stdlib + Win32 ctypes, then
estimates Fluent memory demand for a target cell count and MPI rank count.
"""
from __future__ import annotations

import ctypes
import os
import platform
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", ctypes.c_ulong),
        ("ProcessCount", ctypes.c_ulong),
        ("ThreadCount", ctypes.c_ulong),
    ]


def _probe_windows_memory() -> dict[str, int]:
    stat = _MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        raise OSError("Win32 GlobalMemoryStatusEx failed")

    perf = _PERFORMANCE_INFORMATION()
    perf.cb = ctypes.sizeof(_PERFORMANCE_INFORMATION)
    ok_perf = bool(ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(perf), perf.cb))
    if ok_perf and perf.PageSize > 0:
        page = int(perf.PageSize)
        commit_limit = int(perf.CommitLimit) * page
        commit_total = int(perf.CommitTotal) * page
        commit_avail = max(commit_limit - commit_total, 0)
    else:
        commit_limit = int(stat.ullTotalPageFile)
        commit_avail = int(stat.ullAvailPageFile)
        commit_total = max(commit_limit - commit_avail, 0)

    return {
        "ram_total_bytes": int(stat.ullTotalPhys),
        "ram_available_bytes": int(stat.ullAvailPhys),
        "commit_limit_bytes": commit_limit,
        "commit_total_bytes": commit_total,
        "commit_available_bytes": commit_avail,
    }


def probe_host_bytes(target_dir: str | Path = ".") -> dict[str, int]:
    """Return raw host memory, commit, and free disk byte counters for ``target_dir``."""
    target = Path(target_dir).resolve()
    probe_target = target if target.exists() else target.parent
    disk_free = int(shutil.disk_usage(probe_target).free)
    if platform.system() == "Windows":
        mem = _probe_windows_memory()
        return {
            "available_memory_bytes": mem["ram_available_bytes"],
            "available_commit_bytes": mem["commit_available_bytes"],
            "total_commit_bytes": mem["commit_limit_bytes"],
            "disk_free_bytes": disk_free,
        }
    return {
        "available_memory_bytes": 0,
        "available_commit_bytes": 0,
        "total_commit_bytes": 0,
        "disk_free_bytes": disk_free,
    }


@dataclass
class PreflightReport:
    os: str
    cpu_count: int
    target_path: str
    ram_total_gb: float | None
    ram_available_gb: float | None
    commit_limit_gb: float | None
    commit_used_gb: float | None
    commit_available_gb: float | None
    free_disk_gb: float
    estimated_demand_gb: float | None
    headroom_ratio: float | None
    verdict: str  # "EVIDENCE-COMPLETE" | "WARN" | "FAIL" | "UNKNOWN"
    reasons: list[str]
    recommended_abort_limits: list[dict[str, Any]]
    run_json_host_snippet: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def probe_resources(
    *,
    target_dir: str | Path = ".",
    cell_count: int | None = None,
    cores: int = 4,
    double_precision: bool = True,
    extra_models_factor: float = 1.0,
    min_disk_gb: float = 5.0,
) -> PreflightReport:
    target = Path(target_dir).expanduser().resolve()
    disk = shutil.disk_usage(target if target.exists() else target.parent)
    free_disk_bytes = int(disk.free)
    cpu_count = os.cpu_count() or 1

    gb = 1024.0 ** 3
    free_disk_gb = free_disk_bytes / gb
    est_gb: float | None = None
    headroom: float | None = None
    reasons: list[str] = []

    if platform.system() == "Windows":
        mem = _probe_windows_memory()
        ram_total_gb: float | None = mem["ram_total_bytes"] / gb
        ram_avail_gb: float | None = mem["ram_available_bytes"] / gb
        commit_limit_gb: float | None = mem["commit_limit_bytes"] / gb
        commit_used_gb: float | None = mem["commit_total_bytes"] / gb
        commit_avail_gb: float | None = mem["commit_available_bytes"] / gb
        verdict = "EVIDENCE-COMPLETE"
    else:
        mem = {
            "ram_total_bytes": None,
            "ram_available_bytes": None,
            "commit_limit_bytes": None,
            "commit_total_bytes": None,
            "commit_available_bytes": None,
        }
        ram_total_gb = ram_avail_gb = commit_limit_gb = commit_used_gb = commit_avail_gb = None
        verdict = "UNKNOWN"
        reasons.append("Memory/commit probe is only implemented on Windows; unprobed memory cannot be marked EVIDENCE-COMPLETE.")

    if cell_count is not None and cell_count > 0:
        bytes_per_cell = 2350.0 if double_precision else 1550.0
        est_bytes = (cell_count * bytes_per_cell * max(extra_models_factor, 1.0)) + (1.0 + 0.35 * max(cores, 1)) * gb
        est_gb = est_bytes / gb
        if commit_avail_gb is not None:
            headroom = commit_avail_gb / est_gb
            if headroom < 1.15:
                verdict = "FAIL"
                reasons.append(
                    f"Estimated Fluent commit demand ({est_gb:.2f} GB) exceeds safe margin of "
                    f"available commit ({commit_avail_gb:.2f} GB, ratio={headroom:.2f}x < 1.15x)."
                )
            elif headroom < 1.5 and verdict == "EVIDENCE-COMPLETE":
                verdict = "WARN"
                reasons.append(
                    f"Tight commit headroom: demand {est_gb:.2f} GB vs available {commit_avail_gb:.2f} GB ({headroom:.2f}x)."
                )

    if free_disk_gb < min_disk_gb:
        verdict = "FAIL"
        reasons.append(f"Free disk ({free_disk_gb:.2f} GB) below minimum {min_disk_gb:.2f} GB.")
    elif free_disk_gb < min_disk_gb * 2.0 and verdict == "EVIDENCE-COMPLETE":
        verdict = "WARN"
        reasons.append(f"Low free disk headroom ({free_disk_gb:.2f} GB).")

    if cores > cpu_count:
        if verdict == "EVIDENCE-COMPLETE":
            verdict = "WARN"
        reasons.append(f"Requested cores ({cores}) exceeds logical CPU count ({cpu_count}).")

    recommended_abort = [
        {
            "metric": "commit",
            "threshold": 85.0,
            "units": "%",
            "action": "checkpoint and abort before Windows commit exhaustion",
        },
        {
            "metric": "disk",
            "threshold": round(max(min_disk_gb, 2.0), 2),
            "units": "GB",
            "action": "stop writing checkpoints and free disk space",
        },
    ]

    return PreflightReport(
        os=f"{platform.system()} {platform.release()}",
        cpu_count=cpu_count,
        target_path=str(target),
        ram_total_gb=round(ram_total_gb, 2) if ram_total_gb is not None else None,
        ram_available_gb=round(ram_avail_gb, 2) if ram_avail_gb is not None else None,
        commit_limit_gb=round(commit_limit_gb, 2) if commit_limit_gb is not None else None,
        commit_used_gb=round(commit_used_gb, 2) if commit_used_gb is not None else None,
        commit_available_gb=round(commit_avail_gb, 2) if commit_avail_gb is not None else None,
        free_disk_gb=round(free_disk_gb, 2),
        estimated_demand_gb=round(est_gb, 2) if est_gb is not None else None,
        headroom_ratio=round(headroom, 2) if headroom is not None else None,
        verdict=verdict,
        reasons=reasons,
        recommended_abort_limits=recommended_abort,
        run_json_host_snippet={
            "os": f"{platform.system()} {platform.release()}",
            "cpu_count": cpu_count,
            "ram_total_bytes": mem["ram_total_bytes"],
            "commit_limit_bytes": mem["commit_limit_bytes"],
            "free_disk_bytes": free_disk_bytes,
        },
    )
