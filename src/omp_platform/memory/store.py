"""Progressive L0/L1/L2 Markdown+YAML memory store with explicit overlay overrides."""
from __future__ import annotations

import importlib.resources
import hashlib
import json
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import yaml

from ..security import resolve_confined_path
from .retrieval import BM25Index, Query
from .vectors import vector_hits


def resolve_default_memory_root() -> Path:
    """Never interpret an unrelated memory/ adjacent to site-packages as public cards."""
    source = Path(__file__).resolve().parents[2]
    if source.name == "src" and (source.parent / "pyproject.toml").is_file():
        return source.parent / "memory"
    return Path(str(importlib.resources.files("omp_fluent_mcp").joinpath("_bundled_memory")))

_REQUIRED_FIELDS = ("id", "kind", "title", "stage", "tags", "summary", "applies_to")
_ALLOWED_KINDS = frozenset(
    {"concept", "preset", "selector", "heuristic", "recipe", "contract", "pitfall", "candidate"}
)
_ALLOWED_STAGES = frozenset({"L0", "L1", "L2", "L3", "L4", "L5", "all"})
_CARD_ID = re.compile(r"(omp-public|user|project/[a-z0-9][a-z0-9_-]{1,62}|candidate)(?:/[A-Za-z0-9_-]+)+")
_PROFILE_TAG = re.compile(r"v[0-9]{3}-sp[0-9]+|fluent-[0-9]{3}-sp[0-9]+-host")
# Vocabulary of the released knowledge base, not host detection or operation qualification.
DEFAULT_APPLICABILITY = ("v242-sp0",)
_PROFILE_TAGS = frozenset((*DEFAULT_APPLICABILITY, "fluent-242-sp0-host", "all"))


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
    version: int | str | None = None
    base_version: int | str | None = None
    rationale: str | None = None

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
        # Existing declarations bind the exact L2 digest, including the absence of version fields.
        if self.version is not None:
            full["version"] = self.version
        if self.base_version is not None:
            full.update(base_version=self.base_version, rationale=self.rationale)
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


def _version(meta: dict, key: str) -> int | str | None:
    if key not in meta:
        return None
    value = meta[key]
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise MemoryError("invalid_version", f"{key} must be a positive integer or nonempty version label.")


def _override(meta: dict, card_id: str) -> tuple[str | None, int | str | None, str | None]:
    target = meta.get("overrides")
    anchor = meta
    if isinstance(target, dict):
        if set(target) != {"target", "base_version", "rationale"} or "base_version" in meta or "rationale" in meta:
            raise MemoryError("invalid_override", f"Ambiguous or incomplete override on {card_id!r}.")
        anchor = target
        target = anchor["target"]
    if target is not None and (not isinstance(target, str) or not _CARD_ID.fullmatch(target.strip())):
        raise MemoryError("invalid_override", f"Invalid override target on {card_id!r}.")
    base = _version(anchor, "base_version")
    rationale = anchor.get("rationale")
    if "rationale" in anchor and (not isinstance(rationale, str) or not rationale.strip()):
        raise MemoryError("invalid_override", f"Expected a nonempty rationale on {card_id!r}.")
    if base is not None and (target is None or not rationale):
        raise MemoryError("invalid_override", f"A base version needs a target and rationale on {card_id!r}.")
    if target is not None and "version" in meta and base is None:
        raise MemoryError("invalid_override", f"Missing base version on {card_id!r}.")
    return target.strip() if target else None, base, rationale.strip() if rationale else None


def _check_override(card: MemoryCard, upstream: MemoryCard) -> None:
    if (card.version is None and card.base_version is None
            and upstream.version is None and upstream.base_version is None):
        return  # Legacy, explicitly named, unversioned pair.
    if upstream.version is None or card.base_version != upstream.version:
        raise MemoryError("override_version_mismatch", f"{card.id!r} must pin the version of {upstream.id!r}.")


