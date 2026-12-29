"""Order short authorizations across local ledgers, never external solver calls."""
from __future__ import annotations

from contextlib import contextmanager
from functools import cache
import math
import os
from pathlib import Path
import stat
import tempfile
import threading
import time

import psutil

from ._schema import RunStoreError


_local = threading.local()


@cache
def _account_home():
    """Use the OS account, not USERPROFILE, HOME, a project or a client setting."""
    if os.name == 'nt':
        import ctypes
        # The shell's LocalAppData string can expand the caller's USERPROFILE.
        # Query the process token's actual profile instead (TOKEN_QUERY only).
        handle = ctypes.c_void_p()
        if not ctypes.windll.advapi32.OpenProcessToken(ctypes.c_void_p(-1), 0x0008, ctypes.byref(handle)):
            raise RunStoreError('workstation_account_unavailable')
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = ctypes.c_ulong(len(path))
            if not ctypes.windll.userenv.GetUserProfileDirectoryW(handle, path, ctypes.byref(size)):
                raise RunStoreError('workstation_account_unavailable')
            return Path(path.value)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    import pwd
    return Path(pwd.getpwuid(os.geteuid()).pw_dir)


def _legacy_locations(home):
    # Pre-E processes used tempfile.gettempdir(). These paths can *add* migration
    # holds only. Do not call gettempdir(): it probes by writing a temporary file.
    if os.name == 'nt':
        old = [home / 'AppData' / 'Local' / 'Temp']
        if os.environ.get('LOCALAPPDATA'):
            old.append(Path(os.environ['LOCALAPPDATA']) / 'Temp')
    else:
        old = [Path('/tmp'), Path('/var/tmp')]
    old.extend(Path(p) for p in (tempfile.tempdir, *(os.environ.get(k) for k in ('TMPDIR', 'TEMP', 'TMP'))) if p)
    return old


def _account_paths():
    home = _account_home()
    return home, _legacy_locations(home)


def _plain(path, *, directory=False):
    st = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(st.st_mode) or getattr(st, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not directory and (st.st_nlink != 1 or os.name != 'nt' and st.st_uid != os.geteuid())):
        raise RunStoreError('unsafe_workstation_path')
    return st


def check_directory(path):
    """Walk before opening: even a junction to a local directory is not a new namespace."""
    if not path.is_absolute() or path.drive.startswith('\\\\') or '..' in path.parts:
        raise RunStoreError('unsafe_workstation_path')
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        _plain(current, directory=True)


def workstation_root(*, create=False):
    home, _ = _account_paths()
    root = home / '.omp-fluent-workstation'
    check_directory(home)
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    try:
        info = _plain(root, directory=True)
    except FileNotFoundError:
        if create:
            raise
    else:
        if os.name != 'nt' and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise RunStoreError('unsafe_workstation_permissions')
    return root


def workstation_file(path, *, lock=False, create=False):
    """Open without truncation, reject aliases and compare the handle with its name."""
    try:
        _plain(path)
    except FileNotFoundError:
        if not create:
            raise
    flags = os.O_RDWR if lock else os.O_RDONLY
    flags |= getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        if not os.path.samestat(os.fstat(fd), _plain(path)):
            raise RunStoreError('unsafe_workstation_path')
        return os.fdopen(fd, 'r+b' if lock else 'rb')
    except BaseException:
        os.close(fd)
        raise


def same_process(owner, *, require_exit=False):
    """A mismatched PID cannot write as its predecessor or prove a safe handoff."""
    try:
        pid, started = owner['pid'], owner['process_start']
        if (type(pid) is not int or not 0 < pid <= 0x7fffffff or type(started) not in (int, float)
                or not math.isfinite(started) or started <= 0):
            raise RunStoreError('process_identity_unverified')
        matches = psutil.Process(pid).create_time() == started
        if require_exit and not matches:
            raise RunStoreError('process_identity_unverified')
        return matches
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, KeyError, ValueError, TypeError, OSError, OverflowError) as exc:
        raise RunStoreError('process_identity_unverified') from exc


def try_lock(stream):
    stream.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except PermissionError:
        if os.name != 'nt':
            raise
        return False
    return True


@contextmanager
def execution_fence():
    """Acquire before BEGIN IMMEDIATE. Closing the last file handle releases the lock on death."""
    pid = os.getpid()
    if getattr(_local, 'owner', None) == pid:
        yield
        return
    path = workstation_root(create=True) / 'omp-fluent-execution.lock'
    with workstation_file(path, lock=True, create=True) as stream:
        deadline = time.perf_counter() + 10
        while not try_lock(stream):
            if time.perf_counter() >= deadline:
                raise RunStoreError('execution_fence_busy')
            time.sleep(.01)
        _local.owner = pid
        try:
            yield
        finally:
            _local.owner = None
