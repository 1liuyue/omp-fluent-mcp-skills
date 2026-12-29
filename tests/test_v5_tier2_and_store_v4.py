"""A3 contracts exercised without launching a solver or checking out a license."""
from contextlib import closing, redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_platform.store import RunStore, RunStoreError, verify_event_chain
from pyfluent_mcp_compat.fluent242 import (
    Tier2Error, VersionQuirkPlugin, apply_tier2_with_guards, detect_cross_sp_host_change,
    load_api_tree_v2, validate_tier2_against_api_tree, verify_tier2_cold_reload,
)
from pyfluent_mcp_compat.profile import (
    FluentProfileSpec, generate_host_profile_bundle, generate_profile, resolve_fluent_profile, verify_profile,
)
from pyfluent_mcp_compat.server import OmpMcpServer


ENERGY = "setup.models.energy.enabled"
MODE = "setup.experimental.mode"
LIMIT = "setup.experimental.limit"


def group(**children):
    return SimpleNamespace(child_names=list(children), **children)


class Real:
    def is_read_only(self):
        return False

    def min(self):
        return 0.

    def max(self):
        return 1.


def solver(options=("low", "high")):
    mode = SimpleNamespace(node_type="string", is_read_only=lambda: False, allowed_values=lambda: list(options))
    settings = group(setup=group(
        experimental=group(mode=mode, limit=Real(), fixed=SimpleNamespace(node_type="real", read_only=True),
                           tui_run=Real()),
        models=group(energy=group(enabled=SimpleNamespace(node_type="boolean", read_only=False))),
    ), file=group(write=Real()), parallel=group(count=Real()))
    return SimpleNamespace(settings=settings)


class TemporaryCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profiles = self.root / ".omp/runtime/profiles"


class HostProfiles(TemporaryCase):
    def test_family_and_scoped_plugin(self):
        for sp in (0, 1, 5, 17):
            result = generate_profile(self.root, service_pack=sp)
            self.assertEqual(result["profile"]["compatibility"]["mcp_parity"], "31-flat-pure-tools")
            self.assertEqual(verify_profile(result["lock_path"])["service_pack"], sp)
        for sp in (True, -1, 1.0, "1"):
            with self.assertRaisesRegex(ValueError, "unsupported_fluent_version"):
                resolve_fluent_profile(service_pack=sp)

        class Extension(VersionQuirkPlugin):
            def resolve_profile(self, product_version, service_pack):
                return FluentProfileSpec(product_version, service_pack, "test", "TEST_ROOT", "unverified")

        self.assertEqual(resolve_fluent_profile("test", plugins={"test": Extension()}).profile_id, "test")
        for version in ("test", "25.1.0", "25.2.0", "23.2.0"):
            with self.assertRaisesRegex(ValueError, "unsupported_fluent_version"):
                generate_profile(self.root, product_version=version)

    def test_isolated_bundles_s5_and_measured_constraints(self):
        def bundle(root, sp, **kw):
            return generate_host_profile_bundle(self.profiles, ansys_root=self.root / root, service_pack=sp, **kw)

        a = bundle("a", 0, solver=solver())
        first = load_api_tree_v2(a["api_tree_path"])
        b = bundle("a", 5, solver=solver(("high",)), reference=first)
        c = bundle("b", 0, solver=solver())
        self.assertEqual(len({item["host_fingerprint"] for item in (a, b, c)}), 3)
        for item in (a, b, c):
            fp = item["host_fingerprint"]
            self.assertRegex(fp, "^[a-f0-9]{64}$")
            for name in ("profile-lock.json", "quirks-detected.json", "api_tree.v2.json"):
                payload = json.loads((self.profiles / fp / name).read_bytes())
                self.assertEqual(payload["host_fingerprint"], fp)
                self.assertNotIn(str(self.root), str(payload))
        self.assertEqual(json.loads(Path(b["quirks_path"]).read_bytes())["changed_paths"], [MODE])
        change = detect_cross_sp_host_change(a["profile"], b["profile"])
        self.assertTrue(change["cross_sp_host_change"])
        self.assertTrue(change["requires_micro_qualification"])
        self.assertFalse(detect_cross_sp_host_change(a["profile"], c["profile"])["cross_sp_host_change"])
        self.assertEqual(bundle("a/.", 0)["status"], "unchanged")
        self.assertEqual(load_api_tree_v2(a["api_tree_path"]).nodes[MODE].allowed_values, ["low", "high"])

    def test_failed_refresh_preserves_previous_bundle(self):
        previous = generate_host_profile_bundle(self.profiles, solver=solver())
        paths = [Path(previous[key]) for key in ("lock_path", "api_tree_path", "quirks_path")]
        before = [path.read_bytes() for path in paths]
        replace = os.replace

        def fail_quirks(source, target):
            if Path(target) == paths[-1]:
                raise OSError("write interrupted")
            return replace(source, target)

        with patch("os.replace", side_effect=fail_quirks), self.assertRaises(OSError):
            generate_host_profile_bundle(self.profiles, solver=solver(("high",)))
        self.assertEqual([path.read_bytes() for path in paths], before)
        self.assertEqual(load_api_tree_v2(paths[1]).nodes[MODE].allowed_values, ["low", "high"])

    def test_cli_and_read_only_mcp(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["profile", "generate", "--out-dir", str(self.profiles),
                                   "--service-pack", "1"], profile_solver=solver()), 0)
        result = json.loads(output.getvalue())
        fp = result["host_fingerprint"]
        server = OmpMcpServer(allowed_roots=[self.root])
        env = server.call_tool("env_probe", {"profile_lock_path": result["lock_path"]})
        self.assertEqual(env["host_fingerprint"], fp)
        self.assertTrue(env["api_tree_v2"]["available"])
        request = dict(path="api_tree.v2." + fp, query=MODE)
        response = server.call_tool("api_discover", request)
        self.assertEqual(response["nodes"][MODE]["allowed_values"], ["low", "high"])
        Path(result["api_tree_path"]).write_text("{}", encoding="utf8")
        self.assertEqual(server.call_tool("api_discover", request)["status"], "unavailable")
        self.assertIn("api_tree_sha256_drift", verify_profile(result["lock_path"])["drift_details"])


