"""Independent geometry replay, native inventories and fail-closed sweep diagnostics."""
from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from omp_platform.meshing.bend_audit import audit_bend
from omp_platform.meshing.h5_audit import evaluate_mesh_quality
from omp_platform.meshing.rectangular_bend import sweep_bend
from omp_platform.post.bend_grid import _inventory, bend_grid_study
from omp_platform.store import RunStore, sha256_file
from pyfluent_mcp_compat.universal import _mesh_inventory, _release_scratch
from scripts.prepare_internal_flow import prepare
from tests.test_bend_probes import _frame


def _sweep(n=4):
    return dict(frame=_frame(), radial_cells=n*2, span_cells=n, upstream_cells=n, arc_cells=2*n,
                downstream_cells=2*n, first_height_m=.02/n, max_cells=12000)


def _native(mesh, grid, audit):
    def zone(kind, size):
        return dict(count=size, partitions=[size], kind=kind)
    kinds = dict(interior="interior", feed="velocity-inlet", discharge="pressure-outlet", walls="wall")
    inv = dict(bounds_m=audit["bounds_m"], total_volume_m3=audit["volume_m3"],
               cells=dict(passage=zone("fluid", grid["cell_count"])),
               faces={k:zone(v,grid["faces"][k]) for k,v in kinds.items()})
    v = audit["minimum_volume_m3"]
    metrics = dict(min_orthogonal_quality=.97, max_skewness=.05, max_aspect_ratio=5., min_cell_volume=v)
    profile = "internal-steady-rans"
    gate = evaluate_mesh_quality(metrics, profile=profile)
    return dict(profile=profile, metrics=metrics, gate=gate, overall_verdict=gate["overall_verdict"],
                dimension=3, status="ok", requested_cores=1, mesh_sha256=sha256_file(mesh),
                native_check=dict(inventory=inv, minimum_volume=v, minimum_face_area=1.e-5))


