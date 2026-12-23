"""Revision-bound decisions and report rendering. A recommendation is never adoption."""
from __future__ import annotations

import re
from html import escape

from .flywheel import _assert_sanitized
from .store import MemoryError, MemoryStore


def summary_receipt(memory: dict) -> dict:
    return dict(stage=memory["stage"], status=memory["status"],
                recommended_ids=[item["id"] for item in memory["items"] + memory.get("convergence", [])])


def validate_decisions(cards: MemoryStore, entries: list[dict]) -> list[dict]:
    if not isinstance(entries, list) or len(entries) > 100:
        raise MemoryError("invalid_memory_decision", "Expected up to 100 decisions")
    seen = set()
    results = []
    for row in entries:
        keys = {"card_id", "stage", "decision", "reason", "revision"}
        if (not isinstance(row, dict) or set(row) != keys
                or not all(isinstance(v, str) for v in row.values())):
            raise MemoryError("invalid_memory_decision", "Invalid memory decision fields")
        stage, cid, reason = row["stage"], row["card_id"], row["reason"].strip()
        if (not re.fullmatch(r"L[0-5]", stage) or (stage, cid) in seen
                or row["decision"] not in {"adopted", "rejected"}
                or not re.fullmatch(r"[\w/.-]+", cid) or not 1 <= len(reason) <= 180
                or not reason.isprintable() or re.search(r"[<>|`]|(?:\w:)?[/\\][\w.-]+[/\\]", reason)):
            raise MemoryError("invalid_memory_decision", "Use a unique stage and card, and a short plain-text reason")
        _assert_sanitized(reason)
        card = cards.read_l2(cid)
        if card["id"] != cid or card["revision"] != row["revision"]:
            raise MemoryError("stale_memory_card", "Read the current effective revision before declaring use")
        if stage not in card["stage"] and "all" not in card["stage"]:
            raise MemoryError("invalid_memory_stage", "Stage outside the card's scope")
        seen.add((stage, cid))
        results.append(dict(row, reason=reason, layer=card["layer"]))
    return results


def _cell(value) -> str:
    return escape(str(value)).replace("|", "&#124;").replace("\n", " ").replace("\r", " ").replace("`", "&#96;")


def render_history(events: list[dict]) -> str:
    if not events:
        return "本次计算暂无记忆记录。"
    rows = ["推荐、主动取舍和恢复操作分别列示。取舍由调用方声明，物理结论以原始证据为准。",
            "", "| 序号 | 阶段 | 记录 | 卡片或候选 | 依据 |", "|---|---|---|---|---|"]
    for event in events:
        d = event["detail"]
        action = event["action"]
        label = {"memory_recommend": "推荐", "memory_incident": "异常提示",
                 "memory_recovery": "恢复操作回读", "memory_candidate": "隔离候选",
                 "memory_decision": "声明采纳" if event["status"] == "adopted" else "声明未采纳"}[action]
        ids = d.get("recommended_ids") or [d.get("card_id", "—")]
        ref = d.get("reason") or event["status"]
        if action == "memory_recommend":
            ref = "已返回摘要" if event["status"] == "ok" and d.get("recommended_ids") else "无可用摘要"
        if action in ("memory_incident", "memory_recovery"):
            ref = f"{event['status']} · {d['tx_id']}"
            if d.get("signals"):
                ref += f" · 第 {d['iteration']} 步 · {', '.join(d['signals'])}"
        if action == "memory_candidate":
            ref = f"{ref} {d['related_tx']} / {d['tx_id']}"
        if action == "memory_decision":
            ref = f"{d['layer']} · {d['revision'][:12]} · {ref}"
        cards = ", ".join(f"`{_cell(cid)}`" for cid in ids)
        rows.append(f"| {event['seq']} | {_cell(d['stage'])} | {label} | {cards} | {_cell(ref)} |")
    return "\n".join(rows)
