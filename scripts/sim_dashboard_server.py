"""Read-only local web dashboard server for Fluent simulation lifecycle monitoring.

Serves the interactive frontend under ``web/sim-dashboard/`` and exposes live,
read-only JSON APIs over ``projects/*/runs/*`` and ``runs/*`` so boundary
conditions, solver settings, adaptive recovery events (checkpoint rollback,
URF step-down, time-step halving, linear-solver tolerance scheduling),
post-processing operators, figures, and gates are dynamically sensed from disk.

Security invariants (AGENTS.md):
- Strictly read-only on all simulation files and run directories.
- Blocks path traversal outside ``projects/`` and ``runs/``.
- Refuses to serve any file whose name contains ``server-info``.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import mimetypes
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _p in (str(ROOT), str(SCRIPTS_DIR), str(PKG_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
WEB_DIR = ROOT / "web" / "sim-dashboard"
ALLOWED_ARTIFACT_ROOTS = (ROOT / "projects", ROOT / "runs")
ROOT_PROJECT = "_root"

from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.human_summary import (  # noqa: E402
    CONTROL_ARTIFACTS,
    L4A_ARTIFACTS,
    load_human_summary_facts,
    project_human_summary_facts,
)


def _read_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    rows.append(item)
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    return rows


def _is_safe_artifact(path: Path, root: Path = ROOT) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if "server-info" in resolved.name.lower():
        return False
    if not resolved.is_file():
        return False
    allowed_roots = ALLOWED_ARTIFACT_ROOTS if root == ROOT else (root / "projects", root / "runs")
    return any(resolved.is_relative_to(base.resolve()) for base in allowed_roots if base.exists())


def _events_from_text(text: str | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _iter_run_dirs(root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    projects_dir = root / "projects"
    if projects_dir.is_dir():
        for proj_dir in sorted(projects_dir.iterdir()):
            runs_dir = proj_dir / "runs"
            if not runs_dir.is_dir():
                continue
            for run_dir in sorted(runs_dir.iterdir()):
                if run_dir.is_dir():
                    found.append((proj_dir.name, run_dir))
    runs_root = root / "runs"
    if runs_root.is_dir():
        for run_dir in sorted(runs_root.iterdir()):
            if run_dir.is_dir():
                found.append((ROOT_PROJECT, run_dir))
    return found


def _has_run_marker(run_dir: Path, store: RunArtifactStore) -> bool:
    if store.path_for("run.json").is_file():
        return True
    if any((run_dir / name).is_file() for name in ("report.md", "gates.json", "benchmark-summary.json")):
        return True
    if store.path_for("gates.json").is_file():
        return True
    for rel in (
        "captions/captions.json",
        "reviews/review_summary.json",
        "derived/recovery_plan.json",
        "derived/metrics_bus.json",
    ):
        if store.path_for(rel).is_file():
            return True
    figures_dir = run_dir / "figures"
    return figures_dir.is_dir() and any(figures_dir.rglob("manifest.json"))


_DETAIL_FILES = (
    "validate-run.json",
    "figure-qc-final.json",
    "figure-qc.json",
    "caption-qc.json",
    "captions/captions.json",
    "benchmark-summary.json",
    "resource_status.json",
    "report.md",
    "derived/baseline.json",
    "derived/mesh.json",
    "derived/fluxes.json",
    "derived/wall_resolution.json",
    "derived/series.json",
    "derived/recovery_plan.json",
    "derived/metrics_bus.json",
)


def _watched_files(run_dir: Path) -> list[Path]:
    store = RunArtifactStore(run_dir)
    paths: set[Path] = set()
    for rel in (*CONTROL_ARTIFACTS, *_DETAIL_FILES):
        try:
            path = store.path_for(rel)
        except ValueError:
            continue
        if path.is_file():
            paths.add(path)
    for rel in ("reviews/review_summary.json", "reviews/decision_audit_trail.md"):
        try:
            path = store.path_for(rel)
        except ValueError:
            continue
        if path.is_file():
            paths.add(path)
    for filename in L4A_ARTIFACTS:
        try:
            path = store.path_for(f"derived/{filename}")
        except ValueError:
            continue
        if path.is_file():
            paths.add(path)
    run_doc = _read_json(store.path_for("run.json"))
    adapters = run_doc.get("adapters") if isinstance(run_doc, dict) else None
    if isinstance(adapters, list):
        for adapter in adapters:
            if not isinstance(adapter, dict) or not adapter.get("probe_evidence"):
                continue
            try:
                path = store.path_for(str(adapter["probe_evidence"]))
            except ValueError:
                continue
            if path.is_file():
                paths.add(path)
    manifest = _read_json(store.path_for("manifest.json"))
    artifacts = manifest.get("artifacts") if isinstance(manifest, dict) else None
    if isinstance(artifacts, dict):
        for entry in artifacts.values():
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            try:
                path = store.path_for(str(entry["path"]))
            except ValueError:
                continue
            if path.is_file():
                paths.add(path)
    ops_dir = store.path_for("derived/ops")
    if ops_dir.is_dir():
        paths.update(ops_dir.glob("*/*.json"))
    for pattern in ("*.png", "render-receipt.json"):
        paths.update(run_dir.rglob(pattern))
    return sorted(paths)


def _run_fingerprint(run_dir: Path) -> str:
    digest = hashlib.sha256()
    for path in _watched_files(run_dir):
        rel = path.relative_to(run_dir).as_posix()
        st = path.stat()
        digest.update(f"{rel}:{st.st_size}:{st.st_mtime_ns};".encode("utf-8"))
    return digest.hexdigest()[:16]


def _discovery_mtime(run_dir: Path, store: RunArtifactStore) -> float:
    mtime = run_dir.stat().st_mtime
    for rel in (
        "report.md",
        "validate-run.json",
        "events.jsonl",
        "gates.json",
        "benchmark-summary.json",
        "captions/captions.json",
        "caption-qc.json",
        "figure-qc.json",
        "reviews/review_summary.json",
        "derived/recovery_plan.json",
        "derived/metrics_bus.json",
    ):
        try:
            path = store.path_for(rel)
        except ValueError:
            continue
        if path.is_file():
            mtime = max(mtime, path.stat().st_mtime)
    return mtime


def discover_runs(root: Path = ROOT) -> list[dict[str, Any]]:
    """Discover runs under projects/*/runs/* and the workspace-level runs/*."""
    found: list[dict[str, Any]] = []
    for project, run_dir in _iter_run_dirs(root):
        try:
            store = RunArtifactStore(run_dir)
        except (OSError, ValueError):
            continue
        if not _has_run_marker(run_dir, store):
            continue
        run_meta = _read_json(store.path_for("run.json")) or {}
        validate = _read_json(store.path_for("validate-run.json")) or {}
        gates_doc = _read_json(store.path_for("gates.json")) or {}
        gate_list = gates_doc.get("gates") if isinstance(gates_doc, dict) else []
        gate_items = [gate for gate in (gate_list or []) if isinstance(gate, dict)]
        found.append(
            {
                "id": f"{project}/{run_dir.name}",
                "project": project,
                "run_id": run_dir.name,
                "mode": run_meta.get("mode", "post-only"),
                "status": validate.get("status", "DOCUMENTED"),
                "evidence_complete_gates": sum(
                    1 for gate in gate_items if gate.get("verdict") == "EVIDENCE-COMPLETE"
                ),
                "total_gates": len(gate_items),
                "has_baseline": store.path_for("derived/baseline.json").is_file(),
                "has_ops": store.path_for("derived/ops").is_dir(),
                "has_captions": store.path_for("captions/captions.json").is_file(),
                "has_reviews": store.path_for("reviews").is_dir(),
                "has_recovery_plan": store.path_for("derived/recovery_plan.json").is_file(),
                "mtime": _discovery_mtime(run_dir, store),
            }
        )
    found.sort(key=lambda row: row["mtime"], reverse=True)
    return found


def load_latest_multi_load(root: Path = ROOT) -> dict[str, Any] | None:
    """Return the latest M3 multi-load benchmark summary if available."""
    candidates: list[Path] = []
    projects_dir = root / "projects"
    if projects_dir.is_dir():
        for p in projects_dir.glob("*/runs/*/benchmark-summary.json"):
            if p.is_file():
                candidates.append(p)
    runs_dir = root / "runs"
    if runs_dir.is_dir():
        for p in runs_dir.glob("*/benchmark-summary.json"):
            if p.is_file():
                candidates.append(p)
    if not candidates:
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    data = _read_json(latest)
    if not isinstance(data, dict):
        return None
    data = dict(data)
    relative = latest.relative_to(root).parts
    if relative[0] == "projects" and len(relative) >= 4:
        data["_source_run"] = f"{relative[1]}/{relative[3]}"
    elif relative[0] == "runs" and len(relative) >= 2:
        data["_source_run"] = f"{ROOT_PROJECT}/{relative[1]}"
    return data


