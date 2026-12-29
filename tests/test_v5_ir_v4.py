"""Offline CaseGraph v4 contracts, through the public compiler and receipt verifier."""
from copy import deepcopy
import json
import unittest

from omp_platform.ir import CaseGraphSpec, compile_case_graph, precheck_case_graph
from omp_platform.spec_identity import verify_identity


def graph():
    return dict(
        schema_version=4, project_slug="offline", title="Internal flow",
        source=dict(kind="mesh", rel_path="inputs/domain.msh", sha256="a" * 64, dimension=3, coord_unit="m"),
        materials=dict(gas=dict(kind="fluid", properties=dict(density=dict(kind="constant", value=1.2)))),
        topology=dict(regions=dict(core=dict(kind="fluid", zone="volume", material="gas"))),
        physics=dict(flow=dict(solver="pressure-based", time_mode="steady", compressible=False,
                               operating_pressure_pa=101325.), thermal=dict(enabled=False)),
        boundaries=dict(
            supply=dict(kind="velocity-inlet", zone="in", direction="normal-scalar", values=dict(velocity=3.)),
            exit=dict(kind="pressure-outlet", zone="out", values=dict(pressure=20.))),
        acceptance={}, characteristic_length=dict(value=10., unit="mm"),
        resources=dict(cores=2, memory_gb=4., wall_time_s=600.), confirmed=True, origin="test",
    )


def conjugate(*, nci=False):
    g = graph()
    g["physics"]["thermal"]["enabled"] = True
    g["materials"]["metal"] = dict(kind="solid", properties=dict(conductivity=dict(kind="constant", value=22.)))
    top = g["topology"]
    top["regions"]["shell"] = dict(kind="solid", zone="housing", material="metal")
    top["interfaces"] = dict(contact=dict(kind="thermal-contact", regions=["core", "shell"],
                                          conformal=not nci, contact_resistance_m2_k_w=.002,
                                          zones=["left", "right"] if nci else ["joint"]))
    if nci:
        top["mesh_interfaces_mode"] = "prepaired-nci"
        top["periodic_pairs"] = dict(sector=dict(kind="rotational", zone="cut", shadow_zone="other",
                                                  axis=[0., 0., 1.], angle_deg=30.))
    return g


INVENTORY = {"in": "velocity-inlet", "out": "pressure-outlet"}
OP = dict(path="solution.controls.expert_factor", value=.8)


class FlowCompatibility(unittest.TestCase):
    density_solvers = ("density-based-implicit", "density-based-explicit")

    def test_density_solver_requires_compressibility(self):
        g = graph()
        g["physics"]["thermal"]["enabled"] = True
        for solver in self.density_solvers:
            g["physics"]["flow"].update(solver=solver, compressible=False)
            with self.subTest(solver=solver), self.assertRaisesRegex(ValueError, "compressible=True"):
                compile_case_graph(g)

    def test_compressible_flow_requires_energy(self):
        g = graph()
        g["materials"]["gas"]["properties"]["density"] = dict(kind="ideal-gas")
        g["physics"]["thermal"]["enabled"] = False
        for solver in ("pressure-based", *self.density_solvers):
            g["physics"]["flow"].update(solver=solver, compressible=True)
            with self.subTest(solver=solver), self.assertRaisesRegex(ValueError, r"thermal\.enabled=True"):
                compile_case_graph(g)

    def test_compressible_density_solver_conserves_mass_and_energy(self):
        g = graph()
        g["materials"]["gas"]["properties"]["density"] = dict(kind="ideal-gas")
        g["physics"]["thermal"]["enabled"] = True
        for solver in self.density_solvers:
            with self.subTest(solver=solver):
                g["physics"]["flow"].update(solver=solver, compressible=True)
                result = compile_case_graph(g)
                self.assertEqual(result["spec"]["physics"]["flow"]["solver"], solver)
                self.assertEqual(set(result["conservation_clauses"]), {"mass", "energy"})


