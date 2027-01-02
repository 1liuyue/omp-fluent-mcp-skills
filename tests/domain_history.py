"""Run on a fresh domain_matrix output. Mutate synthetic evidence only."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from domain_damage import Mesh, read, save, sha
from domain_matrix import build, invoke, prepare
from domain_reference import measure


def blocked(*args):
    result = invoke(*args, expected=(2,))
    assert result["status"] == "blocked" and "external_mesh_import" not in result
    assert result["solver_ready"] is False and result["mesh_qualified"] is False
    return result


def point_cases(root):
    invoke("init-project", root, "solid0")
    invoke("register-input", root/"solid0", "--file", root/"solid.step", "--category", "geometry")
    for name, point, reason in (
        ("rect", [.01, .01, .01], "point_in_material"),
        ("insert", [.022, .028, .018], "point_in_material"),
        ("rect", [0, .03, .02], "point_not_strictly_inside"),
        ("rect", [.02, .022, .02], "point_not_strictly_inside"),
        ("rect", [1, 2, 3], "point_not_strictly_inside"),
        ("solid", [.01, .01, .01], "no_internal_region"),
    ):
        project = root/(name+"0")
        source = project/"inputs/geometry"/(name+".step")
        selection = read((project if name != "solid" else root/"rect0")/"choice.json")
        path = project/(reason+str(point[0])+".json")
        save(path, dict(selection, candidate_point_m=point, source_sha256=sha(source)))
        drafts = project/"work/geometry"
        before = set(drafts.rglob("*"))
        reply = blocked("domain-draft", source, "--project", project, "--selection", path)
        assert reply["reason"] == reason and set(drafts.rglob("*")) == before, reply

    # Simulated CAD receipts. Legitimate solids cannot produce overlapping hits.
    project = root/"rect0"
    drafts = project/"work/geometry"
    before = set(drafts.rglob("*"))
    for case in ("material_and_region", "duplicate_region", "missing_export"):
        native = read(next(drafts.glob("*/domain-evidence.json")))["native"]
        del native["export"]
        if case == "material_and_region":
            native["sources"][0]["selection"].update(inside=True, clearance_m=1e-6)
        if case == "duplicate_region":
            native["regions"].append(native["regions"][0])
        print("SIMULATED", case, flush=True)
        payload = b"OMP_FEATURES="+json.dumps(native).encode()
        with patch("omp_platform.geometry.domain_io.Project.run", return_value=(payload, b"")):
            reply = blocked("domain-draft", project/"inputs/geometry/rect.step", "--project", project,
                            "--selection", "choice.json")
        if case != "missing_export":
            assert reply["reason"] in ("conflicting_interpretations", "inconsistent_domain_evidence")
        assert "unpack" not in reply["reason"] and set(drafts.rglob("*")) == before


def history_cases(root):
    project = root/"pipe0"
    repaired = read(root/"repaired.json")
    folder = project/repaired["directory"]
    diag = project/repaired["attempts"][0]["diagnostic"]
    mesh, failure = diag/"volume.rejected", diag/"failure.json"
    route, manifest = folder/"route.json", folder/"manifest.json"
    request = folder/"request.json"
    snapshot = {p: p.read_bytes() for p in (mesh, failure, route, manifest, request)}
    verify = ("domain-mesh-precheck", project, "--verify", repaired["directory"])
    donor = read(root/"stopped.json")["attempts"][0]["diagnostic"]
    solo = project/read(project/"result.json")["directory"]
    assert read(solo/"manifest.json")["rejected_attempts"] == []
    original = ("mesh", "report", "generated", "seconds", "sha256", "diagnostic")
    for case in (*original, "reverse", "count", "quality", "cause", "passing", "borrow", "budget",
                 "second_size", "estimate", "missing", "negative", "bool", "inf", "nan", "last_time",
                 "absolute", "traversal", "occ", "extra", "omit", "alias", "false_admission", "shortfall"):
        print("HISTORY", case, flush=True)
        m, data = read(manifest), read(route)
        first, last = data["attempts"]
        record, = m["rejected_attempts"]
        alias = diag/"alias"
        try:
            if case == "mesh":
                mesh.unlink()
            elif case == "report":
                failure.unlink()
            elif case in original:
                first[case] = dict(generated=1, seconds=-1, sha256="0"*64, diagnostic="missing")[case]
            elif case == "reverse":
                edited = Mesh(mesh)
                row = edited.faces["port0"][0]
                row[0], row[1] = row[1], row[0]
                mesh.write_text(edited.output())
                first["sha256"] = sha(mesh)
            elif case == "count":
                first["generated"] = 1
            elif case == "quality":
                first["quality"]["p01"] /= 2
            elif case == "cause":
                first["quality"]["failures"] = ["tetra_shape"]
            elif case == "passing":
                mesh.write_bytes((folder/"volume.msh").read_bytes())
                first.update(sha256=sha(mesh), generated=last["generated"], quality=last["quality"].copy())
                first["quality"]["failures"] = ["curved_volume"]
                record["readback_sha256"] = sha(folder/"readback.json")
            elif case in ("borrow", "absolute", "traversal"):
                first["diagnostic"] = record["diagnostic"] = dict(
                    borrow=donor, absolute=str(diag), traversal=first["diagnostic"]+"/../"+diag.name)[case]
            elif case == "budget":
                last["remaining"] += 1
            elif case in ("false_admission", "shortfall"):
                # Only an understated first count would admit this repair.
                req = read(request)
                cap = first["generated"] + last["estimated_cells"] - 1
                req["recipe"]["max_total_cells"] = data["max_total_cells"] = first["remaining"] = cap
                if case == "false_admission":
                    first["generated"] = 1
                last["remaining"] = cap - first["generated"]
                # Keep the published JSON byte format even on Windows.
                request.write_bytes(json.dumps(req, sort_keys=True, indent=2).encode())
                record["request_sha256"] = m["sha256"]["request.json"] = sha(request)
            elif case == "second_size":
                last["size_m"] = first["size_m"]
            elif case == "estimate":
                last["estimated_cells"] = 1
            elif case == "missing":
                del first["seconds"]
            elif case == "last_time":
                last["seconds"] = False
            elif case == "occ":
                first["occ"]["volume_m3"] = 0
            elif case == "extra":
                m["rejected_attempts"].append(record)
            elif case == "omit":
                del m["rejected_attempts"]
            elif case == "alias":
                alias.hardlink_to(mesh)
            else:
                first["seconds"] = dict(negative=-1, bool=True, inf=float("inf"), nan=float("nan"))[case]
            if case not in original:
                save(failure, first)
                record.update(mesh_sha256=sha(mesh), failure_sha256=sha(failure))
            save(route, data)
            m["sha256"]["route.json"] = sha(route)
            save(manifest, m)
            result = blocked(*verify)
            save(root/("history-"+case+".json"), result)
            if case == "reverse":
                assert "reversed_cell" in result["reason"], result
            if case == "shortfall":
                assert result["reason"] == "estimated_cell_budget", result
            if case in ("count", "quality", "cause", "passing", "occ", "false_admission"):
                assert result["reason"] in ("mesh_replay_mismatch", "invalid_repair_cause"), result
        finally:
            alias.unlink(missing_ok=True)
            for path, raw in snapshot.items():
                path.write_bytes(raw)
        if case in original:
            assert invoke(*verify) == repaired
    assert invoke(*verify) == repaired


def stop_cases(root):
    sealed = prepare(root, "sealed", 0, read(root/"sealed.json"))
    for project, recipe, reason, count in (
        (sealed, dict(mode="explicit", size_m=.003, min_size_m=.0022), "size_out_of_bounds", 1),
        (root/"pipe0", dict(mode="explicit", size_m=.0032), "repair_exhausted", 2),
    ):
        area = project/"work/mesh-precheck"
        before = set(area.glob("*/volume.msh"))
        result = build(project, recipe, False)
        save(root/(reason+".json"), result)
        assert result["reason"] == reason and len(result["attempts"]) == count, result
        assert before == set(area.glob("*/volume.msh")) and not list(area.glob(".pending-*"))
        for item in result["attempts"]:
            diag = project/item["diagnostic"]
            assert read(diag/"failure.json") == item and item["quality"]["failures"]
            assert sha(diag/"volume.rejected") == item["sha256"]
            assert measure(diag/"volume.rejected", item["quality"])["cells"] == item["generated"]


def publication_cases(root):
    project = root/"pipe0"
    area = project/"work/mesh-precheck"
    original_open = Path.open
    for case in ("delete", "replace"):
        before = set(area.iterdir())
        changed = []

        def race(path, mode="r", *args, **kwargs):
            if (mode == "xb" and path.name == "manifest.json" and path.parent.parent == area
                    and not path.parent.name.startswith(".")):
                mesh, = [d/"volume.rejected" for d in set(area.iterdir())-before if d.name.startswith(".rejected-")]
                saved = root/(case+".rejected")
                mesh.rename(saved)
                if case == "replace":
                    mesh.write_bytes(saved.read_bytes())
                changed.append(saved)
            return original_open(path, mode, *args, **kwargs)

        print("PUBLICATION", case, flush=True)
        with patch.object(Path, "open", race):
            result = build(project, dict(mode="explicit", size_m=.002), False)
        save(root/(case+".json"), result)
        assert len(changed) == 1 and sha(changed[0]) == result["attempts"][0]["sha256"]
        assert all(p.name.startswith(".rejected-") for p in set(area.iterdir())-before)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve(strict=True)
    os.environ["OMP_FLUENT_CONFIG"] = str(root/"config.toml")
    point_cases(root)
    history_cases(root)
    stop_cases(root)
    publication_cases(root)
    print("HISTORY AND POINT CASES PASSED")
