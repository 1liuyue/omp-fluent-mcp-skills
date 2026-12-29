"""Consistency checks for the frozen mass-flow scale and compressible pressure inputs."""
from copy import deepcopy
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.jobs.convergence import Convergence
from omp_platform.post.solve_evidence import audit_run_flux, conservation_metrics, transient_conservation_audit
from omp_platform.tx import CaseSpecIR, compile_transaction_plan, reconcile_post_solve
from omp_platform.tx.simulation_spec import normalize_project
from tests.test_wave2_compressible_farfield import _transonic_wing_spec
from tests.test_wave3_multistage_transient import _base_v2_nozzle_spec


def _monitored(*, derived=False, dim=3):
    raw = _transonic_wing_spec()
    raw["solution"]["stages"][0]["monitor"] = {}
    raw["boundaries"]["farfield"]["zone"] = "outer"
    if derived:
        del raw["measurements"], raw["reference_values"]
    if dim == 2:
        raw["source"].update(dimension=2, planar_depth=dict(value=1., unit="m", confirmed=True, origin="unit span"))
    return raw


def _fluxes(net):
    return {"outer": {"mass_flow_kg_s": net, "heat_rate_w": .2},
            **{z: {"heat_rate_w": 0.} for z in ("wing_top", "wing_bottom", "wing_edge")}}


