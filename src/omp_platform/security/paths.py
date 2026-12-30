"""Strict path confinement rejecting UNC, ADS, symlinks, Windows junctions, and escapes."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from ..utils import sha256_file

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


class PathSecurityError(ValueError):
    """Raised when a path violates confinement or filesystem safety rules."""


if os.name == 'nt':
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _get_info = ctypes.WinDLL('kernel32', use_last_error=True).GetFileInformationByHandleEx
    _get_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _get_info.restype = wintypes.BOOL


def file_stamp(path: Path, *, exclusive: bool = False) -> tuple[int, ...]:
    """Short-lived race witness, never a substitute for a content hash.

    Windows stat().st_ctime is *creation* time. FILE_BASIC_INFO.ChangeTime
    observes same-length writes even if the writer restores LastWriteTime.
    """
    if os.name == 'nt':
        with path.open('rb') as stream:
            fd = stream.fileno()
            st = os.fstat(fd)
            info = (ctypes.c_int64 * 5)()  # four LARGE_INTEGER times, DWORD attributes + padding
            if not _get_info(msvcrt.get_osfhandle(fd), 0, info, ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            changed = info[3]
    else:
        st = path.stat()
        changed = st.st_ctime_ns
    if not stat.S_ISREG(st.st_mode) or exclusive and st.st_nlink != 1:
        raise PathSecurityError(f'Non-regular or aliased evidence file: {path.name}')
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, changed


def _has_ads_colon(raw: str) -> bool:
    # Allow Windows drive letter colon at index 1 only
    rest = raw[2:] if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha() else raw
    return ":" in rest


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def resolve_confined_path(
    target: str | Path,
    allowed_roots: Sequence[str | Path],
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve ``target`` and enforce that it stays strictly inside ``allowed_roots``.

    Blocks:
    - UNC network paths (leading double backslash or double slash)
    - Windows Alternate Data Streams (extra ``:``)
    - Symlinks and Windows NTFS junctions / reparse points along any existing component
    - Escapes outside ``allowed_roots`` after ``os.path.realpath`` resolution
    """
    raw = str(target)
    if not raw.strip():
        raise PathSecurityError("Empty path is forbidden.")
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise PathSecurityError(f"UNC network paths are forbidden: {raw!r}")
    if _has_ads_colon(raw):
        raise PathSecurityError(f"Alternate Data Stream syntax is forbidden: {raw!r}")
    if len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] not in ("\\", "/"):
        raise PathSecurityError(f"Windows drive-relative paths are forbidden: {raw!r}")

    roots = [Path(os.path.realpath(str(r))) for r in allowed_roots]
    if not roots:
        raise PathSecurityError("At least one allowed root must be specified.")

    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = roots[0] / candidate

    # First check logical realpath containment against trusted roots
    resolved = Path(os.path.realpath(str(candidate)))
    matched_root: Path | None = None
    for root in roots:
        try:
            resolved.relative_to(root)
            matched_root = root
            break
        except ValueError:
            continue
    if matched_root is None:
        raise PathSecurityError(f"Path escapes allowed roots: {resolved}")

    # Walk every component strictly below the trusted root to reject symlinks & junctions
    # without falsely blocking OS-level mount/sync roots (e.g. OneDrive reparse points above root).
    raw_roots = [Path(r).resolve() if not _is_reparse_or_symlink(Path(r)) else Path(os.path.abspath(str(r))) for r in allowed_roots]
    walk_started = False
    for r_cand in (matched_root, *raw_roots):
        try:
            rel_parts = candidate.relative_to(r_cand).parts
        except ValueError:
            continue
        # Only relative_to can signal a nonmatching root. PathSecurityError is
        # itself a ValueError and must propagate even for links inside the root.
        cur = r_cand
        walk_started = True
        for part in rel_parts:
            cur = cur / part
            if part != ".." and _is_reparse_or_symlink(cur):
                raise PathSecurityError(f"Symlink or Windows junction/reparse point is forbidden: {cur}")
        break

    if not walk_started:
        # Candidate traversed outside root via '..' or an external symlink before re-entering root
        parts = candidate.parts
        if parts:
            cur = Path(parts[0])
            for part in parts[1:]:
                cur = cur / part
                if part != ".." and _is_reparse_or_symlink(cur):
                    raise PathSecurityError(f"Symlink or Windows junction/reparse point is forbidden: {cur}")

    if must_exist and not resolved.exists():
        raise PathSecurityError(f"Required path does not exist: {resolved}")
    return resolved


