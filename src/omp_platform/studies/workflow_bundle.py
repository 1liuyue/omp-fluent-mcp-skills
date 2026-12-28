"""Offline command for planning, replaying and independently regenerating a numerical review."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory

from ..post.internal_reference import committed
from ..post.workflow_markdown import markdown
from ..post.workflow_review import figures, replay
from ..security import resolve_confined_path
from ..store import sha256_file
from ..verdicts import Verdict
from .workflow import canonical, digest, prepare
from .workflow_trial import experiment


def _destination(root, output, projects, *, verify):
    path = resolve_confined_path(Path(output).absolute(), [root], must_exist=verify)
    if (any(p.casefold() in ("inputs", ".evidence", "runs") for p in path.parts)
            or any(path.is_relative_to(p) or p.is_relative_to(path) for p in projects)
            or path == root or not path.parent.is_dir() or path.exists() != verify
            or (verify and not path.is_dir())):
        raise ValueError("isolated_workflow_output_required")
    return path


def _files(folder):
    """Inspect the fixed bundle layout only. Never recurse into supplied links or unrelated directories."""
    entries = {}
    for parent in (folder,folder/"figures"):
        resolve_confined_path(parent,[folder],must_exist=True)
        for item in parent.iterdir():
            path = resolve_confined_path(item,[folder],must_exist=True)
            if path == folder/"figures" or path == folder/"manifest.json":
                continue
            if not path.is_file():
                raise ValueError("unexpected_review_directory")
            entries[path.relative_to(folder).as_posix()] = sha256_file(path)
    return entries


def _write_windows(folder, clock):
    """Recompute statistics from the actual CSV bytes before adding them to the manifest."""
    from ..convergence.sampling import sampling_diagnostics
    from ..convergence.transient import compute_time_series_stats

    for number,level in enumerate(clock["levels"], 1):
        path = folder/f"window-{number}.csv"
        names = sorted(level["metrics"])
        with path.open("x",encoding="utf8",newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["time_s",*names])
            for row in level["window_samples"]:
                writer.writerow([row["time_s"],*(row["metrics"][key] for key in names)])
        with path.open(encoding="utf8",newline="") as f:
            rows = [{k:float(v) for k,v in row.items()} for row in csv.DictReader(f)]
        times = [row["time_s"] for row in rows]
        if (not rows or len(rows) != level["active_samples"] or times != level["samples_s"][-len(rows):]
                or any(set(row) != {"time_s",*names} for row in rows)):
            raise ValueError("window_clock_or_columns_changed")
        for key in names:
            stats = compute_time_series_stats(rows,key)
            if level["metrics"][key] != dict(mean=stats["time_mean"],rms=stats["rms_fluctuation"]):
                raise ValueError("exported_statistics_changed")
            if key in level["sampling"]:
                diagnostics = sampling_diagnostics(times,[row[key] for row in rows],
                                                   turnover_s=level["turnover_s"],
                                                   tolerance=clock["relative_tolerance"])
                if diagnostics != level["sampling"][key]:
                    raise ValueError("exported_sampling_diagnostics_changed")


def _write(folder, prepared, evidence, reference, *, steady=False):
    folder.mkdir()
    plan = prepared.plan
    for name, obj in (("plan",plan),("evidence",evidence),("experiment",reference)):
        (folder/(name+".json")).write_bytes(canonical(obj))
    if steady:
        from ..post import steady_review
        plots = steady_review.figures(folder/"figures",plan,evidence)
        report = steady_review.markdown(plan,evidence,plots)
    else:
        _write_windows(folder,evidence["transient"])
        plots = figures(folder/"figures",plan,evidence)
        report = markdown(plan,evidence,reference,plots)
    (folder/"review.md").write_bytes(report.encode())
    scope = "steady_network_review" if steady else "offline_numerical_review"
    manifest = dict(version=1, scope=scope, plan_sha256=digest(plan),
                    files=_files(folder), physical_verdict=Verdict.UNKNOWN.value)
    (folder/"manifest.json").write_bytes(canonical(manifest))
    return manifest


def _verify(folder, pin, plan_pin, *, steady=False):
    path = resolve_confined_path(folder/"manifest.json",[folder],must_exist=True)
    data = committed(path,pin)
    scope = "steady_network_review" if steady else "offline_numerical_review"
    if (data["scope"] != scope or data["plan_sha256"] != plan_pin
            or data["files"] != _files(folder)):
        raise ValueError("review_artifacts_changed")
    return data


def workflow(action, request, *, root, request_sha256, plan_sha256=None, output=None,
             manifest_sha256=None, ledger=None, ledger_sha256=None, release=None):
    root = Path(root).resolve(strict=True)
    if action == "restart":
        from .network_restart import restart
        if any(x is not None for x in (manifest_sha256,ledger,ledger_sha256,release)):
            raise ValueError("unexpected_restart_arguments")
        return restart(root, request, request_sha256, plan_sha256, output)
    if action in ("design","build"):
        from .network_build import network_setup
        if any(x is not None for x in (manifest_sha256,ledger,ledger_sha256,release)):
            raise ValueError("unexpected_network_setup_arguments")
        if output is not None:
            output = _destination(root,output,(),verify=False)
        return network_setup(action,request,root,request_sha256,output=output,plan_sha256=plan_sha256)
    if action == "plan" and any(x is not None for x in (output,plan_sha256,manifest_sha256,ledger,
                                                        ledger_sha256,release)):
        raise ValueError("unexpected_plan_arguments")
    steady = action in ("steady","verify-steady")
    verify = action in ("verify","verify-steady")
    if steady and any(x is not None for x in (ledger,ledger_sha256,release)):
        raise ValueError("no_experimental_release_for_steady_review")
    if not steady and action not in ("plan","replay","verify"):
        raise ValueError("unknown_workflow_action")
    if action != "plan" and (not output or not plan_sha256 or verify != bool(manifest_sha256)):
        raise ValueError("output_and_external_commitments_required")
    prepared = prepare(root,request,request_sha256)
    pin = digest(prepared.plan)
    if action == "plan":
        prepared.recheck()
        return dict(status="planned", plan_sha256=pin, plan=prepared.plan, physical_verdict=Verdict.UNKNOWN.value)
    if pin != plan_sha256:
        raise ValueError("workflow_plan_changed")
    dest = _destination(root,output,{run.parent.parent for run in prepared.sources},verify=verify)
    if verify:
        _verify(dest,manifest_sha256,pin,steady=steady)
    if steady:
        from ..post.steady_review import replay_steady
        result = replay_steady(prepared)
        prepared.recheck(result)
        reference = dict(status="not_compared",compared=False)
    else:
        result = replay(prepared)
        prepared.recheck(result)
        reference = experiment(prepared.plan,result,root,digest,ledger=ledger,ledger_pin=ledger_sha256,release=release)
    with TemporaryDirectory(dir=dest.parent,prefix=".review-") as tmp:
        draft = Path(tmp)/"review"
        manifest = _write(draft,prepared,result,reference,steady=steady)
        prepared.recheck(result)
        if sha256_file(request) != request_sha256:
            raise ValueError("workflow_request_changed")
        if verify:
            if digest(manifest) != manifest_sha256 or manifest != _verify(dest,manifest_sha256,pin,steady=steady):
                raise ValueError("review_regeneration_mismatch")
        else:
            if dest.exists():
                raise ValueError("review_output_already_exists")
            draft.rename(dest)
    return dict(status="verified" if verify else "reviewed", plan_sha256=pin, manifest_sha256=digest(manifest),
                summary=result["summary"], experiment=reference["status"], physical_verdict=Verdict.UNKNOWN.value)
