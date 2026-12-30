"""Offline route replay with synthetic geometry and transaction fixtures only."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omp_platform.geometry.features import match_faces
from omp_platform.geometry.mesh_route_review import review_mesh_routes
from omp_platform.geometry.step_audit import audit_step_file
from omp_platform.meshing.binding import bind_step_features, cad_selectors, sizing_advice
from omp_platform.meshing.quality import native_mesh_check
from omp_platform.meshing.routing import FLUENT, GMSH
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, sha256_file
from omp_platform.store._publication import Publication
from omp_platform.tx import compile_transaction_plan, compute_preview_sha256
from tests.test_step_routing import geometry, source_case


def _features(step, recipe):
    faces = [group[0] for group in geometry()["roles"].values()]
    for i, face in enumerate(faces, 1):
        face.update(id=f"1:{i}", connected_solid=1, planar=i < 3,
                    outward_normal=[-1. if i == 1 else 1., 0., 0.] if i < 3 else None)
    geo = dict(source=dict(solids=1, shells=1, valid=True, cavities=[], faces=len(faces)), solid_count=1,
               valid=True, closed=True, faces=faces, volume_m3=.04, extent_m=[1., .2, .2],
               components=[dict(id=1, shells=1, volume_m3=.04)], min_planar_gap_m=1.,
               separations=[dict(kind="fluid_gap_candidate", distance_m=1.)])
    return dict(domain="body", frame="OCCT_global_SI", geometry=geo, audit=audit_step_file(step),
                **match_faces(faces, cad_selectors(recipe)))


def _mesh_transaction(run, features, *, depth=.0001, backend="pyfluent-24.2.0", prisms=40,
                      components=1, nodes=3, missing=None, metric=.5, report_oq=.5, range_oq=.5,
                      native_oq=.5, cff_min=.0001, build_mesh=True, version=None, corrupt=None,
                      publish=True, launched_cores=1):
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    spec = anchor["spec"]
    source = run.parent.parent / spec["source"]["rel_path"]
    method = spec["mesh_intent"]["recipe"]["method"]
    plan = compile_transaction_plan(spec, {"build_mesh": True}, registered_source=str(source))
    cad = bind_step_features(features, spec)
    plan = plan.bind_mesh(cad, sizing_advice(cad, spec["mesh_intent"]["recipe"], plan.ops[0].params["kinds"]))
    op = plan.ops[0].to_dict()
    params = op["params"]
    host = dict(product_version="24.2.0", profile_sha256="f"*64, build_id="fixture", pyfluent_version="test")
    context = dict(host=host)
    if version is not None:
        context.update(preview_version=version, inputs_sha256=anchor["input_manifest_sha256"],
                       required_actions=["mesh", "qualify"], session=dict(mode="meshing", dimension=3, cores=1))
    request = dict(context=context, backend=backend, compiled_ops=[op],
                   patch=plan.normalized_patch, boundary_areas={}, expected_readback=plan.expected_readback,
                   snapshot_sha256=anchor["snapshot_file_sha256"])
    if corrupt:
        request = deepcopy(request)
        corrupt(request)
    preview = dict(request, layer="mesh", run_id=run.name, spec_sha256=anchor["spec_sha256"])
    request["patch"] = {"build_mesh": build_mesh}
    grant_id = None
    if version is not None and publish:
        grant_id = store.get_active_grant()["grant_id"]
    tx, _ = store.begin_transaction(layer="mesh", idempotency_key="fixture", request=request,
                                    grant_id=grant_id, required_actions=["mesh", "qualify"],
                                    preview_sha256=compute_preview_sha256(preview))
    folder = run / "setup/mesh" / method / tx["tx_id"]
    folder.mkdir(parents=True)
    volume, report, ranges, check = [folder / name for name in
                                     ("volume.cas.h5", "native-quality.trn", "ranges.json", "native-check.trn")]
    volume.write_bytes(b"synthetic fixture")
    report.write_text(f"Minimum Orthogonal Quality = {report_oq}\nMaximum Aspect Ratio = 2")
    ranges.write_text(json.dumps({"orthogonal-quality": [range_oq, 1], "aspect-ratio": [1, 2],
                                  "cell-equiangle-skew": [0, .4]}))
    check.write_text("minimum volume (m3): 1e-4\nminimum face area (m2): 1e-3\n Checking mesh.......\nDone.\n")
    zones = {params["zones"][r]: dict(area_m2=f["area_m2"], centroid_m=f["centroid_m"],
                                      mean_normal=f["outward_normal"], adjacent_depth_median_m=depth)
             for r, (f,) in params["cad"]["roles"].items()}
    kinds = {params["zones"][r]: k for r, k in params["kinds"].items()}
    quality = dict(metrics=dict(min_cell_volume=.0001, min_orthogonal_quality=metric, max_skewness=.4,
                                max_aspect_ratio=2), native_report_sha256=sha256_file(report),
                   native_ranges_sha256=sha256_file(ranges), native_check_sha256=sha256_file(check),
                   cff_diagnostics=dict(min_cell_volume=cff_min), evidence_source="fluent_native_and_cff",
                   cell_count=100, volume_m3=.04, components=components, non_positive_cell_count=0, cell_types=[7], zones=zones)
    areas = {zone: v["area_m2"] for zone, v in zones.items()}
    receipt = dict(tx_id=tx["tx_id"], method=method, mesh_rel_path=volume.relative_to(run).as_posix(),
                   mesh_sha256=sha256_file(volume), host=host, signature=dict(profile_sha256=host["profile_sha256"]),
                   input_sha256=spec["source"]["sha256"], cell_count=100, quality=quality, boundary_areas=areas,
                   native_quality=dict(min_orthogonal_quality=native_oq, max_skewness=.4, max_aspect_ratio=2),
                   native_check=native_mesh_check(check), topology=dict(cell_zones=["passage"], boundary_zones=kinds))
    if method == GMSH:
        receipt.update(before_conversion=dict(quality, cell_types=[2, 6], cell_count=200),
                       generator=dict(prisms=prisms, tets=160, pyramids=0,
                                      refinements=[dict(b, nodes=nodes) for b in spec["mesh_intent"]["recipe"]["refinements"]],
                                      layer_offsets_m=[.0001, .00022, .000364, .0005368]))
    if missing == "cff_diagnostics":
        del quality[missing]
    elif missing and missing != "mesh_binding":
        del receipt[missing]
    selected = folder / "selected.json"
    if version is not None:
        receipt["signature"]["cores"] = launched_cores
    if grant_id is not None:
        dependencies = dict(snapshot_sha256=anchor["snapshot_file_sha256"], input_sha256=spec["source"]["sha256"])
        with Publication(store, "mesh", "cfd_transaction", tx_id=tx["tx_id"], grant_id=grant_id,
                         dependencies=dependencies) as group:
            with store.reserve_execution("mesh", 4, 60) as meter:
                (folder / "quality.json").write_text(json.dumps(quality, allow_nan=False))
            receipt["attempt_id"] = meter.receipt["attempt_id"]
            selected.write_text(json.dumps(receipt, allow_nan=False))
            for path, role in ((volume, "selected_mesh"), (selected, "mesh_binding"),
                               (folder / "quality.json", "mesh_quality"), (report, "native_mesh_quality"),
                               (ranges, "native_mesh_ranges"), (check, "native_mesh_check")):
                group.add(path.relative_to(run).as_posix(), role, path=path)
            store.finalize_transaction(tx_id=tx["tx_id"], status="committed", readback=receipt,
                                       boundary_areas=areas, publication=group)
        return folder
    selected.write_text(json.dumps(receipt, allow_nan=False, indent=2))
    if missing != "mesh_binding":
        store.register_artifact(path=selected, role="mesh_binding", producer="cfd_transaction")
    store.finalize_transaction(tx_id=tx["tx_id"], status="committed", readback=receipt, boundary_areas=areas)
    return folder


class TestMeshRouteReview(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.project = Path(init_project(self.root, "trial")["project_dir"])
        step = self.root / "domain.step"
        step.write_text("ISO-10303-21;\n#1=SI_UNIT(.MILLI.,.METRE.);\nEND-ISO-10303-21;\n")
        item = register_input_file(self.project, step, category="geometry")
        self.spec = source_case({k: item[k] for k in ("rel_path", "sha256")})
        (self.project / "project.json").write_text(json.dumps(self.spec))
        self.data = _features(step, self.spec["mesh_intent"]["recipe"])
        self.ball = [dict(center_m=[.5, 0., 0.], radius_m=.05, size_m=.005)]
        self.balls = self.reference("balls.json", self.ball)
        self.path = self.reference("features.json", self.data)

    def reference(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data))
        item = register_input_file(self.project, path, category="reference")
        return self.project / item["rel_path"]

    def freeze(self, name="base", **changes):
        derivation = dict(mesh=dict(self.spec["mesh_intent"]["recipe"], **changes)) if changes else None
        return Path(init_project_run(self.project, run_id=name, decision="fixture", mesh_derivation=derivation)["run_dir"])

    def test_no_environment_probe_or_mutation_and_no_assumed_success(self):
        run = self.freeze()
        before = sha256_file(run / ".evidence/state.db")
        with patch("omp_platform.meshing.routing.find_spec", side_effect=AssertionError), \
                patch("omp_platform.meshing.binding.inspect_fluid", side_effect=AssertionError):
            review = review_mesh_routes(run, self.path)
        self.assertEqual(review["status"], "unknown", review)
        self.assertIsNone(review["recommended"])
        self.assertEqual(review["features_sha256"], sha256_file(self.path))
        self.assertEqual(review["routes"][FLUENT]["history"]["reason"], "committed_mesh_missing")
        self.assertEqual(review["routes"][GMSH]["history"]["verdict"], "UNKNOWN")
        self.assertEqual(before, sha256_file(run / ".evidence/state.db"))
        self.assertEqual(RunStore(run).list_transactions(), [])
        self.assertFalse(RunStore(run).has_activated_grant())

    def test_verified_fallback_and_preference_without_assuming_prism_coverage(self):
        base, other = self.freeze(), self.freeze("alternative", method=GMSH)
        _mesh_transaction(other, self.data)
        self.assertIsNone(review_mesh_routes(base, self.path)["recommended"])
        fallback = review_mesh_routes(base, self.path, evidence_run=other)
        self.assertEqual(fallback["recommended"], GMSH, fallback)
        layers = fallback["routes"][GMSH]["history"]["wall_layers"]
        self.assertEqual(layers["pre_conversion_prisms"], 40)
        self.assertEqual(layers["full_prism_coverage"], "UNKNOWN")
        _mesh_transaction(base, self.data)
        keep = review_mesh_routes(base, self.path, evidence_run=other)
        self.assertEqual(keep["recommended"], FLUENT, keep)
        self.assertEqual(keep["status"], "advisory")
        self.assertFalse(keep["mesh_qualified"])
        self.assertEqual(keep["current_runtime_verdict"], "UNKNOWN")
        self.assertEqual(keep["physical_verdict"], "UNKNOWN")

    def test_refinements_require_exact_frozen_gmsh_history(self):
        base = self.freeze()
        _mesh_transaction(base, self.data)
        missing = review_mesh_routes(base, self.path, refinements=self.balls)
        self.assertEqual(missing["status"], "unknown")
        self.assertIn("local_ball_requires_gmsh", missing["routes"][FLUENT]["exclusions"])
        other = self.freeze("local", method=GMSH, refinements=self.ball)
        _mesh_transaction(other, self.data)
        mismatch = review_mesh_routes(base, self.path, evidence_run=other)
        self.assertEqual(mismatch["reason"], "evidence_recipe_mismatch")
        review = review_mesh_routes(base, self.path, evidence_run=other, refinements=self.balls)
        self.assertEqual(review["recommended"], GMSH, review)
        self.assertEqual(review["recipe"]["refinements"], self.ball)
        uncovered = self.freeze("empty", method=GMSH, refinements=self.ball)
        _mesh_transaction(uncovered, self.data, nodes=False)
        rejected = review_mesh_routes(base, self.path, evidence_run=uncovered, refinements=self.balls)
        self.assertEqual(rejected["routes"][GMSH]["history"]["reason"], "gmsh_sizing_unverified")
        self.assertIsNone(rejected["recommended"])

    def test_bad_face_role_domain_clearance_and_unit_stop_review(self):
        cases = {}
        for name in ("ambiguous", "swapped", "void", "unit", "source", "gap", "nonfinite", "draft"):
            cases[name] = deepcopy(self.data)
        cases["ambiguous"]["geometry"]["faces"][2].update(planar=True, outward_normal=[-1., 0., 0.])
        cases["swapped"]["bindings"]["inflow:0"] = "1:2"
        cases["void"]["geometry"]["components"][0]["shells"] = 2
        cases["unit"]["audit"]["length_unit"] = "m"
        cases["source"]["audit"]["sha256"] = "a"*64
        cases["gap"]["geometry"].update(min_planar_gap_m=.0005,
                                         separations=[dict(kind="fluid_gap_candidate", distance_m=.0005)])
        cases["nonfinite"]["geometry"]["faces"][0]["area_m2"] = float("nan")
        cases["draft"]["domain"] = "passage"
        refs = {name: self.reference(name + ".json", data) for name, data in cases.items()}
        run = self.freeze()
        for name, path in refs.items():
            with self.subTest(name=name):
                result = review_mesh_routes(run, path)
                status = "confirmation_required" if name in ("ambiguous", "swapped") else "blocked"
                self.assertEqual(result["status"], status, result)
                self.assertIsNone(result["recommended"])

    def test_unregistered_evidence_foreign_run_and_duplicate_keys(self):
        duplicate = self.root / "duplicate.json"
        duplicate.write_text('{"status":"matched","status":"matched"}')
        item = register_input_file(self.project, duplicate, category="reference")
        run = self.freeze()
        for path, args in [(self.root / self.path.name, {}), (self.project / item["rel_path"], {}),
                           (self.path, dict(evidence_run=self.root)), (self.path, dict(refinements=duplicate))]:
            with self.subTest(path=path, args=args):
                result = review_mesh_routes(run, path, **args)
                self.assertEqual(result["status"], "blocked", result)
                self.assertIsNone(result["recommended"])
                self.assertNotIn(str(self.root), str(result))

    def test_invalid_readback_and_simulated_transaction_do_not_qualify(self):
        for name, method, kwargs in [("depth", FLUENT, dict(depth=.01)), ("prisms", GMSH, dict(prisms=0)),
                                     ("boolean-count", GMSH, dict(prisms=True)), ("metric", FLUENT, dict(metric=True)),
                                     ("components", FLUENT, dict(components=True)),
                                     ("simulated", FLUENT, dict(backend="fake-fluent-m0"))]:
            with self.subTest(name=name):
                run = self.freeze(name, method=method)
                _mesh_transaction(run, self.data, **kwargs)
                result = review_mesh_routes(run, self.path)
                self.assertEqual(result["status"], "blocked", result)
                self.assertIsNone(result["recommended"])

    def test_preview_protocol_replays_recorded_version_without_rewriting_history(self):
        for name, version in (("legacy", None), ("current", 2)):
            with self.subTest(name=name):
                run = self.freeze(name)
                _mesh_transaction(run, self.data, version=version)
                store = RunStore(run)
                before = store.list_transactions()
                result = review_mesh_routes(run, self.path)
                self.assertEqual(result["recommended"], FLUENT, result)
                self.assertEqual(store.list_transactions(), before)

    def test_current_protocol_requires_published_selection_and_actual_launch_match(self):
        for name, changes in (("loose", dict(publish=False)), ("cores", dict(launched_cores=4))):
            with self.subTest(name=name):
                run = self.freeze(name)
                _mesh_transaction(run, self.data, version=2, **changes)
                review = review_mesh_routes(run, self.path)
                self.assertEqual(review["status"], "blocked", review)
                self.assertIsNone(review["recommended"])

    def test_rehashed_context_and_cad_must_match_independent_evidence(self):
        cases = (
            ("future", 3, None),
            ("old-host", None, lambda r: r["context"]["host"].update(build_id="different")),
            ("old-cad", None, lambda r: r["compiled_ops"][0]["params"]["cad"].update(volume_m3=2.)),
            ("old-order", None, lambda r: r["compiled_ops"][0].update(order=False)),
            ("missing-action", 2, lambda r: r["context"].update(required_actions=["mesh"])),
            ("inputs", 2, lambda r: r["context"].update(inputs_sha256="b"*64)),
            ("session", 2, lambda r: r["context"]["session"].update(cores=4)),
            ("downgrade", 2, lambda r: r["context"].pop("preview_version")),
        )
        for name, version, corrupt in cases:
            with self.subTest(name=name):
                run = self.freeze(name)
                _mesh_transaction(run, self.data, version=version, corrupt=corrupt)
                result = review_mesh_routes(run, self.path)
                self.assertIsNone(result["recommended"])
                self.assertEqual(result["routes"][FLUENT]["history"]["reason"], "unbound_mesh_transaction")

    def test_incomplete_generator_receipt_remains_unknown(self):
        run = self.freeze(method=GMSH)
        _mesh_transaction(run, self.data, missing="before_conversion")
        result = review_mesh_routes(run, self.path)
        self.assertEqual(result["status"], "unknown", result)
        self.assertEqual(result["routes"][GMSH]["history"]["reason"], "incomplete_mesh_history")
        self.assertIsNone(result["recommended"])

    def test_quality_replayed_even_when_hashes_and_recorded_gate_agree(self):
        cases = [("metric", dict(metric=.6)), ("native", dict(native_oq=.6)), ("cff", dict(cff_min=.0003)),
                 ("report", dict(report_oq=.6)), ("range", dict(range_oq=.6)),
                 ("both", dict(native_oq=.6, metric=.6)), ("boolean", dict(range_oq=True))]
        for name, options in cases:
            with self.subTest(name=name):
                run = self.freeze(name)
                _mesh_transaction(run, self.data, **options)
                review = review_mesh_routes(run, self.path)
                self.assertEqual(review["status"], "blocked", review)
                self.assertIsNone(review["recommended"])
        rounded = self.freeze("rounded")
        _mesh_transaction(rounded, self.data, report_oq=.500001)
        self.assertEqual(review_mesh_routes(rounded, self.path)["recommended"], FLUENT)

    def test_missing_native_cff_or_artifact_cannot_qualify(self):
        for missing in ("native_quality", "cff_diagnostics", "mesh_binding"):
            with self.subTest(missing=missing):
                run = self.freeze(missing)
                _mesh_transaction(run, self.data, missing=missing)
                result = review_mesh_routes(run, self.path)
                self.assertEqual(result["status"], "unknown", result)
                self.assertIsNone(result["recommended"])

    def test_registered_selection_must_match_receipt_and_live_bytes(self):
        run = self.freeze()
        selected = _mesh_transaction(run, self.data) / "selected.json"
        self.assertEqual(review_mesh_routes(run, self.path)["routes"][FLUENT]["history"]["mesh_binding_sha256"],
                         sha256_file(selected))
        saved = json.loads(selected.read_bytes())
        saved["quality"]["components"] = True
        selected.write_text(json.dumps(saved))
        self.assertEqual(review_mesh_routes(run, self.path)["status"], "blocked")
        RunStore(run).register_artifact(path=selected, role="mesh_binding", producer="cfd_transaction")
        mismatch = review_mesh_routes(run, self.path)
        self.assertEqual(mismatch["routes"][FLUENT]["history"]["reason"], "mesh_binding_readback_mismatch")
        self.assertIsNone(mismatch["recommended"])
        selected.unlink()
        self.assertEqual(review_mesh_routes(run, self.path)["status"], "unknown")

    def test_numeric_build_flag_rejected_and_unknown_cannot_mask_same_method_error(self):
        invalid, empty, valid = self.freeze(), self.freeze("empty"), self.freeze("valid")
        _mesh_transaction(invalid, self.data, build_mesh=1)
        _mesh_transaction(valid, self.data)
        for first, second in ((invalid, empty), (empty, invalid)):
            result = review_mesh_routes(first, self.path, evidence_run=second)
            self.assertEqual(result["status"], "blocked", result)
            self.assertEqual(result["routes"][FLUENT]["history"]["reason"], "unbound_mesh_transaction")
        for first, second in ((invalid, valid), (valid, invalid)):
            result = review_mesh_routes(first, self.path, evidence_run=second)
            self.assertEqual(result["recommended"], FLUENT, result)
            self.assertEqual(result["routes"][FLUENT]["history"]["run_id"], valid.name)

    def test_adapter_limits_preserve_two_independent_diagnostics(self):
        self.data["geometry"]["faces"][0]["loops"] = 2
        path = self.reference("annular.json", self.data)
        run = self.freeze()
        result = review_mesh_routes(run, path, refinements=self.balls)
        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(result["routes"][GMSH]["exclusions"], ["requires_simple_planar_cap:inflow"])
        self.assertEqual(result["routes"][FLUENT]["exclusions"], ["local_ball_requires_gmsh"])

    def test_tampered_native_and_pending_transaction_block(self):
        run = self.freeze()
        folder = _mesh_transaction(run, self.data)
        (folder / "native-check.trn").write_text("incomplete")
        result = review_mesh_routes(run, self.path)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("native_quality_changed", result["routes"][FLUENT]["history"]["reason"])
        RunStore(run).begin_transaction(layer="mesh", idempotency_key="pending", preview_sha256="test", request={})
        self.assertEqual(review_mesh_routes(run, self.path)["reason"], "require_resolved_single_fluid_step_run")


class MeshReviewCli(TestCase):
    def setUp(self):
        from omp_fluent_mcp.cli_parser import build_parser
        self.parser = build_parser()
        self.review = self.enterContext(patch("omp_platform.geometry.mesh_route_review.review_mesh_routes"))
        self.enterContext(patch("omp_fluent_mcp.cli_handlers.load_config", side_effect=AssertionError))
        self.enterContext(patch("omp_platform.meshing.routing.route_step", side_effect=AssertionError))

    def execute(self, *argv):
        from omp_fluent_mcp.cli_handlers import dispatch_extended_command
        args = self.parser.parse_args(["mesh-route", "target", *argv])
        out = []
        code = dispatch_extended_command(args, out.append)
        result, = out
        self.assertIs(result["mesh_qualified"], False)
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        return code, result

    def test_offline_only_and_no_guessing_inputs(self):
        for options, expected in [
            (["--evidence-run", "aux"], "review_features_required"),
            (["--review-features", "features", "--new-run", "new"], "offline_review_incompatible_options"),
            (["--config-path", "config", "--review-features", "features"], "offline_review_incompatible_options"),
        ]:
            with self.subTest(options=options):
                code, result = self.execute(*options)
                self.assertEqual((code, result["status"], result["reason"]), (2, "blocked", expected))
        self.review.assert_not_called()

    def test_only_advisory_returns_zero(self):
        for status in ("advisory", "blocked", "confirmation_required", "unknown"):
            with self.subTest(status=status):
                self.review.return_value = dict(status=status)
                code, result = self.execute("--review-features", "features", "--evidence-run", "aux", "--refinements", "local")
                self.assertEqual(code, 0 if status == "advisory" else 2)
                self.assertEqual(result["status"], status)
                self.review.assert_called_with(Path("target"), Path("features"), evidence_run=Path("aux"), refinements=Path("local"))
