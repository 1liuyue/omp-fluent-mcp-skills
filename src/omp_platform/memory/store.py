"""Progressive L0/L1/L2 Markdown+YAML memory store with explicit overlay overrides."""
from __future__ import annotations

import importlib.resources
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import yaml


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
        }

    def to_l2(self) -> dict[str, Any]:
        return {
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
    if kind not in _ALLOWED_KINDS:
        raise MemoryError("invalid_kind", f"Card {card_id!r} has unsupported kind {kind!r}.")

    stages = _as_str_tuple(raw_meta["stage"], "stage")
    bad_stages = [s for s in stages if s not in _ALLOWED_STAGES]
    if not stages or bad_stages:
        raise MemoryError("invalid_stage", f"Card {card_id!r} has unsupported stage values: {bad_stages!r}.")

    known = {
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
        if not include_candidates and "candidates" in rel_parts:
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
        for md in _iter_card_files(root, include_candidates=False):
            card = parse_memory_card(md, layer=layer)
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
                if card.overrides not in effective and card.overrides not in cards:
                    raise MemoryError(
                        "dangling_override",
                        f"Card {card.id!r} declares overrides={card.overrides!r}, which does not exist upstream.",
                    )
                # Update direct target and any upstream canonical alias currently pointing to card.overrides
                for key, current in list(effective.items()):
                    if key == card.overrides or current.id == card.overrides:
                        effective[key] = card
                effective[card.overrides] = card
            else:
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
    ) -> list[dict[str, Any]]:
        """On-demand L1 recall returning Top-K compact summaries matching stage, tags, kind, and query."""
        stage_norm = stage.strip().lower() if stage else None
        tag_set = {t.strip().lower() for t in tags if t.strip()}
        kind_norm = kind.strip().lower() if kind else None
        q_tokens = [tok for tok in re.split(r"[\s,;/]+", (query or "").strip().lower()) if tok]

        unique_effective = list({card.id: card for card in self._effective_by_target.values()}.values())
        scored: list[tuple[int, str, MemoryCard]] = []
        for card in unique_effective:
            if kind_norm and card.kind != kind_norm:
                continue
            card_stages = {s.lower() for s in card.stage}
            if stage_norm and stage_norm not in card_stages and "all" not in card_stages:
                continue

            score = 1
            if stage_norm and stage_norm in card_stages:
                score += 4
            card_tags = {t.lower() for t in card.tags}
            overlap = len(tag_set & card_tags)
            if tag_set and overlap == 0:
                continue
            score += overlap * 3

            haystack = f"{card.id} {card.title} {card.summary} {' '.join(card.tags)}".lower()
            if q_tokens:
                hits = sum(1 for tok in q_tokens if tok in haystack)
                if hits == 0:
                    continue
                score += hits * 2

            # Prefer project > user > canonical when scores tie
            if card.layer == "project":
                score += 2
            elif card.layer == "user":
                score += 1

            scored.append((score, card.id, card))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [card.to_l0() for _, _, card in scored[: max(int(top_k), 0)]]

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
    ) -> list[dict[str, Any]]:
        """Precision Top-K pitfall recall with honest keyword fallback for natural-language queries."""
        unique_effective = list({card.id: card for card in self._effective_by_target.values()}.values())
        pitfall_cards = [card for card in unique_effective if card.kind == "pitfall"]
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

        # Two-stage recall: only fall back to lexical keyword scoring when exact regex/tuple recall yields nothing.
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

        scored.sort(key=lambda item: (-item[0], item[1]))
        out: list[dict[str, Any]] = []
        for score, _, reasons, card in scored[: max(int(top_k), 0)]:
            out.append(
                {
                    "id": card.id,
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
