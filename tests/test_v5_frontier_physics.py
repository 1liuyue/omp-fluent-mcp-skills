"""D1-01..26: public offline compilation, cold readback and balance contracts."""
from copy import deepcopy
from dataclasses import replace
from math import inf, nan
import unittest

from omp_platform.physics.frontier_plugins import (
    FrontierPhysicsRegistry, SchemaPlugin, Stage, Turbulence,
    compile_frontier_physics, verify_frontier_cold_reload,
)
from omp_platform.post.frontier_conservation import Tolerance, audit_frontier_conservation
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


CONTEXT = dict(materials=["liquid", "vapor", "particle"], regions=["rotor"],
               boundaries={"feed": "inlet", "catalyst": "wall", "joint": "interface"},
               solver="pressure-based", time_mode="transient", thermal=True, dimension=3)
CAPABILITIES = frozenset("""
    multiphase vof mixture eulerian drag constant csf lee cavitation schiller-naumann
    dpm one-way two-way turbulence les-smagorinsky les-wale les-wmles des sbes rsm transition-sst
    motion sliding dynamic 6dof non-newtonian power-law carreau herschel-bulkley real-gas
    peng-robinson chemkin surface_reactions
""".split())
TOLERANCES = {kind: Tolerance(1e-8, 1e-7, 1e-6) for kind in (
    "phase_mass", "interphase_transfer", "dpm_exchange", "dpm_momentum", "ale_storage",
    "geometric_conservation", "element_balance", "surface_site_balance", "surface_exchange")}
PAIR = dict(primary="liquid", secondary="vapor")
TRANSFER = dict(PAIR, kind="lee", parameters={"frequency": 10.})
PHASES = dict(model="vof", fractions=dict(liquid=.3, vapor=.7))
INJECTION = dict(material="particle", boundary="feed", diameter_m=.001, mass_flow_kg_s=.5,
                 velocity_m_s=[1., 0., 0.], evaporating=True)
DPM = dict(coupling="two-way", injections=[INJECTION])
TURBULENCE = dict(model="sbes", wall_treatment="wall-resolved", y_plus=1.)
DYNAMIC = dict(model="dynamic", region="rotor")
RIGID = dict(model="6dof", region="rotor", mass=1., inertia=[[2, 1, 0], [1, 2, 0], [0, 0, 2]])
SLIDING = dict(model="sliding", region="rotor", interface="joint")
GAS = dict(material="vapor", eos="peng-robinson", fractions={"A": .2, "B": .8},
           pressure_range_pa=[1e4, 1e6], temperature_range_k=[250., 500.],
           pressure_pa=1e5, temperature_k=300.)
REACTION = dict(H2=-2., O2=-1., H2O=2.)
CHEM = dict(fractions=dict(H2=.1, O2=.9, H2O=0.),
            atoms={"H2": {"H": 2}, "O2": {"O": 2}, "H2O": {"H": 2, "O": 1}},
            reactions=[REACTION])
SURFACE = dict(wall="catalyst", site_density=.1, coverages={"free": .7, "H*": .3},
               reactions=[{"H2": -1., "free": -2., "H*": 2.}])
CATALYTIC = dict(CHEM, atoms={**CHEM["atoms"], "free": {}, "H*": {"H": 1}}, surface_reactions=SURFACE)


def compile_case(*, context=CONTEXT, capabilities=CAPABILITIES, registry=None, **modules):
    return compile_frontier_physics(context, modules, capabilities=capabilities, registry=registry)


def snapshot(**paths):
    """An adapter response including explicitly disabled paths."""
    values = dict.fromkeys(("materials.viscosity", "materials.eos", "models.multiphase", "models.species",
                            "models.chemkin", "models.surface_reactions", "models.turbulence",
                            "models.motion", "models.dpm", "coupling.dpm"), False)
    values["flow"] = {k: v for k, v in CONTEXT.items() if k != "materials"}
    values["materials.names"] = CONTEXT["materials"]
    return deepcopy({**values, **paths})


