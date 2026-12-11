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
"""
from __future__ import annotations

import math
from dataclasses import dataclass

SYSTEM = "You answer with exactly one word, yes or no, and nothing else."
QUESTION = 'Does this image show: "{text}"? Answer with one word, yes or no.'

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
    # The model thought before answering (an inline `</think>` or a reasoning field).
    thought: bool


def messages(data_url: str, text: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": data_url}},
            {"type": "text", "text": QUESTION.format(text=text)},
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


def _after_last_marker(text: str) -> int | None:
    """The offset just past the last channel marker in `text`, or None."""
    ends = [i + len(m) for m in CHANNEL_MARKERS if (i := text.rfind(m)) != -1]
    return max(ends) if ends else None


def read_yes_no(choice) -> YesNo:
    """Read one chat-completion choice (an openai SDK object or any look-alike)."""
    message = getattr(choice, "message", None)
    finish = getattr(choice, "finish_reason", None)
    content = getattr(message, "content", None) or ""
    thought = bool(getattr(message, "reasoning_content", None))
    marked = _after_last_marker(content)
    if marked is not None:
        content = content[marked:]
        thought = True
    answer = content.strip()[:20] or None
    logprobs = getattr(choice, "logprobs", None)
    tokens = list(getattr(logprobs, "content", None) or [])
    # A server that sends its thinking inline puts it before `</think>`; a yes or no in
    # there is not the answer.
    ends = [n for n, t in enumerate(tokens) if "</think>" in (getattr(t, "token", "") or "")]
    if ends:
        tokens = tokens[ends[-1] + 1:]
        thought = True
    # The same for channel-format thinking: keep only the tokens that start at or after
    # the end of the last marker in the joined token text.
    texts = [getattr(t, "token", "") or "" for t in tokens]
    cut = _after_last_marker("".join(texts))
    if cut is not None:
        start = 0
        for n, text in enumerate(texts):
            if start >= cut:
                tokens = tokens[n:]
                break
            start += len(text)
        else:
            tokens = []
        thought = True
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
