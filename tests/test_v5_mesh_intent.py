"""Offline acceptance cases C3-01 through C3-20."""

import hashlib
import unittest
from dataclasses import replace

from omp_platform.ir import MeshIntentSpec, SourceSpec
from omp_platform.ir.schema import QuantitySpec
from omp_platform.meshing.adaptive_refine import (
    GradientTarget,
    RefinementError,
    StopReason,
    YPlusTarget,
    plan_adaptive_refinement,
    verify_refined_mesh_handoff,
)
from omp_platform.meshing.gmsh_general import Loop, Shell, generate_mesh
from omp_platform.meshing.intent_compiler import (
    MeshError,
    compile_mesh_intent,
    dispatch_native_ops,
    mesh_digest,
    verify_post_meshing_readback,
)
from omp_platform.verdicts import Verdict

GOOD = {"min_cell_volume": 0.01, "min_orthogonal_quality": 0.4, "max_skewness": 0.6}
EXT = {"stage": "surface", "path": "repair.mode", "value": "smooth"}
TREE = {
    "nodes": {
        "repair": {"stage": "surface", "node_type": "real", "read_only": False},
        "repair.mode": {
            "stage": "surface",
            "node_type": "string",
            "read_only": False,
            "allowed_values": ["smooth", "preserve"],
        },
        "repair.weight": {"stage": "surface", "node_type": "real", "read_only": False, "min_value": 0.0},
        "repair.limit": {"stage": "surface", "node_type": "int", "read_only": True},
        "repair.alias": {
            "stage": "surface",
            "node_type": "real",
            "read_only": False,
            "effects": ["sizing.min_size_m"],
        },
    }
}
PIN = {"api_tree": TREE, "api_tree_digest": mesh_digest(TREE)}


def compile_plan(backend="fluent-watertight", unit="m", zones=None, **kwargs):
    source = SourceSpec(
        rel_path="input",
        sha256="a" * 64,
        dimension=3,
        coord_unit=unit,
        kind="mesh" if backend == "external-import" else "cad",
    )
    intent = MeshIntentSpec(backend=backend, domain_extraction="direct_fluid", **kwargs)
    return compile_mesh_intent(intent, source, discovered_zones=zones, **PIN)


