"""End-to-end tests for v6 numerical upgrades, BM25 memory, tamper-evident event chain, and FVM physics surrogate."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from omp_platform.convergence.diagnostics import TrendWindow
from omp_platform.memory.retrieval import BM25Index
from omp_platform.memory.store import MemoryCard
from omp_platform.meshing.refinement import compute_bl_first_height_update
from omp_platform.physics.scales import compute_gci
from omp_platform.recovery import RecoveryConfig, RecoveryStateMachine
from omp_platform.store import RunStore, verify_event_chain


class Mini1DFVMConductionSolver:
    """Zero-license 1D finite-volume steady conduction-source solver (-k d2T/dx2 = q) with SOR relaxation."""

    def __init__(self, n_cells: int, *, length_m: float = 1.0, k: float = 10.0, q: float = 1000.0, t_left: float = 300.0, t_right: float = 320.0) -> None:
        self.n = int(n_cells)
        self.L = float(length_m)
        self.dx = self.L / self.n
        self.k = float(k)
        self.q = float(q)
        self.t_left = float(t_left)
        self.t_right = float(t_right)
        self.T = np.full(self.n, 0.5 * (self.t_left + self.t_right), dtype=np.float64)
        self.iteration = 0

    def residual_l2(self) -> float:
        a = self.k / self.dx
        res = np.zeros(self.n, dtype=np.float64)
        for i in range(self.n):
            x_i = (i + 0.5) * self.dx
            q_i = self.q * float(np.sin(np.pi * x_i / self.L))
            a_w = 2.0 * a if i == 0 else a
            a_e = 2.0 * a if i == self.n - 1 else a
            t_w = self.t_left if i == 0 else self.T[i - 1]
            t_e = self.t_right if i == self.n - 1 else self.T[i + 1]
            rhs = a_w * t_w + a_e * t_e + q_i * self.dx
            res[i] = abs((a_w + a_e) * self.T[i] - rhs)
        scale = max(abs(self.q * self.L), 1.0)
        return float(np.sqrt(np.mean(res**2)) / scale)

    def step(self, omega: float, n_iter: int = 1) -> float:
        a = self.k / self.dx
        for _ in range(n_iter):
            for i in range(self.n):
                x_i = (i + 0.5) * self.dx
                q_i = self.q * float(np.sin(np.pi * x_i / self.L))
                a_w = 2.0 * a if i == 0 else a
                a_e = 2.0 * a if i == self.n - 1 else a
                t_w = self.t_left if i == 0 else self.T[i - 1]
                t_e = self.t_right if i == self.n - 1 else self.T[i + 1]
                t_gs = (a_w * t_w + a_e * t_e + q_i * self.dx) / (a_w + a_e)
                self.T[i] = (1.0 - omega) * self.T[i] + omega * t_gs
            self.iteration += 1
        return self.residual_l2()

    def left_wall_heat_flux_w_m2(self) -> float:
        return -self.k * (self.T[0] - self.t_left) / (0.5 * self.dx)


class V6NumericalAndAuditTests(unittest.TestCase):
    def test_log_space_sawtooth_divergence_detected(self) -> None:
        tw = TrendWindow({"window": 3, "min_span_iterations": 5, "stagnation_drop": 0.02})
        # Sawtooth exponential growth: not strictly monotonic, but grows >10x overall
        sawtooth = [2.0, 1.8, 8.0, 6.5, 25.0, 21.0, 90.0]
        last = None
        for i, val in enumerate(sawtooth, start=1):
            last = tw.observe(i, {"energy": val}, {"t_max": 350.0})
        self.assertIsNotNone(last)
        self.assertIn("divergence", last["signals"])
        self.assertGreater(last["evidence"]["divergence"]["residual:energy"]["log10_gain"], 1.0)

    def test_vector_recovery_state_machine_and_checkpoint_rollback_binding(self) -> None:
        sm = RecoveryStateMachine(RecoveryConfig(max_attempts=3, max_consecutive_worsening=1, worsening_factor=1.05))
        d1 = sm.evaluate(
            symptom="oscillation",
            current_residual=1e-2,
            equation_residuals={"momentum": 1e-2, "energy": 1e-4},
            checkpoint_ref="ckpt-step-100",
            proposed_changes={"urf_momentum": 0.5},
        )
        self.assertEqual(d1.action, "apply_single_variable_recovery")
        self.assertEqual(sm.best_checkpoint_ref, "ckpt-step-100")

        # Scalar momentum improves (5e-3), but energy worsens 10x (1e-3) -> must halt and cite ckpt-step-100
        d2 = sm.evaluate(
            symptom="oscillation",
            current_residual=5e-3,
            equation_residuals={"momentum": 5e-3, "energy": 1e-3},
            checkpoint_ref="ckpt-step-150",
            proposed_changes={"urf_momentum": 0.3},
        )
        self.assertEqual(d2.action, "halt_residual_worsening")
        self.assertIn("energy", d2.details["worsened_equations"])
        self.assertEqual(d2.details["rollback_checkpoint_ref"], "ckpt-step-100")

        # Round-trip serialization preserves vector residuals and checkpoint ref
        restored = RecoveryStateMachine.from_dict(sm.to_dict())
        self.assertEqual(restored.best_residuals, sm.best_residuals)
        self.assertEqual(restored.best_checkpoint_ref, "ckpt-step-100")

    def test_bl_first_height_update_clamping_and_keep_band(self) -> None:
        keep = compute_bl_first_height_update(current_first_height_m=1e-4, measured_yplus_p95=1.1, target_yplus=1.0)
        self.assertEqual(keep["action"], "keep")
        self.assertEqual(keep["new_first_height_m"], 1e-4)

        refine = compute_bl_first_height_update(current_first_height_m=1e-3, measured_yplus_p95=10.0, target_yplus=1.0)
        self.assertEqual(refine["action"], "refine")
        self.assertTrue(refine["clamped"])
        self.assertAlmostEqual(refine["new_first_height_m"], 4e-4, places=12)

    def test_bm25_suppresses_generic_high_df_noise(self) -> None:
        cards = [
            MemoryCard(
                id="c1",
                title="Fluent mesh residual basics",
                kind="concept",
                stage=("solve",),
                applies_to=("steady",),
                source_path="memory/c1.md",
                layer="canonical",
                summary="General fluent mesh residual overview",
                body="fluent mesh residual solver setup",
                tags=("fluent", "mesh", "residual"),
            ),
            MemoryCard(
                id="c2",
                title="Fluent nonconformal thermal contact resistance",
                kind="pitfall",
                stage=("solve",),
                applies_to=("regional",),
                source_path="memory/c2.md",
                layer="canonical",
                summary="Contact resistance jump error on nonconformal sliding interface",
                body="fluent mesh residual nonconformal contact_resistance_m2_k_w shadow_zone",
                tags=("fluent", "nonconformal", "thermal-contact"),
            ),
            MemoryCard(
                id="c3",
                title="Fluent mesh quality skewness",
                kind="concept",
                stage=("mesh",),
                applies_to=("steady",),
                source_path="memory/c3.md",
                layer="canonical",
                summary="Fluent mesh skewness and orthogonal quality",
                body="fluent mesh residual skewness",
                tags=("fluent", "mesh"),
            ),
        ]
        idx = BM25Index(cards)
        s1 = idx.score("fluent mesh nonconformal contact_resistance_m2_k_w", "c1")
        s2 = idx.score("fluent mesh nonconformal contact_resistance_m2_k_w", "c2")
        self.assertGreater(s2, s1 * 2.0)

    def test_tamper_evident_event_chain_detects_offline_modification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-chain"
            store = RunStore(run_dir)
            store.init_run(decision="hash chain test", run_id="chain-1")
            store.propose_grant(scope="write-approved", allow_actions=["solve"])
            events_path = run_dir / ".evidence" / "events.jsonl"
            ok = verify_event_chain(events_path)
            self.assertTrue(ok["ok"])
            self.assertGreaterEqual(ok["count"], 2)
            run_doc = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run_doc["events_head_sha256"], ok["head_sha256"])

            # Truncating the trailing event must be caught when verified against anchored head
            lines = events_path.read_text(encoding="utf-8").splitlines()
            events_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            trunc = verify_event_chain(events_path, expected_head_sha256=run_doc["events_head_sha256"])
            self.assertFalse(trunc["ok"])
            self.assertEqual(trunc["reason"], "head_hash_mismatch")

            # Tamper with line 1 action field offline -> chain must fail closed
            row0 = json.loads(lines[0])
            row0["action"] = "forged_action"
            lines[0] = json.dumps(row0, ensure_ascii=False)
            events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            bad = verify_event_chain(events_path)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["reason"], "event_hash_mismatch")

    def test_end_to_end_fvm_surrogate_divergence_recovery_and_gci(self) -> None:
        # 1. Over-relaxation omega=2.25 triggers real divergence -> TrendWindow detects it
        solver = Mini1DFVMConductionSolver(n_cells=12)
        ckpt_T = solver.T.copy()
        tw = TrendWindow({"window": 3, "min_span_iterations": 5, "stagnation_drop": 0.02})
        diag = None
        for step_idx in range(1, 20):
            r = solver.step(omega=2.25, n_iter=2)
            diag = tw.observe(step_idx, {"energy": r / 1e-6}, {"q_wall": solver.left_wall_heat_flux_w_m2()})
            if "divergence" in diag["signals"]:
                break
        self.assertIsNotNone(diag)
        self.assertIn("divergence", diag["signals"])

        # 2. RecoveryStateMachine authorizes single-variable URF reduction and restores checkpoint
        sm = RecoveryStateMachine(RecoveryConfig(max_attempts=3))
        dec = sm.evaluate(
            symptom="divergence",
            current_residual=1.0,
            checkpoint_ref="ckpt-init",
            proposed_changes={"omega": 1.4},
        )
        self.assertEqual(dec.action, "apply_single_variable_recovery")
        solver.T = ckpt_T.copy()
        final_res = solver.step(omega=1.4, n_iter=300)
        self.assertLess(final_res, 1e-8)

        # 3. Three-mesh systematic refinement (N=16, 32, 64) on the classic 1D fin heat-conduction equation
        # (-k d2T/dx2 + m^2 (T - T_inf) = 0, 2nd-order central) approaches p -> 2.0 strictly from below.
        mid_temps = []
        for n in (16, 32, 64):
            dx = 1.0 / n
            k = 10.0
            m2 = 40.0
            t_inf = 300.0
            m = n - 1
            A = np.zeros((m, m), dtype=np.float64)
            b = np.full(m, m2 * t_inf, dtype=np.float64)
            inv_dx2 = k / (dx * dx)
            for i in range(m):
                A[i, i] = 2.0 * inv_dx2 + m2
                if i == 0:
                    b[i] += inv_dx2 * 380.0
                else:
                    A[i, i - 1] = -inv_dx2
                if i == m - 1:
                    b[i] += inv_dx2 * 320.0
                else:
                    A[i, i + 1] = -inv_dx2
            T_int = np.linalg.solve(A, b)
            mid_temps.append(float(T_int[m // 2]))
        gci = compute_gci(mid_temps[0], mid_temps[1], mid_temps[2], 2.0, 2.0)
        self.assertEqual(gci["verdict"], "EVIDENCE-COMPLETE", gci)
        self.assertTrue(1.9 <= gci["apparent_order_p"] <= 2.0, gci)
        self.assertLess(gci["gci_fine_pct"], 0.1)


if __name__ == "__main__":
    unittest.main()
