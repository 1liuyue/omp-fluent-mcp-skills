"""Offline numerical contracts for CaseGraph observations and the read-only wire tool."""
from itertools import product
import math
from pathlib import Path
import tempfile
import tracemalloc
import unittest

import h5py
import numpy as np

from omp_platform.ir import ObservationSpec
from omp_platform.post.postop import PostOp, cross_check_observations, temporal_observation
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_v5_ir_v4 import graph
from tests import test_v5_adapter_and_conservation as transactions


def shard(group, key, values, first=1):
    ds = group.create_dataset(key, data=values)
    ds.attrs.update(minId=first, maxId=first+len(values)-1)
    return ds


def zones(mesh, location, names, sizes):
    table = mesh.create_group(location+"/zoneTopology")
    table["name"] = [np.bytes_(";".join(names))]
    table["maxId"] = np.cumsum(sizes)
    table["minId"] = np.cumsum(sizes)-sizes+1
    table["c1"] = np.zeros(len(names), dtype=int)


def fixture(cas, dat, dim=3):
    # Unit squares/cubes. Inward CFF face winding in 3D, counterclockwise edges in 2D.
    points, faces, centers = [], [], []
    for base in product(range(3), *([range(2)]*(dim-1))):
        offset = len(points)+1
        square = [(0, 0), (1, 0), (1, 1), (0, 1)]
        if dim == 2:
            vertices = square
            loops = [[1, 2], [3, 0], [0, 1], [2, 3]]
        else:
            vertices = [(x, y, z) for z in (0, 1) for x, y in square]
            loops = [[1, 5, 6, 2], [0, 3, 7, 4], [0, 4, 5, 1],
                     [3, 2, 6, 7], [0, 1, 2, 3], [4, 7, 6, 5]]
        points.extend(np.array(vertices)+base)
        faces.extend(np.array(loops)+offset)
        centers.append(np.array(base)+.5)
    count, total = len(centers), len(faces)
    with h5py.File(cas, "w") as f:
        mesh = f.create_group("meshes/1")
        mesh.attrs.update(dimension=dim, nodeCount=len(points), cellCount=count, faceCount=total)
        zones(mesh, "cells", ["volume", "solid"], [count*2//3, count//3])
        zones(mesh, "faces", ["right", "left", "others"], [1, 1, total-2])
        shard(mesh, "nodes/coords/1", np.array(points, float))
        group = mesh.create_group("faces/nodes/1")
        group.attrs.update(minId=1, maxId=total)
        group["nnodes"] = np.full(total, len(faces[0]))
        group["nodes"] = np.array(faces).ravel()
        shard(mesh, "faces/c0/1", np.repeat(np.arange(1, count+1), len(loops)))
    with h5py.File(dat, "w") as f:
        cells = f.create_group("results/1/phase-1/cells")
        x, y = np.array(centers).T[:2]
        for name, values in dict(SV_P=10*x, SV_U=x*0+3, SV_V=y*0+4, SV_K=x, SV_DENSITY=x*0+1.2,
                                 SV_T=300+y, SV_Y=np.column_stack((.1*x, 1-.1*x))).items():
            shard(cells, name+"/2", values[2:], 3)
            shard(cells, name+"/1", values[:2])
        shard(f, "results/1/phase-2/cells/SV_K/1", x+1)
        faces = f.create_group("results/1/phase-1/faces")
        for name, values in dict(SV_P=[10., 2.], SV_T=[300., 320.], SV_WALL_YPLUS=[1., 3.],
                                 SV_WALL_SHEAR=[[0., 2., 0.], [0., 4., 0.]],
                                 SV_FLUX=[-3., 1.], SV_HEAT_FLUX=[7., -8.]).items():
            shard(faces, name+"/1", values[:1])
            shard(faces, name+"/2", values[1:], 2)


CORE = dict(kind="region", role="core")
RIGHT = dict(kind="boundary", role="right")
LEFT = dict(kind="boundary", role="left")
GROUP = dict(kind="entity_group", role="walls")
SPEC = dict(topology=dict(regions=dict(core=dict(zone="volume")), interfaces=dict(pair=dict(zones=["right", "left"]))),
            resolved_entity_groups=dict(walls=dict(resolved_zones=["right", "left"])),
            reference_values=dict(area_m2=1., velocity_m_s=2., density_kg_m3=1., length_m=2.))


def node(field="pressure_pa", op="volume-average", target=CORE, **kwargs):
    if isinstance(field, str):
        field = dict(kind="cff-svar" if "SV_" in field else "standard", name=field)
    return dict(target=target, field=field, reduction=op, **kwargs)


class CffObservations(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.cas, self.dat = self.root/"final.cas.h5", self.root/"final.dat.h5"
        fixture(self.cas, self.dat)
        self.engine = PostOp(self.cas, self.dat, spec=SPEC, chunk_size=4)

    def test_fields_zones_and_shards(self):
        out = self.engine.execute(dict(
            p=node(), t=node("temperature_k", "max"), speed=node("velocity_magnitude_m_s", "min"),
            k=node("turbulent_kinetic_energy_m2_s2", "integral"), other=node("phase-2/SV_K", "min"),
            q=node("SV_P", "quantile", quantile=.5), frac=node("SV_Y[1]", "max"),
            species=node("SV_Y", "min"), solid=node("SV_P", "min", dict(kind="region", role="solid")),
            y=node("y_plus", "area-average", GROUP, per_zone=True),
            shear=node("wall_shear_pa", "area-average", GROUP),
            mass=node("mass_flow_kg_s", "flux", GROUP), raw=node("SV_FLUX", "flux", GROUP),
            heat=node("heat_rate_w", "flux", dict(kind="interface", role="pair"), per_zone=True),
            delta=node("pressure_pa", "area-average", RIGHT, reference_target=LEFT),
            multi=node("pressure_pa", "area-average", GROUP, per_zone=True, reference_target=LEFT),
            weighted=node("temperature_k", "mass-average", GROUP)))
        np.testing.assert_allclose(out.pop("species"), [.05, .85])
        self.assertEqual(out.pop("y"), dict(right=1, left=3))
        self.assertEqual(out.pop("heat"), dict(right=7, left=-8))
        self.assertEqual(out.pop("multi"), dict(right=8, left=0))
        for k, v in dict(p=10, t=301.5, speed=5, k=8, other=1.5, q=10, frac=.95, solid=25,
                         shear=3, mass=2, raw=-2, delta=8, weighted=305).items():
            self.assertAlmostEqual(out[k], v, msg=k)

    def test_resolved_contacts_and_zone_series(self):
        binding = dict(pair=dict(a="right", b="left"))
        spec = dict(SPEC, topology=dict(interfaces=dict(pair=dict(zones=["joint"]))))
        engine = PostOp(self.cas, self.dat, spec=spec, contacts=binding)
        op = node("pressure_pa", "area-average", dict(kind="interface", role="pair"),
                  per_zone=True, temporal="time-series")
        series = [(0., dict(right=8., left=4.)), (.5, dict(right=10., left=2.))]
        result = engine.execute(dict(p=op), series=dict(p=series))["p"]
        self.assertEqual(result["samples"][0]["value"], series[0][1])
        self.assertEqual(result["zones"]["right"]["stats"]["mean"], 9.)
        self.assertEqual(result["zones"]["left"]["stats"]["mean"], 3.)
        self.assertEqual(result["final"], dict(right=10., left=2.))

    def test_coefficients_and_depth(self):
        for dim, depth in [(3, 1.), (2, .4)]:
            fixture(self.cas, self.dat, dim)
            engine = PostOp(self.cas, self.dat, spec=dict(SPEC, source=dict(planar_depth_m=depth)))
            out = engine.execute(dict(
                force=node("drag_coefficient", "force-coefficient", RIGHT, direction=[1, 0, 0]),
                moment=node("moment_coefficient", "moment-coefficient", RIGHT,
                            direction=[0, 0, 1], moment_center_m=[0, 0, 0]),
                heat=node("heat_rate_w", "integral", RIGHT)))
            self.assertAlmostEqual(out["force"], 5*depth)
            self.assertAlmostEqual(out["moment"], (2-5)/4*depth)
            self.assertAlmostEqual(out["heat"], 7*depth)

        scaled = PostOp(self.cas, self.dat, spec=dict(SPEC, source=dict(planar_depth_m=.4, integral_scale=.8)))
        out = scaled.execute(dict(heat=node("heat_rate_w", "flux", RIGHT),
                                  area=node(dict(expression="1"), "integral", RIGHT)))
        self.assertAlmostEqual(out["heat"], 5.6)
        self.assertAlmostEqual(out["area"], .4)

    def test_partial_and_nonfinite_fields_are_rejected(self):
        with h5py.File(self.dat, "r+") as f:
            cells = f["results/1/phase-1/cells"]
            cells["SV_P/2"][0] = math.nan
            del cells["SV_T/2"]
            cells["SV_Y/2"].attrs["minId"] = 1
            cells["SV_Y/2"].attrs["maxId"] = 10
            cells["SV_LINK"] = h5py.SoftLink("/results/1/phase-1/cells/SV_K")
        with self.assertRaises(ValueError):
            self.engine.execute(dict(p=node("SV_K", "max")))
        with h5py.File(self.dat, "r+") as f:
            del f["results/1/phase-1/cells/SV_LINK"]
        for field in ("SV_P", "SV_T", "SV_Y", "SV_UNKNOWN"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.engine.execute(dict(p=node(field, "min")))

    def test_expression_dag(self):
        nodes = dict(total=node(dict(expression="SV_P + 0.5 * 1.2 * (SV_U**2 + SV_V**2) - base"),
                                depends_on=["base"]), base=node("SV_P", "min"),
                     speed=node(dict(expression="sqrt(u**2+v**2) + x + sin(pi)")))
        out = self.engine.execute(nodes)
        self.assertAlmostEqual(out["total"], 20)
        self.assertAlmostEqual(out["speed"], 6)
        for expr in ["__import__('os')", "x.__class__", "(lambda x: x)(1)", "x[0]", "[a for a in x]",
                     "unknown", "foo(x)", "sin(x,y)", "1+"*80+"1", "1/0", "sqrt(-1)"]:
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                self.engine.execute(dict(bad=node(dict(expression=expr))))
        for deps in (["base"], ["missing"]):
            with self.assertRaises(ValueError):
                self.engine.execute(dict(base=node(depends_on=deps)))

    def test_cuts_clip_and_probes(self):
        plane = dict(kind="plane", origin_m=[1, 1, 0], normal=[1, 1, 0])
        iso = dict(kind="iso-surface", field="SV_P", value=7.)
        clip = dict(kind="clip-volume", planes=[dict(plane, normal=[-1, 0, 0])])
        point = dict(kind="point", position_m=[.3, .2, .4])
        line = dict(kind="line", start_m=[-.5, .2, .2], end_m=[1.5, .2, .2], samples=3)
        out = self.engine.execute(dict(area=node(dict(expression="1"), "integral", plane),
                                       p=node("pressure_pa", "area-average", plane),
                                       iso=node("SV_P", "integral", iso), clip=node(target=clip),
                                       probe=node("SV_P", "sample", point), line=node("SV_P", "sample", line)))
        self.assertAlmostEqual(out["area"], 4*math.sqrt(2))
        self.assertAlmostEqual(out["p"], 10)
        self.assertAlmostEqual(out["iso"], 28)
        self.assertAlmostEqual(out["clip"], 5)
        self.assertAlmostEqual(out["probe"][0], 3)
        self.assertEqual(out["line"]["outside"], [0])
        self.assertIsNone(out["line"]["values"][0])
        np.testing.assert_allclose(out["line"]["values"][1:], [5., 15.], atol=1e-13, rtol=0)
        with self.assertRaises(ValueError):
            self.engine.execute(dict(p=node("SV_P", "sample", dict(point, position_m=[-1, 0, 0]))))

    def test_rk2(self):
        op = ObservationSpec.model_validate(node("SV_P", "sample", dict(kind="streamline", seeds_m=[[.1, .2, .5]])))
        engine = PostOp(self.cas, self.dat, spec=SPEC, step_size_m=.1)
        path = engine.execute(op)["value"][0]
        self.assertEqual(path["termination"], "domain_exit")
        np.testing.assert_allclose(path["points_m"][1], [.16, .28, .5])
        self.assertAlmostEqual(path["values"][1], 1.6)
        with h5py.File(self.dat, "r+") as f:
            c = f["results/1/phase-1/cells"]
            for k in ("1", "2"):
                c["SV_U/"+k][:] = 301-c["SV_T/"+k][:]
                c["SV_V/"+k][:] = c["SV_K/"+k][:]-1
        op.target.seeds_m = [[1.5, 1., .5], [1., 1., .5]]
        engine = PostOp(self.cas, self.dat, spec=SPEC, step_size_m=.01, max_steps=30)
        vortex, still = engine.execute(op)["value"]
        self.assertEqual(still["termination"], "stagnation")
        self.assertEqual(vortex["termination"], "max_steps")
        np.testing.assert_allclose(vortex["points_m"][-1], [1+.5*math.cos(.6), 1+.5*math.sin(.6), .5], atol=1e-5)

    def test_wire_and_verified_run(self):
        server = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[self.root])

        def call(**args):
            return server.call_tool("field_extract", args)

        old = call(values=[1, 2], sample_limit=1)
        self.assertEqual(old["sample"]["sample"], [1])
        self.assertEqual(old["stats"]["count"], 2)
        args = dict(cas_path=str(self.cas), dat_path=str(self.dat),
                    observations=dict(p=node(target=dict(kind="region", role="volume"))))
        explicit = call(**args)
        self.assertEqual(explicit["status"], "ok", explicit)
        self.assertAlmostEqual(explicit["observations"]["p"], 10)
        for bad in [dict(values="[1,2]"), dict(values=[1], cores=1), dict(args, values=[]),
                    dict(args, cross_check=True), {}, dict(run_dir=str(self.root), observations={})]:
            self.assertEqual(call(**bad)["error_code"], "invalid_arguments")
        for key in ("cas_path", "dat_path"):
            self.assertEqual(call(**dict(args, **{key: str(Path(__file__).resolve())}))["status"], "error")
        self.assertEqual(call(run_dir=str(Path(__file__).parent.resolve()))["status"], "error")
        harness = transactions.Transactions()
        self.addCleanup(harness.doCleanups)
        g = graph()
        g["physics"]["flow"]["time_mode"] = "transient"
        g["execution"] = dict(stages=[dict(steps=8, iterations=4, time_step_s=.125)])
        g["observations"] = dict(p=node(), speed=node("velocity_magnitude_m_s", "max"),
                                 tone=node(temporal="fft"))
        series = [dict(time_s=i/8, value=10+math.sin(math.tau*i/8)) for i in range(1, 9)]
        adapter = harness.prepare(g, fields=dict(observations=dict(p=10., speed=5.2, tone=10.),
                                                 series=dict(tone=series), balances=dict(mass=transactions.MASS)))
        harness.backend.cff_pair = self.cas.read_bytes(), self.dat.read_bytes()
        patch = dict(solve_spec=True)
        preview = adapter.transaction(patch)
        result = adapter.transaction(patch, preview_sha256=preview["preview_sha256"], idempotency_key="solve")
        self.assertEqual(result["status"], "committed", result)
        run = harness.store.run_dir
        server = OmpMcpServer(backend=harness.backend, allowed_roots=[run])
        out = call(run_dir=str(run), cross_check=True)
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue(out["simulated"])
        self.assertEqual(out["source"]["temporal_samples"], "reload_receipt")
        self.assertEqual(out["observations"]["tone"]["dominant_frequency_hz"], 1.)
        self.assertEqual(out["cross_check"]["items"]["tone"]["verdict"], MECHANICAL_MAX_VERDICT)
        self.assertEqual(out["cross_check"]["items"]["p"]["verdict"], MECHANICAL_MAX_VERDICT)
        self.assertEqual(out["cross_check"]["overall_verdict"], Verdict.FAIL)
        self.assertEqual(call(run_dir=str(run), observation_names=["p"], cross_check=True)
                         ["cross_check"]["overall_verdict"], MECHANICAL_MAX_VERDICT)
        (run/"solve/final/reload-receipt.json").write_text("{}")
        self.assertEqual(call(run_dir=str(run))["status"], "error")


    def test_million_rows_streaming(self):
        n, block = 1_000_000, 8192
        with h5py.File(self.cas, "w") as f, h5py.File(self.dat, "w") as data:
            mesh = f.create_group("meshes/1")
            mesh.attrs.update(dimension=3, cellCount=n, faceCount=n)
            zones(mesh, "cells", ["volume"], [n])
            zones(mesh, "faces", ["right", "left"], [n//2, n//2])
            phase = data.create_group("results/1/phase-1")
            p = phase.create_dataset("cells/SV_P/1", (n,), dtype=float, chunks=(block,))
            v = phase.create_dataset("cells/SV_VOLUME/1", (n,), dtype=float, chunks=(block,))
            phase["faces/SV_P"] = phase["cells/SV_P"]
            phase["faces/SV_FLUX"] = phase["cells/SV_P"]
            phase["faces/SV_AREA"] = phase["cells/SV_VOLUME"]
            for i in range(0, n, block):
                p[i:i+block] = np.arange(i, min(i+block, n))
                v[i:i+block] = 2.
        tracemalloc.start()
        try:
            result = PostOp(self.cas, self.dat, spec=SPEC, chunk_size=block, sample_limit=3).execute(dict(
                lo=node(op="min"), hi=node(op="max"), mean=node(), rows=node(op="sample"),
                area=node("SV_P", "area-average", GROUP, per_zone=True),
                integral=node("SV_P", "integral", GROUP), flux=node("SV_FLUX", "flux", GROUP)))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        print(f"PostOp peak={peak} bytes, n={n}, chunk={block}, mean={result['mean']}")
        self.assertLess(peak, 64*1024**2)
        self.assertEqual(result, dict(lo=0., hi=n-1, mean=(n-1)/2, rows=[0., 1., 2.],
                                      area=dict(right=249999.5, left=749999.5),
                                      integral=n*(n-1), flux=n*(n-1)/2))


class TimeAndReports(unittest.TestCase):
    def test_temporal(self):
        time = np.arange(256)/128
        values = 7+2*np.sin(math.tau*8*time)+.25*np.sin(math.tau*16*time)
        samples = list(zip(time.tolist(), values.tolist()))
        out = temporal_observation(dict(temporal="fft"), samples)
        self.assertAlmostEqual(out["dominant_frequency_hz"], 8)
        self.assertAlmostEqual(out["peak_amplitude"], 2)
        self.assertAlmostEqual(out["amplitude"][32], .25)
        self.assertAlmostEqual(temporal_observation(dict(temporal="fft"), samples, hann=True)["peak_amplitude"],
                               2, places=4)
        phase = temporal_observation(dict(temporal="phase-average", period_s=.125), samples)
        np.testing.assert_allclose(phase["phase_average"], values[:16])
        np.testing.assert_allclose(phase["phase_std"], np.zeros(16), atol=1e-12)
        self.assertEqual(phase["phase_counts"], [16]*16)
        sparse = temporal_observation(dict(temporal="phase-average", period_s=1.), [(0., 1.), (.5, 3.)], bins=4)
        self.assertEqual(sparse["phase_average"], [1., None, 3., None])
        series = temporal_observation(dict(temporal="time-series"), samples)
        self.assertAlmostEqual(series["stats"]["mean"], 7)
        self.assertEqual(series["samples"][-1]["time_s"], time[-1])
        for bad in [samples[:3], samples[1:]+samples[:1], samples[::2]+[(8., 1.)], samples+[(2., math.inf)]]:
            with self.assertRaises(ValueError):
                temporal_observation(dict(temporal="fft"), bad)

    def test_tolerances_and_unknown(self):
        out = cross_check_observations(dict(p=101.), dict(p=100.), tolerances={"p": .011})
        self.assertEqual(out["overall_verdict"], MECHANICAL_MAX_VERDICT)
        self.assertEqual(out["items"]["p"]["rel_error"], .01)
        self.assertEqual(out["items"]["p"]["abs_error"], 1.)
        out = cross_check_observations(dict(p=math.nan), dict(p=100., q=0.))
        self.assertEqual(out["overall_verdict"], Verdict.UNKNOWN)
        self.assertEqual(out["missing"], ["p", "q"])
        self.assertEqual(cross_check_observations(dict(p=100.), dict(p=0.))["overall_verdict"], Verdict.FAIL)



class ReportSettings(unittest.TestCase):
    def test_plane_field_names_and_moment_as_received_by_sdk(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock
        from pyfluent_mcp_compat.fluent242.adapter import _Native
        from tests.test_b5_backend import Reports, Setting

        class Planes(Reports):
            def create(self, name):
                method = Setting(None, [])
                method.allowed_values = lambda: ["xy-plane", "point-and-normal"]
                self[name] = NS(method=method, point=Setting(None, []), normal=Setting(None, []), z=Setting(None, []))

        class Moments(Reports):
            def create(self, name):
                self[name] = NS(mom_axis=Setting(None, []), mom_center=Setting(None, []),
                                zones=Setting(None, []), scaled=Setting(None, []))

        planes, surface, moment = Planes(), Reports(), Moments()
        received = []

        def compute(report_defs):
            name, = report_defs
            report = surface[name] if name in surface else moment[name]
            received.append({key: value.get_state() for key, value in vars(report).items()})
            return [{name: [1.]}]

        reports = NS(surface=surface, moment=moment, compute=compute)
        settings = NS(solution=NS(report_definitions=reports), results=NS(surfaces=NS(plane_surface=planes)))
        driver = _Native(NS(_require_session=lambda: NS(settings=settings)), "offline")
        driver.spec = dict(sources={}, source=dict(dimension=3), expanded_boundaries=dict(right=dict(zone="wall")))
        driver.planes = {}
        control = Mock()
        plane = dict(kind="plane", origin_m=[1., 0., 2.], normal=[1., 1., 0.])

        def observe(request):
            return driver.observe(ObservationSpec.model_validate(request).model_dump(exclude_none=True), control)

        for field, expected in [("pressure_pa", "pressure"), ("temperature_k", "temperature"), ("y_plus", "y-plus"),
                                ("wall_shear_pa", "wall-shear"), ("velocity_magnitude_m_s", "velocity-magnitude"),
                                ("turbulent_kinetic_energy_m2_s2", "turb-kinetic-energy")]:
            self.assertEqual(observe(node(field, "area-average", plane)), 1.)
            self.assertEqual(received[-1]["field"], expected)
        tilted, = planes.values()
        self.assertEqual(tilted.method.get_state(), "point-and-normal")
        self.assertEqual(tilted.point.get_state(), plane["origin_m"])
        np.testing.assert_allclose(tilted.normal.get_state(), [math.sqrt(.5), math.sqrt(.5), 0])
        observe(node("pressure_pa", "area-average", dict(plane, normal=[0, 0, 1])))
        horizontal = list(planes.values())[-1]
        self.assertEqual(horizontal.method.get_state(), "xy-plane")
        self.assertEqual(horizontal.z.get_state(), 2.)
        observe(node("moment_coefficient", "moment-coefficient", RIGHT, direction=[0, 0, 1],
                     moment_center_m=[.2, .1, 0.]))
        self.assertEqual(received[-1], dict(mom_center=[.2, .1, 0.], mom_axis=[0, 0, 1], zones=["wall"], scaled=True))
        self.assertFalse(surface or moment)