class Compiler(unittest.TestCase):
    def test_01_planar_source(self):
        def build(unit, depth):
            source = SourceSpec(
                rel_path="part",
                sha256="f" * 64,
                kind="cad",
                dimension=2,
                two_dim_space="planar",
                coord_unit=unit,
                planar_depth={"value": depth, "unit": unit},
                reference_depth_m=1.0,
            )
            intent = MeshIntentSpec(
                backend="gmsh",
                domain_extraction="direct_fluid",
                sizing={"min_size_m": 0.001, "max_size_m": 0.01},
            )
            return compile_mesh_intent(intent, source)

        for plan in (build("m", 0.001), build("mm", 1.0)):
            self.assertEqual(plan.dimension, 2)
            self.assertEqual(plan.operations[0]["planar_depth_m"], 0.001)
            self.assertEqual(plan.protected["sizing"]["min_size_m"], 0.001)

    def test_01_source_units_and_si_fields(self):
        def plan(value, unit):
            size = QuantitySpec(value=value, unit=unit).length_m()
            return compile_plan(unit=unit, sizing={"min_size_m": size, "max_size_m": size})

        mm = plan(1.0, "mm")
        metres = plan(0.001, "m")
        self.assertEqual(mm.operations[1:], metres.operations[1:])
        self.assertEqual(mm.operations[0]["scale_to_m"], 0.001)
        self.assertEqual(mm.protected["sizing"]["min_size_m"], 0.001)
        self.assertEqual(mm.plan_digest, plan(1.0, "mm").plan_digest)
        with self.assertRaises(TypeError):
            mm.protected["sizing"]["min_size_m"] = 1

    def test_02_watertight(self):
        targets = [
            {"kind": "box", "minimum_m": [0] * 3, "maximum_m": [1] * 3},
            {"kind": "sphere", "center_m": [0] * 3, "radius_m": 1.0},
            {"kind": "cylinder", "center_m": [0] * 3, "radius_m": 1.0, "axis": [1, 0, 0], "height_m": 2.0},
            *({"kind": k, "labels": ["part"]} for k in ("boi_body", "face_labels", "edge_labels")),
        ]
        plan = compile_plan(
            capping={"end": {"labels": ["rim"], "zone_type": "outlet"}},
            sizing={
                "min_size_m": 0.001,
                "max_size_m": 0.1,
                "curvature_angle_deg": 15.0,
                "cells_per_gap": 3,
                "local": [{"target": t, "size_m": 0.01} for t in targets],
            },
            region_rules=[{"pattern": "air*", "action": "fluid"}],
            boundary_layers=[
                {"walls": [w], "first_height_m": h, "layers": 6, "growth_rate": 1.2}
                for w, h in [("hot", 0.001), ("cold", 0.002)]
            ],
        )
        ops = plan.operations
        self.assertEqual(
            [o["target"]["kind"] for o in ops if o["op"] == "local_sizing"], [t["kind"] for t in targets]
        )
        self.assertEqual([o["first_height_m"] for o in ops if o["op"] == "boundary_layer"], [0.001, 0.002])
        self.assertTrue({"cap", "cells_per_gap", "curvature_angle_deg"} <= {o["op"] for o in ops})
        self.assertTrue(plan.protected["discard_dead_zones"])

    def test_03_ftm_region_identity(self):
        plan = compile_plan("fluent-ftm", zones={"core": "fluid", "stale": "dead"})
        self.assertTrue({"repair", "wrap", "verify_regions"} <= {o["op"] for o in plan.operations})
        for zones in ({}, {"other": "fluid"}):
            with self.assertRaisesRegex(MeshError, "MESH_NATIVE_READBACK_DRIFT"):
                verify_post_meshing_readback(plan, dict(plan.protected, zones=zones), GOOD)

    def test_04_external_and_gmsh(self):
        plan = compile_plan(
            "external-import",
            "in",
            {"air1": "unknown"},
            region_rules=[{"pattern": "air*", "action": "fluid"}],
        )
        self.assertEqual(plan.zones, {"air1": "fluid"})
        self.assertEqual(
            compile_plan("external-import", zones={"wall-01": "unknown"}).zones, {"wall-01": "wall"}
        )
        recipe = {"method": "external-mesh-import", "profile": "laminar-channel", "max_cells": 500}
        with self.assertRaisesRegex(MeshError, "MESH_CAPABILITY_UNSUPPORTED"):
            compile_plan("external-import", recipe=dict(recipe, min_size_m=0.001))
        with self.assertRaisesRegex(MeshError, "MESH_CELL_BUDGET_UNVERIFIED"):
            limited = compile_plan("external-import", recipe=recipe)
            verify_post_meshing_readback(limited, limited.protected, dict(GOOD, cell_count=501))
        self.assertEqual(plan.protected["scale_to_m"], 0.0254)
        self.assertEqual(
            [o["op"] for o in plan.operations], ["validate_source", "map_roles", "quality_check"]
        )
        with self.assertRaises(ValueError):
            compile_plan("external-import", "unknown")
        with self.assertRaisesRegex(MeshError, "MESH_CAPABILITY_UNSUPPORTED"):
            compile_plan("external-import", sizing={"min_size_m": 0.1, "max_size_m": 0.2})
        self.assertIn("generate", [o["op"] for o in compile_plan("gmsh").operations])
        for backend in ("gmsh", "external-import"):
            with self.assertRaisesRegex(MeshError, "MESH_CAPABILITY_UNSUPPORTED"):
                compile_plan(backend, native_meshing_ops=[EXT])

    def reject(self, code, op, **pin):
        calls = []
        with self.assertRaises(MeshError) as exc:
            dispatch_native_ops("fluent-watertight", [EXT, op], calls.append, **(pin or PIN))
        self.assertEqual(exc.exception.code, code)
        self.assertEqual(calls, [])

    def test_05_same_value_and_alias(self):
        for path in (
            "sizing.min_size_m",
            "sizing",
            "boundary_layers.hot",
            "regions",
            "units",
            "repair",
            "repair.alias",
        ):
            self.reject("S6_SHADOWED_FIELD", dict(EXT, path=path, value=0.001))
        with self.assertRaisesRegex(MeshError, "S6_SHADOWED_FIELD"):
            compile_plan(
                unit="mm",
                sizing={"min_size_m": 0.001, "max_size_m": 0.002},
                native_meshing_ops=[dict(EXT, path="sizing.min_size_m", value=0.001)],
            )

    def test_06_quality(self):
        self.reject("S6_QUALITY_OVERRIDE", dict(EXT, path="quality_gate.enabled", value=False))

    def test_07_forbidden_forms(self):
        for key in (
            "file",
            "File_Name",
            "parallel",
            "tui",
            "scheme",
            "command",
            "udf",
            "script",
            "directory",
        ):
            for path in (key + ".x", ["repair", key, "x"]):
                self.reject("S6_FORBIDDEN_PATH", dict(EXT, path=path))
            self.reject("S6_FORBIDDEN_PATH", dict(EXT, value={"child": {key: True}}))

    def test_08_unknown_and_enum(self):
        self.reject("S6_INVALID_ENUM", dict(EXT, value="unknown"))
        for op in (dict(EXT, extra=42), dict(EXT, path="bad"), dict(EXT, stage="bad")):
            self.reject("S6_UNKNOWN_OPERATION", op)

    def test_09_atomic_and_qualified(self):
        self.reject("S6_API_TREE_MISMATCH", EXT, api_tree=TREE, api_tree_digest="0" * 64)
        self.reject("S6_READ_ONLY", dict(EXT, path="repair.limit", value=1))
        for bad in (False, -1.0, float("nan"), float("inf"), "0.1"):
            self.reject("S6_INVALID_VALUE", dict(EXT, path="repair.weight", value=bad))

    def test_10_readback(self):
        calls = []
        dispatch_native_ops("fluent-ftm", [EXT], calls.append, **PIN)
        self.assertEqual(calls[0]["value"], "smooth")
        plan = compile_plan(native_meshing_ops=[EXT])
        self.assertEqual(
            verify_post_meshing_readback(plan, plan.protected, GOOD)["overall_verdict"],
            Verdict.EVIDENCE_COMPLETE,
        )
        with self.assertRaisesRegex(MeshError, "MESH_NATIVE_READBACK_DRIFT"):
            verify_post_meshing_readback(plan, dict(plan.protected, units="mm"), GOOD)
        with self.assertRaisesRegex(MeshError, "MESH_QUALITY_FAILED"):
            verify_post_meshing_readback(plan, plan.protected, {})


