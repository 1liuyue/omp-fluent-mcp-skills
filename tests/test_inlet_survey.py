"""A synthetic input workbook exercises both reductions without distributing measurement data."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from omp_platform.eval.holdout import assess_holdout
from omp_platform.eval.inlet_survey import _address, audit_inlet, station_id


BASE = Path(__file__).resolve().parents[1]/"benchmarks/holdouts"
PIN = "30936aab36534d3f8bbd508a93f3cf03be601e26df71af341e82f6349514d21b"


def sheet(values):
    cells = "".join(f'<c r="{a}"><v>{v}</v></c>' for a,v in values.items())
    return f"<worksheet><sheetData><row>{cells}</row></sheetData></worksheet>"


class InletTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.dir = Path(root.name)
        self.protocol = dict(inlet_survey=dict(
            traverse=dict(sheet="area", x_m=0., first_row=2, first_column=1, average_cell="G2",
                          z_start_m=-.5, y_start_m=.5, dz_m=.5, dy_m=-.5, rows=3, columns=3,
                          width_m=1., height_m=1.),
            velocity_map=dict(sheet="maps", x_m=.1, first_rows=[2,6,10,14], first_column=2,
                        z_start_m=-1., y_start_m=-1., dz_m=1., dy_m=1., rows=3, columns=3,
                        speed_core=[0,3,0,3], fluctuation_core=[1,2,1,2],
                        summary_cells=["V1","V2","V3","V4","V5"])))
        self.traverse = {"G2": 2.5}
        for i in range(9):
            speed, w = (4., .25) if i == 4 else (2., .75/8)
            for letter, v in zip("ABCDEF", [i+1, (i%3-1)*.5, (1-i//3)*.5, speed, w, speed*w], strict=True):
                self.traverse[letter+str(i+2)] = v
        self.maps = dict(V1=2., V2=1., V3=1., V4=1.5, V5=.5)
        for top, v in zip([2,6,10,14], [2.,-1.,1.,1.], strict=True):
            for i in range(3):
                self.maps[f"A{top+i}"] = i-1
                for j, key in enumerate("BCD"):
                    self.maps[f"{key}{top-1}"] = j-1
                    self.maps[f"{key}{top+i}"] = v if top < 10 or i == j == 1 else 4.
        self.excluded = [station_id("lab", x) for x in (0., .1)]

    def prepare(self):
        stream = BytesIO()
        with ZipFile(stream, "w") as book:
            book.writestr("xl/workbook.xml", '<workbook xmlns:r="http://schemas.openxmlformats.org/'
                          'officeDocument/2006/relationships"><sheets><sheet name="area" r:id="a"/>'
                          '<sheet name="maps" r:id="b"/></sheets></workbook>')
            book.writestr("xl/_rels/workbook.xml.rels", '<Relationships>'
                          '<Relationship Id="a" Target="worksheets/sheet3.xml"/>'
                          '<Relationship Id="b" Target="worksheets/sheet1.xml"/></Relationships>')
            book.writestr("xl/worksheets/sheet1.xml", sheet(self.maps))
            book.writestr("xl/worksheets/sheet2.xml", "unreadable unused worksheet")
            book.writestr("xl/worksheets/sheet3.xml", sheet(self.traverse))
        raw = stream.getvalue()
        workbook = self.dir/"input.xlsx"
        workbook.write_bytes(raw)
        self.protocol["inlet_survey"]["workbook_sha256"] = sha256(raw).hexdigest()
        protocol = self.dir/"protocol.json"
        protocol.write_text(json.dumps(self.protocol), encoding="utf-8")
        reg = dict(family="flow", gaps=["seal"], protocol_sha256=sha256(protocol.read_bytes()).hexdigest(),
                   excluded_input_station_sha256s=self.excluded)
        plan = self.dir/"plan.json"
        plan.write_text(json.dumps(dict(sources={"lab": reg}, cases={}, min_cases=1,
                                        min_families=1, min_experiments=1)), encoding="utf-8")
        return plan, sha256(plan.read_bytes()).hexdigest(), "lab", protocol, workbook

    def test_weighted_traverse_and_fluctuations_use_distinct_core_rectangles(self):
        result = audit_inlet(*self.prepare())
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        self.assertEqual(result["traverse"]["weighted_mean_m_s"], 2.5)
        self.assertEqual(result["velocity_map"]["estimated_core_intensity"], .5)
        self.assertEqual(result["velocity_map"]["estimated_core_k_m2_s2"], 1.5)
        self.assertEqual(_address(24, 27), "AA24")
        self.assertEqual(station_id("lab", 0.), station_id("lab", -0.))

    def test_no_implicit_zero_or_overlapping_averages(self):
        for x in (None, False, "", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                station_id("lab", x)
        field = self.protocol["inlet_survey"]["velocity_map"]
        for key, bad in [("speed_core", [0,0,0,3]), ("first_rows", [2,5,10,14]),
                         ("summary_cells", ["V1"]*5), ("dy_m", 0.)]:
            before = field[key]
            field[key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                audit_inlet(*self.prepare())
            field[key] = before

    def test_file_changes_and_changed_station_partition_rejected_before_reduction(self):
        for i in (0,3,4):
            args = self.prepare()
            args[i].write_bytes(b"changed")
            with self.assertRaises(ValueError):
                audit_inlet(*args)
        self.excluded.pop()
        with self.assertRaisesRegex(ValueError, "stations_not_excluded"):
            audit_inlet(*self.prepare())

    def test_missing_invalid_or_misaligned_measurements_and_caches(self):
        for data, addr, bad in ((self.traverse,"A2",2), (self.traverse,"C3",0),
                    (self.traverse,"D3",None), (self.traverse,"D5","NaN"), (self.traverse,"E6",.1),
                    (self.traverse,"F7",0.), (self.traverse,"G2",.1),
                    (self.maps,"C5",1.), (self.maps,"A7",1.), (self.maps,"B6",None),
                    (self.maps,"D15",-1.), (self.maps,"D2","Inf"), (self.maps,"V5",0.)):
            original = data.pop(addr)
            if bad is not None:
                data[addr] = bad
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                audit_inlet(*self.prepare())
            data[addr] = original

    def test_new_revision_only_reserves_two_inlets_without_releasing_any_scores(self):
        path = BASE/"phase8-r7.json"
        summary = assess_holdout(path, PIN)
        self.assertEqual((summary["registered"], summary["compared_experiments"]), (0,0))
        self.assertFalse(summary["coverage_met"])
        current = json.loads(path.read_bytes())
        previous = json.loads((BASE/"phase8-r6.json").read_bytes())
        name = "hurnik_room"
        entry = current["sources"].pop(name)
        previous["sources"].pop(name)
        self.assertEqual(current, previous)
        protocol = (BASE/(name+"-v2-protocol.json")).read_bytes()
        self.assertEqual(sha256(protocol).hexdigest(), entry["protocol_sha256"])
        self.assertEqual(json.loads(protocol)["gaps"], entry["gaps"])
        self.assertEqual(entry["excluded_input_station_sha256s"], [station_id(name,x) for x in (.0125,.145)])
        self.assertIn("independent_reference_seal", entry["gaps"])
        self.assertIsNone(json.loads(protocol)["experimental_reference_sha256"])
