import unittest
from pyfluent_mcp_compat.capabilities import capability_matrix, ALLOWED_STATUSES, statuses_from_probe

PASS_RADIATION = {
    "allowed": ["none", "p1", "s2s"],
    "before": "none",
    "apply": {"validate": "ok", "status": "ok", "error": None},
    "after": "p1",
    "reverted": "none",
    "revert_status": {"status": "ok"},
}
PASS_ROTATING = {
    "before": False,
    "apply": {"status": "ok", "error": None},
    "after": True,
    "revert": {"status": "ok"},
    "reverted": False,
}
PASS_SPECIES = {
    "allowed": ["off", "species-transport"],
    "before": "off",
    "target": "species-transport",
    "apply": {"status": "ok", "error": None},
    "after": "species-transport",
    "revert": {"status": "ok", "error": None},
    "reverted": "off",
    "material_before": "water-liquid",
    "material_after": "water-liquid",
}
PASS_PARAMETRIC = {"initialize": {"status": "ok", "error": None}, "study_names": ["Study 1"]}


class CapabilityMatrixTests(unittest.TestCase):
    def test_matrix_separates_compatibility_from_physical_qualification(self):
        matrix = capability_matrix({"basic-solve": "PASS", "transient": "PASS", "meshing": "PASS"})
        self.assertEqual(matrix["basic-solve"]["scope"], "runtime compatibility")
        self.assertEqual(matrix["transient"]["scope"], "branch smoke")
        self.assertEqual(matrix["physical-qualification"]["status"], "UNKNOWN")

    def test_every_declared_branch_is_present(self):
        matrix = capability_matrix({})
        for name in ("species", "radiation", "multiphase", "rotating-zone", "parametric-study"):
            self.assertIn(name, matrix)
            self.assertEqual(matrix[name]["status"], "UNKNOWN")

    def test_interface_verified_is_distinct_from_enabled(self):
        matrix = capability_matrix({"species": "INTERFACE-VERIFIED", "radiation": "PASS"})
        self.assertEqual(matrix["species"]["status"], "INTERFACE-VERIFIED")
        self.assertEqual(matrix["radiation"]["status"], "PASS")
        self.assertIn("INTERFACE-VERIFIED", ALLOWED_STATUSES)

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(ValueError):
            capability_matrix({"radiation": "MAYBE"})

    def test_evidence_is_carried_per_branch(self):
        matrix = capability_matrix({"radiation": {"status": "PASS", "evidence": {"model": "p1"}}})
        self.assertEqual(matrix["radiation"]["evidence"], {"model": "p1"})


class ProbeDerivationTests(unittest.TestCase):
    def test_portable_branches_pass_only_when_readback_and_revert_match(self):
        statuses = statuses_from_probe(
            {
                "radiation": PASS_RADIATION,
                "rotating-zone": PASS_ROTATING,
                "species": PASS_SPECIES,
                "parametric-study": PASS_PARAMETRIC,
                "multiphase": {"allowed": ["off", "mixture", "eulerian"]},
            }
        )
        for branch in ("radiation", "rotating-zone", "species", "parametric-study"):
            self.assertEqual(statuses[branch]["status"], "PASS", branch)
        self.assertEqual(statuses["multiphase"]["status"], "INTERFACE-VERIFIED")

    def test_failed_revert_is_not_a_pass(self):
        broken = dict(PASS_RADIATION, reverted="p1")
        self.assertEqual(statuses_from_probe({"radiation": broken})["radiation"]["status"], "FAIL")

    def test_readback_mismatch_is_not_a_pass(self):
        broken = dict(PASS_ROTATING, after=False)
        self.assertEqual(statuses_from_probe({"rotating-zone": broken})["rotating-zone"]["status"], "FAIL")

    def test_apply_error_is_fail_not_unknown(self):
        broken = dict(PASS_SPECIES, apply={"status": "error", "error": "execution_error"})
        self.assertEqual(statuses_from_probe({"species": broken})["species"]["status"], "FAIL")

    def test_species_material_side_effect_is_flagged_not_hidden(self):
        drifted = dict(PASS_SPECIES, material_after="air")
        out = statuses_from_probe({"species": drifted})["species"]
        self.assertEqual(out["status"], "PASS-SIDE-EFFECT")
        self.assertEqual(out["evidence"]["material_after"], "air")
        self.assertIn("reload", out["evidence"]["reason"])

    def test_multiphase_pass_requires_enable_readback_and_reload_recovery(self):
        ok = {
            "allowed": ["none", "vof"],
            "before": "none",
            "apply": {"status": "ok", "error": None},
            "after": "vof",
            "reload": {"status": "ok", "error": None},
            "reloaded": "none",
        }
        self.assertEqual(statuses_from_probe({"multiphase": ok})["multiphase"]["status"], "PASS")
        broken = dict(ok, reloaded="vof")
        self.assertEqual(statuses_from_probe({"multiphase": broken})["multiphase"]["status"], "FAIL")

    def test_missing_branch_stays_unknown(self):
        self.assertEqual(statuses_from_probe({})["radiation"]["status"], "UNKNOWN")


class MatrixMergeTests(unittest.TestCase):
    def test_derived_branches_overwrite_only_their_own_entries(self):
        from pyfluent_mcp_compat.capabilities import merge_matrix

        base = {"capabilities": {"basic-solve": {"status": "PASS", "scope": "runtime compatibility"}}}
        merged = merge_matrix(base, {"radiation": {"status": "PASS", "evidence": {"model": "p1"}}})
        self.assertEqual(merged["capabilities"]["basic-solve"]["status"], "PASS")
        self.assertEqual(merged["capabilities"]["radiation"]["status"], "PASS")
        self.assertEqual(merged["capabilities"]["radiation"]["scope"], "branch smoke")