def square(name="outer", x=0, y=0, side=1):
    return Loop(
        name,
        ((x, y), (x + side, y), (x + side, y + side), (x, y + side), (x, y)),
        tuple(name + "-" + s for s in ("bottom", "right", "top", "left")),
    )


def cube(name, x=0, y=0, z=0, side=1):
    lower = tuple((a, b, z) for a, b in square(name, x, y, side).points[:-1])
    upper = tuple((a, b, z + side) for a, b, _ in lower)
    faces = [lower[::-1], upper]
    for i in range(4):
        faces.append((lower[i - 1], lower[i], upper[i], upper[i - 1]))
    return Shell(name, tuple((name + str(i), face) for i, face in enumerate(faces)))


class Gmsh(unittest.TestCase):
    def test_disjoint_and_reversed(self):
        island = square("island", x=3)
        island = replace(island, points=island.points[::-1], edges=island.edges[::-1])
        mesh = generate_mesh(dimension=2, loops=[square(), island], size_m=0.3)
        self.assertAlmostEqual(mesh.measure, 2.0)
        self.assertEqual(set(mesh.cells), {"outer", "island"})

    def test_overlap_rejected(self):
        with self.assertRaisesRegex(MeshError, "MESH_OVERLAPPING_REGIONS"):
            generate_mesh(dimension=3, shells=[cube("a"), cube("b", 0.5)], size_m=0.35)

    def test_11_square(self):
        mesh = generate_mesh(dimension=2, loops=[square()], size_m=0.2)
        self.assertAlmostEqual(mesh.measure, 1.0)
        self.assertEqual(set(mesh.boundaries), set(square().edges))
        self.assertTrue(all(mesh.boundaries.values()))
        self.assertGreater(len(mesh.cells["outer"]), 2)

    def test_12_cube(self):
        mesh = generate_mesh(dimension=3, shells=[cube("a")], size_m=0.3)
        self.assertAlmostEqual(mesh.measure, 1.0)
        self.assertEqual(set(mesh.boundaries), {"a" + str(i) for i in range(6)})
        self.assertGreater(len(mesh.cells["a"]), 6)

    def test_13_open(self):
        for geometry in ({"loops": [square()]}, {"shells": [Shell("open", cube("a").faces[:1])]}):
            with self.assertRaisesRegex(MeshError, "MESH_DIMENSION_MISMATCH"):
                generate_mesh(dimension=3, size_m=0.2, **geometry)

    def test_14_holes(self):
        loops = [square("h1", 0.5, 0.5), square(side=4), square("h2", 2.5, 2.5)]
        mesh = generate_mesh(dimension=2, loops=loops, size_m=0.35)
        self.assertAlmostEqual(mesh.measure, 14.0)
        self.assertEqual(set(mesh.boundaries), {e for r in loops for e in r.edges})
        for tri in mesh.cells["outer"]:
            x, y = (sum(axis) / 3 for axis in zip(*(mesh.nodes[n] for n in tri)))
            for a in (0.5, 2.5):
                self.assertFalse(a < x < a + 1 and a < y < a + 1)
        island = generate_mesh(dimension=2, size_m=0.35, loops=loops + [square("inner", 0.7, 0.7, 0.5)])
        self.assertAlmostEqual(island.measures["inner"], 0.25)
        self.assertAlmostEqual(island.measure, 14.25)

    def test_15_bad_rings(self):
        outer = square(side=4)
        for loops in (
            [replace(outer, points=((0, 0), (2, 2), (0, 2), (3, 0), (0, 0)))],
            [replace(outer, points=outer.points[:-1])],
            [outer, square("hole", 3.5, 1)],
            [outer, square("h", 1, 1), square("k", 1.5, 1.5)],
        ):
            with self.assertRaisesRegex(MeshError, "MESH_INVALID_LOOP"):
                generate_mesh(dimension=2, loops=loops, size_m=0.3)

    def test_16_conformal(self):
        mesh = generate_mesh(dimension=3, shells=[cube("a"), cube("b", 1)], size_m=0.35)
        self.assertAlmostEqual(mesh.measure, 2.0)
        self.assertEqual(set(mesh.cells), {"a", "b"})
        faces = mesh.interfaces["a", "b"]
        self.assertGreater(len(faces), 0)
        for f in faces:
            for cells in mesh.cells.values():
                self.assertEqual(sum(set(f) <= set(cell) for cell in cells), 1)
            self.assertTrue(all(mesh.nodes[n][0] == 1.0 for n in f))

    def test_16_cavity(self):
        mesh = generate_mesh(dimension=3, shells=[cube("a", side=3), cube("b", 1, 1, 1)], size_m=0.5)
        self.assertAlmostEqual(mesh.measure, 26.0)
        self.assertEqual(set(mesh.cells), {"a"})
        self.assertEqual(len(mesh.boundaries), 12)