def _replace_with_retry(src: Path, dst: Path, *, max_attempts: int = 8) -> None:
    """Call os.replace with short backoff for transient Windows NTFS WinError 5/32 locks."""
    delay = 0.01
    for attempt in range(max_attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= max_attempts:
                raise
            time.sleep(delay)
            delay = min(delay * 1.6, 0.1)


def atomic_write_text(path: str | Path, content: str, *, encoding: str = "utf-8") -> Path:
    """Atomically write UTF-8 text via a unique temp file + fsync + os.replace."""
    target = Path(path)
    if _is_reparse_or_symlink(target):
        raise PathSecurityError(f"Refusing to overwrite symlink/junction target: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def atomic_write_json(path: str | Path, payload: Any, *, indent: int = 2) -> Path:
    """Atomically write UTF-8 formatted JSON with symlink guard, fsync, and NTFS retry."""
    return atomic_write_text(path, json.dumps(payload, indent=indent, ensure_ascii=False) + "\n")


def atomic_copy_file(src: str | Path, dst: str | Path) -> Path:
    """Atomically copy a file to dst via a unique temp file + os.replace (race-safe)."""
    src_path = Path(src)
    dst_path = Path(dst)
    if _is_reparse_or_symlink(dst_path):
        raise PathSecurityError(f"Refusing to overwrite symlink or junction: {dst_path}")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst_path.name}.", suffix=".copy.tmp", dir=dst_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src_path, tmp_path)
        _replace_with_retry(tmp_path, dst_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return dst_path


def stage_verified_input(
    *,
    src_path: str | Path,
    allowed_src_roots: Sequence[str | Path],
    staging_dir: str | Path,
    expected_sha256: str | None = None,
) -> tuple[Path, str]:
    """Copy a confined input file into an owned staging directory and verify SHA-256 (reduces TOCTOU)."""
    safe_src = resolve_confined_path(src_path, allowed_src_roots, must_exist=True)
    if not safe_src.is_file():
        raise PathSecurityError(f"Expected a regular file: {safe_src}")
    dst_dir = Path(os.path.realpath(str(staging_dir)))
    dst_dir.mkdir(parents=True, exist_ok=True)
    staged = dst_dir / safe_src.name
    if _is_reparse_or_symlink(staged):
        raise PathSecurityError(f"Refusing to overwrite symlink/junction at staging target: {staged}")
    if staged.resolve() == safe_src:
        raise PathSecurityError("Staging directory must be distinct from source directory.")
    atomic_copy_file(safe_src, staged)
    digest = sha256_file(staged)
    if expected_sha256 is not None and digest != expected_sha256:
        staged.unlink(missing_ok=True)
        raise PathSecurityError(
            f"Input SHA-256 mismatch for {safe_src.name}: expected {expected_sha256}, got {digest}"
        )
    return staged, digest


def check_udf_build_path(path: str | Path, *, max_length: int = 180) -> Path:
    """Reject Windows-hostile UDF compile directories (spaces, non-ASCII, or near-MAX_PATH lengths)."""
    resolved = Path(path).resolve()
    text = str(resolved)
    if not text.isascii():
        raise ValueError(f'udf_build_path_non_ascii:{text}')
    if any(ch.isspace() for ch in text):
        raise ValueError(f'udf_build_path_contains_whitespace:{text}')
    if len(text) > max_length:
        raise ValueError(f'udf_build_path_too_long:{len(text)}>{max_length}')
    return resolved
