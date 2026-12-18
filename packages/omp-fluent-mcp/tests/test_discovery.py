import json
import tempfile
import unittest
from pathlib import Path

from pyfluent_mcp_compat.discovery import _product_version, _runtime_profile, discover_environment


class EnvironmentDiscoveryTests(unittest.TestCase):
    def test_ignore_embedded_digits_in_temp_directory(self):
        self.assertEqual(_product_version(Path("tmpv619ab"), "242"), "24.2.0")
        self.assertEqual(_product_version(Path("v251"), "242"), "25.1.0")

    def test_local_v242_sp0_is_compared_to_generated_sp5_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "installer").mkdir()
            (root / "installer" / "splevel.txt").write_text("0\n", encoding="utf-8")
            generated = root / "generated" / "v242"
            generated.mkdir(parents=True)
            (generated / "fluent_version.py").write_text(
                'FLUENT_VERSION = "242"\nFLUENT_BUILD_ID = "10194"\n'
                'FLUENT_BRANCH = "releases/release-24.2-SP5"\n',
                encoding="utf-8",
            )

            report = discover_environment(
                ansys_root=root,
                generated_root=root / "generated",
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                    "ansys-units": "0.15.0",
                },
                legacy_verified=True,
            )

        self.assertEqual(report.fluent_version, "24.2.0")
        self.assertEqual(report.fluent_service_pack, 0)
        self.assertEqual(report.schema_version, "242")
        self.assertEqual(report.schema_service_pack, 5)
        self.assertEqual(report.schema_service_pack_source, "generated-tree")
        self.assertTrue(report.schema_service_pack_evidence)
        self.assertEqual(report.verdict, "unsupported")
        self.assertEqual(report.runtime_line, "legacy-experimental")

    def test_matching_verified_profile_enables_degraded_current_line(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "installer").mkdir()
            (root / "installer" / "splevel.txt").write_text("0\n", encoding="utf-8")
            fluent_dir = root / "fluent"
            fluent_dir.mkdir()
            (fluent_dir / "FLUENT.Build.win64").write_text(
                "Build Id: 10192\n", encoding="utf-8"
            )
            generated = root / "generated" / "v242"
            generated.mkdir(parents=True)
            (generated / "fluent_version.py").write_text(
                'FLUENT_VERSION = "242"\nFLUENT_BUILD_ID = "10194"\n'
                'FLUENT_BRANCH = "releases/release-24.2-SP5"\n',
                encoding="utf-8",
            )
            profile_dir = root / "profile"
            (profile_dir / "v242" / "solver").mkdir(parents=True)
            (profile_dir / "api_tree").mkdir()
            (profile_dir / "v242" / "solver" / "settings.py").write_text(
                "# generated\n", encoding="utf-8"
            )
            (profile_dir / "api_tree" / "api_objects.json").write_text(
                '{"api_objects":[]}', encoding="utf-8"
            )
            manifest = profile_dir / "profile-manifest.json"
            manifest.write_text(
                """{
  "source": {"product_version": "24.2.0", "service_pack": 0, "build_id": "10192"},
  "client": {"ansys-fluent-core": "0.43.0", "ansys-fluent-mcp": "0.8.0"},
  "artifacts": {"settings": "v242/solver/settings.py", "catalog": "api_tree/api_objects.json"},
  "verification": {
    "mcp_empty_session": "PASS",
    "runtime_settings_classes": "PASS",
    "external_settings_schema": "PASS",
    "solver_codegen": "PASS",
    "meshing_codegen": "PASS",
    "catalog_load": "PASS",
    "catalog_search": "PASS",
    "settings_mutation": "NOT_RUN"
  },
  "operating_mode": "experimental-read-only"
}""",
                encoding="utf-8",
            )
            from pyfluent_mcp_compat.profile import verify_profile

            profile_data = json.loads(manifest.read_text(encoding="utf-8"))
            baseline = verify_profile(
                manifest,
                runtime={"product_version": "24.2.0", "service_pack": 0, "build_id": "10192"},
                packages={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                },
            )
            profile_data["fingerprint"] = {
                "artifacts": baseline["artifact_hashes"],
                "profile": baseline["profile_fingerprint"],
            }
            manifest.write_text(json.dumps(profile_data), encoding="utf-8")

            report = discover_environment(
                ansys_root=root,
                generated_root=root / "generated",
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                    "ansys-units": "0.15.0",
                },
                legacy_verified=True,
                profile_manifest=manifest,
            )

        self.assertEqual(report.verdict, "degraded")
        self.assertEqual(report.runtime_line, "current-experimental-profile")
        self.assertEqual(report.runtime_compatibility, "verified-read-only")


    def test_missing_service_pack_remains_unknown_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generated = root / "generated" / "v242"
            generated.mkdir(parents=True)
            (generated / "fluent_version.py").write_text(
                'FLUENT_VERSION = "242"\nFLUENT_BRANCH = "releases/release-24.2-SP5"\n',
                encoding="utf-8",
            )
            report = discover_environment(
                ansys_root=root,
                generated_root=root / "generated",
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                    "ansys-units": "0.15.0",
                },
                legacy_verified=False,
            )

        self.assertIsNone(report.fluent_service_pack)
        self.assertEqual(report.verdict, "unsupported")


    def test_unsigned_profile_is_not_runtime_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fluent").mkdir()
            (root / "fluent" / "FLUENT.Build.win64").write_text("Build Id: 10192\n", encoding="utf-8")
            artifact = root / "settings.py"
            artifact.write_text("# generated\n", encoding="utf-8")
            manifest = root / "profile-manifest.json"
            manifest.write_text(
                """{
  "source": {"product_version": "24.2.0", "service_pack": 0, "build_id": "10192"},
  "client": {"ansys-fluent-core": "0.43.0", "ansys-fluent-mcp": "0.8.0"},
  "artifacts": {"settings": "settings.py"},
  "verification": {
    "mcp_empty_session": "PASS",
    "runtime_settings_classes": "PASS",
    "external_settings_schema": "PASS",
    "solver_codegen": "PASS",
    "meshing_codegen": "PASS",
    "catalog_load": "PASS",
    "catalog_search": "PASS",
    "settings_mutation": "PASS"
  },
  "operating_mode": "experimental-controlled"
}""",
                encoding="utf-8",
            )
            state = _runtime_profile(
                manifest,
                ansys_root=root,
                product_version="24.2.0",
                service_pack=0,
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                },
            )
        self.assertEqual(state.state, "none")
        self.assertFalse(state.manifest_verified)

