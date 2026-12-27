"""Operation readback requires matching components, units and a consistent evidence scope."""
from copy import deepcopy
import unittest

from omp_platform.tx.capabilities import capability_qualification_status, list_capabilities
from omp_platform.tx.regional_spec import MRFZone
from pyfluent_mcp_compat.operation_qualification import _keys, _measurement_keys, _regional_keys
from pyfluent_mcp_compat.regional_qualification import thermal_scope


def _configured():
    mrf = dict(omega_rad_s=-30., axis=[0.,1.,0.], origin_m=[.2,.1,0.])
    porous = dict(laminar_zone=False, inertial_resistance_1_m=[.3,0.,1.],
                  viscous_resistance_1_m2=[1.,3.,0.])
    spec = dict(source=dict(dimension=3), physics=dict(time_mode="steady",solver="pressure-based"),
                regions=dict(left=dict(kind="fluid",mrf=mrf), right=dict(kind="fluid",mrf=mrf),
                             bed=dict(kind="fluid",porous=porous)),
                materials={},region_bindings=dict(left="a",right="b",bed="c"),
                execution="solver",interfaces={},sources={},tolerances={},solution=dict(initialization="hybrid",stages=[]),boundaries={})
    obs = {f"{zone}.mrf.{key}":value for zone in ("a","b") for key,value in dict(mrf,enable=True).items()}
    obs.update({"c.porous."+k:v for k,v in porous.items() if k!="laminar_zone"})
    obs.update({"c.porous.enable":True,"c.porous.laminar":False})
    return spec,obs


