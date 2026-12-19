"""Phase 2A regressions: setup merges explicit fields, dry-run is side-effect free."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from omp_fluent_mcp.config import OmpFluentConfig
from omp_fluent_mcp.setup_cli import run_setup


def _fake_v242(root: Path) -> Path:
    fake = root / "ANSYS" / "v242"
    (fake / "fluent").mkdir(parents=True, exist_ok=True)
    return fake


def _full_setup(root: Path, cfg_path: Path, fake_v242: Path) -> dict:
    from omp_fluent_mcp.setup_cli import run_setup

    return run_setup(
        ansys_root=str(fake_v242),
        workspace=str(root / "ws1"),
        profile_dir=str(root / "prof1"),
        license_file=str(root / "license.dat"),
        policy="strict",
        tool_profile="full",
        dpf_python="D:/envs/dpf/Scripts/python.exe",
        workbench_python="D:/envs/wb/Scripts/python.exe",
        pvpython="D:/pv/bin/pvpython.exe",
        config_path=cfg_path,
    )


class SetupConfigMergeTests(unittest.TestCase):
    def test_rerun_without_arguments_preserves_effective_config(self) -> None:
        from omp_fluent_mcp.config import load_config
        from omp_fluent_mcp.setup_cli import run_setup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = _fake_v242(root)
            cfg_path = root / "cfg" / "config.toml"
            _full_setup(root, cfg_path, fake)
            before = load_config(cfg_path)
            self.assertIsNotNone(before)
            result = run_setup(config_path=cfg_path)
            after = load_config(cfg_path)
            self.assertEqual(result["status"], "OK")
            self.assertFalse(result["changed"])
            self.assertEqual(result["changes"], {})
            self.assertEqual(before, after)

    def test_workspace_only_change_keeps_other_references(self) -> None:
        from omp_fluent_mcp.config import load_config
        from omp_fluent_mcp.setup_cli import run_setup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = _fake_v242(root)
            cfg_path = root / "cfg" / "config.toml"
            _full_setup(root, cfg_path, fake)
            before = load_config(cfg_path)
            result = run_setup(
                workspace=str(root / "ws2"), config_path=cfg_path
            )
            after = load_config(cfg_path)
            self.assertEqual(result["changes"].keys(), {"workspace_root"})
            self.assertEqual(after.workspace_root, str((root / "ws2").resolve()))
            self.assertEqual(after.dpf_python, before.dpf_python)
            self.assertEqual(after.workbench_python, before.workbench_python)
            self.assertEqual(after.pvpython, before.pvpython)
            self.assertEqual(after.license_file, before.license_file)
            self.assertEqual(after.policy_mode, "strict")
            self.assertEqual(after.tool_profile, "full")

    def test_explicit_clear_and_reset_are_separate_operations(self) -> None:
        from omp_fluent_mcp.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = _fake_v242(root)
            cfg_path = root / "cfg" / "config.toml"
            _full_setup(root, cfg_path, fake)

            cleared = run_setup(
                clear_fields=["license"], config_path=cfg_path
            )
            after_clear = load_config(cfg_path)
            self.assertEqual(after_clear.license_file, "")
            self.assertEqual(after_clear.dpf_python, "D:/envs/dpf/Scripts/python.exe")
            self.assertEqual(after_clear.policy_mode, "strict")
            self.assertIn("license_file", cleared["changes"])

            reset = run_setup(
                reset=True,
                ansys_root=str(fake),
                workspace=str(root / "ws_reset"),
                profile_dir=str(root / "prof_reset"),
                config_path=cfg_path,
            )
            after_reset = load_config(cfg_path)
            self.assertEqual(after_reset.policy_mode, "standard")
            self.assertEqual(after_reset.tool_profile, "core")
            self.assertEqual(after_reset.license_file, "")
            self.assertEqual(after_reset.dpf_python, "")
            self.assertEqual(after_reset.workspace_root, str((root / "ws_reset").resolve()))
            self.assertIn("policy_mode", reset["changes"])

            with self.assertRaises(ValueError):
                run_setup(
                    clear_fields=["license"],
                    license_file="D:/x.dat",
                    config_path=cfg_path,
                )

    def test_dry_run_reports_redacted_diff_without_side_effects(self) -> None:
        from omp_fluent_mcp.setup_cli import run_setup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = _fake_v242(root)
            cfg_path = root / "nodir" / "config.toml"
            prof = root / "no_prof"
            ws = root / "no_ws"
            result = run_setup(
                ansys_root=str(fake),
                workspace=str(ws),
                profile_dir=str(prof),
                license_file="D:/secret/license.dat",
                policy="strict",
                tool_profile="full",
                config_path=cfg_path,
                dry_run=True,
            )
            self.assertTrue(result["dry_run"])
            self.assertTrue(result["changed"])
            self.assertEqual(result["changes"]["license_file"]["new"], "<redacted>")
            self.assertEqual(result["changes"]["policy_mode"]["new"], "strict")
            self.assertFalse(cfg_path.exists())
            self.assertFalse(cfg_path.parent.exists())
            self.assertFalse(prof.exists())
            self.assertFalse(ws.exists())

            written = run_setup(
                ansys_root=str(fake),
                workspace=str(ws),
                profile_dir=str(prof),
                license_file="D:/secret/license.dat",
                policy="strict",
                tool_profile="full",
                config_path=cfg_path,
            )
            self.assertFalse(written["dry_run"])
            self.assertTrue(cfg_path.is_file())
            self.assertTrue(prof.is_dir())
            self.assertTrue(ws.is_dir())

    def test_old_config_without_optional_section_is_accepted(self) -> None:
        from omp_fluent_mcp.config import load_config, save_config
        from omp_fluent_mcp.setup_cli import run_setup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = _fake_v242(root)
            cfg_path = root / "cfg" / "config.toml"
            _full_setup(root, cfg_path, fake)
            text = cfg_path.read_text(encoding="utf-8")
            head, _, _ = text.partition("[optional]")
            cfg_path.write_text(head.rstrip() + "\n", encoding="utf-8")
            result = run_setup(
                workspace=str(root / "ws_legacy"), config_path=cfg_path
            )
            self.assertEqual(result["status"], "OK")
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.workspace_root, str((root / "ws_legacy").resolve()))
            self.assertEqual(loaded.dpf_python, "")
            self.assertEqual(loaded.policy_mode, "strict")

    def test_failed_save_keeps_previous_config(self) -> None:
        from omp_fluent_mcp.config import save_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            cfg_path.write_text("old-content\n", encoding="utf-8")
            cfg = OmpFluentConfig()
            with mock.patch("omp_fluent_mcp.config.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    save_config(cfg, cfg_path)
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), "old-content\n")
            self.assertFalse(cfg_path.with_suffix(".toml.tmp").exists())

    def test_cli_setup_dry_run_and_fresh_defaults(self) -> None:
        from omp_fluent_mcp.cli import main
        from omp_fluent_mcp.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = _fake_v242(root)
            cfg_path = root / "cfg" / "config.toml"
            prof = root / "prof"
            ws = root / "ws"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(
                    [
                        "setup",
                        "--ansys-root",
                        str(fake),
                        "--workspace",
                        str(ws),
                        "--profile-dir",
                        str(prof),
                        "--config",
                        str(cfg_path),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0, out.getvalue())
            preview = json.loads(out.getvalue())
            self.assertTrue(preview["dry_run"])
            self.assertFalse(cfg_path.exists())

            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(
                    [
                        "setup",
                        "--ansys-root",
                        str(fake),
                        "--workspace",
                        str(ws),
                        "--profile-dir",
                        str(prof),
                        "--config",
                        str(cfg_path),
                    ]
                )
            self.assertEqual(rc, 0, out.getvalue())
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.policy_mode, "standard")
            self.assertEqual(loaded.tool_profile, "core")


if __name__ == "__main__":
    unittest.main()
