"""Public v4 transaction, cold evidence, conservation and MCP behavior."""
import json
from pathlib import Path
import tempfile
import unittest

from omp_platform.ir import compile_case_graph
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.security import atomic_write_json
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.fluent242 import ApiNode, ApiTreeV2, Fluent242Adapter, save_api_tree_v2
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_v5_ir_v4 import graph, conjugate, INVENTORY, OP


GOOD = MECHANICAL_MAX_VERDICT.value
MASS = dict(fluxes=dict(supply=2., exit=-2.))


class Transactions(unittest.TestCase):
    def prepare(self, g, zones=None, *, fault=False, fields=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        store = self.store = RunStore(root / "run")
        store.init_run(run_id="run", decision="test")
        backend = self.backend = FakeFluentBackend(tier2_mutates_tier1=fault)
        src = g["source"]
        path = store.run_dir / src["rel_path"]
        path.parent.mkdir(parents=True)
        zones = dict(INVENTORY if zones is None else zones)
        zones.update({r["zone"]: r["kind"] for r in g["topology"]["regions"].values()})
        dimension = src["dimension"]
        atomic_write_json(path, dict(kind=src["kind"], dimension=dimension, zones=zones,
                                     bbox_raw=[[0.] * dimension, [2.] * dimension],
                                     settings={OP["path"]: .5}, fields=fields or dict(balances=dict(mass=MASS))))
        src["sha256"] = sha256_file(path)
        if src["kind"] == "case_data":
            data = store.run_dir / src["data_rel_path"]
            atomic_write_json(data, dict(case=src["sha256"], fields=fields))
            src["data_sha256"] = sha256_file(data)
        g.setdefault("execution", dict(stages=[dict(iterations=3)]))
        g["acceptance"].setdefault("conservation_tolerances", dict(mass=.01))
        frozen = compile_case_graph(g, discovered_zones=zones)
        snap = atomic_write_json(store.run_dir / "input/spec-snapshot.json", frozen)
        store.anchor_spec_snapshot(spec_sha256=frozen["spec_sha256"], snapshot_file_sha256=sha256_file(snap))
        if g.get("native_settings_ops"):
            tree = ApiTreeV2(host_fingerprint=backend.host_fingerprint, service_pack=0,
                             nodes={OP["path"]: ApiNode(node_type="real", read_only=False)})
            path = save_api_tree_v2(root / "api_tree.v2.json", tree)
            atomic_write_json(root / "profile-lock.json", dict(host_fingerprint=backend.host_fingerprint,
                              source=dict(service_pack=0, product_version="24.2.0"),
                              digests=dict(api_tree_sha256=sha256_file(path))))
            backend.api_tree = path
        backend.connect(dimension=dimension)
        return Fluent242Adapter(backend, store, api_tree=backend.api_tree)

    def solve(self, g, zones=None, **options):
        adapter = self.prepare(g, zones, **options)
        patch = dict(solve_spec=True)
        preview = adapter.transaction(patch)
        result = adapter.transaction(patch, preview_sha256=preview["preview_sha256"], idempotency_key="solve")
        if options.get("fault"):
            return result
        self.assertEqual(result["status"], "committed", result)
        receipt = json.loads((self.store.run_dir / "solve/final/reload-receipt.json").read_bytes())
        self.assertTrue(receipt["simulated"])
        self.assertEqual(receipt["methods"]["tier1_readback"], receipt["reload_receipt"]["tier1_readback"])
        return receipt

    def test_planar_scale_and_defaults(self):
        g = graph()
        g["source"].update(dimension=2, two_dim_space="planar", planar_depth_m=.2,
                           reference_depth_m=.5, coord_unit="mm")
        g["boundary_defaults"] = dict(wall=dict(kind="wall"))
        r = self.solve(g, dict(INVENTORY, roof="wall"))
        self.assertEqual(r["bbox_m"][1], [.002, .002])
        self.assertEqual(r["conservation"]["integral_scale"], .4)
        self.assertIn("@default:roof", r["reload_receipt"]["tier1_readback"]["boundaries"])

    def test_cht_and_periodic_nci(self):
        for nci in (False, True):
            faces = dict(INVENTORY, joint="interface")
            if nci:
                faces = dict(INVENTORY, left="interface", right="interface", cut="periodic")
                faces["cut-shadow"] = "periodic-shadow"
            r = self.solve(conjugate(nci=nci), faces)
            top = r["reload_receipt"]["tier1_readback"]["topology"]
            self.assertEqual(top["interfaces"]["contact"]["conformal"], not nci)
            if nci:
                self.assertEqual(top["periodic_pairs"]["sector"]["shadow_zone"], "cut-shadow")
            self.assertIn("interface-heat-balance", r["conservation"]["checks"])

    def test_restart_and_case_sources(self):
        for kind in ("case", "case_data"):
            g = graph()
            g["source"].update(kind=kind, rel_path="inputs/restart.cas.h5")
            if kind == "case_data":
                g["source"]["data_rel_path"] = "inputs/restart.dat.h5"
            result = self.solve(g, fields=dict(balances=dict(mass=MASS)))
            self.assertEqual(result["conservation"]["overall_verdict"], GOOD)
            self.assertEqual(result["source_sha256"], g["source"]["sha256"])

    def test_damaged_source_after_preview(self):
        from omp_platform.tx.binding import BindingError
        adapter = self.prepare(graph())
        patch = dict(solve_spec=True)
        digest = adapter.transaction(patch)["preview_sha256"]
        (self.store.run_dir / "inputs/domain.msh").write_bytes(b"changed")
        with self.assertRaises(BindingError) as caught:
            adapter.transaction(patch, preview_sha256=digest, idempotency_key="changed")
        self.assertEqual(caught.exception.code, "source_integrity_mismatch")
        self.assertEqual(self.store.list_transactions(), [])

    def test_physical_laws_and_density_solver(self):
        g = graph()
        g["physics"]["flow"].update(solver="density-based-implicit", compressible=True)
        g["physics"]["thermal"]["enabled"] = True
        g["materials"]["gas"]["properties"] = dict(
            density=dict(kind="ideal-gas", molecular_weight_kg_kmol=29.),
            viscosity=dict(kind="sutherland", reference_viscosity_pa_s=1.8e-5,
                           reference_temperature_k=300., sutherland_temperature_k=110.),
            conductivity=dict(kind="piecewise-linear", points=[dict(temperature_k=290., value=.02),
                                                                  dict(temperature_k=340., value=.03)]))
        g["boundaries"]["supply"]["values"]["temperature_k"] = dict(value=25., unit="degC")
        cold = self.solve(g)["reload_receipt"]["tier1_readback"]
        self.assertIn(298.15, cold.values())
        self.assertIn("density-based-implicit", cold.values())
        self.assertIn(110., cold.values())
        self.assertIn([dict(item=290., value=.02), dict(item=340., value=.03)], cold.values())

    def test_unverified_rollback_freezes_writes(self):
        adapter = self.prepare(dict(graph(), native_settings_ops=[OP]), fault=True)
        self.backend.fail_rollback = True
        patch = dict(solve_spec=True)
        preview = adapter.transaction(patch)
        result = adapter.transaction(patch, idempotency_key="s1", preview_sha256=preview["preview_sha256"])
        self.assertEqual(result["status"], "unknown-interrupted")
        self.assertTrue(self.store.has_unresolved_transactions())


    def test_conduction(self):
        g = conjugate()
        g["topology"] = dict(regions=dict(shell=g["topology"]["regions"]["shell"]))
        g["boundaries"] = dict(hot=dict(kind="wall", zone="hot", values=dict(temperature_k=360.)))
        g["physics"]["flow"]["solver"] = "none"
        r = self.solve(g, dict(hot="wall"))
        self.assertEqual(set(r["conservation"]["checks"]), {"energy"})
        self.assertTrue(r["reload_receipt"]["tier1_readback"]["setup.models.energy.enabled"])

    def test_isothermal_multizone(self):
        g = graph()
        g["topology"]["regions"]["rotor"] = dict(kind="fluid", zone="moving", material="gas",
            porous=dict(viscous_resistance_m2=[1., 2., 3.], inertial_resistance_m=[4., 5., 6.],
                        principal_axes=[[1., 0., 0.]], laminar_zone=True),
            motion=dict(kind="mrf", axis=[0., 0., 1.], angular_speed_rad_s=200.))
        r = self.solve(g)
        cold = r["reload_receipt"]["tier1_readback"]
        self.assertFalse(cold["setup.models.energy.enabled"])
        self.assertEqual(set(r["conservation"]["checks"]), {"mass"})
        self.assertIn(200., cold.values())
        self.assertIn([{"option": "value", "value": float(i)} for i in (4, 5, 6)], cold.values())

    def test_transient_combustion_and_observation(self):
        g = graph()
        g["physics"]["flow"]["time_mode"] = "transient"
        g["physics"].update(thermal=dict(enabled=True), species=dict(enabled=True, reactions="finite-rate"))
        g["execution"] = dict(stages=[dict(steps=2, iterations=4, time_step_s=.5),
                                      dict(steps=3, iterations=6, time_step_s=.25)])
        g["named_expressions"] = dict(speed=dict(expression="3 [m/s]"))
        g["boundaries"]["supply"]["values"]["velocity"] = dict(kind="expression", name="speed")
        g["observations"] = dict(p=dict(target=dict(kind="boundary", role="exit"),
                                         field=dict(kind="standard", name="pressure"), reduction="area-average"))
        r = self.solve(g, fields=dict(observations=dict(p=18.)))
        self.assertEqual(r["observations"]["p"], 18.)
        self.assertEqual([s["flow_time_s"] for s in r["stages"]], [1., 1.75])
        cold = r["reload_receipt"]["tier1_readback"]
        self.assertIn("3 [m/s]", cold.values())
        self.assertIn("finite-rate", cold.values())
        self.assertIn("element-balance", r["conservation"]["checks"])

    def test_tier2_and_s1(self):
        g = dict(graph(), native_settings_ops=[OP])
        r = self.solve(g)
        self.assertEqual(r["methods"]["before"][OP["path"]], .5)
        for key in ("methods", "reload_receipt"):
            self.assertEqual(r[key]["tier2_readback"][OP["path"]], .8)
        self.assertEqual(RunStore(self.store.run_dir).get_run_meta()["mutation_tier"], "tier2_extended")
        failure = self.solve(g, fault=True)
        self.assertEqual(failure["status"], "rolled_back")
        self.assertIn("tier2_mutated_tier1_state", failure["error"])
        self.assertNotIn("graph_settings", self.backend.read_state())
        self.assertFalse((self.store.run_dir / "solve/final/final.dat.h5").exists())

    def test_mcp_and_receipt_tampering(self):
        self.prepare(dict(graph(), native_settings_ops=[OP]))
        server = OmpMcpServer(backend=self.backend, allowed_roots=[self.store.run_dir])
        self.store.set_session_layer(server.session_id, "solve")
        run = dict(run_dir=str(self.store.run_dir))
        args = dict(run, patch=dict(solve_spec=True))
        preview = server.call_tool("cfd_transaction", dict(args, dry_run=True))
        self.assertEqual(preview["status"], "preview", preview)
        result = server.call_tool("cfd_transaction", dict(args, preview_sha256=preview["preview_sha256"],
                                                          idempotency_key="test"))
        self.assertEqual(result["status"], "committed", result)
        audit = server.call_tool("flux_audit", run)
        self.assertEqual(audit["overall_verdict"], GOOD, audit)
        self.assertEqual(audit["mutation_tier"], "tier2_extended")
        self.assertTrue(audit["simulated"])
        exploratory = server.call_tool("flux_audit", dict(run, observed_metrics={
            "mass.fluxes.supply": 2., "mass.fluxes.exit": -1.}))
        self.assertTrue(exploratory["exploratory"])
        self.assertEqual(exploratory["overall_verdict"], Verdict.FAIL.value)
        (self.store.run_dir / "solve/final/reload-receipt.json").write_text("{}")
        self.assertEqual(server.call_tool("flux_audit", run)["overall_verdict"], Verdict.UNKNOWN.value)
        (self.store.run_dir / "input/spec-snapshot.json").write_text("{}")
        self.assertEqual(server.call_tool("flux_audit", run)["error_code"], "spec_snapshot_tampered")


class Conservation(unittest.TestCase):
    def check(self, g, balances, tolerance=.01, expected=GOOD):
        compiled = compile_case_graph(g)
        g["acceptance"]["conservation_tolerances"] = dict.fromkeys(compiled["conservation_clauses"], tolerance)
        result = audit_v4_conservation(compile_case_graph(g), balances)
        self.assertEqual(result["overall_verdict"], expected, result)
        self.assertEqual(set(result["checks"]), set(compiled["conservation_clauses"]))
        return result["checks"]

    def test_missing_and_nonfinite_never_pass(self):
        for value in (None, True, float("nan"), float("inf"), -float("inf")):
            self.check(graph(), dict(mass=dict(fluxes=dict(supply=2., exit=value))), expected=Verdict.UNKNOWN.value)
        self.check(graph(), {}, expected=Verdict.UNKNOWN.value)
        self.check(graph(), dict(mass=dict(fluxes=dict(exit=0.))), expected=Verdict.UNKNOWN.value)
        g = graph()
        g["source"].update(dimension=2, two_dim_space="planar", planar_depth_m=.2, reference_depth_m=1.)
        obs = dict(mass=dict(fluxes=dict(supply=2., exit=-1.)))
        checks = self.check(g, obs, tolerance=.2)
        self.assertEqual(checks["mass"]["absolute_error"], .2)
        self.check(g, obs, expected=Verdict.FAIL.value)

    def test_interface_sources_and_radiation(self):
        for nci in (True, False):
            g = conjugate(nci=nci)
            g["sources"] = dict(heater=dict(region="shell", kind="energy", value=1.))
            g["physics"]["radiation"] = "p1"
            obs = {"mass": MASS, "energy": dict(fluxes=dict(supply=1., exit=-4.), sources=dict(heater=3.)),
                   "interface-heat-balance": dict(contact=dict(a=3., b=-3.)),
                   "radiative-heat-balance": dict(fluxes=dict(wall=2.), sources=dict(medium=-2.))}
            self.check(g, obs)
            obs["interface-heat-balance"]["contact"]["a"] = -3.
            self.check(g, obs, expected=Verdict.FAIL.value)
            del obs["energy"]["sources"]
            self.check(g, obs, expected=Verdict.UNKNOWN.value)

    def test_storage_ale_and_phase_transfer(self):
        g = graph()
        g["physics"]["flow"]["time_mode"] = "transient"
        g["physics"]["thermal"]["enabled"] = True
        g["topology"]["regions"]["core"]["motion"] = dict(kind="dynamic")
        g["materials"]["water"] = dict(kind="fluid", properties=dict(density=dict(kind="constant", value=998.)))
        g["physics"]["multiphase"] = dict(model="vof", phases=["gas", "water"], interactions=[
            dict(kind="lee", primary="water", secondary="gas")])
        base = dict(fluxes=dict(supply=3., exit=-1.), storage=2.)
        obs = {k: base for k in ("mass", "energy", "mass-storage", "energy-storage", "phase-mass:gas",
                                   "phase-mass:water")}
        for key in ("ale-mass-storage", "ale-energy-storage"):
            obs[key] = dict(base, storage=3., mesh_flux=1.)
        obs["interphase-mass-transfer"] = {"water:gas": dict(water=-2., gas=2.)}
        self.check(g, obs)
        del obs["ale-energy-storage"]["mesh_flux"]
        self.check(g, obs, expected=Verdict.UNKNOWN.value)

    def test_species_elements_and_particles(self):
        g = graph()
        g["physics"]["species"] = dict(enabled=True)
        self.check(g, {"mass": MASS, "species-mass": dict(oxygen=MASS)})
        g["physics"]["species"]["reactions"] = "finite-rate"
        g["materials"]["dust"] = dict(kind="particle", properties=dict(density=dict(kind="constant", value=10.)))
        g["physics"]["dpm"] = dict(enabled=True, injections=[dict(
            material="dust", boundary="supply", mass_flow_kg_s=2., diameter_m=.001, velocity_m_s=[1., 0., 0.])])
        obs = {"mass": MASS, "element-balance": dict(C=MASS, O=MASS),
               "particle-mass": dict(fluxes=dict(injected=2., escaped=-1., trapped=-1.))}
        self.check(g, obs)
        obs["element-balance"]["O"] = dict(fluxes=dict(supply=2., exit=-1.))
        self.check(g, obs, expected=Verdict.FAIL.value)
        del obs["particle-mass"]
        self.check(g, obs, expected=Verdict.UNKNOWN.value)
