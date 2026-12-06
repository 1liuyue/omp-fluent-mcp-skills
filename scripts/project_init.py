"""Create an isolated project from projects/_template."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys


DEFAULT_WORKSPACE = Path(__file__).resolve().parents[1]
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*\Z")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_id", help="lowercase letters, digits and hyphens")
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not SLUG.fullmatch(args.project_id) or args.project_id == "_template":
        print("project_id must use lowercase letters, digits and hyphens", file=sys.stderr)
        return 2

    workspace = args.workspace.resolve()
    template = workspace / "projects" / "_template"
    target = workspace / "projects" / args.project_id
    manifest_path = template / "project.json"
    if not manifest_path.is_file():
        print(f"template manifest not found: {manifest_path}", file=sys.stderr)
        return 2
    if target.exists():
        print(f"project already exists: {target}", file=sys.stderr)
        return 2

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["project_id"] = args.project_id
    manifest["status"] = "new"
    try:
        shutil.copytree(template, target)
        (target / "project.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except Exception:
        if target.exists():
            shutil.rmtree(target)
        raise

    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
