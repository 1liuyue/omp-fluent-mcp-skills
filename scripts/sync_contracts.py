"""Validate distributable contract mirrors and shared Skill excerpts."""
from pathlib import Path
import argparse

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "packages/omp-fluent-mcp/src/omp_platform/data"
REF = ROOT / ".omp/skills/fluent-sim-flow/references"


def pairs():
    for filename in ("gates.md","modes.md","steps.md","templates.md","validator-map.md"):
        yield REF / filename, DATA / "contracts" / filename
    for skill in ("fluent-sim-flow", "fluent-data-offline", "journal-figure", "ansys-license-recovery"):
        src = ROOT / "skills" / skill / "references/workflow-examples.md"
        if src.is_file():
            yield src, ROOT / ".omp/skills" / skill / "references" / src.name


def check(write=False):
    errors = []
    for source, target in pairs():
        expected = source.read_text(encoding="utf-8")
        if write:
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(expected, encoding="utf-8", newline="\n")
        if not target.is_file() or target.read_text(encoding="utf-8") != expected:
            errors.append(f"drift: {target.relative_to(ROOT)}")
    inventory = ROOT / ".omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json"
    if inventory.read_text(encoding="utf-8") != (DATA/inventory.name).read_text(encoding="utf-8"):
        errors.append("tool inventory drift: use verify_workspace.py --sync-tools in strict/full")
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    errors = check(parser.parse_args().write)
    for error in errors:
        print(error)
    raise SystemExit(bool(errors))
