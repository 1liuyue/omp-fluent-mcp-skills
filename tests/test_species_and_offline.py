"""Unit tests for omp_platform.species_and_offline and newly registered v242/VTK pitfalls."""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from omp_platform.species_and_offline import (
    compute_tracer_dilution_error,
    configure_two_species_mixture,
    mass_to_volume_fraction,
    read_h5_species_mass_fraction,
    read_interpolation_strict,
    set_discretization_schemes,
)

ROOT = Path(__file__).resolve().parents[1]


class _Leaf:
    def __init__(self, value: Any = None) -> None:
        self.value = value

    def set_state(self, val: Any) -> None:
        self.value = val

    def __call__(self) -> Any:
        return self.value


class _Material:
    def __init__(self) -> None:
        self.density = type("D", (), {"option": _Leaf(), "value": _Leaf()})()
        self.viscosity = type("V", (), {"option": _Leaf(), "value": _Leaf()})()
        self.molecular_weight = type("MW", (), {"value": _Leaf()})()
        self.mass_diffusivity = type("MD", (), {"option": _Leaf(), "value": _Leaf()})()


class _Collection:
    def __init__(self, initial: dict[str, Any]) -> None:
        self._items = dict(initial)

    def get_object_names(self) -> list[str]:
        return list(self._items.keys())

    def make_a_copy(self, *, from_: str, to: str) -> None:
        assert from_ in self._items
        self._items[to] = _Material()

    def __getitem__(self, key: str) -> Any:
        return self._items[key]


class _FakeSession:
    def __init__(self) -> None:
        self.tui_calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail_interp = False

        class _TuiMat:
            def __init__(self, log: list) -> None:
                self._log = log

            def change_create(self, *args: Any) -> None:
                self._log.append(("change_create", args))

        class _TuiInterp:
            def __init__(self, parent: _FakeSession) -> None:
                self._parent = parent

            def read_data(self, *args: Any) -> None:
                self._parent.tui_calls.append(("interpolate.read_data", args))
                if self._parent.fail_interp:
                    raise RuntimeError("mock TUI read failure")

        self.tui = type(
            "TUI",
            (),
            {
                "define": type("Def", (), {"materials": _TuiMat(self.tui_calls)})(),
                "file": type("File", (), {"interpolate": _TuiInterp(self)})(),
            },
        )()

        fluid_mats = _Collection({"air": _Material()})
        mix_mats = _Collection({"mixture-template": _Material()})
        cz_fluid = _Collection({"fluid": type("CZ", (), {"general": type("G", (), {"material": _Leaf("air")})()})()})
        self._disc_state = {
            "pressure": "standard",
            "mom": "first-order-upwind",
            "k": "first-order-upwind",
            "epsilon": "first-order-upwind",
            "species-0": "first-order-upwind",
        }
        disc_leaf = _Leaf(dict(self._disc_state))

        self.settings = type(
            "Settings",
            (),
            {
                "setup": type(
                    "Setup",
                    (),
                    {
                        "models": type(
                            "Models",
                            (),
                            {
                                "species": type(
                                    "Sp",
                                    (),
                                    {
                                        "model": type("M", (), {"option": _Leaf("off")})(),
                                        "reactions": type("R", (), {"enable_volumetric_reactions": _Leaf(True)})(),
                                    },
                                )(),
                                "energy": type("En", (), {"enabled": _Leaf(True)})(),
                            },
                        )(),
                        "materials": type("Mats", (), {"fluid": fluid_mats, "mixture": mix_mats})(),
                        "cell_zone_conditions": type("CZC", (), {"fluid": cz_fluid})(),
                    },
                )(),
                "solution": type(
                    "Sol",
                    (),
                    {
                        "methods": type("Meth", (), {"discretization_scheme": disc_leaf})(),
                    },
                )(),
            },
        )()


