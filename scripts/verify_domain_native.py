"""Opt-in mesh verification. Never discovers or opens existing simulation projects."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"src"), str(ROOT), str(ROOT/"tests")]


def live():
    from omp_platform.store import sha256_file
    from pyfluent_mcp_compat.profile import DEFAULT_PROFILE, generate_profile, verify_profile
    from pyfluent_mcp_compat.license_probe import check_license
    from domain_native_matrix import live as exercise
    if not __debug__:
        raise RuntimeError("assertions_required")
    root = Path(tempfile.mkdtemp(prefix="omp-native-"))
    pack = root/"evidence"
    pack.mkdir()
    print("Evidence", pack, flush=True)
    tools = DEFAULT_PROFILE.with_name("expected-tools.json")
    assert len(json.loads(tools.read_bytes())["tools"]) == 31
    before = verify_profile(DEFAULT_PROFILE, expected_tools_path=tools)
    (pack/"P1-B.json").write_text(json.dumps(before))
    assert before["reason"] in ("profile_lock_missing", "profile_lock_consistent")
    probe = check_license()
    (pack/"P1-A.json").write_text(json.dumps(probe))
    assert probe["status"] == "PROBE_PASS" and probe["exited"] and probe["exit_acknowledged"]
    if before["reason"] == "profile_lock_missing":
        generated = generate_profile(DEFAULT_PROFILE.parent, expected_tools_path=tools, build_id=probe["build_id"])
        status = generated["status"]
    else:
        status = "existing"
    (pack/"P1-C.json").write_text(json.dumps(dict(status=status, sha256=sha256_file(DEFAULT_PROFILE))))
    profile = verify_profile(DEFAULT_PROFILE, expected_tools_path=tools)
    (pack/"P1-D.json").write_text(json.dumps(profile))
    assert profile["reason"] == "profile_lock_consistent" and probe["build_id"] == profile["build_id"]
    work = root/"cases"
    exercise(work)
    # Allowlist mechanical evidence. Exclude SDK scratch, launcher logs and connection files.
    for src in work.rglob("*"):
        if not src.is_file() or src.is_symlink():
            continue
        if src.suffix not in (".json", ".step", ".msh", ".rejected", ".h5", ".txt", ".db") and src.name not in (
                "native-check.trn", "native-quality.trn"):
            continue
        if "FreeCAD" in src.parts or "temp" in src.relative_to(work).parts:
            continue
        target = pack/src.relative_to(work)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
    lines = [f"{sha256_file(p)}  {p.relative_to(pack).as_posix()}\n" for p in sorted(pack.rglob("*")) if p.is_file()]
    (pack/"SHA256SUMS").write_bytes("".join(lines).encode())
    print("PASS", pack, flush=True)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--live", action="store_true")
    if parser.parse_args().live:
        live()
        return 0
    suite = unittest.defaultTestLoader.loadTestsFromNames([
        "tests.test_b5_backend.BoundaryInventory", "tests.test_b5_mesh", "tests.test_domain_handoff",
        "tests.test_native_mesh_qualification", "tests.test_native_mesh_correspondence"])
    return int(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
