"""CAD intake requires explicit units, complete structures and independent draft files."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from omp_platform.geometry import audit_iges_file
from omp_platform.geometry.features import inspect_fluid
from omp_platform.project import init_project
from omp_platform.store import sha256_file


def iges(*, scale="1.", unit="2,2HMM", prefix=",,"):
    product = "X"*63 + ",;2,2HMM"
    text = prefix + f"{len(product)}H{product},1HF,1HV,1HP,32,38,6,308,15,,{scale},{unit},1,0.1,;"
    records = {"S": [""], "G": [text[i:i+72] for i in range(0, len(text), 72)],
               "D": ["144", "144"], "P": ["144,0;"]}
    end = "".join(f"{letter}{len(rows):7d}" for letter, rows in records.items())
    records["T"] = [end]
    return "".join(f"{line:72s}{letter}{n:07d}\n" for letter, rows in records.items()
                   for n, line in enumerate(rows, 1))


class IgesIntake(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "sample.IGS"

    def audit(self, text):
        self.file.write_text(text, encoding="ascii")
        return audit_iges_file(self.file)

    def test_explicit_units_ignore_embedded_separators_across_records(self):
        for prefix in (",,", "1H,,1H;,"):
            for name, unit in (("2,2HMM", "mm"), ("6,1HM", "m"), ("10,2HCM", "cm"), ("1,2HIN", "in")):
                result = self.audit(iges(prefix=prefix, unit=name, scale="1.0D+0"))
                self.assertEqual(result["length_unit"], unit)
                self.assertEqual(result["verdict"], "EVIDENCE-COMPLETE")
                self.assertEqual(result["sha256"], sha256_file(self.file))

    def test_unsafe_units_sequences_and_truncation_stop_before_reader(self):
        for invalid in (iges(scale=".125"), iges(scale=""), iges(unit="3,2HMM"), iges(unit="6,2HMM"),
                        iges(unit="2,"), iges()[:-81], iges().replace("D0000002", "D0000001"),
                        iges().replace("P      1", "P      2"), iges().replace("G0000001", "G000001")):
            self.assertEqual(self.audit(invalid)["length_unit"], "unknown")
            with patch("omp_platform.geometry.features.subprocess.run") as reader:
                self.assertEqual(inspect_fluid(self.file, self.file, {})["status"], "blocked")
                reader.assert_not_called()


class DomainDraft(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(init_project(Path(tmp.name)/"projects", "test-domain")["project_dir"])
        self.work = self.project / "work/geometry"
        self.source = self.work / "original.stp"
        self.source.write_text("ISO-10303-21;\n#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
                               "#2=MANIFOLD_SOLID_BREP('solid',#3);\nEND-ISO-10303-21;\n", encoding="ascii")
        self.geometry = dict(valid=True, closed=True, solid_count=1, volume_m3=.001,
                             source=dict(solids=1, cavities=[dict(volume_m3=.001)]),
                             faces=[dict(id="1:1", planar=True, area_m2=.01, outward_normal=[1.,0.,0.]),
                                    dict(id="1:2", planar=True, area_m2=.01, outward_normal=[-1.,0.,0.])])

    def read(self, geometry, *, draft=False):
        def worker(*args, env, **kwargs):
            self.assertEqual(env["OMP_CAD_DOMAIN"], "cavity")
            if draft:
                path = Path(env["OMP_DRAFT_STEP"])
                self.assertEqual(path.parent.parent, self.work)
                path.write_bytes(self.source.read_bytes())
            output = "OMP_FEATURES=" + json.dumps(geometry)
            return SimpleNamespace(stdout=output.encode(), returncode=0)
        with patch("omp_platform.geometry.features.subprocess.run", side_effect=worker):
            return inspect_fluid(self.source, self.source, {"entry": {"area_m2": .01}}, cavity=True,
                                 draft_project=self.project if draft else None)

    def test_ambiguous_end_faces_do_not_bind_or_promote_draft(self):
        initial = sha256_file(self.source)
        report = self.read(self.geometry, draft=True)
        self.assertEqual(report["status"], "confirmation_required")
        self.assertEqual(report["bindings"], {})
        self.assertFalse(report["draft"]["promoted"])
        self.assertEqual(Path(report["draft"]["path"]).parent, self.work)
        self.assertEqual(sha256_file(self.source), initial)
        self.assertEqual(list((self.project / "inputs/geometry").iterdir()), [])
        with self.assertRaisesRegex(ValueError, "geometry_draft_exists"):
            self.read(self.geometry, draft=True)

    def test_cavity_needs_unique_host_and_verified_partition(self):
        for change in (dict(solid_count=2), dict(closed=False), dict(volume_m3=float("nan")),
                       dict(volume_m3=0.), dict(faces=[]), dict(source={}),
                       dict(source=dict(solids=2, cavities=[dict(volume_m3=.001)])),
                       dict(source=dict(solids=1, cavities=[dict(volume_m3=1.)]))):
            geometry = deepcopy(self.geometry)
            geometry.update(change)
            self.assertEqual(self.read(geometry, draft=True)["status"], "blocked")
            self.assertEqual(list(self.work.iterdir()), [self.source])

    def test_reject_cross_project_and_disallow_read_failure(self):
        other = init_project(self.project.parent, "separate")["project_dir"]
        with self.assertRaisesRegex(ValueError, "same_project_geometry"):
            inspect_fluid(self.source, self.source, {}, draft_project=other)
        blocked = self.read(dict(blocked="iges_requires_closed_surface_set"))
        self.assertEqual(blocked["reason"], "iges_requires_closed_surface_set")
