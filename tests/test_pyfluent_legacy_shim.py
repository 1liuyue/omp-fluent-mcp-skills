from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pyfluent_legacy_shim  # noqa: E402


class LegacyShimTest(unittest.TestCase):
    def test_install_is_idempotent(self):
        first = pyfluent_legacy_shim.install()
        second = pyfluent_legacy_shim.install()
        self.assertEqual(set(first), set(second))
        for path, resolution in second.items():
            self.assertTrue(
                resolution.startswith("already "),
                f"{path} was re-registered instead of reused: {resolution}",
            )

    def test_every_rewritten_path_resolves_with_the_needed_symbols(self):
        pyfluent_legacy_shim.install()
        report = pyfluent_legacy_shim.verify()
        self.assertTrue(report, "verify() returned nothing")
        for path, result in report.items():
            self.assertTrue(result["ok"], f"{path}: {result}")
            for symbol, present in result["symbols"].items():
                self.assertTrue(present, f"{path} is missing {symbol}")

    def test_naming_strategy_rewrite_matches_core_behaviour(self):
        pyfluent_legacy_shim.install()
        legacy = sys.modules["ansys.fluent.core.fields.live_field_data"]
        from ansys.fluent.core._variable_strategies.field import FluentFieldDataNamingStrategy

        self.assertEqual(
            legacy._to_field_name_str("pressure"),
            FluentFieldDataNamingStrategy().to_string("pressure"),
        )

    def test_stub_forwards_unknown_attributes_to_the_modern_module(self):
        pyfluent_legacy_shim.install()
        legacy = sys.modules["ansys.fluent.core.fields.field_data_interfaces"]
        modern = sys.modules["ansys.fluent.core.fields.field_data"]
        forwarded = [name for name in dir(modern) if name.startswith("Live")]
        if not forwarded:
            self.skipTest("modern module exposes no Live* attribute to forward")
        self.assertIs(getattr(legacy, forwarded[0]), getattr(modern, forwarded[0]))

    def test_core_imports_are_unchanged_by_the_shim(self):
        pyfluent_legacy_shim.install()
        import ansys.fluent.core as core

        self.assertTrue(hasattr(core, "launch_fluent"))


class ShimCliTest(unittest.TestCase):
    def test_check_reports_json(self):
        import subprocess

        process = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "pyfluent_legacy_shim.py"), "--check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        payload = json.loads(process.stdout)
        self.assertIn("installed", payload)
        self.assertTrue(all(entry["ok"] for entry in payload["verified"].values()))


if __name__ == "__main__":
    unittest.main()
