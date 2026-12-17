"""Comprehensive unit tests for MCP v2 architecture improvements & innovations."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (ROOT, SCRIPTS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from omp_platform.checks.init_run import init_run
from omp_platform.distill_pitfall import distill_pitfall
from omp_platform.gate_schema import verify_gate_schema
from omp_platform.gci_sensitivity import solve_celik_order_p
from omp_platform.permission_grant import create_grant
from pyfluent_mcp_compat._upstream_bridge import verify_upstream_contracts
from pyfluent_mcp_compat._worker_pool import WarmWorkerPool
from pyfluent_mcp_compat.backend import CompatPyFluentBackend
from pyfluent_mcp_compat.catalog import install_api_help_patch, resolve_help_cache_dir
from pyfluent_mcp_compat.server import CompatSolveMCP
from pyfluent_mcp_compat.tool_transaction import (
    ApprovedTransactionRequest,
    execute_approved_transaction,
)
from pyfluent_mcp_compat.toolkit_server import create_toolkit_server


class _FakeTxBackend:
    """In-memory mock backend for testing transactional commit & auto-rollback."""

    def __init__(self, *, fail_patch: bool = False, diverge: bool = False, inject_nan: bool = False) -> None:
        self.fail_patch = fail_patch
        self.diverge = diverge
        self.inject_nan = inject_nan
        self.rolled_back = False
        self.checkpointed = False
        self.iter_count = 10
        self.state = {"solution.methods": "old"}

    def _actual_iteration(self) -> int:
        return self.iter_count

    async def get_state(self, paths=None) -> dict:
        return {path: self.state.get(path) for path in (paths or [])}

    async def validate_code(self, code: str) -> SimpleNamespace:
        if "import sys" in code:
            return SimpleNamespace(status="error", error_code="forbidden_import", message="forbidden_import: sys")
        return SimpleNamespace(status="ok", error_code=None, message="parse_ok")

    async def resilient_control(self, *, action: str, name: str | None = None) -> dict:
        if action == "checkpoint":
            if not name:
                return {"status": "error", "error_code": "invalid_arguments", "message": "checkpoint requires name"}
            self.checkpointed = True
            return {
                "status": "ok",
                "action": "checkpoint",
                "checkpoint": {
                    "name": name,
                    "path": f".evidence/checkpoints/{name}.cas.h5",
                    "include_data": True,
                    "journal_seq": 1,
                },
            }
        if action == "rollback":
            self.rolled_back = True
            return {"status": "ok", "action": "rollback", "restored": True}
        return {"status": "error"}

    async def run_code(self, code: str) -> SimpleNamespace:
        if "iterate(" in code:
            self.iter_count += 5
            return SimpleNamespace(status="ok", stdout="iterated", stderr="")
        if self.fail_patch:
            return SimpleNamespace(status="error", stdout="", stderr="simulated patch failure")
        self.state["solution.methods"] = "new"
        return SimpleNamespace(status="ok", stdout="applied", stderr="")

    async def get_monitors(self, *, monitor_sets=None) -> dict:
        if self.inject_nan:
            return {
                "status": "ok",
                "monitor_sets": {"residual": {"tail": [1e-3, float("nan")], "non_finite_count": 1}},
            }
        if self.diverge:
            return {
                "status": "ok",
                "monitor_sets": {
                    "residual": {
                        "series": {
                            "continuity": [1e-4, 5e-4, 2e-3, 1e-2, 5e-2, 2e-1, 1.0, 5.0, 20.0, 100.0]
                        }
                    }
                },
            }
        return {
            "status": "ok",
            "monitor_sets": {
                "residual": {
                    "series": {"continuity": [1e-3, 8e-4, 6e-4, 4e-4, 2e-4, 1e-4]}
                }
            },
        }


class _ProgressCollector:
    def __init__(self) -> None:
        self.events: list[tuple[float, float, str]] = []

    async def report_progress(self, *, progress: float, total: float, message: str = "") -> None:
        self.events.append((progress, total, message))


class TestMcpV2Sync(unittest.TestCase):
    def test_upstream_contracts_and_help_cache_dir(self) -> None:
        report = verify_upstream_contracts()
        self.assertTrue(report["ok"], msg=f"upstream contract failure: {report}")
        self.assertTrue(install_api_help_patch())
        cache = resolve_help_cache_dir()
        self.assertTrue(cache.is_dir())

    def test_backend_mixin_decomposition(self) -> None:
        for method in (
            "settings_outline",
            "set_exposure_level",
            "get_field_data",
            "compute_field_reduction",
            "get_monitors",
            "interrupt_solver",
            "capture_snapshot",
            "apply_snapshot",
            "journal_control",
            "resilient_control",
            "meshing_status",
            "switch_to_solver",
            "describe_parametric_study",
        ):
            self.assertTrue(hasattr(CompatPyFluentBackend, method), msg=f"missing method {method}")

    def test_celik_order_p_shared_kernel(self) -> None:
        # Ideal 2nd-order convergence: phi(h) = 10 + h^2, r = 2 => p = 2.0
        p, ok = solve_celik_order_p(e21=3.0, e32=12.0, r21=2.0, r32=2.0)
        self.assertTrue(ok)
        self.assertAlmostEqual(p, 2.0, places=5)

    def test_declarative_gate_schema_matches_skill(self) -> None:
        res = verify_gate_schema()
        self.assertTrue(res["ok"], msg=f"gate schema mismatch: {res}")
        self.assertGreaterEqual(res["gate_count"], 5)

    def test_distill_pitfall_dry_run_and_persist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cat = Path(td) / "pitfalls.json"
            cat.write_text("[]", encoding="utf-8")
            preview = distill_pitfall(
                title="Test URF instability",
                symptom="continuity spikes after switching to 2nd order",
                root_cause="high momentum URF with skewed cells",
                fix="lower momentum URF to 0.3 for 50 iterations",
                catalog_path=str(cat),
                dry_run=True,
            )
            self.assertEqual(preview["action"], "preview")
            self.assertEqual(json.loads(cat.read_text(encoding="utf-8")), [])

            saved = distill_pitfall(
                title="Test URF instability",
                symptom="continuity spikes after switching to 2nd order",
                root_cause="high momentum URF with skewed cells",
                fix="lower momentum URF to 0.3 for 50 iterations",
                catalog_path=str(cat),
                dry_run=False,
            )
            self.assertEqual(saved["action"], "persisted")
            self.assertEqual(saved["entry"]["id"], "PF-001")
            dup = distill_pitfall(
                title="Test URF instability",
                symptom="x",
                root_cause="y",
                fix="z",
                catalog_path=str(cat),
                dry_run=False,
            )
            self.assertEqual(dup["action"], "duplicate_skipped")

    def test_warm_worker_pool_reuse_and_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_file = Path(td) / "plot_runner.py"
            worker_file.write_text(
                "def run_plot_job(params):\n"
                "    return {'ok': True, 'echo': params.get('v')}\n",
                encoding="utf-8",
            )
            pool = WarmWorkerPool()
            try:
                p1, used1 = pool.call(
                    interpreter=Path(sys.executable),
                    worker_file=worker_file,
                    params={"v": 42},
                    timeout=20.0,
                    env={"PYTHONUTF8": "1"},
                )
                p2, used2 = pool.call(
                    interpreter=Path(sys.executable),
                    worker_file=worker_file,
                    params={"v": 99},
                    timeout=20.0,
                    env={"PYTHONUTF8": "1"},
                )
                self.assertTrue(used1 and used2)
                self.assertEqual(p1["echo"], 42)
                self.assertEqual(p2["echo"], 99)
                self.assertEqual(p1["_warm_worker_calls"], 1)
                self.assertEqual(p2["_warm_worker_calls"], 2)
            finally:
                pool.shutdown_all()
            self.assertEqual(pool.stats()["active_workers"], [])


class TestMcpV2Async(unittest.IsolatedAsyncioTestCase):
    async def test_workflow_phase_toolsets_and_resources(self) -> None:
        server = CompatSolveMCP()
        all_tools = {t.name for t in await server.list_tools()}
        self.assertIn("run_code", all_tools)
        self.assertIn("apply_cfd_transaction", all_tools)
        self.assertIn("set_workflow_phase", all_tools)

        await server.call_tool("set_workflow_phase", {"phase": "audit"})
        audit_tools = {t.name for t in await server.list_tools()}
        self.assertNotIn("run_code", audit_tools)
        self.assertNotIn("apply_cfd_transaction", audit_tools)
        self.assertIn("cfd_audit_run", audit_tools)

        await server.call_tool("set_workflow_phase", {"phase": "all"})
        restored = {t.name for t in await server.list_tools()}
        self.assertEqual(restored, all_tools)

        resources = {str(r.uri) for r in await server.list_resources()}
        self.assertIn("fluent://workflow/phase", resources)
        self.assertIn("fluent://pitfalls/catalog", resources)
        self.assertIn("fluent://session/monitors/tail", resources)

    async def test_toolkit_server_surface(self) -> None:
        tk = create_toolkit_server()
        tool_names = {t.name for t in await tk.list_tools()}
        self.assertIn("cfd_preflight", tool_names)
        self.assertIn("cfd_audit_run", tool_names)
        self.assertIn("cfd_audit_figure", tool_names)
        self.assertIn("distill_pitfall", tool_names)
        self.assertIn("compose_publication_figure", tool_names)
        self.assertNotIn("run_code", tool_names)

    async def test_transaction_commit_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="post-only", decision="transaction commit test")
            create_grant(run_dir, grantor="transaction-test-human", scope="write-approved")

            def args(**overrides):
                base = {
                    "run_dir": str(run_dir),
                    "step_id": "validate_setup",
                    "capability": "fluent-write",
                    "patch_code": "x = 1",
                    "idempotency_key": "v2-transaction",
                    "expected_readback": {"solution.methods": "new"},
                    "verification_probe": {"monitor_sets": ["residual"]},
                }
                base.update(overrides)
                return base

            # 1. Validation abort
            b_val = _FakeTxBackend()
            r_val = (
                await execute_approved_transaction(
                    ApprovedTransactionRequest(
                        backend=b_val,
                        **args(patch_code="import sys\n", idempotency_key="v2-validation"),
                    )
                )
            ).payload
            self.assertEqual(r_val["transaction_status"], "aborted_validation")
            self.assertFalse(b_val.checkpointed)

            # 2. Happy path commit + progress streaming
            b_ok = _FakeTxBackend()
            prog = _ProgressCollector()
            r_ok = (
                await execute_approved_transaction(
                    ApprovedTransactionRequest(
                        backend=b_ok,
                        **args(verify_iters=5, idempotency_key="v2-commit"),
                        ctx=prog,
                    )
                )
            ).payload
            self.assertEqual(r_ok["status"], "ok")
            self.assertEqual(r_ok["transaction_status"], "committed")
            self.assertTrue(b_ok.checkpointed)
            self.assertFalse(b_ok.rolled_back)
            self.assertGreaterEqual(len(prog.events), 4)

            # 3. Auto-rollback on NaN
            b_nan = _FakeTxBackend(inject_nan=True)
            r_nan = (
                await execute_approved_transaction(
                    ApprovedTransactionRequest(
                        backend=b_nan, **args(verify_iters=5, idempotency_key="v2-nan")
                    )
                )
            ).payload
            self.assertEqual(r_nan["transaction_status"], "rolled_back")
            self.assertTrue(b_nan.rolled_back)

            # 4. Auto-rollback on divergence
            b_div = _FakeTxBackend(diverge=True)
            r_div = (
                await execute_approved_transaction(
                    ApprovedTransactionRequest(
                        backend=b_div, **args(verify_iters=5, idempotency_key="v2-diverge")
                    )
                )
            ).payload
            self.assertEqual(r_div["transaction_status"], "rolled_back")
            self.assertTrue(b_div.rolled_back)


if __name__ == "__main__":
    unittest.main()