if __name__ == "__main__":
    unittest.main()


class SchemaInfoFallbackTests(unittest.TestCase):
    def test_directory_name_supplies_version_when_fluent_version_module_is_absent(self):
        import tempfile
        from pathlib import Path

        from pyfluent_mcp_compat.discovery import _schema_info

        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "v242").mkdir()
            self.assertEqual(_schema_info(Path(td), "242"), ("242", None))

    def test_empty_tree_reports_no_schema(self):
        import tempfile
        from pathlib import Path

        from pyfluent_mcp_compat.discovery import _schema_info

        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(_schema_info(Path(td), "242"), (None, None))


def _manifest_dir(root: Path, *, service_pack: int = 0, signed: bool = True) -> Path:
    """Build a profile manifest whose source matches this fake installation."""
    profile_dir = root / "profile"
    (profile_dir / "v242" / "solver").mkdir(parents=True)
    (profile_dir / "api_tree").mkdir()
    (profile_dir / "v242" / "solver" / "settings.py").write_text(
        "# generated\n", encoding="utf-8"
    )
    (profile_dir / "api_tree" / "api_objects.json").write_text(
        '{"api_objects":[]}', encoding="utf-8"
    )
    manifest = profile_dir / "profile-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "profile_id": "fluent-242-sp0-build-10192",
                "source": {
                    "product_version": "24.2.0",
                    "service_pack": service_pack,
                    "build_id": "10192",
                },
                "client": {
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                },
                "artifacts": {
                    "settings": "v242/solver/settings.py",
                    "catalog": "api_tree/api_objects.json",
                },
                "verification": {
                    "mcp_empty_session": "PASS",
                    "runtime_settings_classes": "PASS",
                    "external_settings_schema": "PASS",
                    "solver_codegen": "PASS",
                    "meshing_codegen": "PASS",
                    "catalog_load": "PASS",
                    "catalog_search": "PASS",
                    "settings_mutation": "NOT_RUN",
                },
                "operating_mode": "experimental-read-only",
            }
        ),
        encoding="utf-8",
    )
    if signed:
        from pyfluent_mcp_compat.profile import verify_profile

        data = json.loads(manifest.read_text(encoding="utf-8"))
        baseline = verify_profile(
            manifest,
            runtime={
                "product_version": "24.2.0",
                "service_pack": service_pack,
                "build_id": "10192",
            },
            packages={"ansys-fluent-core": "0.43.0", "ansys-fluent-mcp": "0.8.0"},
        )
        data["fingerprint"] = {
            "artifacts": baseline["artifact_hashes"],
            "profile": baseline["profile_fingerprint"],
        }
        manifest.write_text(json.dumps(data), encoding="utf-8")
    return manifest


