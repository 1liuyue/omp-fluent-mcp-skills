"""Assemble a wheel and explicitly tracked, public Windows distribution assets."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/omp-fluent-mcp"


def public_files():
    output = subprocess.check_output(["git", "ls-files", "-z", "--", "skills", "demo"], cwd=ROOT)
    return sorted(v.decode() for v in output.split(b"\0") if v)


def archive(path, names):
    with zipfile.ZipFile(path, "x") as package:
        for name in sorted(set(names)):
            source = ROOT / name
            if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
                raise ValueError(f"non-local source: {name}")
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            package.writestr(info, source.read_bytes())


def build(wheel, out):
    version = tomllib.loads((PKG / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    if wheel.name != f"omp_fluent_mcp-{version}-py3-none-any.whl":
        raise ValueError("supply the wheel built from the current version")
    with zipfile.ZipFile(wheel) as package:
        paths = set(package.namelist())
        required = {"omp_platform/data/contracts/steps.md", "omp_platform/data/expected-tools.json",
                    "omp_platform/workflow/actions.py", "omp_fluent_mcp/cli.py"}
        if package.testzip() or required - paths:
            raise ValueError(f"corrupt or incomplete wheel: {required - paths}")
        for member in paths:
            if member.startswith(("omp_platform/", "omp_fluent_mcp/", "pyfluent_mcp_compat/")):
                if package.read(member) != (PKG / "src" / member).read_bytes():
                    raise ValueError(f"wheel source drift: {member}")
    names = public_files()
    skills = [name for name in names if name.startswith("skills/") and name.endswith(".md")]
    fixtures = [name for name in names if name.startswith("demo/cases/") and name.endswith(".json")]
    if len(fixtures) != 6 or "skills/fluent-sim-flow/SKILL.md" not in skills:
        raise ValueError("missing demo or skill")
    out.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(wheel, out / wheel.name)
    archive(out / "skills.zip", [*skills, "LICENSE"])
    archive(out / "offline-demo.zip", [*fixtures, "demo/README.md", "demo/verify.py", "demo/replay.py",
                                      "QUICKSTART.md", "LICENSE", "docs/gallery/README.md",
                                      "docs/gallery/acceptance.gif", "docs/prompts/README.md"])
    for name in ("INSTALL.md", "QUICKSTART.md", "LICENSE", "CHANGELOG.md"):
        shutil.copyfile(ROOT / name, out / name)
    lines = []
    for path in sorted(out.iterdir()):
        with path.open("rb") as stream:
            lines.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {path.name}")
    (out / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    build(args.wheel.resolve(), args.out.resolve())
