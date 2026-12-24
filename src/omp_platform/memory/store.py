"""Progressive L0/L1/L2 Markdown+YAML memory store with explicit overlay overrides."""
from __future__ import annotations

import importlib.resources
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import yaml

from ..security import resolve_confined_path
from .retrieval import BM25Index, Query
from .vectors import vector_hits


def resolve_default_memory_root() -> Path:
    """Resolve canonical memory root: repo `memory/` in dev, falling back to wheel `_bundled_memory/`."""
    repo_candidate = Path(__file__).resolve().parents[3] / "memory"
    if repo_candidate.is_dir():
        return repo_candidate
    try:
        bundled = Path(str(importlib.resources.files("omp_fluent_mcp").joinpath("_bundled_memory")))
        if bundled.is_dir():
            return bundled
    except (ModuleNotFoundError, TypeError, ValueError):
        pass
    return repo_candidate

_REQUIRED_FIELDS = ("id", "kind", "title", "stage", "tags", "summary", "applies_to")
_ALLOWED_KINDS = frozenset(
    {"concept", "preset", "selector", "heuristic", "recipe", "contract", "pitfall", "candidate"}
)
_ALLOWED_STAGES = frozenset({"L0", "L1", "L2", "L3", "L4", "L5", "all"})


class MemoryError(ValueError):
    """Structured error raised when memory card validation or overlay rules fail."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MemoryCard:
    """Parsed Markdown + YAML Frontmatter memory card."""

    id: str
    kind: str
    title: str
    stage: tuple[str, ...]
    tags: tuple[str, ...]
    summary: str
    applies_to: tuple[str, ...]
    body: str
    source_path: str
    layer: str  # "canonical" | "user" | "project"
    aliases: tuple[str, ...] = ()
    medium: str | None = None
    flow_domain: str | None = None
    overrides: str | None = None
    severity: str | None = None
    symptom_patterns: tuple[str, ...] = ()
    code_patterns: tuple[str, ...] = ()
    auto_action: str | None = None
    solver_type: str | None = None
    turbulence: str | None = None
    error_code: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_l0(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "stage": list(self.stage),
            "tags": list(self.tags),
            "summary": self.summary,
            "layer": self.layer,
            "overrides": self.overrides,
            "aliases": list(self.aliases),
            "medium": self.medium,
            "flow_domain": self.flow_domain,
        }

    def to_l2(self) -> dict[str, Any]:
        full = {
            **self.to_l0(),
            "applies_to": list(self.applies_to),
            "severity": self.severity,
            "symptom_patterns": list(self.symptom_patterns),
            "code_patterns": list(self.code_patterns),
            "auto_action": self.auto_action,
            "solver_type": self.solver_type,
            "turbulence": self.turbulence,
            "error_code": self.error_code,
            "body": self.body,
        }
        payload = json.dumps(full, ensure_ascii=False, sort_keys=True).encode()
        return dict(full, revision=hashlib.sha256(payload).hexdigest())


def _as_str_tuple(val: Any, field_name: str) -> tuple[str, ...]:
    if val is None:
        return ()
    if isinstance(val, str):
        return (val.strip(),) if val.strip() else ()
    if isinstance(val, (list, tuple)):
        return tuple(str(x).strip() for x in val if str(x).strip())
    raise MemoryError("invalid_field_type", f"Field {field_name!r} must be a string or list of strings.")


def parse_memory_card(path: str | Path, *, layer: str = "canonical") -> MemoryCard:
    """Parse a Markdown file with YAML frontmatter delimited by `---`."""
    p = Path(path).resolve()
    text = p.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise MemoryError("missing_frontmatter", f"Card {p.name} must begin with YAML frontmatter '---'.")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise MemoryError("unterminated_frontmatter", f"Card {p.name} has unterminated YAML frontmatter.")

    try:
        raw_meta = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        raise MemoryError("invalid_yaml", f"Card {p.name} has invalid YAML frontmatter: {exc}") from exc
    if not isinstance(raw_meta, dict):
        raise MemoryError("invalid_frontmatter", f"Card {p.name} YAML frontmatter must be a mapping.")

    for req in _REQUIRED_FIELDS:
        if req not in raw_meta or raw_meta[req] in (None, ""):
            raise MemoryError("missing_required_field", f"Card {p.name} missing required field {req!r}.")

    card_id = str(raw_meta["id"]).strip()
    kind = str(raw_meta["kind"]).strip().lower()
    if "aliases" in raw_meta:
        aliases = raw_meta["aliases"]
        if (not isinstance(aliases, list)
                or any(not isinstance(a, str) or not a.strip() for a in aliases)
                or len(set(aliases)) != len(aliases)):
            raise MemoryError("invalid_aliases", f"Expected unique, nonempty aliases on {card_id!r}")
    for key, choices in (("medium", ("gas", "liquid")), ("flow_domain", ("internal", "external"))):
        if key in raw_meta and raw_meta[key] not in choices:
            raise MemoryError("invalid_context", f"Invalid {key} on {card_id!r}")
    if kind not in _ALLOWED_KINDS:
        raise MemoryError("invalid_kind", f"Card {card_id!r} has unsupported kind {kind!r}.")

    stages = _as_str_tuple(raw_meta["stage"], "stage")
    bad_stages = [s for s in stages if s not in _ALLOWED_STAGES]
    if not stages or bad_stages:
        raise MemoryError("invalid_stage", f"Card {card_id!r} has unsupported stage values: {bad_stages!r}.")

    known = {
        "aliases", "medium", "flow_domain",
        "id",
        "kind",
        "title",
        "stage",
        "tags",
        "summary",
        "applies_to",
        "overrides",
        "severity",
        "symptom_patterns",
        "code_patterns",
        "auto_action",
        "solver_type",
        "turbulence",
        "error_code",
    }
    extra = {k: v for k, v in raw_meta.items() if k not in known}

    return MemoryCard(
        id=card_id,
        kind=kind,
        title=str(raw_meta["title"]).strip(),
        stage=stages,
        tags=_as_str_tuple(raw_meta["tags"], "tags"),
        summary=str(raw_meta["summary"]).strip(),
        applies_to=_as_str_tuple(raw_meta["applies_to"], "applies_to"),
        body=parts[2].strip(),
        source_path=str(p),
        layer=layer,
        aliases=_as_str_tuple(raw_meta.get("aliases"), "aliases"),
        medium=raw_meta.get("medium"),
        flow_domain=raw_meta.get("flow_domain"),
        overrides=str(raw_meta["overrides"]).strip() if raw_meta.get("overrides") else None,
        severity=str(raw_meta["severity"]).strip() if raw_meta.get("severity") else None,
        symptom_patterns=_as_str_tuple(raw_meta.get("symptom_patterns"), "symptom_patterns"),
        code_patterns=_as_str_tuple(raw_meta.get("code_patterns"), "code_patterns"),
        auto_action=str(raw_meta["auto_action"]).strip() if raw_meta.get("auto_action") else None,
        solver_type=str(raw_meta["solver_type"]).strip() if raw_meta.get("solver_type") else None,
        turbulence=str(raw_meta["turbulence"]).strip() if raw_meta.get("turbulence") else None,
        error_code=str(raw_meta["error_code"]).strip() if raw_meta.get("error_code") else None,
        extra=extra,
    )


def _iter_card_files(root: Path, *, include_candidates: bool = False) -> list[Path]:
    if not root.is_dir():
        return []
    files: list[Path] = []
    for md in sorted(root.rglob("*.md")):
        if md.name.lower() == "readme.md":
            continue
        rel_parts = md.relative_to(root).parts
        if not include_candidates and "candidates" in {p.lower() for p in rel_parts}:
            continue
        files.append(md)
    return files


class MemoryStore:
    """In-memory dynamic L0/L1/L2 memory store supporting canonical + user + project overlays."""

    def __init__(
        self,
        canonical_root: str | Path,
        *,
        user_overlay: str | Path | None = None,
        project_overlay: str | Path | None = None,
        project_slug: str | None = None,
    ) -> None:
        self.canonical_root = Path(canonical_root).resolve()
        self.user_overlay = Path(user_overlay).resolve() if user_overlay else None
        self.project_overlay = Path(project_overlay).resolve() if project_overlay else None
        self.project_slug = project_slug
        self._cards: dict[str, MemoryCard] = {}
        self._effective_by_target: dict[str, MemoryCard] = {}
        self.reload()

    def reload(self) -> None:
        """Scan canonical and overlay directories dynamically (no committed index.json)."""
        cards: dict[str, MemoryCard] = {}
        effective: dict[str, MemoryCard] = {}

        # 1. Canonical layer (omp-public/*)
        for md in _iter_card_files(self.canonical_root, include_candidates=False):
            card = parse_memory_card(md, layer="canonical")
            if card.kind == "candidate":
                continue
            if not card.id.startswith("omp-public/"):
                raise MemoryError(
                    "invalid_namespace",
                    f"Canonical card {card.id!r} must use 'omp-public/' namespace.",
                )
            if card.id in cards:
                raise MemoryError("duplicate_card_id", f"Duplicate canonical card id: {card.id!r}")
            cards[card.id] = card
            effective[card.id] = card

        # 2. Optional user overlay (user/*)
        if self.user_overlay is not None:
            self._load_overlay(
                root=self.user_overlay,
                layer="user",
                expected_prefix="user/",
                cards=cards,
                effective=effective,
            )

        # 3. Optional project overlay (project/<slug>/*)
        if self.project_overlay is not None:
            prefix = f"project/{self.project_slug}/" if self.project_slug else "project/"
            self._load_overlay(
                root=self.project_overlay,
                layer="project",
                expected_prefix=prefix,
                cards=cards,
                effective=effective,
            )

        self._cards = cards
        self._effective_by_target = effective

    @staticmethod
    def _load_overlay(
        *,
        root: Path,
        layer: str,
        expected_prefix: str,
        cards: dict[str, MemoryCard],
        effective: dict[str, MemoryCard],
    ) -> None:
        seen_in_layer: set[str] = set()
        upstream = dict(effective)
        overridden: set[str] = set()
        for md in _iter_card_files(root, include_candidates=False):
            card = parse_memory_card(resolve_confined_path(md, [root], must_exist=True), layer=layer)
            if card.kind == "candidate":
                continue
            if not card.id.startswith(expected_prefix):
                raise MemoryError(
                    "invalid_namespace",
                    f"{layer} overlay card {card.id!r} must start with {expected_prefix!r}.",
                )
            if card.id in seen_in_layer or card.id in cards:
                raise MemoryError("duplicate_card_id", f"Duplicate card id {card.id!r} in {layer} overlay.")
            seen_in_layer.add(card.id)
            cards[card.id] = card
            if card.overrides:
                if card.overrides not in upstream:
                    raise MemoryError(
                        "dangling_override",
                        f"Card {card.id!r} declares overrides={card.overrides!r}, which does not exist upstream.",
                    )
                target = upstream[card.overrides].id
                if target in overridden:
                    raise MemoryError("duplicate_override", f"Conflicting {layer} overrides of {target!r}.")
                overridden.add(target)
                for key, current in list(effective.items()):
                    if current.id == target:
                        effective[key] = card
            effective[card.id] = card

    def build_l0_index(self) -> list[dict[str, Any]]:
        """Return compact L0 catalog of all effective cards (overlays applied)."""
        unique_effective = {card.id: card for card in self._effective_by_target.values()}
        return [card.to_l0() for _, card in sorted(unique_effective.items())]

    def recall_l1(
        self,
        *,
        stage: str | None = None,
        tags: Sequence[str] = (),
        kind: str | None = None,
        query: str | None = None,
        top_k: int = 5,
        context: str = "",
        preferred_tags: Sequence[str] = (),
        excluded_tags: Sequence[str] = (),
        decision: str = "",
        ranking: str = "hybrid",
    ) -> list[dict[str, Any]]:
        """On-demand L1 recall returning Top-K compact summaries matching stage, tags, kind, and query."""
        stage_norm = stage.strip().lower() if stage else None
        tag_set = {t.strip().lower() for t in tags if t.strip()}
        kind_norm = kind.strip().lower() if kind else None
        search = Query.parse(query or "")
        scope = Query.parse(context)
        focus = Query.parse(decision)
        if ranking not in {"hybrid", "lexical", "vector"}:
            raise MemoryError("invalid_ranking", "Expected hybrid, lexical or vector")
        if ranking == "vector" and not search.text:
            raise MemoryError("missing_query", "Vector search requires a query")

        unique_effective = list({card.id: card for card in self._effective_by_target.values()}.values())
        eligible = []
        for card in unique_effective:
            if any(tag in card.tags for tag in excluded_tags):
                continue
            if not search.compatible(card) or not scope.compatible(card):
                continue
            if kind_norm and card.kind != kind_norm:
                continue
            card_stages = {s.lower() for s in card.stage}
            if stage_norm and stage_norm not in card_stages and "all" not in card_stages:
                continue
            if tag_set and not tag_set.intersection(t.lower() for t in card.tags):
                continue
            eligible.append(card)

        vectors = vector_hits(search.text, eligible) if search.text and ranking != "lexical" else {}
        bm25_idx = BM25Index(eligible) if search.text and ranking != "vector" else None
        scored = []
        for card in eligible:
            card_stages = {s.lower() for s in card.stage}
            score, reasons = search.score(card) if ranking != "vector" else (0, [])
            if bm25_idx is not None and score > 0:
                bm25 = bm25_idx.score(search.text, card.id)
                if bm25 > 0:
                    score += min(6.0, bm25)
                    reasons.append(f"bm25:{bm25:.2f}")
            if card.id in vectors:
                similarity = vectors[card.id]
                score += (100 if ranking == "vector" else 10) * similarity
                reasons.append(f"vector:{similarity:.3f}")
            if ranking == "vector":
                if card.id in vectors:
                    scored.append((-score, 0, card.id, dict(card.to_l0(), match_reasons=reasons)))
                continue
            # The current run's specific question can be narrower than the project title.
            if focus.text and focus.matching_aliases(card):
                score += 5
                reasons.append("decision")
            for rank, tag in enumerate(preferred_tags):
                if tag in card.tags:
                    score += max(4, 14 - 2 * rank)
                    reasons.append("context:" + tag)
                    break
            if preferred_tags and card.layer != "canonical" and stage_norm in card_stages:
                score += 10
                reasons.append("private_stage")
            if (search.text or preferred_tags) and not score:
                continue
            if stage_norm and stage_norm in card_stages:
                score += 1
            card_tags = {t.lower() for t in card.tags}
            overlap = len(tag_set & card_tags)
            score += overlap * 3

            priority = {"project": 0, "user": 1, "canonical": 2}[card.layer]
            scored.append((-score, priority, card.id, dict(card.to_l0(), match_reasons=reasons)))

        scored.sort(key=lambda item: item[:3])
        return [item[-1] for item in scored[:max(int(top_k), 0)]]

    def topic_summaries(self, topics, *, stage: str, context: str) -> list[dict]:
        """Resolve known workflow topics through the same effective layers and scope as L1."""
        scope = Query.parse(context)
        hits = {}
        for topic in topics:
            card = self._effective_by_target.get("omp-public/" + topic)
            if card and scope.compatible(card) and ("all" in card.stage or stage in card.stage):
                hits[card.id] = dict(card.to_l0(), match_reasons=["workflow:" + topic])
        return list(hits.values())

    def read_l2(self, card_id: str) -> dict[str, Any]:
        """Read full L2 card body (resolving explicit overrides if an overlay supersedes `card_id`)."""
        if card_id in self._effective_by_target:
            return self._effective_by_target[card_id].to_l2()
        if card_id in self._cards:
            return self._cards[card_id].to_l2()
        raise MemoryError("card_not_found", f"Memory card not found: {card_id!r}")

    def recall_pitfalls(
        self,
        *,
        error_text: str | None = None,
        code_snippet: str | None = None,
        solver_type: str | None = None,
        turbulence: str | None = None,
        error_code: str | None = None,
        top_k: int = 2,
        context: str = "",
    ) -> list[dict[str, Any]]:
        """Precision Top-K pitfall recall with honest keyword fallback for natural-language queries."""
        unique_effective = list({card.id: card for card in self._effective_by_target.values()}.values())
        scope = Query.parse(context)
        symptom = Query.parse(error_text or "")
        pitfall_cards = [card for card in unique_effective if card.kind == "pitfall"
                         and scope.compatible(card) and symptom.compatible(card)]
        scored: list[tuple[int, str, list[str], MemoryCard]] = []

        for card in pitfall_cards:
            score = 0
            reasons: list[str] = []

            if error_text:
                for pat in card.symptom_patterns:
                    try:
                        if re.search(pat, error_text, re.IGNORECASE):
                            score += 10
                            reasons.append(f"symptom:{pat}")
                    except re.error:
                        continue

            if code_snippet:
                for pat in card.code_patterns:
                    try:
                        if re.search(pat, code_snippet, re.IGNORECASE):
                            score += 8
                            reasons.append(f"code:{pat}")
                    except re.error:
                        continue

            if error_code and card.error_code and error_code.strip().lower() == card.error_code.lower():
                score += 10
                reasons.append("error_code_exact")
            if solver_type and card.solver_type and solver_type.strip().lower() == card.solver_type.lower():
                score += 4
                reasons.append("solver_type_match")
            if turbulence and card.turbulence and turbulence.strip().lower() == card.turbulence.lower():
                score += 4
                reasons.append("turbulence_match")

            if score > 0:
                scored.append((score, card.id, reasons, card))

        # Fall back to lexical matches only when no precise match exists.
        if not scored and (error_text or code_snippet):
            stop_words = {
                "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
                "has", "have", "not", "but", "into", "when", "use", "using", "error", "object",
                "can", "did", "does", "all", "any", "new", "old", "get", "set", "run",
            }
            physics_short_allow = {"y+", "sv_y"}
            raw_query = f"{error_text or ''} {code_snippet or ''}".lower()
            tokens = [
                tok
                for tok in dict.fromkeys(re.split(r"[^a-z0-9_./+-]+", raw_query))
                if (len(tok) >= 3 or tok in physics_short_allow) and tok not in stop_words
            ]
            for card in pitfall_cards:
                haystack = f"{card.id} {card.title} {card.summary} {' '.join(card.tags)}".lower()
                word_set = set(re.split(r"[^a-z0-9_./+-]+", haystack))
                matched_tokens = [
                    tok
                    for tok in tokens
                    if (tok in word_set) or (len(tok) >= 5 and tok in haystack)
                ]
                # Require either >=2 distinct keyword hits or a specific delimited technical token hit
                if len(matched_tokens) >= 2 or any("_" in t or "/" in t or "-" in t for t in matched_tokens):
                    kw_score = len(matched_tokens) * 2
                    kw_reasons = [f"keyword_fallback:{t}" for t in matched_tokens[:5]]
                    scored.append((kw_score, card.id, kw_reasons, card))
                elif error_text:
                    # Aliases supplement, rather than suppress, technical hits on other cards.
                    aliases = symptom.matching_aliases(card)
                    if aliases:
                        scored.append((6, card.id, ["alias:" + max(aliases, key=len)], card))

        scored.sort(key=lambda item: (-item[0], item[1]))
        out: list[dict[str, Any]] = []
        for score, _, reasons, card in scored[: max(int(top_k), 0)]:
            out.append(
                {
                    "id": card.id,
                    "layer": card.layer,
                    "title": card.title,
                    "severity": card.severity,
                    "summary": card.summary,
                    "auto_action": card.auto_action,
                    "match_score": score,
                    "match_reasons": reasons,
                    "body": card.body,
                }
            )
        return out