def _collect_figure_receipts(run_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    by_stem: dict[str, dict[str, Any]] = {}
    merged_receipts: list[dict[str, Any]] = []
    for rec_file in sorted(run_dir.rglob("render-receipt.json")):
        doc = _read_json(rec_file)
        if not isinstance(doc, dict):
            continue
        for item in doc.get("receipts") or []:
            if isinstance(item, dict) and item.get("scene"):
                merged_receipts.append(item)
                by_stem[str(item["scene"])] = item
    return by_stem, {"receipts": merged_receipts}


def _load_review_bundle(store: RunArtifactStore) -> dict[str, Any] | None:
    run_dir = store.run_dir
    reviews_dir = store.path_for("reviews")
    if not reviews_dir.is_dir():
        return None
    summary = _read_json(store.path_for("reviews/review_summary.json"))
    if not isinstance(summary, dict):
        packets = [p for p in reviews_dir.glob("*.json") if p.name != "review_summary.json"]
        if packets:
            archive_script = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts" / "review_archive.py"
            if archive_script.is_file():
                try:
                    spec = importlib.util.spec_from_file_location("omp_review_archive_ro", archive_script)
                    if spec is not None and spec.loader is not None:
                        mod = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(mod)
                        verified = mod.verify_reviews(run_dir)
                        if isinstance(verified, dict):
                            summary = verified
                except Exception:  # noqa: BLE001
                    summary = None
    trail_path = store.path_for("reviews/decision_audit_trail.md")
    audit_trail_md = ""
    if trail_path.is_file():
        try:
            audit_trail_md = trail_path.read_text(encoding="utf-8")[:12000]
        except OSError:
            audit_trail_md = ""
    if summary is None and not audit_trail_md:
        return None
    bundle = dict(summary) if isinstance(summary, dict) else {"status": "PARTIAL", "chain_intact": False}
    bundle["has_audit_trail"] = bool(audit_trail_md)
    bundle["audit_trail_md"] = audit_trail_md
    return bundle


def build_signoff_summary(detail: dict[str, Any]) -> dict[str, Any]:
    """Aggregate the shared Human Summary projection for human sign-off."""
    blockers: list[str] = []
    summary = detail.get("human_summary") if isinstance(detail.get("human_summary"), dict) else {}
    closure = summary.get("closure") if isinstance(summary.get("closure"), dict) else {}
    open_items = closure.get("open_gates") if isinstance(closure.get("open_gates"), list) else []
    counts = summary.get("gate_counts") if isinstance(summary.get("gate_counts"), dict) else {}
    open_gates: list[str] = []
    for gate in open_items:
        if not isinstance(gate, dict):
            continue
        name = str(gate.get("name") or "unnamed")
        verdict = str(gate.get("verdict") or "")
        open_gates.append(name)
        if verdict == "FAIL":
            blockers.append(f"Gate FAIL: {name}")
        elif verdict == "MISSING":
            blockers.append(f"Gate MISSING: {name}")

    fluxes = detail.get("fluxes") if isinstance(detail.get("fluxes"), dict) else {}
    metrics_bus = detail.get("metrics_bus") if isinstance(detail.get("metrics_bus"), dict) else {}
    bus_cons = metrics_bus.get("conservation") if isinstance(metrics_bus.get("conservation"), dict) else {}
    finite_ok = metrics_bus.get("finite_ok", True) if metrics_bus else True
    if finite_ok is False:
        blockers.append("Metrics bus contains non-finite values")
    conservation_summary = {
        "accuracy": fluxes.get("accuracy") or ("flux-report" if bus_cons else None),
        "source_channel": bus_cons.get("source_channel") or fluxes.get("source_channel"),
        "reported_net": bus_cons.get("reported_net", fluxes.get("reported_net")),
        "recomputed_net": bus_cons.get("recomputed_net", fluxes.get("recomputed_net")),
        "relative": bus_cons.get("relative_imbalance", fluxes.get("relative")),
        "finite_ok": finite_ok,
    }

    events = detail.get("events") if isinstance(detail.get("events"), list) else []
    rec_plan = detail.get("recovery_plan") if isinstance(detail.get("recovery_plan"), dict) else {}
    latest_state = rec_plan.get("state")
    if latest_state in {"ESCALATE_HUMAN", "HALTED_BUDGET_EXHAUSTED", "HALTED_RESIDUAL_WORSENED"}:
        blockers.append(f"Recovery state requires human resolution: {latest_state}")
    recovery_summary = {
        "event_count": len(events),
        "rollback_count": sum(1 for e in events if e.get("action") == "checkpoint_rollback"),
        "urf_step_downs": sum(1 for e in events if e.get("action") == "urf_step_down"),
        "dt_halvings": sum(1 for e in events if e.get("action") == "dt_halve"),
        "latest_state": latest_state,
        "attempts_used": rec_plan.get("attempts_used"),
    }

    reviews = summary.get("review") if isinstance(summary.get("review"), dict) else {}
    if reviews.get("chain_intact") is False:
        blockers.append("Multi-model review SHA-256 chain is broken")
    review_summary = {
        "available": bool(reviews.get("available")),
        "chain_intact": reviews.get("chain_intact"),
        "packet_count": reviews.get("packet_count", 0),
        "dissent_count": reviews.get("dissent_count", 0),
        "final_ai_verdict": reviews.get("final_ai_verdict"),
        "severity_counts": reviews.get("severity_counts"),
        "has_audit_trail": bool(reviews.get("has_audit_trail")),
    }

    figures = detail.get("figures") if isinstance(detail.get("figures"), list) else []
    fig_qc = detail.get("figure_qc") if isinstance(detail.get("figure_qc"), dict) else {}
    cap_qc = detail.get("caption_qc") if isinstance(detail.get("caption_qc"), dict) else {}
    if fig_qc.get("status") == "FAIL":
        blockers.append("Figure QC status is FAIL")
    if cap_qc.get("status") == "FAIL":
        blockers.append("Caption QC status is FAIL")
    figure_summary = {
        "figure_count": len(figures),
        "publication_count": sum(1 for f in figures if f.get("publication_mode")),
        "figure_qc_status": fig_qc.get("status"),
        "caption_qc_status": cap_qc.get("status"),
    }

    return {
        "human_signoff_required": True,
        "ai_cannot_award_pass": True,
        "gates_summary": {
            "total": len(summary.get("declared_gates") or []),
            "pass_count": counts.get("PASS", 0),
            "evidence_complete_count": counts.get("EVIDENCE-COMPLETE", 0),
            "fail_count": counts.get("FAIL", 0),
            "na_count": counts.get("N/A", 0),
            "open_gates": open_gates,
            "missing_gates": list(summary.get("missing_gates") or []),
            "all_evidence_ready": bool(summary.get("declared_gates"))
            and not open_gates
            and summary.get("evidence_status") == "closed",
        },
        "conservation_summary": conservation_summary,
        "recovery_summary": recovery_summary,
        "review_summary": review_summary,
        "figure_summary": figure_summary,
        "blockers": blockers,
    }


def _resolve_run_dir(project: str, run_id: str, root: Path) -> Path | None:
    if not project or not run_id:
        return None
    if run_id in {".", ".."} or Path(run_id).name != run_id:
        return None
    if project not in {ROOT_PROJECT, "runs"} and (
        project in {".", ".."} or Path(project).name != project
    ):
        return None
    candidates: list[tuple[Path, Path]] = []
    if project != ROOT_PROJECT:
        candidates.append(((root / "projects").resolve(), root / "projects" / project / "runs" / run_id))
    if project in {ROOT_PROJECT, "runs"}:
        candidates.append(((root / "runs").resolve(), root / "runs" / run_id))
    for allowed, candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_relative_to(allowed) and resolved.is_dir():
            return resolved
    return None


def _build_run_detail(
    project: str, run_id: str, run_dir: Path, root: Path
) -> dict[str, Any]:
    store = RunArtifactStore(run_dir)
    facts = load_human_summary_facts(run_dir)
    summary = project_human_summary_facts(facts)

    ops: list[dict[str, Any]] = []
    ops_dir = store.path_for("derived/ops")
    if ops_dir.is_dir():
        for res_file in sorted(ops_dir.glob("*/*.json")):
            data = _read_json(res_file)
            if isinstance(data, dict):
                if "op_id" not in data:
                    data = dict(data)
                    data["op_id"] = f"{res_file.parent.name}/{res_file.stem}"
                ops.append(data)

    rec_by_stem, merged_receipt = _collect_figure_receipts(run_dir)
    captions_doc = _read_json(store.path_for("captions/captions.json"))
    caption_by_scene: dict[str, dict[str, Any]] = {}
    if isinstance(captions_doc, dict):
        for c in captions_doc.get("captions") or []:
            if isinstance(c, dict) and c.get("scene"):
                caption_by_scene[str(c["scene"])] = c

    caption_qc = _read_json(store.path_for("caption-qc.json"))
    if caption_qc is None and isinstance(captions_doc, dict):
        try:
            import caption_qc as caption_qc_mod

            caption_qc = caption_qc_mod.audit_captions(captions_doc, merged_receipt)
        except Exception:  # noqa: BLE001
            caption_qc = None

    figures: list[dict[str, Any]] = []
    for png in sorted(run_dir.rglob("*.png")):
        if not _is_safe_artifact(png, root=root):
            continue
        rel_to_root = png.resolve().relative_to(root.resolve()).as_posix()
        rel_to_run = png.resolve().relative_to(run_dir).as_posix()
        rec_meta = rec_by_stem.get(png.stem) or {}
        cap_meta = caption_by_scene.get(png.stem)
        figures.append(
            {
                "name": png.name,
                "stem": png.stem,
                "rel_path": rel_to_run,
                "bytes": int(png.stat().st_size),
                "url": "/api/artifact?path=" + urllib.parse.quote(rel_to_root),
                "renderer": rec_meta.get("renderer") or (cap_meta or {}).get("renderer"),
                "effective_dpi_x": rec_meta.get("effective_dpi_x"),
                "effective_dpi_y": rec_meta.get("effective_dpi_y"),
                "pixels": rec_meta.get("pixels"),
                "publication_mode": rec_meta.get("publication_mode"),
                "caption": cap_meta,
            }
        )

    figure_qc = _read_json(store.path_for("figure-qc-final.json")) or _read_json(
        store.path_for("figure-qc.json")
    )
    report_md = ""
    report_path = store.path_for("report.md")
    if report_path.is_file():
        try:
            report_md = report_path.read_text(encoding="utf-8")[:6000]
        except OSError:
            report_md = ""

    detail = {
        "id": f"{project}/{run_id}",
        "project": project,
        "run_id": run_id,
        "run": facts.get("run"),
        "baseline": _read_json(store.path_for("derived/baseline.json")),
        "mesh": _read_json(store.path_for("derived/mesh.json")),
        "fluxes": _read_json(store.path_for("derived/fluxes.json")),
        "wall": _read_json(store.path_for("derived/wall_resolution.json")),
        "series": _read_json(store.path_for("derived/series.json")),
        "gates": facts.get("gates"),
        "validate": _read_json(store.path_for("validate-run.json")),
        "outputs": facts.get("outputs"),
        "resource": _read_json(store.path_for("resource_status.json")),
        "figure_qc": figure_qc,
        "captions": captions_doc,
        "caption_qc": caption_qc,
        "benchmark": _read_json(store.path_for("benchmark-summary.json")),
        "events": _events_from_text(facts.get("events_text")),
        "recovery_plan": _read_json(store.path_for("derived/recovery_plan.json")),
        "metrics_bus": _read_json(store.path_for("derived/metrics_bus.json")),
        "reviews": _load_review_bundle(store),
        "ops": ops,
        "figures": figures,
        "report_md": report_md,
        "current": summary["current"],
        "current_doc": facts.get("current"),
        "manifest": facts.get("manifest"),
        "human_summary": summary,
        "overall_verdict": summary["overall_verdict"],
        "evidence_status": summary["evidence_status"],
        "missing_gates": summary["missing_gates"],
        "current_version": summary["current"]["result_version"],
    }
    detail["signoff"] = build_signoff_summary(detail)
    return detail


def load_run_detail(project: str, run_id: str, root: Path = ROOT) -> dict[str, Any] | None:
    run_dir = _resolve_run_dir(project, run_id, root)
    if run_dir is None:
        return None
    for _ in range(2):
        before = _run_fingerprint(run_dir)
        detail = _build_run_detail(project, run_id, run_dir, root)
        after = _run_fingerprint(run_dir)
        if before == after:
            detail["fingerprint"] = after
            detail["fingerprint_stable"] = True
            return detail
    detail["fingerprint"] = after
    detail["fingerprint_stable"] = False
    return detail


def _run_key(parts: list[str]) -> tuple[str, str] | None:
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) == 1:
        return ROOT_PROJECT, parts[0]
    return None


