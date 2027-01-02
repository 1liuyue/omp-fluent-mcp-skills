"""Fresh synthetic CAD fixtures. Run only in the opt-in integration matrix."""
import os
from pathlib import Path
import subprocess


def fixtures(root):
    from omp_platform.security import build_minimal_env
    root.mkdir()
    exe = Path(os.environ["OMP_TEST_FREECADCMD"]).resolve(strict=True)
    cfg = root/"config.toml"
    cfg.write_text(f"freecad_exe = '{exe.as_posix()}'\n")
    os.environ["OMP_FLUENT_CONFIG"] = str(cfg)
    env = dict.fromkeys(("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "FREECAD_USER_HOME", "TMP", "TEMP"), root)
    with (root/"fixtures.log").open("wb") as stream:
        subprocess.run([str(exe), "-c", f"import runpy; runpy.run_path({str(Path(__file__).resolve())!r}, run_name='cad')"],
                       cwd=root, env=build_minimal_env(extra=env), stdout=stream, stderr=stream,
                       check=True, timeout=90)


if __name__ == "cad":
    import FreeCAD as App
    import Part
    import json

    v = App.Vector
    box = Part.makeBox
    stock = box(60, 60, 40)
    duct = box(60, 16, 16, v(0, 22, 12))
    insert = box(5, 5, 5, v(10, 26, 16))
    branch = duct.fuse(box(16, 30, 16, v(22, 30, 12))).removeSplitter()
    pipe = Part.makeCylinder(6, 60, v(0, 30, 20), v(1, 0, 0))
    edge = [v(20, 37, 12), v(20, 39, 12), v(56, 37, 12), v(20, 37, 12)]
    notch = Part.Face(Part.makePolygon(edge)).extrude(v(0, 0, 16))
    sharp = duct.fuse(notch).removeSplitter()
    truth = {}
    for name, channel, obstacles in (("straight", duct, []), ("round", pipe, []), ("branch", branch, [insert]),
                                      ("sharp", sharp, [])):
        shell = stock.cut(channel)
        body = Part.makeCompound([shell, *obstacles]) if obstacles else shell
        body.exportStep(name + ".step")
        fluid, = (channel.cut(obstacles) if obstacles else channel).Solids
        truth[name] = dict(volume=fluid.Volume*1e-9, centroid=[a*.001 for a in fluid.CenterOfMass],
                           area=fluid.Area*1e-6, obstacles=len(obstacles))
    Path("truth.json").write_text(json.dumps(truth))


def specimens(root):
    from domain_matrix import prepare, read, save, build
    os.environ["OMP_FLUENT_ALLOWED_ROOTS"] = str(root)
    fixtures(root)
    for name, truth in read(root/"truth.json").items():
        project = prepare(root, name, 0, truth)
        result = build(project, dict(mode="explicit", size_m=.0025) if name == "sharp" else dict(mode="auto"))
        save(project/"result.json", result)
        yield project, result


def configure(project, result):
    from domain_matrix import save, invoke
    from tests.test_v5_ir_v4 import graph
    mesh = result["external_mesh_import"]
    raw = graph()
    fluid, = [name for name, z in mesh["zones"].items() if z["type"] == "fluid"]
    boundaries = {}
    for name, item in mesh["zones"].items():
        kind = item["type"]
        if kind not in ("fluid", "interior"):
            bc = dict(kind=kind, zone=name, region="flow")
            if kind == "velocity-inlet":
                bc.update(direction="normal-scalar", values=dict(velocity=1.))
            if kind == "pressure-outlet":
                bc.update(values=dict(pressure=0.))
            boundaries[name] = bc
    raw.update(project_slug=project.name, resources=dict(cores=1, memory_gb=8., wall_time_s=600, min_free_disk_gb=1.),
               topology=dict(regions=dict(flow=dict(kind="fluid", zone=fluid, material="gas"))),
               boundaries=boundaries, observations={},
               mesh_intent=dict(backend="external-import", domain_extraction="direct_fluid",
                                recipe=dict(method="external-mesh-import", profile="internal-steady-rans",
                                            max_cells=200000, producer_tool="gmsh-occ-tet", topology="tet")),
               source=dict(kind="mesh", dimension=3, rel_path="inputs/geometry/volume.msh", coord_unit="m",
                           sha256=mesh["sha256"], cell_count=mesh["cell_count"]))
    save(project/"project.json", raw)
    prompt = project/"scope.txt"
    prompt.write_text("Import and qualify the mesh only. No initialization or iterations.")
    invoke("register-input", project, "--file", prompt, "--category", "prompts")


def submit(project, result, run_id="native", expected=(0,)):
    from domain_matrix import invoke
    run = invoke("domain-mesh-handoff", project, "--verify", result["directory"], "--run-id", run_id)["run_dir"]
    preview = invoke("mesh-build", run)
    tx = invoke("mesh-build", run, "--task-scope", "mesh", "--key", "import",
                "--preview-sha256", preview["preview_sha256"], expected=expected)
    return Path(run), tx

def live(root):
    import json
    from domain_matrix import invoke, save, read
    from omp_platform.store import RunStore
    from omp_platform.store._lineage import resolve_task
    from omp_platform.store._external import exit_observation
    from pyfluent_mcp_compat.server import OmpMcpServer

    summary = {}
    launches = []
    for project, result in specimens(root):
        configure(project, result)
        negative = project.name == "sharp0"
        run, tx = submit(project, result, expected=(2,) if negative else (0,))
        store = RunStore(run)
        if negative:
            assert tx["status"] == "rolled_back" and tx["error"]["detail"].startswith("quality_gate_failed:")
            blocked = invoke("domain-mesh-qualify", run, "--verify-only", expected=(2,))
            assert blocked["mesh_qualified"] is False
            summary["quality_control"] = dict(tx_id=tx["tx_id"], error=tx["error"], result=blocked)
        else:
            assert tx["status"] == "committed"
            before = invoke("domain-mesh-qualify", run, "--verify-only", expected=(2,))
            assert before["mesh_qualified"] is False and before["reason"] == "cold_evidence_missing"
            verdict = invoke("domain-mesh-qualify", run)
            assert verdict == invoke("domain-mesh-qualify", run, "--verify-only")
            assert verdict["mesh_audit"] == "EVIDENCE-COMPLETE" and verdict["mesh_qualified"] is True
            assert verdict["solver_ready"] is False and verdict["physical_verdict"] == "UNKNOWN"
            record = tx["readback"]
            cold = run/store.get_kv("domain_cold")["directory"]
            second = read(cold/"cold.json")
            assert second["initialized"] is False and second["iterations"] == 0
            summary[project.name] = dict(result=verdict, metrics=record["quality"]["metrics"],
                                         first=record["exit"], cold=second["exit"],
                                         display=record["native_check"], volume=record["native_volume"])
            if project.name == "straight0":
                evidence = cold/"ranges.json"
                original = evidence.read_bytes()
                try:
                    evidence.write_bytes(original+b" ")
                    bad = invoke("domain-mesh-qualify", run, "--verify-only", expected=(2,))
                    assert bad["mesh_qualified"] is False and bad["reason"] == "cold_evidence_changed:ranges.json"
                    audit = OmpMcpServer(allowed_roots=[project]).call_tool("mesh_audit", dict(run_dir=str(run)))
                    assert audit["qualification"]["mesh_qualified"] is False
                    summary["cold_control"] = bad
                finally:
                    evidence.write_bytes(original)
                assert invoke("domain-mesh-qualify", run, "--verify-only") == verdict
        ledger, binding = resolve_task(store)
        attempts = list(ledger._external_attempts(binding).values())
        assert len(attempts) == (1 if negative else 2)
        for row in attempts:
            fact = row["external"]
            assert fact["state"] == "exited" and fact["proof"] == "observed_tree_gone"
            assert exit_observation(fact) == ("exited", "observed_tree_gone")
            launches.append(fact["launch_id"])
        save(project/"attempts.json", attempts)
        save(root/"summary.json", summary)
        print(json.dumps(dict(completed=project.name, sessions=len(launches))), flush=True)
    assert len(set(launches)) == 7 and len(summary) == 5
