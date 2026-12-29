"""A yes/no question about an image, read as log-odds from the answer's logprobs
(M12 phase 5b). Pure: no I/O, no client. The logprobs probe asks one with a synthetic
image to see whether a model can answer this way, and the caption check job reuses
`messages` and `read_yes_no` to ask the real thing.

Ported from `backend/scripts/caption_agreement.py` (`VQA_SYSTEM`, `VQA_PROMPTS["plain"]`,
`vqa_ask`), where the wording and the readout were measured.

The score is `log P(yes) - log P(no)` over the first yes/no token's top logprobs, so it is
positive when the model leans yes. A reasoning model may think first; the thinking is
cut off by a small token cap (a model that cannot answer in the cap is `thinking_seen`)
or switched off by `THINKING_OFF`, and a yes or no inside the thinking is not the answer.
Thinking is found three ways: a reasoning field, an inline `</think>`, or a channel format
that writes it into the content before a marker naming the answer's channel.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

SYSTEM = "You answer with exactly one word, yes or no, and nothing else."
QUESTION = 'Does this image show: "{text}"? Answer with one word, yes or no.'
# `QUESTION` with the look-for job's "not this" (M12 batch G, ruling 14), measured by G2d:
# it works, taken literally (docs/dev/analyst/look-for-measurement.md § The "not this" check).
LOOK_FOR_EXCLUDE = 'Does this image show: "{text}"? Do not count {exclude}. Answer with one word, yes or no.'

# Sent as `extra_body` to ask a server not to think. Servers differ on which key they
# read, so both go; one that rejects them with a 4xx is retried without.
THINKING_OFF = {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}
CAP_OFF = 8          # tokens for an answer with thinking off
CAP_THINKING = 4096  # tokens for a model that must think first


@dataclass
class YesNo:
    # log P(yes) - log P(no); None when there is no answer to read.
    logodds: float | None
    # The reply's text, trimmed (for a detail line, never for a score).
    answer: str | None
    finish: str | None
    # The model thought before answering: a reasoning field, an inline `</think>`, or a
    # channel body before the answer's channel marker (`_marker_cut`).
    thought: bool


def look_for_question(phrase: str, exclude: str | None = None) -> str:
    """The "look for" question (M12 batch G). Without `exclude` it is `QUESTION` with the
    phrase, word for word the question G1 measured (docs/dev/analyst/look-for-measurement.md);
    with it, one sentence more, which G2d measured after ruling 14 left it open."""
    if exclude:
        return LOOK_FOR_EXCLUDE.format(text=phrase, exclude=exclude)
    return QUESTION.format(text=phrase)


def messages(data_url: str, text: str, question: str | None = None) -> list[dict]:
    """The messages for one question: `QUESTION` about `text`, or `question` as written when
    given (the look-for question, already formatted)."""
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": data_url}},
            {"type": "text", "text": question if question is not None else QUESTION.format(text=text)},
        ]},
    ]


def _bounded_logodds(py: float | None, pn: float | None, floor: float | None) -> float | None:
    """log(py) - log(pn), where a side the server did not list is bounded above by the
    smallest probability it listed for *another* token (anything unlisted ranks below
    it), so the log-odds stays finite. The floor never comes from the listed side
    itself: a server that lists only the sampled token would otherwise score every
    answer exactly 0. No floor, or neither side listed: no reading."""
    if py is None and pn is None:
        return None
    if py is None:
        py = floor
    if pn is None:
        pn = floor
    if not py or not pn:
        return None
    return math.log(py) - math.log(pn)


# A model that writes its thinking into `content` in a channel format marks where the
# answer starts with one of these (Harmony's final channel, and the `to=user` form of
# `muse-glimmer-30b`). A marker spans several tokens, so it is matched on joined text.
CHANNEL_MARKERS = ("to=user<|message|>", "<|channel|>final<|message|>")


def _marker_cut(text: str) -> tuple[int, bool] | None:
    """The offset just past the last channel marker in `text`, and whether the model
    thought before it; None when there is no marker. A reply that is only the answer
    channel (`to=user<|message|>no`, perhaps behind a `<|start|>assistant` header) did not
    think: thinking is an earlier channel's body, which a `<|message|>` before the marker
    opens. Counting the marker alone as thinking made the probe retry with the large cap
    and label a thinking-off model "thinking on"."""
    found = [(i, m) for m in CHANNEL_MARKERS if (i := text.rfind(m)) != -1]
    if not found:
        return None
    i, m = max(found)
    return i + len(m), "<|message|>" in text[:i]


_THINK_OPEN_RE = re.compile(r"<think(?:ing)?>", re.IGNORECASE)
_THINK_CLOSE_RE = re.compile(r"</think(?:ing)?>", re.IGNORECASE)


def answer_after_thinking(text: str) -> str | None:
    """The answer in a reply's text, past any thinking the server wrote inline: after the
    last `</think>` / `</thinking>` (case-insensitive) or the last channel marker, by the
    cut `read_yes_no` uses. None while the thinking is still open (a `<think>`/`<thinking>`
    never closed, or a channel opened with no answer channel after it), which is a reply
    cut off mid-thought, not an answer."""
    start = 0
    last_close = None
    for m in _THINK_CLOSE_RE.finditer(text):
        last_close = m
    if last_close is not None:
        start = last_close.end()
    if _THINK_OPEN_RE.search(text, start):
        return None
    cut = _marker_cut(text)
    if cut is not None:
        start = max(start, cut[0])
    elif "<|channel|>" in text or "<|message|>" in text:
        return None
    return text[start:].strip()


def read_yes_no(choice) -> YesNo:
    """Read one chat-completion choice (an openai SDK object or any look-alike).

    The content and the tokens are cut by the same rule, each on its own text: past the
    last `</think>` or the last channel marker, whichever ends later. A marker the content
    shows but the tokens do not (a server that sends a special token's text empty) gives
    no reading at all, rather than a score read from the thinking beside an answer that
    looks right."""
    message = getattr(choice, "message", None)
    finish = getattr(choice, "finish_reason", None)
    content = getattr(message, "content", None) or ""
    thought = bool(getattr(message, "reasoning_content", None))

    # The content, for the detail line.
    content_from = 0
    think_at = content.rfind("</think>")
    if think_at != -1:
        content_from, thought = think_at + len("</think>"), True
    in_content = _marker_cut(content)
    if in_content is not None:
        content_from = max(content_from, in_content[0])
        thought = thought or in_content[1]
    answer = content[content_from:].strip()[:20] or None

    # The tokens, for the score. A server that sends its thinking inline puts it before
    # `</think>` or a channel marker; a yes or no in there is not the answer.
    logprobs = getattr(choice, "logprobs", None)
    tokens = list(getattr(logprobs, "content", None) or [])
    texts = [getattr(t, "token", "") or "" for t in tokens]
    keep_from = 0
    ends = [n for n, text in enumerate(texts) if "</think>" in text]
    if ends:
        keep_from, thought = ends[-1] + 1, True
    in_tokens = _marker_cut("".join(texts))
    if in_tokens is not None:
        cut, before = in_tokens
        thought = thought or before
        # The first token that starts at or past the marker's end. A special token is one
        # token, so none straddles the end; one that did would be dropped with its answer,
        # which reads as no answer rather than a wrong one.
        start, past = 0, len(tokens)
        for n, text in enumerate(texts):
            if start >= cut:
                past = n
                break
            start += len(text)
        keep_from = max(keep_from, past)
    tokens = tokens[keep_from:]
    if in_content is not None and in_tokens is None:
        return YesNo(None, answer, finish, thought)

    if finish == "length":
        # Cut off at the token cap: whatever came out is not an answer.
        return YesNo(None, answer, finish, thought)
    first = next((t for t in tokens if (getattr(t, "token", "") or "").strip().lower() in ("yes", "no")), None)
    if first is None:
        return YesNo(None, answer, finish, thought)
    py = pn = None
    others = []  # probabilities of listed tokens that are neither answer: the floor
    for c in getattr(first, "top_logprobs", None) or []:
        p = math.exp(c.logprob)
        word = (c.token or "").strip().lower()
        if word == "yes":
            py = (py or 0.0) + p
        elif word == "no":
            pn = (pn or 0.0) + p
        else:
            others.append(p)
    return YesNo(_bounded_logodds(py, pn, min(others) if others else None), answer, finish, thought)


def thinking_seen(result: YesNo) -> bool:
    """The model was cut off or thought first, so it needs room to think."""
    return result.finish == "length" or result.thought
