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
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
WEB_DIR = ROOT / "web" / "sim-dashboard"
ALLOWED_ARTIFACT_ROOTS = (ROOT / "projects", ROOT / "runs")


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


def discover_runs(root: Path = ROOT) -> list[dict[str, Any]]:
    """Discover simulation runs under projects/*/runs/*."""
    found: list[dict[str, Any]] = []
    projects_dir = root / "projects"
    if projects_dir.is_dir():
        for proj_dir in sorted(projects_dir.iterdir()):
            runs_dir = proj_dir / "runs"
            if not runs_dir.is_dir():
                continue
            for run_dir in runs_dir.iterdir():
                if not run_dir.is_dir():
                    continue
                has_run_marker = (
                    any((run_dir / name).is_file() for name in ("run.json", "report.md", "gates.json", "benchmark-summary.json"))
                    or (run_dir / "captions" / "captions.json").is_file()
                    or (run_dir / "reviews" / "review_summary.json").is_file()
                    or (run_dir / "derived" / "recovery_plan.json").is_file()
                    or (run_dir / "derived" / "metrics_bus.json").is_file()
                    or any((run_dir / "figures").rglob("manifest.json")) if (run_dir / "figures").is_dir() else False
                )
                if not has_run_marker:
                    continue
                run_meta = _read_json(run_dir / "run.json") or {}
                validate = _read_json(run_dir / "validate-run.json") or {}
                gates_doc = _read_json(run_dir / "gates.json") or {}
                gate_list = gates_doc.get("gates") if isinstance(gates_doc, dict) else []
                ev_complete = sum(1 for g in (gate_list or []) if g.get("verdict") == "EVIDENCE-COMPLETE")
                mtime = run_dir.stat().st_mtime
                for candidate in (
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
                    cp = run_dir / candidate
                    if cp.is_file():
                        mtime = max(mtime, cp.stat().st_mtime)
                found.append(
                    {
                        "id": f"{proj_dir.name}/{run_dir.name}",
                        "project": proj_dir.name,
                        "run_id": run_dir.name,
                        "mode": run_meta.get("mode", "post-only"),
                        "status": validate.get("status", "DOCUMENTED"),
                        "evidence_complete_gates": ev_complete,
                        "total_gates": len(gate_list or []),
                        "has_baseline": (run_dir / "derived" / "baseline.json").is_file(),
                        "has_ops": (run_dir / "derived" / "ops").is_dir(),
                        "has_captions": (run_dir / "captions" / "captions.json").is_file(),
                        "has_reviews": (run_dir / "reviews").is_dir(),
                        "has_recovery_plan": (run_dir / "derived" / "recovery_plan.json").is_file(),
                        "mtime": mtime,
                    }
                )
    found.sort(key=lambda r: r["mtime"], reverse=True)
    return found


def _run_fingerprint(run_dir: Path) -> str:
    digest = hashlib.sha256()
    watched = [
        "run.json",
        "gates.json",
        "outputs.json",
        "events.jsonl",
        "validate-run.json",
        "figure-qc-final.json",
        "figure-qc.json",
        "caption-qc.json",
        "captions/captions.json",
        "benchmark-summary.json",
        "resource_status.json",
        "derived/baseline.json",
        "derived/mesh.json",
        "derived/fluxes.json",
        "derived/wall_resolution.json",
        "derived/series.json",
    ]
    for rel in watched:
        p = run_dir / rel
        if p.is_file():
            st = p.stat()
            digest.update(f"{rel}:{st.st_size}:{st.st_mtime_ns};".encode("utf-8"))
    ops_dir = run_dir / "derived" / "ops"
    if ops_dir.is_dir():
        for res in sorted(ops_dir.glob("*/*.json")):
            st = res.stat()
            digest.update(f"{res.parent.name}/{res.name}:{st.st_size}:{st.st_mtime_ns};".encode("utf-8"))
    return digest.hexdigest()[:16]


def load_latest_multi_load(root: Path = ROOT) -> dict[str, Any] | None:
    """Return the latest M3 multi-load benchmark summary if available."""
    candidates: list[Path] = []
    projects_dir = root / "projects"
    if projects_dir.is_dir():
        for p in projects_dir.glob("*/runs/*/benchmark-summary.json"):
            if p.is_file():
                candidates.append(p)
    if not candidates:
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    data = _read_json(latest)
    if not isinstance(data, dict):
        return None
    data = dict(data)
    data["_source_run"] = f"{latest.parents[2].name}/{latest.parent.name}"
    return data


def _collect_figure_receipts(run_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    by_stem: dict[str, dict[str, Any]] = {}
    merged_receipts: list[dict[str, Any]] = []
    figs_dir = run_dir / "figures"
    if not figs_dir.is_dir():
        return by_stem, {"receipts": []}
    for rec_file in sorted(figs_dir.rglob("render-receipt.json")):
        doc = _read_json(rec_file)
        if not isinstance(doc, dict):
            continue
        for item in doc.get("receipts") or []:
            if isinstance(item, dict) and item.get("scene"):
                merged_receipts.append(item)
                by_stem[str(item["scene"])] = item
    return by_stem, {"receipts": merged_receipts}


def _load_review_bundle(run_dir: Path) -> dict[str, Any] | None:
    reviews_dir = run_dir / "reviews"
    if not reviews_dir.is_dir():
        return None
    summary = _read_json(reviews_dir / "review_summary.json")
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
    trail_path = reviews_dir / "decision_audit_trail.md"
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
    """Aggregate gates, conservation, adaptive recovery, reviews, and figures for human sign-off."""
    blockers: list[str] = []
    gates_doc = detail.get("gates") if isinstance(detail.get("gates"), dict) else {}
    gate_list = gates_doc.get("gates") if isinstance(gates_doc, dict) else []
    gate_items = [g for g in (gate_list or []) if isinstance(g, dict)]
    counts = {"PASS": 0, "EVIDENCE-COMPLETE": 0, "FAIL": 0, "N/A": 0}
    open_gates: list[str] = []
    for gate in gate_items:
        verdict = str(gate.get("verdict") or "OPEN")
        if verdict in counts:
            counts[verdict] += 1
        if verdict not in {"PASS", "EVIDENCE-COMPLETE", "N/A"}:
            open_gates.append(str(gate.get("name") or "unnamed"))
        if verdict == "FAIL":
            blockers.append(f"Gate FAIL: {gate.get('name')}")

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

    reviews = detail.get("reviews") if isinstance(detail.get("reviews"), dict) else {}
    if reviews and reviews.get("chain_intact") is False:
        blockers.append("Multi-model review SHA-256 chain is broken")
    review_summary = {
        "available": bool(reviews),
        "chain_intact": reviews.get("chain_intact") if reviews else None,
        "packet_count": reviews.get("packet_count", 0) if reviews else 0,
        "dissent_count": reviews.get("dissent_count", 0) if reviews else 0,
        "final_ai_verdict": reviews.get("final_ai_verdict") if reviews else None,
        "severity_counts": reviews.get("severity_counts") if reviews else None,
        "has_audit_trail": bool(reviews.get("has_audit_trail")) if reviews else False,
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
            "total": len(gate_items),
            "pass_count": counts["PASS"],
            "evidence_complete_count": counts["EVIDENCE-COMPLETE"],
            "fail_count": counts["FAIL"],
            "na_count": counts["N/A"],
            "open_gates": open_gates,
            "all_evidence_ready": bool(gate_items) and not open_gates,
        },
        "conservation_summary": conservation_summary,
        "recovery_summary": recovery_summary,
        "review_summary": review_summary,
        "figure_summary": figure_summary,
        "blockers": blockers,
    }


def load_run_detail(project: str, run_id: str, root: Path = ROOT) -> dict[str, Any] | None:
    run_dir = (root / "projects" / project / "runs" / run_id).resolve()
    allowed_parent = (root / "projects").resolve()
    if not run_dir.is_relative_to(allowed_parent) or not run_dir.is_dir():
        return None

    ops: list[dict[str, Any]] = []
    ops_dir = run_dir / "derived" / "ops"
    if ops_dir.is_dir():
        for res_file in sorted(ops_dir.glob("*/*.json")):
            data = _read_json(res_file)
            if isinstance(data, dict):
                if "op_id" not in data:
                    data = dict(data)
                    data["op_id"] = f"{res_file.parent.name}/{res_file.stem}"
                ops.append(data)

    rec_by_stem, merged_receipt = _collect_figure_receipts(run_dir)
    captions_doc = _read_json(run_dir / "captions" / "captions.json")
    caption_by_scene: dict[str, dict[str, Any]] = {}
    if isinstance(captions_doc, dict):
        for c in captions_doc.get("captions") or []:
            if isinstance(c, dict) and c.get("scene"):
                caption_by_scene[str(c["scene"])] = c

    caption_qc = _read_json(run_dir / "caption-qc.json")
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

    figure_qc = _read_json(run_dir / "figure-qc-final.json") or _read_json(run_dir / "figure-qc.json")
    report_md = ""
    report_path = run_dir / "report.md"
    if report_path.is_file():
        try:
            report_md = report_path.read_text(encoding="utf-8")[:6000]
        except OSError:
            report_md = ""

    detail = {
        "id": f"{project}/{run_id}",
        "project": project,
        "run_id": run_id,
        "fingerprint": _run_fingerprint(run_dir),
        "run": _read_json(run_dir / "run.json"),
        "baseline": _read_json(run_dir / "derived" / "baseline.json"),
        "mesh": _read_json(run_dir / "derived" / "mesh.json"),
        "fluxes": _read_json(run_dir / "derived" / "fluxes.json"),
        "wall": _read_json(run_dir / "derived" / "wall_resolution.json"),
        "series": _read_json(run_dir / "derived" / "series.json"),
        "gates": _read_json(run_dir / "gates.json"),
        "validate": _read_json(run_dir / "validate-run.json"),
        "outputs": _read_json(run_dir / "outputs.json"),
        "resource": _read_json(run_dir / "resource_status.json"),
        "figure_qc": figure_qc,
        "captions": captions_doc,
        "caption_qc": caption_qc,
        "benchmark": _read_json(run_dir / "benchmark-summary.json"),
        "events": _read_jsonl(run_dir / "events.jsonl"),
        "recovery_plan": _read_json(run_dir / "derived" / "recovery_plan.json"),
        "metrics_bus": _read_json(run_dir / "derived" / "metrics_bus.json"),
        "reviews": _load_review_bundle(run_dir),
        "ops": ops,
        "figures": figures,
        "report_md": report_md,
    }
    detail["signoff"] = build_signoff_summary(detail)
    return detail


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
                    import fluent_error_locator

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
                if len(parts) != 2:
                    self._send_json({"error": "expected /api/signoff/<project>/<run_id>"}, HTTPStatus.BAD_REQUEST)
                    return
                detail = load_run_detail(parts[0], parts[1], root)
                if detail is None:
                    self._send_json({"error": "run not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(
                    {
                        "id": detail["id"],
                        "project": parts[0],
                        "run_id": parts[1],
                        "fingerprint": detail["fingerprint"],
                        "signoff": detail["signoff"],
                        "reviews": detail["reviews"],
                        "recovery_plan": detail["recovery_plan"],
                        "metrics_bus": detail["metrics_bus"],
                    }
                )
                return

            if path.startswith("/api/runs/"):
                parts = [urllib.parse.unquote(p) for p in path[len("/api/runs/") :].split("/") if p]
                if len(parts) != 2:
                    self._send_json({"error": "expected /api/runs/<project>/<run_id>"}, HTTPStatus.BAD_REQUEST)
                    return
                detail = load_run_detail(parts[0], parts[1], root)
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
