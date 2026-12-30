"""C1-01..32: public role graphs, independent sessions and durable evidence (offline)."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

from omp_platform.ir import CaseGraphSpec
from omp_platform.spec_identity import canonical_digest
from omp_platform.store import RunStore
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.fluent242.micro_qualify import (
    FakeMicroExecutor, QualificationCache, QualificationError, QualificationRequest,
    RunStoreQualificationSink, Status, build_cache_key, detect_cross_sp_qualification_drift, qualify,
)
from pyfluent_mcp_compat.fluent242.micro_templates import (
    TEMPLATES, TemplateKind, TopologyError, extract_topology_signature, generate_mesh, select_template,
)
from tests.test_v5_ir_v4 import OP, conjugate, graph


def planar(axis=False):
    g = graph()
    if axis:
        g["source"].update(dimension=2, two_dim_space="axisymmetric")
        g["boundaries"]["center"] = dict(kind="axis", zone="centerline")
    else:
        g["source"].update(dimension=2, two_dim_space="planar", planar_depth_m=1., reference_depth_m=1.)
    return g


def periodic(rotation=False):
    g = graph()
    transform = (dict(kind="rotational", axis=[0., 0., 1.], angle_deg=45.) if rotation else
                 dict(kind="translational", translation_m=[1., 0., 0.]))
    g["topology"]["periodic_pairs"] = dict(pair=dict(zone="cut", shadow_zone="other", **transform))
    return g


def double(sliding=False):
    g = graph()
    top = g["topology"]
    top["regions"]["outer"] = dict(kind="fluid", material="gas", zone="second")
    if sliding:
        top["regions"]["core"]["motion"] = dict(kind="sliding", axis=[0., 0., 1.], angular_speed_rad_s=1.)
    top["interfaces"] = dict(joint=dict(kind="sliding-mesh" if sliding else "fluid-continuity",
                                        regions=["core", "outer"], conformal=False, zones=["a", "b"]))
    return g


HOST = "a" * 64


def request(spec=None, **changes):
    return replace(QualificationRequest(graph() if spec is None else spec, HOST, "build-A", 0,
                                        "c" * 64, "d" * 64, {"energy": False}), **changes)


def extended(*ops):
    return request(dict(graph(), native_settings_ops=list(ops)), mutation_tier="tier2_extended")


def udf(source, name="source.c"):
    ref = dict(rel_path=name, sha256=hashlib.sha256(source).hexdigest(), hooks={"heat": "DEFINE_SOURCE"})
    return request(dict(graph(), udf_extensions=[ref]), udf_sources=(source,), mutation_tier="tier3_udf")


def key(req):
    return build_cache_key(req, select_template(extract_topology_signature(req.spec)))


class Topologies(unittest.TestCase):
    def test_01_to_07_exact_inventory_and_valid_grids(self):
        examples = {
            "planar_2d": (planar(), 64), "axisymmetric_2d": (planar(True), 64),
            "single_fluid_3d": (graph(), 64), "conformal_cht_3d": (conjugate(), 128),
            "nonconformal_nci_3d": (double(), 144), "periodic_block_3d": (periodic(), 64),
            "sliding_cylinders_3d": (double(True), 144),
        }
        self.assertEqual(set(examples), set(TemplateKind))
        self.assertEqual(len(TEMPLATES), 7)
        for name, (g, count) in examples.items():
            with self.subTest(name=name):
                sig = extract_topology_signature(CaseGraphSpec.model_validate(g))
                self.assertEqual(select_template(sig).kind, name)
                mesh = generate_mesh(sig)
                mesh.validate()
                self.assertEqual(mesh, generate_mesh(extract_topology_signature(g)))
                self.assertEqual(mesh.cell_count, count)
                self.assertTrue(64 <= count <= 200)
                self.assertEqual(bool(mesh.axis_face), name == "axisymmetric_2d")
                if name == "sliding_cylinders_3d":
                    inner, outer = mesh.blocks
                    self.assertTrue(inner.cylindrical and outer.cylindrical)
                    self.assertEqual(inner.bounds[0][1], outer.bounds[0][0])
                    self.assertEqual((inner.motion, outer.motion), ("sliding", "none"))
                    self.assertIn(("0:r+", "1:r-", "sliding-mesh"), mesh.connections)
                if name == "nonconformal_nci_3d":
                    self.assertNotEqual(mesh.blocks[0].shape[1:], mesh.blocks[1].shape[1:])
                with self.assertRaises(TopologyError):
                    replace(mesh, blocks=()).validate()
        rot = generate_mesh(extract_topology_signature(periodic(True)))
        self.assertEqual(rot.connections, (("0:t-", "0:t+", "rotational"),))
        self.assertNotEqual(key(request(periodic(True))), key(request(periodic())))
        thermal = conjugate(nci=True)
        del thermal["topology"]["periodic_pairs"]
        self.assertEqual(select_template(extract_topology_signature(thermal)).kind, "nonconformal_nci_3d")
        self.assertNotEqual(key(request(thermal)), key(request(double())))

    def test_08_no_fallback_for_composites_or_motion_substitutes(self):
        for g in (double(), double(True), periodic()):
            with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_UNSUPPORTED"):
                select_template(extract_topology_signature(g), [t for t in TEMPLATES if t.kind == "single_fluid_3d"])
        for mode in ("mrf", "dynamic", None):
            g = double(True)
            if mode:
                g["topology"]["regions"]["core"]["motion"]["kind"] = mode
            else:
                del g["topology"]["regions"]["core"]["motion"]
            with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_UNSUPPORTED"):
                select_template(extract_topology_signature(g))
        sliding_nci = double(True)
        sliding_nci["topology"]["interfaces"]["joint"]["kind"] = "fluid-continuity"
        for g in (sliding_nci, conjugate(nci=True)):
            with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_UNSUPPORTED"):
                select_template(extract_topology_signature(g))

    def test_09_endpoint_identity_and_renaming(self):
        g = double(True)
        g["boundaries"]["supply"]["region"] = "core"
        before = key(request(g))
        top = g["topology"]
        top["regions"]["impeller"] = dict(top["regions"].pop("core"), zone="blade")
        edge = top["interfaces"]["joint"]
        edge.update(regions=["outer", "impeller"], zones=["i", "j"])
        g["boundaries"]["feed"] = dict(g["boundaries"].pop("supply"), zone="inlet", region="impeller")
        self.assertEqual(before, key(request(g)))
        g["boundaries"]["feed"]["region"] = "outer"
        self.assertNotEqual(before, key(request(g)))
        for ends in (["outer", "outer"], ["outer", "missing"]):
            edge["regions"] = ends
            with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_MISMATCH"):
                extract_topology_signature(g)

    def test_10_incomplete_ambiguous_and_axis_exclusion(self):
        axis, nci, pair, translation, prepaired = planar(True), double(), periodic(True), periodic(), graph()
        del axis["boundaries"]["center"]
        nci["topology"]["interfaces"]["joint"]["zones"].pop()
        del pair["topology"]["periodic_pairs"]["pair"]["angle_deg"]
        del translation["topology"]["periodic_pairs"]["pair"]["shadow_zone"]
        prepaired["topology"]["mesh_interfaces_mode"] = "prepaired-nci"
        for g in ({}, axis, nci, pair, translation, prepaired):
            with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_INCOMPLETE"):
                extract_topology_signature(g)
        g = planar()
        g["boundaries"]["axis"] = dict(zone="a", kind="axis")
        with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_MISMATCH"):
            extract_topology_signature(g)
        with self.assertRaisesRegex(TopologyError, "MQ_TOPOLOGY_AMBIGUOUS"):
            select_template(extract_topology_signature(graph()), TEMPLATES * 2)


class Probes(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.driver = FakeMicroExecutor(HOST, "build-A", 0)

    def probe(self, req=None, driver=None, **options):
        return qualify(req or request(), driver or self.driver, cache_root=self.root, **options)

    def test_10_skipped_write_cannot_be_proved_by_matching_readback(self):
        self.driver.skip_path = OP["path"]
        self.driver.readback = lambda sid: dict(tier1={"energy": False}, tier2=[OP], udf=[])
        self.assertEqual(self.probe(extended(OP)).error_code, "MQ_NOT_EXERCISED")
        self.assertEqual(self.driver.cleaned, self.driver.started)

    def test_11_12_cold_then_hot_has_no_session(self):
        cold = self.probe()
        self.assertEqual(cold.status, "API-QUALIFIED")
        self.assertFalse(cold.cache_hit)
        self.assertEqual(len(self.driver.started), 1)
        self.driver.delays["start"] = 2.
        hot = self.probe(timeout_s=.5)
        self.assertTrue(hot.cache_hit)
        self.assertEqual(hot.receipt, cold.receipt)
        self.assertEqual(len(self.driver.started), 1)

    def test_13_to_18_each_identity_change_executes(self):
        other = dict(OP, path="solution.controls.other")
        cases = [request(), extended(OP), extended(other), extended(dict(OP, value=.9)),
                 extended(OP, other), extended(other, OP), udf(b"int x;"), udf(b"int y;"),
                 request(host_fingerprint="b" * 64), request(service_pack=1), request(periodic()),
                 request(fluent_build="build-B"), request(adapter_sha256="0" * 64),
                 request(capability_sha256="1" * 64), request(tier1={"energy": True}),
                 request(validation_protocol="micro-readback/2")]
        for req in cases:
            driver = FakeMicroExecutor(req.host_fingerprint, req.fluent_build, req.service_pack)
            result = self.probe(req, driver)
            self.assertEqual(result.status, "API-QUALIFIED", result)
            self.assertFalse(result.cache_hit)
            self.assertEqual(result.receipt["cache_key"], key(req))
            self.assertEqual(len(driver.started), 1)
        newer = tuple(replace(t, revision=2) for t in TEMPLATES)
        self.assertFalse(self.probe(templates=newer).cache_hit)
        self.assertEqual(len(self.driver.started), 1)
        self.assertTrue(self.probe(udf(b"int x;", "renamed.c")).cache_hit)
        mismatch = replace(udf(b"int x;"), udf_sources=(b"int z;",))
        self.assertEqual(self.probe(mismatch).error_code, "MQ_UDF_MISMATCH")

    def test_19_corrupt_or_incomplete_even_with_recomputed_hash(self):
        receipt = self.probe().receipt
        path = self.root / HOST / "micro-qualify-cache.sqlite"
        missing = receipt.copy()
        del missing["steps"]
        damaged = [("{", canonical_digest(receipt)), (json.dumps(receipt), "0" * 64)]
        for r in (missing, dict(receipt, status="FAILED"), dict(receipt, service_pack=1)):
            damaged.append((json.dumps(r, sort_keys=True, separators=(",", ":")), canonical_digest(r)))
        for raw, digest in damaged:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE qualification_cache SET receipt_json=?,receipt_sha256=?", (raw, digest))
            result = self.probe()
            self.assertEqual(result.error_code, "MQ_CACHE_CORRUPT")
            self.assertIsNone(result.receipt)
            self.assertFalse(result.cache_hit)
        path.write_bytes(b"invalid database header")
        self.assertEqual(self.probe().error_code, "MQ_CACHE_CORRUPT")
        self.assertEqual(len(self.driver.started), 1)

    def test_20_21_version_and_drift_never_grant(self):
        prior = self.probe().receipt
        for sp in (True, None, -1, 1.0, "0"):
            result = self.probe(request(service_pack=sp))
            self.assertEqual(result.error_code, "MQ_VERSION_UNKNOWN")
        for req in (request(service_pack=1), request(host_fingerprint="b" * 64)):
            drift = detect_cross_sp_qualification_drift(prior, req)
            self.assertTrue(drift["cross_sp_host_change"])
            self.assertTrue(drift["requires_micro_qualification"])
            self.assertEqual(self.probe(req).error_code, "MQ_VERSION_MISMATCH")
        self.assertFalse(detect_cross_sp_qualification_drift(prior, request())["cross_sp_host_change"])

    def test_22_stale_owner_cannot_overwrite(self):
        cache = QualificationCache(self.root, HOST)
        k = key(request())
        clock = [1_000_000.0]
        with patch("pyfluent_mcp_compat.fluent242.micro_qualify.time.time", side_effect=lambda: clock[0]):
            stale = cache.acquire(k, 1.0)
            clock[0] += 0.5
            self.assertIsNone(cache.acquire(k, 1.0))
            clock[0] += 1.0
            newer = cache.acquire(k, 1.0)
            self.assertIsNotNone(newer)
            self.assertGreater(newer.fencing_token, stale.fencing_token)
            cache.release(stale)
            self.assertIsNone(cache.acquire(k, 1.0))
            cache.release(newer)
        current = self.probe().receipt
        identity = {k: v for k, v in current.items() if k not in
                    ("qual_id", "status", "cache_key", "verified_utc", "steps", "simulated")}
        with self.assertRaisesRegex(QualificationError, "MQ_LEASE_LOST"):
            cache.publish(stale, identity, dict(current, qual_id="0" * 32), True)
        self.assertEqual(self.probe().receipt, current)

    def test_22_concurrent_callers_share_one_execution(self):
        self.driver.delays["solve"] = .15
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.probe(), range(4)))
        self.assertEqual(sum(r.cache_hit for r in results), 3, results)
        self.assertEqual(len({r.receipt["qual_id"] for r in results}), 1)
        self.assertEqual(len(self.driver.started), 1)

    def test_22_another_key_can_publish_while_solver_is_blocked(self):
        solving, resume = Event(), Event()

        def block(sid, steps):
            solving.set()
            return steps if resume.wait(3.) else 0

        self.driver.solve = block
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.probe)
            try:
                self.assertTrue(solving.wait(2.))
                other = FakeMicroExecutor(HOST, "build-A", 0)
                self.assertEqual(self.probe(request(periodic()), other, timeout_s=1.).status, "API-QUALIFIED")
                self.assertEqual(self.probe(timeout_s=.1).status, "TIMEOUT")
                self.assertEqual(self.driver.cleaned, [])
            finally:
                resume.set()
            self.assertEqual(pending.result().status, "API-QUALIFIED")

    def test_23_store_cold_hot_idempotence_and_all_nine_fields(self):
        for name in ("run1", "run2"):
            store = RunStore(self.root / name)
            store.init_run(decision="new")
            sink = RunStoreQualificationSink(store)
            before = store.get_run_meta()
            first = self.probe(sink=sink)
            self.assertEqual(first.status, "API-QUALIFIED", first)
            self.assertEqual(first.cache_hit, name == "run2")
            self.assertTrue(self.probe(sink=sink).cache_hit)
            row, = store.list_micro_qualifications()
            self.assertEqual(len(row), 9)
            self.assertEqual(json.loads(row.pop("receipt_json")), first.receipt)
            self.assertEqual(row.pop("receipt_sha256"), canonical_digest(first.receipt))
            self.assertEqual(row, {k: first.receipt[k] for k in row})
            self.assertEqual(store.get_run_meta(), before)

    def test_23_registration_failure_on_both_paths(self):
        broken = RunStoreQualificationSink(RunStore(self.root / "uninitialized"))
        for hot in (False, True):
            result = self.probe(sink=broken)
            self.assertEqual(result.error_code, "MQ_RECORD_FAILED")
            self.assertIsNone(result.receipt)
            self.assertEqual(self.probe().cache_hit, hot)

    def test_24_api_only(self):
        self.assertEqual(set(Status), {"API-QUALIFIED", "FAILED", "UNSUPPORTED", "UNAVAILABLE", "TIMEOUT"})
        result = self.probe()
        self.assertEqual(result.status, "API-QUALIFIED")
        self.assertNotEqual(result.status, Verdict.PASS)
        self.assertNotIn("Physical PASS", json.dumps(result.receipt))
        self.assertNotIn("verdict", result.receipt)
        self.assertTrue(result.receipt["simulated"])

    def test_25_to_28_failures_never_cached(self):
        def unavailable(*args):
            raise QualificationError("MQ_UNAVAILABLE", Status.UNAVAILABLE)

        for method, effect, error in [
                ("start", unavailable, "MQ_UNAVAILABLE"),
                ("readback", lambda sid: {}, "MQ_READBACK_MISMATCH"),
                ("solve", lambda sid, n: 0, "MQ_SOLVE_FAILED"),
                ("cold_reload", lambda sid: {"tier1": {"energy": 0}, "tier2": [], "udf": []},
                 "MQ_COLD_RELOAD_MISMATCH"),
                ("cleanup", unavailable, "MQ_CLEANUP_FAILED")]:
            driver = FakeMicroExecutor(HOST, "build-A", 0)
            setattr(driver, method, effect)
            result = self.probe(driver=driver)
            self.assertEqual(result.error_code, error)
            self.assertIsNone(result.receipt)
            self.assertFalse(result.cache_hit)
        self.assertEqual(self.probe(request(conjugate(nci=True))).status, Status.UNSUPPORTED)
        self.assertFalse(self.probe().cache_hit)
        self.assertEqual(len(self.driver.started), 1)

    def test_29_30_one_monotonic_deadline_including_startup(self):
        self.assertEqual(inspect.signature(qualify).parameters["timeout_s"].default, 30.0)
        self.driver.delays.update(start=.17, configure=.21)
        started = time.monotonic()
        result = self.probe(timeout_s=.30)
        elapsed = time.monotonic() - started
        self.assertEqual((result.status, result.error_code), ("TIMEOUT", "MQ_TIMEOUT"))
        self.assertTrue(.27 <= elapsed < .38, elapsed)
        time.sleep(.12)
        self.driver.delays.clear()
        self.assertFalse(self.probe().cache_hit)

    def test_30_registration_cannot_publish_after_timeout(self):
        class SlowSink:
            def record(self, receipt):
                time.sleep(.6)

        result = self.probe(timeout_s=.2, sink=SlowSink())
        self.assertEqual(result.status, "TIMEOUT")
        self.assertFalse(self.probe().cache_hit)

    def test_31_32_repeated_blocks_clean_only_owned_sessions(self):
        self.driver.sessions["unrelated"] = {"keep": 1}
        for stage in ("start", "configure", "solve", "cold_reload"):
            self.driver.delays = {stage: .6}
            started = time.monotonic()
            result = self.probe(timeout_s=.15)
            self.assertLess(time.monotonic() - started, .35)
            self.assertEqual(result.status, "TIMEOUT")
            self.assertIsNone(result.receipt)
            self.assertEqual(self.driver.sessions, {"unrelated": {"keep": 1}})
            self.assertEqual(self.driver.cleaned, self.driver.started)
        self.assertEqual(len(set(self.driver.cleaned)), 4)
        self.driver.delays.clear()
        self.assertFalse(self.probe().cache_hit)
        self.assertEqual(self.driver.sessions, {"unrelated": {"keep": 1}})