def measured(data):
    return {"window": [0., 1.], "data": data}


def audit(plan, **rows):
    return audit_frontier_conservation(plan, {name: measured(data) for name, data in rows.items()}, TOLERANCES)


class MultiphaseTests(unittest.TestCase):
    def test_01_to_05_fractions_never_normalized(self):
        plan = compile_case(multiphase=PHASES)
        self.assertEqual(plan.assertions["models.multiphase"]["fractions"], {"liquid": .3, "vapor": .7})
        for a, b, reason in [(.3, .6, "SUM"), (.7, .5, "SUM"), (-.1, 1.1, "RANGE"), (nan, .7, "RANGE"),
                             (inf, 0., "RANGE"), (True, 0., "RANGE"), (.3, .70000002, "SUM")]:
            with self.subTest(a=a, b=b), self.assertRaisesRegex(ValueError, "PHASE_FRACTION_" + reason):
                compile_case(multiphase=dict(PHASES, fractions=dict(liquid=a, vapor=b)))

    def test_06_transfer_and_individual_phase_mass(self):
        for kind in ("lee", "cavitation"):
            settings = dict(PHASES, interactions=[dict(TRANSFER, kind=kind)])
            plan = compile_case(multiphase=settings)
            observed = snapshot(**{"models.multiphase": settings})
            self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], MECHANICAL_MAX_VERDICT)
            observed["models.multiphase"]["interactions"][0]["secondary"] = "liquid"
            self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], Verdict.FAIL)
            rates = {"liquid": -1., "vapor": 1.}
            phases = dict(liquid=dict(storage_rate=-2., net_outflow=2., source=1.),
                          vapor=dict(storage_rate=1., net_outflow=0., source=0.))
            rows = dict(phase_mass=phases, interphase_transfer=[rates])
            self.assertIs(audit(plan, **rows)["overall_verdict"], MECHANICAL_MAX_VERDICT)
            incomplete = dict(phase_mass=measured(phases), interphase_transfer={"data": [rates]})
            checks = audit_frontier_conservation(plan, incomplete, TOLERANCES)["checks"]
            self.assertIs(checks["phase_mass"]["verdict"], Verdict.UNKNOWN)
            phases["liquid"]["source"] = 0.
            self.assertIs(audit(plan, **rows)["checks"]["phase_mass"]["verdict"], Verdict.FAIL)
            rates["vapor"] = .9
            check = audit(plan, **rows)["checks"]["interphase_transfer"]
            self.assertIs(check["verdict"], Verdict.FAIL)
            self.assertIn("INTERPHASE_MASS_IMBALANCE", check["reasons"])
            del rates["vapor"]
            self.assertIs(audit(plan, **rows)["overall_verdict"], Verdict.UNKNOWN)

    def test_07_08_interactions(self):
        for model, item, code in [
            ("vof", dict(PAIR, kind="csf"), "SURFACE_TENSION_REQUIRED"),
            ("mixture", dict(PAIR, kind="drag", model="constant"), "DRAG_PARAMETER_REQUIRED"),
            ("eulerian", dict(PAIR, kind="drag", model="constant"), "DRAG_PARAMETER_REQUIRED"),
        ]:
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, code):
                compile_case(multiphase=dict(PHASES, model=model, interactions=[item]))
            compile_case(multiphase=dict(PHASES, model=model, interactions=[dict(item, coefficient=.1)]))
        for item in [dict(TRANSFER, primary="vapor"), dict(TRANSFER, secondary="missing")]:
            with self.assertRaisesRegex(ValueError, "INVALID_PHASE_PAIR"):
                compile_case(multiphase=dict(PHASES, interactions=[item]))
        with self.assertRaisesRegex(ValueError, "MODEL_CONFLICT"):
            compile_case(multiphase=dict(PHASES, interactions=[TRANSFER, dict(TRANSFER, kind="cavitation")]))


