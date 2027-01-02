"""Opt-in integration exercise. All sign-offs apply only to newly created synthetic projects."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import math
import os
from pathlib import Path
import sys
import time

from omp_fluent_mcp.cli import main
from domain_reference import measure


def save(path, data):
    path.write_text(json.dumps(data, allow_nan=False), encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def invoke(*argv, expected=(0,)):
    if argv[0] in ("domain-draft", "domain-mesh-precheck"):
        from omp_platform.jobs.supervision import host_budget_advisory

        project = Path(argv[1] if argv[0] == "domain-mesh-precheck" else argv[argv.index("--project")+1])
        limits = read(project/"project.json")["resource_limits"]
        # Wait before starting a monitored command. Never retry a CLI failure.
        for _ in range(120):
            budget = host_budget_advisory(project, limits)
            if budget["effective_available_ram_gb"] >= budget["admission_floor_gb"] + .2:
                break
            time.sleep(1)
    stream = io.StringIO()
    with redirect_stdout(stream), redirect_stderr(stream):
        rc = main(list(map(str, argv)))
    data = json.loads(stream.getvalue())
    print(json.dumps(dict(argv=list(map(str, argv)), exit=rc, status=data.get("status"),
                          reason=data.get("reason"), result=data)), flush=True)
    assert rc in expected, data
    return data


def prepare(root, name, index, truth):
    slug = name+str(index)
    project = root / slug
    invoke("init-project", root, slug)
    source = project / invoke("register-input", project, "--file", root/(name+".step"),
                              "--category", "geometry")["rel_path"]
    record = invoke("geometry-features", source, "--domain-candidates", expected=(2,))
    save(project / "discovery.json", record)
    item, = [s for s in record["candidates"] if math.dist(truth["centroid"], s["centroid_m"]) < 1e-8]
    assert math.isclose(item["volume_m3"], truth["volume"], rel_tol=1e-6)
    assert math.isclose(item["area_m2"], truth["area"], rel_tol=1e-6)
    assert len(item["obstacles"]) == truth["obstacles"]
    openings = sorted(item["openings"], key=lambda f: f["centroid_m"])
    choice = dict(source_sha256=item["source_sha256"], kind=item["kind"], candidate_id=item["candidate_id"],
                  candidate_point_m=item["witness"]["point_m"], fluid="water", wall="skin",
                  obstacles={str(o["material"]): f"insert{i}" for i, o in enumerate(
                      sorted(item["obstacles"], key=lambda o: o["centroid_m"]))},
                  ports={f"port{i}": dict(type="pressure-outlet" if i else "velocity-inlet",
                                         selector=dict(centroid_m=f["centroid_m"], normal=f["outward_normal"]))
                         for i, f in enumerate(openings)})
    save(project / "choice.json", choice)
    result = invoke("domain-draft", source, "--project", project, "--selection", "choice.json")
    folder = project / result["directory"]
    check = folder / "dimension-check.json"
    signed = read(check)
    assert signed["human_signoff"] == {"approved": False}
    signed["human_signoff"] = dict(approved=True, reviewer="synthetic-fixture")
    save(check, signed)
    invoke("promote-geometry", project, folder/"domain.step", "--dim-check", check, "--operator", "fixture")
    return project


def build(project, recipe, success=True):
    save(project/"recipe.json", recipe)
    args = ["domain-mesh-precheck", project]
    result = invoke(*args, "--geometry", "inputs/geometry/domain.step", "--recipe", "recipe.json",
                    expected=(0,) if success else (2,))
    if success:
        verified = invoke(*args, "--verify", result["directory"])
        assert verified["external_mesh_import"]["topology"] == "tet"
        assert verified == result and result["mechanical_status"] == "PASS"
        assert not result["solver_ready"] and not result["mesh_qualified"]
        assert result["requires_native_mesh_check"] and result["physical_verdict"] == "UNKNOWN"
    return result


def matrix(root):
    import subprocess
    from omp_platform.security import build_minimal_env

    root.mkdir()
    exe = Path(os.environ["OMP_TEST_FREECADCMD"]).resolve(strict=True)
    cfg = root/"config.toml"
    cfg.write_text(f"freecad_exe = '{exe.as_posix()}'\n")
    os.environ["OMP_FLUENT_CONFIG"] = str(cfg)
    driver = Path(__file__).resolve().with_name("domain_solids.py")
    env = dict.fromkeys(("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "FREECAD_USER_HOME", "TMP", "TEMP"), root)
    with (root/"fixtures.log").open("wb") as stream:
        subprocess.run([str(exe), "-c", f"import runpy; runpy.run_path({str(driver)!r})"], cwd=root,
                       env=build_minimal_env(extra=env), stdout=stream, stderr=stream, check=True, timeout=90)
    cases = []
    for name, truths in read(root/"truth.json").items():
        for index, truth in enumerate(truths):
            project = prepare(root, name, index, truth)
            result = build(project, dict(mode="auto"))
            save(project/"result.json", result)
            folder = project/result["directory"]
            rb = read(folder/"readback.json")
            quality = read(folder/"quality.json")
            independent = measure(folder/"volume.msh", quality)
            assert independent["cells"] == rb["cell_count"]
            save(project/"reference.json", independent)
            assert abs(quality["volume_m3"]/truth["volume"]-1) <= .01
            assert quality["minimum"] >= .03 and quality["p05"] >= .25
            choice = read(project/"choice.json")
            zones = {"skin", *choice["ports"], *choice["obstacles"].values()}
            assert set(rb["boundaries"]) == zones
            for role, port in choice["ports"].items():
                measured = rb["boundaries"][role]
                assert math.dist(measured["centroid_m"], port["selector"]["centroid_m"]) < .005*math.sqrt(measured["area_m2"])
                assert math.dist(measured["outward_normal"], port["selector"]["normal"]) < 1e-6
            cases.append(dict(name=project.name, truth=truth, cells=rb["cell_count"], ports=len(choice["ports"]),
                              sha256=result["external_mesh_import"]["sha256"], **quality))
            save(root/"measurements.json", cases)
    assert len(cases) == 18
    def first_face(case):
        return read(root/case/"discovery.json")["source_bodies"][0]["faces"][0]["centroid_m"]
    assert first_face("rect0") != first_face("reordered0")
    pipe = root/"pipe0"
    recipe = dict(mode="explicit", size_m=.002)
    repaired = build(pipe, recipe)
    save(root/"repaired.json", repaired)
    first, second = repaired["attempts"]
    save(root/"rejected-reference.json", measure(pipe/first["diagnostic"]/"volume.rejected", first["quality"]))
    save(root/"repair-reference.json", measure(pipe/repaired["directory"]/"volume.msh", second["quality"]))
    assert first["quality"]["failures"] == ["curved_volume"] and second["quality"]["failures"] == []
    stopped = build(pipe, dict(recipe, max_total_cells=13000), False)
    save(root/"stopped.json", stopped)
    assert stopped["reason"] == "estimated_cell_budget"
    assert len(stopped["attempts"]) == 1 and stopped["attempts"][0]["sha256"] == first["sha256"]
    print("18 CASES + REPAIR + LIMITED STOP", flush=True)


if __name__ == "__main__":
    matrix(Path(sys.argv[1]).resolve())
    from domain_damage import chain_cases, mesh_cases
    root = Path(sys.argv[1]).resolve()
    chain_cases(root, invoke)
    mesh_cases(root, invoke)
    print("NEGATIVE CASES PASSED", flush=True)