class FarFieldConservation(unittest.TestCase):
    def assert_all_paths(self, raw, net, reference, *, feed=None):
        spec, _ = normalize_project(raw)
        before = deepcopy(spec)
        ir = CaseSpecIR.from_raw(spec)
        plan = compile_transaction_plan(ir, {"solve_spec": True}, registered_source="test.msh.h5")
        settings = next(op.params for op in plan.ops if op.op_type == "configure_flow")
        policy = spec["solution"]["stages"][0]["monitor"]
        if feed is None:
            feed = _fluxes(net)
        for op in plan.ops:
            if op.op_type == "solve_stage":
                for zone, update in op.params.get("boundary_updates", {}).items():
                    settings["conditions"][zone]["gauge_pressure_pa"] = update["gauge_pressure_pa"]
        self.assertEqual(spec, before)
        metrics = conservation_metrics(spec, feed)
        self.assertAlmostEqual(metrics["mass_balance_rel_err"], abs(net) / reference, places=13)
        expected = abs(net) / reference <= spec["tolerances"]["mass_balance_rel_tol"]
        report = reconcile_post_solve(spec, metrics)
        self.assertEqual(report["overall_verdict"], "EVIDENCE-COMPLETE" if expected else "FAIL")
        with patch("omp_platform.post.solve_evidence.verified_solution", return_value=({"fluxes": feed}, {})):
            steady = audit_run_flux(None, spec)
        self.assertAlmostEqual(steady["reference_mass_flux_kg_s"], reference)
        self.assertEqual(steady["overall_verdict"], report["overall_verdict"])
        for tracker in (Convergence.for_settings(policy, settings), Convergence.from_spec(spec, 0)):
            row = tracker.sample(dict.fromkeys(policy["residual_limits"], 1e-9), feed, .25, iteration=10)
            self.assertEqual(row["metrics"], metrics)
            self.assertEqual(row["balanced"], expected)
        transient = transient_conservation_audit(spec, feed, storage_rate_kg_s=0., storage_energy_rate_w=0.)
        self.assertAlmostEqual(transient["reference_mass_flux_kg_s"], reference)
        self.assertEqual(transient["overall_verdict"], report["overall_verdict"])
        self.assertEqual(spec, before)

    def test_explicit_reference_straddles_tolerance_in_both_directions(self):
        for net in (-.225, -.22, 0., .22, .225):
            with self.subTest(net=net):
                self.assert_all_paths(_monitored(), net, 1.0989 * 269. * .7532)

    def test_derived_reference_uses_frozen_length_dimension_and_material(self):
        for dim in (2, 3):
            with self.subTest(dim=dim):
                raw = _monitored(derived=True, dim=dim)
                raw["characteristic_length"].update(value=420., unit="mm")
                raw["materials"]["air"].update(molecular_weight_kg_kmol=40., specific_heat_j_kg_k=540.)
                rt = (8314.462618 / 40.) * 255.56
                u = .8395 * math.sqrt(540. / (540. - 8314.462618 / 40.) * rt)
                area = .42 * 1. if dim == 2 else .42 ** 2
                self.assert_all_paths(raw, -.225, 80600. / rt * u * area)
                self.assert_all_paths(raw, 0., 80600. / rt * u * area)

    def test_stage_pressure_update_keeps_initial_reference_and_snapshot(self):
        raw = _monitored(derived=True)
        raw["reference_values"] = dict(area_m2=.8, velocity_m_s=120.)
        raw["solution"]["stages"][0]["boundary_updates"] = {
            "farfield": {"gauge_pressure": dict(value=40., unit="kPa", origin="test", confirmed=True)}}
        rho = 80600. / ((8314.462618 / 28.966) * 255.56)
        self.assert_all_paths(raw, .12, rho * 120. * .8)

    def test_split_far_field_uses_one_reference_with_signed_net_flow(self):
        raw = _monitored(derived=True)
        raw["reference_values"] = dict(area_m2=.8, density_kg_m3=1.2)
        raw["boundaries"]["other"] = dict(raw["boundaries"]["farfield"], zone="second")
        gas_r = 8314.462618 / 28.966
        speed = .8395 * math.sqrt(1006.43 / (1006.43 - gas_r) * gas_r * 255.56)
        feed = _fluxes(-10.)
        feed["second"] = dict(mass_flow_kg_s=10.25, heat_rate_w=0.)
        self.assert_all_paths(raw, .25, 1.2 * speed * .8, feed=feed)

    def test_ambiguous_freestream_needs_explicit_reference(self):
        raw = _monitored(derived=True)
        raw["boundaries"]["second"] = dict(raw["boundaries"]["farfield"], zone="second", mach_number=.4)
        with self.assertRaisesRegex(ValueError, "reference_values"):
            normalize_project(raw)
        raw["reference_values"] = _monitored()["reference_values"]
        normalize_project(raw)

    def test_missing_material_or_length_never_invents_a_reference(self):
        raw = _monitored(derived=True)
        spec, _ = normalize_project(raw)
        for section, field in (("fluid", "molecular_weight_kg_kmol"), ("fluid", "specific_heat_j_kg_k"),
                               ("operating_point", "characteristic_length_m"), ("source", "dimension")):
            with self.subTest(field=field):
                damaged = deepcopy(spec)
                del damaged[section][field]
                receipt = {"fluxes": _fluxes(0.)}
                with patch("omp_platform.post.solve_evidence.verified_solution", return_value=(receipt, {})):
                    result = audit_run_flux(None, damaged)
                self.assertEqual(result["overall_verdict"], "UNKNOWN")
                self.assertIn(field, result["reason"])
        del raw["materials"]["air"]["molecular_weight_kg_kmol"]
        with self.assertRaisesRegex(ValueError, "molecular_weight_kg_kmol"):
            normalize_project(raw)

    def test_invalid_gas_or_nonfinite_explicit_reference_cannot_fall_back(self):
        raw = _monitored(derived=True)
        raw["materials"]["air"]["specific_heat_j_kg_k"] = 200.
        with self.assertRaisesRegex(ValueError, "specific_heat_j_kg_k"):
            normalize_project(raw)
        spec, _ = normalize_project(_monitored())
        for val in (float("nan"), float("inf"), -1., 0., True):
            with self.subTest(area=val):
                spec["reference_values"]["area_m2"] = val
                with self.assertRaisesRegex(ValueError, "area_m2"):
                    conservation_metrics(spec, _fluxes(.01))

    def test_zero_operating_pressure_requires_positive_absolute_far_field_pressure(self):
        raw = _monitored()
        raw["physics"]["operating_pressure_pa"] = 0.
        raw["boundaries"]["farfield"]["gauge_pressure"].update(value=80.6, unit="kPa")
        self.assert_all_paths(raw, .225, 1.0989 * 269. * .7532)
        for op, gauge_kpa in ((0., 0.), (80600., -80.6), (80600., -81.)):
            with self.subTest(op=op, gauge=gauge_kpa):
                raw["physics"]["operating_pressure_pa"] = op
                raw["boundaries"]["farfield"]["gauge_pressure"]["value"] = gauge_kpa
                with self.assertRaisesRegex(ValueError, "farfield.*positive finite absolute pressure"):
                    normalize_project(raw)

    def test_static_and_time_varying_pressure_bounds(self):
        raw = _base_v2_nozzle_spec()
        normalize_project(raw)
        for role, key in (("inlet", "total_pressure"), ("inlet", "supersonic_initial_gauge_pressure"),
                          ("outlet", "gauge_pressure")):
            with self.subTest(field=key):
                bad = deepcopy(raw)
                bad["boundaries"][role][key] = dict(value=-101.325, unit="kPa", origin="test", confirmed=True)
                with self.assertRaisesRegex(ValueError, role + ".*positive finite absolute pressure"):
                    normalize_project(bad)
        update = raw["solution"]["stages"][1]["boundary_updates"]["outlet"]
        update["gauge_pressure"]["amplitude"] = 80.
        with self.assertRaisesRegex(ValueError, r"stages\[1\].*outlet.*positive finite absolute pressure"):
            normalize_project(raw)