def make_handler(root: Path = ROOT, web_dir: Path = WEB_DIR):
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path) -> None:
            mime, _ = mimetypes.guess_type(str(path))
            content_type = mime or "application/octet-stream"
            if content_type.startswith("text/") or content_type == "application/javascript":
                content_type += "; charset=utf-8"
            body = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/api/runs":
                self._send_json({"runs": discover_runs(root)})
                return

            if path == "/api/multi-load":
                self._send_json({"benchmark": load_latest_multi_load(root)})
                return

            if path == "/api/plan-bl":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    import mesh_gci_toolkit

                    velocity = float((qs.get("velocity") or ["14.35"])[0])
                    density = float((qs.get("density") or ["1.16"])[0])
                    viscosity = float((qs.get("viscosity") or ["1.72e-5"])[0])
                    length = float((qs.get("length") or ["7.8"])[0])
                    target_yplus = float((qs.get("target_yplus") or ["100"])[0])
                    growth_rate = float((qs.get("growth_rate") or ["1.2"])[0])
                    n_layers = int((qs.get("n_layers") or ["10"])[0])
                    obs_min = qs.get("obs_min")
                    obs_max = qs.get("obs_max")
                    observed = (float(obs_min[0]), float(obs_max[0])) if (obs_min and obs_max) else None
                    plan = mesh_gci_toolkit.plan_boundary_layer(
                        velocity_m_s=velocity,
                        density_kg_m3=density,
                        viscosity_pa_s=viscosity,
                        length_m=length,
                        target_yplus=target_yplus,
                        growth_rate=growth_rate,
                        n_layers=n_layers,
                        observed_ystar_range=observed,
                    )
                    self._send_json(plan)
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/pitfalls":
                from omp_platform.pitfalls import load_pitfalls

                items = [
                    {
                        "id": p.id,
                        "category": p.category,
                        "severity": p.severity,
                        "applies_to": list(p.applies_to),
                        "summary": p.summary,
                        "fix": p.fix,
                        "auto_action": p.auto_action,
                    }
                    for p in load_pitfalls()
                ]
                self._send_json({"count": len(items), "pitfalls": items})
                return

            if path == "/api/oracle":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    from omp_platform.physics_oracle import run_oracle

                    spec: dict[str, Any] = {}
                    for k in ("rho", "velocity", "diameter", "mu", "length", "simulated_dp_pa", "inflow_kg_s", "outflow_kg_s", "yplus_mean", "yplus_max"):
                        if k in qs and qs[k][0] != "":
                            spec[k] = float(qs[k][0])
                    for k in ("turbulence_model", "wall_treatment"):
                        if k in qs and qs[k][0]:
                            spec[k] = qs[k][0]
                    self._send_json(run_oracle(spec))
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/diagnose":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    import tempfile
                    from omp_platform import fluent_error_locator

                    urf_p = float((qs.get("urf_p") or ["0.30"])[0])
                    raw_dt = (qs.get("dt_s") or [""])[0]
                    dt_s = float(raw_dt) if raw_dt else None
                    text = (qs.get("text") or [""])[0]
                    if text:
                        with tempfile.NamedTemporaryFile("w", suffix=".trn", encoding="utf-8", delete=False) as tf:
                            tf.write(text)
                            tmp_path = Path(tf.name)
                        try:
                            report = fluent_error_locator.locate_errors(
                                tmp_path, current_urf_p=urf_p, current_dt_s=dt_s, encoding="utf-8"
                            )
                        finally:
                            tmp_path.unlink(missing_ok=True)
                        from omp_platform.pitfalls import match_text

                        report["pitfall_hits"] = match_text(text, mode="symptom")
                        self._send_json(report)
                        return
                    project = (qs.get("project") or [""])[0]
                    run_id = (qs.get("run_id") or [""])[0]
                    if not project or not run_id:
                        self._send_json({"error": "provide text or project+run_id"}, HTTPStatus.BAD_REQUEST)
                        return
                    run_dir = (root / "projects" / project / "runs" / run_id).resolve()
                    if not run_dir.is_relative_to((root / "projects").resolve()) or not run_dir.is_dir():
                        self._send_json({"error": "run not found"}, HTTPStatus.NOT_FOUND)
                        return
                    trns = [
                        p
                        for p in sorted(run_dir.rglob("*"))
                        if p.is_file() and p.suffix.lower() in {".trn", ".log"} and "server-info" not in p.name.lower()
                    ]
                    if not trns:
                        self._send_json({"status": "NO_TRANSCRIPT", "findings": [], "recommendations": []})
                        return
                    wall_json = run_dir / "derived" / "wall_resolution.json"
                    report = fluent_error_locator.locate_errors(
                        trns[0],
                        wall_json=wall_json if wall_json.is_file() else None,
                        current_urf_p=urf_p,
                        current_dt_s=dt_s,
                    )
                    self._send_json(report)
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path.startswith("/api/signoff/"):
                parts = [urllib.parse.unquote(p) for p in path[len("/api/signoff/") :].split("/") if p]
                key = _run_key(parts)
                if key is None:
                    self._send_json({"error": "expected /api/signoff/<project>/<run_id>"}, HTTPStatus.BAD_REQUEST)
                    return
                detail = load_run_detail(key[0], key[1], root)
                if detail is None:
                    self._send_json({"error": "run not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(
                    {
                        "id": detail["id"],
                        "project": detail["project"],
                        "run_id": detail["run_id"],
                        "fingerprint": detail["fingerprint"],
                        "signoff": detail["signoff"],
                        "reviews": detail["reviews"],
                        "recovery_plan": detail["recovery_plan"],
                        "metrics_bus": detail["metrics_bus"],
                        "current": detail["current"],
                        "human_summary": detail["human_summary"],
                        "overall_verdict": detail["overall_verdict"],
                        "evidence_status": detail["evidence_status"],
                        "missing_gates": detail["missing_gates"],
                        "current_version": detail["current_version"],
                    }
                )
                return

            if path.startswith("/api/runs/"):
                parts = [urllib.parse.unquote(p) for p in path[len("/api/runs/") :].split("/") if p]
                key = _run_key(parts)
                if key is None:
                    self._send_json({"error": "expected /api/runs/<project>/<run_id>"}, HTTPStatus.BAD_REQUEST)
                    return
                detail = load_run_detail(key[0], key[1], root)
                if detail is None:
                    self._send_json({"error": "run not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(detail)
                return

            if path == "/api/artifact":
                qs = urllib.parse.parse_qs(parsed.query)
                rel = (qs.get("path") or [""])[0]
                if not rel:
                    self._send_json({"error": "missing path"}, HTTPStatus.BAD_REQUEST)
                    return
                candidate = (root / rel).resolve()
                if not _is_safe_artifact(candidate, root=root):
                    self._send_json({"error": "forbidden or missing artifact"}, HTTPStatus.FORBIDDEN)
                    return
                self._send_file(candidate)
                return

            # Static frontend files
            rel_static = "index.html" if path in ("", "/") else path.lstrip("/")
            static_file = (web_dir / rel_static).resolve()
            if not static_file.is_relative_to(web_dir.resolve()) or not static_file.is_file():
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send_file(static_file)

    return DashboardHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Start the Fluent simulation lifecycle dashboard server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(ROOT, WEB_DIR))
    print(f"Sim Dashboard listening on http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
