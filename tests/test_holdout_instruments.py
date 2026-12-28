"""Exercise instrument reductions with analytical synthetic fields and sealed scoring."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from omp_platform.eval.holdout import assess_holdout
from omp_platform.eval.instruments import PitotSplit, RingLoss, definition_sha256


BASE = Path(__file__).resolve().parents[1]/"benchmarks/holdouts"


def digest(label):
    return sha256(label.encode()).hexdigest()


def read(key):
    return json.loads((BASE/(key+"-protocol.json")).read_bytes())


def pitot(n=7):
    planes, pressures = [], {}
    # Unequal quadrature weights and nonuniform, manufactured speed profiles.
    for i in range(1,5):
        name = f"out{i}"
        plane = dict(station_sha256=digest(name),center_m=[i,0,0],normal=[1,0,0],
                     area_m2=1.,target=name,points=[])
        for j in range(n):
            sid = digest(f"{name}-{j}")
            plane["points"].append(dict(station_sha256=sid,area_m2=2*(j+1)/(n*(n+1)),
                                        position_m=[i,(j-n/2)/n,0]))
            pressures[sid] = float((i+j)**2)
        planes.append(plane)
    return PitotSplit(method="pitot_area_split",density_kg_m3=2.,planes=planes,published_increment=.001), pressures


def rings():
    protocol = read("nist")["partition"]
    z = protocol["upstream_z_m"]+protocol["downstream_z_m"]
    taps = read("nist")["instrument"]["taps_per_ring"]
    layout = [dict(station_sha256=digest(str(i)),z_m=x,
                   tap_station_sha256s=[digest(f"tap-{i}-{j}") for j in range(taps)])
              for i,x in zip(protocol["candidate_station_ids"],z,strict=True)]
    instrument = RingLoss(method="static_ring_ols",target="loss",rings=layout)
    return instrument, {r.station_sha256:(100.-5*r.z_m if r.z_m < 0 else 86.-2*r.z_m) for r in instrument.rings}


class Instruments(unittest.TestCase):
    def test_metadata_only_adds_one_unqualified_source(self):
        path = BASE/"phase8-r5.json"
        plan = json.loads(path.read_bytes())
        p = read("nist")
        reg = plan["sources"].pop("nist")
        self.assertEqual(reg["protocol_sha256"],sha256((BASE/"nist-protocol.json").read_bytes()).hexdigest())
        self.assertIs(p["measurement_values_included"],False)
        self.assertIsNone(p["experimental_reference_sha256"])
        self.assertEqual(reg["gaps"],p["gaps"])
        self.assertIn("independent_reference_seal",reg["gaps"])
        self.assertEqual(plan,json.loads((BASE/"phase8-r4.json").read_bytes()))
        summary = assess_holdout(path,"9eeb35a10223ebbc42804d4fcc80b2271463265b3fd991659402337855baa5d6")
        self.assertEqual((summary["sources"],summary["candidate_families"]),(8,8))
        self.assertEqual((summary["registered"],summary["compared_experiments"]),(0,0))
        self.assertIsNone(summary["first_round_fraction"])
        self.assertFalse(summary["coverage_met"])

    def test_velocity_candidates_cannot_count_as_independent_experiments(self):
        path = BASE/"phase8-r6.json"
        plan = json.loads(path.read_bytes())
        names = ["usu_parallel","tamu_jet","hurnik_room"]
        for name in names:
            p = read(name)
            record = plan["sources"].pop(name)
            self.assertEqual(p["registration"],"candidate")
            self.assertIs(p["measurement_values_included"],False)
            self.assertIsNone(p["experimental_reference_sha256"])
            self.assertEqual(p["partition"]["quantity"],"velocity")
            self.assertEqual(record["protocol_sha256"],sha256((BASE/(name+"-protocol.json")).read_bytes()).hexdigest())
            self.assertEqual(record["gaps"],p["gaps"])
            self.assertTrue({"station_isolation","absolute_tolerances","independent_reference_seal"} <= set(p["gaps"]))
        self.assertEqual(plan,json.loads((BASE/"phase8-r5.json").read_bytes()))
        self.assertFalse(read("usu_parallel")["isothermal_confirmed"])
        self.assertEqual(read("usu_parallel")["partition"]["response_file_count"],10)
        self.assertEqual(read("hurnik_room")["nominal_conditions"]["model_to_prototype_length_ratio"],.2)
        summary = assess_holdout(path,"5590a9b0197ba00a8bad64452a781c8f0a9f50fc49fd96ddd876f09db31d504d")
        self.assertEqual((summary["sources"],summary["candidate_families"]),(11,11))
        self.assertEqual((summary["registered"],summary["compared_experiments"]),(0,0))
        self.assertIsNone(summary["first_round_fraction"])
        self.assertFalse(summary["coverage_met"])

    def test_ring_loss_extrapolates_to_datum_with_distinct_gradients(self):
        meter, fields = rings()
        self.assertEqual(len(fields),10)
        self.assertAlmostEqual(meter.reduce(fields)["loss"],14.)
        for offset in (-1.e4, 0., 1.e4):
            noisy = {k:v+offset+(i%3)*.2 for i,(k,v) in enumerate(fields.items())}
            z = [r.z_m for r in meter.rings]
            p = [noisy[s] for s in meter.ring_ids()]
            reference = np.polyfit(z[:3],p[:3],1)[1] - np.polyfit(z[3:],p[3:],1)[1]
            self.assertAlmostEqual(meter.reduce(noisy)["loss"],reference,places=9)
        self.assertAlmostEqual(meter.reduce({k:-v for k,v in fields.items()})["loss"],-14.)
        data = meter.model_dump()
        for changed in (data["rings"][1:],data["rings"][::-1],data["rings"][:2]+data["rings"][1:]):
            with self.assertRaises(ValueError):
                RingLoss(**dict(data,rings=changed))

    def test_all_points_and_all_ports_contribute_to_each_split(self):
        for n in (4,7):
            with self.subTest(points=n):
                meter, fields = pitot(n)
                self.assertEqual(len(fields),4*n)
                rates = meter.reduce(fields)
                # Weighted mean speed = i + 2(n-1)/3 for weights proportional to j+1.
                flows = [i + 2*(n-1)/3 for i in range(1,5)]
                for i,flow in enumerate(flows,1):
                    self.assertAlmostEqual(rates[f"out{i}"],flow/sum(flows))
                self.assertAlmostEqual(sum(rates.values()),1.)
                for sid in fields:
                    shifted = meter.reduce({**fields,sid:0.})
                    self.assertTrue(all(shifted[key] != value for key,value in rates.items()))
                self.assertEqual(meter.targets()["out3"][1],[digest(f"out{i}") for i in (3,1,2,4)])
                meter.check_published([.25,.25,.25,.249])
                with self.assertRaisesRegex(ValueError,"inconsistent_published"):
                    meter.check_published([.25,.25,.25,.247])
                for bad in ({k:0. for k in fields},dict(fields, **{digest("out1-0"):-1.})):
                    with self.assertRaises(ValueError):
                        meter.reduce(bad)

    def test_geometry_alias_and_quadrature_validation(self):
        meter, _ = pitot()
        for edit in (dict(area_m2=.99),dict(station_sha256=digest("out3")),dict(position_m=[1.,.8,0]),
                     dict(position_m=[1.,-.5,0]),dict(position_m=[1.1,0,0])):
            data = meter.model_dump()
            data["planes"][0]["points"][1].update(edit)
            with self.assertRaises(ValueError):
                PitotSplit(**data)
        data = meter.model_dump()
        data["planes"][2]["points"].pop()
        with self.assertRaisesRegex(ValueError,"quadrature"):
            PitotSplit(**data)

    def test_probe_gaps_and_nonfinite_values_never_become_zero(self):
        for instrument, fields in (pitot(),rings()):
            sid = next(iter(fields))
            missing = fields.copy()
            missing.pop(sid)
            for bad in (missing,None,dict(fields,extra=1.),*(
                    dict(fields,**{sid:v}) for v in (False,float("nan"),float("inf"),None))):
                with self.assertRaisesRegex(ValueError,"invalid_probe_pressures"):
                    instrument.reduce(bad)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def save(self, name, data):
        path = self.root/name
        path.write_text(json.dumps(data,allow_nan=False),encoding="utf8")
        return path, sha256(path.read_bytes()).hexdigest()

    def fixture(self, meter, fields):
        protocol = digest("manufactured")
        source = dict(family="synthetic",protocol_sha256=protocol,gaps=[])
        predictions = meter.reduce(fields)
        targets, observed = {}, {}
        for name,(quantity,stations) in meter.targets().items():
            item = dict(station_sha256s=stations,unit="Pa" if quantity=="pressure_drop" else "1",
                        definition_sha256=definition_sha256(meter,name,protocol))
            targets[name] = dict(**item,quantity=quantity,absolute_tolerance=.1)
            observed[name] = dict(**item,value=round(predictions[name],3),reported_absolute_error=.04)
        reference = dict(problem_sha256=digest("fixture"),observations=observed)
        _, pin = self.save("release",reference)
        reg = dict(targets=targets,source="lab",reference_sha256=pin,instrument=meter.model_dump())
        case = dict(family="synthetic",role="blind",registration=reg,
                    input_station_sha256s=[digest("independent")],problem_sha256=digest("fixture"))
        plan = dict(sources={"lab":source},cases={"demo":case},min_experiments=1,min_cases=1,min_families=1)
        attempt = dict(case="demo",number=1,receipt_sha256=digest("test"),
                       predictions=predictions,probe_pressures_pa=fields)
        return plan,attempt,reference

    def audit(self, plan, attempt, reveal="unavailable"):
        path,pin = self.save("plan",plan)
        ledger,lp = self.save("ledger",dict(plan_sha256=pin,attempts=[attempt]))
        return assess_holdout(path,pin,ledger_file=ledger,ledger_sha256=lp,revealed={"demo":self.root/reveal})

    def test_each_predicted_value_must_match_samples_before_reveal(self):
        for meter,fields in (pitot(),rings()):
            plan, attempt, _ = self.fixture(meter,fields)
            out = self.audit(plan,attempt,"release")
            self.assertEqual(out["first_round_within_tolerance"],1)
            self.assertEqual(out["physical_verdict"],"UNKNOWN")
            for mutate in (lambda a:a.pop("probe_pressures_pa"),
                           lambda a:a["probe_pressures_pa"].popitem(),
                           lambda a:a["predictions"].update({next(iter(a["predictions"])):.1})):
                wrong = deepcopy(attempt)
                mutate(wrong)
                with self.assertRaisesRegex(ValueError,"probe"):
                    self.audit(plan,wrong)
            failed = dict(attempt,failure="interrupted",predictions=None)
            with self.assertRaisesRegex(ValueError,"failed_attempt_with_samples"):
                self.audit(plan,failed)
            failed.pop("probe_pressures_pa")
            self.assertEqual(self.audit(plan,failed)["first_round_failures"],1)

    def test_definition_binds_protocol_stations_order_and_probe_identity_across_cases(self):
        meter,fields = pitot()
        plan,attempt,_ = self.fixture(meter,fields)
        leak = dict(family="source",role="regression",problem_sha256=digest("leak"),
                    input_station_sha256s=[next(iter(fields))])
        plan["cases"]["other"] = leak
        with self.assertRaisesRegex(ValueError,"input_station"):
            self.audit(plan,attempt)
        plan["cases"].pop("other")
        for station in (meter.planes[-1].station_sha256, meter.planes[-1].points[-1].station_sha256):
            plan["sources"]["other"] = dict(family="synthetic",protocol_sha256=digest("other"),
                                            gaps=[],excluded_input_station_sha256s=[station])
            with self.assertRaisesRegex(ValueError,"input_station_used_for_validation"):
                self.audit(plan,attempt)
        plan["sources"].pop("other")
        for edit in (lambda r:r["targets"]["out2"]["station_sha256s"].reverse(),
                     lambda r:r["instrument"].update(density_kg_m3=1.1),
                     lambda r:r["targets"].pop("out3")):
            wrong = deepcopy(plan)
            edit(wrong["cases"]["demo"]["registration"])
            with self.assertRaisesRegex(ValueError,"instrument"):
                self.audit(wrong,attempt)
        plan["sources"]["lab"]["protocol_sha256"] = digest("new_protocol")
        with self.assertRaisesRegex(ValueError,"definition_mismatch"):
            self.audit(plan,attempt)

    def test_constituent_taps_reserved_and_reduced_ring_pressures_required(self):
        meter, fields = rings()
        self.assertEqual(len(meter.stations()),50)
        plan, attempt, _ = self.fixture(meter,fields)
        plan["cases"]["demo"]["input_station_sha256s"].append(digest("tap-3-2"))
        with self.assertRaisesRegex(ValueError,"input_station"):
            self.audit(plan,attempt)
        with self.assertRaisesRegex(ValueError,"invalid_probe"):
            meter.reduce(dict(fields,**{digest("tap-3-2"):1.}))

    def test_undetectable_discharge_and_finer_than_published_values_rejected(self):
        meter, fields = pitot()
        meter.density_kg_m3 = 1.e300
        with self.assertRaisesRegex(ValueError,"unrepresentable_discharge"):
            meter.reduce(dict(fields, **{digest("out1-0"):1.e-290}))
        with self.assertRaisesRegex(ValueError,"published_increment"):
            meter.check_published([.25,.25,.2501,.2499])

    def test_impossible_published_sum_is_rejected_even_with_loose_tolerance(self):
        plan,attempt,reference = self.fixture(*pitot())
        reference["observations"]["out1"]["value"] += .01
        _,pin = self.save("release",reference)
        plan["cases"]["demo"]["registration"]["reference_sha256"] = pin
        with self.assertRaisesRegex(ValueError,"inconsistent_published"):
            self.audit(plan,attempt,"release")
