import json
import tempfile
import unittest
from pathlib import Path

from pyfluent_mcp_compat.profile import verify_profile


class ProfileVerificationTests(unittest.TestCase):
    def _profile(self, root: Path):
        (root / "v242/solver").mkdir(parents=True)
        (root / "api_tree").mkdir()
        (root / "v242/solver/settings.py").write_text("settings", encoding="utf-8")
        (root / "api_tree/api_objects.json").write_text('{"api_objects":[]}', encoding="utf-8")
        manifest = {
            "schema_version": 1,
            "profile_id": "test",
            "source": {"product_version":"24.2.0","service_pack":0,"build_id":"10192"},
            "client": {"ansys-fluent-core":"0.43.0","ansys-fluent-mcp":"0.8.0","ansys-api-fluent":"0.7.0"},
            "artifacts": {"settings":"v242/solver/settings.py","catalog":"api_tree/api_objects.json"},
            "verification": {"mcp_empty_session":"PASS","settings_mutation":"PASS"},
            "operating_mode":"experimental-controlled",
            "limitations":["below the official support floor"]
        }
        path=root/'profile-manifest.json'; path.write_text(json.dumps(manifest),encoding='utf-8'); return path

    def test_verified_profile_returns_fingerprints(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); manifest=self._profile(root)
            result=verify_profile(manifest, runtime={"product_version":"24.2.0","service_pack":0,"build_id":"10192"}, packages={"ansys-fluent-core":"0.43.0","ansys-fluent-mcp":"0.8.0","ansys-api-fluent":"0.7.0"})
        self.assertEqual(result["status"],"EVIDENCE-COMPLETE")
        self.assertEqual(result["limitations"],["below the official support floor"])
        self.assertNotIn("PASS", result["status"])
        self.assertEqual(set(result["artifact_hashes"]),{"settings","catalog"})
        self.assertEqual(len(result["profile_fingerprint"]),64)

    def test_artifact_change_marks_profile_stale(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); manifest=self._profile(root)
            baseline=verify_profile(manifest, runtime={"product_version":"24.2.0","service_pack":0,"build_id":"10192"}, packages={"ansys-fluent-core":"0.43.0","ansys-fluent-mcp":"0.8.0","ansys-api-fluent":"0.7.0"})
            data=json.loads(manifest.read_text()); data["fingerprint"]={"profile":baseline["profile_fingerprint"],"artifacts":baseline["artifact_hashes"]}; manifest.write_text(json.dumps(data))
            (root/'v242/solver/settings.py').write_text('changed')
            stale=verify_profile(manifest, runtime={"product_version":"24.2.0","service_pack":0,"build_id":"10192"}, packages={"ansys-fluent-core":"0.43.0","ansys-fluent-mcp":"0.8.0","ansys-api-fluent":"0.7.0"})
        self.assertEqual(stale["status"],"STALE")
        self.assertIn("artifact-hash-mismatch:settings",stale["reasons"])

    def test_runtime_or_package_mismatch_marks_profile_stale(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); manifest=self._profile(root)
            result=verify_profile(manifest, runtime={"product_version":"24.2.0","service_pack":5,"build_id":"10194"}, packages={"ansys-fluent-core":"0.44.0","ansys-fluent-mcp":"0.8.0","ansys-api-fluent":"0.7.0"})
        self.assertEqual(result["status"],"STALE")
        self.assertIn("runtime-mismatch:service_pack",result["reasons"])
        self.assertIn("package-mismatch:ansys-fluent-core",result["reasons"])


_RUNTIME = {"product_version": "24.2.0", "service_pack": 0, "build_id": "10192"}


class ConnectGateTests(unittest.TestCase):
    def _manifest(self, td, *, tamper=False):
        import json
        from pathlib import Path

        root = Path(td)
        art = root / "settings.py"
        art.write_text("x = 1\n", encoding="utf-8")
        doc = {
            "schema_version": 1,
            "profile_id": "t",
            "operating_mode": "experimental-controlled",
            "mutations_allowed": True,
            "source": {"product_version": "24.2.0", "service_pack": 0, "build_id": "10192"},
            "client": {"ansys-fluent-core": "0.43.0"},
            "artifacts": {"settings": "settings.py"},
            "verification": {"x": "PASS"},
        }
        from pyfluent_mcp_compat.profile import verify_profile, runtime_facts

        def fake_runtime(p):
            return {"product_version": "24.2.0", "service_pack": 0, "build_id": "10192"}

        ok = verify_profile(
            root / "m.json" if False else self._write(root, doc),
            runtime=fake_runtime(None),
            packages={"ansys-fluent-core": "0.43.0"},
        )
        doc["fingerprint"] = {"artifacts": ok["artifact_hashes"], "profile": ok["profile_fingerprint"]}
        if tamper:
            doc["fingerprint"]["profile"] = "0" * 64
        return self._write(root, doc)

    @staticmethod
    def _write(root, doc):
        import json
        from pathlib import Path

        path = Path(root) / "manifest.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_matching_profile_does_not_block_connect(self):
        import tempfile
        from pyfluent_mcp_compat.profile import connect_gate

        with tempfile.TemporaryDirectory() as td:
            manifest = self._manifest(td)
            self.assertIsNone(
                connect_gate(manifest, ansys_root=Path(td), packages={"ansys-fluent-core": "0.43.0"}, runtime=_RUNTIME)
            )

    def test_stale_profile_blocks_connect_with_reasons(self):
        import tempfile
        from pyfluent_mcp_compat.profile import connect_gate

        with tempfile.TemporaryDirectory() as td:
            manifest = self._manifest(td, tamper=True)
            gate = connect_gate(manifest, ansys_root=Path(td), packages={"ansys-fluent-core": "0.43.0"}, runtime=_RUNTIME)
            self.assertEqual(gate["error_code"], "profile_stale")
            self.assertIn("profile-fingerprint-mismatch", gate["reasons"])

    def test_missing_configured_manifest_blocks_connect(self):
        from pyfluent_mcp_compat.profile import connect_gate

        gate = connect_gate(
            Path("missing-profile.json"),
            ansys_root=Path("."),
            packages={"ansys-fluent-core": "0.43.0"},
            runtime=_RUNTIME,
        )
        self.assertEqual(gate["error_code"], "profile_missing")

    def test_unsigned_manifest_blocks_connect(self):
        import tempfile
        from pyfluent_mcp_compat.profile import connect_gate

        with tempfile.TemporaryDirectory() as td:
            manifest = self._manifest(td)
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data.pop("fingerprint", None)
            manifest.write_text(json.dumps(data), encoding="utf-8")
            gate = connect_gate(
                manifest,
                ansys_root=Path(td),
                packages={"ansys-fluent-core": "0.43.0"},
                runtime=_RUNTIME,
            )
            self.assertEqual(gate["error_code"], "profile_stale")
            self.assertIn("profile-fingerprint-missing", gate["reasons"])

    def test_explicit_override_allows_a_stale_profile(self):
        import tempfile
        from pyfluent_mcp_compat.profile import connect_gate

        with tempfile.TemporaryDirectory() as td:
            manifest = self._manifest(td, tamper=True)
            self.assertIsNone(
                connect_gate(
                    manifest,
                    ansys_root=Path(td),
                    packages={"ansys-fluent-core": "0.43.0"},
                    allow_stale=True,
                    runtime=_RUNTIME,
                )
            )
