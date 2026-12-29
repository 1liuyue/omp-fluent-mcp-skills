"""Static validator for slim skills layout (4 user + 2 internal, zero duplication, 14 references)."""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import yaml

from omp_platform.security import PathSecurityError, resolve_confined_path
from pyfluent_mcp_compat.skills_ext import PUBLIC_SKILLS, public_skill_files

ROOT = Path(__file__).resolve().parents[1]
USER_SKILLS_DIR = ROOT / "skills"
INTERNAL_SKILLS_DIR = ROOT / ".omp" / "skills"
AGENTS_MANIFEST = ROOT / ".agents" / "skills.json"

EXPECTED_INTERNAL_SKILLS = frozenset(
    {
        "verify-pyfluent-compat",
        "verify-recovery-safety",
    }
)
REQUIRED_SECTIONS = (
    "## When to use",
    "## When not to use",
    "## Execution workflow",
    "## Failure handling",
    "## Completion criteria",
)


def _validate_skill_md(skill_md: Path, text: str, expected_name: str, violations: list[dict[str, str]]) -> None:
    rel = skill_md.relative_to(ROOT).as_posix()
    if not text.startswith("---"):
        violations.append({"rule": "S3_frontmatter", "file": rel, "detail": "Missing YAML frontmatter"})
        return
    parts = text.split("---", 2)
    if len(parts) < 3:
        violations.append({"rule": "S3_frontmatter", "file": rel, "detail": "Unterminated YAML frontmatter"})
        return
    try:
        meta = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        violations.append({"rule": "S3_frontmatter", "file": rel, "detail": f"Invalid YAML: {exc}"})
        return
    if not isinstance(meta, dict) or meta.get("name") != expected_name or not meta.get("description"):
        violations.append(
            {
                "rule": "S3_frontmatter",
                "file": rel,
                "detail": f"Frontmatter must include name={expected_name!r} and non-empty description",
            }
        )
    body = parts[2]
    for sec in REQUIRED_SECTIONS:
        if sec not in body:
            violations.append({"rule": "S4_required_section", "file": rel, "detail": f"Missing section {sec!r}"})


def main() -> int:
    violations: list[dict[str, str]] = []

    user_dirs = {p.name for p in USER_SKILLS_DIR.iterdir() if p.is_dir()} if USER_SKILLS_DIR.is_dir() else set()
    internal_dirs = (
        {p.name for p in INTERNAL_SKILLS_DIR.iterdir() if p.is_dir()} if INTERNAL_SKILLS_DIR.is_dir() else set()
    )

    if user_dirs != PUBLIC_SKILLS:
        violations.append(
            {
                "rule": "S1_user_skills_set",
                "file": "skills/",
                "detail": f"Expected {sorted(PUBLIC_SKILLS)}, got {sorted(user_dirs)}",
            }
        )
    if internal_dirs != EXPECTED_INTERNAL_SKILLS:
        violations.append(
            {
                "rule": "S2_internal_skills_set",
                "file": ".omp/skills/",
                "detail": f"Expected {sorted(EXPECTED_INTERNAL_SKILLS)}, got {sorted(internal_dirs)}",
            }
        )

    overlap = user_dirs & internal_dirs
    if overlap:
        violations.append(
            {
                "rule": "S2b_zero_duplication",
                "file": "skills/",
                "detail": f"Duplicate skills across skills/ and .omp/skills/: {sorted(overlap)}",
            }
        )

    public = public_skill_files(USER_SKILLS_DIR)
    for name in sorted(PUBLIC_SKILLS):
        entry = f"{name}/SKILL.md"
        md = USER_SKILLS_DIR / entry
        if entry not in public:
            violations.append({"rule": "S3_missing_skill_md", "file": f"skills/{entry}", "detail": "Missing or unsafe SKILL.md"})
        else:
            _validate_skill_md(md, public[entry].decode("utf-8"), name, violations)

    for name in sorted(internal_dirs):
        md = INTERNAL_SKILLS_DIR / name / "SKILL.md"
        if not md.is_file():
            violations.append({"rule": "S3_missing_skill_md", "file": f".omp/skills/{name}", "detail": "Missing SKILL.md"})
        else:
            _validate_skill_md(md, md.read_text(encoding="utf-8"), name, violations)

    ref_files = [path for path in public if path.startswith("fluent-sim-flow/references/")]
    if len(ref_files) != 14:
        violations.append(
            {
                "rule": "S5_reference_count",
                "file": "skills/fluent-sim-flow/references/",
                "detail": f"Expected 14 specialist references, found {len(ref_files)}",
            }
        )
    for name in sorted(PUBLIC_SKILLS):
        folder = USER_SKILLS_DIR / name / "references"
        try:
            resolve_confined_path(folder, [ROOT])
        except PathSecurityError:
            violations.append({
                "rule": "S5b_orphan_reference", "file": folder.relative_to(ROOT).as_posix(),
                "detail": "Unsafe reference directory",
            })
            continue
        for path in folder.glob("*.md"):
            if path.relative_to(USER_SKILLS_DIR).as_posix() not in public:
                violations.append({
                    "rule": "S5b_orphan_reference", "file": path.relative_to(ROOT).as_posix(),
                    "detail": "Reference is unsafe or not linked from the skill entry point",
                })

    with (ROOT / "pyproject.toml").open("rb") as stream:
        wheel = tomllib.load(stream)["tool"]["hatch"]["build"]["targets"]["wheel"]
    bundle = "omp_fluent_mcp/_bundled_skills"
    expected = {f"skills/{path}": f"{bundle}/{path}" for path in public}
    mapped = {
        src: dst for src, dst in wheel["force-include"].items()
        if Path(src).is_relative_to("skills") or Path(src).is_relative_to(".omp/skills")
        or Path(dst).is_relative_to(bundle)
    }
    for src in sorted(expected.keys() | mapped.keys()):
        if expected.get(src) != mapped.get(src):
            violations.append({
                "rule": "S7_wheel_resources", "file": "pyproject.toml",
                "detail": f"{src}: expected {expected.get(src)!r}, got {mapped.get(src)!r}",
            })

    if not AGENTS_MANIFEST.is_file():
        violations.append({"rule": "S6_agents_manifest", "file": ".agents/skills.json", "detail": "Missing manifest"})
    else:
        manifest = json.loads(AGENTS_MANIFEST.read_text(encoding="utf-8"))
        manifest_names = [entry["name"] for entry in manifest.get("skills", [])]
        if sorted(manifest_names) != sorted(PUBLIC_SKILLS):
            violations.append(
                {
                    "rule": "S6_agents_manifest",
                    "file": ".agents/skills.json",
                    "detail": f"Manifest names {sorted(manifest_names)} != {sorted(PUBLIC_SKILLS)}",
                }
            )
        for entry in manifest.get("skills", []):
            if entry.get("audience") != "user" or entry.get("path") != f"skills/{entry['name']}/SKILL.md":
                violations.append(
                    {
                        "rule": "S6_agents_manifest",
                        "file": ".agents/skills.json",
                        "detail": f"Invalid public skill audience or path for {entry['name']}",
                    }
                )

    report = {
        "schema_version": 1,
        "tool": "check_skills.py",
        "status": "PASS" if not violations else "FAIL",
        "user_skills": len(user_dirs),
        "internal_skills": len(internal_dirs),
        "fluent_sim_flow_references": len(ref_files),
        "violation_count": len(violations),
        "violations": violations,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
