"""Protect public installation instructions, release boundaries and Windows CI."""
import re
from pathlib import Path
import runpy
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RELEASE = runpy.run_path(str(ROOT / "scripts/build_release.py"))


class DistributionTests(unittest.TestCase):
    def test_windows_only_and_licensed_opt_in(self):
        import yaml
        path = ROOT / ".github/workflows/guardrails.yml"
        spec = yaml.load(path.read_bytes(), Loader=yaml.BaseLoader)
        self.assertIn("workflow_dispatch", spec["on"])
        for name, job in spec["jobs"].items():
            if name == "licensed":
                self.assertIn("Windows", job["runs-on"])
                self.assertIn("inputs.live", job["if"])
                self.assertIn("refs/heads/main", job["if"])
                self.assertIn("workflow_dispatch", job["if"])
                self.assertNotIn("--case", str(job))
                self.assertEqual(job["environment"], "fluent-lab")
            else:
                self.assertEqual(job["runs-on"], "windows-latest")
                self.assertNotIn("OMP_LIVE_FLUENT", str(job))

    def test_offscreen_rendering_is_verified_before_windows_tests(self):
        import yaml
        spec = yaml.load((ROOT / ".github/workflows/guardrails.yml").read_bytes(), Loader=yaml.BaseLoader)
        steps = spec["jobs"]["offline"]["steps"]
        setup = next(i for i, s in enumerate(steps)
                     if s.get("uses", "").startswith("pyvista/setup-headless-display-action@"))
        self.assertEqual(steps[setup]["with"]["install-mesa3d-offscreen"], "true")
        smoke = next(i for i, s in enumerate(steps)
                     if "check_vtk_render.py --expect vtkOSOpenGLRenderWindow" in s.get("run", ""))
        suite = next(i for i, s in enumerate(steps) if "unittest discover" in s.get("run", ""))
        self.assertLess(setup, smoke)
        self.assertLess(smoke, suite)
        self.assertNotIn("setup-headless-display", str(spec["jobs"]["licensed"]))

    def test_public_links(self):
        pages = ["README.md", "README.zh-CN.md", "INSTALL.md", "QUICKSTART.md", "docs/README.md", "demo/README.md",
                 "docs/operations/workflow.md", "docs/operations/release.md", "docs/gallery/README.md",
                 "docs/prompts/README.md", "CONTRIBUTING.md", "SUPPORT.md", "docs/faq.md",
                 "docs/troubleshooting.md", "docs/compatibility.md"]
        for name in pages:
            page = ROOT / name
            for target in re.findall(r"\]\(([^)]+)\)", page.read_text("utf-8")):
                if not target.startswith(("https://", "#")):
                    self.assertTrue((page.parent / target.split("#")[0]).exists(), (name, target))

    def test_public_archive_is_stable_and_create_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = [Path(tmp) / s for s in ("a.zip", "b.zip")]
            files = ["LICENSE", "demo/README.md"]
            RELEASE["archive"](a, files)
            RELEASE["archive"](b, reversed(files))
            self.assertEqual(a.read_bytes(), b.read_bytes())
            with self.assertRaises(FileExistsError):
                RELEASE["archive"](a, files)
            with zipfile.ZipFile(a) as z:
                self.assertEqual(z.namelist(), files)

    def test_invalid_wheel_fails_before_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(ValueError):
                RELEASE["build"](folder / "wrong.whl", folder / "out")
            self.assertFalse((folder / "out").exists())

    def test_markdown_link_checker_rejects_missing_relative_target(self):
        checker = runpy.run_path(str(ROOT / "scripts/check_markdown_links.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("[missing](missing.md)\n", encoding="utf-8")
            self.assertEqual(checker["find_broken_links"](root), ["README.md:1: missing missing.md"])
            (root / "missing.md").write_text("ok\n", encoding="utf-8")
            self.assertEqual(checker["find_broken_links"](root), [])
