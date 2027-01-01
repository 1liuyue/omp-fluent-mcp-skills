"""General Gmsh sizing through the public API and actual CLI mesh files."""

import errno
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import unittest
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import asdict, replace
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from omp_fluent_mcp.cli import main
from omp_platform.ir import MeshIntentSpec, SourceSpec
from omp_platform.ir.mesh_intent import LocalSizing
from omp_platform.meshing import LocalControl, MeshError, compile_mesh_intent
from omp_platform.meshing.gmsh_general import generate_mesh
from tests.test_v5_mesh_intent import cube, square


def ball(center=(0.5, 0.5, 0), radius=0.15, size=0.025):
    return LocalControl("outer", 1.0, center, radius, size).as_local_sizing()


def request(*local, loops=None, shells=None, unit="m"):
    dim = 3 if shells else 2
    source = dict(kind="cad", dimension=dim, coord_unit=unit, sha256="a" * 64, rel_path="shape.step")
    if dim == 2:
        source.update(two_dim_space="planar", planar_depth_m=1.0, reference_depth_m=1.0)
    geometry = dict(shells=list(map(asdict, shells))) if shells else dict(loops=list(map(asdict, loops or [square()])))
    return dict(source=source, geometry=geometry, mesh_intent=dict(
        backend="gmsh", domain_extraction="direct_fluid",
        sizing=dict(min_size_m=0.02, max_size_m=0.08, local=list(local)),
    ))


def sizes(mesh, center, radius):
    """Reconstruct simplex measures from output coordinates and connectivity."""
    dim = mesh["dimension"]
    nodes = mesh["nodes"]
    xyz = np.array([[nodes[str(i)] for i in c] for cells in mesh["cells"].values() for c in cells])
    vectors = xyz[:, 1:] - xyz[:, :1]
    if dim == 2:
        a, b = vectors.transpose(1, 0, 2)
        measures = (a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]) / 2
        h = np.sqrt(4 * measures / math.sqrt(3))
    else:
        a, b, c = vectors.transpose(1, 0, 2)
        measures = (np.cross(a, b) * c).sum(axis=1) / 6
        h = np.cbrt(6 * math.sqrt(2) * measures)
    if not np.all(np.isfinite(measures) & (measures > 0)):
        raise AssertionError("invalid simplex")
    centers = np.pad(xyz.mean(axis=1), ((0, 0), (0, 3 - dim)))
    distance = np.linalg.norm(centers - center, axis=1)
    return h[distance <= radius], h[distance >= 3 * radius], measures.sum()