def _applies_to_profile(card: MemoryCard) -> bool:
    """Only explicit Fluent selectors restrict the profile; other tags (e.g. windows) are orthogonal."""
    restricted = False
    for token in card.applies_to:
        tag = token.casefold()
        if tag in _PROFILE_TAGS:
            return True
        if _PROFILE_TAG.fullmatch(tag):
            restricted = True
    return not restricted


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
    namespace = _CARD_ID.fullmatch(card_id)
    if not namespace or raw_meta.get("namespace", namespace[1]) != namespace[1]:
        raise MemoryError("invalid_namespace", f"Invalid memory namespace or card ID: {card_id!r}")
    kind = str(raw_meta["kind"]).strip().lower()
    target, base_version, rationale = _override(raw_meta, card_id)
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
        "version",
        "base_version",
        "rationale",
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
        overrides=target,
        version=_version(raw_meta, "version"),
        base_version=base_version,
        rationale=rationale,
        severity=str(raw_meta["severity"]).strip() if raw_meta.get("severity") else None,
        symptom_patterns=_as_str_tuple(raw_meta.get("symptom_patterns"), "symptom_patterns"),
        code_patterns=_as_str_tuple(raw_meta.get("code_patterns"), "code_patterns"),
        auto_action=str(raw_meta["auto_action"]).strip() if raw_meta.get("auto_action") else None,
        solver_type=str(raw_meta["solver_type"]).strip() if raw_meta.get("solver_type") else None,
        turbulence=str(raw_meta["turbulence"]).strip() if raw_meta.get("turbulence") else None,
        error_code=str(raw_meta["error_code"]).strip() if raw_meta.get("error_code") else None,
        extra=extra,
    )


def _card_root(path: str | Path) -> Path:
    root = Path(path).absolute()
    return resolve_confined_path(root, [root.parent])


def _iter_card_files(root: Path) -> Iterator[Path]:
    if root.name.casefold() == "candidates" or not root.is_dir():
        return
    for path in sorted(root.iterdir()):
        if path.name.casefold() in ("candidates", "readme.md"):
            continue
        info = path.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise MemoryError("invalid_memory_path", "Linked memory entries are not allowed.")
        if stat.S_ISDIR(info.st_mode):
            yield from _iter_card_files(path)
        elif path.suffix.casefold() == ".md":
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise MemoryError("invalid_memory_path", "Memory cards must be unaliased regular files.")
            yield path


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
        if (project_overlay is None) != (project_slug is None):
            raise MemoryError("invalid_memory_scope", "Specify a project overlay and its slug together.")
        if project_slug is not None:
            from ..project.manager import validate_project_slug
            project_slug = validate_project_slug(project_slug)
        self.canonical_root = _card_root(canonical_root)
        self.user_overlay = _card_root(user_overlay) if user_overlay is not None else None
        self.project_overlay = _card_root(project_overlay) if project_overlay is not None else None
        self.project_slug = project_slug
        self._effective_by_target: dict[str, MemoryCard] = {}
        self.reload()

    def reload(self) -> None:
        """Scan canonical and overlay directories dynamically (no committed index.json)."""
        effective: dict[str, MemoryCard] = {}
        for root, layer, prefix in (
            (self.canonical_root, "canonical", "omp-public/"),
            (self.user_overlay, "user", "user/"),
            (self.project_overlay, "project", f"project/{self.project_slug}/"),
        ):
            if root is not None:
                self._load_layer(root, layer, prefix, effective)
        self._effective_by_target = effective

    @staticmethod
    def _load_layer(
        root: Path,
        layer: str,
        expected_prefix: str,
        effective: dict[str, MemoryCard],
    ) -> None:
        # Resolve all overrides against the previous layer, never against a sibling.
        additions: dict[str, MemoryCard] = {}
        replacements: dict[str, MemoryCard] = {}
        for md in _iter_card_files(root):
            if layer != "canonical":
                md = resolve_confined_path(md, [root], must_exist=True)
            card = parse_memory_card(md, layer=layer)
            if card.kind == "candidate" or card.extra.get("quarantined"):
                continue
            if not card.id.startswith(expected_prefix):
                raise MemoryError("invalid_namespace", f"{layer} card {card.id!r} must start with {expected_prefix!r}.")
            if not _applies_to_profile(card):
                continue
            if card.id in additions:
                raise MemoryError("duplicate_card_id", f"Duplicate card id {card.id!r} in {layer} layer.")
            additions[card.id] = card
            if card.overrides:
                upstream = effective.get(card.overrides)
                if upstream is None:
                    raise MemoryError(
                        "dangling_override",
                        f"Card {card.id!r} declares overrides={card.overrides!r}, which does not exist upstream.",
                    )
                if upstream.id in replacements:
                    raise MemoryError("duplicate_override", f"Conflicting {layer} overrides of {upstream.id!r}.")
                _check_override(card, upstream)
                replacements[upstream.id] = card
        if replacements:
            for key, current in effective.items():
                if current.id in replacements:
                    effective[key] = replacements[current.id]
        effective.update(additions)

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
