"""Pressure, net discharge and local reversal against deliberately mixed face signs."""
import tempfile
from pathlib import Path
import unittest

import h5py
import numpy as np

from omp_platform.post.port_fields import check_terminal_ports
from omp_platform.store import sha256_file


class TerminalPortFields(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        folder = self.run / "solve/final"
        folder.mkdir(parents=True)
        self.case, self.data = (folder / f"final.{ext}.h5" for ext in ("cas", "dat"))
        self.conditions = {"entry": {"kind": "velocity-inlet"}, "branch": {"kind": "pressure-outlet"},
                           "end": {"kind": "pressure-outlet"}, "solid": {"kind": "wall"}}
        self.reports = {"entry": dict(pressure_pa=8., mass_flow_kg_s=4.),
                        "branch": dict(pressure_pa=5., mass_flow_kg_s=-.75),
                        "end": dict(pressure_pa=2., mass_flow_kg_s=-3.25)}
        with h5py.File(self.case, "w") as f:
            mesh = f.create_group("meshes/1")
            mesh.attrs["faceCount"] = 7
            t = mesh.create_group("faces/zoneTopology")
            t["name"] = [b"solid;entry;middle;end;branch"]
            t["minId"] = [7, 2, 1, 6, 4]
            t["maxId"] = [7, 3, 1, 6, 5]
            t["c1"] = [0, 0, 1, 0, 0]
            t["zoneType"] = [3, 10, 2, 5, 5]
        self.fields = "results/1/phase-1/faces/"
        with h5py.File(self.data, "w") as f:
            for key, values in (("SV_FLUX", [-3., -1., 1., -.25, 3.25]), ("SV_P", [12., -4., 3., 13., 2.])):
                g = f.create_group(self.fields + key)
                for name, start, part in (("2", 2, values[:3]), ("1", 5, values[3:])):
                    ds = g.create_dataset(name, data=part)
                    ds.attrs.update(minId=start, maxId=start + len(part) - 1)

    def replay(self, **changes):
        receipt = dict(fluxes=self.reports, cas_sha256=sha256_file(self.case), dat_sha256=sha256_file(self.data))
        return check_terminal_ports(self.run, self.conditions, {**receipt, **changes})

    def test_signed_net_but_absolute_pressure_weights(self):
        out = self.replay()
        self.assertEqual(out["ports"]["branch"]["reversed_faces"], 1)
        self.assertAlmostEqual(out["ports"]["branch"]["reverse_kg_s"], .25)
        self.assertAlmostEqual(out["drops_pa"]["drop_pa:entry:branch"]["value"], 3.)
        self.assertAlmostEqual(out["net_discharge_fractions"]["branch"]["value"], .1875)
        self.assertAlmostEqual(out["net_discharge_fractions"]["end"]["value"], .8125)

    def test_offset_pressure_not_hidden_by_equal_drops(self):
        for row in self.reports.values():
            row["pressure_pa"] += 3
        with self.assertRaisesRegex(ValueError, "mismatch:pressure_pa"):
            self.replay()

    def test_small_fraction_change_despite_acceptable_mass_error(self):
        self.reports["branch"]["mass_flow_kg_s"] *= 1.0000005
        with self.assertRaisesRegex(ValueError, "mismatch:split"):
            self.replay()

    def test_small_drop_at_large_common_pressure(self):
        with h5py.File(self.data, "r+") as f:
            for ds in f[self.fields + "SV_P"].values():
                ds[:] += 1.e6
        for row in self.reports.values():
            row["pressure_pa"] += 1.e6
        self.reports["entry"]["pressure_pa"] += .01
        with self.assertRaisesRegex(ValueError, "mismatch:drop_pa"):
            self.replay()

    def test_wrong_sign_and_zero_flow_rejected(self):
        for value in (0., -1.):
            with self.subTest(value=value), h5py.File(self.data, "r+") as f:
                f[self.fields + "SV_FLUX/1"][1] = value
            with self.assertRaisesRegex(ValueError, "direction"):
                self.replay()

    def test_pressure_gap_and_nonfinite_flux_fail(self):
        with h5py.File(self.data, "r+") as f:
            f[self.fields + "SV_FLUX/2"][0] = np.nan
        with self.assertRaisesRegex(ValueError, "incomplete_terminal"):
            self.replay()
        with h5py.File(self.data, "r+") as f:
            f[self.fields + "SV_FLUX/2"][0] = -3.
            del f[self.fields + "SV_P/1"]
        with self.assertRaisesRegex(ValueError, "incomplete_terminal"):
            self.replay()

    def test_invalid_shard_ids_and_shape(self):
        for bad in (None, [5, 6], 5.5, 6, 50):
            with self.subTest(value=bad):
                with h5py.File(self.data, "r+") as f:
                    ds = f[self.fields + "SV_P/1"]
                    if bad is None:
                        del ds.attrs["minId"]
                    else:
                        ds.attrs["minId"] = bad
                with self.assertRaisesRegex(ValueError, "invalid_scalar_face_shard"):
                    self.replay()
        with h5py.File(self.data, "r+") as f:
            g = f[self.fields + "SV_P"]
            del g["1"]
            ds = g.create_dataset("1", data=[[13., 2.], [13., 2.]])
            ds.attrs.update(minId=5, maxId=6)
        with self.assertRaisesRegex(ValueError, "invalid_scalar_face_shard"):
            self.replay()

    def test_zone_identifiers_are_integral_and_types_match(self):
        with h5py.File(self.case, "r+") as f:
            f["meshes/1/faces/zoneTopology/zoneType"][1] = 4
        with self.assertRaisesRegex(ValueError, "boundary_kind"):
            self.replay()
        with h5py.File(self.case, "r+") as f:
            t = f["meshes/1/faces/zoneTopology"]
            del t["minId"]
            t["minId"] = [7., 2.5, 1., 6., 4.]
        with self.assertRaisesRegex(ValueError, "integral"):
            self.replay()

    def test_pins_and_boundary_inventory(self):
        with self.assertRaisesRegex(ValueError, "changed_terminal"):
            self.replay(dat_sha256="0" * 64)
        del self.conditions["solid"]
        with self.assertRaisesRegex(ValueError, "boundary_set"):
            self.replay()
