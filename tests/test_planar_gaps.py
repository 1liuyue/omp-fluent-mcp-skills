"""Public planar gap requests and geometric witnesses on generated triangles."""

import io
import json
import math
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from omp_fluent_mcp.cli import main
from omp_platform.meshing import Loop, MeshError, generate_mesh
from tests.test_gmsh_general_sizing import request


def polygon(zone, points):
    return Loop(zone, tuple(points + points[:1]), tuple(f"{zone}_{i}" for i in range(len(points))))


def box(zone, x, y, w, h):
    return polygon(zone, [(x, y), (x+w, y), (x+w, y+h), (x, y+h)])


def build(*loops, n=6, h=0.6, lower=0.01):
    return generate_mesh(dimension=2, size_m=h, min_size_m=lower, loops=loops, cells_per_gap=n)


class PlanarGaps(unittest.TestCase):
    def test_cli_channel(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "request.json"
            doc = request(loops=[box("channel", 0, 0, 7, 1)])
            doc["mesh_intent"]["sizing"].update(max_size_m=0.6, cells_per_gap=6)
            path.write_text(json.dumps(doc), encoding="utf-8")
            with redirect_stdout(io.StringIO()) as capture:
                rc = main(["mesh", str(path), "--out", folder])
            self.assertEqual(rc, 0, capture.getvalue())
            data = json.loads((path.parent / "mesh.json").read_bytes())
            report = data["gap_diagnostics"]
            self.assertEqual(report["strategy"], "uniform")
            self.assertFalse(report["mesh_qualified"])
            self.assertEqual(report["physical_verdict"], "UNKNOWN")
            self.assertGreater(len(data["cells"]["channel"]), 500)
            self.assertAlmostEqual(data["measures"]["channel"], 7)

    def test_background(self):
        ring = box("long", 0, 0, 5, 1)
        reference = generate_mesh(dimension=2, loops=[ring], size_m=0.18, min_size_m=0.01)
        mesh = build(ring, n=4, h=0.18)
        self.assertEqual(mesh.cells, reference.cells)
        self.assertEqual(mesh.gap_diagnostics["strategy"], "background")
        self.assertEqual(len(mesh.gap_diagnostics["attempts"]), 1)


    def test_obstruction_and_nested_owners(self):
        rings = [box("bar", 2, 1, 8, .3), box("outer", 0, 0, 12, 6),
                 box("block", 5, .4, 1, .3), box("separate", 12.1, 0, 3, 3)]
        mesh = build(*rings, n=4)
        channels = mesh.gap_diagnostics["channels"]
        self.assertEqual(mesh.gap_diagnostics["strategy"], "local")
        self.assertEqual(set(mesh.boundaries), {e for ring in rings for e in ring.edges})
        self.assertEqual({g["zone"] for g in channels}, {"outer"})
        self.assertEqual(len(channels), 4)
        self.assertEqual(sorted(round(g["length"], 6) for g in channels if g["occluded"]), [3., 4.])
        self.assertEqual(sorted(round(g["g_min"], 6) for g in channels), [.3, .4, 1., 1.])
        self.assertAlmostEqual(mesh.measures["outer"], 72-2.4-.3)
        island = box("island", 3, 3, 4, 1)
        nested = build(island, box("hole", 2, 2, 6, 6), box("outer", 0, 0, 10, 10), n=4)
        self.assertEqual(nested.measures.keys(), {"island", "outer"})
        self.assertEqual(sorted(g["zone"] for g in nested.gap_diagnostics["channels"]),
                         ["island"] + ["outer"]*4)

    def test_rotated_taper_and_split_side(self):
        theta = .47
        def rotate(x, y):
            return (12+x*math.cos(theta)-y*math.sin(theta), -5+x*math.sin(theta)+y*math.cos(theta))

        # Symmetric slopes +/-0.05 give an exactly known bisector.
        points = [rotate(x, y) for x, y in [(2, -.6), (4, -.7), (4, .7), (0, .5), (0, -.5)]]
        ring = polygon("duct", points[::-1])
        mesh = build(ring)
        gap, = mesh.gap_diagnostics["channels"]
        self.assertAlmostEqual(gap["length"], 4)
        self.assertAlmostEqual(gap["g_min"], 1)
        self.assertAlmostEqual(gap["g_max"], 1.4)
        self.assertAlmostEqual(gap["area"], 4.8)
        self.assertEqual(set(mesh.boundaries), set(ring.edges))
        self.assertEqual(sorted(len(s["indices"]) for s in gap["sides"]), [1, 2])
        self.assertGreaterEqual(len(gap["lines"]), 13)
        for line in gap["lines"]:
            self.assertAlmostEqual(math.dist(line["a"], line["b"]), line["width"])

    def test_short_spike_solid_and_external_void(self):
        for rings in (
            [box("short", 0, 0, 1.99, 1)],
            [polygon("point", [(0, 0), (5, .2), (0, .4)])],
            [box("a", 0, 0, 2, 2), box("b", 2.1, 0, 2, 2)],
            [box("outer", 0, 0, 10, 10), box("thin", 4, 4, 2, .1)],
        ):
            with self.subTest(rings=rings), self.assertRaises(MeshError) as exc:
                build(*rings)
            self.assertEqual(exc.exception.code, "NO_APPLICABLE_GAP")

    def test_invalid_topology_and_dimension(self):
        outer = box("outer", 0, 0, 4, 1)
        for rings in ([outer, box("contact", 2, 0, 1, .5)],
                      [outer, box("cross", 2, -.1, 1, .5)],
                      [polygon("zero", [(0, 0), (1, 0), (1, 0), (1, 1)])],
                      [polygon("bad", [(0, 0, 0), (1, 0), (1, 1)])]):
            with self.assertRaises(MeshError):
                build(*rings)
        with self.assertRaises(MeshError):
            generate_mesh(dimension=3, shells=[outer], size_m=.1, min_size_m=.01, cells_per_gap=4)
        with self.assertRaises(MeshError):
            generate_mesh(dimension=2, step_path="unused.step", size_m=.1, min_size_m=.01, cells_per_gap=4)

    def test_limits_before_allocation(self):
        from unittest.mock import patch
        duct = box("duct", 0, 0, 4, 1)
        with patch("gmsh.initialize", side_effect=AssertionError("unexpected allocation")):
            for n in (True, False, -1, 0, 4., math.inf, math.nan, 10**300):
                with self.subTest(n=n), self.assertRaises(MeshError):
                    build(duct, n=n)
            for h, m in ((.1, None), (.3, .2), (1e-310, 1e-311), (.001, .0005), (math.inf, .1)):
                with self.assertRaises(MeshError):
                    build(duct, h=h, lower=m)
            for rings in ([box("long", 0, 0, 5000, 1)],
                          [duct, polygon("sliver", [(6, 0), (1000000, .001), (6, .002)])],
                          [polygon("many", [(i, 0) for i in range(512)]+[(1, 2)])]):
                with self.assertRaises(MeshError):
                    build(*rings)

    def test_retry_real_and_lower_bound(self):
        rings = [box("outer", 0, 0, 14, 14), box("one", 3, 2, 3, 3.393320919214469),
                 box("two", 7, 2, 3, 3.393320919214469)]
        report = build(*rings, n=2, h=1.9664843935793597).gap_diagnostics
        first, second = report["attempts"]
        self.assertEqual(report["selection"], "repaired")
        self.assertNotEqual(first["digest"], second["digest"])
        self.assertFalse(first["passed"])
        self.assertTrue(second["passed"])
        self.assertLess(min(r["K_eff"] for r in first["channels"][0]["lines"]), 2)
        for row in second["channels"][0]["lines"]:
            self.assertGreaterEqual(row["K_eff"], 2)
            self.assertGreaterEqual(row["K"], 2)
            self.assertLessEqual(row["max_segment"], .75)
        change, = report["adjustments"]
        self.assertAlmostEqual(change["size"], .4)
        self.assertLess(change["end"]-change["start"], 1)
        with self.assertRaises(MeshError) as exc:
            build(*rings, n=2, h=1.9664843935793597, lower=.5)
        self.assertEqual(exc.exception.code, "MESH_GAP_REPAIR_SIZE_LIMIT")
        self.assertEqual(len(exc.exception.gap_diagnostics["attempts"]), 1)


class DiscreteEvidence(unittest.TestCase):
    def test_vertex_shared_edge_and_incomplete_coverage(self):
        import numpy as np
        from omp_platform.meshing.gap_quality import measure_line

        # A shared vertical edge, plus a triangle touching its upper vertex.
        s = np.array([[0., 0., 1.], [0., 0., -1.], [0., 1., 1.]])
        r = np.array([[0., 1., .5], [0., 1., .5], [1., 1., 2.]])
        line = dict(s=0., width=1.)
        measured = measure_line(s, r, line, 2)
        self.assertEqual(measured["K"], 1)
        self.assertEqual(measured["K_eff"], 1.)
        self.assertFalse(measured["passed"])
        for bad in (r*.9, r+1):
            with self.assertRaises(MeshError):
                measure_line(s, bad, line, 1)
        with self.assertRaises(MeshError):
            measure_line(abs(s), r, line, 1)

    def test_near_parallel_shared_crossing(self):
        import numpy as np
        from omp_platform.meshing.gap_quality import _measure_vertices

        e = 2.**-52
        for m in (96, 192, 512, 8192, 524288, 268435456):
            dx = 2.**-m.bit_length()
            p, q = (0., -m*e), (1.+e, .75+(m+1)*e)
            c, d = (0., .75), (1.-dx, .75-(m+1)*dx)
            # The exact endpoint offsets are m*e and -(m+1/4)*e.
            hit = Fraction(4*m, 8*m+1)*(1+Fraction(e))
            effective = 1/(hit**2+(1-hit)**2)
            self.assertLess(effective, 2)
            for scale in (2.**-10, 1., 2.**10):
                triangles = scale*np.array([[p, q, c], [p, d, q]])
                a, b = (0., 0.), (scale, .75*scale)
                width = 1.25*scale
                for start, end in ((a, b), (b, a)):
                    with self.subTest(m=m, scale=scale, start=start):
                        row = _measure_vertices(triangles, start, end, width, 2)
                        self.assertFalse(row["passed"])
                        self.assertEqual(row["K"], 2)
                        self.assertAlmostEqual(row["K_eff"], float(effective), places=13)
                        self.assertAlmostEqual(row["max_segment"]/width, float(1-hit), places=13)
                        self.assertEqual(row["coverage_error"], 0.)

    def test_exact_decision_despite_rounded_effective_count(self):
        import numpy as np
        from omp_platform.meshing.gap_quality import _measure_vertices

        a, b = (0., 0.), (1., 1.)
        triangles = np.array([[a, (1., 0.), b], [a, b, (0., 1.)]])
        for x in (.5, .5+2**-30, .5-2**-30, .25):
            eff = 1/(Fraction(x)**2+(1-Fraction(x))**2)
            for y in (0., 1.):
                with self.subTest(x=x, y=y):
                    row = _measure_vertices(triangles, (x, y), (x, 1-y), 1., 2)
                    self.assertEqual(row["K"], 2)
                    self.assertAlmostEqual(row["K_eff"], float(eff))
                    self.assertEqual(row["passed"], eff >= 2)
        for start, end in ((a, b), (b, a)):
            for count in (1, 2):
                row = _measure_vertices(triangles, start, end, math.sqrt(2), count)
                self.assertEqual(row["K"], 1)
                self.assertEqual(row["passed"], count == 1)

    def test_exact_longest_and_coverage_limits(self):
        import numpy as np
        from omp_platform.meshing.gap_quality import _measure_vertices

        # A fan on the positive side owns the entire coincident section.
        def measure(start, split):
            stations = [start, split, .5, .625, .75, .875, 1.]
            triangles = np.array([[(0., x), (1., 0.), (0., y)]
                                  for x, y in zip(stations, stations[1:])])
            return _measure_vertices(triangles, (0., 0.), (0., 1.), 1., 4)

        self.assertTrue(measure(0., .375)["passed"])
        self.assertFalse(measure(0., math.nextafter(.375, 1.))["passed"])
        self.assertTrue(measure(math.nextafter(1e-7, 0.), .375)["passed"])
        with self.assertRaises(MeshError) as exc:
            measure(math.nextafter(1e-7, 1.), .375)
        self.assertEqual(exc.exception.code, "MESH_GAP_COVERAGE_UNKNOWN")

    def test_short_positive_segments_and_near_vertex(self):
        import numpy as np
        from omp_platform.meshing.gap_quality import measure_line

        # A vertical section crosses two triangles meeting at a diagonal.
        # The first segment is shorter than the old floating point filter.
        line = dict(s=0., width=1.)
        r = np.array([[0., 0., 1.], [0., 1., 1.]])
        for delta in (0., 2**-50, 2**-80):
            s = np.array([[-delta, 1., 1.], [-delta, 1., -delta]])
            row = measure_line(s, r, line, 2)
            self.assertEqual(row["K"], 2 if delta else 1)
            self.assertFalse(row["passed"])
        tiny = 2**-50
        s = np.array([[-1., 1., 0.], [0., 1., 0.], [0., 1., 0.]])
        r = np.array([[0., 0., tiny], [tiny, 0., .5], [.5, 0., 1.]])
        row = measure_line(s, r, line, 2)
        self.assertEqual(row["K"], 3)
        self.assertEqual(row["coverage_error"], 0.)
        self.assertAlmostEqual(row["max_segment"], .5)
        self.assertTrue(row["passed"])

    def test_actual_count_and_second_candidate_regression(self):
        from unittest.mock import patch
        from omp_platform.meshing import planar_gaps
        from omp_platform.meshing.gap_quality import diagnose

        # Prediction is below the cap, actual Gmsh output is above it.
        with patch.object(planar_gaps, "MAX_CELLS", 590):
            with self.assertRaises(MeshError) as exc:
                build(box("duct", 0, 0, 7, 1))
            self.assertEqual(exc.exception.code, "MESH_GAP_CELL_BUDGET")

        rings = [box("outer", 0, 0, 14, 14), box("one", 3, 2, 3, 3.393320919214469),
                 box("two", 7, 2, 3, 3.393320919214469)]
        observations = []

        def regress(mesh, gaps, count):
            rows = diagnose(mesh, gaps, count)
            if observations:
                # Fault injection confined to a previously passing station.
                station = observations[0][0]["lines"][0]
                self.assertTrue(station["passed"])
                rows[0]["lines"][0].update(K=1, K_eff=1., passed=False)
                rows[0].update(failed=[0], passed=False)
            observations.append(rows)
            return rows

        with patch("omp_platform.meshing.gap_quality.diagnose", side_effect=regress):
            with self.assertRaises(MeshError) as exc:
                build(*rings, n=2, h=1.9664843935793597)
        self.assertEqual(exc.exception.code, "MESH_GAP_UNRESOLVED")
        self.assertEqual(len(observations), 2)

    def test_draft_corruption_stops_publication(self):
        from unittest.mock import patch

        def damage(data, kind):
            if kind == "delete":
                data["cells"]["duct"].pop()
            elif kind == "connectivity":
                data["cells"]["duct"][0][0] = 999999
            else:
                data["gap_diagnostics"]["attempts"][0]["channels"][0]["lines"][0]["K"] = 999999

        with TemporaryDirectory() as folder:
            path = Path(folder) / "request.json"
            doc = request(loops=[box("duct", 0, 0, 1, .25)])
            doc["mesh_intent"]["sizing"]["cells_per_gap"] = 4
            path.write_text(json.dumps(doc), encoding="utf-8")
            for kind in ("connectivity", "delete", "summary"):
                def corrupt(payload, stream, **kwargs):
                    data = json.loads(json.dumps(payload))
                    damage(data, kind)
                    stream.write(json.dumps(data))

                with patch("json.dump", side_effect=corrupt), redirect_stdout(io.StringIO()) as capture:
                    rc = main(["mesh", str(path), "--out", folder])
                self.assertEqual(rc, 1)
                self.assertEqual(json.loads(capture.getvalue())["error_code"], "mesh_readback_drift")
                self.assertEqual(list(path.parent.iterdir()), [path])


    def test_fail_closed_requests(self):
        from tests.test_gmsh_general_sizing import ball

        with TemporaryDirectory() as folder:
            path = Path(folder) / "request.json"
            doc = request(loops=[box("duct", 0, 0, 1, .25)])
            for fields in [
                *(dict(cells_per_gap=n) for n in (0, -1, True, 4., math.nan, math.inf, 10**100)),
                dict(cells_per_gap=4, local=[ball()]), dict(cells_per_gap=4, curvature_angle_deg=30),
                dict(cells_per_gap=4, min_size_m=.07),
            ]:
                doc["mesh_intent"]["sizing"] = dict({"min_size_m": .01, "max_size_m": .08}, **fields)
                path.write_text(json.dumps(doc), encoding="utf-8")
                with redirect_stdout(io.StringIO()) as out:
                    rc = main(["mesh", str(path), "--out", folder])
                self.assertEqual(rc, 1, fields)
                self.assertEqual(json.loads(out.getvalue())["verdict"], "UNKNOWN")
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_long_duct_spacing(self):
        report = build(box("duct", 0, 0, 40, 1), n=4).gap_diagnostics
        channel, = report["channels"]
        stations = [line["s"] for line in channel["lines"]]
        self.assertLessEqual(max(b-a for a, b in zip(stations, stations[1:])), .5+1e-12)
        self.assertLess(stations[0], 2.)
        self.assertGreater(stations[-1], 38.)


class SizeBoundaries(unittest.TestCase):
    def test_cli_submitted_units_and_background(self):
        points = [(0., 0.), (.285, 0.), (.285, .06), (0., .06)]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "request.json"
            for i, (unit, angle, offset, minimum, maximum) in enumerate((
                ("m", 0., (0., 0.), .01, .027),
                ("in", 0., (0., 0.), .01, .027),
                ("m", .351, (.3, -.77), .01, .027),
                ("mm", 0., (0., 0.), .001, .01),
                ("mm", .69, (0., 0.), .001, .01),
                ("in", 0., (0., 0.), .01, .01),
            )):
                scale = {"m": 1., "in": .0254, "mm": .001}[unit]
                c, s = math.cos(angle), math.sin(angle)
                pts = [((x*c-y*s+offset[0])/scale, (x*s+y*c+offset[1])/scale) for x, y in points]
                doc = request(loops=[polygon("duct", pts)], unit=unit)
                doc["mesh_intent"]["sizing"].update(min_size_m=minimum, max_size_m=maximum, cells_per_gap=6)
                path.write_text(json.dumps(doc), encoding="utf-8")
                out = path.parent / str(i)
                with self.subTest(unit=unit, angle=angle), redirect_stdout(io.StringIO()) as capture:
                    rc = main(["mesh", str(path), "--out", str(out)])
                    if unit == "in" or angle == .351:
                        # The submitted decimal vertices are strictly too close.
                        self.assertEqual(rc, 1)
                        self.assertEqual(json.loads(capture.getvalue())["error_code"], "MESH_GAP_SIZE_CONFLICT")
                        self.assertFalse((out / "mesh.json").exists())
                        continue
                    self.assertEqual(rc, 0, capture.getvalue())
                    data = json.loads((out / "mesh.json").read_bytes())
                    report = data["gap_diagnostics"]
                    # Decimal .01 rounds above the upper bound, so the
                    # largest legal background is the previous binary64.
                    expected = math.nextafter(.01, 0) if maximum == .01 else .01
                    self.assertEqual(report["strategy"], "background" if maximum == .01 and not angle else "uniform")
                    self.assertEqual(report["channels"][0]["target"], expected)
                    self.assertEqual(report["attempts"][-1]["background"], expected)
                    self.assertAlmostEqual(data["measures"]["duct"], .285*.06)

    def test_orthogonal_integer_mm_and_taper(self):
        points = [(0, 0), (180, 240), (132, 276), (-48, 36)]
        rings = [[(x*.001, y*.001) for x, y in points],
                 [(0., -.03), (.285, -.045), (.285, .045), (0., .03)]]
        for pts in rings:
            for vertices in (pts, pts[::-1], pts[1:]+pts[:1]):
                if pts == rings[1]:
                    self.assertLess(Fraction(.03)*2, Fraction(.01)*6)
                    with self.assertRaises(MeshError) as exc:
                        build(polygon("duct", vertices), h=.027)
                    self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")
                    continue
                report = build(polygon("duct", vertices), h=.027).gap_diagnostics
                self.assertEqual(report["strategy"], "uniform")
                self.assertEqual(report["channels"][0]["target"], .01)
        outer, inner = box("outer", 0., 0., .6, .4), box("hole", .15, .06, .24, .16)
        for loops in ((outer, inner), (inner, outer)):
            with self.assertRaises(MeshError) as exc:
                build(*loops, h=.027)
            self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")
            report = build(*loops, h=.027, lower=.009).gap_diagnostics
            self.assertEqual(report["strategy"], "local")
            self.assertEqual(report["attempts"][0]["fields"][0]["size"], .06/6)

    def test_small_scale_and_conflicts(self):
        for scale in (1., .01, .001):
            ring = box("duct", 0., 0., .285*scale, (.06*scale/.0254)*.0254)
            if Fraction(ring.points[2][1]) < 6*Fraction(.01*scale):
                with self.assertRaises(MeshError) as exc:
                    build(ring, h=.027*scale, lower=.01*scale)
                self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")
            else:
                report = build(ring, h=.027*scale, lower=.01*scale).gap_diagnostics
                self.assertEqual(report["channels"][0]["target"], .01*scale)
            for width, lower in ((.059999, .01), (.06, .010000001), (.06-1e-10, .01)):
                with self.assertRaises(MeshError) as exc:
                    build(box("duct", 0., 0., .285*scale, width*scale), h=.027*scale, lower=lower*scale)
                self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")

    def test_unresolved_precision(self):
        for offset, upper in ((1e9, .027), (1e13, .027), (0., math.nextafter(.01, math.inf))):
            with self.assertRaises(MeshError) as exc:
                build(box("duct", offset, -offset, .285, .06), h=upper)
            self.assertEqual(exc.exception.code, "MESH_GAP_UNKNOWN" if offset else "MESH_GAP_SIZE_CONFLICT")


class ExactGapInputs(unittest.TestCase):
    def cli(self, text, error=None):
        with TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "request.json"
            cfg.write_text(text, encoding="utf-8")
            path = Path(tmp) / "mesh.json"
            with redirect_stdout(io.StringIO()) as stream:
                rc = main(["mesh", str(cfg), "--out", tmp])
            result = json.loads(stream.getvalue())
            self.assertEqual(rc, int(bool(error)), result.get("error_code"))
            if error:
                self.assertFalse(path.exists())
                if error is not True:
                    self.assertEqual(result["error_code"], error)
                return result
            mesh = json.loads(path.read_bytes())
            self.assertEqual(result["gap_diagnostics"], mesh["gap_diagnostics"])
            self.assertTrue(mesh["cells"])
            return result["gap_diagnostics"]

    def doc(self, *rings, unit="m", count=6, low=.01, high=.027):
        doc = request(loops=rings, unit=unit)
        doc["mesh_intent"]["sizing"].update(min_size_m=low, max_size_m=high, cells_per_gap=count)
        return json.dumps(doc)

    def test_translation_cannot_hide_deficit(self):
        for x in (0., 512., 1024., 4096., 16384.):
            for n, lower, width in ((4, 2**-6, 2**-4-2**-36), (6, .01, .05999999999)):
                ring = box("duct", x, 0., .3125, width)
                with self.subTest(x=x, width=width):
                    self.cli(self.doc(ring, count=n, low=lower, high=.03125), "MESH_GAP_SIZE_CONFLICT")
                    with self.assertRaises(MeshError) as exc:
                        build(ring, n=n, lower=lower, h=.03125)
                    self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")

    def test_binary_neighbors_and_strategy(self):
        for width, relation in ((math.nextafter(.0625, 0), "below"), (.0625, "equal"),
                                (math.nextafter(.0625, 1), "above")):
            ring = box("duct", 4096., 0., .3125, width)
            if relation == "below":
                with self.assertRaises(MeshError) as exc:
                    build(ring, n=4, h=.03125, lower=.015625)
                self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")
            else:
                mesh = build(ring, n=4, h=.03125, lower=.015625)
                self.assertEqual(mesh.gap_diagnostics["channels"][0]["target"], width/4)
            report = build(ring, n=4, h=.015625, lower=.0078125).gap_diagnostics
            self.assertEqual(report["number_source"]["kind"], "python_int_binary64")
            self.assertEqual(report["strategy"], "uniform" if relation == "below" else "background")
            self.assertEqual(report["channels"][0]["size_comparison"]["maximum"]["relation"], relation)

    def test_literal_identity_and_bounds(self):
        ring = box("duct", 0., 0., .285, .06)
        text = self.doc(ring)
        smaller = text.replace("0.06]", "0.059999999999999999]")
        self.assertEqual(json.loads(text), json.loads(smaller))
        report = self.cli(text)
        self.assertEqual(report["number_source"]["kind"], "json_decimal")
        self.assertEqual(report["channels"][0]["target"], .01)
        self.cli(smaller, "MESH_GAP_SIZE_CONFLICT")
        self.cli(text.replace("0.01,", "0.0100000000000000001,"), "MESH_GAP_SIZE_CONFLICT")
        self.cli(smaller.replace("0.01,", "0.0099999999999999998,").replace(
            "0.027,", "0.0100000000000000001,"), "MESH_GAP_UNKNOWN")
        high = self.doc(ring, low=.001, high=.01)
        self.assertEqual(self.cli(high)["strategy"], "background")
        changed = self.cli(high.replace("0.01,", "0.0100000000000000001,"))
        self.assertEqual(changed["channels"][0]["target"], math.nextafter(.01, 0.))

    def test_exact_units_and_split(self):
        for unit, g in (("in", 2.5), ("mm", 63.5), ("m", .0635)):
            ring = box("duct", 0., 0., 5*g, g)
            report = self.cli(self.doc(ring, unit=unit, count=4, low=.015875, high=.03125))
            self.assertEqual(report["channels"][0]["target"], .015875)
        pts = [(0, 0), (90, 120), (180, 240), (132, 276), (-48, 36)]
        for vertices in (pts, pts[::-1], pts[1:]+pts[:1]):
            report = self.cli(self.doc(polygon("duct", vertices), unit="mm"))
            self.assertEqual(report["channels"][0]["size_comparison"]["minimum"]["relation"], "equal")

    def test_nonparallel_and_blocker_event(self):
        outer = polygon("duct", [(0, -.02), (.6, -.05), (.6, .05), (0, .02)])
        # The bisector is horizontal. Width .04 + .1*x reaches .06 at the shadow end.
        for x in (.2, .199999999):
            obstacle = polygon("hole", [(.06, 0), (.13, .024), (x, 0), (.13, -.024)])
            if x < .2:
                self.cli(self.doc(outer, obstacle), "MESH_GAP_SIZE_CONFLICT")
                with self.assertRaises(MeshError) as exc:
                    build(outer, obstacle, h=.027)
                self.assertEqual(exc.exception.code, "MESH_GAP_SIZE_CONFLICT")
            else:
                report = self.cli(self.doc(outer, obstacle))
                gap, = report["channels"]
                self.assertEqual(gap["events"][gap["narrow_event"]], {"ring": 1, "vertex": 2})
                self.assertEqual(gap["size_comparison"]["minimum"]["relation"], "equal")
                self.assertEqual(gap["target"], .01)

    def test_bounded_numeric_input(self):
        text = self.doc(box("duct", 0., 0., .285, .06))
        for literal in ("true", "NaN", "1e999999999", "1e-999999999", "0."+"0"*5000+"1"):
            self.cli(text.replace("0.06]", literal+"]"), True)
        self.cli(text.replace('"cells_per_gap": 6', '"cells_per_gap": 6, "cells_per_gap": 7'), "duplicate_key")
        with self.assertRaises(MeshError):
            build(box("duct", False, 0., 4., 1.))

    def test_exact_aspect_and_unrelated_translation(self):
        for x in (0., 4096.):
            for offset in (-2**-35, 0., 2**-35):
                for rotate in (False, True):
                    points = [(x, 0.), (x+2+offset, 0.), (x+2+offset, 1.), (x, 1.)]
                    if rotate:
                        points = [(-b, a) for a, b in points]
                    duct = polygon("duct", points)
                    with self.subTest(x=x, rotation=rotate, offset=offset):
                        if offset < 0:
                            for lower in (.125, .3125):
                                self.cli(self.doc(duct, count=4, low=lower, high=.5), "NO_APPLICABLE_GAP")
                                with self.assertRaises(MeshError) as exc:
                                    build(duct, n=4, h=.5, lower=lower)
                                self.assertEqual(exc.exception.code, "NO_APPLICABLE_GAP")
                        else:
                            self.cli(self.doc(duct, count=4, low=.3125, high=.5), "MESH_GAP_SIZE_CONFLICT")
                            mesh = build(duct, n=4, h=.5, lower=.125)
                            self.assertEqual(mesh.gap_diagnostics["strategy"], "uniform")
        # Oblique 3:4:5 rotation with all coordinates exactly dyadic.
        for delta in (-2**-35, 0., 2**-35):
            u, v = 3*(2+delta), 4*(2+delta)
            duct = polygon("duct", [(0., 0.), (u, v), (u-4, v+3), (-4., 3.)])
            if delta < 0:
                with self.assertRaises(MeshError) as exc:
                    build(duct, n=4, h=2.5, lower=.625)
                self.assertEqual(exc.exception.code, "NO_APPLICABLE_GAP")
            else:
                self.assertEqual(build(duct, n=4, h=2.5, lower=.625).gap_diagnostics["strategy"], "uniform")
        remote = box("other", 4096., 0., 1., 1.)
        short = box("duct", 0., 0., 2-2**-35, 1.)
        self.cli(self.doc(short, remote, count=4, low=.125, high=.5), "NO_APPLICABLE_GAP")

    def test_visible_events_control_aspect(self):
        # g(x)=.04+.1*x. A shadow ending at .4 leaves exactly twice g_max.
        outer = polygon("duct", [(0., -.02), (.6, -.05), (.6, .05), (0., .02)])
        for end in (.4, .4000000000000001, .3999999999999999):
            bar = polygon("bar", [(.36, 0.), (.38, .015), (end, 0.), (.38, -.015)])
            report = self.cli(self.doc(outer, bar, count=4))
            self.assertEqual(len(report["channels"]), 1 if end > .4 else 2)

    def test_angle_on_either_side_of_fifteen_degrees(self):
        # .3 + 5*tan(7.5 degrees) lies strictly between these two literals.
        for y in (.958262487936978, .958262487936980):
            ring = polygon("duct", [(0., -.3), (5., -y), (5., y), (0., .3)])
            if y < .958262487936979:
                self.assertEqual(self.cli(self.doc(ring, count=4, high=.5))["strategy"], "uniform")
            else:
                self.cli(self.doc(ring, count=4, high=.5), "NO_APPLICABLE_GAP")

    def test_stored_endpoints_and_nodes(self):
        points = [(132., 276.), (-48., 36.), (0., 0.), (180., 240.)]
        self.check_stored_sections(self.doc(polygon("duct", points), unit="mm"))

    def test_split_wall_near_parallel_intersection(self):
        points = [(4096.06, .08), (4096.12, .16), (4096.072, .196), (4095.952, .036), (4096., 0.)]
        ring = Loop("part0", tuple(points+points[:1]), tuple(f"q0_{i}" for i in range(5)))
        self.check_stored_sections(self.doc(ring, count=4, low=.0078125, high=.03125))

    def check_stored_sections(self, doc):
        with TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "request.json"
            cfg.write_text(doc, encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["mesh", str(cfg), "--out", tmp]), 0)
            mesh = json.loads((cfg.parent / "mesh.json").read_bytes())
        report = mesh["gap_diagnostics"]
        gap, = report["channels"]
        result, = report["attempts"][-1]["channels"]
        for line, row in zip(gap["lines"], result["lines"], strict=True):
            # Independent half-plane intersection on the serialized binary64s.
            a, b = (tuple(map(Fraction, line[k])) for k in ("a", "b"))
            spans = set()
            for cell in mesh["cells"][gap["zone"]]:
                vertices = [tuple(map(Fraction, mesh["nodes"][str(i)])) for i in cell]
                lo, hi = 0, 1
                for p, q in zip(vertices, vertices[1:]+vertices[:1]):
                    def orient(z):
                        return (q[0]-p[0])*(z[1]-p[1])-(q[1]-p[1])*(z[0]-p[0])
                    x, y = orient(a), orient(b)
                    if max(x, y) < 0:
                        hi = 0
                        break
                    if x < 0:
                        lo = max(lo, x/(x-y))
                    if y < 0:
                        hi = min(hi, x/(x-y))
                if hi > lo:
                    spans.add((lo, hi))
            self.assertEqual(row["K"], len(spans))
            lengths = [hi-lo for lo, hi in spans]
            eff = 1/sum(x*x for x in lengths)
            count = report["cells_per_gap"]
            self.assertAlmostEqual(row["K_eff"], float(eff), places=12)
            self.assertAlmostEqual(row["max_segment"]/line["width"], float(max(lengths)), places=12)
            self.assertAlmostEqual(row["coverage_error"], float(1-sum(lengths)), places=12)
            self.assertEqual(row["passed"], len(spans) >= count and eff >= count and 2*count*max(lengths) <= 3)

    def test_executable_size_interval(self):
        from decimal import Decimal

        doc = self.doc(box("duct", 0., 0., .625, .125), count=4, high=.03125)
        h = .015625
        for lo, hi, only in (
            ("0.0156250000000000001", "0.0156250000000000002", None),
            ("0.0156249999999999995", "0.0156249999999999998", None),
            ("0.0156250000000000001", "0.0156250000000000033", None),
            ("0.0156249999999999999", "0.0156250000000000001", h),
            ("0.0156250000000000001", "0.0156250000000000035", math.nextafter(h, math.inf)),
            ("0.0156249999999999982", "0.0156249999999999998", math.nextafter(h, 0.)),
            # Identical exact bounds preserve the original single-bound rule.
            ("0.0156250000000000001", "0.0156250000000000001", h),
        ):
            text = doc.replace("0.01,", lo+",").replace("0.03125,", hi+",")
            with self.subTest(lo=lo, hi=hi):
                if only is None:
                    self.cli(text, "MESH_GAP_UNKNOWN")
                    continue
                report = self.cli(text)
                self.assertEqual(report["strategy"], "background")
                self.assertEqual(report["attempts"][0]["background"], only)
                self.assertEqual(report["channels"][0]["target"], only)
                if lo != hi:
                    self.assertLessEqual(Decimal(lo), Decimal(only))
                    self.assertLessEqual(Decimal(only), Decimal(hi))

    def test_source_collinearity_across_translation_and_ring_start(self):
        shifted = [(4096, 0), (4096.06, .08), (4096.12, .16), (4096.072, .196), (4095.952, .036)]
        origin = [(0, 0), (.06, .08), (.12, .16), (.072, .196), (-.048, .036)]
        other = box("second", 4097., 0., .625, .125)
        wrapped = polygon("first", shifted[1:] + shifted[:1])
        for points in (origin, shifted, shifted[:1] + shifted[2:], shifted[::-1], shifted[1:] + shifted[:1]):
            first = polygon("first", points)
            for rings in ((first,), (first, other), (other, first)):
                with self.subTest(points=points, zones=[r.zone for r in rings]):
                    text = self.doc(*rings, count=4, low=.015625, high=.03125)
                    result = self.cli(text, "MESH_GAP_SIZE_CONFLICT")
                    self.assertFalse(result["gap_diagnostics"]["attempts"])
        mm = polygon("duct", [(4096000, 0), (4096060, 80), (4096120, 160),
                              (4096072, 196), (4095952, 36)])
        self.cli(self.doc(mm, unit="mm", count=4, low=.015625, high=.03125), "MESH_GAP_SIZE_CONFLICT")
        report = self.cli(self.doc(wrapped, other, count=4, high=.03125))
        self.assertEqual(sorted(g["zone"] for g in report["channels"]), ["first", "second"])
        gap, = (g for g in report["channels"] if g["zone"] == "first")
        self.assertAlmostEqual(gap["length"], .2)
        self.assertAlmostEqual(gap["g_min"], .06)
        merged, = (s for s in gap["sides"] if len(s["indices"]) > 1)
        self.assertEqual(merged["indices"], [4, 0])
        self.assertEqual(merged["labels"], [wrapped.edges[4], wrapped.edges[0]])

    def test_binary_split_crossing_first_vertex(self):
        points = [(4099, 4), (4102, 8), (4098, 11), (4092, 3), (4096, 0)]
        for number in (int, float):
            ring = polygon("duct", [(number(x), number(y)) for x, y in points])
            mesh = build(ring, n=4, h=2.5, lower=.625)
            gap, = mesh.gap_diagnostics["channels"]
            self.assertIn((4, 0), [side["indices"] for side in gap["sides"]])
            self.assertEqual(set(mesh.boundaries), set(ring.edges))
            self.assertAlmostEqual(gap["length"], 10.)
            self.assertAlmostEqual(gap["g_min"], 5.)

    def test_near_collinear_qualification(self):
        for length in (2., 2.+2**-42, 3.):
            pts = [(0., 0.), (length, 0.), (length, 1.), (length/2, 1.+2**-42), (0., 1.)]
            ring = polygon("duct", pts)
            if length == 3.:
                self.assertEqual(len(build(ring, n=4, h=.5, lower=.125).gap_diagnostics["channels"]), 1)
                continue
            with self.subTest(length=length):
                with self.assertRaises(MeshError) as exc:
                    build(ring, n=4, h=.5, lower=.125)
                self.assertEqual(exc.exception.code, "MESH_GAP_UNKNOWN")
                self.cli(self.doc(ring, count=4, low=.125, high=.5), "MESH_GAP_UNKNOWN")
        # A merged chord lies just inside the angular limit but one
        # constituent segment is steeper than the allowed angle.
        y = .958262487936978
        top = [(5., y), (2.5, (.3+y)/2+2**-42), (0., .3)]
        duct = polygon("duct", [(0., -.3), (5., -y), *top])
        self.cli(self.doc(duct, count=4, high=.5), "MESH_GAP_UNKNOWN")

    def test_only_executable_size_against_internal_target(self):
        doc = self.doc(box("duct", 0., 0., .3125, .0625), count=4, low=.015625, high=.03125)
        lo = "0.0156249999999999999"
        for hi in ("0.0156250000000000001", "0.015625000000000002"):
            text = doc.replace("0.015625,", lo+",").replace("0.03125,", hi+",")
            for width in ("0.0625", "0.0625000000000000002"):
                with self.subTest(hi=hi, width=width):
                    report = self.cli(text.replace("0.0625]", width+"]"))
                    self.assertEqual(report["strategy"], "uniform")
                    gap, = report["channels"]
                    self.assertEqual(gap["size_comparison"]["maximum"]["relation"], "below")
                    self.assertEqual(gap["target"], .015625)
                    self.assertEqual(report["mechanical_status"], "PASS")
            for width in ("0.0624999999999999998", "0.0624999999999999996"):
                self.cli(text.replace("0.0625]", width+"]"), "MESH_GAP_UNKNOWN")
            self.cli(text.replace("0.0625]", "0.0624999999999999995]"), "MESH_GAP_SIZE_CONFLICT")

    def test_backend_reads_executable_bounds_on_every_attempt(self):
        import sys
        import gmsh
        from omp_platform.meshing.planar_gaps import field_size

        settings = []

        def observe(frame, event, result):
            if event == "call" and frame.f_code is gmsh.model.mesh.generate.__code__:
                settings.append((gmsh.option.getNumber("Mesh.MeshSizeMin"),
                                 gmsh.option.getNumber("Mesh.MeshSizeMax"), []))
            if (event == "return" and frame.f_code is field_size.__code__
                    and frame.f_back.f_code.co_name == "<lambda>"):
                settings[-1][2].append(result)

        narrow = self.doc(box("duct", 0., 0., .625, .125), count=4, high=.03125)
        narrow = narrow.replace("0.01,", "0.0156250000000000001,").replace("0.03125,", "0.0156250000000000035,")
        rings = [box("outer", 0, 0, 14, 14), box("one", 3, 2, 3, 3.393320919214469),
                 box("two", 7, 2, 3, 3.393320919214469)]
        repair = self.doc(*rings, count=2, high=1.9664843935793597).replace("0.01,", "0.0100000000000000003,")
        for text, bound, attempts in ((narrow, .015625, 1), (repair, .01, 2)):
            settings.clear()
            previous = sys.getprofile()
            try:
                sys.setprofile(observe)
                report = self.cli(text)
            finally:
                sys.setprofile(previous)
            self.assertEqual(len(settings), attempts)
            for (low, high, values), record in zip(settings, report["attempts"], strict=True):
                self.assertEqual(low, math.nextafter(bound, math.inf))
                self.assertEqual(high, record["background"])
                if record["fields"]:
                    self.assertTrue(values)
                    self.assertTrue(all(low <= v <= high for v in values))