class AdvancedCapabilities(unittest.TestCase):
    def test_every_rotating_zone_needs_speed_axis_origin_and_enabled(self):
        spec, obs = _configured()
        check = dict(verdict="UNKNOWN")
        self.assertEqual(_regional_keys(spec,obs,check), {"regional_mrf","regional_porous"})
        for key, value in [("a.mrf.omega_rad_s",30.),("a.mrf.axis",[0.,-1.,0.]),
                           ("b.mrf.origin_m",[.1,.2,0.]),("b.mrf.axis",[0.,True,0.]),
                           ("b.mrf.enable",1),("b.mrf.omega_rad_s",float("nan"))]:
            with self.subTest(key=key):
                partial = dict(obs)
                del partial[key]
                self.assertEqual(_regional_keys(spec,partial,check),{"regional_porous"})
                partial[key] = value
                self.assertEqual(_regional_keys(spec,partial,check),{"regional_porous"})
        self.assertEqual(thermal_scope(spec,["hex"])["native_mrf_regions"],2)
        spec["source"]["dimension"] = 2
        self.assertFalse(_regional_keys(spec,obs,check))
        spec["region_bindings"]["right"] = "a"
        with self.assertRaisesRegex(ValueError,"binding"):
            _regional_keys(spec,obs,check)

    def test_porous_enable_cannot_substitute_for_resistance(self):
        spec, obs = _configured()
        for key, value in [("viscous_resistance_1_m2",[1.,3.]),("inertial_resistance_1_m",[.3,0.,2.]),
                           ("laminar",None),("laminar",0),("laminar",True),("enable",False)]:
            self.assertEqual(_regional_keys(spec,obs | {"c.porous."+key:value},{"verdict":"UNKNOWN"}),
                             {"regional_mrf"})
        spec["regions"]["bed"]["porous"].pop("laminar_zone")
        obs.pop("c.porous.laminar")
        self.assertIn("regional_porous",_regional_keys(spec,obs,{"verdict":"UNKNOWN"}))

    def test_small_nonzero_rotation_cannot_match_reversal_or_zero(self):
        spec, obs = _configured()
        for region in ("left","right"):
            spec["regions"][region]["mrf"]["omega_rad_s"] = 1.e-14
        obs.update({"a.mrf.omega_rad_s":1.e-14,"b.mrf.omega_rad_s":1.e-14})
        for measured in (-1.e-14,0.,1.e-14):
            obs["b.mrf.omega_rad_s"] = measured
            keys = _regional_keys(spec,obs,dict(verdict="UNKNOWN"))
            self.assertEqual("regional_mrf" in keys, measured > 0)

    def test_mrf_extreme_finite_axis_normalization(self):
        for n in (1.e-290,1.e280):
            model = MRFZone(omega_rad_s=2., origin_m=[0.,0.,0.], axis=[3*n,0.,-4*n])
            self.assertAlmostEqual(model.axis[0],.6)
            self.assertAlmostEqual(model.axis[2],-.8)
        for n in (0.,float("nan"),float("inf")):
            with self.assertRaises(ValueError):
                MRFZone(omega_rad_s=2., origin_m=[0.,0.,0.], axis=[n,0.,0.])

    def test_reaction_model_requires_correct_mixture_and_energy(self):
        spec = dict(physics=dict(reactions="eddy-dissipation",solver="pressure-based",energy=True),
                    fluid=dict(species=["a","b"],fluent_database_mixture="declared"),
                    solution=dict(stages=[]),boundaries={})
        obs = dict(species="species-transport",volumetric_reactions=True,energy=True,
                   mixture_material="declared",turb_chem_interaction="eddy-dissipation")
        check = dict(verdict="UNKNOWN",balance=dict(overall_verdict="UNKNOWN"))
        for bad in [{},dict(mixture_material=None),dict(mixture_material="other"),dict(energy=False),
                    dict(volumetric_reactions=1),dict(turb_chem_interaction="other")]:
            audit = dict(phase="final_reload",observed_setup=obs | bad)
            keys = _keys(spec,dict(methods=dict(settings_audit=[audit])),check)
            self.assertEqual("species_volumetric_reactions" in keys,not bad)

    def test_sutherland_option_and_coefficients_are_all_required(self):
        cfg = dict(reference_temperature_k=300.,reference_viscosity_pa_s=1.e-5,effective_temperature_k=110.)
        spec = dict(physics=dict(solver="pressure-based",energy=True),solution=dict(stages=[]),boundaries={},
                    fluid=dict(viscosity_law="sutherland",sutherland=cfg))
        obs = {"viscosity_law":"sutherland","sutherland.option":"three-coefficient-method",
               "sutherland.reference_temperature":300.,"sutherland.reference_viscosity":1.e-5,
               "sutherland.effective_temperature":110.}
        for key in [None,*obs]:
            actual = {k:v for k,v in obs.items() if k != key}
            audit = dict(phase="final_reload",observed_setup=actual)
            keys = _keys(spec,dict(methods=dict(settings_audit=[audit])),
                         dict(verdict="UNKNOWN",balance=dict(overall_verdict="UNKNOWN")))
            self.assertEqual("viscosity_sutherland" in keys,key is None)

    def test_all_planes_need_units_geometry_and_finite_results(self):
        entry = dict(kind="surface",zones=["plane"],plane=dict(axis="x",position_m=.1),
                     field="pressure_pa",reduction="area_average")
        spec = dict(measurements=dict(p=entry,q=entry))
        report = dict(zones=["plane"],method="yz-plane",position_m=.1,field="pressure",report_type="surface-areaavg")
        obs = dict(surface_reports=dict(p=report,q=deepcopy(report)))
        methods = dict(measurement_units=dict(p="Pa",q="Pa"),measurements=dict(p=0.,q=2.))
        def matches():
            return _measurement_keys(spec,obs,methods,dict(verdict="UNKNOWN"))
        self.assertEqual(matches(),{"measurement_surface"})
        obs["surface_reports"]["q"]["position_m"] = .3
        self.assertFalse(matches())
        obs["surface_reports"]["q"] = report
        methods["measurements"]["q"] = False
        self.assertFalse(matches())
        methods["measurements"]["q"] = 0.
        methods["measurement_units"].pop("p")
        self.assertFalse(matches())
        methods.pop("measurement_units")
        self.assertFalse(matches())

    def test_force_coefficient_and_direction_use_declared_reference(self):
        refs = dict(area_m2=.5,density_kg_m3=1.,velocity_m_s=3.)
        entry = dict(kind="force",zones=["skin"],quantity="lift_coefficient",force_vector=[0.,1.])
        spec = dict(reference_values=refs, measurements=dict(lift=entry))
        methods = dict(measurement_units=dict(lift="1"), measurements=dict(lift=-.2))
        obs = dict(reference_values=refs.copy(),force_reports=dict(lift=dict(entry,scaled=True)))
        check = dict(verdict="UNKNOWN")
        self.assertEqual(_measurement_keys(spec,obs,methods,check),{"measurement_force_coefficient"})
        for bad in (dict(force_vector=[1.,0.]),dict(scaled=1),dict(zones=["other"])):
            changed = dict(obs,force_reports=dict(lift=dict(entry,scaled=True) | bad))
            self.assertFalse(_measurement_keys(spec,changed,methods,check))
        obs["reference_values"]["area_m2"] = 1.
        self.assertFalse(_measurement_keys(spec,obs,methods,check))

    def test_model_dependencies_cannot_be_stitched_between_receipts(self):
        proof = dict(state="verified_live",dimension=3,evidence="source",tx_id="tx",receipt_sha256="a"*64)
        def evidence(**updates):
            states = dict(solver_density_based=proof,density_ideal_gas=proof,thermal_energy=proof | updates)
            caps = capability_qualification_status(list_capabilities(),dimension=3,operation_states=states)
            row = next(c for c in caps if c["capability_id"]=="solver.density_based")
            self.assertTrue(row["verified_live"])
            return row["qualification_evidence"][0]["missing_same_receipt"]
        self.assertFalse(evidence())
        for bad in (dict(evidence="other"),dict(tx_id="other"),dict(receipt_sha256="b"*64),
                    dict(receipt_sha256=None),dict(dimension=2),dict(dimension=3.),dict(schema_version=3)):
            self.assertEqual(evidence(**bad),["thermal.energy"])