class SpeciesAndOfflineTests(unittest.TestCase):
    def test_configure_two_species_mixture_uses_tui_and_disables_energy(self) -> None:
        sess = _FakeSession()
        res = configure_two_species_mixture(
            sess,
            tracer_name="sf6",
            tracer_rho=5.52,
            tracer_mu=1.64e-5,
            tracer_mw=146.05,
            diffusivity_m2_s=9.8e-6,
        )
        self.assertEqual(res["species_order"], ["sf6", "smoke"])
        self.assertFalse(sess.settings.setup.models.energy.enabled())
        self.assertEqual(sess.settings.setup.cell_zone_conditions.fluid["fluid"].general.material(), "mixture-template")
        self.assertEqual(len(sess.tui_calls), 1)
        cmd, args = sess.tui_calls[0]
        self.assertEqual(cmd, "change_create")
        self.assertEqual(args[3:6], ("2", "sf6", "smoke"))
        mix = sess.settings.setup.materials.mixture["mixture-template"]
        self.assertEqual(mix.density.option(), "volume-weighted-mixing-law")
        self.assertEqual(mix.viscosity.option(), "mass-weighted-mixing-law")
        self.assertAlmostEqual(mix.mass_diffusivity.value(), 9.8e-6)

    def test_set_discretization_schemes_uses_dict_set_state(self) -> None:
        sess = _FakeSession()
        updated = set_discretization_schemes(sess, second_order=True)
        self.assertEqual(updated["pressure"], "second-order")
        self.assertEqual(updated["mom"], "second-order-upwind")
        self.assertEqual(updated["species-0"], "second-order-upwind")
        self.assertEqual(sess.settings.solution.methods.discretization_scheme(), updated)

    def test_read_interpolation_strict_passes_ok_and_fails_loudly(self) -> None:
        sess = _FakeSession()
        with tempfile.TemporaryDirectory() as td:
            ip = Path(td) / "flow.ip"
            ip.write_text("dummy", encoding="utf-8")
            read_interpolation_strict(sess, ip)
            self.assertEqual(sess.tui_calls[-1][0], "interpolate.read_data")
            self.assertEqual(sess.tui_calls[-1][1][0], "ok")

            sess.fail_interp = True
            with self.assertRaises(RuntimeError):
                read_interpolation_strict(sess, ip)

        with self.assertRaises(FileNotFoundError):
            read_interpolation_strict(sess, Path(td) / "missing.ip")

    def test_read_h5_species_mass_fraction_reads_exact_2d_column(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dat = Path(td) / "case.dat.h5"
            col0 = np.array([0.0, 9.5e-6, 1.0], dtype=np.float64)
            col1 = 1.0 - col0
            with h5py.File(dat, "w") as hf:
                hf.create_dataset("results/1/phase-1/cells/SV_Y/1", data=np.column_stack([col0, col1]))
            got0 = read_h5_species_mass_fraction(dat, species_index=0)
            got1 = read_h5_species_mass_fraction(dat, species_index=1)
            np.testing.assert_allclose(got0, col0)
            np.testing.assert_allclose(got1, col1)
            with self.assertRaises(IndexError):
                read_h5_species_mass_fraction(dat, species_index=2)

    def test_mass_to_volume_and_dilution_error_math(self) -> None:
        # 2 ppm SF6 by volume -> mass fraction ~ 2e-6 * 5.52 / 1.16
        x_target = 2.0e-6
        y_sf6 = (x_target * 5.52) / (x_target * 5.52 + (1.0 - x_target) * 1.16)
        x_back = float(mass_to_volume_fraction(np.array([y_sf6]), rho_tracer=5.52, rho_bulk=1.16)[0])
        self.assertAlmostEqual(x_back, x_target, places=12)

        q_true = 685.8
        a_mesh = 6.21782757e-5
        v_tr = 21.55
        v_t1 = v_tr * a_mesh
        x_exact = v_t1 / (q_true + v_t1)
        out = compute_tracer_dilution_error(
            v_tracer_m_s=v_tr,
            tracer_mesh_area_m2=a_mesh,
            q_true_m3_s=q_true,
            x_sampled_vol_frac=x_exact,
        )
        self.assertAlmostEqual(out["rel_err_pct"], 0.0, places=9)
        self.assertAlmostEqual(out["q_meas_m3_s"], q_true, places=6)

    def test_new_pitfalls_registered_and_valid(self) -> None:
        raw = json.loads((ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "data" / "pitfalls.json").read_text(encoding="utf-8"))
        ids = {p["id"] for p in raw["pitfalls"]}
        expected = {
            "PF-SPECIES-VOLUMETRIC-CAR",
            "PF-OUTLET-BACKFLOW-SPECIES",
            "PF-DISC-ATTR-ASSIGN",
            "PF-SI-RETURNS-NONE",
            "PF-INTERP-READ-OK",
            "PF-VTK-CFF-2D-SVY",
        }
        self.assertTrue(expected.issubset(ids), f"Missing pitfalls: {expected - ids}")


if __name__ == "__main__":
    unittest.main()