class SweepAudit(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mesh = self.root/"passage.msh"

    def test_published_mesh_only_receipt_against_locked_dimensions(self):
        root = Path(__file__).resolve().parents[1]
        result = json.loads((root/"docs/rebuild/phase8-bend-receipt.json").read_bytes())
        self.assertEqual(result["scope"], "mesh_preflight_only")
        self.assertEqual(result["grid_independence"], "UNKNOWN")
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        self.assertIsNone(result["flow_gci"])
        self.assertEqual(len(result["ratios"]),2)
        self.assertTrue(all(1.49 <= r <= 1.51 for r in result["ratios"]))
        for key, row in zip(("coarse","medium","fine"),result["levels"],strict=True):
            p = json.loads((root/f"benchmarks/regression/oblique-hex/{key}.json").read_bytes())["passage"]
            frame = p["frame"]
            n = p["arc_cells"]
            area = frame["depth_m"]*frame["width_m"]
            volume = area*(frame["upstream_m"]+frame["downstream_m"]
                           + frame["center_radius_m"]*n*math.sin(math.radians(frame["turn_deg"])/n))
            self.assertAlmostEqual(row["volume_m3"]/volume,1.,10)
            self.assertGreater(row["min_corner_jacobian_m3"],0)
            self.assertGreaterEqual(row["quality"]["min_orthogonal_quality"],.95)
            self.assertLessEqual(row["quality"]["max_skewness"],.10)
            parts = row["inventory"]["cells"]["passage"]["partitions"]
            self.assertEqual(len(parts),4)
            self.assertEqual(sum(parts),p["radial_cells"]*p["span_cells"]*(
                p["upstream_cells"]+n+p["downstream_cells"]))
            self.assertAlmostEqual(row["h_m"],(volume/sum(parts))**(1/3))

    def test_whole_lattice_and_mirrored_span(self):
        for sign in (1., -1.):
            cfg = dict(_sweep(), frame=_frame(positive_span=[0.,0.,sign]),first_height_m=.0042)
            path = self.root/f"{sign}.msh"
            grid = sweep_bend(path,**cfg)
            row = audit_bend(path,grid)
            self.assertGreater(row["min_corner_jacobian_m3"],0)
            self.assertAlmostEqual(row["volume_m3"],.0008*(.5+.8*math.sin(math.pi/16)),14)
            self.assertGreater(grid["growth"],1.)
            self.assertEqual(grid["faces"]["feed"],32)
            self.assertAlmostEqual(grid["ports"]["discharge"]["outward_normal"][1],-1.)

    def test_preallocation_limits_and_invalid_growth(self):
        for bad in [dict(first_height_m=.0038),dict(first_height_m=.006),dict(radial_cells=7),dict(upstream_cells=0),
                    dict(arc_cells=1),dict(downstream_cells=10**12),dict(radial_cells=True),
                    dict(max_cells=600),dict(first_height_m=1.e-12)]:
            with self.assertRaises(ValueError):
                sweep_bend(self.mesh,**(_sweep() | bad))
            self.assertFalse(self.mesh.exists())

    def test_wrong_ports_grading_or_faces_never_pass(self):
        grid = sweep_bend(self.mesh,**_sweep())
        for bad in [dict(ports={}),dict(volume_m3=1.),dict(continuous_volume_m3=.1),
                    dict(growth=1.2),dict(hexahedra=12),dict(first_height_m=.9)]:
            with self.assertRaises(ValueError):
                audit_bend(self.mesh,grid | bad)
        lines = self.mesh.read_text().splitlines()
        pos = next(i+1 for i,line in enumerate(lines) if line.startswith("(13 (11 "))
        fields = lines[pos].split()
        for damaged in [lines[pos+1], " ".join([fields[0],*fields[1:5][::-1],*fields[-2:]]),
                        " ".join([*fields[:-2],*fields[-2:][::-1]])]:
            clone = lines.copy()
            clone[pos] = damaged
            self.mesh.write_text("\n".join(clone)+"\n")
            with self.assertRaises(ValueError):
                audit_bend(self.mesh,grid)
        self.mesh.write_text("\n".join(lines[:-1])+"\n")
        with self.assertRaises(ValueError):
            audit_bend(self.mesh,grid)

    def test_native_inventory_rejects_bad_units_and_zone_partitions(self):
        grid = sweep_bend(self.mesh,**_sweep())
        audit = audit_bend(self.mesh,grid)
        native = _native(self.mesh,grid,audit)
        for bad in [dict(partitions=[True]),dict(count=0),dict(partitions=[0,640]),dict(kind="wall")]:
            row = deepcopy(native)
            row["native_check"]["inventory"]["cells"]["passage"].update(bad)
            with self.assertRaises(ValueError):
                _inventory(row,audit,grid)
        for bad in [dict(bounds_m=[0]),dict(total_volume_m3=.1),dict(faces={})]:
            row = deepcopy(native)
            row["native_check"]["inventory"].update(bad)
            with self.assertRaises(ValueError):
                _inventory(row,audit,grid)
        native["native_check"].pop("inventory")
        with self.assertRaises(ValueError):
            _inventory(native,audit,grid)

    def test_frozen_triplet_without_solution_remains_unknown(self):
        runs, native = [], []
        for n in (4,6,8):
            params = _sweep(n)
            project = self.root/f"level-{n}"
            options = dict(first_height_m=params.pop("first_height_m"), max_cells=params.pop("max_cells"),
                           target_p95=1., max_refinements=1, iterations=100, residual_limit=.0001,
                           density_kg_m3=997., viscosity_pa_s=.001, intensity=.05, viscosity_ratio=10.,
                           resources=dict(max_cores=1,max_ram_gb=4.))
            params["frame"] = params["frame"].model_dump()
            config = self.root/f"config-{n}.json"
            config.write_text(json.dumps(dict(passage=dict(params, kind="bend",speed_m_s=1.,gauge_pressure_pa=0.),
                                              **options)))
            runs.append(Path(prepare(config,project)["run_dir"]))
            self.assertIsNone(RunStore(runs[-1]).get_active_grant())
            mesh = project/"inputs/geometry/passage.msh"
            grid = json.loads((project/"inputs/reference/discretization.json").read_bytes())["grid"]
            native.append(self.root/f"quality-{n}.json")
            native[-1].write_text(json.dumps(_native(mesh, grid, audit_bend(mesh,grid))))
        result = bend_grid_study(runs,native)
        from omp_platform.post.bend_flow import bend_flow_study
        with self.assertRaisesRegex(ValueError, "completed_internal_flow_worker_required"):
            bend_flow_study(runs, native, runs)
        with self.assertRaisesRegex(ValueError, "requires_original"):
            bend_flow_study(runs, native, runs[::-1])
        self.assertIsNone(result["flow_gci"])
        self.assertEqual(result["grid_independence"],"UNKNOWN")
        self.assertEqual(result["physical_verdict"],"UNKNOWN")
        self.assertLess(result["levels"][-1]["volume_relative_error"],result["levels"][0]["volume_relative_error"])
        from scripts.plot_bend_grid import render
        from omp_platform.viz.audit import audit_figure_manifest
        folder = self.root/"graphics"
        figures = render(runs,native,folder)
        self.assertEqual(len(figures["figures"]),2)
        self.assertEqual(audit_figure_manifest(folder/"figure_manifest.json")["verdict"],"EVIDENCE-COMPLETE")
        for figure in figures["figures"]:
            self.assertEqual(figure["print_qc"]["dpi"],600)
            self.assertEqual(figure["print_qc"]["width_mm"],85)
        for target in [folder,self.root/"inputs"/"plots"]:
            with self.assertRaisesRegex(ValueError,"outside_inputs"):
                render(runs,native,target)
        with self.assertRaises(ValueError):
            render(runs,native[::-1],self.root/"wrong")
        self.assertFalse((self.root/"wrong").exists())
        for order, receipts in [(runs[::-1],native[::-1]),(runs,native[::-1]),(runs[:2],native)]:
            with self.assertRaises(ValueError):
                bend_grid_study(order,receipts)

    def test_native_measurement_requires_explicit_si(self):
        transcript = self.root/"check.trn"
        bounds = "".join(f"{a}-coordinate: min (m) = 0, max (m) = 1\n" for a in "xyz")
        class Info(dict):
            zone_names = ("cell","face")
        info = Info({k:SimpleNamespace(is_cell_thread=k=="cell",zone_type=k,
                    partitions_info=[SimpleNamespace(count=3)]) for k in Info.zone_names})
        session = SimpleNamespace(fields=SimpleNamespace(solution_variable_info=SimpleNamespace(
            get_zones_info=lambda:info)))
        transcript.write_text(bounds+"total volume (m^3): 1\n")
        self.assertEqual(_mesh_inventory(session,transcript)["cells"]["cell"]["count"],3)
        for text in ["total volume (mm3): 1","total volume (m3): NaN","total volume (m3): 1\ntotal volume (m3): 1",""]:
            transcript.write_text(bounds+text+"\n")
            with self.assertRaises(ValueError):
                _mesh_inventory(session,transcript)

    def test_transcript_lock_retry_only_inside_owned_scratch(self):
        with self.assertRaises(ValueError):
            _release_scratch(self.root)
        scratch = Path(tempfile.gettempdir())/"omp_mesh_check_mock"
        with patch("pyfluent_mcp_compat.universal.shutil.rmtree", side_effect=[PermissionError(),None]) as clean, \
                patch.object(Path,"exists",return_value=True), patch("pyfluent_mcp_compat.universal.time.sleep"):
            _release_scratch(scratch)
        self.assertEqual(clean.call_count,2)
