"""Numerical and publication regressions for the offline figure workflow."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from omp_platform.viz.vizspec import (
    DifferenceRef,
    FieldData,
    FieldRef,
    Panel,
    difference,
)


def ref(run="A", field="pressure", unit="Pa", obs="plane"):
    return FieldRef(run_id=run, observation_id=obs, field_id=field, unit=unit)


class PhysicalSupport(unittest.TestCase):
    def test_project_vectors_with_positions(self):
        from matplotlib.cm import ScalarMappable
        from matplotlib.figure import Figure

        from omp_platform.viz.execute import _spatial

        for u, v in [
            ([1, 0, 0], [0, 1, 0]),
            ([0, 1, 0], [0, 0, 1]),
            ([1, 0, 0], [0, 0, 1]),
            ([1, 0, 0], [0, 1, 1]),
        ]:
            p = np.array([[0, 0, 0], u, v, np.add(u, v)])
            field = FieldData(points_m=p.tolist(), vectors=[v] * 4, values=[1.0] * 4)
            panel = Panel(
                panel_id="v", renderer_id="vector_quiver", sources=[ref()], slot={"row": 0, "col": 0}
            )
            ax = Figure().subplots()
            _spatial(ax, panel, field, ScalarMappable(), False)
            q = ax.collections[0]
            np.testing.assert_allclose([q.U[0], q.V[0]], q.get_offsets()[2] - q.get_offsets()[0], atol=1e-12)
            self.assertAlmostEqual(np.hypot(q.U[0], q.V[0]), np.linalg.norm(v))

    def test_mapping_respects_actual_faces(self):
        points = [[0, 0], [1, 0], [1, 1], [0, 1], [2, 0], [3, 0], [3, 1], [2, 1]]
        rhs = FieldData(
            unit="Pa", points_m=points, faces=[[0, 1, 2, 3], [4, 5, 6, 7]], values=[10.0] * 4 + [20.0] * 4
        )

        def mapped(x):
            left = FieldData(unit="Pa", points_m=[[x, 0.5]], values=[11.0])
            return difference(
                DifferenceRef(lhs=ref(), rhs=ref("B"), alignment="mapped"),
                lambda r: left if r.run_id == "A" else rhs,
            )

        self.assertAlmostEqual(mapped(0.5).values[0], 1)
        with self.assertRaisesRegex(ValueError, "VIZ_SUPPORT_MISMATCH"):
            mapped(1.5)

    def test_coincident_wall_never_interpolated(self):
        from omp_platform.viz.field_display import plane_fields

        left = np.array([[0, 0], [1, 0], [1, 1], [0, 1]])
        polys = [left, left + [1, 0]]
        for ids in [([0, 1, 2, 3], [4, 5, 6, 7]), ([0, 1, 2, 3], [1, 5, 6, 2])]:
            fields, doc = plane_fields([(polys, [10.0, 90.0])], {}, "m", point_ids=[ids])
            if ids[1][0] == 4:
                self.assertIsNone(fields[0].samples)
                self.assertEqual(doc["panels"][0]["reason"], "coincident_boundaries")
            else:
                self.assertGreater(doc["panels"][0]["gaussian_sigma"], 0)


def case_pair(root, dim=2):
    import h5py

    from tests.test_v5_postop_dag import fixture, shard

    case, data = root / "flow.cas.h5", root / "flow.dat.h5"
    fixture(case, data, dim)
    for path in (case, data):
        with h5py.File(path, "a") as handle:
            for key in ("Version", "Solver", "Origin"):
                handle["settings/" + key] = [np.bytes_("fixture")]
    with h5py.File(case, "a") as h:
        h["meshes/1/cells/zoneTopology/id"] = [1, 2]
        h["settings/Thread Variables"] = [np.bytes_("(39 (1 fluid volume 1)\n(39 (2 solid solid 1)")]
    with h5py.File(data, "a") as h:
        h["settings/Case File"] = [np.bytes_(case.name)]
        del h["results/1/phase-2"]
        if dim == 3:
            shard(h, "results/1/phase-1/cells/SV_W/1", np.full(12, 2.0))


def document(**kwargs):
    source = dict(kind="cff", case="flow.cas.h5", coord_unit="m", zone="volume", **kwargs)
    return {
        "sources": {"A": {"plane": source}},
        "vizspec": {"macro": "contour_2d", "sources": [ref().model_dump()]},
    }


def join_cube_faces(case):
    """Make the fixture cubes conformal, keeping separate boundary and interior face spans."""
    import h5py

    from tests.test_v5_postop_dag import shard, zones

    with h5py.File(case, "a") as handle:
        mesh = handle["meshes/1"]
        points, ids = np.unique(mesh["nodes/coords/1"][:], axis=0, return_inverse=True)
        loops = ids.ravel()[mesh["faces/nodes/1/nodes"][:].reshape(-1, 4) - 1] + 1
        boundary, interior = {}, []
        for loop, owner in zip(loops, mesh["faces/c0/1"][:], strict=True):
            key = tuple(sorted(loop))
            if key in boundary:
                interior.append((*boundary.pop(key), owner))
            else:
                boundary[key] = (loop, owner)
        del mesh["nodes"], mesh["faces"]
        count = len(boundary) + len(interior)
        mesh.attrs.update(nodeCount=len(points), faceCount=count)
        shard(mesh, "nodes/coords/1", points)
        zones(mesh, "faces", ["outside", "interior"], [len(boundary), len(interior)])
        mesh["faces/zoneTopology/c1"][1] = 1
        rows = [*boundary.values(), *interior]
        group = mesh.create_group("faces/nodes/1")
        group.attrs.update(minId=1, maxId=count)
        group["nnodes"] = np.full(count, 4)
        group["nodes"] = np.concatenate([r[0] for r in rows])
        shard(mesh, "faces/c0/1", np.array([r[1] for r in rows]))
        shard(mesh, "faces/c1/1", np.array([r[2] for r in interior]), len(boundary) + 1)


class OfflineInput(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def invoke(self, doc, check=True):
        from types import SimpleNamespace

        from omp_fluent_mcp.cli_v5 import _render

        path = self.root / "test.json"
        path.write_text(json.dumps(doc), encoding="utf8")
        return _render(SimpleNamespace(vizspec=path, out=self.root / "export", backend=None, check=check))[0]

    def test_preflight_cff_and_plane(self):
        case_pair(self.root, 3)
        result = self.invoke(document(origin_m=[0.5, 0, 0], normal=[1, 0, 0]))
        self.assertEqual(result["status"], "checked")
        self.assertFalse((self.root / "export").exists())
        one = result["sources"][0]
        self.assertEqual(one["raw_range"], [5.0, 5.0])
        self.assertAlmostEqual(one["area_m2"], 4.0)
        self.assertAlmostEqual(one["area_mean"], 5.0)
        with self.assertRaisesRegex(ValueError, "VIZ_EMPTY_CUT"):
            self.invoke(document(origin_m=[4, 0, 0], normal=[1, 0, 0]))

    def test_fluent_singleton_count_attributes(self):
        import h5py

        case_pair(self.root)
        with h5py.File(self.root / "flow.cas.h5", "a") as handle:
            attrs = handle["meshes/1"].attrs
            for name in ("cellCount", "faceCount"):
                attrs[name] = np.array([attrs[name]], dtype=np.uint64)
        self.assertEqual(self.invoke(document())["sources"][0]["count"], 4)
        wall = document(boundary="right")
        del wall["sources"]["A"]["plane"]["zone"]
        self.assertEqual(self.invoke(wall)["sources"][0]["count"], 1)

    def test_output_and_tampering(self):
        from omp_platform.viz.audit import audit_figure_manifest

        case_pair(self.root)
        doc = document()
        doc["publication"] = {"preset": "sci-double-col", "tiff": True}
        result = self.invoke(doc, False)
        self.assertFalse(result["delivery_eligible"])
        path = Path(result["manifest_path"])
        for ext in ("pdf", "svg", "tiff", "png"):
            self.assertTrue((path.parent / ("figure." + ext)).is_file())
        self.assertEqual(result["print_qc"]["visual_review"], "pending")
        entry = json.loads(path.read_bytes())["figures"][0]
        for suffix in ("gray", "deuteranopia"):
            self.assertIn(f"figure-{suffix}.png", entry["supplement_sha256"])
        self.assertEqual(audit_figure_manifest(path)["mismatch_count"], 0)
        (path.parent / "figure.tiff").write_bytes(b"corrupt")
        self.assertEqual(audit_figure_manifest(path)["mismatch_count"], 1)

    def test_documented_recipes(self):
        import re

        case_pair(self.root, 3)
        (self.root / "profile.csv").write_text("x,p\n0,20\n1,40\n", encoding="utf8")
        example = Path(__file__).parents[1] / "skills/journal-figure/references/examples.md"
        samples = re.findall(r"```json\s*(.*?)\s*```", example.read_text(encoding="utf8"), re.DOTALL)
        self.assertEqual(len(samples), 3)
        for text in samples:
            with self.subTest(job=text[:64]):
                self.assertEqual(self.invoke(json.loads(text))["status"], "checked")

    def test_scalar_and_arrows_share_one_cff_field(self):
        from omp_platform.viz.offline import prepare

        case_pair(self.root, 3)
        doc = document(origin_m=[1.0, 1.0, 0.5], normal=[1.0, 1.0, 0.41])
        doc["vizspec"] = {
            "layout": {"cols": 2},
            "panels": [
                {
                    "panel_id": kind,
                    "renderer_id": kind,
                    "slot": {"row": 0, "col": i},
                    "sources": [ref(field="speed", unit="m/s").model_dump()],
                }
                for i, kind in enumerate(("contour_2d", "vector_quiver"))
            ],
        }
        plan, inputs, _ = prepare(doc, self.root)
        self.assertEqual(len(inputs.records), 1)
        scalar, arrows = [f.data for f in plan.fields]
        self.assertEqual(scalar.association, "cell")
        self.assertEqual(arrows.association, "point")
        self.assertEqual(scalar.values, arrows.values)
        self.assertEqual(len(arrows.vectors), len(scalar.faces))

    def test_paths_and_boundary(self):
        case_pair(self.root, 3)
        doc = document(seeds_m=[[0.25, 0.4, 0.3]], step_m=0.05, steps=12)
        source = doc["sources"]["A"]["plane"]
        del source["zone"]
        doc["vizspec"] = {
            "layout": {"dpi": 144},
            "panels": [
                {
                    "panel_id": "tube",
                    "renderer_id": "streamtube_3d",
                    "slot": {"row": 0, "col": 0},
                    "sources": [ref().model_dump()],
                    "style": {"tube_radius_m": 0.015},
                }
            ],
        }
        doc["publication"] = None
        self.assertEqual(self.invoke(doc)["sources"][0]["termination"], ["max_steps"])
        self.assertEqual(self.invoke(doc, False)["status"], "rendered")
        wall = document(boundary="right")
        del wall["sources"]["A"]["plane"]["zone"]
        self.assertEqual(self.invoke(wall)["sources"][0]["area_mean"], 10.0)
        wall["vizspec"]["sources"] = [ref(field="vof", unit="1").model_dump()]
        with self.assertRaisesRegex(ValueError, "VIZ_FIELD_MISSING"):
            self.invoke(wall)

    def test_isosurface_uses_connected_volume(self):
        from omp_platform.post.figure_source import _verify_iso_connectivity
        from omp_platform.viz.offline import prepare

        case_pair(self.root, 3)
        join_cube_faces(self.root / "flow.cas.h5")
        doc = document(iso_field="temperature", iso_value=300.8)
        doc["vizspec"] = {
            "layout": {},
            "panels": [
                {
                    "panel_id": "iso",
                    "slot": {"row": 0, "col": 0},
                    "sources": [ref().model_dump()],
                    "renderer_id": "iso_surface_3d",
                }
            ],
        }
        plan, inputs, _ = prepare(doc, self.root)
        np.testing.assert_allclose(np.array(plan.fields[0].data.points_m)[:, 1], 0.6)
        self.assertAlmostEqual(inputs.records[0]["area_m2"], 4.0)
        self.assertAlmostEqual(inputs.records[0]["area_mean"], 10.0)
        with self.assertRaisesRegex(ValueError, "VIZ_DISCONNECTED_ISO_SUPPORT"):
            _verify_iso_connectivity([[[0, 1, 2]], [[1, 2, 3]]], 0, set())

    def test_xy_and_trn_discontinuities(self):
        from omp_platform.viz.offline import prepare

        (self.root / "curve.xy").write_text('(title "Trace")\n0 1\n1 0.5\n)\n')
        (self.root / "history.trn").write_text(
            "iter continuity x-velocity y-velocity time/iter\n1 0.5 0.4 0.3\n3 0.2 0.1 0.1\n"
        )
        for kind, path in (("xy", "curve.xy"), ("trn", "history.trn")):
            doc = {
                "sources": {"A": {"plane": {"kind": kind, "path": path, "unit": "1"}}},
                "vizspec": {
                    "macro": "residual_monitor",
                    "sources": [ref(field="continuity", unit="1").model_dump()],
                },
            }
            data = prepare(doc, self.root)[0].fields[0].data
            self.assertEqual(data.breaks, (1,) if kind == "trn" else ())
            self.assertEqual(data.values, (0.5, 0.2) if kind == "trn" else (1.0, 0.5))

    def test_csv_and_animation_and_partial_failures(self):
        (self.root / "series.csv").write_text("x,p\n0,25\n1,40\n2,20\n", encoding="utf8")
        curve = {
            "sources": {"A": {"plane": {"kind": "csv", "path": "series.csv", "x": "x", "unit": "Pa"}}},
            "vizspec": {"macro": "xy_profile", "sources": [ref(field="p").model_dump()]},
        }
        self.assertEqual(self.invoke(curve)["sources"][0]["raw_range"], [20, 40])
        batch = {"batch": [dict(figure_id="good", **curve), dict(figure_id="bad", **document())]}
        self.assertEqual(self.invoke(batch, False)["status"], "partial")
        self.assertTrue((self.root / "export/good/good.png").is_file())
        case_pair(self.root)
        animation = {
            "batch": [dict(figure_id=f"frame-{i}", **document(time_s=t)) for i, t in enumerate([0.0, 0.2])],
            "animation": True,
        }
        result = self.invoke(animation, False)
        self.assertEqual(result["status"], "rendered")
        self.assertTrue(Path(result["animation"]["path"]).exists())
        animation["batch"].reverse()
        with self.assertRaisesRegex(ValueError, "VIZ_FRAME_TIME"):
            self.invoke(animation)

    def test_unsafe_or_ambiguous_inputs(self):
        case_pair(self.root)
        for update in [
            {"coord_unit": "unknown"},
            {"zone": "missing"},
            {"case": "../flow.cas.h5"},
            {"normal": [0.0, 0.0, 1.0]},
        ]:
            doc = document()
            doc["sources"]["A"]["plane"].update(update)
            with self.assertRaises((ValueError, OSError)):
                self.invoke(doc)
        import h5py

        with h5py.File(self.root / "flow.dat.h5", "a") as f:
            f["settings/Case File"][0] = np.bytes_("other")
        with self.assertRaisesRegex(ValueError, "different Case"):
            self.invoke(document())

    def test_protect_run_and_require_committed_solution(self):
        from omp_platform.store import RunStore

        run = self.root / "export"
        RunStore(run).init_run(decision="offline render guard")
        with self.assertRaisesRegex(ValueError, "protected_output"):
            self.invoke(document(), False)
        doc = document()
        del doc["sources"]["A"]["plane"]["case"]
        doc["sources"]["A"]["plane"]["run"] = "export"
        with self.assertRaisesRegex(ValueError, "no_committed_solve"):
            self.invoke(doc)


class AllFigures(unittest.TestCase):
    def test_each_registered_macro_generates_an_audited_image(self):
        from omp_platform.viz.execute import execute
        from omp_platform.viz.macros import MACROS, expand_macro
        from omp_platform.viz.vizspec import compile_viz
        from tests.test_v5_vizspec_and_paraview import overlay

        with TemporaryDirectory() as root:
            for name, roles in MACROS.items():
                with self.subTest(name=name):
                    refs, fields = [], {}
                    for role, kind in roles:
                        if role in ("delta", "hotspot"):
                            continue
                        key = ref(obs=role)
                        refs.append(key)
                        t = np.linspace(0.0, 1.0, 24)
                        if kind in ("xy_profile", "convergence_curve", "histogram", "bar_comparison"):
                            vals = [5, 20, 30, 35, 10] if role == "five_bands" else (0.1 + t * t).tolist()
                            data = {"points_m": [[float(i)] for i in range(len(vals))], "values": vals}
                        elif kind.endswith("_3d"):
                            data = {
                                "points_m": np.c_[np.cos(t * 7), np.sin(t * 7), t].tolist(),
                                "paths": [list(range(len(t)))],
                                "values": t.tolist(),
                            }
                        else:
                            data = {
                                "points_m": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
                                "faces": [[0, 1, 2, 3]],
                                "vectors": [[1, 1], [-1, 1], [-1, -1], [1, -1]],
                                "values": [1.0, 0.3, 0.6, 2.0 if role != "candidate" else 3.0],
                            }
                        fields[key] = FieldData(unit="Pa", **data)
                    overlays = [overlay()] if name == "validation_vs_experiment" else []
                    spec = expand_macro(name, sources=refs, reference_overlays=overlays)
                    spec = spec.model_copy(update={"layout": spec.layout.model_copy(update={"dpi": 144})})
                    result = execute(compile_viz(spec, fields.__getitem__), root, name)
                    self.assertEqual(result["status"], "rendered")
                    self.assertEqual(len(result["qc"]["content"]), len(roles))
