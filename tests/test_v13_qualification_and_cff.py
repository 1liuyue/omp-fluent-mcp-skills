"""Regression tests for v13 (thermal_scope signature separation, isothermal regional CFF, empty NCI guard)."""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

import h5py
import numpy as np

from omp_platform.post.cff_pair import _regional_fields
from omp_platform.post.contact import _parent_zone
from pyfluent_mcp_compat.regional_qualification import thermal_scope


def _base_regional_spec() -> dict:
    return {
        "schema_version": 3,
        "execution": "regional_solve",
        "source": {"dimension": 2, "integral_scale": 1.0, "reference_depth_m": 1.0},
        "physics": {"solver": "pressure-based", "turbulence": "laminar", "energy": True},
        "materials": {"air": {"kind": "fluid", "name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5}},
        "regions": {"r1": {"kind": "fluid", "material": "air"}, "r2": {"kind": "fluid", "material": "air"}},
        "region_bindings": {"r1": "z1", "r2": "z2"},
        "interfaces": {"mid": {"kind": "fluid-continuity", "region_a": "r1", "region_b": "r2"}},
        "interface_bindings": {"mid": {"connection": "conformal", "zone": "int-mid"}},
        "boundaries": {
            "inlet": {"kind": "velocity-inlet", "region": "r1"},
            "outlet": {"kind": "pressure-outlet", "region": "r2"},
        },
        "sources": {},
        "tolerances": {"mass_balance_rel_tol": 1e-3, "energy_balance_abs_tol_w": 1e-2},
        "solution": {"initialization": "hybrid", "stages": [{"iterations": 50}]},
    }


class V13QualificationAndCffTests(unittest.TestCase):
    def test_thermal_scope_separates_new_physics_and_handles_fluid_continuity(self) -> None:
        base = _base_regional_spec()
        s_base = thermal_scope(base, "quad")
        self.assertEqual(s_base["contacts"], [[["fluid", "fluid"], ["conformal:continuity"]]])
        self.assertNotIn("property_laws", s_base)
        self.assertNotIn("gravity", s_base)
        self.assertNotIn("native_porous_regions", s_base)

        rich = copy.deepcopy(base)
        rich["physics"]["gravity_m_s2"] = [0.0, -9.81]
        rich["materials"]["air"]["density_kg_m3"] = {
            "model": "boussinesq",
            "reference_density_kg_m3": 1.18,
            "thermal_expansion_1_k": 0.0033,
            "operating_temperature_k": 300.0,
        }
        rich["materials"]["air"]["viscosity_pa_s"] = {"model": "piecewise-linear", "data": [[250.0, 1.5e-5], [400.0, 2.2e-5]]}
        rich["regions"]["r1"]["porous"] = {"viscous_resistance_1_m2": [1e6, 1e6], "inertial_resistance_1_m": [10.0, 10.0]}
        s_rich = thermal_scope(rich, "quad")
        self.assertEqual(s_rich["property_laws"], ["boussinesq", "piecewise-linear"])
        self.assertTrue(s_rich["gravity"])
        self.assertEqual(s_rich["native_porous_regions"], 1)
        self.assertNotEqual(s_base, s_rich)

    def test_isothermal_regional_fields_does_not_require_sv_t(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h5_path = Path(tmp) / "iso.h5"
            with h5py.File(h5_path, "w") as hf:
                mesh = hf.create_group("meshes/1")
                topo = mesh.create_group("cells/zoneTopology")
                topo.create_dataset("name", data=np.array([b"z1;z2"]))
                topo.create_dataset("minId", data=np.array([1, 4], dtype=np.int64))
                topo.create_dataset("maxId", data=np.array([3, 6], dtype=np.int64))

                cells = hf.create_group("results/1/phase-1/cells")
                for fname in ("SV_P", "SV_U", "SV_V"):
                    g = cells.create_group(fname)
                    ds = g.create_dataset("1", data=np.ones(6, dtype=np.float64))
                    ds.attrs["minId"] = 1
                    ds.attrs["maxId"] = 6

                spec = _base_regional_spec()
                spec["physics"]["energy"] = False
                res = _regional_fields(mesh, cells, spec, count=6, dimension=2)
                self.assertEqual(res["fields"], ["SV_P", "SV_U", "SV_V"])
                self.assertNotIn("min_k", res["regions"]["r1"])

                # If energy is enabled and SV_T is missing -> fail-closed
                spec["physics"]["energy"] = True
                with self.assertRaisesRegex(ValueError, "missing_regional_temperature_field"):
                    _regional_fields(mesh, cells, spec, count=6, dimension=2)

    def test_parent_zone_rejects_empty_nci_array_cleanly(self) -> None:
        empty = np.array([], dtype=np.int64)
        with self.assertRaisesRegex(ValueError, "invalid_nci_parent_layout"):
            _parent_zone(empty, 0, [1], {1: ("wall-a", 4)})


if __name__ == "__main__":
    unittest.main()