class ParticleTests(unittest.TestCase):
    def setUp(self):
        self.plan = compile_case(dpm=DPM)
        self.row = dict(injected=.5, escaped=.2, trapped=.1, storage_change=.1,
                        particle_mass_exchange=-.1, continuous_mass_exchange=.1,
                        particle_impulse=[-1., 0., 0.], continuous_impulse=[1., 0., 0.])

    def test_09_two_way_mass_and_impulse(self):
        self.assertIs(audit(self.plan, dpm_exchange=self.row)["overall_verdict"], MECHANICAL_MAX_VERDICT)
        for key, value, reason in [("continuous_impulse", [0., 1., 0.], "DPM_MOMENTUM_IMBALANCE"),
                                   ("continuous_mass_exchange", .2, "DPM_MASS_IMBALANCE"),
                                   ("escaped", 0., "DPM_PARTICLE_MASS_IMBALANCE")]:
            result = audit(self.plan, dpm_exchange={**self.row, key: value})
            self.assertIs(result["overall_verdict"], Verdict.FAIL)
            self.assertIn(reason, result["checks"]["dpm_exchange"]["reasons"])

    def test_10_11_missing_sources(self):
        missing = audit(self.plan)["checks"]["dpm_exchange"]
        self.assertIs(missing["verdict"], Verdict.UNKNOWN)
        self.assertCountEqual(missing["reasons"], ["DPM_MOMENTUM_AUDIT_MISSING", "DPM_MASS_AUDIT_MISSING"])
        for key, reason in [("continuous_impulse", "DPM_MOMENTUM_AUDIT_MISSING"),
                            ("continuous_mass_exchange", "DPM_MASS_AUDIT_MISSING")]:
            row = self.row.copy()
            del row[key]
            result = audit(self.plan, dpm_exchange=row)
            self.assertIs(result["overall_verdict"], Verdict.UNKNOWN)
            self.assertIn(reason, result["checks"]["dpm_exchange"]["reasons"])
        plan = compile_case(dpm=dict(DPM, coupling="one-way"))
        row = {k: v for k, v in self.row.items() if not k.endswith("impulse")}
        self.assertIs(audit(plan, dpm_exchange=row)["overall_verdict"], MECHANICAL_MAX_VERDICT)
        del row["continuous_mass_exchange"]
        self.assertIs(audit(plan, dpm_exchange=row)["overall_verdict"], Verdict.UNKNOWN)

    def test_12_13_invalid_injections(self):
        for key, reason in [("diameter_m", "DPM_INVALID_DIAMETER"), ("mass_flow_kg_s", "DPM_INVALID_FLOW_RATE")]:
            for value in (0., -1., nan, inf, False):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, reason):
                    compile_case(dpm=dict(DPM, injections=[{**INJECTION, key: value}]))

    def test_dry_two_way_also_requires_continuous_mass_evidence(self):
        dry = dict(DPM, injections=[dict(INJECTION, evaporating=False)])
        plan = compile_case(dpm=dry)
        del self.row["continuous_mass_exchange"]
        result = audit(plan, dpm_exchange=self.row)
        self.assertIs(result["overall_verdict"], Verdict.UNKNOWN)
        self.assertIn("DPM_MASS_AUDIT_MISSING", result["checks"]["dpm_exchange"]["reasons"])


