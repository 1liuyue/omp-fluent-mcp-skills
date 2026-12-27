"""Synthetic arithmetic and pinned definitions for a swept internal-flow grid study."""
from copy import deepcopy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from omp_platform.post.bend_flow import _local_changes, _pressure_study, _surveys
from omp_platform.post.network_flow import _check_wall_samples
from omp_platform.store import sha256_file
from tests.test_bend_probes import _survey


class BendFlow(TestCase):
    def levels(self):
        return [dict(terminal={"drop_pa:feed:discharge": p, "discharge_kg_s:discharge": 1.},
                     window=dict(ranges={"drop_pa:feed:discharge": .001, "discharge_kg_s:discharge": 0.}),
                     outlet_backflow_kg_s={"discharge": 0.}, blockers=[], requested_cores=4)
                for p in (101.6, 100.4, 100.1)]

    def test_single_exit_is_a_constraint_and_pressure_does_not_certify_whole_field(self):
        rows = self.levels()
        result = _pressure_study(rows, [2.,2.])
        self.assertEqual(result["pressure_grid_independence"], "EVIDENCE-COMPLETE")
        self.assertEqual(result["grid_independence"], "UNKNOWN")
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        self.assertEqual(list(result["quantities"]), ["drop_pa:feed:discharge"])
        self.assertEqual(rows, self.levels())
        for update in [dict(outlet_backflow_kg_s={"discharge": 1.e-9}), dict(requested_cores=1),
                       dict(blockers=["wall_resolution"]), dict(blockers=["mass_imbalance"]),
                       dict(blockers=["steady_iteration_limit"]), dict(blockers=["flow_warnings"])]:
            test = deepcopy(rows)
            test[0].update(update)
            check = _pressure_study(test, [2.,2.])
            self.assertIsNone(check["quantities"]["drop_pa:feed:discharge"]["gci"])
            self.assertEqual(check["pressure_grid_independence"], "UNKNOWN")
        rows[1]["window"]["ranges"]["drop_pa:feed:discharge"] = .1
        self.assertEqual(_pressure_study(rows, [2.,2.])["pressure_grid_independence"], "UNKNOWN")

    def test_missing_wall_values_or_discharges_rejected(self):
        audit = dict(total_count=7, finite_count=7, non_finite_count=0)
        _check_wall_samples(audit, 7, 7)
        for bad in [dict(total_count=6),dict(finite_count=5),dict(non_finite_count=False)]:
            with self.assertRaisesRegex(ValueError,"coverage"):
                _check_wall_samples(audit | bad, 7, 7)
        with self.assertRaisesRegex(ValueError,"coverage"):
            _check_wall_samples(audit, 6, 7)
        for bad in (math.nan, -1., True, None):
            rows = self.levels()
            rows[2]["outlet_backflow_kg_s"]["discharge"] = bad
            with self.assertRaisesRegex(ValueError,"backflow"):
                _pressure_study(rows, [2.,2.])
            rows = self.levels()
            rows[2]["terminal"]["discharge_kg_s:discharge"] = bad
            with self.assertRaisesRegex(ValueError,"quantities"):
                _pressure_study(rows, [2.,2.])

    def test_identical_input_partition_frame_point_and_direction_required(self):
        pairs = [((({}, _survey()["frame"]), dict(snapshot_sha256=c*64)), {}) for c in "abc"]
        with TemporaryDirectory() as tmp:
            def files(edit=None):
                plans = []
                for i,c in enumerate("abc"):
                    item = dict(_survey(), snapshot_sha256=c*64)
                    if i == 1 and edit:
                        edit(item)
                    path = Path(tmp)/(c+".json")
                    path.write_text(json.dumps(item))
                    plans.append((path,sha256_file(path)))
                return plans
            good = files()
            plans = _surveys(pairs, good)
            self.assertEqual(len({p.points["axial"].digest() for p,_ in plans}), 1)
            for edit in (lambda r:r.update(snapshot_sha256="d"*64), lambda r:r["frame"].update(turn_deg=100.),
                         lambda r:r["stations"].pop("a"*64), lambda r:r.update(clearance_m=1.e-6),
                         lambda r:r["stations"]["b"*64]["points"]["axial"].update(radial_fraction=.7)):
                with self.assertRaises(ValueError):
                    _surveys(pairs, files(edit))
            with self.assertRaisesRegex(ValueError,"commitment"):
                _surveys(pairs, good)
            with self.assertRaisesRegex(ValueError,"three_pinned"):
                _surveys(pairs, good[:2])

    def test_signed_velocity_is_descriptive_without_per_point_history(self):
        samples = [dict(points={"p":dict(definition_sha256="a"*64,unit="m/s",value=v)}) for v in (1.,-.2,-.1)]
        result = _local_changes(samples)["quantities"]["p"]
        self.assertEqual(result["medium_fine_relative"],1.)
        self.assertEqual(result["terminal_m_s"],[1.,-.2,-.1])
        self.assertIsNone(result["gci"])
        self.assertEqual(result["verdict"],"UNKNOWN")
        samples[-1]["points"]["p"]["value"] = 0.
        self.assertIsNone(_local_changes(samples)["quantities"]["p"]["medium_fine_relative"])
        for bad in (dict(value=math.inf), dict(definition_sha256="b"*64), dict(unit="mm/s")):
            changed = deepcopy(samples)
            changed[1]["points"]["p"].update(bad)
            with self.assertRaisesRegex(ValueError,"inconsistent_velocity"):
                _local_changes(changed)