VELOCITY = "setup.boundary_conditions.velocity_inlet.speed"
FROZEN = {ENERGY: True, VELOCITY: 3.25}
OPS = [{"path": MODE, "value": "high"}]


class SolverBackend:
    def __init__(self, fingerprint, fault=None, rollback="restore"):
        self.host_fingerprint = fingerprint
        self.initial = {ENERGY: False, VELOCITY: 2., MODE: "low"}
        self.state = self.initial.copy()
        self.fault = fault
        self.recovery = rollback
        self.rollbacks = 0

    def read(self, path):
        return self.state[path]

    def apply_tier1(self, frozen):
        if self.fault != "ignore-first":
            self.state.update(frozen)

    def write(self, path, value):
        if self.fault != "ignore":
            self.state[path] = value
        if self.fault == "coupled":
            self.state[ENERGY] = False
        if self.fault == "missing":
            del self.state[VELOCITY]
        if self.fault == "disconnect":
            raise ConnectionError

    def rollback(self):
        self.rollbacks += 1
        if self.recovery == "failed":
            raise OSError
        if self.recovery == "restore":
            self.state = self.initial.copy()
        return True


class Tier2Guards(TemporaryCase):
    def setUp(self):
        super().setUp()
        result = generate_host_profile_bundle(self.profiles, solver=solver())
        self.fp = result["host_fingerprint"]
        self.path = Path(result["api_tree_path"])
        self.tree = load_api_tree_v2(self.path)

    def test_missing_offline_changed_and_wrong_host(self):
        offline = generate_host_profile_bundle(self.profiles, service_pack=1)
        for tree in (None, offline["api_tree_path"], self.root / "missing"):
            with self.assertRaisesRegex(ValueError, "api_tree_required_for_tier2"):
                validate_tier2_against_api_tree(OPS, tree)
        with self.assertRaisesRegex(ValueError, "api_tree_required_for_tier2"):
            apply_tier2_with_guards(SolverBackend("a" * 64), FROZEN, OPS, self.tree)
        self.path.write_bytes(self.path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "api_tree_required_for_tier2"):
            validate_tier2_against_api_tree(OPS, self.tree)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "api_tree_required_for_tier2"):
            validate_tier2_against_api_tree(OPS, self.tree)

    def test_missing_lock_cannot_authorize_cached_tree(self):
        self.path.with_name("profile-lock.json").unlink()
        with self.assertRaisesRegex(ValueError, "api_tree_required_for_tier2"):
            apply_tier2_with_guards(SolverBackend(self.fp), FROZEN, OPS, self.tree)

    def test_preflight_rejects_before_any_mutation(self):
        for path, value, code in [
            ("setup.unknown", 0, "unknown_tier2_api_path"),
            ("setup.experimental.fixed", 0, "readonly_tier2_api_path"),
            (MODE, "unlisted", "invalid_tier2_value"),
            *[(LIMIT, x, "invalid_tier2_value") for x in
              (True, "1", [0.5], -0.1, 1.1, float("inf"), float("nan"))],
            *[(p, 1, "forbidden_tier2_path") for p in ("file.write", "parallel.count", "setup.experimental.tui_run")],
            (ENERGY, False, "shadowed_by_tier1_primitive"),
        ]:
            backend = SolverBackend(self.fp)
            with self.subTest(path=path, value=value), self.assertRaisesRegex(ValueError, code):
                apply_tier2_with_guards(backend, FROZEN, [{"path": path, "value": value}], self.tree)
            self.assertEqual(backend.state, backend.initial)
            self.assertEqual(backend.rollbacks, 0)

    def test_s1_rollback_verified_by_full_reread(self):
        for fault, code, paths in [
            ("coupled", "tier2_mutated_tier1_state", [ENERGY]),
            ("missing", "tier2_mutated_tier1_state", [VELOCITY]),
            ("ignore", "tier2_readback_mismatch", [MODE]),
            ("ignore-first", "tier1_baseline_mismatch", sorted(FROZEN)),
            ("disconnect", "tier2_apply_failed", []),
        ]:
            backend = SolverBackend(self.fp, fault)
            with self.subTest(fault=fault), self.assertRaises(Tier2Error) as caught:
                apply_tier2_with_guards(backend, FROZEN, OPS, self.tree)
            error = caught.exception
            self.assertEqual((error.code, error.mutated_paths), (code, paths))
            self.assertEqual(backend.rollbacks, 1)
            self.assertEqual(backend.state, backend.initial)
            self.assertEqual(error.rollback_readback, backend.initial)
            self.assertFalse(error.rollback_unverified)

    def test_unproven_rollback_even_when_backend_claims_success(self):
        for recovery in ("failed", "pretend"):
            backend = SolverBackend(self.fp, "coupled", recovery)
            with self.assertRaisesRegex(Tier2Error, "rollback_unverified") as caught:
                apply_tier2_with_guards(backend, FROZEN, OPS, self.tree)
            self.assertEqual(caught.exception.code, "tier2_mutated_tier1_state")
            self.assertTrue(caught.exception.rollback_unverified)

    def test_s1_attempt_remains_auditable_after_rollback(self):
        store = RunStore(self.root / "run")
        store.init_run(decision="new")
        with self.assertRaisesRegex(Tier2Error, "tier2_mutated_tier1_state"):
            apply_tier2_with_guards(SolverBackend(self.fp, "coupled"), FROZEN, OPS, self.tree, store=store)
        projected = json.loads((store.run_dir / "run.json").read_bytes())
        self.assertEqual(projected["host_fingerprint"], self.fp)
        self.assertEqual(projected["mutation_tier"], "tier2_extended")

    def test_success_and_cold_reload(self):
        backend = SolverBackend(self.fp)
        evidence = apply_tier2_with_guards(backend, FROZEN, OPS, self.tree)
        self.assertEqual(evidence["before"], backend.initial)
        self.assertEqual(evidence["tier1_baseline"], FROZEN)
        self.assertEqual(backend.rollbacks, 0)
        reopened = SolverBackend(self.fp)
        reopened.state = backend.state.copy()
        for receipt in (evidence, verify_tier2_cold_reload(reopened, evidence)):
            self.assertEqual(receipt["tier1_readback"], FROZEN)
            self.assertEqual(receipt["tier2_readback"], {MODE: "high"})
            self.assertEqual(receipt["mutation_tier"], "tier2_extended")
            self.assertTrue(receipt["requires_micro_qualification"])
            self.assertTrue(receipt["requires_heterogeneous_review"])
        reopened.state[ENERGY] = 1
        with self.assertRaisesRegex(Tier2Error, "tier2_mutated_tier1_state"):
            verify_tier2_cold_reload(reopened, evidence)
        reopened.state.update({ENERGY: True, MODE: "low"})
        with self.assertRaisesRegex(Tier2Error, "tier2_readback_mismatch"):
            verify_tier2_cold_reload(reopened, evidence)


