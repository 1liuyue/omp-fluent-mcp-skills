"""Executable Thesis / Living Report Engine.

Binds report/manuscript placeholders ``{{rel/path.json:dot.path|fmt}}`` directly
to read-only run artifacts (e.g. ``derived/*.json``), failing closed on missing
keys or non-finite values, and generates cross-run numeric diff tables for
reviewer revisions.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

PLACEHOLDER_RE = re.compile(r"\{\{\s*([^:|{}]+?)\s*:\s*([^|{}]+?)(?:\s*\|\s*([^{}]+?))?\s*\}\}")


def _resolve_json_path(payload: Any, dot_path: str) -> Any:
    current = payload
    for part in dot_path.strip().split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError) as exc:
                raise KeyError(f"invalid list index {part!r} in {dot_path!r}") from exc
        else:
            raise KeyError(f"missing key {part!r} in {dot_path!r}")
    return current


def _load_artifact(run_dir: Path, rel_path: str, cache: dict[Path, Any]) -> Any:
    target = (run_dir / rel_path).resolve()
    if not target.is_relative_to(run_dir.resolve()):
        raise ValueError(f"path escapes run_dir: {rel_path}")
    if target not in cache:
        if not target.is_file():
            raise FileNotFoundError(f"missing artifact: {rel_path}")
        cache[target] = json.loads(target.read_text(encoding="utf-8"))
    return cache[target]


def _format_value(value: Any, fmt: str | None) -> str:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"non-finite value cannot be rendered: {value!r}")
    if value is None:
        raise ValueError("null value cannot be rendered without explicit handling")
    if fmt:
        spec = fmt.strip().lstrip(":")
        return format(value, spec)
    return str(value)


def render_living_template(template_text: str, run_dir: Path) -> dict[str, Any]:
    """Render all placeholders from read-only JSON artifacts under ``run_dir``."""
    cache: dict[Path, Any] = {}
    bindings: list[dict[str, Any]] = []
    errors: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        rel_file, dot_path, fmt = match.group(1).strip(), match.group(2).strip(), match.group(3)
        try:
            payload = _load_artifact(run_dir, rel_file, cache)
            val = _resolve_json_path(payload, dot_path)
            rendered = _format_value(val, fmt)
            bindings.append(
                {
                    "token": match.group(0),
                    "source": rel_file,
                    "json_path": dot_path,
                    "raw_value": val,
                    "rendered": rendered,
                }
            )
            return rendered
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{match.group(0)} -> {exc}")
            return match.group(0)

    rendered_text = PLACEHOLDER_RE.sub(_replace, template_text)
    return {
        "status": "EVIDENCE-COMPLETE" if not errors else "FAIL",
        "rendered_text": rendered_text,
        "bindings": bindings,
        "errors": errors,
    }


def diff_runs_for_template(template_text: str, run_a: Path, run_b: Path) -> dict[str, Any]:
    """Compare every template-bound numeric value between two runs."""
    res_a = render_living_template(template_text, run_a)
    res_b = render_living_template(template_text, run_b)
    map_a = {(b["source"], b["json_path"]): b for b in res_a["bindings"]}
    map_b = {(b["source"], b["json_path"]): b for b in res_b["bindings"]}
    rows: list[dict[str, Any]] = []
    for key in sorted(set(map_a) | set(map_b)):
        va = map_a.get(key, {}).get("raw_value")
        vb = map_b.get(key, {}).get("raw_value")
        delta = None
        rel_pct = None
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and not isinstance(va, bool) and not isinstance(vb, bool):
            delta = vb - va
            if va != 0:
                rel_pct = (delta / abs(va)) * 100.0
        rows.append(
            {
                "source": key[0],
                "json_path": key[1],
                "run_a": va,
                "run_b": vb,
                "delta": round(delta, 6) if delta is not None else None,
                "rel_pct": round(rel_pct, 3) if rel_pct is not None else None,
            }
        )
    return {
        "status": "EVIDENCE-COMPLETE" if not (res_a["errors"] or res_b["errors"]) else "FAIL",
        "rows": rows,
        "errors_a": res_a["errors"],
        "errors_b": res_b["errors"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render or diff living CFD reports.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r_cmd = sub.add_parser("render")
    r_cmd.add_argument("--template", type=Path, required=True)
    r_cmd.add_argument("--run-dir", type=Path, required=True)
    r_cmd.add_argument("--out", type=Path, default=None)

    d_cmd = sub.add_parser("diff")
    d_cmd.add_argument("--template", type=Path, required=True)
    d_cmd.add_argument("--run-a", type=Path, required=True)
    d_cmd.add_argument("--run-b", type=Path, required=True)

    args = parser.parse_args(argv)
    tmpl = args.template.read_text(encoding="utf-8")
    if args.cmd == "render":
        res = render_living_template(tmpl, args.run_dir)
        if args.out and res["status"] == "EVIDENCE-COMPLETE":
            args.out.write_text(res["rendered_text"], encoding="utf-8")
        print(json.dumps({k: v for k, v in res.items() if k != "rendered_text"}, indent=2, ensure_ascii=False))
        return 0 if res["status"] == "EVIDENCE-COMPLETE" else 2
    res = diff_runs_for_template(tmpl, args.run_a, args.run_b)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["status"] == "EVIDENCE-COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
