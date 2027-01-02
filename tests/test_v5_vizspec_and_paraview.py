"""Black-box tests for VizSpec, the portable audit and pvbatch/1."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image


def substitute():
    """Run this checked-in fixture in a real, isolated Python child."""
    import time

    job = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    if (sys.argv[1] != "--job" or os.getenv("VIZ_PRIVATE_TOKEN") or sys.stdin.read()
            or job["title"] != "实验 A & B" or Path(job["input_path"]).read_bytes() != b"input"):
        return 8
    mode = job["field_name"]
    if mode == "error":
        return 7
    if mode == "missing":
        return 0
    if mode == "wait":
        import subprocess
        child = subprocess.Popen([sys.executable, __file__, "--sleep"], stdin=subprocess.DEVNULL)
        Path(job["input_path"]).with_suffix(".pid").write_text(str(child.pid))
        time.sleep(30)
    size = (40, 30) if mode == "wrong" else job["resolution"]
    Image.linear_gradient("L").resize(size).save(job["output_png"])
    return 0


if __name__ == "__main__" and "--sleep" in sys.argv:
    import time
    time.sleep(30)
    raise SystemExit(0)

if __name__ == "__main__" and "--job" in sys.argv:
    raise SystemExit(substitute())


import numpy as np

from omp_platform.verdicts import Verdict
from omp_platform.viz import (
    COMPOSITE_TEMPLATES, MACROS, SINGLE_FIGURE_TYPES, ColorbarGroup, DifferenceRef,
    FieldData, FieldRef, GridSlot, Layout, PVBatch, Panel, ReferenceOverlay, VizSpec,
    audit_figure_manifest, check_image_content, compile_viz, difference, effective_dpi,
    execute_pvbatch, expand_macro, figure_audit, probe_pvpython,
)
from omp_platform.viz.solve_figures import render_declarative, render_solution


def ref(name="p", unit="Pa", run="A"):
    return FieldRef(run_id=run, observation_id=name, field_id="p", unit=unit)


def panel(name="p", source=None, col=0, row=0, kind="contour_2d", group=None, **opts):
    return Panel(panel_id=name, slot=GridSlot(row=row, col=col), sources=[source or ref()],
                 renderer_id=kind, colorbar_group=group, **opts)


def overlay(**options):
    return ReferenceOverlay(**dict(dict(panel_id="profile", label="Experiment", style="errorbar",
                                        x_unit="m", y_unit="Pa", source_sha256="a"*64,
                                        x_values=[.2, .5, .8], y_values=[.5, 1., .6],
                                        y_err=[.08, .1, .07]), **options))


def resolve(r):
    return dict(unit=r.unit, values=[-2., 1., 4.])


class TestS7(unittest.TestCase):
    def shared(self, other="Pa", values=(-5, 1, 9), **opts):
        group = ColorbarGroup(**dict(dict(group_id="g", unit="Pa", colormap="viridis"), **opts))
        spec = VizSpec(layout=Layout(cols=2), colorbar_groups=[group],
                       panels=[panel(group="g"), panel("q", ref("q", other), 1, group="g")])
        return compile_viz(spec, lambda r: dict(unit=r.unit, values=values if r.observation_id == "q" else [2]))

    def test_global_extrema(self):
        result = self.shared()
        self.assertEqual(result.scales[0].bounds, (-5, 9))
        self.assertTrue(self.shared(values=[2]).scales[0].constant_field)
        for bounds in [(-4, 9), (-5, 8)]:
            with self.assertRaisesRegex(ValueError, "VIZ_RANGE_CLIPPED"):
                self.shared(requested_range=bounds)
        with self.assertRaisesRegex(ValueError, "VIZ_RANGE_CLIPPED"):
            self.shared(values=[0]*9999+[1000], requested_range=(0, 999))
        for unit, error in [("K", "DIMENSION_MISMATCH"), ("kPa", "UNIT_MISMATCH"), ("", "UNKNOWN_UNIT")]:
            with self.assertRaisesRegex(ValueError, error):
                self.shared(unit)
        for values in [[], [np.nan], [1, np.inf], [-np.inf]]:
            with self.assertRaisesRegex(ValueError, "VIZ_NONFINITE|VIZ_EMPTY_FIELD"):
                self.shared(values=values)
        for cmap in ("jet", "rainbow", "unknown"):
            with self.assertRaisesRegex(ValueError, "VIZ_COLORMAP_UNSAFE"):
                self.shared(colormap=cmap)
        for values in [[-1, 1], [0, 3]]:
            with self.assertRaisesRegex(ValueError, "VIZ_SCALE_INVALID"):
                self.shared(values=values, scale="log")
        self.assertEqual(self.shared(values=[1, 4], scale="log").scales[0].bounds, (1, 4))

    def test_layout_and_drift(self):
        def compile_panels(*panels, **layout):
            return compile_viz(VizSpec(layout=Layout(**layout), panels=panels), resolve)

        for p in [panel(font_pt=5.99), panel(font_pt=8, style={"scale_factor": .5})]:
            with self.assertRaisesRegex(ValueError, "VIZ_FONT_TOO_SMALL"):
                compile_panels(p)
        plan = compile_panels(panel(font_pt=6))
        self.assertEqual(plan.boxes[0].font_pt, 6)
        with self.assertRaisesRegex(ValueError, "VIZ_PLAN_DRIFT"):
            plan.model_copy(update={"fields": ()}).verify()
        with self.assertRaises(ValueError):
            plan.fields[0].data.unit = "K"
        with self.assertRaisesRegex(ValueError, "VIZ_PANEL_LIMIT"):
            compile_panels(*[panel(str(i)) for i in range(17)])
        for items in [(panel(), panel("q")), (panel(col=1),), (panel(row=-1),)]:
            with self.assertRaisesRegex(ValueError, "VIZ_LAYOUT_INVALID"):
                compile_panels(*items)
        with self.assertRaisesRegex(ValueError, "VIZ_PANEL_TOO_SMALL"):
            compile_panels(panel(title="T"), width_pt=180, height_pt=120)
        for key in ["script", "path", "cmd", "vmin", "clim", "exec"]:
            with self.assertRaises(ValueError):
                panel(style={key: "x"})
        with self.assertRaises(ValueError):
            panel(kind="python")

    def test_overlay(self):
        for error in [-1, np.nan, np.inf]:
            with self.assertRaisesRegex(ValueError, "VIZ_OVERLAY_INVALID"):
                overlay(y_err=[error, 1, 1])
        for bad in [overlay(y_unit="kPa"), overlay(x_unit="mm"), overlay(panel_id="absent")]:
            with self.assertRaisesRegex(ValueError, "VIZ_OVERLAY_INVALID"):
                compile_viz(VizSpec(layout=Layout(), panels=[panel("profile", kind="xy_profile")],
                                    reference_overlays=[bad]), resolve)

    def test_difference(self):
        a, b = ref(), ref(run="B")
        points = [[0], [1], [2], [3]]
        data = {"A": dict(unit="Pa", values=[1, 4, 3, 2], points_m=points),
                "B": dict(unit="Pa", values=[4, 2, 3, 7], points_m=points)}
        delta = DifferenceRef(lhs=b, rhs=a)

        def read(r):
            return data[r.run_id]

        for reverse in (False, True):
            if reverse:
                data["B"].update(points_m=points[::-1], values=[7, 3, 2, 4])
            plan = compile_viz(VizSpec(layout=Layout(), panels=[panel(source=delta)]), read)
            self.assertEqual(plan.fields[0].data.values, (3, -2, 0, 5))
            self.assertEqual(plan.scales[0].bounds, (-5, 5))
        data["A"].update(values=[1, 2], points_m=[[0], [3]])
        with self.assertRaisesRegex(ValueError, "VIZ_SUPPORT_MISMATCH"):
            difference(delta, read)
        mapped = difference(DifferenceRef(lhs=b, rhs=a, alignment="mapped"), read)
        self.assertAlmostEqual(mapped.values[1], 2/3)
        data["A"].update(values=[1]*4, points_m=points, unit="kPa")
        mixed = DifferenceRef(lhs=b, rhs=ref(unit="kPa"))
        with self.assertRaisesRegex(ValueError, "VIZ_UNIT_MISMATCH"):
            difference(mixed, read)
        self.assertEqual(difference(mixed.model_copy(update={"output_unit": "Pa"}), read).values[0], -996)
        data["A"].update(values=[0]*4, unit="degC")
        data["B"].update(values=[274.15]*4, unit="K")
        temp = DifferenceRef(lhs=ref(unit="K", run="B"), rhs=ref(unit="degC"), output_unit="K")
        self.assertEqual(difference(temp, read).values, (1.,)*4)

    def test_postop_samples(self):
        from omp_platform.post.postop import PostOp
        from tests.test_v5_postop_dag import SPEC, fixture, node

        with tempfile.TemporaryDirectory() as root:
            cas, dat = Path(root)/"case.cas.h5", Path(root)/"data.dat.h5"
            fixture(cas, dat)
            results = PostOp(cas, dat, spec=SPEC, step_size_m=.1).execute(dict(
                path=node("SV_P", "sample", dict(kind="streamline", seeds_m=[[.1, .2, .5]])),
                line=node("SV_P", "sample", dict(kind="line", start_m=[.2, .2, .2],
                                                end_m=[1.5, .2, .2], samples=5))))
            path = FieldData.from_postop(results["path"], "Pa")
            line = FieldData.from_postop(results["line"], "Pa")
            self.assertAlmostEqual(path.values[path.paths[0][1]], 1.6)
            self.assertAlmostEqual(line.values[-1], 15.)

    def test_all_macros(self):
        self.assertEqual(set(MACROS), set(SINGLE_FIGURE_TYPES) | set(COMPOSITE_TEMPLATES))
        self.assertTrue(MACROS)
        signatures = set()
        for name in MACROS:
            with self.subTest(name=name):
                count = COMPOSITE_TEMPLATES[name].panels if name in COMPOSITE_TEMPLATES else 1
                refs = [ref(str(i)) for i in range(count-int(name in {"branch_difference_map", "hotspot_inset_closeup"}))]
                overlays = [overlay()] if name == "validation_vs_experiment" else []
                spec = expand_macro(name, sources=refs, reference_overlays=overlays)
                self.assertEqual(len(spec.panels), count)
                signatures.add(tuple((p.panel_id, p.renderer_id) for p in spec.panels))
                if name == "branch_difference_map":
                    self.assertEqual(spec.panels[-1].sources[0], DifferenceRef(lhs=refs[1], rhs=refs[0]))
                if name == "hotspot_inset_closeup":
                    self.assertEqual(spec.panels[-1].style.zoom, "maximum")
                if name == "validation_vs_experiment":
                    self.assertEqual(spec.reference_overlays, tuple(overlays))
                compile_viz(spec, lambda r: dict(unit="Pa", points_m=[[0, 0], [1, 0]],
                                                  vectors=[[1, 2], [2, 1]], values=[1, 2]))
                with self.assertRaisesRegex(ValueError, "VIZ_MACRO_ARGS"):
                    expand_macro(name)
        self.assertEqual(len(signatures), len(MACROS))
        with self.assertRaisesRegex(ValueError, "VIZ_UNKNOWN_MACRO"):
            expand_macro("other")


def complex_fixture():
    import pyvista as pv

    grid = pv.ImageData(dimensions=(15, 15, 15), spacing=(1/7,)*3, origin=(-1.,)*3)
    x, y, z = grid.points.T
    grid["p"] = x+y+z
    grid["r"] = x*x+y*y+z*z
    cut = grid.slice(normal=(1, 2, -1), origin=(0, 0, 0))
    shell = grid.contour([.64], scalars="r")
    face = grid.slice(normal="z", origin=(0, 0, 0))
    baseline = FieldData.from_mesh(face, "p", "Pa")
    face["p"] = face["p"] + face.points[:, 0]
    candidate = FieldData.from_mesh(face, "p", "Pa")
    t = np.linspace(0., 1., 80)
    paths = []
    for phase in np.arange(5)*2*np.pi/5:
        angle = 6*t + phase
        xyz = np.column_stack((np.cos(angle), np.sin(angle), 3*t))
        paths.append(dict(points_m=xyz.tolist(), values=(2*t-1).tolist(), termination="max_steps", steps=79))
    profile = dict(points_m=t[:, None].tolist(), values=np.sin(t*np.pi).tolist(), requested=80, outside=[])
    fields = {ref("plane"): FieldData.from_mesh(cut, "p", "Pa"),
              ref("iso"): FieldData.from_mesh(shell, "p", "Pa"),
              ref("path"): FieldData.from_postop(paths, "Pa"),
              ref("line"): FieldData.from_postop(profile, "Pa"),
              ref(): baseline, ref(run="B"): candidate}
    delta = DifferenceRef(lhs=ref(run="B"), rhs=ref())
    spec = VizSpec(layout=Layout(rows=2, cols=3, width_pt=648, height_pt=360, font_pt=7),
                   panels=[panel("cut", ref("plane"), 0, 0, "slice_3d", "p", title="Oblique section"),
                           panel("iso", ref("iso"), 1, 0, "iso_surface_3d", "p", title="Isosurface"),
                           panel("path", ref("path"), 2, 0, "streamline_3d", "p", title="Streamlines"),
                           panel("profile", ref("line"), 0, 1, "xy_profile", title="Profile"),
                           panel("base", ref(), 1, 1, title="Baseline A"),
                           panel("delta", delta, 2, 1, title="Difference B - A")],
                   colorbar_groups=[ColorbarGroup(group_id="p", unit="Pa", colormap="viridis")],
                   reference_overlays=[overlay()])
    return spec, fields.__getitem__


class TestAudit(unittest.TestCase):
    def test_paper_figure(self):
        spec, read = complex_fixture()
        with tempfile.TemporaryDirectory() as root:
            result = render_declarative(spec, read, root)
            self.assertEqual(result["verdict"], Verdict.EVIDENCE_COMPLETE)
            with Image.open(result["image_path"]) as image:
                self.assertGreaterEqual(image.width/(648/72), 600)
                self.assertGreaterEqual(image.height/(360/72), 600)
            self.assertEqual(len(result["qc"]["content"]), 6)
            self.assertEqual(len(result["qc"]["colors"]), 3)
            self.assertEqual(result["qc"]["text"]["collision_count"], 0)
            self.assertFalse(list(Path(root).rglob("*.py")))
            manifest = Path(result["manifest_path"])
            self.assertEqual(audit_figure_manifest(manifest)["verdict"], Verdict.EVIDENCE_COMPLETE)
            data = json.loads(manifest.read_bytes())
            data["figures"][0]["image_sha256"] = "0"*64
            manifest.write_text(json.dumps(data))
            self.assertEqual(audit_figure_manifest(manifest)["verdict"], Verdict.FAIL)
            with self.assertRaisesRegex(ValueError, "VIZ_MANIFEST_DRIFT"):
                figure_audit(compile_viz(spec, read), manifest, result["manifest_sha256"])

    def test_macro_dispatch_stays_exploratory(self):
        from omp_platform.store import RunStore

        with tempfile.TemporaryDirectory() as root:
            store = RunStore(root)
            result = render_solution(store, "curve", "xy_profile", "slide-16x9", sources=[ref()],
                                     resolver=lambda r: dict(unit=r.unit, values=[1, 3, 2],
                                                             points_m=[[0], [1], [2]]))
            self.assertFalse(result["delivery_eligible"])
            self.assertTrue(Path(result["image_path"]).is_relative_to(Path(root)/"work"))
            self.assertFalse((Path(root)/"result").exists())
            self.assertGreaterEqual(result["qc"]["dpi_effective"], 300)

    def test_forgery(self):
        white = np.full((300, 400, 3), 255, np.uint8)
        dot = white.copy()
        dot[0, 0] = 0
        hidden = np.zeros((300, 400, 4), np.uint8)
        hidden[100:, :, 0] = 255
        for pixels in (white, white*0, dot, hidden):
            self.assertEqual(check_image_content(pixels)["verdict"], Verdict.FAIL)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"low.png"
            Image.linear_gradient("L").resize((400, 300)).save(path, dpi=(600, 600))
            with Image.open(path) as image:
                self.assertAlmostEqual(image.info["dpi"][0], 600, places=1)
                self.assertEqual(effective_dpi(image.size, 288, 216), 100)


class TestParaView(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root/"输入 A.vtk").write_bytes(b"input")
        self.args = dict(input_path="输入 A.vtk", output_png="输出 B.png", title="实验 A & B",
                         field_name="p", width_pt=72, height_pt=36)
        self.old = self.root/"输出 B.png"
        self.old.write_bytes(b"stale")

    def test_configured_without_path(self):
        from omp_platform.viz.renderer import detect_render_backends
        config = self.root/"config.toml"
        config.write_text("pvpython = "+json.dumps(sys.executable), encoding="utf8")
        with patch.dict(os.environ, {"PATH": "", "OMP_FLUENT_CONFIG": str(config)}):
            self.assertEqual(probe_pvpython().executable, str(Path(sys.executable).resolve()))
            self.assertEqual(detect_render_backends()["paraview"], "available")
            self.assertEqual(probe_pvpython(self.root/"missing").reason, "PV_INVALID_EXECUTABLE")
            config.write_text("pvpython = 0", encoding="utf8")
            self.assertEqual(probe_pvpython().reason, "PV_INVALID_CONFIG")

    def test_missing(self):
        with patch.dict(os.environ, {"PATH": "", "OMP_FLUENT_CONFIG": str(self.root/"absent.toml")}):
            self.assertEqual(probe_pvpython().state, "unavailable")
            result = execute_pvbatch(self.args, self.root)
            self.assertEqual(result.verdict, Verdict.UNKNOWN)
            self.assertIsNone(result.image_sha256)
            self.assertIsNone(result.output_png)
        self.assertEqual(probe_pvpython(self.root/"missing").reason, "PV_INVALID_EXECUTABLE")
        self.assertEqual(self.old.read_bytes(), b"stale")

    def test_protocol(self):
        batch = PVBatch(**self.args)
        self.assertEqual(PVBatch.model_validate_json(batch.model_dump_json()), batch)
        for key in ("python", "eval", "exec", "script", "arguments"):
            with self.assertRaises(ValueError):
                PVBatch(**self.args, **{key: "1+1"})
        for key in ("input_path", "output_png"):
            for path in ("../sentinel.png", r"C:\test.png", r"\\host\share\test.png", "/tmp/out.png"):
                with self.assertRaisesRegex(ValueError, "PV_PATH_ESCAPE"):
                    PVBatch(**dict(self.args, **{key: path}))
            for c in ";&|`\n":
                with self.assertRaisesRegex(ValueError, "PV_UNSAFE_ARGUMENT"):
                    PVBatch(**dict(self.args, **{key: "bad"+c+".png"}))

    def test_link(self):
        directory = self.root/"link"
        with tempfile.TemporaryDirectory() as outside:
            try:
                directory.symlink_to(outside, target_is_directory=True)
            except OSError:
                if os.name != "nt":
                    raise
                import _winapi
                _winapi.CreateJunction(outside, str(directory))
            for key in ("input_path", "output_png"):
                with self.assertRaisesRegex(ValueError, "PV_PATH_ESCAPE"):
                    execute_pvbatch(dict(self.args, **{key: "link/out.png"}), self.root)

    @patch("omp_platform.viz.paraview_exec._WORKER", Path(__file__).resolve())
    @patch.dict(os.environ, {"VIZ_PRIVATE_TOKEN": "must-not-inherit"})
    def test_child(self):
        for mode, reason in [("missing", "PV_OUTPUT_MISSING"), ("error", "PV_EXIT_NONZERO"),
                             ("wrong", "PV_INVALID_RESOLUTION"), ("wait", "PV_TIMEOUT")]:
            result = execute_pvbatch(dict(self.args, field_name=mode), self.root, custom_path=sys.executable,
                                     timeout_s=4 if mode == "wait" else 15)
            self.assertEqual(result.reason, reason)
            if mode == "wait":
                import psutil
                pid = int((self.root/"输入 A.pid").read_text())
                try:
                    descendant = psutil.Process(pid)
                    descendant.wait(timeout=3)
                except psutil.NoSuchProcess:
                    pass
            self.assertIsNone(result.image_sha256)
            self.assertEqual(self.old.read_bytes(), b"stale")
        result = execute_pvbatch(self.args, self.root, custom_path=sys.executable)
        self.assertEqual(result.verdict, Verdict.EVIDENCE_COMPLETE)
        self.assertEqual(result.image_sha256, hashlib.sha256(self.old.read_bytes()).hexdigest())
        self.assertEqual(result.pixels, (600, 300))
        self.assertEqual(result.dpi_effective, 600)