class GeneralSizing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def cli(self, doc, *, fail=False, out=None):
        cfg = self.root / "request.json"
        cfg.write_text(json.dumps(doc), encoding="utf-8")
        out = out or Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        path = out / "mesh.json"
        original = path.read_bytes() if path.exists() else None
        with redirect_stdout(io.StringIO()) as capture:
            rc = main(["mesh", str(cfg), "--out", str(out)])
        reply = json.loads(capture.getvalue())
        self.assertEqual(rc, int(fail), reply)
        if fail:
            self.assertEqual(reply["verdict"], "UNKNOWN")
            self.assertEqual(path.read_bytes() if path.exists() else None, original)
            return reply["error_code"]
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), reply["sha256"])
        mesh = json.loads(raw)
        plan = compile_mesh_intent(MeshIntentSpec.model_validate(doc["mesh_intent"]),
                                   SourceSpec.model_validate(doc["source"]))
        self.assertEqual(reply["plan_digest"], plan.plan_digest)
        self.assertEqual(mesh["plan_digest"], plan.plan_digest)
        self.assertEqual(reply["cells"], sum(map(len, mesh["cells"].values())))
        self.assertEqual(mesh["units"], "m")
        return mesh

    def test_unit_domains(self):
        for dim, center, geometry in ((2, (0.5, 0.5, 0), {}), (3, (0.5,) * 3, {"shells": [cube("outer")]})):
            with self.subTest(dim=dim):
                baseline = self.cli(request(**geometry))
                refined = self.cli(request(ball(center), **geometry))
                inner, far, measure = sizes(baseline, center, 0.15)
                fine, remote, refined_measure = sizes(refined, center, 0.15)
                for volume in (measure, refined_measure):
                    self.assertTrue(math.isclose(volume, 1, rel_tol=1e-7))
                self.assertEqual(set(refined["boundaries"]), set(baseline["boundaries"]))
                self.assertEqual(set(refined["cells"]), {"outer"})
                self.assertEqual(refined["interfaces"], [])
                self.assertGreaterEqual(len(inner), 10 if dim == 2 else 20)
                for region in (fine, far, remote):
                    self.assertGreaterEqual(len(region), 50 if dim == 2 else 100)
                self.assertLessEqual(np.median(fine), 1.5 * 0.025)
                self.assertLessEqual(np.median(fine) / np.median(inner), 0.65)
                self.assertLessEqual(np.median(fine) / np.median(remote), 0.65)
                self.assertLessEqual(abs(np.median(remote) / np.median(far) - 1), 0.15)

    def test_overlapping_minimum_and_order(self):
        coarse, fine = ball(size=0.05), ball()
        reference = self.cli(request(coarse))
        first = self.cli(request(coarse, fine))
        reverse = self.cli(request(fine, coarse))
        for key in ("cells", "nodes", "interfaces", "boundaries", "measures"):
            self.assertEqual(first[key], reverse[key])
        coarse_h, _, _ = sizes(reference, (0.5, 0.5, 0), 0.15)
        fine_h, _, _ = sizes(first, (0.5, 0.5, 0), 0.15)
        self.assertGreater(len(fine_h), len(coarse_h))
        self.assertLessEqual(np.median(fine_h), 0.65 * np.median(coarse_h))

    def test_partial_overlap_preserves_both_centers(self):
        left, right = (0.34, 0.5, 0), (0.66, 0.5, 0)
        controls = [ball(left, 0.21, 0.04), ball(right, 0.21, 0.02)]
        first = self.cli(request(*controls))
        reverse = self.cli(request(*reversed(controls)))
        for key in ("cells", "nodes", "interfaces", "boundaries", "measures"):
            self.assertEqual(first[key], reverse[key])
        for center, target in ((left, 0.04), (right, 0.02), ((0.5, 0.5, 0), 0.02)):
            inner, _, _ = sizes(first, center, 0.05 if center[0] == 0.5 else 0.1)
            self.assertGreater(len(inner), 5)
            self.assertLessEqual(np.median(inner), 1.5 * target)

    def test_rectangle_si_and_exclusive_output(self):
        for local in ([], [ball((0.5, 0.125, 0), 0.08, 0.03)]):
            meshes = []
            for unit, scale in (("m", 1), ("mm", 1000)):
                loop = replace(square(), points=tuple((x * scale, y * scale / 4) for x, y in square().points))
                doc = request(*local, loops=[loop], unit=unit)
                doc["mesh_intent"]["sizing"].update(min_size_m=0.025, max_size_m=0.10)
                out = self.root / (unit + str(len(local)))
                meshes.append(self.cli(doc, out=out))
                self.cli(request(ball()), out=out, fail=True)
                self.cli(request(ball(size=0.08)), out=out, fail=True)
            for key in ("cells", "nodes", "boundaries", "measures"):
                self.assertEqual(meshes[0][key], meshes[1][key])
            self.assertAlmostEqual(meshes[0]["measures"]["outer"], 0.25)

    def test_partial_intersection_and_empty_support(self):
        loops = [square(), square("hole", 0.3, 0.3, 0.4)]
        partial = (0.33, 0.5, 0.06)
        mesh = self.cli(request(ball(partial), loops=loops))
        inner, _, area = sizes(mesh, partial, 0.15)
        self.assertGreater(len(inner), 0)
        self.assertAlmostEqual(area, 0.84)
        self.assertEqual(set(mesh["boundaries"]), {e for ring in loops for e in ring.edges})
        valid = ball((0.15, 0.15, 0))
        for empty in (ball(), ball((2, 0, 0)), ball((-0.15, 0.5, 0)), ball((0.15, 0.15, 0.15)),
                      ball((0.15, 0.15, -0.16)), ball((0, 0, 0), radius=1e-8)):
            with self.subTest(empty=empty):
                error = self.cli(request(valid, empty, loops=loops), fail=True)
                self.assertEqual(error, "MESH_LOCAL_SIZING_UNCOVERED")
                with self.assertRaises(MeshError):
                    generate_mesh(dimension=2, loops=loops, size_m=0.08, min_size_m=0.02, local=[valid, empty])

    def test_large_radius_centroid_coverage(self):
        # R + x rounds to R throughout both squares. Only the positive-X
        # sphere has interior coverage, despite identical rounded distances.
        radius = float(2**54)
        tangent = ball((-radius, 0.5, 0), radius)
        inside = ball((radius, 0.5, 0), radius)
        for name, offset, local in (
            ("tangent", 0, [tangent]),
            ("bad_second", 0, [ball(), tangent]),
            ("outside", 0.25, [tangent]),
        ):
            loops = [square(x=offset)]
            with self.subTest(case=name, mode="api"):
                with self.assertRaises(MeshError) as exc:
                    generate_mesh(dimension=2, loops=loops, size_m=0.08, min_size_m=0.02, local=local)
                self.assertEqual(exc.exception.code, "MESH_LOCAL_SIZING_UNCOVERED")
            with self.subTest(case=name, mode="cli"):
                self.assertEqual(self.cli(request(*local, loops=loops), fail=True),
                                 "MESH_LOCAL_SIZING_UNCOVERED")

        mesh = generate_mesh(dimension=2, loops=[square()], size_m=0.08, min_size_m=0.02, local=[inside])
        published = self.cli(request(inside))
        self.assertAlmostEqual(mesh.measure, 1.0)
        self.assertAlmostEqual(published["measures"]["outer"], 1.0)
        self.assertGreater(len(published["cells"]["outer"]), 0)

    def test_shared_interface(self):
        shells = [cube("a"), cube("b", 1)]
        doc = request(ball((1, 0.5, 0.5), 0.22, 0.035), shells=shells)
        doc["mesh_intent"]["domain_extraction"] = "multi_region_assembly"
        mesh = self.cli(doc)
        self.assertEqual(set(mesh["boundaries"]), {k for shell in shells for k, _ in shell.faces})
        self.assertEqual(set(mesh["cells"]), {"a", "b"})
        adjacent = defaultdict(list)
        for zone, cells in mesh["cells"].items():
            _, _, volume = sizes(dict(mesh, cells={zone: cells}), (1, 0.5, 0.5), 0.22)
            self.assertTrue(math.isclose(volume, 1, rel_tol=1e-7))
            for cell in cells:
                for face in combinations(sorted(cell), 3):
                    adjacent[face].append(zone)
        interface, = mesh["interfaces"]
        self.assertEqual(interface["zones"], ["a", "b"])
        expected = {f for f, owners in adjacent.items() if sorted(owners) == ["a", "b"]}
        self.assertTrue(expected)
        self.assertEqual(len(interface["faces"]), len(expected))
        self.assertEqual({tuple(sorted(f)) for f in interface["faces"]}, expected)
        self.assertTrue(all(mesh["nodes"][str(i)][0] == 1 for f in expected for i in f))

    def test_step_in_millimetres(self):
        path = self.root / "shape.step"
        # OCC's writer can inherit a prior STEP reader's unit across gmsh.finalize().
        writer = """
import sys
import gmsh
gmsh.initialize(readConfigFiles=False, interruptible=False)
gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.add("block")
gmsh.model.occ.addBox(0, 0, 0, 1000, 1000, 1000)
gmsh.model.occ.synchronize()
gmsh.write(sys.argv[1])
gmsh.finalize()
"""
        subprocess.run([sys.executable, "-B", "-c", writer, str(path)], check=True, timeout=60)
        center = (0.5,) * 3
        doc = request(ball(center), unit="mm")
        del doc["geometry"]
        doc["source"] = dict(kind="cad", dimension=3, coord_unit="mm", rel_path=path.name,
                             sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        mesh = self.cli(doc)
        fine, far, volume = sizes(mesh, center, 0.15)
        self.assertTrue(math.isclose(volume, 1, rel_tol=1e-7))
        self.assertEqual(len(mesh["boundaries"]), 6)
        self.assertLessEqual(np.median(fine) / np.median(far), 0.65)
        self.assertEqual(doc["source"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_api_typed_and_adaptive(self):
        raw = ball(size=0.02)
        typed = LocalSizing.model_validate(raw)
        for control in (raw, typed):
            mesh = generate_mesh(dimension=2, loops=[square()], size_m=0.08, min_size_m=0.02,
                                 local=(control,))
            fine, far, _ = sizes(json.loads(json.dumps(asdict(mesh))), (0.5, 0.5, 0), 0.15)
            self.assertLessEqual(np.median(fine) / np.median(far), 0.65)
        typed.target.center_m[2] = False
        for invalid in (typed, dict(raw, target=typed.target), LocalSizing.model_validate(ball(size=0.08)),
                        ball((0.5, 0.5, np.bool_(False))), ball(radius=np.bool_(True))):
            with self.assertRaises(MeshError):
                generate_mesh(dimension=2, loops=[square()], size_m=0.08, min_size_m=0.02, local=[raw, invalid])

    def test_api_requires_lower_bound_only_for_local(self):
        options = dict(dimension=2, loops=[square()], size_m=0.08)
        self.assertAlmostEqual(generate_mesh(**options).measure, 1.0)
        for minimum in (None, False, 0, -1, math.nan, math.inf):
            with self.subTest(minimum=minimum), self.assertRaises(MeshError):
                generate_mesh(**options, min_size_m=minimum, local=[ball()])
        with self.assertRaises(MeshError):
            generate_mesh(**options, local=[ball()])

    def test_api_nonfinite_or_boolean_second_ball(self):
        for value in (True, False, np.bool_(True), np.bool_(False), math.nan, math.inf, -math.inf):
            for field in ("size_m", "radius_m", 0, 1, 2):
                raw, typed = ball(), LocalSizing.model_validate(ball())
                if field == "size_m":
                    raw[field] = typed.size_m = value
                elif field == "radius_m":
                    raw["target"][field] = typed.target.radius_m = value
                else:
                    raw["target"]["center_m"][field] = typed.target.center_m[field] = value
                for local in ([ball(), raw], (ball(), typed)):
                    with self.subTest(value=value, field=field, kind=type(local)), self.assertRaises(MeshError):
                        generate_mesh(dimension=2, loops=[square()], size_m=0.08, min_size_m=0.02, local=local)

    def test_bad_second_control(self):
        unsupported = [
            dict(kind="box", minimum_m=[0] * 3, maximum_m=[1] * 3),
            dict(kind="cylinder", center_m=[0] * 3, radius_m=1, axis=[1, 0, 0], height_m=2),
            *(dict(kind=k, labels=["outer"]) for k in ("boi_body", "edge_labels", "face_labels")),
        ]
        for invalid in (
            *(dict(target=t, size_m=0.025) for t in unsupported),
            *(ball(size=v) for v in (0.019, 0.08, 0.09, True, float("nan"), float("inf"))),
            *(ball(radius=v) for v in (0, -1, True, float("nan"), float("inf"))),
            *(ball(c) for c in ((0, 0), (0, 0, 0, 0), (0.5, 0.5, False), (0, 0, float("inf")))),
        ):
            with self.subTest(invalid=invalid):
                self.cli(request(ball(), invalid), fail=True)
                with self.assertRaises(MeshError):
                    generate_mesh(dimension=2, loops=[square()], size_m=0.08, min_size_m=0.02,
                                  local=[ball(), invalid])

    def test_mixed_operations(self):
        for other in (
            dict(boundary_layers=[dict(walls=["wall"], first_height_m=0.001, layers=5, growth_rate=1.2)]),
            dict(capping={"a": dict(labels=["wall"], zone_type="outlet")}),
            dict(region_rules=[dict(pattern="outer", action="discard")]),
            dict(discard_dead_zones=False), dict(domain_extraction="external_enclosure"),
            dict(curvature_angle_deg=12), dict(cells_per_gap=8),
        ):
            with self.subTest(other=other):
                doc = request(ball())
                intent = doc["mesh_intent"]
                if "curvature_angle_deg" in other or "cells_per_gap" in other:
                    intent = intent["sizing"]
                intent.update(other)
                self.assertEqual(self.cli(doc, fail=True), "unsupported_general_mesh_controls")


class MeshPublication(unittest.TestCase):
    def cases(self):
        for local in ([], [ball()], None):
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.cfg = root / "spec.json"
                if local is None:
                    duct = replace(square(), points=tuple((x, y/4) for x, y in square().points))
                    doc = request(loops=[duct])
                    doc["mesh_intent"]["sizing"]["cells_per_gap"] = 4
                else:
                    doc = request(*local)
                self.cfg.write_text(json.dumps(doc), encoding="utf-8")
                self.out = root / "output"
                self.out.mkdir()
                self.path = self.out / "mesh.json"
                yield bool(local)

    def invoke(self, *, fail=False, publish=True):
        args = ["mesh", str(self.cfg)]
        if publish:
            args.extend(["--out", str(self.out)])
        with redirect_stdout(io.StringIO()) as capture:
            rc = main(args)
        result = json.loads(capture.getvalue())
        self.assertEqual(rc, int(fail), result)
        if fail:
            self.assertEqual(result["verdict"], "UNKNOWN")
        elif publish:
            self.verify_file(result)
        return result

    def verify_file(self, result):
        data = self.path.read_bytes()
        self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(Path(result["mesh_path"]), self.path)
        mesh = json.loads(data)
        self.assertEqual(mesh["plan_digest"], result["plan_digest"])
        self.assertEqual(sum(map(len, mesh["cells"].values())), result["cells"])
        self.assertEqual(len(mesh["nodes"]), result["nodes"])

    def test_normal_and_no_out(self):
        for _ in self.cases():
            result = self.invoke(publish=False)
            self.assertTrue({"mesh_path", "sha256"}.isdisjoint(result))
            self.assertFalse(list(self.cfg.parent.rglob("mesh.json")))
            self.assertEqual(self.invoke()["plan_digest"], result["plan_digest"])
            self.assertEqual(list(self.out.iterdir()), [self.path])

    def test_short_write_and_digest_failure(self):
        def short_write(payload, stream, **kwargs):
            stream.write("{")
            raise OSError(errno.ENOSPC, "injected")

        for _ in self.cases():
            with patch("json.dump", side_effect=short_write):
                self.assertEqual(self.invoke(fail=True)["errno"], errno.ENOSPC)
            self.assertFalse(list(self.out.iterdir()))
            with patch("omp_fluent_mcp.cli_v5.sha256_file", side_effect=OSError(errno.EIO, "injected")):
                self.assertEqual(self.invoke(fail=True)["errno"], errno.EIO)
            self.assertFalse(list(self.out.iterdir()))

    def test_original_and_late_competitor(self):
        def hash_then_compete(draft):
            digest = hashlib.sha256(Path(draft).read_bytes()).hexdigest()
            with self.path.open("xb") as stream:
                stream.write(b"COMPETITOR")
            return digest

        for _ in self.cases():
            with patch("omp_fluent_mcp.cli_v5.sha256_file", side_effect=hash_then_compete):
                self.assertEqual(self.invoke(fail=True)["errno"], errno.EEXIST)
            self.assertEqual(self.path.read_bytes(), b"COMPETITOR")
            self.path.write_bytes(b"ORIGINAL")
            original = hashlib.sha256(self.path.read_bytes()).hexdigest()
            self.assertEqual(self.invoke(fail=True)["errno"], errno.EEXIST)
            self.assertEqual(self.path.read_bytes(), b"ORIGINAL")
            self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), original)
            self.assertEqual(list(self.out.iterdir()), [self.path])

    def test_two_native_publishers(self):
        # Both processes finish writing and hashing before either can publish.
        worker = """
import sys, time
from pathlib import Path
from omp_fluent_mcp import cli_v5
from omp_fluent_mcp.cli import main
original = cli_v5.sha256_file
def synchronized(draft):
    result = original(draft)
    Path(sys.argv[3]).touch()
    deadline = time.monotonic() + 60
    while not Path(sys.argv[4]).exists():
        if time.monotonic() > deadline:
            raise TimeoutError('publisher barrier')
        time.sleep(0.02)
    return result
cli_v5.sha256_file = synchronized
sys.exit(main(['mesh', sys.argv[1], '--out', sys.argv[2]]))
"""

        def publish(index):
            return subprocess.run(
                [sys.executable, "-B", "-c", worker, str(configs[index]), str(self.out),
                 str(ready[index]), str(ready[1-index])], capture_output=True, timeout=100,
            )

        for _ in self.cases():
            configs = [self.cfg, self.cfg.with_name("other.json")]
            doc = json.loads(self.cfg.read_bytes())
            doc["geometry"]["loops"][0]["zone"] = "other"
            configs[1].write_text(json.dumps(doc), encoding="utf-8")
            ready = [cfg.with_suffix(".ready") for cfg in configs]
            with ThreadPoolExecutor(max_workers=2) as pool:
                runs = list(pool.map(publish, (0, 1)))
            self.assertTrue(all(p.exists() for p in ready), [r.stderr for r in runs])
            self.assertEqual(sorted(r.returncode for r in runs), [0, 1])
            winner = next(i for i, r in enumerate(runs) if r.returncode == 0)
            self.verify_file(json.loads(runs[winner].stdout))
            self.assertEqual(set(json.loads(self.path.read_bytes())["cells"]), [{"outer"}, {"other"}][winner])
            self.assertEqual(json.loads(runs[1-winner].stdout)["errno"], errno.EEXIST)
            self.assertEqual(list(self.out.iterdir()), [self.path])

    def test_post_commit_cleanup_error(self):
        for _ in self.cases():
            with patch("shutil.rmtree", side_effect=OSError(errno.EIO, "injected")):
                result = self.invoke()
            self.assertIn("cleanup_warning", result)
            self.verify_file(result)

    def test_symlink_and_dangling_target(self):
        for _ in self.cases():
            target = self.out / "other"
            try:
                self.path.symlink_to(target)
            except OSError as exc:
                if os.name != "nt" or exc.winerror != 1314:
                    raise
                # Non-elevated Windows without symbolic link privileges.
                import _winapi
                target.mkdir()
                _winapi.CreateJunction(str(target), str(self.path))
                self.invoke(fail=True)
                self.assertFalse(list(target.iterdir()))
                target.rmdir()
                self.invoke(fail=True)
                self.assertTrue(self.path.is_junction())
                self.assertFalse(target.exists())
            else:
                self.invoke(fail=True)
                self.assertFalse(target.exists())
                target.write_bytes(b"ORIGINAL")
                self.invoke(fail=True)
                self.assertTrue(self.path.is_symlink())
                self.assertEqual(target.read_bytes(), b"ORIGINAL")

    if os.name == "nt":
        def test_windows_without_links(self):
            for _ in self.cases():
                with patch("os.link", side_effect=OSError(errno.ENOTSUP, "injected")):
                    self.invoke()
                self.assertEqual(list(self.out.iterdir()), [self.path])

        def test_windows_unavailable_rename(self):
            for _ in self.cases():
                with patch("os.rename", side_effect=OSError(errno.ENOTSUP, "injected")):
                    self.assertEqual(self.invoke(fail=True)["errno"], errno.ENOTSUP)
                self.assertFalse(list(self.out.iterdir()))

    if sys.platform == "linux":
        def test_linux_native_rename_noreplace(self):
            for _ in self.cases():
                with patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "injected")):
                    winner = self.invoke()
                    self.assertEqual(self.invoke(fail=True)["errno"], errno.EEXIST)
                    self.verify_file(winner)
                self.assertEqual(list(self.out.iterdir()), [self.path])

        def test_linux_missing_primitives_and_link_errors(self):
            import gmsh  # Load native bindings before simulating missing libc symbols.

            for _ in self.cases():
                with (patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "injected")),
                      patch("ctypes.CDLL", return_value=object())):
                    self.assertEqual(self.invoke(fail=True)["errno"], errno.EOPNOTSUPP)
                for code in (errno.EIO, errno.EPERM, errno.EACCES, errno.ENOENT, errno.EEXIST):
                    with patch("os.link", side_effect=OSError(code, "injected")):
                        self.assertEqual(self.invoke(fail=True)["errno"], code)
                self.assertFalse(list(self.out.iterdir()))
