"""Offline regression. The fake case/data pair carries independent SI samples."""
import tempfile
import unittest
from pathlib import Path

from omp_platform.ir import compile_case_graph
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.security import atomic_write_json
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from scripts import regress_v5_blind_benchmarks as bench


class BlindBenchmarks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def simulate(self, case, fields):
        store, graph, manifest = bench.freeze(self.root, case)
        spec = graph["spec"]
        self.assertTrue(store.verify_spec_snapshot_integrity()["ok"])
        self.assertGreater(manifest.cell_count, 0)
        self.assertEqual(manifest.dimension, 2 if case == bench.B1 else 3)
        self.assertEqual(set(spec["expanded_boundaries"]), {"inlet", "outlet"} |
                         {"@default:wall-" + r for r in manifest.regions})
        raw = bench.specification(case, manifest)
        zones = {z: k for z, k in manifest.zones.items() if k != "interior"}
        zones["joint"] = "interface"
        fake = RunStore(self.root / "fixture")
        fake.init_run(run_id="fixture", decision="test")
        path = fake.run_dir / raw["source"]["rel_path"]
        bounds = ([[0., -.005], [.2, .01]] if case == bench.B1 else
                  [[0., -.02, -.02], [.24, .02, .02]])
        atomic_write_json(path, dict(kind="mesh", dimension=manifest.dimension, zones=zones,
                                     bbox_raw=bounds, fields=fields))
        raw["source"]["sha256"] = sha256_file(path)
        frozen = compile_case_graph(raw, discovered_zones=manifest.zones)
        snap = atomic_write_json(fake.run_dir / "input/spec-snapshot.json", frozen)
        fake.anchor_spec_snapshot(spec_sha256=frozen["spec_sha256"], snapshot_file_sha256=sha256_file(snap))
        backend = FakeFluentBackend()
        backend.connect(dimension=manifest.dimension)
        try:
            result = bench.transact(backend, fake)
        finally:
            backend.disconnect()
        self.assertTrue(result["simulated"])
        self.assertTrue(result["reload_receipt"]["reloaded"])
        self.assertEqual(result["conservation"]["overall_verdict"], MECHANICAL_MAX_VERDICT.value)
        self.assertTrue(bench.compare(case, result["observations"])["within_limit"])
        return graph, result["reload_receipt"]["tier1_readback"], manifest

    def test_cht(self):
        rates = dict(inlet=20., outlet=-120.)
        rates.update({"@default:wall-channel": 0., "@default:wall-plate": 0.})
        balances = dict(mass=dict(fluxes=dict(inlet=.01, outlet=-.01)),
                        energy=dict(fluxes=rates, sources=dict(heater=100.)))
        balances["interface-heat-balance"] = dict(joint=dict(a=100., b=-100.))
        graph, cold, m = self.simulate(bench.B1, dict(balances=balances, observations=dict(
            outlet_k=310., inlet_kg_s=.0025, joint_w=25.)))
        self.assertEqual(m.regions, dict(channel="fluid", plate="solid"))
        self.assertEqual(m.zones["joint"], "wall")
        self.assertEqual(cold["setup.general.solver.two_dim_space"], "planar")
        self.assertEqual(cold['setup.cell_zone_conditions.solid.["plate"].sources.terms.["energy"]'],
                         [dict(option="value", value=1e5)])
        self.assertEqual(graph["spec"]["source"]["integral_scale"], .25)
        self.assertEqual(set(graph["conservation_clauses"]), {"mass", "energy", "interface-heat-balance"})
        for item in (balances["mass"]["fluxes"], balances["energy"]["fluxes"]):
            item["outlet"] += 1.
        balances["interface-heat-balance"]["joint"]["b"] += 1.
        checks = audit_v4_conservation(graph, balances)["checks"]
        for check in checks.values():
            self.assertAlmostEqual(check["absolute_error"], .25)

    def test_isothermal(self):
        graph, cold, m = self.simulate(bench.B2, dict(observations=dict(drop_pa=987.),
            balances=dict(mass=dict(fluxes=dict(inlet=.00375, outlet=-.00375)))))
        self.assertEqual(m.regions, dict(rotor="fluid", bed="fluid"))
        self.assertEqual(m.zones["joint"], "interior")
        self.assertEqual(graph["conservation_clauses"], ["mass"])
        self.assertIs(cold["setup.models.energy.enabled"], False)
        frame = 'setup.cell_zone_conditions.fluid.["rotor"].reference_frame.'
        self.assertEqual(cold[frame + "mrf_omega.value"], 50.)
        self.assertEqual(cold[frame + "reference_frame_axis_direction"],
                         [dict(option="value", value=v) for v in (1., 0., 0.)])
        bed = 'setup.cell_zone_conditions.fluid.["bed"].'
        self.assertIs(cold[bed + "general.laminar"], True)
        for key, value in (("viscous", 1e8), ("inertial", 500.)):
            self.assertEqual(cold[bed + "porous_zone." + key + "_resistance"],
                             [dict(option="value", value=value)]*3)

    def test_analytic_limits(self):
        self.assertEqual(bench.temperature_rise(120., .5, 2., 5.), 6.)
        self.assertEqual(bench.pressure_drop(.5, 8., 2., 3., 2., .5), 10.)
        self.assertEqual(bench.compare(bench.B2, dict(drop_pa=990.))["reference"], 990.)
        self.assertFalse(bench.compare(bench.B1, dict(outlet_k=310.11))["within_limit"])
        self.assertFalse(bench.compare(bench.B2, dict(drop_pa=-990.))["within_limit"])
        with self.assertRaises(ValueError):
            bench.compare(bench.B2, dict(drop_pa=float("nan")))

    def test_heat_report_excludes_global_source(self):
        from pyfluent_mcp_compat.fluent242.adapter import report_scalar

        sources = dict(heater=dict(kind="energy", value=100.))
        values = {"wall": [1.], "wall(without-sources)": [-99.]}
        self.assertEqual(report_scalar(values, "wall", "flux-heattransfer", sources), -99.)
        self.assertEqual(report_scalar(values, "wall", "flux-heattransfer", {}), 1.)
        for missing in (None, [], [float("inf")]):
            values["wall(without-sources)"] = missing
            with self.assertRaises(ValueError):
                report_scalar(values, "wall", "flux-heattransfer", sources)

    def test_source_integration(self):
        from pyfluent_mcp_compat.fluent242.adapter import integrated_sources

        sources = dict(hot=dict(region="wall", kind="energy", value=dict(value=15., unit="W/m3")),
                       sink=dict(region="wall", kind="energy", value=-3.))
        self.assertEqual(integrated_sources(sources, "energy", {"wall": .5}), dict(hot=7.5, sink=-1.5))
        for volume in (0., float("nan"), None):
            with self.assertRaises(ValueError):
                integrated_sources(sources, "energy", {"wall": volume})