def _install_tree(root: Path, *, service_pack: str = "0") -> Path:
    (root / "installer").mkdir()
    (root / "installer" / "splevel.txt").write_text(f"{service_pack}\n", encoding="utf-8")
    (root / "fluent").mkdir()
    (root / "fluent" / "FLUENT.Build.win64").write_text("Build Id: 10192\n", encoding="utf-8")
    (root / "generated" / "v242").mkdir(parents=True)
    return root


class SchemaServicePackSourceTests(unittest.TestCase):
    def test_verified_profile_does_not_supply_the_schema_service_pack(self):
        with tempfile.TemporaryDirectory() as directory:
            root = _install_tree(Path(directory))
            manifest = _manifest_dir(root, service_pack=0)
            report = discover_environment(
                ansys_root=root,
                generated_root=root / "generated",
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                    "ansys-units": "0.15.0",
                },
                legacy_verified=False,
                profile_manifest=manifest,
            )

        self.assertEqual(report.schema_version, "242")
        self.assertIsNone(report.schema_service_pack)
        self.assertEqual(report.schema_service_pack_source, "unavailable")
        self.assertIn("never copied", report.schema_service_pack_evidence)
        self.assertEqual(report.fluent_service_pack, 0)
        self.assertEqual(report.runtime_line, "current-experimental-profile")

    def test_unverified_profile_manifest_never_supplies_the_schema_service_pack(self):
        with tempfile.TemporaryDirectory() as directory:
            root = _install_tree(Path(directory))
            manifest = _manifest_dir(root, service_pack=0, signed=False)
            report = discover_environment(
                ansys_root=root,
                generated_root=root / "generated",
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                    "ansys-units": "0.15.0",
                },
                legacy_verified=False,
                profile_manifest=manifest,
            )

        self.assertIsNone(report.schema_service_pack)
        self.assertEqual(report.schema_service_pack_source, "unavailable")
        self.assertIn("never", report.schema_service_pack_evidence)

    def test_missing_profile_keeps_the_schema_service_pack_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = _install_tree(Path(directory))
            report = discover_environment(
                ansys_root=root,
                generated_root=root / "generated",
                package_versions={
                    "ansys-fluent-core": "0.43.0",
                    "ansys-fluent-mcp": "0.8.0",
                    "ansys-units": "0.15.0",
                },
                legacy_verified=False,
            )

        self.assertIsNone(report.schema_service_pack)
        self.assertEqual(report.schema_service_pack_source, "unavailable")
        self.assertIn("directory name", report.schema_service_pack_evidence)
