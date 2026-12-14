"""Closed-loop publication figure pipeline (compose -> 4-Pass audit -> autofix).

Combines ``scripts/figure_composer.py``, ``scripts/journal_figure_audit.py``,
and ``omp_platform/vision_critic.py`` into a single deterministic autofix loop
so publication figures are composed, audited (DPI, BBox, PDF size, colormap,
colorblind CVD strip, sparse whitespace), and automatically repaired up to
``max_autofix`` rounds before returning native-DPI crops for final visual QA.

Every autofix writes a key the composer actually consumes: journal identity goes
to ``journal_preset`` (not a top-level ``journal``), contour rasterisation goes to
``style["rasterize_contours"]``, spacing goes to ``layout["wspace"/"hspace"]``.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .colormap_policy import sanitize_cmap_fields
from .evidence_io import CommitIntent, RunArtifactStore, atomic_write_json, find_run_root, resolve_result_output_dir
from .human_summary import write_human_summary
from .run_index import upsert_run_index
from .vision_critic import critique_figure

_REPO_ROOT = Path(__file__).resolve().parents[1]
_COMPOSER_SCRIPT = _REPO_ROOT / "scripts" / "figure_composer.py"
_AUDIT_SCRIPT = _REPO_ROOT / "scripts" / "journal_figure_audit.py"
_ACCEPTANCE_SCRIPT = _REPO_ROOT / "scripts" / "figure_acceptance.py"
_FIGURE_QC_SCRIPT = _REPO_ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts" / "figure_qc.py"

_AUDIT_COLUMNS = frozenset({"1col", "1.5col", "2col"})

#: journal alias -> (publisher, column, composer journal preset)
_JOURNAL_TARGETS: dict[str, tuple[str, str, str]] = {
    "nature_single": ("nature", "1col", "nature-1col"),
    "nature_double": ("nature", "2col", "nature-2col"),
    "science_single": ("science", "1col", "science-1col"),
    "science_double": ("science", "2col", "science-2col"),
    "elsevier_single": ("elsevier", "1col", "elsevier-1col"),
    "elsevier_1_5": ("elsevier", "1.5col", "elsevier-1.5col"),
    "elsevier_double": ("elsevier", "2col", "elsevier-2col"),
    "asme_single": ("asme", "1col", "asme-1col"),
    "asme_double": ("asme", "2col", "asme-2col"),
    "thesis_cn": ("thesis-cn", "1col", "thesis-cn"),
}

#: journal alias -> ``(publisher, column)`` accepted by ``journal_figure_audit.py``.
JOURNAL_TO_AUDIT_ARGS: dict[str, tuple[str, str]] = {
    alias: (publisher, column) for alias, (publisher, column, _preset) in _JOURNAL_TARGETS.items()
}

#: journal alias -> ``figure_composer.JOURNAL_PRESETS`` key.
JOURNAL_TO_PRESET: dict[str, str] = {
    alias: preset for alias, (_publisher, _column, preset) in _JOURNAL_TARGETS.items()
}


def _load_journal_presets() -> dict[str, Any]:
    """Load ``scripts/_figkit/presets.py`` without importing matplotlib or Fluent."""
    path = _REPO_ROOT / "scripts" / "_figkit" / "presets.py"
    if not path.is_file():
        return {}
    try:
        spec = importlib.util.spec_from_file_location("_omp_figure_journal_presets", path)
        if spec is None or spec.loader is None:
            return {}
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception:  # pragma: no cover - presets file is stdlib-only in-tree
        return {}
    presets = getattr(module, "JOURNAL_PRESETS", None)
    return dict(presets) if isinstance(presets, dict) else {}


JOURNAL_PRESETS: dict[str, Any] = _load_journal_presets()

_LOW_DPI_CODES = frozenset({"image.low-dpi", "image.low-resolution"})
_PDF_SIZE_LIMIT_BYTES = 5 * 1024 * 1024
_SPARSE_LAYOUT_KEYS = ("wspace", "hspace")
_SPARSE_LAYOUT_VALUE = 0.02
_PATCH_PATH_RE = re.compile(r"([A-Za-z0-9_\-]+)|\[(\d+)\]")


def _preset_audit_args(preset: str) -> tuple[str, str] | None:
    """Derive ``(publisher, column)`` from a composer preset name."""
    if preset == "thesis-cn":
        return ("thesis-cn", "1col")
    publisher, sep, column = preset.rpartition("-")
    if sep and publisher and column in _AUDIT_COLUMNS:
        return (publisher, column)
    return None


def _resolve_journal(journal: str, existing_preset: Any) -> tuple[str, str, str | None] | None:
    """Resolve audit CLI args and the composer preset for one journal alias.

    Returns ``(publisher, column, preset)`` or ``None`` for an unknown journal.
    A valid ``journal_preset`` already present in the spec wins because it is what
    the composer will actually render with.
    """
    alias = str(journal or "").strip()
    target = JOURNAL_TO_AUDIT_ARGS.get(alias)
    if target is None:
        return None
    publisher, column = target
    mapped = JOURNAL_TO_PRESET.get(alias)
    preset: str | None = None
    if isinstance(existing_preset, str) and existing_preset in JOURNAL_PRESETS:
        preset = existing_preset
    elif mapped in JOURNAL_PRESETS:
        preset = mapped
    if preset is not None:
        derived = _preset_audit_args(preset)
        if derived is not None:
            publisher, column = derived
    return publisher, column, preset


def _normalize_spec(spec: dict[str, Any], log: list[str]) -> None:
    """Drop keys the composer ignores and move legacy ones onto their real consumers."""
    if "tight_layout" in spec:
        spec.pop("tight_layout", None)
        log.append("ignored unsupported top-level 'tight_layout'; composer uses constrained layout")
    legacy_raster = spec.pop("rasterize_contours", None)
    if legacy_raster is not None:
        style = spec.setdefault("style", {})
        if isinstance(style, dict):
            style.setdefault("rasterize_contours", bool(legacy_raster))
        log.append("moved top-level 'rasterize_contours' into style['rasterize_contours']")


def _parse_patch_path(path: str) -> list[str | int]:
    tokens: list[str | int] = []
    for match in _PATCH_PATH_RE.finditer(path):
        tokens.append(int(match.group(2)) if match.group(2) is not None else str(match.group(1)))
    return tokens


def _apply_patch_ops(
    spec: dict[str, Any],
    patch_ops: list[Any],
    *,
    round_index: int,
    log: list[str],
) -> int:
    """Apply declarative critic patch ops (``panels[0].layers[1].cmap``) in place."""
    applied = 0
    for op in patch_ops or []:
        if not isinstance(op, dict):
            continue
        raw_path = op.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        tokens = _parse_patch_path(raw_path)
        if not tokens:
            continue
        node: Any = spec
        valid = True
        for position, token in enumerate(tokens[:-1]):
            if isinstance(token, int):
                if not isinstance(node, list) or token >= len(node):
                    valid = False
                    break
                node = node[token]
                continue
            if not isinstance(node, dict):
                valid = False
                break
            child = node.get(token)
            if not isinstance(child, (dict, list)):
                next_is_index = isinstance(tokens[position + 1], int)
                child = [] if next_is_index else {}
                node[token] = child
            node = child
        if not valid:
            log.append(f"round {round_index}: skipped patch op with unresolvable path {raw_path!r}")
            continue
        last = tokens[-1]
        if isinstance(last, int):
            if not isinstance(node, list) or last >= len(node):
                log.append(f"round {round_index}: skipped patch op with unresolvable path {raw_path!r}")
                continue
            if node[last] != op.get("value"):
                node[last] = op.get("value")
                applied += 1
                log.append(f"round {round_index}: patch {raw_path} = {op.get('value')!r}")
        else:
            if not isinstance(node, dict):
                log.append(f"round {round_index}: skipped patch op with unresolvable path {raw_path!r}")
                continue
            if node.get(last) != op.get("value"):
                node[last] = op.get("value")
                applied += 1
                log.append(f"round {round_index}: patch {raw_path} = {op.get('value')!r}")
    return applied


def _spec_dpi(spec: dict[str, Any]) -> float:
    raw = spec.get("dpi", 300)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 300.0


def _tighten_layout(spec: dict[str, Any], *, round_index: int, log: list[str]) -> bool:
    """Tighten the composer's real ``layout`` spacing keys (constrained layout has no margins)."""
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        layout = {}
        spec["layout"] = layout
    changed = False
    for key in _SPARSE_LAYOUT_KEYS:
        current = layout.get(key)
        try:
            too_loose = current is None or float(current) > _SPARSE_LAYOUT_VALUE
        except (TypeError, ValueError):
            too_loose = True
        if too_loose:
            layout[key] = _SPARSE_LAYOUT_VALUE
            changed = True
    if changed:
        log.append(
            f"round {round_index}: layout.sparse-canvas detected; "
            f"tightened layout wspace/hspace to {_SPARSE_LAYOUT_VALUE}"
        )
    return changed


