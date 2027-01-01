"""Pure caption text-hygiene helpers and prose negation detection.

Extracted from ``backend/routers/captioning.py`` so caption hygiene rules (refusal
stripping, thinking-block detection/stripping, underscore normalisation, hedging-phrase
detection/stripping, tag merging, ``{previous_caption}`` resolution, and prose negation
detection) live in one cohesive service module with zero router dependencies.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from backend.ml import yes_no_logprobs

if TYPE_CHECKING:
    from backend.models.image import Image


# ── Refusal stripping ─────────────────────────────────────────────────────────

_REFUSAL_RE = re.compile(
    r"(I(?:'m| am) (?:sorry|unable|not able)|I cannot|As an AI|I apologize|"
    r"I can't|I won't be able to|[Ss]he (?:is|appears to be) (?:a |an )?(?:fictional|animated|2D|cartoon)|"
    r"This (?:image |photo )?(?:appears|seems) to (?:be depicting|depict)|"
    r"(?:The person|They) (?:appears|seems) to be (?:a |an )?(?:fictional|animated|2D|cartoon|real|identifiable))[^.!?]*[.!?]?",
    re.IGNORECASE,
)


def _strip_refusals(text: str) -> str:
    return _REFUSAL_RE.sub("", text).strip()


# ── Thinking-block detection & stripping ──────────────────────────────────────

# Matches a thinking preamble at the very start of the text (first line only)
_THINKING_PREAMBLE_RE = re.compile(
    r"^(?:Let me (?:think|analyze|consider|examine|look at)"
    r"|I(?:'ll| will) (?:analyze|examine|describe|look at)"
    r"|Alright[,.]?\s+(?:let(?:'s| me)|I(?:'ll| will)))",
    re.IGNORECASE,
)


def _has_thinking(text: str) -> bool:
    after = yes_no_logprobs.answer_after_thinking(text)
    if after is None or after != text.strip():
        return True
    if "\n" in text:
        preamble = text[: text.index("\n")].strip()
        if _THINKING_PREAMBLE_RE.match(preamble):
            return True
    return False


def _strip_thinking(text: str) -> str:
    after = yes_no_logprobs.answer_after_thinking(text)
    if after is None:
        return ""
    text = after
    if "\n" in text:
        preamble, _, rest = text.partition("\n")
        if rest.strip() and _THINKING_PREAMBLE_RE.match(preamble.strip()):
            text = rest.strip()
    return text


# ── Underscore normalisation (word_word → word word in prose) ─────────────────

_UNDERSCORE_RE = re.compile(r"(?<=\w)_(?=\w)")


def _has_underscores(text: str) -> bool:
    return bool(_UNDERSCORE_RE.search(text))


def _normalize_underscores(text: str) -> str:
    return _UNDERSCORE_RE.sub(" ", text)


# ── Hedging-phrase detection & stripping (phrase-level) ───────────────────────

_HEDGE_PREFIX_RE = re.compile(
    r"^(?:"
    r"It (?:appears|seems)(?: to \w+\s*)?"
    r"|It (?:looks|comes across) (?:like |as (?:if |though ))?"
    r"|This (?:appears|seems)(?: to \w+\s*)?"
    r"|This (?:looks|comes across) (?:like |as (?:if |though ))?"
    r"|The (?:image|photo|picture|photograph) (?:appears|seems|looks)(?: to \w+\s*)?"
    r"|(?:Possibly|Likely|Perhaps|Maybe|Presumably),?\s+"
    r"|I (?:believe|think|would say),?\s+"
    r"|It (?:could|might|may) be(?: that)?,?\s+"
    r"|Looking at (?:this image|the image|this),?\s+"
    r"|Upon (?:closer )?(?:inspection|examination),?\s+"
    r")",
    re.IGNORECASE,
)


def _has_hedges(text: str) -> bool:
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if _HEDGE_PREFIX_RE.match(sentence):
            return True
    return False


def _strip_hedges(text: str) -> str:
    def _process(sentence: str) -> str:
        m = _HEDGE_PREFIX_RE.match(sentence)
        if not m:
            return sentence
        remainder = sentence[m.end():].lstrip()
        if not remainder:
            return ""
        return remainder[0].upper() + remainder[1:]

    parts = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(s for s in (_process(p) for p in parts) if s)


# ── Tag merging & prompt placeholder resolution ───────────────────────────────


def _merge_tags_ci(primary: list[str], secondary: list[str]) -> list[str]:
    """Merge two tag lists, deduplicating case-insensitively while preserving
    the original casing of the first kept occurrence."""
    seen: set[str] = set()
    merged: list[str] = []
    for t in primary:
        key = t.lower()
        if key not in seen:
            seen.add(key)
            merged.append(t)
    for t in secondary:
        key = t.lower()
        if key not in seen:
            seen.add(key)
            merged.append(t)
    return merged


PREVIOUS_CAPTION = "{previous_caption}"


def _resolve_prompt(template: str, previous: str) -> str:
    """Fill `{previous_caption}` in a custom prompt with the image's caption.

    The one rule both `/run` and every `/pipeline` step use: the placeholder becomes
    the caption the image held when the job (or step) took its snapshot, and `""`
    for an uncaptioned image. Only the prompt-taking backends (JoyCaption, Ollama,
    OpenAI-compatible) receive the result; the others ignore custom prompts.
    """
    return template.replace(PREVIOUS_CAPTION, previous)


# ── Prose negation detection & flag sync ──────────────────────────────────────

_VISUAL_ABSENCE_NOUNS = (
    r"people|persons?|figures?|humans?|animals?|text|words?|letters?|writing|"
    r"logos?|watermarks?|architecture|buildings?|structures?|furniture|objects?|"
    r"clouds?|trees?|vehicles?|cars?|signs?|shadows?|reflections?|"
    r"clutter|distractions?"
)

# Cheap pre-filter checked before tag-style parsing and the full patterns: every
# branch below requires at least one of these words (or "can't"/"can’t").
# Replacing punctuation (including apostrophes) with spaces and intersecting a
# frozenset skips ~80%+ of clean captions in ~2 µs each during bulk edits.
_NEG_TRIGGER_WORDS = frozenset({
    "no", "not", "without", "none", "nothing", "absence", "devoid",
    "lack", "lacks", "lacking", "free", "cannot",
    "isn", "aren", "wasn", "weren", "couldn", "don", "doesn",
})
_NEG_PUNCT = ',.;:!?()[]{}"\'/\\-*~|<>=+\u2018\u2019\u201c\u201d\u2013\u2014\u2026'
_NEG_PUNCT_TRANS = str.maketrans(_NEG_PUNCT, " " * len(_NEG_PUNCT))

# Multi-sentence prose (e.g. a comma-rich description followed by "There is no text.")
# is always prose even when short comma-separated phrases make `is_tag_like` return True.
_SENTENCE_BREAK_RE = re.compile(r"[.!?][\"'”’)]?\s+[A-Z]")

# Hardcoded linear-time patterns targeting negative visual-absence claims in prose
# captions. Word boundaries prevent substring hits ("nozzle", "noble", "notebook",
# "notice") and "-less" adjectives ("sleeveless", "cloudless") are never matched.
_NEGATION_RE = re.compile(
    r"(?:"
    r"\bthere(?:['’]s|\s+(?:is|are|was|were))\s+no\b"
    r"|\bno\s+(?:visible|apparent|discernible|detectable|recognizable|identifiable|obvious|clear|other|additional)\b"
    rf"|\bwith\s+no\s+(?:signs?\s+of|traces?\s+of|{_VISUAL_ABSENCE_NOUNS})\b"
    r"|\bwithout\s+(?:any|visible|apparent|discernible|detectable|recognizable|identifiable)\b"
    r"|\b(?:absence|devoid)\s+of\b"
    r"|\black(?:s|ing)?\s+(?:any|visible|apparent)\b"
    rf"|\bfree\s+(?:of|from)\s+(?:any\s+)?(?:{_VISUAL_ABSENCE_NOUNS})\b"
    r"|\b(?:not|isn['’]t|aren['’]t|wasn['’]t|weren['’]t)\s+(?:clearly\s+)?(?:visible|present|shown|depicted|included|wearing|holding|carrying|looking)\b"
    r"|\b(?:cannot|can['’]t|could\s+not|couldn['’]t)\s+be\s+seen\b"
    r"|\bnothing\s+(?:else\s+)?(?:is\s+)?(?:visible|in\s+the\s+background|around|nearby)\b"
    r"|\bnone\s+(?:is|are)\s+(?:visible|present|shown)\b"
    rf"|(?:^|[.!?\n])[ \t]*no\s+(?:{_VISUAL_ABSENCE_NOUNS}|other)\b"
    r")",
    re.IGNORECASE,
)

# General "no <word>" absence phrasing in prose (e.g. "no horizon line", "no background",
# "contains no objects"), skipping opening-quoted text and non-absence idioms.
_NO_ANY_RE = re.compile(r"(?<![\"'“‘])\bno\s+(?!longer\b|doubt\b|matter\b)[a-z]", re.IGNORECASE)

# Verb-level absence claims ("does not contain", "isn't any", "are not any", ...).
_NEG_VERB_RE = re.compile(
    r"\b(?:do|does|is|are|was|were)(?:\s+not|n['’]t)\s+(?:contain|show|include|feature|any)\b",
    re.IGNORECASE,
)


def _is_tag_like(text: str) -> bool:
    # Lazy import avoids any circular import with dataset_service/similar_captions_service.
    from backend.services.similar_captions_service import is_tag_like

    return is_tag_like(text)


def has_negations(text: str) -> bool:
    """Return True if a prose caption contains negative visual-absence phrasing.

    Empty/whitespace captions and tag-style captions (e.g. Danbooru/WD14 lists like
    ``1girl, no humans, outdoors``) return False so tag datasets are never flagged.
    """
    if not text or not text.strip():
        return False
    low = text.lower()
    if (
        _NEG_TRIGGER_WORDS.isdisjoint(low.translate(_NEG_PUNCT_TRANS).split())
        and "can't" not in low
        and "can\u2019t" not in low
    ):
        return False
    if "," in text and _is_tag_like(text) and not _SENTENCE_BREAK_RE.search(text):
        return False
    return bool(
        _NEGATION_RE.search(text)
        or _NO_ANY_RE.search(text)
        or _NEG_VERB_RE.search(text)
    )


def sync_negation_flag(img: Image, caption_text: str | None) -> bool:
    """Keep ``img.quality_flags["has_negations"]`` in sync with ``caption_text``.

    Follows the never-mutate-JSON-in-place invariant: copies ``img.quality_flags``
    before mutating and reassigns it. Leaves clean, previously unflagged images
    untouched. Returns whether negative phrasing was detected.
    """
    detected = has_negations(caption_text or "")
    existing = img.quality_flags or {}
    if detected:
        if existing.get("has_negations") is not True:
            flags = dict(existing)
            flags["has_negations"] = True
            img.quality_flags = flags
    elif existing.get("has_negations"):
        flags = dict(existing)
        flags["has_negations"] = False
        img.quality_flags = flags
    return detected
