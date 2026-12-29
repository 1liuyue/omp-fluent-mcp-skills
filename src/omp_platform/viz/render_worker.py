"""Deterministic offline figure render worker closing the render -> QC -> manifest -> state.db loop."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Iterator

import numpy as np

from omp_platform.jobs import BatchSubprocessRunner, JobExecutionError
from omp_platform.security import PathSecurityError, atomic_copy_file, atomic_write_text, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import Verdict

from .audit import audit_figure_manifest, check_image_content
from .publication import DIRECTORY, MANIFEST, _prior_entries, diagnostic_grant, rendered, stage_entry, stage_manifest
from .renderer import _FIGURE_ID_RE, build_paraview_batch_script


_INPROC_MANIFEST_LOCK = threading.RLock()


@contextmanager
def _manifest_write_lock(manifest_path: Path, *, timeout_s: float = 10.0) -> Iterator[None]:
    """Standalone exports do not have state.db or a Run publication lock."""
    with _INPROC_MANIFEST_LOCK:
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
    """Render an offline diagnostic, never promote caller-supplied bytes into a controlled solution."""
    if not _FIGURE_ID_RE.fullmatch(figure_id) or '..' in figure_id:
        raise ValueError('invalid_figure_id')
    store = RunStore(run_dir)
    grant = diagnostic_grant(store)
    managed = store.db_path.is_file()
    manifest = resolve_confined_path(store.run_dir / MANIFEST, [store.run_dir])
    recipe_path = resolve_confined_path(manifest.parent / f'{figure_id}.recipe.json', [store.run_dir])
    if not recipe_path.is_file():
        return dict(status='error', verdict=Verdict.UNKNOWN.value, reason='recipe_not_found', figure_id=figure_id)

    def version():
        previous = _prior_entries(store)
        selected = next((row for row in previous[0] if row['figure_id'] == figure_id), None)
        if (not selected or selected['recipe_rel_path'] != recipe_path.name
                or sha256_file(recipe_path) != selected['recipe_sha256']):
            raise ValueError('figure_recipe_mismatch')
        return selected, previous

    def begin():
        from ..store._publication import Publication
        return Publication(store, 'figures', 'render_worker', grant_id=grant, dependencies={'diagnostic': True})

    with ExitStack() as stack:
        with _INPROC_MANIFEST_LOCK:
            pub = stack.enter_context(begin()) if managed else None
            original, before = version()
            recipe = json.loads(recipe_path.read_bytes())
        if recipe.get('figure_id') != figure_id or recipe.get('run_id', store.run_dir.name) != store.run_dir.name:
            raise ValueError('figure_recipe_mismatch')
        # Only unowned diagnostic requests may merge disjoint IDs at completion.
        # An authorized subprocess pins its interval and previous publication before launch.
        stage = pub.stage if pub else Path(stack.enter_context(TemporaryDirectory()))
        directory = stage / DIRECTORY
        target = directory / 'single' / f'{figure_id}.png'
        target.parent.mkdir(parents=True, exist_ok=True)
        case_sha = None
        if image_path is None and render_callable is None and case_path is not None:
            if managed:
                case_path = resolve_confined_path(case_path, [store.run_dir], must_exist=True)
            case_sha = sha256_file(Path(case_path))
        outcome = _draw(figure_id, recipe, directory, target, case_path, pvpython, image_path, render_callable,
                        timeout_s, roi_box, uniform_field_expected, manifest.parent)
        if 'status' in outcome:
            return outcome

        if case_sha and sha256_file(Path(case_path)) != case_sha:
            raise ValueError('figure_basis_changed')
        pinned_grant = bool(grant and grant != 'autonomous')
        lock = (_manifest_write_lock(manifest) if not managed else
                _INPROC_MANIFEST_LOCK if not pinned_grant else nullcontext())
        with lock:
            selected, current = version()
            if managed != store.db_path.is_file() or selected != original:
                raise ValueError('figure_basis_changed')
            if managed and not pinned_grant and before[0] != current[0]:
                if diagnostic_grant(store) != grant:
                    raise ValueError('execution_interval_changed')
                pub = stack.enter_context(begin())
                selected, current = version()
                if selected != original:
                    raise ValueError('figure_basis_changed')
            recipe = json.loads(recipe_path.read_bytes())
            recipe['diagnostic_source'] = 'supplied_image' if image_path is not None else 'callback'
            if case_sha:
                recipe['diagnostic_source'] = dict(kind='paraview', case_sha256=case_sha)
            entry = stage_entry(store, pub, recipe, producer='figure_render', png=outcome['png'], qc=outcome['qc'])
            stage_manifest(store, pub, [entry], previous=current)
            artifacts = pub.commit() if pub else []
            result = rendered(store, entry, recipe, outcome['qc'])
            result.update(artifacts=artifacts, job=outcome['job'], delivery_eligible=False,
                          manifest_audit=audit_figure_manifest(manifest))
            return result


def _draw(figure_id, recipe, fig_dir, target_png, case_path, pvpython, image_path, render_callable,
          timeout_s, roi_box, uniform_field_expected, original_dir):
    job_record: dict[str, Any] | None = None
    if image_path is not None:
        try:
            supplied = resolve_confined_path(Path(image_path), [original_dir], must_exist=True)
            atomic_copy_file(supplied, target_png)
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

    # Inspect only the private output, including when a subprocess produced it.
    target_png = resolve_confined_path(target_png, [fig_dir], must_exist=True)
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
                "qc": qc_res,
                "job": job_record,
            }

    return dict(png=target_png, qc=qc_res, job=job_record)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic offline figure render worker.")
    parser.add_argument("--job", required=True, help="Input job JSON file")
    parser.add_argument("--out", required=True, help="Output result JSON file")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.job).read_text(encoding="utf-8"))
    output = Path(args.out).resolve()
    root = Path(payload['run_dir']).resolve()
    if output.is_relative_to(root) and not output.is_relative_to(root / 'work'):
        raise ValueError('render_job_output_must_be_private')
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
