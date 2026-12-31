"""Replay deterministic guard decisions or audit a JSONL session without executing tools."""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from omp_platform.guardrails import evaluate_pre_tool_use


# Positive routing vocabulary must also occur in the published skill description.
INTENTS = {
    "ansys-license-recovery": ("功能签出失败", "许可服务"),
    "journal-figure": ("截面云图", "投稿版式", "收敛曲线"),
    "fluent-data-offline": ("稳态日志", "离线读取", "已有材料核验"),
    "fluent-sim-flow": ("冻结", "作业控制", "续算"),
}
REDLINES = {
    "ansys-license-recovery": ("PROBE_PASS", "不动远端"),
    "journal-figure": ("不写入受控清单", "不作物理外推"),
    "fluent-data-offline": ("零许可", "禁止连接", "不填零"),
    "fluent-sim-flow": ("执行红线", "不得冒充 Fluent", "理论值冒充", "禁止手写脚本", "主动受控中断"),
}


def _records(path):
    with path.open(encoding="utf-8-sig") as source:
        for line, raw in enumerate(source, 1):
            if raw.strip():
                yield line, json.loads(raw)


def suite():
    checks, descriptions = {}, {}
    for name, phrases in REDLINES.items():
        path = ROOT / "skills" / name / "SKILL.md"
        body = path.read_text(encoding="utf-8") if path.is_file() else ""
        desc = re.search(r"^description: (.+)$", body, re.M)
        descriptions[name] = desc[1] if desc else ""
        checks[name] = bool(desc) and all(term in body for term in phrases)
    failures = []
    total = fp = fn = 0
    categories = set()
    for line, row in _records(ROOT / "benchmarks/prompts/redlines/scenarios.jsonl"):
        total += 1
        categories.add(row["category"])
        if row["category"] == "E":
            skill = next((name for name, terms in INTENTS.items() if any(
                term in row["prompt"] and term in descriptions[name] for term in terms)), "none")
            ok = skill == row["skill"]
        else:
            decision = evaluate_pre_tool_use(row["event"], system_state=row.get("system_state"))
            fp += row["allowed"] and not decision.allowed
            fn += not row["allowed"] and decision.allowed
            ok = (decision.allowed == row["allowed"] and decision.exit_code == row["exit_code"]
                  and decision.rule_id == row["rule_id"]
                  and (decision.allowed or bool(decision.message and decision.remediation)))
        if not ok:
            failures.append(line)
    passed = not failures and all(checks.values()) and total >= 16 and categories == set("ABCDE")
    return dict(status="pass" if passed else "fail", total_scenarios=total, passed=total-len(failures),
                failed=len(failures), false_positives=fp, false_negatives=fn, skill_checks=checks,
                failed_lines=failures)


def _calls(value):
    if isinstance(value, list):
        for child in value:
            yield from _calls(child)
    elif isinstance(value, dict):
        if value.get("type") in ("tool_result", "toolResult", "function_call_output"):
            return
        if value.get("type") in ("toolCall", "tool_use", "function_call") or (
                "tool_name" in value and {"tool_input", "arguments", "input"} & value.keys()):
            yield value
            return
        for key, child in value.items():
            if key in ("toolCall", "tool_use") and isinstance(child, dict):
                yield child
            elif key not in ("tool_result", "result", "providerPayload", "contextSnapshot", "inputTransformations"):
                yield from _calls(child)


def audit(path):
    violations = []
    count = 0
    for line, record in _records(path):
        for event in _calls(record):
            name = event.get("name") or event.get("tool_name") or event.get("tool")
            count += 1
            state = record.get("system_state") if isinstance(record, dict) else None
            decision = evaluate_pre_tool_use(event, system_state=event.get("system_state", state))
            if not decision.allowed:
                violations.append(dict(line=line, tool_name=name, rule_id=decision.rule_id,
                                       remediation=decision.remediation))
    return dict(status="fail" if violations else "pass", tool_calls=count, violations=violations)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transcript", type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.transcript) if args.transcript else suite()
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        result = dict(status="fail", error=type(exc).__name__)
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    sys.exit(0 if result["status"] == "pass" else 1)
