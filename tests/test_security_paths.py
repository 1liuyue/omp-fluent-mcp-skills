"""P1 tests for path confinement, TOCTOU staging, minimal env, and AST allowlist."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from omp_platform.security import (
    AstSecurityError,
    PathSecurityError,
    build_minimal_env,
    resolve_confined_path,
    stage_verified_input,
    validate_ast_snippet,
)
from omp_platform.store import sha256_file


class TestSecurityPaths(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.outside = Path(self._tmp.name) / "outside"
        self.outside.mkdir()
        self.sample = self.root / "input.step"
        self.sample.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_confined_path(self) -> None:
        resolved = resolve_confined_path(self.sample, [self.root], must_exist=True)
        self.assertEqual(resolved, Path(os.path.realpath(str(self.sample))))

    def test_rejects_unc_paths(self) -> None:
        with self.assertRaises(PathSecurityError):
            resolve_confined_path("\\\\server\\share\\file.step", [self.root])
        with self.assertRaises(PathSecurityError):
            resolve_confined_path("//server/share/file.step", [self.root])

    def test_rejects_ads_colon(self) -> None:
        with self.assertRaises(PathSecurityError):
            resolve_confined_path(f"{self.sample}:hidden", [self.root])

    def test_rejects_windows_drive_relative(self) -> None:
        with self.assertRaises(PathSecurityError):
            resolve_confined_path("E:relative\\secret.txt", [self.root])

    def test_rejects_parent_escape(self) -> None:
        escape = self.root / ".." / "outside" / "secret.txt"
        with self.assertRaises(PathSecurityError):
            resolve_confined_path(escape, [self.root])

    def test_rejects_reparse_point_even_within_allowed_root(self) -> None:
        # Exercise the component check even on hosts that cannot create links.
        link = self.root / "memory"
        with patch("omp_platform.security.paths._is_reparse_or_symlink", side_effect=lambda p: p == link):
            with self.assertRaises(PathSecurityError):
                resolve_confined_path(link / "card.md", [self.root])

    def test_rejects_windows_junction_or_symlink(self) -> None:
        link_path = self.root / "linked_outside"
        created = False
        if sys.platform == "win32":
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(self.outside)],
                capture_output=True,
                text=True,
            )
            created = res.returncode == 0
        else:
            os.symlink(self.outside, link_path)
            created = True

        if not created:
            self.skipTest("Unable to create junction/symlink in current environment")

        target_inside_link = link_path / "data.txt"
        (self.outside / "data.txt").write_text("secret", encoding="utf-8")
        with self.assertRaises(PathSecurityError):
            resolve_confined_path(target_inside_link, [self.root])

    def test_stage_verified_input_checks_sha256(self) -> None:
        staging = Path(self._tmp.name) / "staging"
        expected = sha256_file(self.sample)
        staged, digest = stage_verified_input(
            src_path=self.sample,
            allowed_src_roots=[self.root],
            staging_dir=staging,
            expected_sha256=expected,
        )
        self.assertEqual(digest, expected)
        self.assertTrue(staged.is_file())

        with self.assertRaises(PathSecurityError):
            stage_verified_input(
                src_path=self.sample,
                allowed_src_roots=[self.root],
                staging_dir=staging,
                expected_sha256="0" * 64,
            )

        # Staging directly onto source directory is refused
        with self.assertRaises(PathSecurityError):
            stage_verified_input(
                src_path=self.sample,
                allowed_src_roots=[self.root],
                staging_dir=self.root,
            )

    def test_minimal_env_strips_secrets_and_proxies(self) -> None:
        fake_env = {
            "PATH": "/usr/bin",
            "OPENAI_API_KEY": "sk-secret",
            "HTTPS_PROXY": "http://proxy:8080",
            "ANSYSLMD_LICENSE_FILE": "1055@localhost",
            "TEMP": "/tmp",
        }
        clean = build_minimal_env(base_env=fake_env, extra={"CUSTOM_FLAG": "1"})
        self.assertIn("PATH", clean)
        self.assertIn("TEMP", clean)
        self.assertEqual(clean["CUSTOM_FLAG"], "1")
        self.assertEqual(clean["NO_PROXY"], "*")
        self.assertNotIn("OPENAI_API_KEY", clean)
        self.assertNotIn("HTTPS_PROXY", clean)
        self.assertNotIn("ANSYSLMD_LICENSE_FILE", clean)

    def test_ast_snippet_validator(self) -> None:
        validate_ast_snippet("x = [i * 2 for i in range(5)]\nresult = sum(x)")
        for bad in (
            "import os",
            "import builtins",
            "import io",
            "import winreg",
            "import multiprocessing",
            "import signal",
            "from subprocess import run",
            "eval('1+1')",
            "fn = eval\nfn('1+1')",
            "open('secret.txt')",
            "().__class__.__mro__",
            "getattr((), '_' + '_class_' + '_')",
            "x = __builtins__",
            "def f(g):\n    return g.gi_frame.f_builtins",
            "def f(c):\n    return c.cr_frame.f_globals",
        ):
            with self.assertRaises(AstSecurityError, msg=bad):
                validate_ast_snippet(bad)


if __name__ == "__main__":
    unittest.main()