class FlowTests(unittest.TestCase):
    def test_14_to_18_turbulence(self):
        for model in ("les-smagorinsky", "les-wale", "les-wmles", "des", "sbes", "rsm", "transition-sst"):
            with self.subTest(model=model):
                settings = dict(TURBULENCE, model=model)
                if model == "les-wmles":
                    settings.update(wall_treatment="wall-function", y_plus=80.)
                if model not in ("rsm", "transition-sst"):
                    with self.assertRaisesRegex(ValueError, "UNSTEADY_MODEL_REQUIRED"):
                        compile_case(context=dict(CONTEXT, time_mode="steady"), turbulence=settings)
                plan = compile_case(turbulence=settings)
                readback = snapshot(**{"models.turbulence": settings})
                self.assertIs(verify_frontier_cold_reload(plan, readback)["verdict"], MECHANICAL_MAX_VERDICT)
                with self.assertRaisesRegex(ValueError, "WALL_MESH_INCOMPATIBLE"):
                    compile_case(turbulence=dict(settings, y_plus=1. if model == "les-wmles" else 80.))

    def test_19_20_motion(self):
        for settings in (SLIDING, DYNAMIC, RIGID):
            reason = "SLIDING_REQUIRES_TRANSIENT" if settings == SLIDING else "DYNAMIC_REQUIRES_TRANSIENT"
            with self.assertRaisesRegex(ValueError, reason):
                compile_case(context=dict(CONTEXT, time_mode="steady"), motion=settings)
            compile_case(motion=settings)
        for change in [dict(mass=0.), dict(mass=inf), dict(inertia=[[1, 2, 0], [2, 1, 0], [0, 0, 1]]),
                       dict(inertia=[[1, 1, 0], [0, 1, 0], [0, 0, 1]]), dict(inertia=[[1]])]:
            with self.assertRaisesRegex(ValueError, "INVALID_RIGID_BODY_PROPERTIES"):
                compile_case(motion=dict(RIGID, **change))

    def test_21_to_23_ale_and_gcl(self):
        plan = compile_case(motion=DYNAMIC)
        ale = dict(ale_net_outflow=-2., source=0.)
        gcl = dict(volume_rate=.5, swept_volume_flux=.5)
        rows = dict(ale_storage=ale, geometric_conservation=gcl)
        missing = audit(plan, **rows)
        self.assertIs(missing["overall_verdict"], Verdict.UNKNOWN)
        self.assertIn("ALE_STORAGE_MISSING", missing["checks"]["ale_storage"]["reasons"])
        self.assertIn("ALE_STORAGE_MISSING", audit(plan)["checks"]["ale_storage"]["reasons"])
        ale["storage_rate"] = 2.
        self.assertIs(audit(plan, **rows)["overall_verdict"], MECHANICAL_MAX_VERDICT)
        gcl["swept_volume_flux"] = -.5
        self.assertIs(audit(plan, **rows)["checks"]["geometric_conservation"]["verdict"], Verdict.FAIL)

    def test_common_window_and_absolute_plus_relative_floor(self):
        plan = compile_case(motion=DYNAMIC)
        evidence = dict(ale_storage=measured(dict(ale_net_outflow=-2., storage_rate=2.5, source=0.)),
                        geometric_conservation=measured(dict(volume_rate=.5, swept_volume_flux=.5)))
        tolerances = dict(TOLERANCES, ale_storage=Tolerance(.1, .1, 4.))
        result = audit_frontier_conservation(plan, evidence, tolerances)
        self.assertIs(result["overall_verdict"], MECHANICAL_MAX_VERDICT)
        self.assertEqual(result["checks"]["ale_storage"]["limits"]["ale_storage"], .5)
        evidence["ale_storage"]["data"]["storage_rate"] = 2.51
        self.assertIs(audit_frontier_conservation(plan, evidence, tolerances)["overall_verdict"], Verdict.FAIL)
        evidence["ale_storage"]["window"] = [1., 2.]
        self.assertIs(audit_frontier_conservation(plan, evidence, tolerances)["overall_verdict"], Verdict.UNKNOWN)
        evidence["ale_storage"]["window"] = [0., 1.]
        for value in (nan, inf, None, True):
            evidence["ale_storage"]["data"]["source"] = value
            self.assertIs(audit_frontier_conservation(plan, evidence, tolerances)["overall_verdict"], Verdict.UNKNOWN)
        self.assertIs(audit(compile_case())["overall_verdict"], Verdict.NOT_APPLICABLE)



