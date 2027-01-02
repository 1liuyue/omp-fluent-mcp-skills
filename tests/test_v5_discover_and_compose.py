"""Phase A2 offline intake, draft persistence and MCP contracts."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import anyio
import h5py
from jsonschema import Draft202012Validator
from mcp.client import Client

from omp_platform.discover import discover_case_input
from omp_platform.ir import compile_case_graph
from omp_platform.project.manager import (
    ProjectError, check_project, init_project_run, register_input_file, verify_live_project,
)
from omp_platform.spec_identity import normalized_identity, physical_intent
from omp_platform.store import RunStore
from omp_platform.tx import freeze_spec_snapshot
from omp_platform.tx.binding import BindingError
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.fluent242.adapter import frozen_graph, verify_graph_inputs
from pyfluent_mcp_compat.server import OmpMcpServer
from scripts import check_docs_drift
from scripts.check_tool_surface import isolated_stdio
from tests.test_cad_domains import iges
from tests.workstation import isolated_workstation


ZONES = {"gas": "fluid", "shell": "solid", "feed": "velocity-inlet", "exit": "pressure-outlet",
         "skin": "wall", "joint": "interface", "sector": "periodic", "sector-shadow": "periodic-shadow",
         "mid": "interior"}


def mesh_file(path):
    with h5py.File(path, "w") as f:
        f.attrs["coord_unit"] = "m"
        mesh = f.create_group("meshes/1")
        mesh.attrs.update(dimension=3, cellCount=9)
        mesh["nodes/coords/1"] = [[-2., 0., 1.], [7., 2., 4.], [1., -1., 3.]]
        cells = mesh.create_group("cells/zoneTopology")
        cells["name"], cells["id"], cells["zoneType"] = [b"gas;shell"], [11, 13], [1, 17]
        cells["minId"], cells["maxId"] = [1, 7], [6, 9]
        faces = mesh.create_group("faces/zoneTopology")
        faces["name"] = [b"feed;exit;skin;joint;sector;sector-shadow;mid"]
        faces["zoneType"] = [10, 5, 3, 24, 12, 8, 2]
        faces["c0"], faces["c1"] = [11, 11, 13, 11, 11, 11, 11], [0, 0, 0, 13, 0, 0, 11]


def three_regions(path):
    mesh_file(path)
    with h5py.File(path, "a") as f:
        cells = f["meshes/1/cells/zoneTopology"]
        for key in list(cells):
            del cells[key]
        cells["name"], cells["id"], cells["zoneType"] = [b"gas;shell;return"], [11, 13, 91], [1, 17, 1]
        cells["minId"], cells["maxId"] = [1, 5, 7], [4, 6, 9]


def completion():
    return dict(
        project_slug="offline", title="Conjugate flow", source=dict(coord_unit="mm"),
        materials=dict(
            air=dict(kind="fluid", properties=dict(density=dict(kind="constant", value=1.2))),
            metal=dict(kind="solid", properties=dict(conductivity=dict(kind="constant", value=20.)))),
        topology=dict(
            regions=dict(gas=dict(material="air"), shell=dict(material="metal")),
            interfaces=dict(contact=dict(kind="thermal-contact", regions=["gas", "shell"],
                                         zones=["joint"], conformal=True)),
            periodic_pairs=dict(repeat=dict(kind="translational", zone="sector", translation_m=[1., 0., 0.]))),
        physics=dict(flow=dict(solver="pressure-based", time_mode="steady", compressible=False,
                               operating_pressure_pa=101325.), thermal=dict(enabled=True)),
        boundaries=dict(feed=dict(values=dict(velocity=3.)), exit=dict(values=dict(pressure=12.))),
        acceptance={}, characteristic_length=dict(value=7., unit="mm"),
        resources=dict(cores=1, memory_gb=2., wall_time_s=100.), confirmed=True, origin="test",
    )


class OfflineIntake(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_workstation(self.root))
        self.server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
        self.run_dir = self.root / "run"
        self.run_args = dict(run_dir=str(self.run_dir))

    def call(self, name, **args):
        return self.server.call_tool(name, args)

    def test_cff_wire_and_case_data(self):
        path = self.root / "channel.msh.h5"
        mesh_file(path)

        async def inspect():
            async with Client(isolated_stdio(self.root)) as client:
                result = await client.call_tool("case_discover", {"input_path": str(path)})
                self.assertFalse(result.is_error, result.content)
                return result.structured_content

        m = anyio.run(inspect)
        self.assertEqual(m["source_kind"], "mesh")
        self.assertEqual(m["sha256"], sha256(path.read_bytes()).hexdigest())
        self.assertEqual(m["zones"], ZONES)
        self.assertEqual(m["regions"], {"gas": "fluid", "shell": "solid"})
        self.assertEqual(m["interfaces"], ["joint"])
        self.assertEqual(m["connectivity"]["joint"], ["gas", "shell"])
        self.assertEqual(m["periodic_pairs"], {"sector": "sector-shadow"})
        self.assertNotIn("mid", m["boundaries"])
        self.assertEqual((m["dimension"], m["coord_unit"], m["cell_count"]), (3, "unknown", 9))
        self.assertEqual(m["bbox_raw"], dict(min=[-2, -1, 1], max=[7, 2, 4], extent=[9, 3, 3]))
        case = self.root / "flow.cas.h5"
        mesh_file(case)
        m = self.call("case_discover", input_path=str(case), declared_unit="mm")
        self.assertEqual((m["coord_unit"], m["source_kind"], m["zones"]), ("mm", "case", ZONES))
        data = self.root / "flow.dat.h5"
        with h5py.File(data, "w") as f:
            f["results/1/phase-1/cells/temperature/1"] = [300.] * 9
        pair = self.call("case_discover", input_path=str(case), data_path=str(data))
        self.assertEqual(pair["source_kind"], "case_data")
        self.assertEqual(pair["data_sha256"], sha256(data.read_bytes()).hexdigest())
        outside = self.call("case_discover", input_path=str(case), data_path=str(self.root.parent / data.name))
        self.assertEqual(outside["error_code"], "path_security_error")

    def test_ascii_unknowns_and_external_storage(self):
        path = self.root / "section.msh"
        path.write_text('(2 2)\n(12 (0 1 f 0))\n(39 (1 fluid core)())\n(45 (a wall "outer skin" 1)())\n')
        m = discover_case_input(path)
        self.assertEqual(m.zones, {"core": "fluid", "outer skin": "wall"})
        self.assertEqual((m.dimension, m.cell_count), (2, 15))
        self.assertIsNone(m.bbox_raw)
        self.assertFalse(m.connectivity)
        h5 = self.root / "foreign.msh.h5"
        with h5py.File(h5, "w") as f:
            f["meshes"] = h5py.ExternalLink("elsewhere.h5", "/meshes")
        self.assertEqual(self.call("case_discover", input_path=str(h5))["status"], "error")

    def test_cad_metadata_and_hazards(self):
        step = self.root / "part.stp"
        text = ("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=SI_UNIT(.MILLI.,.METRE.);\n"
                "#2=CLOSED_SHELL('body',());\n#3=MANIFOLD_SOLID_BREP('body',#2);\nENDSEC;\nEND-ISO-10303-21;\n")
        step.write_text(text, encoding="ascii")
        result = self.call("case_discover", input_path=str(step))
        self.assertEqual(result["coord_unit"], "mm")
        self.assertEqual(result["entities"]["MANIFOLD_SOLID_BREP"], 1)
        self.assertIn("regions", result["missing_facts"])
        self.assertFalse(result["hazards"])
        step.write_text(text.replace("body", "壳"), encoding="utf-8")
        self.assertIn("PF-MESH-NONASCII-STEP", self.call("case_discover", input_path=str(step))["hazards"])
        path = self.root / "part.igs"
        path.write_text(iges(), encoding="ascii")
        m = self.call("case_discover", input_path=str(path))
        self.assertEqual((m["coord_unit"], m["entities"]["directory_entries"]), ("mm", 1))
        self.assertFalse(m["hazards"])
        native = self.root / "opaque.fmd"
        native.write_bytes(b"native")
        m = self.call("case_discover", input_path=str(native))
        self.assertIn("cad_native_kernel_required", m["missing_facts"])
        self.assertIsNone(m["bbox_raw"])
        self.assertFalse(m["zones"])

    def initialize(self):
        self.assertEqual(self.call("create_run", **self.run_args, decision="offline")["status"], "ok")
        for layer in ("mesh", "frame"):
            self.assertEqual(self.call("set_workflow_phase", **self.run_args, layer=layer)["active_layer"], layer)
            if layer == "mesh":
                self.assertEqual(self.compose()["error_code"], "layer_blocked")
                self.assertFalse((self.run_dir / "setup/spec-draft.json").exists())

    def compose(self, **kwargs):
        return self.call("spec_compose", **self.run_args, **kwargs)

    def test_boundary_ownership(self):
        self.initialize()
        path = self.root / "inputs/mesh/domain.msh.h5"
        path.parent.mkdir(parents=True)
        mesh_file(path)
        digest = sha256(path.read_bytes()).hexdigest()
        source = dict(input_path=str(path), declared_unit="m")
        self.assertEqual(self.call("case_discover", **source)["connectivity"]["skin"], ["shell"])
        for alias in (False, True):
            for valid in (True, False):
                patch = completion()
                patch["source"]["coord_unit"] = "m"
                top = patch["topology"]
                solid, wall = ("body", "hot_side") if alias else ("shell", "skin")
                if alias:
                    top["regions"][solid] = dict(kind="solid", zone="shell", **top["regions"].pop("shell"))
                    top["interfaces"]["contact"]["regions"] = ["gas", solid]
                patch["boundaries"][wall] = dict(kind="wall", zone="skin", region=solid if valid else "gas")
                for resume in (False, True):
                    with self.subTest(alias=alias, valid=valid, resume=resume):
                        if resume:
                            self.compose(**source)
                        result = self.compose(patch=patch, compile=True, **({} if resume else source))
                        self.assertEqual(result["ready_to_compile"], valid, result.get("compiled"))
                        self.assertEqual("compiled" in result, valid)
                        if not valid:
                            self.assertIn("skin", str(result["precheck_errors"]))
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)

    def check_ownership_paths(self, path, patch, run_id, *, error=None, owner=None, default_zone="skin"):
        manifest = discover_case_input(path, declared_unit="m")
        source = dict(input_path=str(path), declared_unit="m")
        for resume in (False, True):
            with self.subTest(resume=resume):
                if resume:
                    self.compose(**source)
                result = self.compose(patch=patch, compile=True, **({} if resume else source))
                self.assertEqual(result["ready_to_compile"], error is None, result)
                self.assertEqual("compiled" in result, error is None)
                if error:
                    self.assertIn(error, str(result["precheck_errors"]))
        raw = dict(result["draft"])
        self.assertEqual(raw.pop("discovered_zones"), manifest.zones)
        self.assertEqual(raw.pop("connectivity"), manifest.connectivity)
        project = self.root / "project.json"
        project.write_text(json.dumps(raw), encoding="utf-8")
        run = self.root / "runs" / run_id
        facts = dict(discovered_zones=manifest.zones, connectivity=manifest.connectivity)
        if error:
            with self.assertRaisesRegex(ValueError, error):
                compile_case_graph(raw, **facts)
            with self.assertRaisesRegex(ProjectError, error):
                check_project(self.root)
            with self.assertRaisesRegex(ProjectError, error):
                init_project_run(self.root, run_id=run_id, decision="offline")
            self.assertFalse((run / "input/spec-snapshot.json").exists())
        else:
            graph = compile_case_graph(raw, **facts)
            checked = check_project(self.root)
            init_project_run(self.root, run_id=run_id, decision="offline")
            store = RunStore(run)
            integrity = store.verify_spec_snapshot_integrity()
            verify_live_project(store, integrity)
            replayed = frozen_graph(store)
            self.assertEqual(verify_graph_inputs(store, replayed["spec"])[manifest.rel_path], path)
            self.assertEqual(replayed["spec"], graph["spec"])
            self.assertEqual(replayed["spec"], integrity["spec"])
            for key in ("physical_sha256", "binding_sha256"):
                self.assertEqual(checked[key], result["compiled"][key])
                self.assertEqual(replayed[key], graph[key])
            role = f"@default:{default_zone}" if "boundary_defaults" in raw else "hot_side"
            self.assertEqual(replayed["spec"]["expanded_boundaries"][role]["region"], owner)
            self.assertNotIn("region", raw["boundaries"]["feed"])
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), manifest.sha256)
        if not error:
            return replayed["spec"]

    def shared_wall_mesh(self):
        mesh = self.root / "source.msh.h5"
        three_regions(mesh)
        with h5py.File(mesh, "a") as f:
            faces = f["meshes/1/faces/zoneTopology"]
            for key, extra in (("name", b";inner;sensor"), ("zoneType", [3, 3]), ("c0", [91, 11]), ("c1", [0, 0])):
                values = faces[key][:].tolist()
                del faces[key]
                faces[key] = [values[0] + extra] if key == "name" else values + extra
        return self.root / register_input_file(self.root, mesh)["rel_path"]

    def draft_run(self, name):
        self.run_dir = self.root / "runs" / name
        self.run_args = dict(run_dir=str(self.run_dir))
        RunStore(self.run_dir).init_run(run_id=name, decision="offline")
        self.enter_frame()

    def enter_frame(self):
        for layer in ("mesh", "frame"):
            self.assertEqual(self.call("set_workflow_phase", **self.run_args, layer=layer)["status"], "ok")

    def wall_spec(self, path):
        spec = completion()
        spec.update(schema_version=4, source=dict(kind="mesh", coord_unit="m", dimension=3,
                    rel_path=path.relative_to(self.root).as_posix(), sha256=sha256(path.read_bytes()).hexdigest()))
        regions = spec["topology"]["regions"]
        regions["gas"].update(kind="fluid", zone="gas")
        regions["shell"].update(kind="solid", zone="shell")
        regions["second"] = dict(zone="return", kind="fluid", material="air")
        boundaries = spec["boundaries"]
        boundaries["feed"].update(kind="velocity-inlet", zone="feed")
        boundaries["exit"].update(kind="pressure-outlet", zone="exit")
        boundaries["skin"] = dict(kind="wall", zone="skin", region="shell")
        boundaries["inner"] = dict(kind="wall", zone="inner")
        boundaries["sensor"] = dict(kind="wall", zone="sensor", region="gas")
        return spec

    def test_explicit_bare_wall_survives_resume(self):
        path = self.shared_wall_mesh()
        for shared in (False, True):
            self.draft_run(f"bare-{shared}")
            spec = self.wall_spec(path)
            del spec["boundaries"]["sensor"]
            spec["boundary_defaults"] = dict(wall=dict(kind="wall"))
            if not shared:
                spec["boundary_defaults"]["wall"]["region"] = "gas"
            initial = self.compose(input_path=str(path), patch=spec, compile=True)
            self.assertTrue(initial["ready_to_compile"], initial)
            facts = discover_case_input(path)
            expected = compile_case_graph(spec, discovered_zones=facts.zones, connectivity=facts.connectivity)
            self.assertEqual(expected["spec"]["expanded_boundaries"]["inner"]["region"], "second")
            for mode in ("initial", "resume", "explicit-base"):
                with self.subTest(shared=shared, mode=mode):
                    opts = dict(base_spec=initial["draft"]) if mode == "explicit-base" else {}
                    result = initial if mode == "initial" else self.compose(patch={}, compile=True, **opts)
                    self.assertTrue(result["ready_to_compile"], result.get("precheck_errors"))
                    self.assertEqual(result["compiled"]["binding_sha256"], expected["binding_sha256"])
                    self.assertEqual(result["draft"]["boundaries"], spec["boundaries"])
                    self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())
                    self.assertEqual(sha256(path.read_bytes()).hexdigest(), facts.sha256)

    def test_registered_draft_round_trip_over_stdio(self):
        path = self.shared_wall_mesh()

        async def replay():
            async with Client(isolated_stdio(self.root)) as client:
                for mode in ("alias", "default"):
                    spec = self.wall_spec(path)
                    boundaries = spec["boundaries"]
                    if mode == "alias":
                        boundaries["body"] = boundaries.pop("skin")
                        boundaries["readout"] = boundaries.pop("sensor")
                    else:
                        del boundaries["sensor"]
                        spec["boundary_defaults"] = dict(wall=dict(kind="wall", region="gas"))
                    for form in ("resume", "copy", "json"):
                        self.draft_run(f"{mode}-{form}")
                        draft = self.compose(input_path=str(path), declared_unit="m")["draft"]
                        args = dict(self.run_args, patch=spec, compile=True)
                        if form == "copy":
                            args["base_spec"] = deepcopy(draft)
                        elif form == "json":
                            args["base_spec"] = json.loads(json.dumps(dict(reversed(list(draft.items())))))
                        for layer in ("mesh", "frame"):
                            phase = await client.call_tool("set_workflow_phase", dict(self.run_args, layer=layer))
                            self.assertFalse(phase.is_error, phase.content)
                        response = await client.call_tool("spec_compose", args)
                        self.assertFalse(response.is_error, response.content)
                        result = response.structured_content
                        with self.subTest(mode=mode, form=form):
                            self.assertTrue(result["ready_to_compile"], result["precheck_errors"])
                            self.assertEqual(result["draft"]["boundaries"], boundaries)
                            if form == "resume":
                                reference = result["compiled"]
                            for key in ("spec_sha256", "physical_sha256", "binding_sha256"):
                                self.assertEqual(result["compiled"][key], reference[key])
                            self.assertEqual(sha256(path.read_bytes()).hexdigest(), spec["source"]["sha256"])

        anyio.run(replay)

    def test_modified_or_unproven_base_cannot_replace_a_wall(self):
        path = self.shared_wall_mesh()
        spec = self.wall_spec(path)
        spec["boundaries"]["body"] = spec["boundaries"].pop("skin")
        for change in ("removed", "forged", "type", "order", "other-run", "stale-record"):
            with self.subTest(change=change):
                self.draft_run(change)
                seed = dict(confirmed=True, topology=dict(periodic_pairs=spec["topology"]["periodic_pairs"]))
                draft = self.compose(input_path=str(path), patch=seed)["draft"]
                if change == "removed":
                    del draft["connectivity"]
                elif change == "forged":
                    draft["connectivity"]["skin"] = ["gas"]
                elif change == "type":
                    draft["confirmed"] = 1
                elif change == "order":
                    draft["topology"]["periodic_pairs"]["repeat"]["translation_m"].reverse()
                elif change == "other-run":
                    self.draft_run("unrelated")
                else:
                    # Registered content is valid, but the old placeholder receipt
                    # does not cover this new serialization.
                    file = self.run_dir / "setup/spec-draft.json"
                    file.write_text(json.dumps(draft, indent=4), encoding="utf-8")
                    RunStore(self.run_dir).register_artifact(path=file, role="spec_draft", producer="spec_compose")
                result = self.compose(base_spec=draft, patch=spec, compile=True)
                self.assertFalse(result["ready_to_compile"], result)
                self.assertNotIn("compiled", result)
                self.assertIn("duplicate zone binding: skin", str(result["precheck_errors"]))
                self.assertEqual(result["draft"]["connectivity"]["skin"], ["shell"])

    def test_bare_outflow_role_can_only_replace_a_discovery_placeholder(self):
        mesh = self.root / "outflow.msh.h5"
        mesh.write_bytes(self.shared_wall_mesh().read_bytes())
        with h5py.File(mesh, "a") as f:
            f["meshes/1/faces/zoneTopology/zoneType"][1] = 36
        path = self.root / register_input_file(self.root, mesh)["rel_path"]
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                self.draft_run(f"outflow-{explicit}")
                spec = self.wall_spec(path)
                outflow = dict(zone="exit", kind="outflow")
                if explicit:
                    spec["boundaries"]["exit"] = outflow
                else:
                    del spec["boundaries"]["exit"]
                initial = self.compose(input_path=str(path), patch=spec, compile=True)
                self.assertTrue(initial["ready_to_compile"], initial)
                result = self.compose(patch=dict(boundaries=dict(drain=outflow)), compile=True)
                self.assertEqual("compiled" in result, not explicit)
                self.assertEqual("exit" in result["draft"]["boundaries"], explicit)

    def test_alias_cannot_remove_an_explicit_unfinished_inlet(self):
        path = self.shared_wall_mesh()
        for timing in ("same-patch", "later", "copy"):
            with self.subTest(timing=timing):
                self.draft_run(timing)
                spec = self.wall_spec(path)
                supply = spec["boundaries"]["feed"].copy()
                del spec["boundaries"]["feed"]["values"]
                if timing == "same-patch":
                    spec["boundaries"]["supply"] = supply
                result = self.compose(input_path=str(path), patch=spec, compile=True)
                if timing != "same-patch":
                    opts = dict(base_spec=deepcopy(result["draft"])) if timing == "copy" else {}
                    result = self.compose(patch=dict(boundaries=dict(supply=supply)), compile=True, **opts)
                self.assertNotIn("compiled", result)
                self.assertIn("feed", result["draft"]["boundaries"])

    def test_inlet_alias_requires_its_own_discovery_record(self):
        path = self.shared_wall_mesh()
        before = sha256(path.read_bytes()).hexdigest()
        bare = dict(kind="velocity-inlet", zone="feed")
        for mode in ("unrelated-auto", "unrelated-explicit", "real-auto", "same-claim"):
            with self.subTest(mode=mode):
                self.draft_run(mode)
                spec = self.wall_spec(path)
                supply = deepcopy(spec["boundaries"]["feed"])
                if mode != "unrelated-explicit":
                    del spec["boundaries"]["sensor"]
                if mode in ("real-auto", "same-claim"):
                    del spec["boundaries"]["feed"]
                initial = self.compose(input_path=str(path), declared_unit="m", patch=spec, compile=True)
                base = deepcopy(initial["draft"])
                if mode.startswith("unrelated"):
                    self.assertTrue(initial["ready_to_compile"], initial["precheck_errors"])
                    del base["boundaries"]["feed"]["values"]
                roles = dict(supply=supply)
                if mode == "same-claim":
                    roles["feed"] = bare
                result = self.compose(base_spec=base, patch=dict(boundaries=roles), compile=True)
                boundaries = result["draft"]["boundaries"]
                self.assertEqual(boundaries["supply"], supply)
                if mode == "real-auto":
                    self.assertNotIn("feed", boundaries)
                    self.assertTrue(result["ready_to_compile"], result["precheck_errors"])
                    self.assertIn("compiled", result)
                else:
                    self.assertEqual(boundaries.get("feed"), bare)
                    self.assertFalse(result["ready_to_compile"])
                    self.assertNotIn("compiled", result)
                    self.assertIn("duplicate zone binding: feed", result["precheck_errors"])
                self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), before)

    def test_discovery_skeleton_alias_is_bound_to_one_generation(self):
        path = self.shared_wall_mesh()
        before = sha256(path.read_bytes()).hexdigest()
        for mode in ("replay", "expired", "cross-run", "claim", "same-bytes", "both",
                     "modified", "stale", "unrelated-default", "invalid-alias", "wrong-source", "impure"):
            with self.subTest(mode=mode):
                self.draft_run(mode)
                first_patch = dict(confirmed=True) if mode == "impure" else {}
                seed = self.compose(input_path=str(path), declared_unit="m", patch=first_patch)["draft"]
                base = json.loads(json.dumps(dict(reversed(list(seed.items())))))
                spec = self.wall_spec(path)
                bare = seed["boundaries"]["feed"]
                update = deepcopy(spec)
                if mode == "claim":
                    update["boundaries"]["feed"] = bare
                elif mode == "same-bytes":
                    update = dict(boundaries=dict(feed=bare))
                configured = self.compose(patch=update, compile=True)
                if mode == "same-bytes":
                    self.assertEqual(configured["draft"], seed)
                elif mode != "claim":
                    self.assertIn("compiled", configured, configured["precheck_errors"])
                if mode == "expired":
                    self.assertIn("compiled", self.compose(patch={}, compile=True))
                elif mode == "cross-run":
                    self.draft_run("different-run")
                    self.compose(input_path=str(path), patch=spec)
                elif mode == "modified":
                    base["title"] = "Edited skeleton"
                elif mode == "stale":
                    file = self.run_dir / "setup/spec-draft.json"
                    file.write_text(json.dumps(configured["draft"], indent=5), encoding="utf-8")
                    RunStore(self.run_dir).register_artifact(path=file, role="spec_draft", producer="spec_compose")
                roles = spec["boundaries"]
                roles["supply"] = roles.pop("feed")
                if mode == "both":
                    roles["feed"] = bare
                elif mode == "unrelated-default":
                    del roles["sensor"]
                    spec["boundary_defaults"] = dict(wall=dict(kind="wall"))
                elif mode == "invalid-alias":
                    del roles["supply"]["values"]
                elif mode == "wrong-source":
                    spec["source"]["sha256"] = "a" * 64
                self.server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
                self.enter_frame()
                result = self.compose(base_spec=base, patch=spec, compile=True)
                if mode in ("replay", "unrelated-default"):
                    self.assertTrue(result["ready_to_compile"], result["precheck_errors"])
                    self.assertIn("compiled", result)
                    self.assertNotIn("feed", result["draft"]["boundaries"])
                    if mode == "unrelated-default":
                        self.assertIn("sensor", result["draft"]["boundaries"])
                    # Publishing the replay must not renew the old skeleton.
                    result = self.compose(base_spec=base, patch=spec, compile=True)
                self.assertEqual(result["draft"]["boundaries"].get("feed"), bare)
                self.assertFalse(result["ready_to_compile"])
                self.assertNotIn("compiled", result)
                self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), before)

    def test_replay_rechecks_case_and_paired_data_before_publication(self):
        case = self.root / "flow.cas.h5"
        data = self.root / "flow.dat.h5"
        case.write_bytes(self.shared_wall_mesh().read_bytes())
        with h5py.File(data, "w") as f:
            f["results/1/phase-1/cells/temperature/1"] = [300.] * 9
        for kind, changed in (("case_data", data), ("case", case)):
            with self.subTest(kind=kind):
                self.draft_run(kind)
                spec = self.wall_spec(case)
                spec["source"]["kind"] = kind
                if kind == "case_data":
                    pair = self.call("case_discover", input_path=str(case), data_path=str(data))
                    spec["source"].update(data_rel_path=pair["data_rel_path"], data_sha256=pair["data_sha256"])
                    seed = self.compose(patch=dict(source=spec["source"]))["draft"]
                else:
                    seed = self.compose(input_path=str(case), declared_unit="m")["draft"]
                self.assertIn("compiled", self.compose(patch=spec, compile=True))
                saved = self.run_dir / "setup/spec-draft.json"
                before = saved.read_bytes()
                with h5py.File(changed, "a") as f:
                    f.attrs["revision"] = 2
                roles = spec["boundaries"]
                roles["supply"] = roles.pop("feed")
                result = self.compose(base_spec=seed, patch=spec, compile=True)
                self.assertEqual(result["status"], "error")
                self.assertNotIn("compiled", result)
                self.assertEqual(saved.read_bytes(), before)
                self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())

    def test_patch_only_resolves_merged_source(self):
        path = self.shared_wall_mesh()
        facts = discover_case_input(path)
        expected = compile_case_graph(self.wall_spec(path), discovered_zones=facts.zones, connectivity=facts.connectivity)
        for split in (False, True):
            for valid in (True, False):
                with self.subTest(split=split, valid=valid):
                    self.draft_run(f"patch-{split}-{valid}")
                    spec = self.wall_spec(path)
                    if not valid:
                        spec["boundaries"]["sensor"]["region"] = "second"
                    if split:
                        partial = self.compose(patch=dict(source=dict(rel_path=spec["source"].pop("rel_path"))),
                                               compile=True)
                        self.assertFalse(partial["ready_to_compile"], partial)
                        self.assertNotIn("compiled", partial)
                    result = self.compose(patch=spec, compile=True)
                    self.assertEqual(result["status"], "ok", result)
                    self.assertEqual(result["ready_to_compile"], valid, result.get("compiled"))
                    self.assertEqual("compiled" in result, valid)
                    if valid:
                        for key in ("spec_sha256", "physical_sha256", "binding_sha256"):
                            self.assertEqual(result["compiled"][key], expected[key])
                    else:
                        self.assertIn("sensor", str(result["precheck_errors"]))
                    self.assertEqual(result["draft"].get("connectivity", {}).get("sensor"), ["gas"])
                    self.assertEqual(sha256(path.read_bytes()).hexdigest(), spec["source"]["sha256"])
                    self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())

    def test_delayed_defaults_preserve_an_unchanged_explicit_wall(self):
        path = self.shared_wall_mesh()
        facts = discover_case_input(path)
        for mode in ("automatic", "patch", "base"):
            with self.subTest(mode=mode):
                self.draft_run(mode)
                spec = self.wall_spec(path)
                del spec["boundaries"]["sensor"]
                if mode == "automatic":
                    del spec["boundaries"]["inner"]
                if mode == "patch":
                    inner = spec["boundaries"].pop("inner")
                    first = self.compose(input_path=str(path), patch=spec)
                    # Explicitly claim an untouched placeholder, byte for byte.
                    self.assertEqual(first["draft"]["boundaries"]["inner"], inner)
                    claimed = self.compose(patch=dict(boundaries=dict(inner=inner)))
                    self.assertEqual(claimed["draft"], first["draft"])
                    spec["boundaries"]["inner"] = inner
                elif mode == "base":
                    self.compose(input_path=str(path), base_spec=spec)
                else:
                    self.compose(input_path=str(path), patch=spec)
                defaults = dict(wall=dict(kind="wall"))
                spec["boundary_defaults"] = defaults
                expected = compile_case_graph(spec, discovered_zones=facts.zones, connectivity=facts.connectivity)
                self.server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
                self.enter_frame()
                opts = dict(base_spec=deepcopy(claimed["draft"])) if mode == "patch" else {}
                result = self.compose(patch=dict(boundary_defaults=defaults), compile=True, **opts)
                self.assertTrue(result["ready_to_compile"], result)
                self.assertEqual(result["draft"]["boundaries"], spec["boundaries"])
                self.assertEqual(result["compiled"]["binding_sha256"], expected["binding_sha256"])

    def test_patch_only_cannot_replace_discovery(self):
        path = self.shared_wall_mesh()
        spec = self.wall_spec(path)
        alternative = self.root / "other.msh.h5"
        alternative.write_bytes(path.read_bytes())
        with h5py.File(alternative, "a") as f:
            f["meshes/1/faces/zoneTopology/c0"][-1] = 91
        replacement = register_input_file(self.root, alternative)
        self.draft_run("bound")
        initial = self.compose(patch=spec, compile=True)
        self.assertTrue(initial["ready_to_compile"], initial)
        deleted = self.compose(patch=dict(connectivity=None, discovered_zones=None), compile=True)
        self.assertEqual(deleted["error_code"], "invalid_arguments")
        self.assertNotIn("compiled", deleted)
        for update in ({}, dict(connectivity={}, discovered_zones={}),
                       dict(connectivity={"sensor": ["return"]}),
                       dict(source={key: replacement[key] for key in ("rel_path", "sha256")})):
            with self.subTest(update=update):
                result = self.compose(base_spec=spec, patch=dict(update, boundaries=dict(sensor=dict(region="second"))),
                                      compile=True)
                self.assertFalse(result["ready_to_compile"], result)
                self.assertNotIn("compiled", result)
                self.assertEqual(result["draft"]["source"], spec["source"])
                self.assertEqual(result["draft"]["connectivity"]["sensor"], ["gas"])
                self.assertNotIn("compiled", self.compose(patch={}, compile=True))
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), spec["source"]["sha256"])

    def test_patch_only_rejects_foreign_paths_and_damaged_hdf(self):
        path = self.shared_wall_mesh()
        spec = self.wall_spec(path)
        self.draft_run("confined")
        bad = self.root / "damaged.msh.h5"
        with h5py.File(bad, "w") as f:
            f["meshes"] = h5py.ExternalLink("other.h5", "/meshes")
        damaged = register_input_file(self.root, bad)
        for rel, digest in (("../source.msh.h5", spec["source"]["sha256"]),
                            (damaged["rel_path"], damaged["sha256"])):
            with self.subTest(rel=rel):
                source = dict(spec["source"], rel_path=rel, sha256=digest)
                result = self.compose(patch=dict(spec, source=source), compile=True)
                self.assertEqual(result["status"], "error", result)
                if rel.startswith(".."):
                    self.assertEqual(result["error_code"], "path_security_error")
                self.assertNotIn("compiled", result)
                self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())

    def test_patch_only_verifies_cff_pair(self):
        mesh = self.shared_wall_mesh()
        case = self.root / "source.cas.h5"
        case.write_bytes(mesh.read_bytes())
        case = self.root / register_input_file(self.root, case)["rel_path"]
        data = self.root / "source.dat.h5"
        with h5py.File(data, "w") as f:
            f["results/1/phase-1/cells/temperature/1"] = [300.] * 9
        data = self.root / register_input_file(self.root, data)["rel_path"]
        before = {p: sha256(p.read_bytes()).hexdigest() for p in (mesh, case, data)}
        for kind in ("mesh", "case", "case_data"):
            for fault in ("none", "wrong-fluid", "sha256", "data_sha256"):
                if fault == "data_sha256" and kind != "case_data":
                    continue
                with self.subTest(kind=kind, fault=fault):
                    self.draft_run(f"{kind}-{fault}")
                    spec = self.wall_spec(mesh if kind == "mesh" else case)
                    spec["source"]["kind"] = kind
                    if kind == "case_data":
                        spec["source"].update(data_rel_path=data.relative_to(self.root).as_posix(),
                                              data_sha256=before[data])
                    if fault == "wrong-fluid":
                        spec["boundaries"]["sensor"]["region"] = "second"
                    elif fault != "none":
                        spec["source"][fault] = "a" * 64
                    result = self.compose(patch=spec, compile=True)
                    self.assertEqual("compiled" in result, fault == "none", result.get("compiled"))
                    if fault == "none":
                        self.assertTrue(result["ready_to_compile"], result)
                        self.assertEqual(self.compose(patch={}, compile=True)["compiled"], result["compiled"])
                    if fault == "wrong-fluid":
                        self.assertIn("sensor", str(result["precheck_errors"]))
                    self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())
        self.assertEqual({p: sha256(p.read_bytes()).hexdigest() for p in before}, before)

    def test_shared_default_replay(self):
        self.initialize()
        path = self.shared_wall_mesh()
        patch = completion()
        patch["source"]["coord_unit"] = "m"
        top = patch["topology"]
        top["regions"]["second"] = dict(zone="return", kind="fluid", material="air")
        patch["boundaries"]["skin"] = dict(region="shell")
        patch["boundary_defaults"] = dict(wall=dict(kind="wall"))
        for groups in (False, True):
            with self.subTest(groups=groups):
                if groups:
                    top["entity_groups"] = dict(cooling_A=dict(region="gas", zone_type="wall"),
                                                cooling_B=dict(region="second", zone_type="wall"))
                spec = self.check_ownership_paths(path, patch, f"shared-{groups}", owner="second", default_zone="inner")
                self.assertNotIn("region", spec["boundary_defaults"]["wall"])
                self.assertEqual(spec["expanded_boundaries"]["@default:sensor"]["region"], "gas")
                if groups:
                    self.assertEqual(spec["resolved_entity_groups"],
                                     dict(cooling_A=dict(resolved_zones=["sensor"]),
                                          cooling_B=dict(resolved_zones=["inner"])))
        patch["boundary_defaults"]["wall"]["region"] = "gas"
        self.check_ownership_paths(path, patch, "mixed", error="inner")
        store = RunStore(self.root / "runs/shared-True")
        snapshot = store.run_dir / "input/spec-snapshot.json"
        valid = json.loads(snapshot.read_bytes())
        snapshot.write_bytes(snapshot.read_bytes() + b" ")
        with self.assertRaisesRegex(BindingError, "invalid_spec_snapshot"):
            frozen_graph(store)

        def anchor(name, graph):
            target = RunStore(self.root / name)
            target.init_run(run_id=name, decision="offline")
            content = json.dumps(graph).encode()
            (target.run_dir / "input/spec-snapshot.json").write_bytes(content)
            target.anchor_spec_snapshot(spec_sha256=graph["spec_sha256"],
                                        snapshot_file_sha256=sha256(content).hexdigest())
            self.assertTrue(target.verify_spec_snapshot_integrity()["ok"])
            return target

        # A self-consistent digest cannot make an invalid region reference valid.
        invalid = valid["spec"]
        invalid["expanded_boundaries"]["@default:inner"]["region"] = "absent"
        valid.update(normalized_identity(invalid, physical_intent(invalid)))
        with self.assertRaisesRegex(BindingError, "inconsistent_frozen_graph"):
            frozen_graph(anchor("invalid", valid))
        legacy = valid["source_spec"]
        del legacy["topology"]["entity_groups"]
        old = compile_case_graph(legacy, discovered_zones=discover_case_input(path).zones)
        replayed = frozen_graph(anchor("legacy", old))["spec"]
        self.assertEqual(replayed, old["spec"])
        self.assertNotIn("region", replayed["expanded_boundaries"]["@default:inner"])

    def test_three_regions_and_frozen_replay(self):
        self.initialize()
        mesh = self.root / "source.msh.h5"
        three_regions(mesh)
        with h5py.File(mesh, "a") as f:
            faces = f["meshes/1/faces/zoneTopology"]
            faces["c0"][2], faces["c1"][2] = 0, 91
        path = self.root / register_input_file(self.root, mesh)["rel_path"]
        for default in (False, True):
            for region in (None, "second", "first", "shell"):
                with self.subTest(default=default, region=region):
                    patch = completion()
                    patch["source"]["coord_unit"] = "m"
                    top = patch["topology"]
                    top["regions"].pop("gas")
                    for role, zone in (("first", "gas"), ("second", "return")):
                        top["regions"][role] = dict(kind="fluid", zone=zone, material="air")
                    top["interfaces"]["contact"]["regions"][0] = "first"
                    wall = dict(kind="wall")
                    if region:
                        wall["region"] = region
                    if default:
                        patch["boundary_defaults"] = dict(wall=wall)
                    else:
                        patch["boundaries"]["hot_side"] = dict(zone="skin", **wall)
                    self.check_ownership_paths(path, patch, f"wall-{default}-{region}", owner="second",
                                               error="skin" if region in ("first", "shell") else None)
                    if region == "second":
                        top["regions"]["first"]["zone"], top["regions"]["second"]["zone"] = "return", "gas"
                        self.check_ownership_paths(path, patch, f"swap-{default}", error="skin")

    def test_incomplete_connectivity_and_physics(self):
        self.initialize()
        for fault, error in (("dual", "skin"), ("unknown", "skin"), ("missing", "skin"),
                             ("partial", "skin"), ("no-column", "feed"), ("solid", "flow boundary on solid: feed"),
                             ("interface", "uncovered_zone: joint"), ("periodic", "uncovered_zone: sector")):
            with self.subTest(fault=fault):
                mesh = self.root / f"{fault}.msh.h5"
                mesh_file(mesh)
                patch = completion()
                patch["source"]["coord_unit"] = "m"
                patch["boundaries"]["hot_side"] = dict(kind="wall", zone="skin", region="shell")
                with h5py.File(mesh, "a") as f:
                    faces = f["meshes/1/faces/zoneTopology"]
                    if fault in ("dual", "unknown"):
                        faces["c1"][2] = 11 if fault == "dual" else 99
                    elif fault == "missing":
                        faces["c0"][2] = 0
                    elif fault in ("partial", "no-column"):
                        del faces["c1"]
                        if fault == "partial":
                            faces["c1"] = [0, 0]
                    elif fault == "solid":
                        faces["c0"][0] = 13
                    else:
                        del patch["topology"]["interfaces" if fault == "interface" else "periodic_pairs"]
                path = self.root / register_input_file(self.root, mesh)["rel_path"]
                self.check_ownership_paths(path, patch, fault, error=error)

    def test_resume_rejects_forgery_and_drift(self):
        self.initialize()
        mesh = self.root / "source.msh.h5"
        mesh_file(mesh)
        path = self.root / register_input_file(self.root, mesh)["rel_path"]
        patch = completion()
        patch["source"]["coord_unit"] = "m"
        first = self.compose(input_path=str(path), patch=patch, compile=True)
        self.assertTrue(first["ready_to_compile"], first)
        draft = first["draft"]
        self.assertNotIn("region", draft["boundaries"]["skin"])
        raw = {k: v for k, v in draft.items() if k not in ("discovered_zones", "connectivity")}
        forged = deepcopy(draft)
        forged["connectivity"]["skin"] = ["gas"]
        for base, extra in ((raw, {}), (forged, {}), (draft, {"connectivity": forged["connectivity"]}),
                            (dict(raw, source=dict(raw["source"], sha256="a"*64)), {})):
            result = self.compose(base_spec=base, patch=dict(boundaries=dict(skin=dict(region="gas")), **extra),
                                  compile=True)
            self.assertFalse(result["ready_to_compile"], result)
            self.assertNotIn("compiled", result)
            self.assertEqual(result["draft"]["connectivity"]["skin"], ["shell"])
        project = self.root / "project.json"
        project.write_text(json.dumps(raw))
        digest = sha256((self.root / "inputs/input_manifest.json").read_bytes()).hexdigest()
        with h5py.File(path, "a") as f:
            f["meshes/1/faces/zoneTopology/c0"][2] = 11
        result = self.compose(base_spec=raw, compile=True)
        self.assertNotIn("compiled", result)
        self.assertEqual(result["status"], "error")
        with self.assertRaisesRegex(ValueError, "source changed"):
            freeze_spec_snapshot(project, self.run_dir, input_manifest_sha256=digest)
        self.assertFalse((self.run_dir / "input/spec-snapshot.json").exists())

    def test_compose_and_precheck(self):
        self.initialize()
        source = self.root / "inputs" / "mesh" / "domain.msh.h5"
        source.parent.mkdir(parents=True)
        mesh_file(source)
        before = source.read_bytes()
        first = self.compose(input_path=str(source))
        self.assertEqual(first["status"], "ok", first)
        self.assertFalse(first["ready_to_compile"])
        self.assertTrue({"materials", "source.coord_unit", "boundaries.feed.values", "confirmed"}
                        <= set(first["missing_facts"]))
        draft = first["draft"]
        self.assertEqual(draft["source"]["rel_path"], "inputs/mesh/domain.msh.h5")
        self.assertEqual(draft["discovered_zones"], ZONES)
        self.assertEqual(draft["boundaries"]["feed"], {"kind": "velocity-inlet", "zone": "feed"})
        self.assertNotIn("confirmed", draft)
        self.assertNotIn("material", draft["topology"]["regions"]["gas"])
        result = self.compose(patch=completion(), compile=True)
        self.assertTrue(result["ready_to_compile"], result)
        self.assertFalse(result["missing_facts"])
        for key in ("physical_sha256", "binding_sha256"):
            self.assertRegex(result["compiled"][key], r"^[0-9a-f]{64}$")
        saved = self.run_dir / "setup/spec-draft.json"
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), result["draft"])
        self.assertEqual(sha256(saved.read_bytes()).hexdigest(), RunStore(self.run_dir).list_artifacts()[0]["sha256"])
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(list(source.parent.iterdir()), [source])
        roles = completion()
        roles["boundaries"]["supply"] = dict(zone="feed", kind="velocity-inlet",
                                             **roles["boundaries"].pop("feed"))
        renamed = self.compose(base_spec=draft, patch=roles, compile=True)
        self.assertTrue(renamed["ready_to_compile"], renamed)
        self.assertNotIn("feed", renamed["draft"]["boundaries"])
        self.assertEqual(renamed["draft"]["boundaries"]["supply"]["zone"], "feed")
        base = result["draft"]
        missing = deepcopy(base)
        del missing["boundaries"]["feed"]
        for spec, update, reason in (
            (base, {"native_settings_ops": [dict(path="file.read_case", value=True)]}, "tier2"),
            (base, {"confirmed": False}, "confirmed"),
            (missing, {}, "uncovered_zone"),
            (draft, {**completion(), "boundaries": {"exit": {"values": {"pressure": 12.}}}}, "feed.values"),
        ):
            with self.subTest(reason=reason):
                blocked = self.compose(base_spec=spec, patch=update, compile=True)
                self.assertFalse(blocked["ready_to_compile"], blocked)
                self.assertNotIn("compiled", blocked)
                self.assertIn(reason, str(blocked["precheck_errors"]))

    def test_stop_and_interruption_preserve_draft(self):
        self.initialize()
        self.compose(patch={"title": "before"})
        path = self.run_dir / "setup/spec-draft.json"
        before = path.read_bytes()
        store = RunStore(self.run_dir)
        store.begin_transaction(idempotency_key="pending", layer="solve", preview_sha256="a"*64, request={})
        self.assertEqual(self.compose(patch={"title": "after"})["error_code"], "writes_frozen_interrupted")
        store.revoke_active_grant()
        self.assertEqual(self.compose()["error_code"], "permission_denied")
        self.assertEqual(path.read_bytes(), before)

    def test_source_evidence_and_draft_integrity(self):
        self.initialize()
        path = self.root / "domain.msh.h5"
        mesh_file(path)
        first = self.compose(input_path=str(path))
        changed = self.compose(patch={"source": {"sha256": "a" * 64}}, compile=True)
        self.assertIn("source mismatch: sha256", changed["precheck_errors"])
        self.assertEqual(changed["draft"]["source"], first["draft"]["source"])
        saved = self.run_dir / "setup/spec-draft.json"
        saved.write_bytes(b"{}")
        self.assertEqual(self.compose()["error_code"], "draft_integrity_error")
        self.assertEqual(saved.read_bytes(), b"{}")
        saved.unlink()
        self.assertEqual(self.compose(base_spec=first["draft"])["error_code"], "draft_integrity_error")

    def test_udf_ast_audit(self):
        from omp_platform.verdicts import MECHANICAL_MAX_VERDICT

        for ext in (".c", ".h", ".dll", ".so", ".dylib"):
            path = self.root / ("probe" + ext)
            path.write_bytes(b"/* sample */")
            result = self.call("udf_audit", source_path=str(path))
            if ext in (".c", ".h"):
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["source_sha256"], sha256(path.read_bytes()).hexdigest())
                self.assertEqual(result["audit_stage"], "ast_sandbox_v1")
                self.assertIs(result["ast_sandbox_ready"], True)
                self.assertEqual(result["verdict"], MECHANICAL_MAX_VERDICT.value)
                self.assertEqual(result["violations"], [])
            else:
                self.assertEqual(result["error_code"], "binary_udf_forbidden")
                self.assertEqual(result["status"], "error")
        denied = self.call("udf_audit", source_path=str(self.root.parent / "probe.c"))
        self.assertEqual(denied["error_code"], "path_security_error")

    def test_surface_and_drift(self):
        tools = self.server.list_tools()
        self.assertEqual(len(tools), 31)
        for tool in tools:
            schema = tool["inputSchema"]
            self.assertIs(schema["additionalProperties"], False)
            self.assertNotRegex(json.dumps(schema), r'"(?:oneOf|anyOf)"')
            self.assertEqual(set(tool["annotations"]), {"readOnlyHint", "destructiveHint"})
        for name in ("case_graph_spec", "case_graph_v4"):
            schema = self.call("api_discover", path=name)["schema"]
            Draft202012Validator.check_schema(schema)
            self.assertEqual(schema["properties"]["schema_version"]["const"], 4)
        self.assertEqual(check_docs_drift.check_docs_drift()["violation_count"], 0)
        (self.root / "README.md").write_text("28 个工具\nstable-29-tool-annotation-pure-surface\n31 tools\n",
                                             encoding="utf-8")
        archive = self.root / "docs/rebuild"
        archive.mkdir(parents=True)
        (archive / "old.md").write_text("28 tools")
        with patch.object(check_docs_drift, "ROOT", self.root):
            violations = check_docs_drift.check_docs_drift()["violations"]
        self.assertEqual([v["line"] for v in violations if v["rule"] == "stale_tool_count"], [1, 2])