A = hashlib.sha256(b"mesh A").hexdigest()
B = hashlib.sha256(b"mesh B").hexdigest()
WALL = YPlusTarget("wall", 0.0001, 1.0, ((4.0, 1.0),), 1.0)
HOT = GradientTarget("hot", (2.0, 3.0), 0.2, (3.0, 4.0), 2.0, 0.4)


def plan(**options):
    defaults = {
        "active_sha256": A,
        "previous_metrics": GOOD,
        "previous_imbalance": 0.001,
        "max_cells": 100000,
        "predicted_cells": 100000,
        "walls": [WALL],
    }
    return plan_adaptive_refinement(**(defaults | options))


def verify(candidate, **options):
    defaults = {
        "mesh_bytes": b"mesh B",
        "mesh_sha256": B,
        "actual_cells": 100000,
        "metrics": GOOD,
        "imbalance": 0.001,
        "first_heights_m": {"wall": 0.00005},
    }
    return verify_refined_mesh_handoff(candidate, **(defaults | options))


class Adaptive(unittest.TestCase):
    def test_17_direction(self):
        self.assertLess(plan().walls[0].first_height_m, 0.0001)
        full = plan(walls=[replace(WALL, alpha=1.0, max_factor=4.0)])
        self.assertAlmostEqual(full.walls[0].first_height_m, 0.000025)
        with self.assertRaisesRegex(RefinementError, "REFINE_WRONG_DIRECTION"):
            verify(plan(), first_heights_m={"wall": 0.0002})
        low = replace(WALL, wall="other", samples=((0.25, 0.96), (12.0, 0.04)))
        multi = plan(walls=[low, WALL])
        self.assertAlmostEqual(multi.walls[0].first_height_m, 0.0002)
        self.assertTrue(verify(multi, first_heights_m={"wall": 0.00005, "other": 0.0002}).promoted)

    def test_17_feedback_and_stop(self):
        for t in [
            replace(WALL, samples=()),
            replace(WALL, total_area_m2=2.0),
            *(replace(WALL, samples=((v, 1.0),)) for v in (None, -1.0, float("inf"), float("nan"))),
            *(replace(WALL, target=v) for v in (0, -1.0, float("nan"))),
        ]:
            with self.assertRaisesRegex(RefinementError, "INVALID_FEEDBACK"):
                plan(walls=[t])
        self.assertEqual(plan(walls=[replace(WALL, target=4.0)]).reason, StopReason.CONVERGED)
        end = plan(iteration=5)
        self.assertEqual(end.reason, StopReason.MAX_ITERATIONS)
        with self.assertRaisesRegex(RefinementError, "REFINE_TERMINATED"):
            verify(end)

    def test_18_gradient(self):
        low = replace(HOT, region="cold", gradient=(0.1, 0.2))
        high3 = replace(HOT, region="hot3", gradient=(3.0, 4.0, 5.0), center_m=(1.0, 2.0, 3.0))
        candidate = plan(walls=[], gradients=[low, HOT, high3])
        self.assertEqual([v.region for v in candidate.local], ["hot", "hot3"])
        self.assertAlmostEqual(candidate.local[0].indicator, 0.5)
        self.assertEqual(candidate.local[0].center_m, (2.0, 3.0, 0.0))
        self.assertEqual(candidate.local[0].size_m, 0.1)
        self.assertTrue(verify(candidate, first_heights_m=None).promoted)
        self.assertEqual(plan(walls=[], gradients=[low]).reason, StopReason.CONVERGED)
        for ref in (0, -1.0, float("nan")):
            with self.assertRaisesRegex(RefinementError, "INVALID_FEEDBACK"):
                plan(gradients=[replace(HOT, phi_ref=ref)])

    def test_19_budget(self):
        for action in (lambda: plan(predicted_cells=100001), lambda: verify(plan(), actual_cells=100001)):
            with self.assertRaisesRegex(RefinementError, "REFINE_CELL_BUDGET_EXCEEDED") as exc:
                action()
            self.assertEqual(exc.exception.reason, StopReason.BUDGET_EXCEEDED)
            self.assertEqual(exc.exception.active_sha256, A)
        self.assertTrue(verify(plan()).promoted)

    def test_20_binding(self):
        for options in (
            {"mesh_sha256": None},
            {"mesh_sha256": A},
            {"mesh_bytes": b"mesh A", "mesh_sha256": A},
            {"mesh_bytes": b"mesh C"},
        ):
            with self.assertRaisesRegex(RefinementError, "MESH_DIGEST_MISMATCH") as exc:
                verify(plan(), **options)
            self.assertEqual(exc.exception.active_sha256, A)
        result = verify(plan())
        self.assertEqual(result.active_sha256, B)
        self.assertEqual(result.verdict, Verdict.EVIDENCE_COMPLETE)

    def test_20_rollback(self):
        for options in (
            {"metrics": {}},
            {"metrics": dict(GOOD, min_cell_volume=-1.0)},
            {"metrics": dict(GOOD, max_skewness=0.7)},
            {"imbalance": 0.002},
        ):
            result = verify(plan(), **options)
            self.assertEqual(result.active_sha256, A)
            self.assertFalse(result.promoted)
            self.assertEqual(result.reason, StopReason.QUALITY_DEGRADED)
            self.assertEqual(result.verdict, Verdict.BLOCKED)