class MaterialTests(unittest.TestCase):
    def test_24_constitutive_laws_and_eos(self):
        for model, params in [
            ("power-law", dict(consistency=.2, index=.7)),
            ("herschel-bulkley", dict(consistency=.2, index=.7, yield_stress=1.)),
            ("carreau", dict(mu_zero=2., mu_inf=.1, time_constant=1., index=.8)),
        ]:
            law = dict(model=model, material="liquid", parameters=params,
                       shear_rate_range=[.1, 100.], viscosity_bounds=[.01, 10.])
            compile_case(**{"non-newtonian": law})
            for change in (dict(parameters=dict(params, index=0.)), dict(parameters={}),
                           dict(shear_rate_range=[1., 1.]), dict(viscosity_bounds=[3., 2.])):
                with self.assertRaises(ValueError):
                    compile_case(**{"non-newtonian": dict(law, **change)})
        compile_case(**{"real-gas": GAS})
        for change in (dict(eos="ideal-gas"), dict(pressure_pa=1e7), dict(temperature_k=200.),
                       dict(fractions={"A": .9}), dict(pressure_range_pa=[1e5, 1e4])):
            with self.assertRaises(ValueError):
                compile_case(**{"real-gas": dict(GAS, **change)})

    def test_25_stoichiometry_and_fractions(self):
        compile_case(chemkin=CHEM)
        with self.assertRaisesRegex(ValueError, "REACTION_ELEMENT_IMBALANCE"):
            compile_case(chemkin=dict(CHEM, reactions=[dict(H2=-1., O2=-1., H2O=1.)]))
        for a, b, reason in [(-.1, 1.1, "RANGE"), (nan, .5, "RANGE"), (.1, inf, "RANGE"),
                             (.1, .8, "SUM"), (.6, .5, "SUM")]:
            with self.assertRaisesRegex(ValueError, "SPECIES_FRACTION_" + reason):
                compile_case(chemkin=dict(CHEM, fractions=dict(H2=a, O2=b, H2O=0.)))

    def test_26_surface_and_element_balance(self):
        for change in (dict(wall="feed"), dict(site_density=0.), dict(coverages={"free": .1, "H*": .8}),
                       dict(reactions=[{"H2": -1., "H*": 1.}])):
            with self.assertRaises(ValueError):
                compile_case(chemkin=dict(CATALYTIC, surface_reactions=dict(SURFACE, **change)))
        plan = compile_case(chemkin=CATALYTIC)
        atoms = {e: dict(inlet=4., outlet=2., wall_deposition=1., source=1., storage_rate=2.)
                 for e in ("H", "O")}
        surface = dict(coverages={"free": .7, "H*": .3}, exchange={
            "H": dict(gas=-1., solid=1.), "O": dict(gas=-1., solid=1.)})
        rows = dict(element_balance=atoms, surface_site_balance=surface)
        self.assertIs(audit(plan, **rows)["overall_verdict"], MECHANICAL_MAX_VERDICT)
        surface["exchange"]["H"]["solid"] = .9
        self.assertIs(audit(plan, **rows)["overall_verdict"], Verdict.FAIL)
        surface["exchange"]["H"]["solid"] = 1.
        surface["coverages"]["free"] = .6
        self.assertIs(audit(plan, **rows)["overall_verdict"], Verdict.FAIL)
        surface["coverages"]["free"] = .7
        atoms["H"]["wall_deposition"] = 0.
        atoms["O"]["wall_deposition"] = 2.
        self.assertIs(audit(plan, **rows)["overall_verdict"], Verdict.FAIL)
        del atoms["O"]
        self.assertIs(audit(plan, **rows)["overall_verdict"], Verdict.UNKNOWN)