# Frozen v3 DDL from dc085362, independent of the current schema.
V3 = """
CREATE TABLE IF NOT EXISTS run_meta ( id INTEGER PRIMARY KEY CHECK (id = 1), run_id TEXT NOT NULL, decision TEXT
    NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL, created_utc TEXT NOT NULL, updated_utc TEXT NOT NULL,
    parent_run_id TEXT, parent_checkpoint_sha256 TEXT, spec_sha256 TEXT, journal_mode TEXT NOT NULL,
    journal_warning TEXT, projection_dirty INTEGER NOT NULL DEFAULT 1 );
CREATE TABLE IF NOT EXISTS events ( seq INTEGER PRIMARY KEY AUTOINCREMENT, utc TEXT NOT NULL, phase TEXT NOT
    NULL, action TEXT NOT NULL, target TEXT NOT NULL, mutating INTEGER NOT NULL, status TEXT NOT NULL,
    detail_json TEXT NOT NULL );
CREATE TABLE IF NOT EXISTS grants ( grant_id TEXT PRIMARY KEY, scope TEXT NOT NULL, allow_actions_json TEXT NOT
    NULL, status TEXT NOT NULL, challenge_nonce TEXT NOT NULL, proposed_by TEXT NOT NULL, grantor TEXT,
    approval_method TEXT, created_utc TEXT NOT NULL, activated_utc TEXT, revoked_utc TEXT );
CREATE TABLE IF NOT EXISTS transactions ( tx_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, layer
    TEXT NOT NULL, preview_sha256 TEXT NOT NULL, status TEXT NOT NULL, checkpoint_ref TEXT, request_json TEXT
    NOT NULL, readback_json TEXT, error_json TEXT, resolution TEXT, operator TEXT, created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL );
CREATE TABLE IF NOT EXISTS artifacts ( artifact_id INTEGER PRIMARY KEY AUTOINCREMENT, rel_path TEXT UNIQUE NOT
    NULL, role TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, producer TEXT NOT NULL, pruned
    INTEGER NOT NULL DEFAULT 0, registered_utc TEXT NOT NULL );
CREATE TABLE IF NOT EXISTS gates ( gate_id TEXT PRIMARY KEY, verdict TEXT NOT NULL, reason TEXT NOT NULL,
    approver TEXT, approval_method TEXT, updated_utc TEXT NOT NULL );
CREATE TABLE IF NOT EXISTS session_layers ( session_id TEXT NOT NULL, run_id TEXT NOT NULL, active_layer TEXT
    NOT NULL, updated_utc TEXT NOT NULL, PRIMARY KEY (session_id, run_id) );
CREATE TABLE IF NOT EXISTS recovery_state ( id INTEGER PRIMARY KEY CHECK (id = 1), attempts INTEGER NOT NULL
    DEFAULT 0, consecutive_worsening INTEGER NOT NULL DEFAULT 0, best_residual REAL, halted INTEGER NOT NULL
    DEFAULT 0, halt_reason TEXT, max_attempts INTEGER NOT NULL DEFAULT 3, max_consecutive_worsening INTEGER NOT
    NULL DEFAULT 1, worsening_factor REAL NOT NULL DEFAULT 1.05, history_json TEXT NOT NULL DEFAULT '[]',
    updated_utc TEXT NOT NULL );
CREATE TABLE IF NOT EXISTS run_kv ( key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_utc TEXT NOT NULL );
PRAGMA user_version = 3;
"""