class FarfieldRoundoffTests(unittest.TestCase):
    def setUp(self):
        import h5py
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name) / "case.h5"
        self.data = Path(tmp.name) / "data.h5"
        with h5py.File(self.case, "w") as h:
            mesh = h.create_group("meshes/1")
            mesh.attrs["faceCount"] = 5
            t = mesh.create_group("faces/zoneTopology")
            t["name"] = [b"outer;surface;plane"]
            t["zoneType"] = [9, 3, 7]
            t["minId"], t["maxId"], t["c1"] = [1, 4, 5], [3, 4, 5], [0, 0, 0]
        self.spec = dict(schema_version=2, physics=dict(time_mode="steady"),
                         solution=dict(stages=[dict(monitor=dict(absolute_tol_kg_s=1e-6))]),
                         boundaries={"ff": dict(kind="pressure-far-field"), "body": dict(kind="wall"), "cut": dict(kind="symmetry")},
                         bindings={"ff": dict(zone="outer"), "body": dict(zone="surface"), "cut": dict(zone="plane")},
                         tolerances=dict(mass_balance_rel_tol=.001),
                         reference_values=dict(density_kg_m3=1., velocity_m_s=10., area_m2=1.))
        self.net = 2.**-25
        self.ulp = math.ulp(2.**19 + self.net)
        self.values = [-2.**18, 2.**18, -self.net, 0., 0.]

    def check(self, *, report=None, dtype="f8", ids=True):
        import h5py
        from omp_platform.post.sections import closed_farfield_roundoff, port_flux_check
        with h5py.File(self.data, "w") as h:
            ds = h.create_dataset("results/1/phase-1/faces/SV_FLUX/1", data=self.values, dtype=dtype)
            if ids:
                ds.attrs["minId"], ds.attrs["maxId"] = 1, len(self.values)
        fluxes = {"outer": dict(mass_flow_kg_s=self.net + self.ulp if report is None else report)}
        ports = port_flux_check(self.case, self.data, fluxes)
        result = closed_farfield_roundoff(self.case, self.data, self.spec, ports, fluxes)
        self.assertFalse(ports["outer"]["matches"])
        return result

    def test_one_spacing_is_independently_identified(self):
        proof = self.check()
        self.assertEqual((proof["basis"], proof["delta_kg_s"], proof["other_boundary_faces"]),
                         ("machine_precision_only", proof["gross_ulp_kg_s"], 2))
        self.assertIsNone(self.check(report=math.nextafter(self.net + self.ulp, math.inf)))

    def test_rejects_unsupported_precision_coverage_and_other_boundary_flux(self):
        import numpy as np
        self.assertIsNone(self.check(dtype="f4"))
        self.assertIsNone(self.check(ids=False))
        for bad in (np.nan, 1e-22):
            self.values[-1] = bad
            self.assertIsNone(self.check())
        self.values.pop()
        self.assertIsNone(self.check())

    def test_requires_frozen_steady_reference_and_both_physical_checks(self):
        for target, key, value in (
                (self.spec["physics"], "time_mode", "transient"),
                (self.spec["solution"]["stages"][0]["monitor"], "absolute_tol_kg_s", self.ulp),
                (self.spec["boundaries"]["ff"], "kind", "pressure-outlet"),
                (self.spec["boundaries"]["body"], "kind", "pressure-far-field"),
                (self.spec["reference_values"], "area_m2", None),
                (self.spec["tolerances"], "mass_balance_rel_tol", self.net / 10)):
            original = target[key]
            target[key] = value
            self.assertIsNone(self.check())
            target[key] = original

    def test_rejects_zero_sign_reversal_and_one_way_flow(self):
        self.values[2] = -self.ulp / 4
        self.assertIsNone(self.check(report=-self.ulp / 4))
        self.assertIsNone(self.check(report=0.))
        self.values[0] = 0.
        self.values[2] = 0.
        self.assertIsNone(self.check())