class CompilationTests(unittest.TestCase):
    def test_cold_snapshot_cannot_mutate_compiled_assertions(self):
        plan = compile_case(dpm=DPM, chemkin=CATALYTIC)
        observed = snapshot(**{"models.dpm": {"injections": [INJECTION]},
                               "coupling.dpm": {"coupling": "two-way"},
                               "models.species": {"fractions": CHEM["fractions"], "atoms": CATALYTIC["atoms"]},
                               "models.chemkin": {"reactions": [REACTION]},
                               "models.surface_reactions": SURFACE})
        self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], MECHANICAL_MAX_VERDICT)
        edited = plan.assertions
        edited["models.dpm"]["injections"][0]["diameter_m"] = .2
        edited["models.surface_reactions"]["wall"] = "feed"
        result = verify_frontier_cold_reload(plan, edited)
        self.assertIs(result["verdict"], Verdict.FAIL)
        self.assertCountEqual(result["drift"], ["models.dpm.injections[0].diameter_m",
                                                 "models.surface_reactions.wall"])

    def test_order_and_capabilities(self):
        modules = dict(dpm=DPM, chemkin=CHEM, motion=DYNAMIC, turbulence=TURBULENCE,
                       multiphase=PHASES, **{"real-gas": GAS})
        paths = [w.path for w in compile_case(**modules).writes]
        self.assertLess(paths.index("materials.eos"), paths.index("flow"))
        self.assertLess(paths.index("flow"), paths.index("models.species"))
        self.assertLess(paths.index("models.multiphase"), paths.index("models.turbulence"))
        self.assertLess(paths.index("models.turbulence"), paths.index("models.motion"))
        self.assertLess(paths.index("models.motion"), paths.index("models.chemkin"))
        self.assertLess(paths.index("models.dpm"), paths.index("coupling.dpm"))
        with self.assertRaisesRegex(ValueError, "CAPABILITY_MISSING"):
            compile_case(**modules, capabilities=CAPABILITIES - {"sbes"})
        with self.assertRaisesRegex(ValueError, "UNKNOWN_MODULE"):
            compile_case(unknown={})

    def test_dependency_graph_and_conflicts(self):
        a = SchemaPlugin("a", Turbulence, ((Stage.TURBULENCE, "models.a"),), depends_on=("b",))
        b = SchemaPlugin("b", Turbulence, ((Stage.TURBULENCE, "models.b"),))
        modules = dict(a=TURBULENCE, b=TURBULENCE, capabilities=CAPABILITIES | {"a", "b"})
        plan = compile_case(registry=FrontierPhysicsRegistry([a, b]), **modules)
        self.assertEqual([w.path for w in plan.writes][-2:], ["models.b", "models.a"])
        for plugin, code in [
            (replace(b, depends_on=("a",)), "DEPENDENCY_CYCLE"),
            (replace(b, conflicts=("a",)), "MODEL_CONFLICT"),
            (replace(b, targets=a.targets), "PATH_CONFLICT"),
            (replace(b, depends_on=("missing",)), "DEPENDENCY_MISSING"),
        ]:
            with self.assertRaisesRegex(ValueError, code):
                compile_case(registry=FrontierPhysicsRegistry([a, plugin]), **modules)

    def test_cold_reload_missing_and_unexpected_state(self):
        plan = compile_case(turbulence=TURBULENCE, motion=SLIDING, **{"real-gas": GAS})
        observed = snapshot(**{"models.turbulence": TURBULENCE, "models.motion": SLIDING, "materials.eos": GAS})
        self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], MECHANICAL_MAX_VERDICT)
        for path, key, value in [
            ("models.turbulence", "model", "rsm"), ("models.motion", "model", "mrf"),
            ("models.motion", "region", "other"), ("materials.eos", "eos", "ideal-gas"),
            ("materials.eos", "material", "other"), ("materials.eos", "pressure_pa", 2e5),
        ]:
            changed = deepcopy(observed)
            changed[path][key] = value
            result = verify_frontier_cold_reload(plan, changed)
            self.assertIs(result["verdict"], Verdict.FAIL)
            self.assertEqual(result["drift"], [path + "." + key])
        observed["models.dpm"] = DPM
        self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], Verdict.FAIL)
        del observed["models.dpm"]
        self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], Verdict.UNKNOWN)
        observed["models.dpm"] = False
        del observed["models.motion"]["region"]
        self.assertIs(verify_frontier_cold_reload(plan, observed)["verdict"], Verdict.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
