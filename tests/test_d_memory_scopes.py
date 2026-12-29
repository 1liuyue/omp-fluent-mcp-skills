"""Offline memory boundaries through memory_query and omp-fluent memory."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from jsonschema import Draft202012Validator
import yaml

from omp_fluent_mcp.cli import main
from omp_platform.memory.incidents import incident_advice
from omp_platform.project import init_project, init_project_run
from omp_platform.store import RunStore
from pyfluent_mcp_compat.backends import UnavailableFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer


PUBLIC = "omp-public/traverse"
PERSONAL = "user/traverse"
LOCAL = "project/duct/traverse"


def card(folder, cid, *, body="Unabridged sampling procedure", version=1, **fields):
    folder.mkdir(parents=True, exist_ok=True)
    meta = dict(id=cid, kind="concept", title="Sampling rings", stage=["L4"],
                tags=["postprocessing"], summary="Check the traverse before averaging.",
                applies_to=["all"])
    if version is not None:
        meta["version"] = version
    meta.update(fields)
    path = folder / (cid.rsplit("/", 1)[-1] + ".md")
    path.write_text(f"---\n{yaml.safe_dump(meta)}---\n{body}\n", encoding="utf-8")
    return path


class MemoryScopes(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.public = self.root / "public"
        self.user = self.root / "profile/memory"
        config = str(self.user.parent / "config.toml")
        previous = os.environ.get("OMP_FLUENT_CONFIG")
        if previous is None:
            self.addCleanup(os.environ.pop, "OMP_FLUENT_CONFIG")
        else:
            self.addCleanup(os.environ.__setitem__, "OMP_FLUENT_CONFIG", previous)
        os.environ["OMP_FLUENT_CONFIG"] = config
        self.workspace = self.root / "workspace"
        self.project = Path(init_project(self.workspace, "duct", title="Gas internal flow without tracer")["project_dir"])
        self.local = self.project / "memory"
        self.server = OmpMcpServer(backend=UnavailableFluentBackend(), memory_root=self.public,
                                   allowed_roots=[self.workspace])

    def query(self, mode, **args):
        return self.server.call_tool("memory_query", dict(mode=mode, **args))

    def items(self, mode, **args):
        result = self.query(mode, **args)
        self.assertEqual(result["status"], "ok", result)
        return result["items"]

    def index(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["memory", "index", "--memory-root", str(self.public), *map(str, args)])
        return code, json.loads(err.getvalue() if code else out.getvalue())

    def test_same_names_coexist_until_explicit_versioned_replacement(self):
        card(self.public, PUBLIC, version=3)
        card(self.user, PERSONAL, version=7)
        card(self.local, LOCAL, body="Use the measured section offsets")
        scope = dict(project_dir=str(self.project))
        self.assertCountEqual([x["id"] for x in self.items("l0", **scope)], [PUBLIC, PERSONAL, LOCAL])
        card(self.user, PERSONAL, version=7, overrides=PUBLIC, base_version=3, rationale="Calibrated probe")
        card(self.local, LOCAL, overrides=PERSONAL, base_version=7, rationale="Offset ports",
             body="Use the measured section offsets")
        rows = self.items("l1", query="sampling rings", ranking="vector", **scope)
        self.assertEqual([x["id"] for x in rows], [LOCAL])
        self.assertNotIn("measured section offsets", json.dumps(rows))
        for target in (PUBLIC, PERSONAL, LOCAL):
            resolved = self.query("l2", card_id=target, **scope)["card"]
            self.assertEqual((resolved["id"], resolved["body"]), (LOCAL, "Use the measured section offsets"))

    def test_unversioned_or_unexplained_replacement_is_not_an_effective_card(self):
        card(self.public, PUBLIC, version=3)
        for metadata in (dict(rationale="Changed probe"), dict(base_version=3),
                         dict(base_version=3, rationale="  ")):
            with self.subTest(metadata=metadata):
                card(self.user, PERSONAL, overrides=PUBLIC, **metadata)
                result = self.query("l2", card_id=PUBLIC)
                self.assertEqual(result["status"], "error", result)
                self.assertTrue(result.get("error_code"))
                self.assertNotIn("card", result)

    def test_project_override_cannot_survive_upstream_version_drift(self):
        card(self.user, PERSONAL, version=7)
        card(self.local, LOCAL, overrides=PERSONAL, base_version=7, rationale="Offset ports")
        scope = dict(project_dir=str(self.project))
        self.assertEqual(self.query("l2", card_id=PERSONAL, **scope)["card"]["id"], LOCAL)
        card(self.user, PERSONAL, version=8, body="New calibration invalidates previous offsets")
        result = self.query("l2", card_id=PERSONAL, **scope)
        self.assertEqual(result["status"], "error", result)
        self.assertNotIn("card", result)

    def test_version_change_invalidates_revision_used_for_declarations(self):
        card(self.public, PUBLIC, version=3)
        before = self.query("l2", card_id=PUBLIC)["card"]["revision"]
        card(self.public, PUBLIC, version=4)
        self.assertNotEqual(self.query("l2", card_id=PUBLIC)["card"]["revision"], before)

    def test_legacy_revision_and_unversioned_chain_remain_readable(self):
        card(self.public, PUBLIC, version=None)
        # Existing declarations bind the pre-versioning digest of this exact L2 payload.
        old = "1bd0bba4665c2170809878af64d1d43882f7f1d596ef9c27defc3081280c7a65"
        self.assertEqual(self.query("l2", card_id=PUBLIC)["card"]["revision"], old)
        card(self.user, PERSONAL, version=None, overrides=PUBLIC)
        card(self.local, LOCAL, version=None, overrides=PERSONAL)
        result = self.query("l2", card_id=PUBLIC, project_dir=str(self.project))
        self.assertEqual(result["card"]["id"], LOCAL)

    def test_partial_or_ambiguous_version_anchors_fail_closed(self):
        for upstream, child, fields in (
            (None, 2, dict(base_version=1, rationale="New offsets")),
            (None, 2, {}),
            (3, None, {}),
            (3, 2, dict(base_version=3, rationale=["not text"])),
            (1, 2, dict(base_version=True, rationale="New offsets")),
            (False, None, {}),
        ):
            with self.subTest(upstream=upstream, child=child, fields=fields):
                card(self.public, PUBLIC, version=upstream)
                card(self.user, PERSONAL, version=child, overrides=PUBLIC, **fields)
                result = self.query("l0")
                self.assertEqual(result["status"], "error", result)
                self.assertNotIn("items", result)

    def test_public_alias_cannot_bypass_effective_user_version(self):
        card(self.public, PUBLIC, version=3)
        card(self.user, PERSONAL, version=7, overrides=PUBLIC, base_version=3, rationale="Calibrated probe")
        scope = dict(project_dir=str(self.project))
        card(self.local, LOCAL, overrides=PUBLIC, base_version=3, rationale="Offset ports")
        self.assertEqual(self.query("l0", **scope)["status"], "error")
        card(self.local, LOCAL, overrides=PERSONAL, base_version=7, rationale="Offset ports")
        resolved = self.query("l2", card_id=PUBLIC, **scope)["card"]
        self.assertEqual((resolved["base_version"], resolved["rationale"]), (7, "Offset ports"))
        card(self.local, LOCAL, overrides=PERSONAL, base_version=7, rationale="Recalibrated ports")
        self.assertNotEqual(self.query("l2", card_id=LOCAL, **scope)["card"]["revision"], resolved["revision"])

    def test_schema_and_reader_agree_on_explicit_version_anchors(self):
        schema = Path(__file__).resolve().parents[1] / "memory/schema/card-frontmatter.schema.json"
        validator = Draft202012Validator(json.loads(schema.read_bytes()))
        card(self.public, PUBLIC, version="r3")
        anchor = dict(target=PUBLIC, base_version="r3", rationale="Offset ports")
        for meta, valid in (
            (dict(overrides=anchor), True),
            (dict(overrides=PUBLIC, base_version="r3", rationale="Offset ports"), True),
            (dict(overrides=anchor, rationale="Conflicting reason"), False),
            (dict(overrides=PUBLIC, base_version="r3"), False),
            (dict(overrides=PUBLIC, rationale="Missing version"), False),
        ):
            with self.subTest(meta=meta):
                path = card(self.user, PERSONAL, **meta)
                fields = yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])
                self.assertEqual(validator.is_valid(fields), valid)
                result = self.query("l2", card_id=PUBLIC)
                self.assertEqual(result["status"], "ok" if valid else "error", result)
                if valid:
                    self.assertEqual(result["card"]["base_version"], "r3")

    def test_candidates_do_not_enter_search_or_shadow_reviewed_rules(self):
        card(self.public, PUBLIC, kind="pitfall", symptom_patterns=["uneven rings"])
        for root, prefix in ((self.public, "omp-public"), (self.user, "user"), (self.local, "project/duct")):
            card(root / "nested/Candidates", f"{prefix}/draft", kind="pitfall", symptom_patterns=["uneven rings"],
                 body="Unreviewed draft")
            card(root, f"{prefix}/pending", kind="candidate", overrides=PUBLIC, base_version=1,
                 rationale="Not reviewed")
        scope = dict(project_dir=str(self.project))
        for mode, args in (("l0", {}), ("l1", dict(query="sampling rings")),
                           ("pitfalls", dict(error_text="uneven rings"))):
            with self.subTest(mode=mode):
                rows = self.items(mode, **scope, **args)
                self.assertEqual([x["id"] for x in rows], [PUBLIC])
                self.assertNotIn("Unreviewed draft", json.dumps(rows))
        self.assertEqual(self.query("l2", card_id="user/pending", **scope)["error_code"], "card_not_found")

    def test_blind_cli_from_project_cwd_and_unbound_run_ignore_project_memory(self):
        card(self.public, PUBLIC)
        card(self.user, PERSONAL)
        card(self.local, LOCAL)
        sibling = Path(init_project(self.workspace, "archive")["project_dir"])
        (sibling / "memory/broken.md").write_text("Not a card", encoding="utf-8")
        run = self.project / "runs/unbound"
        RunStore(run).init_run(decision="sampling rings")
        self.assertCountEqual([r["id"] for r in self.items("l0", run_dir=str(run))], [PUBLIC, PERSONAL])
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "omp_fluent_mcp.cli", "memory", "index", "--memory-root", str(self.public)],
            cwd=self.project, env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")),
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertCountEqual([row["id"] for row in json.loads(proc.stdout)], [PUBLIC, PERSONAL])

    def test_history_depends_on_the_anchored_run_not_todays_overlay(self):
        card(self.public, PUBLIC, version=1, stage=["L1"])
        card(self.local, LOCAL, overrides=PUBLIC, base_version=1, rationale="Local traverse", stage=["L1"])
        run = self.project / "runs/history"
        created = self.server.call_tool("create_run", dict(run_dir=str(run), decision="sampling rings"))
        self.assertEqual(created["status"], "ok", created)
        store = RunStore(run)
        history = store.memory_history()
        self.assertIn(LOCAL, history[0]["detail"]["recommended_ids"])
        card(self.public, PUBLIC, version=2)
        self.assertEqual(self.query("l0", run_dir=str(run))["error_code"], "override_version_mismatch")
        self.assertEqual(self.query("history", run_dir=str(run)).get("items"), history)
        self.assertEqual(store.memory_history(), history)
        (run / "input/spec-snapshot.json").write_bytes(b"{}")
        self.assertEqual(self.query("history", run_dir=str(run))["error_code"], "spec_snapshot_tampered")

    def test_card_alias_cannot_expose_another_workspaces_text(self):
        separate = self.root / "archive/memory"
        foreign = card(separate, LOCAL, body="unrelated notes in another workspace")
        (self.local / "shared.md").hardlink_to(foreign)
        response = self.query("l2", card_id=LOCAL, project_dir=str(self.project))
        self.assertEqual(response["status"], "error")
        self.assertNotIn("unrelated notes", str(response))

    def test_cli_overlay_root_cannot_redirect_to_another_workspace(self):
        other = self.root / "outside/memory"
        card(other, LOCAL, title="foreign private note")
        redirect = self.workspace / "alias"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(other), str(redirect))
        else:
            redirect.symlink_to(other, target_is_directory=True)
        rc, result = self.index("--project-overlay", redirect, "--project-slug", "duct")
        self.assertNotEqual(rc, 0)
        self.assertNotIn("foreign private note", str(result))

    def test_relocated_anchored_run_cannot_adopt_destination_project(self):
        card(self.local, LOCAL)
        run = Path(init_project_run(self.project, run_id="frozen", decision="sampling rings")["run_dir"])
        self.assertEqual([r["id"] for r in self.items("l0", run_dir=str(run))], [LOCAL])
        other = Path(init_project(self.workspace, "archive")["project_dir"])
        card(other / "memory", "project/archive/private")
        moved = run.rename(other / "runs/frozen")
        result = self.query("l0", run_dir=str(moved))
        self.assertEqual(result.get("error_code"), "project_mismatch", result)
        self.assertNotIn("items", result)

    def test_context_filters_apply_before_ranking_and_exact_pitfall_hits(self):
        for cid, folder, qualifiers in (
            (PUBLIC, self.public, dict(medium="gas", flow_domain="internal")),
            (PERSONAL, self.user, dict(medium="liquid")),
            (LOCAL, self.local, dict(flow_domain="external")),
            ("project/duct/tracer", self.local, dict(tags=["tracer-gas"])),
        ):
            card(folder, cid, kind="pitfall", error_code="OUT_OF_RANGE", **qualifiers)
        scope = dict(project_dir=str(self.project))
        for ranking in ("lexical", "hybrid", "vector"):
            with self.subTest(ranking=ranking):
                rows = self.items("l1", query="sampling rings", ranking=ranking, **scope)
                self.assertEqual([r["id"] for r in rows], [PUBLIC])
        hits = self.items("pitfalls", error_code="OUT_OF_RANGE", top_k=5, **scope)
        self.assertEqual([r["id"] for r in hits], [PUBLIC])

    def test_stage_advice_excludes_other_fluent_profiles(self):
        card(self.public, PUBLIC, applies_to=["v242-sp0"])
        card(self.local, LOCAL, applies_to=["v251-sp0"])
        rows = self.items("l1", stage="L4", project_dir=str(self.project))
        self.assertEqual([r["id"] for r in rows], [PUBLIC])

    def test_profile_scope_is_shared_by_catalog_body_rankers_and_pitfalls(self):
        for folder, cid, applicability in (
            (self.public, PUBLIC, ["windows"]),
            (self.user, PERSONAL, ["v251-sp0", "all"]),
            (self.local, LOCAL, ["v251-sp0", "v242-sp0"]),
            (self.local, "project/duct/later", ["windows", "v251-sp0"]),
        ):
            card(folder, cid, applies_to=applicability, kind="pitfall", error_code="MEASUREMENT")
        scope = dict(project_dir=str(self.project))
        for mode, args in (("l0", {}), ("pitfalls", dict(error_code="MEASUREMENT", top_k=8)),
                           *(("l1", dict(ranking=r, query="sampling rings")) for r in ("hybrid", "lexical", "vector"))):
            with self.subTest(mode=mode, args=args):
                self.assertCountEqual([r["id"] for r in self.items(mode, **scope, **args)], [PUBLIC, PERSONAL, LOCAL])
        self.assertEqual(self.query("l2", card_id="project/duct/later", **scope)["error_code"], "card_not_found")

    def test_inactive_override_does_not_hide_current_incident_guidance(self):
        topic = "omp-public/heuristics/residual-stagnation-diagnosis"
        card(self.public, topic, stage=["L3"])
        card(self.user, PERSONAL, stage=["L3"], overrides=topic, base_version=1,
             rationale="Different release", applies_to=["fluent-251-sp0-host"])
        card(self.user, "user/irrelevant", kind="pitfall", stage=["L3"],
             error_code="MONITOR", applies_to=["v242-sp05"])
        advice = incident_advice(None, "stagnation", root=self.public, error_code="MONITOR")
        self.assertEqual([row["id"] for row in advice["items"]], [topic])
        self.assertEqual(self.query("l2", card_id=topic)["card"]["id"], topic)

    def test_same_slug_does_not_share_project_body_between_workspaces(self):
        other = Path(init_project(self.workspace / "separate", "duct")["project_dir"])
        card(self.local, LOCAL, body="West station")
        card(other / "memory", LOCAL, body="East station")
        for project, expected in ((self.project, "West station"), (other, "East station"), (self.project, "West station")):
            result = self.query("l2", card_id=LOCAL, project_dir=str(project))
            self.assertEqual(result["card"]["body"], expected)

    def test_cli_overlay_cannot_merge_unrelated_project_namespaces(self):
        card(self.local, LOCAL)
        card(self.local, "project/archive/foreign")
        code, payload = self.index("--project-overlay", self.local)
        self.assertNotEqual(code, 0, payload)
        self.assertTrue(payload.get("error_code"))

    def test_cli_overlay_keeps_configured_user_layer(self):
        card(self.user, PERSONAL, version=7)
        card(self.local, LOCAL, overrides=PERSONAL, base_version=7, rationale="Offset ports")
        code, payload = self.index("--project-overlay", self.local, "--project-slug", "duct")
        self.assertEqual(code, 0, payload)
        self.assertEqual([r["id"] for r in payload], [LOCAL])

    def test_project_prefix_does_not_validate_a_malformed_namespace(self):
        card(self.local, "project/duct/../archive/foreign")
        result = self.query("l0", project_dir=str(self.project))
        self.assertEqual(result["status"], "error", result)
        self.assertTrue(result.get("error_code"))
        self.assertNotIn("items", result)
