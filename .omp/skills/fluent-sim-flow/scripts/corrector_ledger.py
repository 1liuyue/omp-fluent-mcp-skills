"""Summarize corrector handoffs. recovery.md stays the only authority.

Reads ``reviews/04-correction-*.json`` and tabulates signature, proposed
action and recorded status. The table is a hint for the next corrector, not a
license to skip the single-variable rule.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def build_ledger(root: Path) -> dict[str, Any]:
    rows: list[dict[str, str]] = []
    for path in sorted(root.rglob("04-correction-*.json")):
        if "reviews" not in path.parts:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        findings = payload.get("findings") if isinstance(payload.get("findings"), list) else []
        decisions = payload.get("decisions") if isinstance(payload.get("decisions"), list) else []
        signature = _signature(findings, decisions)
        action = _action(decisions)
        status = _status(decisions)
        rows.append({
            "run": _run_name(path),
            "handoff": path.name,
            "signature": signature,
            "action": action,
            "status": status,
        })
    return {
        "schema_version": 1,
        "authority": "references/recovery.md",
        "note": "hint only; single-variable discipline is unchanged",
        "rows": rows,
    }


def _run_name(path: Path) -> str:
    parts = path.parts
    if "reviews" in parts:
        return parts[parts.index("reviews") - 1]
    return path.parent.name


def _signature(findings: list, decisions: list) -> str:
    for entry in findings:
        if isinstance(entry, dict):
            for key in ("signature", "code"):
                if isinstance(entry.get(key), str) and entry[key].strip():
                    return entry[key].strip()
            if isinstance(entry.get("id"), str) and entry["id"].strip():
                return entry["id"].strip()
    for entry in decisions:
        if isinstance(entry, dict) and isinstance(entry.get("topic"), str) and entry["topic"].strip():
            return entry["topic"].strip()
    return "unspecified"


def _action(decisions: list) -> str:
    for entry in decisions:
        if isinstance(entry, dict) and isinstance(entry.get("proposal"), str) and entry["proposal"].strip():
            return entry["proposal"].strip()
    return "unspecified"


def _status(decisions: list) -> str:
    for entry in decisions:
        if isinstance(entry, dict) and isinstance(entry.get("status"), str) and entry["status"].strip():
            return entry["status"].strip()
    return "unspecified"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", type=Path, help="directory to scan for reviews/04-correction-*.json")
    parser.add_argument("--out", type=Path, help="write the ledger JSON here")
    args = parser.parse_args(argv)
    ledger = build_ledger(args.root)
    text = json.dumps(ledger, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
