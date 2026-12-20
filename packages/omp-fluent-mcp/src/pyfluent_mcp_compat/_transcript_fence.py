"""Temporary transcript callback and Scheme sentinel fence for report commands."""
from __future__ import annotations

import asyncio
import re
import threading
import uuid
from typing import Any

_TRANSCRIPT_FENCE_TOKENS = ("results.report.", "mesh.quality(", "mesh.check(")
_WS_RE = re.compile(r"\s+")


def _norm_line(line: str) -> str:
    return _WS_RE.sub(" ", line.strip())


def _is_ordered_subsequence(needle: list[str], haystack: list[str]) -> bool:
    if not needle:
        return True
    idx = 0
    for item in haystack:
        if item == needle[idx]:
            idx += 1
            if idx == len(needle):
                return True
    return False


def _trim_blank_lines(text: str) -> list[str]:
    lines = text.splitlines()
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    end = len(lines)
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _merge_transcript_capture(stdout: str, captured: str) -> str:
    """Merge late-arriving gRPC transcript chunks without duplicating report lines."""
    if not captured.strip():
        return stdout
    if not stdout.strip():
        return captured
    out_norm = stdout.replace("\r\n", "\n")
    cap_norm = captured.replace("\r\n", "\n")
    if cap_norm.strip() in out_norm:
        return stdout
    out_lines = _trim_blank_lines(out_norm)
    cap_lines = _trim_blank_lines(cap_norm)
    if not cap_lines:
        return stdout
    if not out_lines:
        return captured
    out_key = [_norm_line(ln) for ln in out_lines]
    cap_key = [_norm_line(ln) for ln in cap_lines]
    if len(out_key) <= len(cap_key) and cap_key[: len(out_key)] == out_key:
        return captured
    cap_nonempty = [ln for ln in cap_key if ln]
    out_nonempty = [ln for ln in out_key if ln]
    if _is_ordered_subsequence(cap_nonempty, out_nonempty):
        return stdout
    max_k = min(len(out_key), len(cap_key))
    overlap = 0
    for k in range(max_k, 0, -1):
        if out_key[-k:] == cap_key[:k]:
            overlap = k
            break
    if overlap:
        tail = cap_lines[overlap:]
        if not tail:
            return stdout
        prefix = stdout if stdout.endswith("\n") else f"{stdout}\n"
        return prefix + "\n".join(tail) + "\n"
    prefix = stdout if stdout.endswith("\n") else f"{stdout}\n"
    return prefix + captured.lstrip("\r\n")


class _ReportTranscriptFence:
    """Temporary transcript callback + Scheme sentinel fence for report commands."""

    def __init__(self, transcript: Any, scheme: Any) -> None:
        self._transcript = transcript
        self._scheme = scheme
        self._marker = f"__OMP_TRANSCRIPT_FENCE_{uuid.uuid4().hex}__"
        self._chunks: list[str] = []
        self._fence_seen = threading.Event()
        self._cb_id: str | None = None

    def start(self) -> bool:
        def _on_transcript(chunk: Any) -> None:
            text = str(chunk)
            if self._marker in text:
                before, _, _ = text.partition(self._marker)
                if before:
                    self._chunks.append(before)
                self._fence_seen.set()
                return
            if not self._fence_seen.is_set():
                self._chunks.append(text)

        try:
            self._cb_id = self._transcript.register_callback(_on_transcript, keep_new_lines=True)
            return True
        except Exception:  # noqa: BLE001 - fail-soft, leave run_code stdout intact
            return False

    async def flush(self, timeout_s: float = 2.0) -> str:
        try:
            await asyncio.to_thread(
                self._scheme.eval,
                f'(begin (display "{self._marker}") (newline))',
            )
            await asyncio.to_thread(self._fence_seen.wait, timeout_s)
        except Exception:  # noqa: BLE001 - best-effort fence
            pass
        return "".join(self._chunks)

    def close(self) -> None:
        if self._cb_id is not None:
            try:
                self._transcript.unregister_callback(self._cb_id)
            except Exception:  # noqa: BLE001
                pass
            self._cb_id = None
