"""Closed-loop publication figure pipeline (compose -> 4-Pass audit -> autofix).

Combines ``scripts/figure_composer.py``, ``scripts/journal_figure_audit.py``,
and ``omp_platform/vision_critic.py`` into a single deterministic autofix loop
so publication figures are composed, audited (DPI, BBox, PDF size, colormap,
colorblind CVD strip, sparse whitespace), and automatically repaired up to
``max_autofix`` rounds before returning native-DPI crops for final visual QA.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from .vision_critic import critique_figure

_REPO_ROOT = Path(__file__).resolve().parents[1]
_COMPOSER_SCRIPT = _REPO_ROOT / "scripts" / "figure_composer.py"
_AUDIT_SCRIPT = _REPO_ROOT / "scripts" / "journal_figure_audit.py"
_BANNED_COLORMAPS = {"jet", "rainbow", "hsv", "gist_rainbow", "turbo"}


def _sanitize_spec(spec: dict[str, Any], autofix_log: list[str]) -> dict[str, Any]:
    """Pre-flight sanitize a figure_composer spec for known journal violations."""
    patched = json.loads(json.dumps(spec))
    panels = patched.get("panels")
    if isinstance(panels, list):
        for idx, panel in enumerate(panels):
            if not isinstance(panel, dict):
                continue
            cmap = str(panel.get("cmap") or "").strip().lower()
            if cmap in _BANNED_COLORMAPS:
                panel["cmap"] = "viridis"
                autofix_log.append(f"panel[{idx}]: replaced banned colormap {cmap!r} with 'viridis'")
    return patched


def compose_publication_figure(
    *,
    spec: dict[str, Any],
    out_dir: str,
    journal: str = "nature_double",
    max_autofix: int = 2,
    python_executable: str | None = None,
) -> dict[str, Any]:
    """Compose a publication figure, run 4-Pass + Vision Critic audit, and autofix violations."""
    out_path = Path(out_dir).expanduser().resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    py = python_executable or sys.executable
    autofix_log: list[str] = []

    if not _COMPOSER_SCRIPT.is_file():
        return {
            "status": "error",
            "error_code": "script_missing",
            "message": f"figure_composer.py not found at {_COMPOSER_SCRIPT}",
        }

    current_spec = _sanitize_spec(spec, autofix_log)
    current_spec.setdefault("journal", journal)
    current_spec["output_dir"] = str(out_path)
    if "formats" not in current_spec:
        current_spec["formats"] = ["png", "pdf"]

    rounds: list[dict[str, Any]] = []
    final_png: Path | None = None
    final_pdf: Path | None = None
    last_vision: dict[str, Any] | None = None
    last_audit: dict[str, Any] | None = None

    for attempt in range(max(0, int(max_autofix)) + 1):
        spec_file = out_path / f"figure_spec_round{attempt}.json"
        spec_file.write_text(json.dumps(current_spec, ensure_ascii=False, indent=2), encoding="utf-8")

        proc = subprocess.run(
            [py, str(_COMPOSER_SCRIPT), str(spec_file), "--out-dir", str(out_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        round_info: dict[str, Any] = {
            "round": attempt,
            "composer_returncode": proc.returncode,
            "spec_file": str(spec_file),
        }
        if proc.returncode != 0:
            round_info["stderr_tail"] = proc.stderr[-1000:]
            rounds.append(round_info)
            return {
                "status": "error",
                "error_code": "composer_failed",
                "message": f"figure_composer exited with code {proc.returncode}",
                "rounds": rounds,
                "autofix_log": autofix_log,
            }

        stem = str(current_spec.get("name") or current_spec.get("output_stem") or "figure")
        png_candidates = sorted(out_path.glob(f"{stem}*.png")) or sorted(out_path.glob("*.png"))
        pdf_candidates = sorted(out_path.glob(f"{stem}*.pdf")) or sorted(out_path.glob("*.pdf"))
        final_png = png_candidates[-1] if png_candidates else None
        final_pdf = pdf_candidates[-1] if pdf_candidates else None

        # Run Vision Critic on PNG
        if final_png is not None and final_png.is_file():
            last_vision = critique_figure(image_path=str(final_png))
            round_info["vision_verdict"] = last_vision.get("verdict")
            round_info["vision_findings"] = last_vision.get("findings", [])

        # Run 4-Pass Journal Audit on PDF/PNG if audit script exists
        target_for_audit = final_pdf or final_png
        if _AUDIT_SCRIPT.is_file() and target_for_audit is not None:
            audit_dir = out_path / f"audit_round{attempt}"
            audit_dir.mkdir(parents=True, exist_ok=True)
            audit_json = audit_dir / "audit_report.json"
            parts = str(journal or "nature_double").split("_", 1)
            publisher = parts[0]
            column = parts[1] if len(parts) > 1 else "double"
            audit_proc = subprocess.run(
                [
                    py,
                    str(_AUDIT_SCRIPT),
                    "--file",
                    str(target_for_audit),
                    "--publisher",
                    publisher,
                    "--column",
                    column,
                    "--crops-dir",
                    str(audit_dir / "crops"),
                    "--out",
                    str(audit_json),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            if audit_json.is_file():
                try:
                    last_audit = json.loads(audit_json.read_text(encoding="utf-8"))
                    round_info["journal_audit_status"] = last_audit.get("overall_status") or last_audit.get("status")
                except ValueError:
                    pass
            else:
                round_info["journal_audit_rc"] = audit_proc.returncode

        rounds.append(round_info)

        # Decide whether autofix is needed
        needs_fix = False
        if final_pdf is not None and final_pdf.is_file() and final_pdf.stat().st_size > 5 * 1024 * 1024:
            if not current_spec.get("rasterize_contours"):
                current_spec["rasterize_contours"] = True
                autofix_log.append(
                    f"round {attempt}: PDF exceeded 5 MB ({final_pdf.stat().st_size} B); enabled rasterize_contours=True"
                )
                needs_fix = True

        if last_vision and last_vision.get("verdict") in {"FAIL", "WARN"}:
            for finding in last_vision.get("findings") or []:
                code = str(finding.get("code") or "")
                if code == "SPARSE_CANVAS" and current_spec.get("tight_layout") is not True:
                    current_spec["tight_layout"] = True
                    autofix_log.append(f"round {attempt}: SPARSE_CANVAS detected; enabled tight_layout=True")
                    needs_fix = True
                elif code == "LOW_DPI" and int(current_spec.get("dpi", 300)) < 600:
                    current_spec["dpi"] = 600
                    autofix_log.append(f"round {attempt}: LOW_DPI detected; bumped dpi to 600")
                    needs_fix = True

        if not needs_fix:
            break

    return {
        "status": "ok",
        "journal": journal,
        "out_dir": str(out_path),
        "png_path": str(final_png) if final_png else None,
        "pdf_path": str(final_pdf) if final_pdf else None,
        "rounds_executed": len(rounds),
        "rounds": rounds,
        "autofix_log": autofix_log,
        "vision_critic": last_vision,
        "journal_audit": last_audit,
    }
