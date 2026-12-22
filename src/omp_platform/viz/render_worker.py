"""Deterministic offline figure render worker closing the render -> QC -> manifest -> state.db loop."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

from omp_platform.jobs import BatchSubprocessRunner, JobExecutionError
from omp_platform.security import PathSecurityError, atomic_write_text, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

from .audit import audit_figure_manifest, check_image_content
from .renderer import build_paraview_batch_script


_INPROC_MANIFEST_LOCK = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _manifest_write_lock(run_root: Path, manifest_path: Path, *, timeout_s: float = 10.0) -> Iterator[None]:
    """Serialize read-modify-write updates to figure_manifest.json across threads and processes."""
    with _INPROC_MANIFEST_LOCK:
        store = RunStore(run_root)
        if store.db_path.is_file():
            with store._connect(write=True):
                yield
            return

        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = manifest_path.parent / ".figure_manifest.lock"
        deadline = time.monotonic() + timeout_s
        fd: int | None = None
        while True:
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                os.close(fd)
                fd = None
                break
            except FileExistsError:
                try:
                    age_s = time.time() - lock_path.stat().st_mtime
                    if age_s > 60.0:
                        lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for figure manifest lock: {lock_path}")
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass


_atomic_write_text = atomic_write_text


def _load_rgb_array(image_path: Path) -> np.ndarray | None:
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        return None
    with Image.open(image_path) as img:
        return np.asarray(img.convert("RGB"), dtype=np.uint8)


def execute_render_worker(
    run_dir: str | Path,
    *,
    figure_id: str,
    case_path: str | Path | None = None,
    pvpython: str | Path | None = None,
    image_path: str | Path | None = None,
    render_callable: Callable[[dict[str, Any], Path], Path | None] | None = None,
    timeout_s: float = 300.0,
    roi_box: tuple[int, int, int, int] | None = None,
    uniform_field_expected: bool = False,
) -> dict[str, Any]:
    """Execute or finalize a rendered figure, enforce deterministic QC, update manifest, and register in state.db."""
    run_root = Path(run_dir).resolve()
    fig_dir = run_root / "result" / "figures"
    manifest_path = fig_dir / "figure_manifest.json"
    recipe_path = resolve_confined_path(fig_dir / f"{figure_id}.recipe.json", [fig_dir], must_exist=False)

    if not recipe_path.is_file():
        return {
            "status": "error",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "recipe_not_found",
            "figure_id": figure_id,
        }

    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    single_dir = fig_dir / "single"
    single_dir.mkdir(parents=True, exist_ok=True)
    target_png = resolve_confined_path(single_dir / f"{figure_id}.png", [fig_dir], must_exist=False)

    job_record: dict[str, Any] | None = None
    if image_path is not None:
        try:
            target_png = resolve_confined_path(Path(image_path), [fig_dir], must_exist=True)
        except (PathSecurityError, FileNotFoundError) as exc:
            return {
                "status": "error",
                "verdict": Verdict.FAIL.value,
                "reason": f"invalid_image_path:{exc}",
                "figure_id": figure_id,
            }
    elif render_callable is not None:
        returned = render_callable(recipe, target_png)
        if returned is not None:
            target_png = resolve_confined_path(Path(returned), [fig_dir], must_exist=True)
    elif recipe.get("resolved_backend") == "paraview" and case_path is not None:
        pv_bin = str(pvpython) if pvpython else shutil.which("pvpython")
        if not pv_bin or not (Path(pv_bin).is_file() or shutil.which(pv_bin)):
            return {
                "status": "unavailable",
                "verdict": Verdict.UNKNOWN.value,
                "reason": "pvpython_not_found",
                "figure_id": figure_id,
            }
        pv_exe = Path(pv_bin).resolve() if Path(pv_bin).is_file() else Path(shutil.which(pv_bin) or pv_bin).resolve()
        assets_dir = fig_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        script_path = assets_dir / f"{figure_id}.pv.py"
        sr = recipe.get("shared_colorbar_range")
        scalar_range = (float(sr[0]), float(sr[1])) if isinstance(sr, list) and len(sr) == 2 else None
        script_text = build_paraview_batch_script(
            case_path=str(Path(case_path).resolve()),
            output_png=str(target_png),
            field_name=str(recipe.get("source_field", "velocity-magnitude")),
            scalar_range=scalar_range,
        )
        _atomic_write_text(script_path, script_text)
        runner = BatchSubprocessRunner(allowed_executables=[pv_exe])
        try:
            rec = runner.run_batch(
                executable=pv_exe,
                script_path=script_path,
                payload={"figure_id": figure_id, "output_png": str(target_png)},
                work_dir=assets_dir,
                timeout_s=timeout_s,
                extra_args=("--force-offscreen-rendering",),
            )
            job_record = {
                "job_id": rec.job_id,
                "status": rec.status,
                "returncode": rec.returncode,
                "elapsed_s": rec.elapsed_s,
            }
            if rec.status != "completed":
                return {
                    "status": "render_failed",
                    "verdict": Verdict.FAIL.value,
                    "reason": f"paraview_batch_{rec.status}",
                    "figure_id": figure_id,
                    "job": job_record,
                    "stderr_tail": rec.stderr_tail,
                }
        except JobExecutionError as exc:
            return {
                "status": "render_failed",
                "verdict": Verdict.FAIL.value,
                "reason": f"job_execution_error:{exc.code}",
                "figure_id": figure_id,
                "message": str(exc),
            }
    else:
        return {
            "status": "unavailable",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "no_executable_renderer_or_image_supplied",
            "figure_id": figure_id,
        }

    if not target_png.is_file() or target_png.stat().st_size == 0:
        return {
            "status": "render_failed",
            "verdict": Verdict.FAIL.value,
            "reason": "rendered_image_missing_or_empty",
            "figure_id": figure_id,
        }

    # Deterministic pixel QC before promoting to figure_manifest.json
    rgb = _load_rgb_array(target_png)
    if rgb is None:
        qc_res: dict[str, Any] = {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "pillow_not_installed_for_pixel_qc",
        }
    else:
        qc_res = check_image_content(
            rgb,
            roi_box=roi_box,
            uniform_field_expected=uniform_field_expected,
        )
        if qc_res["verdict"] == Verdict.FAIL.value:
            return {
                "status": "qc_failed",
                "verdict": Verdict.FAIL.value,
                "reason": qc_res["reason"],
                "figure_id": figure_id,
                "image_path": str(target_png),
                "qc": qc_res,
                "job": job_record,
            }

    image_sha = sha256_file(target_png)
    pdf = target_png.with_suffix('.pdf')
    has_pdf = 'solution_sha256' in recipe and pdf.is_file()
    svg = target_png.with_suffix('.svg')
    has_svg = 'svg' in recipe.get('print_qc', {}).get('formats', []) and svg.is_file()
    rel_img = target_png.relative_to(fig_dir).as_posix()
    recipe_sha = sha256_file(recipe_path)

    with _manifest_write_lock(run_root, manifest_path):
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        else:
            manifest = {"schema_version": 1, "figures": []}

        existing = next((f for f in manifest.get("figures", []) if f.get("figure_id") == figure_id), None)
        updated_entry = dict(existing) if isinstance(existing, dict) else {"figure_id": figure_id}
        if 'print_qc' in recipe:
            updated_entry = {k: recipe[k] for k in ('template', 'source_field', 'unit', 'data_sha256',
                                                    'shared_colorbar_range', 'preset', 'field_display') if k in recipe}
            updated_entry['renderer'] = recipe['resolved_backend']
        updated_entry.update(
            {
                "figure_id": figure_id,
                "recipe_rel_path": recipe_path.name,
                "recipe_sha256": recipe_sha,
                "image_rel_path": rel_img,
                "image_sha256": image_sha,
                "qc_verdict": qc_res["verdict"],
                "rendered_utc": _utc_now(),
            }
        )
        if has_pdf:
            updated_entry.update(pdf_rel_path=pdf.relative_to(fig_dir).as_posix(), pdf_sha256=sha256_file(pdf),
                                 solution_sha256=recipe['solution_sha256'], case_sha256=recipe['case_sha256'])
        if has_svg:
            updated_entry.update(svg_rel_path=svg.relative_to(fig_dir).as_posix(), svg_sha256=sha256_file(svg))
        manifest["figures"] = [f for f in manifest.get("figures", []) if f.get("figure_id") != figure_id]
        manifest["figures"].append(updated_entry)
        _atomic_write_text(manifest_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        manifest_audit = audit_figure_manifest(manifest_path)

    if manifest_audit["verdict"] == Verdict.FAIL.value:
        return {
            "status": "audit_failed",
            "verdict": Verdict.FAIL.value,
            "reason": "manifest_post_update_audit_failed",
            "figure_id": figure_id,
            "manifest_audit": manifest_audit,
        }

    registered: list[dict[str, Any]] = []
    store = RunStore(run_root)
    if store.db_path.is_file():
        registered.append(store.register_artifact(path=target_png, role="figure_image", producer="render_worker"))
        if has_pdf:
            registered.append(store.register_artifact(path=pdf, role='figure_pdf', producer='render_worker'))
        if has_svg:
            registered.append(store.register_artifact(path=svg, role='figure_svg', producer='render_worker'))
        registered.append(store.register_artifact(path=manifest_path, role="figure_manifest", producer="render_worker"))

    final_verdict = (
        MECHANICAL_MAX_VERDICT.value
        if qc_res["verdict"] == MECHANICAL_MAX_VERDICT.value
        else Verdict.UNKNOWN.value
    )
    return {
        "status": "rendered",
        "verdict": final_verdict,
        "image_rendered": True,
        "figure_id": figure_id,
        "image_path": str(target_png),
        "image_sha256": image_sha,
        "pdf_path": str(pdf) if has_pdf else None,
        "svg_path": str(svg) if has_svg else None,
        "recipe_path": str(recipe_path),
        "print_qc": recipe.get("print_qc"),
        "field_display": recipe.get("field_display"),
        "manifest_path": str(manifest_path),
        "qc": qc_res,
        "manifest_audit": manifest_audit,
        "artifacts": registered,
        "job": job_record,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic offline figure render worker.")
    parser.add_argument("--job", required=True, help="Input job JSON file")
    parser.add_argument("--out", required=True, help="Output result JSON file")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.job).read_text(encoding="utf-8"))
    res = execute_render_worker(
        payload["run_dir"],
        figure_id=str(payload["figure_id"]),
        case_path=payload.get("case_path"),
        pvpython=payload.get("pvpython"),
        image_path=payload.get("image_path"),
        timeout_s=float(payload.get("timeout_s", 300.0)),
        uniform_field_expected=bool(payload.get("uniform_field_expected", False)),
    )
    _atomic_write_text(Path(args.out), json.dumps(res, indent=2, ensure_ascii=False) + "\n")
    return 0 if res.get("status") == "rendered" else 1


if __name__ == "__main__":
    raise SystemExit(main())
