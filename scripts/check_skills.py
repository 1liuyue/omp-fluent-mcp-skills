"""Static validator for slim skills layout (4 user + 2 internal, zero duplication, 14 references)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
USER_SKILLS_DIR = ROOT / "skills"
INTERNAL_SKILLS_DIR = ROOT / ".omp" / "skills"
AGENTS_MANIFEST = ROOT / ".agents" / "skills.json"

EXPECTED_USER_SKILLS = frozenset(
    {
        "ansys-license-recovery",
        "fluent-data-offline",
        "fluent-sim-flow",
        "journal-figure",
    }
)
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


def _validate_skill_md(skill_md: Path, expected_name: str, violations: list[dict[str, str]]) -> None:
    rel = skill_md.relative_to(ROOT).as_posix()
    text = skill_md.read_text(encoding="utf-8")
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

    if user_dirs != EXPECTED_USER_SKILLS:
        violations.append(
            {
                "rule": "S1_user_skills_set",
                "file": "skills/",
                "detail": f"Expected {sorted(EXPECTED_USER_SKILLS)}, got {sorted(user_dirs)}",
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

    for name in sorted(user_dirs):
        md = USER_SKILLS_DIR / name / "SKILL.md"
        if not md.is_file():
            violations.append({"rule": "S3_missing_skill_md", "file": f"skills/{name}", "detail": "Missing SKILL.md"})
        else:
            _validate_skill_md(md, name, violations)

    for name in sorted(internal_dirs):
        md = INTERNAL_SKILLS_DIR / name / "SKILL.md"
        if not md.is_file():
            violations.append({"rule": "S3_missing_skill_md", "file": f".omp/skills/{name}", "detail": "Missing SKILL.md"})
        else:
            _validate_skill_md(md, name, violations)

    refs_dir = USER_SKILLS_DIR / "fluent-sim-flow" / "references"
    ref_files = sorted(refs_dir.glob("*.md")) if refs_dir.is_dir() else []
    if len(ref_files) != 14:
        violations.append(
            {
                "rule": "S5_reference_count",
                "file": "skills/fluent-sim-flow/references/",
                "detail": f"Expected 14 specialist references, found {len(ref_files)}",
            }
        )
    else:
        fsf_text = (USER_SKILLS_DIR / "fluent-sim-flow" / "SKILL.md").read_text(encoding="utf-8")
        for ref_file in ref_files:
            if f"references/{ref_file.name}" not in fsf_text:
                violations.append(
                    {
                        "rule": "S5b_orphan_reference",
                        "file": f"skills/fluent-sim-flow/references/{ref_file.name}",
                        "detail": "Reference file is not linked from skills/fluent-sim-flow/SKILL.md",
                    }
                )

    if not AGENTS_MANIFEST.is_file():
        violations.append({"rule": "S6_agents_manifest", "file": ".agents/skills.json", "detail": "Missing manifest"})
    else:
        manifest = json.loads(AGENTS_MANIFEST.read_text(encoding="utf-8"))
        manifest_names = {entry["name"] for entry in manifest.get("skills", [])}
        if manifest_names != EXPECTED_USER_SKILLS:
            violations.append(
                {
                    "rule": "S6_agents_manifest",
                    "file": ".agents/skills.json",
                    "detail": f"Manifest names {sorted(manifest_names)} != {sorted(EXPECTED_USER_SKILLS)}",
                }
            )
        for entry in manifest.get("skills", []):
            if not (ROOT / entry["path"]).is_file():
                violations.append(
                    {
                        "rule": "S6_agents_manifest",
                        "file": ".agents/skills.json",
                        "detail": f"Manifest path does not exist: {entry['path']}",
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
