"""Offline transfer checks. Freeze code, record first attempts, then open the answer key."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from scripts.transfer_protocol import (batch, digest, fingerprints, parse, paths, prepare_attempt, save_new,
                                       score, seal)

from omp_platform.convergence.criteria import convergence_plan
from omp_platform.post.cff_pair import validate_pair
from omp_platform.spec_identity import normalized_identity
from omp_platform.store import sha256_file
from omp_platform.tx.plan_compiler import check_execution_route, compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project


def code_digest():
    files = [Path(__file__).resolve(), ROOT / "scripts/transfer_protocol.py", ROOT / "pyproject.toml",
             *sorted((ROOT / "src").rglob("*.py"))]
    return digest({p.relative_to(ROOT).as_posix(): sha256_file(p) for p in files})


def freeze(folder):
    folder.mkdir(parents=True, exist_ok=True)
    save_new(folder / "freeze.json", dict(code_sha256=code_digest(), scope="offline", live_solve=False))


def inspect_spec(raw):
    """Check structural executability only. Never replace a missing mesh or solve."""
    spec, physical = normalize_project(raw)
    if spec.get("schema_version") not in (2, 3) or not (spec.get("solution") or {}).get("stages"):
        raise ValueError("missing_solve_schedule")
    recipe = bool(spec.get("mesh"))
    patch = {"build_mesh": True} if recipe else {"solve_spec": True}
    plan = compile_transaction_plan(spec, patch, registered_source=spec["source"]["rel_path"])
    if recipe and spec["schema_version"] == 2:
        check_execution_route(plan.spec_ir, solve=True, generated_mesh=True)
    if plan.precheck["overall_verdict"] not in ("EVIDENCE-COMPLETE", "N/A"):
        raise ValueError("precheck_blocked")
    required = {"build_mesh"} if recipe else {"solve_stage", "save_verify"}
    if not required <= {op.op_type for op in plan.ops}:
        raise ValueError("missing_mesh_operations" if recipe else "missing_solve_operations")
    stages = convergence_plan(spec)
    for stage in stages:
        if stage.get("acceptance_possible") is False:
            raise ValueError(stage["reason"])
    # A compiled meshing recipe is not an importable solver source.
    return dict(outcome="mesh_required" if recipe else "compiled",
                **normalized_identity(spec, physical),
                stages=stages, precheck=plan.precheck["overall_verdict"])


def inspect_input(root, item):
    files = paths(root, item)
    path = files[-1]
    if item["kind"] == "spec":
        data = path.read_bytes()
        try:
            raw = parse(data)
            if not isinstance(raw, dict):
                raise ValueError("invalid_spec_document")
            result = inspect_spec(raw)
        except ValueError as exc:
            if isinstance(exc, (json.JSONDecodeError, UnicodeError)):
                code = "invalid_spec_document"
            elif hasattr(exc, "errors"):
                err = exc.errors()[0]
                code = ".".join(map(str, err["loc"])) + "/" + err["type"]
            else:
                code = str(exc).splitlines()[0] if str(exc) else "invalid_spec_document"
            result = dict(outcome="rejected", reason=code)
        return dict(result, input_sha256=hashlib.sha256(data).hexdigest())
    if len(files) != 2:
        return dict(outcome="unknown", reason="missing_paired_case", input_sha256=sha256_file(path))
    case = files[0]
    hashes = [sha256_file(case), sha256_file(path)]
    try:
        result = validate_pair(case, path, inspect_regions=True)
    except (KeyError, ValueError) as exc:
        # An absent link is not evidence that a different Case was used.
        reason = str(exc).split(":")[0][:80] if isinstance(exc, ValueError) else "missing_cff_metadata"
        status = "rejected" if reason == "Data references a different Case" else "unknown"
        return dict(outcome=status, reason=reason, input_sha256=digest(hashes))
    if hashes != [sha256_file(case), sha256_file(path)]:
        raise ValueError("pair_changed_during_validation")
    missing = result.get('unverified_fields', [])
    return dict(outcome="partial" if missing else "fields_valid", unverified_fields=missing,
                dimension=result["dimension"], cells=result["cell_count"],
                phase_fields=result["phase_fields"], phase_count=result["phase_count"],
                fields=result["fields"], region_counts=result["region_counts"], input_sha256=digest(hashes))


def run(folder, manifest, *, root=None, retest_of=None, commitment=None):
    frozen = parse((folder / "freeze.json").read_bytes())
    if frozen != dict(code_sha256=code_digest(), scope="offline", live_solve=False):
        raise ValueError("implementation_changed")
    root = (root or manifest.parent).resolve()
    attempt, items = prepare_attempt(folder, frozen, manifest, root, retest_of, commitment)
    results = []
    with (folder / "attempts.jsonl").open("x", encoding="utf-8") as output:
        for item in items:
            start = time.monotonic()
            try:
                row = inspect_input(root, item)
            except (ValueError, OSError, LookupError, TypeError, ArithmeticError, RuntimeError) as exc:
                # Infrastructure failures and malformed files cannot count as a correct refusal.
                row = dict(outcome="unknown", reason=type(exc).__name__)
            actual = row.setdefault("input_sha256", attempt["inputs"][item["id"]])
            if actual != attempt["inputs"][item["id"]]:
                raise ValueError("attempt_inputs_changed")
            row.update(id=item["id"], group=item["group"], kind=item["kind"], elapsed_s=round(time.monotonic() - start, 6))
            output.write(json.dumps(row, allow_nan=False) + "\n")
            output.flush()
            results.append(row)
    if (frozen["code_sha256"] != code_digest() or parse((folder / "freeze.json").read_bytes()) != frozen
            or parse((folder / "started.json").read_bytes()) != attempt
            or batch(manifest)[0] != attempt["manifest_sha256"]
            or fingerprints(root, items) != attempt["inputs"]):
        raise ValueError("attempt_inputs_changed")
    save_new(folder / "completed.json", dict(attempt, results_sha256=digest(results)))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "seal", "run", "score"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("input", type=Path, nargs="?")
    parser.add_argument("--root", type=Path, help="Explicit input directory for a separate manifest")
    parser.add_argument('--retest-of', type=Path, help='Previous completed attempt on this manifest')
    parser.add_argument("--answers", type=Path, help="Custodian-only answer key for seal")
    parser.add_argument("--seal", type=Path, help="Precommitted manifest, input hashes and answer digest")
    parser.add_argument("--seal-sha256", help="Independently recorded commitment hash")
    args = parser.parse_args()
    if args.seal_sha256 is not None and args.action not in ("run", "score"):
        parser.error("--seal-sha256 belongs to run or score")
    if args.answers and args.action != "seal":
        parser.error("evaluation cannot receive an answer key via --answers")
    if args.action != "run" and (args.retest_of or args.seal):
        parser.error("--retest-of and --seal are run options")
    if args.action == "freeze":
        freeze(args.folder)
    elif not args.input:
        parser.error("provide a manifest or separate answer key")
    elif args.action == "seal":
        if not args.answers:
            parser.error("seal requires --answers")
        locked = seal(args.input, parse(args.answers.read_bytes()), root=args.root)
        args.folder.mkdir(parents=True, exist_ok=True)
        save_new(args.folder / "seal.json", locked)
        print(digest(locked))
    elif args.action == "run":
        locked = parse(args.seal.read_bytes()) if args.seal else None
        if (args.seal or args.seal_sha256) and (not locked or digest(locked) != args.seal_sha256):
            parser.error("provide the matching seal and independent digest")
        print(json.dumps(run(args.folder, args.input, root=args.root, retest_of=args.retest_of,
                             commitment=locked), indent=2))
    else:
        report = score(args.folder, parse(args.input.read_bytes()), seal_sha256=args.seal_sha256)
        save_new(args.folder / "score.json", report)
        print(json.dumps(report, indent=2))
        sys.exit(0 if report["passed"] else 1)
