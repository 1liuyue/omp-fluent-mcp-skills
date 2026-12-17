"""Installed-layout isolation: copy package sources outside the repo and run without checkout or shadow imports."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC = PACKAGE_ROOT / "src"
PROBE = r'''"""Probe the copied package layout from outside the repository."""
import json
import sys
from pathlib import Path

import omp_fluent_mcp
import omp_platform
import pyfluent_mcp_compat
from omp_fluent_mcp._resources import contracts_dir, render_script
from omp_fluent_mcp.config import resolve_policy_mode, resolve_tool_profile
from omp_fluent_mcp.setup_cli import build_mcp_config, run_setup

base = Path(sys.argv[1])
site = Path(sys.argv[2]).resolve()
for module in (omp_fluent_mcp, omp_platform, pyfluent_mcp_compat):
    path = Path(module.__file__).resolve()
    assert path.is_relative_to(site), (module.__name__, path, site)

contracts = contracts_dir()
assert contracts.is_dir(), contracts
assert (contracts / "gates.md").is_file(), contracts
assert render_script("figure_composer.py").is_file()

cfg_path = base / "user" / "config.toml"
result = run_setup(
    ansys_root=None,
    workspace=str(base / "workspace"),
    profile_dir=str(base / "profile"),
    config_path=cfg_path,
    allow_missing_ansys=True,
)
assert result["status"] in {"OK", "DEGRADED"}, result
assert resolve_policy_mode(config_path=cfg_path) == "standard"
assert resolve_tool_profile(config_path=cfg_path) == "core"
entry = build_mcp_config(client="vscode", config_path=cfg_path)["servers"]["pyfluent-compat"]
assert entry["env"]["OMP_FLUENT_CONFIG"] == str(cfg_path.resolve()), entry
assert entry["env"]["OMP_FLUENT_POLICY"] == "standard", entry
assert entry["env"]["OMP_FLUENT_TOOL_PROFILE"] == "core", entry
print(json.dumps({
    "omp_fluent_mcp": str(Path(omp_fluent_mcp.__file__).resolve()),
    "contracts": str(contracts),
    "command": entry["command"],
}))
'''


class PackageIsolationTests(unittest.TestCase):
    def test_copied_packages_run_outside_repo_with_shadow_modules(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            site = base / "site"
            site.mkdir()
            for package in ("omp_fluent_mcp", "omp_platform", "pyfluent_mcp_compat"):
                shutil.copytree(SRC / package, site / package, ignore=shutil.ignore_patterns("__pycache__"))

            work = base / "work"
            work.mkdir()
            for shadow in ("omp_fluent_mcp.py", "omp_platform.py", "pyfluent_mcp_compat.py"):
                (work / shadow).write_text("raise RuntimeError('shadow import used')\n", encoding="utf-8")

            launcher = base / "bin" / "probe.py"
            launcher.parent.mkdir()
            launcher.write_text(PROBE, encoding="utf-8")

            env = os.environ.copy()
            env["PYTHONPATH"] = str(site)
            env.pop("PYTHONSTARTUP", None)
            completed = subprocess.run(
                [sys.executable, str(launcher), str(base), str(site)],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertTrue(Path(payload["omp_fluent_mcp"]).is_relative_to(site.resolve()))
            self.assertTrue(Path(payload["contracts"]).is_relative_to(site.resolve()))
            self.assertEqual(Path(payload["command"]).name, "omp-pyfluent-mcp.exe" if sys.platform == "win32" else "omp-pyfluent-mcp")


if __name__ == "__main__":
    unittest.main()
