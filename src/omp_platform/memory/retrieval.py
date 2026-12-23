"""Local, explainable text matching. Only card metadata leaves L1."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import MemoryCard

_STOP_WORDS = frozenset(
    "is it an and or are of the that this for in by on why what when do does did how to "
    "my can should could would we with from into please as at if be will which".split()
)


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _phrases(text: str) -> set[str]:
    # Three consecutive Han characters let an unsegmented question match a longer sentence.
    return {part[i:i+3] for part in re.findall(r"[\u3400-\u9fff]{3,}", text)
            for i in range(len(part)-2)}


def _contains(text: str, term: str) -> bool:
    if term.isascii():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text))
    return term in text


@dataclass(frozen=True)
class Query:
    text: str
    tokens: tuple[str, ...]
    phrases: frozenset[str]
    medium: str | None
    flow_domain: str | None
    exclude_tracer: bool

    @classmethod
    def parse(cls, text: str) -> Query:
        text = normalize(text)
        medium = domain = None
        if re.search(r"液相|液体|水中|水溶液|水流|水管|管道中的水|\b(liquid|aqueous)\b|\bwater(?! vapou?r)\b", text):
            medium = "liquid"
        elif re.search(r"气相|烟气|气体|\bgas\b", text):
            medium = "gas"
        if re.search(r"外流场|外部风|风荷载|风载|绕流|\bexternal flow\b|\bwind load", text):
            domain = "external"
        elif re.search(r"内流场|管内|内部流|烟道内|烟囱内|\binternal flow\b", text):
            domain = "internal"
        parts = re.findall(r"[a-z0-9][a-z0-9_+.-]*|[\u3400-\u9fff]+", text)
        tokens = tuple(dict.fromkeys(p for p in parts if len(p) > 1 and p not in _STOP_WORDS and not p.isdigit()))
        exclude_tracer = bool(re.search(
            r"(?:不含|不加|不注入|不用|无|未加|未注入|不考虑)\s*示踪|\b(?:no|without) (?:a )?tracer\b", text
        ))
        return cls(text, tokens, frozenset(_phrases(text)), medium, domain, exclude_tracer)

    def compatible(self, card: MemoryCard) -> bool:
        return not ((self.exclude_tracer and "tracer-gas" in card.tags)
                    or (self.medium and card.medium and self.medium != card.medium)
                    or (self.flow_domain and card.flow_domain and self.flow_domain != card.flow_domain))

    def matching_aliases(self, card: MemoryCard) -> list[str]:
        return [alias for alias in card.aliases if _contains(self.text, normalize(alias))]

    def score(self, card: MemoryCard) -> tuple[int, list[str]]:
        """Rank exact metadata and aliases ahead of partial and body-only matches."""
        if not self.text:
            return 0, []
        tags = {normalize(t) for t in card.tags}
        head = normalize(" ".join((card.id, card.title, card.summary, *tags)))
        body = normalize(card.body)
        aliases = self.matching_aliases(card)
        score, reasons = 0, []
        if aliases:
            score += 12
            reasons.append("alias:" + max(aliases, key=len))
        if any(_contains(self.text, t) for t in tags):
            score += 8
            reasons.append("tag")
        # A single common word in a multi-word question (e.g. gas in ideal-gas)
        # is weak evidence without a matching tag, alias or another term.
        needed = 2 if len(self.tokens) >= 3 and all(t.isascii() for t in self.tokens) else 1
        head_hits = [t for t in self.tokens if _contains(head, t)]
        if len(head_hits) >= needed:
            score += 6 + min(3, len(head_hits) - 1)
            reasons.append("metadata")
        elif len(head_hits) + sum(_contains(body, t) for t in self.tokens if t not in head_hits) >= needed:
            score += 3
            reasons.append("body")
        if self.phrases and not score:
            hits = self.phrases & _phrases(head)
            if hits:
                score += 3 + min(len(hits), 3)
                reasons.append("phrase")
            elif self.phrases & _phrases(body):
                score += 1
                reasons.append("body_phrase")
        return score, reasons