def _vision_autofix(
    spec: dict[str, Any],
    vision: dict[str, Any],
    *,
    round_index: int,
    log: list[str],
) -> bool:
    """Consume one ``vision_critic`` verdict and return whether the spec changed."""
    if vision.get("verdict") != "revise":
        return False
    needs_fix = False
    if _apply_patch_ops(spec, vision.get("patch_ops") or [], round_index=round_index, log=log):
        needs_fix = True
    for finding in vision.get("findings") or []:
        code = str(finding.get("code") or "")
        if code in _LOW_DPI_CODES:
            if _spec_dpi(spec) < 600:
                spec["dpi"] = 600
                log.append(f"round {round_index}: {code} detected; bumped dpi to 600")
                needs_fix = True
        elif code == "layout.sparse-canvas":
            if _tighten_layout(spec, round_index=round_index, log=log):
                needs_fix = True
    return needs_fix


def _write_portable_spec(spec_file: Path, spec: dict[str, Any]) -> None:
    """Persist a spec that is intentionally outside any run's Evidence Store.

    omp-portable-adapter: a figure spec with no run root is a portable composer
    input, not run evidence, so the plain atomic writer is the correct seam here.
    """
    atomic_write_json(spec_file, spec)


def _acceptance_status(python_executable: str, run_dir: str) -> dict[str, Any]:
    """Run ``scripts/figure_acceptance.py`` and normalize its checklist verdict."""
    root = Path(run_dir).expanduser().resolve()
    status: dict[str, Any] = {"run_dir": str(root), "submission_ready": False}
    if not _ACCEPTANCE_SCRIPT.is_file():
        status["error"] = f"figure_acceptance.py not found at {_ACCEPTANCE_SCRIPT}"
        return status
    if not root.is_dir():
        status["error"] = f"acceptance_run_dir does not exist: {root}"
        return status
    try:
        proc = subprocess.run(
            [python_executable, str(_ACCEPTANCE_SCRIPT), str(root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        status["error"] = f"figure_acceptance failed to run: {exc}"
        return status
    status["returncode"] = proc.returncode
    try:
        report = json.loads(proc.stdout)
    except ValueError as exc:
        status["error"] = f"figure_acceptance produced invalid JSON: {exc}"
        status["stderr_tail"] = (proc.stderr or "")[-1000:]
        return status
    if not isinstance(report, dict):
        status["error"] = "figure_acceptance report is not a JSON object"
        return status
    status["submission_ready"] = bool(report.get("submission_ready"))
    status["problems"] = list(report.get("problems") or [])
    status["figures"] = report.get("figures") or {}
    if proc.returncode not in (0, 1):
        status["error"] = f"figure_acceptance exited with code {proc.returncode}"
        status["stderr_tail"] = (proc.stderr or "")[-1000:]
    return status


def _figure_qc_status(python_executable: str, run_dir: str, out_dir: str) -> dict[str, Any]:
    """Run the stdlib figure QC checker against a run's outputs manifest."""
    root = Path(run_dir).expanduser().resolve()
    evidence = root / ".evidence"
    outputs = (evidence if evidence.is_dir() else root) / "outputs.json"
    status: dict[str, Any] = {"run_dir": str(root), "outputs": str(outputs), "submission_ready": False}
    if not outputs.is_file():
        status["status"] = "SKIPPED"
        status["reason"] = "outputs.json not found; figure QC requires a registered run manifest"
        return status
    report_path = Path(out_dir).expanduser().resolve() / "figure_qc.json"
    try:
        proc = subprocess.run(
            [python_executable, str(_FIGURE_QC_SCRIPT), "figures", "--outputs", str(outputs), "--run", str(root), "--out", str(report_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        status["error"] = f"figure_qc failed to run: {exc}"
        return status
    status["returncode"] = proc.returncode
    try:
        report = json.loads(proc.stdout)
    except ValueError as exc:
        status["error"] = f"figure_qc produced invalid JSON: {exc}"
        status["stderr_tail"] = (proc.stderr or "")[-1000:]
        return status
    if not isinstance(report, dict):
        status["error"] = "figure_qc report is not a JSON object"
        return status
    status["status"] = report.get("status")
    status["submission_ready"] = proc.returncode == 0 and report.get("status") == "EVIDENCE-COMPLETE"
    status["report_path"] = str(report_path)
    status["problems"] = report.get("figures") or []
    return status


def compose_publication_figure(
    *,
    spec: dict[str, Any],
    out_dir: str,
    journal: str = "nature_double",
    max_autofix: int = 2,
    python_executable: str | None = None,
    acceptance_run_dir: str | None = None,
) -> dict[str, Any]:
    """Compose a publication figure, run 4-Pass + Vision Critic audit, and autofix violations."""
    resolved = _resolve_journal(
        journal, spec.get("journal_preset") if isinstance(spec, dict) else None
    )
    if resolved is None:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"Unknown journal {journal!r}; expected one of {sorted(JOURNAL_TO_AUDIT_ARGS)}",
            "allowed_journals": sorted(JOURNAL_TO_AUDIT_ARGS),
        }
    publisher, column, journal_preset = resolved

    py = python_executable or sys.executable
    autofix_log: list[str] = []

    if not _COMPOSER_SCRIPT.is_file():
        return {
            "status": "error",
            "error_code": "script_missing",
            "message": f"figure_composer.py not found at {_COMPOSER_SCRIPT}",
        }

    inferred_run = find_run_root(out_dir)
    acceptance_root = acceptance_run_dir or (str(inferred_run) if inferred_run else None)
    out_path, result_version = resolve_result_output_dir(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    run_store: RunArtifactStore | None = None
    if inferred_run is not None:
        candidate = RunArtifactStore(inferred_run)
        if not candidate.layout.legacy:
            run_store = candidate
    committed_specs: list[dict[str, Any]] = []

    current_spec = json.loads(json.dumps(spec))
    _normalize_spec(current_spec, autofix_log)
    sanitize_cmap_fields(current_spec, log=autofix_log)
    if journal_preset is not None and current_spec.get("journal_preset") not in JOURNAL_PRESETS:
        current_spec["journal_preset"] = journal_preset
    if "formats" not in current_spec:
        current_spec["formats"] = ["png", "pdf"]

    rounds: list[dict[str, Any]] = []
    final_png: Path | None = None
    final_pdf: Path | None = None
    last_vision: dict[str, Any] | None = None
    last_audit: dict[str, Any] | None = None

    for attempt in range(max(0, int(max_autofix)) + 1):
        spec_name = f"figure_spec_round{attempt}.json"
        spec_file = out_path / spec_name
        if run_store is not None:
            committed_specs.append(
                run_store.commit_artifact(
                    f"figures/{spec_name}",
                    current_spec,
                    canonical_id=f"figure_spec_round{attempt}",
                    kind="figure-spec",
                    step="compose_figure",
                    producer="compose_publication_figure",
                    version=result_version,
                    intent=CommitIntent.REPLACE_CURRENT,
                )
            )
        else:
            _write_portable_spec(spec_file, current_spec)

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
                "journal": journal,
                "journal_audit_args": {"publisher": publisher, "column": column},
                "final_spec": current_spec,
            }

        stem = str(current_spec.get("name") or current_spec.get("output_stem") or "figure")
        png_candidates = sorted(out_path.glob(f"{stem}*.png")) or sorted(out_path.glob("*.png"))
        pdf_candidates = sorted(out_path.glob(f"{stem}*.pdf")) or sorted(out_path.glob("*.pdf"))
        final_png = png_candidates[-1] if png_candidates else None
        final_pdf = pdf_candidates[-1] if pdf_candidates else None
        if run_store is not None:
            for produced in (final_png, final_pdf):
                if produced is not None and produced.is_file():
                    run_store.register_output(
                        f"figures/{produced.name}",
                        kind="figure",
                        producer="compose_publication_figure",
                        sources=[f"figures/{spec_name}"],
                        step="compose_figure",
                    )

        # Run Vision Critic on PNG
        if final_png is not None and final_png.is_file():
            last_vision = critique_figure(image_path=str(final_png))
            round_info["vision_verdict"] = last_vision.get("verdict")
            round_info["vision_findings"] = last_vision.get("findings", [])

        # Run 4-Pass Journal Audit on PDF/PNG if audit script exists
        target_for_audit = final_pdf or final_png
        audit_args = {"publisher": publisher, "column": column}
        round_info["journal_audit_args"] = dict(audit_args)
        if _AUDIT_SCRIPT.is_file() and target_for_audit is not None:
            audit_dir = out_path / f"audit_round{attempt}"
            audit_dir.mkdir(parents=True, exist_ok=True)
            audit_json = audit_dir / "audit_report.json"
            try:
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
            except (OSError, subprocess.SubprocessError) as exc:
                round_info["journal_audit_error"] = f"journal_figure_audit failed to run: {exc}"
                round_info["stderr_tail"] = ""
            else:
                round_info["journal_audit_rc"] = audit_proc.returncode
                if audit_proc.returncode != 0:
                    round_info["journal_audit_error"] = (
                        f"journal_figure_audit exited with code {audit_proc.returncode}"
                    )
                    round_info["stderr_tail"] = (audit_proc.stderr or "")[-1000:]
                if audit_json.is_file():
                    if run_store is not None:
                        run_store.register_output(
                            f"figures/audit_round{attempt}/audit_report.json",
                            kind="report",
                            producer="journal_figure_audit",
                            sources=[f"figures/{spec_name}"],
                            step="compose_figure",
                        )
                    try:
                        last_audit = json.loads(audit_json.read_text(encoding="utf-8"))
                        round_info["journal_audit_status"] = (
                            last_audit.get("overall_status") or last_audit.get("status")
                        )
                    except ValueError as exc:
                        round_info.setdefault(
                            "journal_audit_error",
                            f"journal_figure_audit report is not valid JSON: {exc}",
                        )
                        round_info.setdefault("stderr_tail", (audit_proc.stderr or "")[-1000:])
                else:
                    round_info.setdefault(
                        "journal_audit_error",
                        "journal_figure_audit did not write audit_report.json",
                    )
                    round_info.setdefault("stderr_tail", (audit_proc.stderr or "")[-1000:])

        rounds.append(round_info)

        # Decide whether autofix is needed
        needs_fix = False
        if final_pdf is not None and final_pdf.is_file() and final_pdf.stat().st_size > _PDF_SIZE_LIMIT_BYTES:
            style = current_spec.setdefault("style", {})
            if isinstance(style, dict) and not style.get("rasterize_contours"):
                style["rasterize_contours"] = True
                autofix_log.append(
                    f"round {attempt}: PDF exceeded 5 MB ({final_pdf.stat().st_size} B); "
                    "enabled style['rasterize_contours']=True"
                )
                needs_fix = True

        if last_vision and _vision_autofix(
            current_spec, last_vision, round_index=attempt, log=autofix_log
        ):
            needs_fix = True

        if not needs_fix:
            break

    audit_errors = [
        {"round": info["round"], "error": info["journal_audit_error"]}
        for info in rounds
        if info.get("journal_audit_error")
    ]
    result: dict[str, Any] = {
        "status": "ok",
        "journal": journal,
        "journal_preset": current_spec.get("journal_preset"),
        "journal_audit_args": {"publisher": publisher, "column": column},
        "out_dir": str(out_path),
        "result_version": result_version,
        "png_path": str(final_png) if final_png else None,
        "pdf_path": str(final_pdf) if final_pdf else None,
        "rounds_executed": len(rounds),
        "rounds": rounds,
        "committed_specs": committed_specs,
        "autofix_log": autofix_log,
        "vision_critic": last_vision,
        "journal_audit": last_audit,
        "journal_audit_errors": audit_errors,
        "final_spec": current_spec,
    }
    if acceptance_root is not None:
        result["figure_qc_status"] = _figure_qc_status(py, acceptance_root, str(out_path))
        result["acceptance_status"] = _acceptance_status(py, acceptance_root)
    else:
        result["figure_qc_status"] = {"status": "SKIPPED", "submission_ready": False, "reason": "out_dir is not associated with a run"}
        result["acceptance_status"] = {"submission_ready": False, "reason": "out_dir is not associated with a run"}
    result["submission_ready"] = bool(
        acceptance_root is not None
        and result["figure_qc_status"].get("submission_ready")
        and result["acceptance_status"].get("submission_ready")
        and not audit_errors
        and (last_vision is None or last_vision.get("verdict") != "revise")
    )
    acceptance_path = Path(acceptance_root).resolve() if acceptance_root else None
    if acceptance_path is not None and acceptance_path.is_dir() and ((acceptance_path / "run.json").is_file() or (acceptance_path / ".evidence" / "run.json").is_file()):
        write_human_summary(acceptance_path)
        upsert_run_index(acceptance_path.parent, acceptance_path)
    return result