class UniversalGraphs(unittest.TestCase):
    def test_u1_isothermal_reproducible(self):
        g = graph()
        before = deepcopy(g)
        result = compile_case_graph(g)
        self.assertEqual(g, before)
        self.assertEqual(result["conservation_clauses"], ["mass"])
        self.assertEqual(result["mutation_tier"], "tier1_only")
        g["boundaries"] = dict(reversed(g["boundaries"].items()))
        self.assertEqual(json.dumps(compile_case_graph(g)), json.dumps(result))
        verify_identity(json.loads(json.dumps(result)))

    def test_u2_axisymmetric_combustion(self):
        g = graph()
        g["source"].update(dimension=2, two_dim_space="axisymmetric")
        g["boundaries"]["center"] = dict(kind="axis", zone="line")
        g["physics"].update(thermal=dict(enabled=True), species=dict(enabled=True, reactions="finite-rate"))
        result = compile_case_graph(g)
        self.assertEqual(set(result["conservation_clauses"]), {"mass", "energy", "element-balance"})
        self.assertNotIn("integral_scale", result["spec"]["source"])

    def test_u3_depth_si_and_quantity(self):
        g = graph()
        source = g["source"]
        source.update(dimension=2, two_dim_space="planar", planar_depth_m=.25, reference_depth_m=1.)
        si = compile_case_graph(g)
        self.assertEqual(si["spec"]["source"]["integral_scale"], .25)
        del source["planar_depth_m"]
        source["planar_depth"] = dict(value=250., unit="mm")
        self.assertEqual(compile_case_graph(g)["physical_sha256"], si["physical_sha256"])
        for change in (dict(reference_depth_m=0.), dict(planar_depth_m=.5), dict(dimension=3),
                       dict(two_dim_space="axisymmetric"), dict(reference_depth_m=None)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_case_graph(dict(g, source=dict(source, **change)))

    def test_u4_conformal_heat_transfer(self):
        result = compile_case_graph(conjugate())
        self.assertIn("interface-heat-balance", result["conservation_clauses"])
        self.assertIn("energy", result["conservation_clauses"])

    def test_u5_prepaired_nci_and_periodic_normalization(self):
        g = conjugate(nci=True)
        zones = dict(INVENTORY, left="interface", right="interface", cut="periodic")
        zones["cut-shadow"] = "periodic-shadow"
        result = compile_case_graph(g, discovered_zones=zones)
        top = result["spec"]["topology"]
        self.assertEqual(top["mesh_interfaces_mode"], "prepaired-nci")
        self.assertEqual(top["periodic_pairs"]["sector"]["shadow_zone"], "cut-shadow")
        verify_identity(result)

    def test_u6_conduction(self):
        g = conjugate()
        g["topology"] = dict(regions=dict(shell=g["topology"]["regions"]["shell"]))
        g["boundaries"] = dict(hot=dict(kind="wall", zone="hot", values=dict(temperature_k=360.)))
        g["physics"]["flow"]["solver"] = "none"
        self.assertEqual(compile_case_graph(g)["conservation_clauses"], ["energy"])
        g["physics"]["thermal"]["enabled"] = False
        with self.assertRaises(ValueError):
            compile_case_graph(g)

    def test_u7_isothermal_porous_mrf(self):
        g = graph()
        g["topology"]["regions"]["rotor"] = dict(
            kind="fluid", zone="moving", material="gas",
            porous=dict(viscous_resistance_m2=[1., 2., 3.], inertial_resistance_m=[4., 5., 6.],
                        principal_axes=[[1., 0., 0.]], laminar_zone=True),
            motion=dict(kind="mrf", axis=[0., 0., 1.], angular_speed_rad_s=200.))
        g["topology"]["interfaces"] = dict(join=dict(kind="fluid-continuity", conformal=True,
                                                      regions=["rotor", "core"], zones=["middle"]))
        result = compile_case_graph(g)
        self.assertEqual(result["conservation_clauses"], ["mass"])
        self.assertNotIn("energy", str(result["plan"]))
        self.assertFalse(result["spec"]["physics"]["thermal"]["enabled"])

    def test_transient_phase_transfer_and_storage(self):
        g = graph()
        g["physics"]["flow"]["time_mode"] = "transient"
        g["physics"]["thermal"]["enabled"] = True
        g["topology"]["regions"]["core"]["motion"] = dict(kind="dynamic")
        g["materials"]["liquid"] = dict(kind="fluid", properties=dict(density=dict(kind="constant", value=990.)))
        g["physics"]["multiphase"] = dict(model="vof", phases=["gas", "liquid"],
                                            interactions=[dict(kind="lee", primary="liquid", secondary="gas")])
        clauses = compile_case_graph(g)["conservation_clauses"]
        for clause in ("phase-mass:liquid", "phase-mass:gas", "interphase-mass-transfer",
                       "ale-mass-storage", "ale-energy-storage"):
            self.assertIn(clause, clauses)

    def test_coupled_particles_radiation_and_extensions(self):
        g = graph()
        g["materials"]["dust"] = dict(kind="particle", properties=dict(density=dict(kind="constant", value=900.)))
        injection = dict(material="dust", boundary="supply", mass_flow_kg_s=.1,
                         diameter_m=.0001, velocity_m_s=[3., 0., 0.])
        g["physics"].update(thermal=dict(enabled=True), radiation="do",
                            dpm=dict(enabled=True, coupling="two-way", injections=[injection]))
        g["native_settings_ops"] = [OP]
        g["udf_extensions"] = [dict(rel_path="inputs/udf/heat.c", sha256="d"*64,
                                    hooks=dict(heating="DEFINE_SOURCE"))]
        g["sources"] = dict(load=dict(kind="energy", region="core", value=dict(kind="udf", hook="heating")))
        result = compile_case_graph(g)
        self.assertEqual(result["mutation_tier"], "tier3_udf")
        self.assertEqual(set(result["conservation_clauses"]),
                         {"mass", "particle-mass", "energy", "radiative-heat-balance"})
        plan = result["plan"]
        self.assertLess(plan.index("require_udf_audit"), plan.index("apply_tier1"))
        self.assertLess(plan.index("require_api_tree"), plan.index("apply_tier2"))
        self.assertLess(plan.index("apply_tier2"), plan.index("readback_tier1_and_tier2"))
        injection["boundary"] = "missing"
        with self.assertRaisesRegex(ValueError, "injection"):
            compile_case_graph(g)


class FreezeRules(unittest.TestCase):
    def setUp(self):
        self.g = graph()
        self.g["boundary_defaults"] = dict(wall=dict(kind="wall"), symmetry=dict(kind="symmetry"))

    def test_exact_expansion_and_group_resolution(self):
        zones = dict(INVENTORY, w2="wall", mirror="symmetry", w1="wall")
        self.g["topology"]["entity_groups"] = dict(
            walls=dict(pattern="w*"), ordered=dict(zones=["w2", "w1", "w1"]),
            scoped=dict(region="core", zone_type="wall"))
        checked = precheck_case_graph(CaseGraphSpec.model_validate(self.g), discovered_zones=zones)
        self.assertEqual(len(checked.expanded_boundaries), 5)
        frozen = compile_case_graph(self.g, discovered_zones=zones)["spec"]
        self.assertEqual({v["zone"]: v["kind"] for v in frozen["expanded_boundaries"].values()}, zones)
        for role in ("walls", "ordered", "scoped"):
            self.assertEqual(frozen["resolved_entity_groups"][role]["resolved_zones"], ["w1", "w2"])

    def test_no_default_for_other_topology(self):
        for kind in ("velocity-inlet", "pressure-outlet", "interface", "mass-flow-inlet", "pressure-inlet",
                     "outflow", "pressure-far-field", "axis", "fan", "porous-jump"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "uncovered_zone"):
                compile_case_graph(self.g, discovered_zones=dict(INVENTORY, omitted=kind))
        with self.assertRaises(ValueError):
            compile_case_graph(self.g)
        with self.assertRaisesRegex(ValueError, "zoneType"):
            compile_case_graph(self.g, discovered_zones={"in": "wall", "out": "pressure-outlet"})
        with self.assertRaisesRegex(ValueError, "discovered_zones"):
            compile_case_graph(self.g, discovered_zones={**INVENTORY, " trim ": "wall"})
        for bad in (dict(wall=dict(kind="symmetry")), dict(axis=dict(kind="axis"))):
            with self.assertRaises(ValueError):
                compile_case_graph(dict(self.g, boundary_defaults=bad), discovered_zones=INVENTORY)

    def test_default_mesh_rename_and_value_tamper(self):
        before = compile_case_graph(self.g, discovered_zones=dict(INVENTORY, outer="wall"))
        after = compile_case_graph(self.g, discovered_zones=dict(INVENTORY, casing="wall"))
        self.assertEqual(before["physical_sha256"], after["physical_sha256"])
        self.assertNotEqual(before["binding_sha256"], after["binding_sha256"])
        verify_identity(after)
        wall = next(b for b in after["spec"]["expanded_boundaries"].values() if b["kind"] == "wall")
        wall["values"]["roughness_m"] = .001
        with self.assertRaisesRegex(ValueError, "physical digest"):
            verify_identity(after)

    def test_observation_order_and_cycle(self):
        g = graph()
        op = dict(target=dict(kind="boundary", role="exit"), field=dict(kind="standard", name="pressure"),
                  reduction="area-average", monitor_tol=.01)
        g["observations"] = dict(base=op, delta=dict(op, depends_on=["base"], monitor_tol=None,
                                                     reference_target=dict(kind="boundary", role="supply")))
        result = compile_case_graph(g)
        self.assertEqual(result["monitors"], ["base"])
        self.assertLess(result["plan"].index("observe:base"), result["plan"].index("observe:delta"))
        op["depends_on"] = ["delta"]
        with self.assertRaises(ValueError):
            compile_case_graph(g)


class SecurityAndLaws(unittest.TestCase):
    def test_no_shadowing(self):
        for path in ("setup.models.energy.enabled", "setup.models", "setup.models.viscous.model",
                     "setup.boundary_conditions.wall", "setup.materials", "setup.general.solver.type",
                     "setup.models.species", "setup.models.multiphase", "setup.models.radiation", "setup.models.dpm"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "shadowed_by_tier1_primitive"):
                compile_case_graph(dict(graph(), native_settings_ops=[dict(OP, path=path)]))

    def test_absolute_blacklist_in_solver_and_meshing(self):
        for path in ("file.read", "parallel.cores", "solution.run_calculation.steps",
                     "results.graphics.picture.save", "setup.tui_arg", "setup.scheme", "setup.pre_command",
                     "x.file_name", "x.directory", "x.load_UDF", "setup..models", "file", "file/read",
                     "settings.file.write"):
            op = dict(OP, path=path)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "forbidden_tier2_path"):
                compile_case_graph(dict(graph(), native_settings_ops=[op]))
            mesh = dict(backend="fluent-ftm", domain_extraction="dirty_cad_wrap",
                        native_meshing_ops=[dict(op, stage="wrap")])
            with self.subTest(mesh=path), self.assertRaisesRegex(ValueError, "forbidden_tier2_path"):
                compile_case_graph(dict(graph(), mesh_intent=mesh))

    def test_extension_is_explicit_and_requires_readback(self):
        result = compile_case_graph(dict(graph(), native_settings_ops=[OP]))
        self.assertEqual(result["mutation_tier"], "tier2_extended")
        plan = result["plan"]
        self.assertLess(plan.index("apply_tier1"), plan.index("apply_tier2"))
        self.assertLess(plan.index("apply_tier2"), plan.index("readback_tier1_and_tier2"))

    def test_udf_source_and_typed_hook_closure(self):
        g = graph()
        source = dict(rel_path="inputs/udf/laws.c", sha256="b" * 64, hooks=dict(rho="DEFINE_PROPERTY"))
        g["udf_extensions"] = [source]
        g["materials"]["gas"]["properties"]["density"] = dict(kind="udf", hook="rho")
        self.assertEqual(compile_case_graph(g)["mutation_tier"], "tier3_udf")
        for path in ("bad.dll", "bad.so", "bad.DLL", "../bad.c", "bad.dll:alt.c"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                compile_case_graph(dict(g, udf_extensions=[dict(source, rel_path=path)]))
        g["boundaries"]["supply"]["values"]["velocity"] = [dict(kind="udf", hook="rho"), 1., 2.]
        with self.assertRaisesRegex(ValueError, "DEFINE_PROFILE"):
            compile_case_graph(g)
        source["hooks"].clear()
        with self.assertRaises(ValueError):
            compile_case_graph(g)

    def test_table_is_closed_interval_without_extrapolation(self):
        g = graph()
        g["physics"]["thermal"]["enabled"] = True
        points = [dict(temperature_k=290., value=1.1), dict(temperature_k=320., value=1.)]
        g["materials"]["gas"]["properties"]["density"] = dict(kind="piecewise-linear", points=points)
        values = g["boundaries"]["supply"]["values"]
        for temp in (290., 320., dict(value=20., unit="degC")):
            values["temperature_k"] = temp
            compile_case_graph(g)
        for temp in (289., 321., dict(kind="sinusoidal", offset=300., amplitude=12., frequency_hz=1.)):
            values["temperature_k"] = temp
            with self.assertRaisesRegex(ValueError, "outside"):
                compile_case_graph(g)
        values["temperature_k"] = 290.
        for end in (290., 280.):
            points[-1]["temperature_k"] = end
            with self.assertRaisesRegex(ValueError, "strictly increase"):
                compile_case_graph(g)

    def test_boussinesq(self):
        g = graph()
        g["materials"]["gas"]["properties"]["density"] = dict(
            kind="boussinesq", reference_density_kg_m3=1., thermal_expansion_1_k=.003, operating_temperature_k=300.)
        for thermal, gravity in ((True, None), (True, [0., 0., 0.]), (False, [0., -9.81, 0.])):
            g["physics"]["thermal"]["enabled"] = thermal
            g["physics"]["flow"]["gravity_m_s2"] = gravity
            with self.assertRaisesRegex(ValueError, "boussinesq"):
                compile_case_graph(g)
        g["physics"]["thermal"]["enabled"] = True
        compile_case_graph(g)

    def test_restart_and_strict_inputs(self):
        g = graph()
        for bad in (dict(kind="case_data", data_rel_path="f.dat"), dict(kind="case", coord_unit="mm"),
                    dict(data_sha256="a"*64), dict(allowed_transitions=[]), dict(dimension=2)):
            with self.subTest(source=bad), self.assertRaises(ValueError):
                compile_case_graph(dict(g, source=dict(g["source"], **bad)))
        g["source"].update(kind="case_data", data_rel_path="f.dat", data_sha256="f"*64,
                           allowed_transitions=["steady_to_transient"])
        compile_case_graph(g)
        g["source"]["allowed_transitions"] *= 2
        with self.assertRaises(ValueError):
            compile_case_graph(g)
        for bad in (dict(confirmed=1), dict(unknown=True), dict(schema_version=3), dict(schema_version=4.0)):
            with self.assertRaises(ValueError):
                compile_case_graph(dict(graph(), **bad))
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValueError):
                CaseGraphSpec.model_validate(dict(graph(), native_settings_ops=[dict(OP, value=value)]))

    def test_expressions_and_binding_closure(self):
        g = graph()
        g["boundaries"]["supply"]["values"]["velocity"] = dict(kind="expression", name="speed")
        with self.assertRaises(ValueError):
            compile_case_graph(g)
        for text in ("x;quit", "eval(x)", "sin(x", "([)]", "x\nexit", "x.__class__", "rp-var(x)", "ti-menu(x)"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                compile_case_graph(dict(g, named_expressions=dict(speed=dict(expression=text))))
        g["named_expressions"] = dict(speed=dict(expression="2 + sin(t)"))
        compile_case_graph(g)
        for material in ("missing", "metal"):
            g = conjugate()
            g["topology"]["regions"]["core"]["material"] = material
            with self.assertRaises(ValueError):
                compile_case_graph(g)


class GraphIdentity(unittest.TestCase):
    def test_physics_and_nonphysical_edits(self):
        g = graph()
        before = compile_case_graph(g)["physical_sha256"]
        g.update(title="Renamed", figures=[dict(macro="contour")])
        self.assertEqual(compile_case_graph(g)["physical_sha256"], before)
        self.assertNotEqual(compile_case_graph(dict(g, native_settings_ops=[OP]))["physical_sha256"], before)
        g["boundaries"]["supply"]["values"]["velocity"] = 4.
        self.assertNotEqual(compile_case_graph(g)["physical_sha256"], before)

    def test_binding_only_and_receipt_tampering(self):
        g = conjugate(nci=True)
        result = compile_case_graph(g)
        verify_identity(result)
        for path in (("topology", "regions", "core", "zone"), ("boundaries", "supply", "zone"),
                     ("topology", "interfaces", "contact", "zones", 1),
                     ("topology", "periodic_pairs", "sector", "zone"),
                     ("topology", "periodic_pairs", "sector", "shadow_zone")):
            changed = deepcopy(g)
            target = changed
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = "renamed"
            after = compile_case_graph(changed)
            self.assertNotEqual(after["binding_sha256"], result["binding_sha256"])
            self.assertEqual(after["physical_sha256"], result["physical_sha256"])
        for key in ("binding_sha256", "physical_sha256", "physical_projection_version"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_identity(dict(result, **{key: "0" * 64}))
            altered = deepcopy(result)
            del altered[key]
            with self.assertRaises(ValueError):
                verify_identity(altered)