HOST = "e" * 64
META = dict(ir_schema_version=4, mutation_tier="tier2_extended", host_fingerprint=HOST)


class StoreV4(TemporaryCase):
    def legacy(self):
        store = RunStore(self.root)
        store.evidence_dir.mkdir()
        with closing(sqlite3.connect(store.db_path)) as db:
            db.executescript(V3 + """
                INSERT INTO run_meta VALUES (1,'old','resume','solve','ready','t0','t1','parent',
                    'anchor','spec','DELETE',NULL,0);
                INSERT INTO events VALUES (1,'t0','frame','init_run','db',0,'ok','{}');
                INSERT INTO events VALUES (2,'t1','solve','apply','solver',1,'ok','{"n":1}');
                INSERT INTO transactions VALUES ('tx','key','solve','digest','committed','ref','{}','{}',
                    NULL,NULL,NULL,'t0','t1');
                INSERT INTO artifacts VALUES (1,'input/a','mesh','digest',12,'test',0,'t0');
                INSERT INTO grants VALUES ('g','scope','[]','revoked','nonce','local','operator','cli','t0','t1','t2');
            """)
        return store

    def test_v3_first_write_keeps_all_history_and_chain(self):
        store = self.legacy()
        events = self.root / ".evidence/events.jsonl"
        projection = self.root / "run.json"
        self.assertTrue(store.export_projections(include_index=False))
        chain = events.read_bytes()
        head = json.loads(projection.read_bytes())["events_head_sha256"]
        tables = ("run_meta", "events", "transactions", "artifacts", "grants")
        with closing(sqlite3.connect(store.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            original = {name: db.execute(f"SELECT * FROM {name}").fetchall() for name in tables}
        self.assertEqual(store.list_study_nodes(), [])
        store.record_micro_qualification(**self.qual())
        with closing(sqlite3.connect(store.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            for name, rows in original.items():
                after = db.execute(f"SELECT * FROM {name}").fetchall()
                self.assertEqual([row[:len(rows[0])] for row in after], rows)
        for _ in range(2):
            RunStore(self.root).set_v4_metadata(**META)
        meta = RunStore(self.root).get_run_meta()
        doc = json.loads(projection.read_bytes())
        for key, value in META.items():
            self.assertEqual(meta[key], value)
            self.assertEqual(doc[key], value)
        self.assertEqual(events.read_bytes(), chain)
        self.assertEqual(doc["events_head_sha256"], head)
        self.assertTrue(verify_event_chain(events, expected_head_sha256=head)["ok"])
        self.assertEqual(store.append_event(phase="solve", action="continue", target="db",
                                            mutating=False, status="ok"), 3)
        self.assertTrue(events.read_bytes().startswith(chain))
        self.assertTrue(verify_event_chain(events)["ok"])

    def test_first_write_failure_rolls_back_migration_and_allows_retry(self):
        store = self.legacy()
        with self.assertRaises(sqlite3.IntegrityError):
            store.upsert_study_node(**dict(self.node(), parent_node_id="child"))
        with closing(sqlite3.connect(store.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertNotIn("mutation_tier", [r[1] for r in db.execute("PRAGMA table_info(run_meta)")])
            self.assertFalse(db.execute("PRAGMA table_info(micro_qualifications)").fetchall())
        store.upsert_study_node(**self.node())
        self.assertEqual(store.list_study_nodes()[0]["parent_node_id"], "base")

    def qual(self):
        return dict(qual_id="q", host_fingerprint=HOST, cache_key="key", topology_template="fluid",
                    mutation_tier="tier2_extended", status="verified", receipt={"steps": 3})

    def node(self):
        return dict(node_id="child", study_id="study", parent_node_id="base", run_id="second",
                    ir_patch={"models": {"energy": True}}, warmstart_mode="cold",
                    warmstart_audit={"compatible": False}, status="ready")

    def test_metadata_enforcement_cache_and_lineage(self):
        store = RunStore(self.root)
        store.init_run(decision="new")
        self.assertIsNone(store.get_run_meta()["mutation_tier"])
        store.set_v4_metadata(**META)
        for invalid in (None, "bad", "tier1_only"):
            with self.assertRaises(RunStoreError):
                store.set_v4_metadata(**dict(META, mutation_tier=invalid))
        with closing(sqlite3.connect(store.db_path)) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE run_meta SET mutation_tier='bad'")
        self.assertEqual(store.get_run_meta()["mutation_tier"], "tier2_extended")
        with self.assertRaises(RunStoreError):
            store.record_micro_qualification(**dict(self.qual(), mutation_tier="bad"))
        store.record_micro_qualification(**self.qual())
        for change in ({"qual_id": "different"}, {"cache_key": "different"}):
            with self.assertRaises(sqlite3.IntegrityError):
                store.record_micro_qualification(**dict(self.qual(), **change))
        store.record_micro_qualification(**dict(self.qual(), host_fingerprint="a" * 64, qual_id="q2"))
        receipt, = RunStore(self.root).list_micro_qualifications(host_fingerprint=HOST)
        self.assertEqual(json.loads(receipt["receipt_json"]), {"steps": 3})
        self.assertEqual(receipt["receipt_sha256"], sha256(receipt["receipt_json"].encode()).hexdigest())
        self.assertEqual(receipt["mutation_tier"], "tier2_extended")

        node = store.upsert_study_node(**self.node())
        store.upsert_study_node(**dict(self.node(), status="done"))
        with self.assertRaises(RunStoreError):
            store.upsert_study_node(**dict(self.node(), parent_node_id="unrelated"))
        row, = RunStore(self.root).list_study_nodes(study_id="study")
        self.assertEqual((row["parent_node_id"], row["status"], row["run_id"]), ("base", "done", "second"))
        self.assertEqual(row["created_utc"], node["created_utc"])
        self.assertEqual(json.loads(row["warmstart_audit_json"]), {"compatible": False})
        self.assertEqual(json.loads(row["ir_patch_json"]), {"models": {"energy": True}})
        self.assertEqual(row["ir_patch_sha256"], sha256(row["ir_patch_json"].encode()).hexdigest())
