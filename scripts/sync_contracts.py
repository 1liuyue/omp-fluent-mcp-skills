"""Idempotent one-command sync for MCP tool surface artifacts, local skill mirrors, and doc gates."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def _sync_agent_skills_mirror() -> list[str]:
    mirror_root = ROOT / ".agents" / "skills"
    if not mirror_root.exists() or mirror_root.is_symlink():
        return []
    synced: list[str] = []
    for src in sorted((ROOT / "skills").rglob("*")):
        if not src.is_file():
            continue
        dst = ROOT / ".agents" / src.relative_to(ROOT)
        if not dst.exists() or src.read_bytes() != dst.read_bytes():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            synced.append(dst.relative_to(ROOT).as_posix())
    return synced


def _run(name: str, args: list[str]) -> dict[str, object]:
    proc = subprocess.run([sys.executable, *args], cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True)
    return {
        "step": name,
        "status": "PASS" if proc.returncode == 0 else "FAIL",
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-800:],
        "stderr_tail": proc.stderr[-800:],
    }


def main() -> int:
    steps: list[dict[str, object]] = []
    steps.append(_run("tool-surface-sync", ["scripts/check_tool_surface.py", "--sync"]))
    synced = _sync_agent_skills_mirror()
    steps.append({"step": "mirror-agent-skills", "status": "PASS", "synced_files": synced})
    steps.append(_run("tool-surface-verify", ["scripts/check_tool_surface.py"]))
    steps.append(_run("docs-drift", ["scripts/check_docs_drift.py"]))
    steps.append(_run("skills", ["scripts/check_skills.py"]))
    steps.append(_run("markdown-links", ["scripts/check_markdown_links.py"]))

    overall = "PASS" if all(s["status"] == "PASS" for s in steps) else "FAIL"
    print(json.dumps({"tool": "sync_contracts.py", "status": overall, "steps": steps}, ensure_ascii=False, indent=2))
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
