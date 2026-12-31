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

    def test_shared_default_replay(self):
        self.initialize()
        mesh = self.root / "source.msh.h5"
        three_regions(mesh)
        with h5py.File(mesh, "a") as f:
            faces = f["meshes/1/faces/zoneTopology"]
            for key, extra in (("name", b";inner;sensor"), ("zoneType", [3, 3]), ("c0", [91, 11]), ("c1", [0, 0])):
                values = faces[key][:].tolist()
                del faces[key]
                faces[key] = [values[0] + extra] if key == "name" else values + extra
        path = self.root / register_input_file(self.root, mesh)["rel_path"]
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
