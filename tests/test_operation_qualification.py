"""An applied setting never qualifies another operation or an entire solution."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from omp_platform.store import RunStore
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.operation_qualification import _keys, _replay
from pyfluent_mcp_compat.profile import capability_matrix


class TestOperationQualification(unittest.TestCase):
    def setUp(self):
        demo = Path(__file__).parents[1] / 'demo/aero-compressible-transient/08-external-compressible-flow'
        self.spec, _ = normalize_project(json.loads((demo / 'spec_dbns_sa_fmg.json').read_bytes()))
        self.obs = {'solver': 'density-based-implicit', 'farfield.mach_number': 0.8}
        for role, bc in self.spec['boundaries'].items():
            self.obs[self.spec['bindings'][role]['zone'] + '.kind'] = bc['kind']
        self.audit = {'phase': 'final_reload', 'observed_setup': self.obs}
        self.receipt = {'methods': {'settings_audit': [self.audit]}}
        self.check = {'verdict': 'FAIL', 'balance': {'overall_verdict': 'FAIL'}, 'ports': {'farfield': {'matches': False}}}

    def _supply_far_field(self):
        from omp_platform.tx.far_field import far_field_mass_flux

        bc = self.spec["boundaries"]["farfield"]
        for key in ("temperature_k", "gauge_pressure_pa", "viscosity_ratio", "flow_direction"):
            self.obs["farfield." + key] = bc[key]
        self.obs.update({"energy": True, "density_law": "ideal-gas",
                         "farfield.turbulence": "Turbulent Viscosity Ratio"})
        self.check["ports"]["farfield"].update(incoming_kg_s=1., outgoing_kg_s=1., net_kg_s=0.)
        self.receipt["fluxes"] = {"farfield": {"mass_flow_kg_s": 0.}}
        self.check["balance"]["reference_mass_flux_kg_s"] = far_field_mass_flux(self.spec)

    def test_each_freestream_input_required(self):
        self._supply_far_field()
        for key in ("energy", "density_law", "farfield.temperature_k", "farfield.gauge_pressure_pa",
                    "farfield.viscosity_ratio", "farfield.turbulence", "farfield.flow_direction"):
            with self.subTest(key=key):
                value = self.obs.pop(key)
                self.assertNotIn("boundary_pressure_far_field", _keys(self.spec, self.receipt, self.check))
                self.obs[key] = value
        direction = self.obs.pop("farfield.flow_direction")
        self.obs.update({f"farfield.flow_direction_{i}": v for i, v in enumerate(direction)})
        self.assertIn("boundary_pressure_far_field", _keys(self.spec, self.receipt, self.check))
        for changed in ({"farfield.flow_direction": direction}, {"farfield.flow_direction_0": -direction[0]},
                        {"farfield.flow_direction_2": 0.}, {"farfield.turbulence": "Intensity and Viscosity Ratio"},
                        {"farfield.gauge_pressure_pa": False}, {"farfield.temperature_k": float("inf")}):
            audit = dict(self.audit, observed_setup=self.obs | changed)
            keys = _keys(self.spec, {"methods": {"settings_audit": [audit]}}, self.check)
            self.assertNotIn("boundary_pressure_far_field", keys)

    def test_reference_and_all_surface_integrals_must_match(self):
        self._supply_far_field()
        self.check["balance"]["overall_verdict"] = "EVIDENCE-COMPLETE"
        port = self.check["ports"]["farfield"]
        port["matches"] = True
        good = self.check["balance"]["reference_mass_flux_kg_s"]
        key = "far_field_flux_audit"
        self.assertIn(key, _keys(self.spec, self.receipt, self.check))
        for ref in (None, False, 0., float("nan"), 2 * good):
            self.check["balance"]["reference_mass_flux_kg_s"] = ref
            self.assertNotIn(key, _keys(self.spec, self.receipt, self.check))
        self.check["balance"]["reference_mass_flux_kg_s"] = good
        for wrong in ({"other": port}, {"other": port, "farfield": port}, {"farfield": {"matches": True}},
                      {"farfield": dict(port, incoming_kg_s=-1.)}, {"farfield": dict(port, net_kg_s=float("nan"))},
                      {"farfield": dict(port, outgoing_kg_s=.5)}):
            self.assertNotIn(key, _keys(self.spec, self.receipt, dict(self.check, ports=wrong)))
        self.receipt["fluxes"]["farfield"]["mass_flow_kg_s"] = 1.e-5
        self.assertNotIn(key, _keys(self.spec, self.receipt, self.check))

    def test_split_far_field_needs_both_zones_and_correct_turbulence_method(self):
        self._supply_far_field()
        bc = self.spec["boundaries"]["farfield"]
        self.spec["physics"]["turbulence"] = "sst-k-omega"
        bc["turbulence_intensity"] = .05
        self.obs.update({"farfield.turbulence": "Intensity and Viscosity Ratio",
                         "farfield.turbulence_intensity": .05})
        self.spec["boundaries"]["second"] = dict(bc)
        self.spec["bindings"]["second"] = {"zone": "other"}
        self.obs.update({k.replace("farfield.", "other."): v for k, v in self.obs.items()
                         if k.startswith("farfield.")})
        self.check["ports"]["farfield"]["matches"] = True
        self.check["balance"]["overall_verdict"] = "EVIDENCE-COMPLETE"
        keys = _keys(self.spec, self.receipt, self.check)
        self.assertIn("boundary_pressure_far_field", keys)
        self.assertNotIn("far_field_flux_audit", keys)
        self.obs["other.turbulence"] = "Intensity and Hydraulic Diameter"
        self.assertNotIn("boundary_pressure_far_field", _keys(self.spec, self.receipt, self.check))

    def test_only_cold_replay_can_publish_the_new_far_field_contract(self):
        from pyfluent_mcp_compat.operation_qualification import FAR_FIELD_CONTRACT, qualify_operations
        profile = dict(profile_sha256="pin", build_id="test", pyfluent_version="test",
                       operation_evidence={"reason": "binding_matched"}, verdict="EVIDENCE-COMPLETE")
        result = dict(dimension=2, approval_method="oob-tty",
                      operations=["boundary_pressure_far_field", "far_field_flux_audit", "solver_density_based"])
        with tempfile.TemporaryDirectory() as tmp, patch(
                "pyfluent_mcp_compat.profile._profile_inspection", return_value=(profile, {})), patch(
                "pyfluent_mcp_compat.operation_qualification._replay", return_value=result):
            root = Path(tmp)
            lock = root / "profile-lock.json"
            out = root / "operation-evidence.json"
            qualify_operations(lock, [root / "run"])
            self.assertFalse(out.exists())
            qualify_operations(lock, [root / "run"], publish=True)
            rows = json.loads(out.read_bytes())["operations"]
            self.assertEqual(len(rows), 3)
            self.assertNotIn("readback_contract", rows[2])
            self.assertTrue(all(r["readback_contract"] == FAR_FIELD_CONTRACT for r in rows[:2]))

    def test_historical_mach_only_receipt_needs_explicit_replay(self):
        from pyfluent_mcp_compat.operation_qualification import FAR_FIELD_CONTRACT
        from omp_platform.tx.capabilities import capability_qualification_status, list_capabilities

        profile = dict(pyfluent_version="test", operation_evidence={"reason": "binding_matched"},
                       verdict="EVIDENCE-COMPLETE", build_id="test")
        for op in ("boundary_pressure_far_field", "far_field_flux_audit"):
            row = dict(operation=op, live_solve=True, readback_verified=True, run_id="legacy", tested_utc="date")
            with patch("pyfluent_mcp_compat.profile._profile_inspection", return_value=(profile, {(2, op): row})):
                for new in (False, True):
                    if new:
                        row["readback_contract"] = FAR_FIELD_CONTRACT
                    results = capability_matrix(Path("profile-lock.json"), dimension=2, mode="solver",
                                                backend_status="available", include_capabilities=True)
                    operations = {o["operation"]: o for o in results["operations"]}
                    caps = capability_qualification_status(list_capabilities(), operation_states=operations,
                                                           dimension=2, mode="solver", backend_status="available")
                    cap, = [c for c in caps if c["qualification_key"] == op]
                    self.assertIs(cap["verified_live"], new)
                    self.assertIs(cap["readback_recheck_required"], not new)

    def test_separate_setup_and_conservation(self):
        self.assertEqual(_keys(self.spec, self.receipt, self.check), ["solver_density_based"])
        self._supply_far_field()
        expected = ['boundary_pressure_far_field', 'density_ideal_gas', 'solver_density_based', 'thermal_energy']
        self.assertEqual(_keys(self.spec, self.receipt, self.check), expected)
        self.check['balance']['overall_verdict'] = 'EVIDENCE-COMPLETE'
        self.assertEqual(_keys(self.spec, self.receipt, self.check), expected)
        self.check['verdict'] = 'UNKNOWN'
        self.check['ports']['farfield']['matches'] = True
        self.assertIn('far_field_flux_audit', _keys(self.spec, self.receipt, self.check))
        self.obs['farfield.mach_number'] = float('nan')
        self.assertEqual(_keys(self.spec, self.receipt, self.check), expected[1:])

    def test_viscous_heating_must_survive_every_stage_and_reload(self):
        self.spec["physics"].update(solver="pressure-based", viscous_heating=True)
        self.obs.update(solver="pressure-based", density_law="ideal-gas", energy=True,
                        energy_options={"viscous_heating": True})
        phases = ["post_model_setup"]
        for i, _ in enumerate(self.spec["solution"]["stages"]):
            phases.extend((f"stage_{i}_start", f"stage_{i}_end"))
        audits = [dict(phase=p, observed_setup=dict(self.obs)) for p in phases] + [self.audit]
        self.receipt["methods"]["settings_audit"] = audits
        keys = _keys(self.spec, self.receipt, self.check)
        self.assertIn("energy_viscous_heating", keys)
        self.assertNotIn("solver_density_based", keys)
        audits[1]["observed_setup"]["energy_options"] = {"viscous_heating": False}
        self.assertNotIn("energy_viscous_heating", _keys(self.spec, self.receipt, self.check))

    def test_missing_reload_or_authorization(self):
        self.audit['phase'] = 'initial'
        with self.assertRaisesRegex(ValueError, 'missing_reloaded_settings'):
            _keys(self.spec, self.receipt, self.check)
        store = Mock()
        store.get_kv.return_value = {'state': 'completed'}
        store.qualification_method.return_value = "oob-cli"
        with self.assertRaisesRegex(ValueError, 'missing_independent'):
            _replay(store, {})
        store.qualification_method.return_value = None
        with self.assertRaisesRegex(ValueError, 'missing_independent'):
            _replay(store, {}, delegated=True)

    def test_dimension_and_discovery_only(self):
        operation = 'solver_density_based'
        row = dict(live_solve=True, readback_verified=True, run_id='solver', tested_utc='2026-01-01')
        profile = dict(pyfluent_version='test', operation_evidence={'reason': 'binding_matched'},
                       verdict='EVIDENCE-COMPLETE', build_id='test')
        with patch('pyfluent_mcp_compat.profile._profile_inspection', return_value=(profile, {(2, operation): row})):
            def read(dim, include=True):
                result = capability_matrix(Path('profile-lock.json'), dimension=dim, mode='solver',
                                           backend_status='available', include_capabilities=include)
                return {op['operation']: op['state'] for op in result['operations']}
            self.assertNotIn(operation, read(2, False))
            self.assertEqual(read(2)[operation], 'verified_live')
            self.assertEqual(read(3)[operation], 'declared_offline')
            self.assertEqual(read(2)['turbulence_spalart_allmaras'], 'declared_offline')

    def test_cli_provenance_does_not_grant_strong_qualification(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / "job")
            store.init_run(decision="exercise recorded grant interval")
            proposal = store.propose_grant(scope="write-approved", allow_actions=["solve", "qualify"])
            grant = store.approve_grant_oob(nonce=proposal["challenge_nonce"], grantor="test-cli")
            job = dict(grant_id=grant["grant_id"], created_utc=grant["activated_utc"], updated_utc=grant["activated_utc"])
            self.assertEqual(store.qualification_method(job), "oob-cli")
            self.assertFalse(store.has_qualification_approval(job))
            self.assertIsNone(store.qualification_method(job, udf=True))
            self.assertIsNone(store.qualification_method(dict(job, created_utc="1970-01-01T00:00:00Z")))

    def test_retry_requires_exact_job_and_terminal_transaction(self):
        store = Mock()
        store.qualification_method.return_value = "oob-cli"
        job = dict(state="completed", job_id="job-a:tx-old", preview_sha256="preview", detail="tx-new")
        store.get_kv.return_value = job
        store.verify_spec_snapshot_integrity.return_value = dict(
            ok=True, anchored=True, spec=self.spec, snapshot_file_sha256="snapshot")
        conditions = {self.spec["bindings"][k]["zone"]: v for k, v in self.spec["boundaries"].items()}
        setup = {k: self.spec.get(k) for k in
                 ("physics", "measurements", "resolved_entity_groups", "reference_values", "named_expressions")}
        setup.update(conditions=conditions, material=self.spec["fluid"])
        request = dict(context=dict(capabilities=dict(mode="solver", dimension=2)), patch={"solve_spec": True},
                       backend="pyfluent-24.2.0", snapshot_sha256="snapshot",
                       compiled_ops=[dict(op_type="configure_flow", params=setup)])
        tx = dict(tx_id="tx-new", idempotency_key=job["job_id"], preview_sha256="preview",
                  request_json=json.dumps(request))
        store.list_transactions.return_value = [tx]
        module = "pyfluent_mcp_compat.operation_qualification"
        with patch(module + ".verified_solution", return_value=({"setup_verified": True}, {"tx_id": "tx-new"})), \
                patch(module + ".evidence_check", return_value=self.check):
            with self.assertRaisesRegex(ValueError, "delegated_qualification_requires_complete"):
                _replay(store, {}, delegated=True)
            for changed in (dict(job_id="job-a"), dict(detail="tx-old")):
                store.get_kv.return_value = dict(job, **changed)
                with self.assertRaisesRegex(ValueError, "different_host_or_solve"):
                    _replay(store, {}, delegated=True)
