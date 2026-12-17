"""Offline replay benchmark for the scenario flow DSL pilot.

Reads one .flow fixture, compiles it twice, verifies identical request hashes, and
reports character/token estimates against the equivalent canonical JSON request.
Token counts are character-based estimates (~4 chars/token), not tokenizer output;
no Fluent/license is used and no convergence claim is implied.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.scenario_dsl import compile_scenario_flow  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "scenario_dsl" / "ch6_setup.flow"
RUN_DIR = "runs/ch6-setup-demo"


def _tokens(chars: int) -> int:
    return int(math.ceil(chars / 4.0))


def main() -> int:
    text = FIXTURE.read_text(encoding="utf-8")
    first = compile_scenario_flow(text, run_dir=RUN_DIR)
    second = compile_scenario_flow(text, run_dir=RUN_DIR)
    if first.get("status") != "ok" or second.get("status") != "ok":
        print(json.dumps({"status": "error", "errors": first.get("errors")}, indent=2))
        return 2
    arguments = first["request"]["arguments"]
    direct_compact = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    direct_pretty = json.dumps(arguments, sort_keys=True, ensure_ascii=False, indent=2)
    source = text.strip()
    record = {
        "schema": "scenario-dsl-bench/1",
        "fixture": str(FIXTURE.relative_to(ROOT)),
        "run_dir": RUN_DIR,
        "source_sha256": first["source_sha256"],
        "request_hash": first["request_hash"],
        "replay_request_hash": second["request_hash"],
        "replay_hash_equal": first["request_hash"] == second["request_hash"],
        "compact_chars": len(source),
        "direct_json_compact_chars": len(direct_compact),
        "direct_json_pretty_chars": len(direct_pretty),
        "compact_est_tokens": _tokens(len(source)),
        "direct_json_compact_est_tokens": _tokens(len(direct_compact)),
        "direct_json_pretty_est_tokens": _tokens(len(direct_pretty)),
        "compact_vs_direct_compact_saving_pct": round(
            (1.0 - len(source) / len(direct_compact)) * 100.0, 1
        ),
        "statements": len(first["compiled"]["line_map"]),
        "expected_readback_entries": len(first["compiled"]["expected_readback"]),
        "caveats": [
            "token estimates are chars/4, not a tokenizer measurement",
            "compile-only replay; no Fluent session, license, or solver convergence is tested",
            "fixture is synthetic; real workflows may have different statement mix",
        ],
    }
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0 if record["replay_hash_equal"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
