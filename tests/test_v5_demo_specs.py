"""Offline contracts for the public v4 graphs and their regression evidence."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import h5py

from demo.pyfluent_cases import AERO_INPUTS, CASE_ORDER, benchmark_values, compile_demo_graph, graph_variants
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.fluent242.adapter import empty_nci_walls, periodic_modes, tier1_settings
from scripts.regress_v5_demos import compare


class PublicGraphs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = (*CASE_ORDER, *AERO_INPUTS)
        cls.graphs = {cid[:2]: compile_demo_graph(cid, next(graph_variants(cid))[1]) for cid in cls.cases}

    def test_all_primary_graphs_compile_and_bind_benchmarks(self):
        self.assertEqual(len(self.graphs), 9)
        for cid in self.cases:
            with self.subTest(cid=cid):
                for point, raw in graph_variants(cid):
                    graph = compile_demo_graph(cid, raw)
                    spec = graph["spec"]
                    self.assertEqual(spec["schema_version"], 4)
                    self.assertEqual(spec["source"]["sha256"], "0" * 64)
                    self.assertTrue(benchmark_values(cid, point).keys() <= spec["observations"].keys())
                    self.assertIn("execute", graph["plan"])
                    self.assertTrue(list(tier1_settings(spec)))
                    limits = spec["acceptance"]
                    self.assertEqual(set(graph["conservation_clauses"]),
                                     limits["conservation_tolerances"].keys() | limits["relative_tolerances"].keys())

    def test_isothermal_porous_chain(self):
        graph = self.graphs["05"]
        self.assertEqual(graph["conservation_clauses"], ["mass"])
        spec = graph["spec"]
        self.assertFalse(spec["physics"]["thermal"]["enabled"])
        self.assertEqual(len(spec["boundaries"]), 2)
        self.assertEqual(len(spec["expanded_boundaries"]), 23)
        top = spec["topology"]
        self.assertEqual(len(top["regions"]), 5)
        porous = [r["porous"] for r in top["regions"].values() if "porous" in r]
        self.assertEqual(len(porous), 2)
        for row in porous:
            self.assertTrue(row["laminar_zone"])
            self.assertEqual(row["viscous_resistance_m2"], [1e6, 1e6, 1e3])
            self.assertEqual(row["inertial_resistance_m"], [1e3] * 3)
        self.assertEqual({tuple(f["regions"]) for f in top["interfaces"].values()
                          if f["kind"] == "fluid-continuity" and f["conformal"]},
                         {("fluid_0", "sub_2"), ("sub_2", "fluid_3"), ("fluid_3", "sub_1"), ("sub_1", "fluid_1")})
        self.assertFalse(any("temperature_k" in bc["values"] for bc in spec["expanded_boundaries"].values()))

    def test_default_walls_from_cff_exclude_shadow_pairs_and_interiors(self):
        cid = self.cases[4]
        raw = next(graph_variants(cid))[1]
        with TemporaryDirectory() as root:
            path = Path(root) / "mesh.cas.h5"
            with h5py.File(path, "w") as case:
                topo = case.create_group("meshes/1/faces/zoneTopology")
                topo["name"] = [b"shell;contact;shadow;inner"]
                topo["id"] = [3, 7, 9, 10]
                topo["zoneType"] = [3, 3, 3, 2]
                topo["shadowZoneId"] = [0, 9, 7, 0]
            graph = compile_demo_graph(cid, raw, source_path=path)
        zones = {b["zone"] for b in graph["spec"]["expanded_boundaries"].values()}
        self.assertEqual(zones, {"inlet", "outlet", "shell"})

    def test_only_fully_covered_interface_sides_have_empty_walls(self):
        faces = {"covered": {"zoneType": 24}, "partial": {"zoneType": 24},
                 "partial-non-overlapping": {"zoneType": 3}, "exterior": {"zoneType": 3}}
        self.assertEqual(empty_nci_walls(faces), {"covered-non-overlapping"})

    def test_periodic_readback_requires_unambiguous_angular_flag(self):
        thread = '(39 (7 periodic "side" 1)(\n (angular? . #f)\n))'
        self.assertEqual(periodic_modes([thread]), {7: ("side", "translational")})
        self.assertEqual(periodic_modes([thread.replace("#f", "#t")]), {7: ("side", "rotational")})
        for bad in ([thread, thread], [thread.replace("angular?", "other")]):
            with self.assertRaises(ValueError):
                periodic_modes(bad)

    def test_cht_and_species(self):
        cht = self.graphs["02"]["spec"]
        self.assertEqual(len(cht["expanded_boundaries"]) - len(cht["boundaries"]), 21)
        top = cht["topology"]
        self.assertEqual(len(top["regions"]), 14)
        self.assertEqual(len(top["periodic_pairs"]), 9)
        self.assertEqual({p["kind"] for p in top["periodic_pairs"].values()}, {"translational"})
        self.assertEqual(sum(not f["conformal"] for f in top["interfaces"].values()), 13)
        self.assertEqual(sum(f["conformal"] for f in top["interfaces"].values()), 5)
        spec = self.graphs["04"]["spec"]
        self.assertEqual((spec["source"]["two_dim_space"], spec["source"]["coord_unit"]), ("axisymmetric", "mm"))
        self.assertEqual(spec["physics"]["species"]["reactions"], "eddy-dissipation")
        settings = dict(tier1_settings(spec))
        self.assertEqual(settings[("solution", "methods", "discretization_scheme")],
                         {"k": "second-order-upwind", "epsilon": "second-order-upwind"})
        self.assertEqual(spec["boundaries"]["centerline"]["convert_from_kind"], "symmetry")
        raw = deepcopy(next(graph_variants(self.cases[3]))[1])
        raw["boundaries"]["air_inlet"]["mass_fractions"]["o2"] = .5
        with self.assertRaises(ValueError):
            compile_demo_graph(self.cases[3], raw)

    def test_design_points(self):
        points = dict(graph_variants(self.cases[2]))
        self.assertEqual(set(points), {"base_dp", "dp1_hot"})
        for name, temp, speed in (("base_dp", 300., .5), ("dp1_hot", 500., 1.)):
            values = points[name]["boundaries"]["inlet1"]["values"]
            self.assertEqual((values["temperature_k"], values["velocity_m_s"]), (temp, speed))

    def test_external_and_transient(self):
        half = self.graphs["07"]["spec"]
        self.assertEqual(len(half["resolved_entity_groups"]["ahmed_body"]["resolved_zones"]), 3)
        self.assertEqual(half["boundaries"]["ground"]["values"]["wall_velocity_m_s"], [0., 0., -30.])
        wing = self.graphs["08"]["spec"]
        self.assertEqual(wing["materials"]["air"]["properties"]["viscosity"]["kind"], "sutherland")
        self.assertEqual(wing["physics"]["flow"]["solver"], "pressure-based")
        self.assertEqual(wing["observations"]["cl_airfoil"]["reduction"], "force-coefficient")
        nozzle = self.graphs["09"]["spec"]
        self.assertEqual(nozzle["execution"]["coupling"], "Coupled")
        self.assertEqual(nozzle["execution"]["stages"][1]["steps"], 100)
        self.assertEqual(set(nozzle["execution"]["stages"][1]["residual_targets"]),
                         {"continuity", "energy", "x-velocity", "y-velocity", "z-velocity", "k", "omega"})
        self.assertEqual(nozzle["boundaries"]["outlet"]["values"]["gauge_pressure_pa"]["kind"], "sinusoidal")
        self.assertEqual(nozzle["observations"]["throat_p"]["temporal"], "time-series")

    def test_relative_limits_are_not_absolute(self):
        graph = self.graphs["05"]
        for outflow, expected in ((-.1, MECHANICAL_MAX_VERDICT), (-.099, Verdict.FAIL), (None, Verdict.UNKNOWN)):
            evidence = dict(mass=dict(fluxes=dict(inlet=.1, outlet=outflow)))
            self.assertEqual(audit_v4_conservation(graph, evidence)["overall_verdict"], expected.value)

    def test_missing_element_or_temporal_storage_never_passes(self):
        # Balance every port exactly but omit one element.
        graph = self.graphs["04"]
        fluxes = dict(air_inlet=.9, fuel_inlet=.1, outlet=-1.)
        evidence = {"element-balance": {atom: dict(fluxes=fluxes) for atom in ("C", "H", "O")}}
        check = audit_v4_conservation(graph, evidence)["checks"]["element-balance"]
        self.assertEqual(check["verdict"], Verdict.UNKNOWN.value)
        evidence["element-balance"]["N"] = dict(fluxes=fluxes)
        check = audit_v4_conservation(graph, evidence)["checks"]["element-balance"]
        self.assertEqual(check["verdict"], MECHANICAL_MAX_VERDICT.value)

        graph = self.graphs["09"]
        row = dict(fluxes=dict(inlet=2., outlet=-1.))
        for storage, verdict in ((None, Verdict.UNKNOWN), (0., Verdict.FAIL), (1., MECHANICAL_MAX_VERDICT)):
            if storage is not None:
                row["storage"] = storage
            result = audit_v4_conservation(graph, {"mass-storage": row})
            self.assertEqual(result["checks"]["mass-storage"]["verdict"], verdict.value)

    def test_absolute_and_relative_limits_both_apply(self):
        graph = self.graphs["01"]
        energy = {"fluxes": {"cold_inlet": -10., "hot_inlet": 12., "outlet": 0.,
                             "wall_elbow": 0., "wall_inlet": 0.}}
        check = audit_v4_conservation(graph, {"energy": energy})["checks"]["energy"]
        self.assertLess(check["relative_error"], check["relative_tolerance"])
        self.assertEqual(check["verdict"], Verdict.FAIL.value)

    def test_missing_and_bad_benchmark(self):
        ref = {"speed": ("reference", 10., .1)}
        self.assertFalse(compare(dict(speed=11.), ref)["speed"]["within_limit"])
        with self.assertRaises(ValueError):
            compare(dict(speed=float("nan")), ref)
