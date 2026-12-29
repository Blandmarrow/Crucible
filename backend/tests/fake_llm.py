"""A fake OpenAI-compatible LLM server, shared by pytest and the Playwright e2e suite.

One handler, three adapters, on the pattern of `fake_comfy.py`. `FakeLLM.handle`
holds all the behaviour and knows no HTTP library: it returns a `Plan`, a status,
headers and a list of parts (bytes, `Pause`, `Stall`), and each adapter plays the
parts its own way. That is what lets one handler stream both in-process and over a
socket.

- `openai_client()` — a real `AsyncOpenAI` whose `http_client` runs on
  `sdk_transport()`. The SDK is built on `httpx2`, so an `httpx` transport cannot
  reach it; the adapter builds its mock transport from whichever flavour the
  installed SDK uses. The `fake_llm` fixture in `conftest.py` patches
  `openai_compat_captioner.make_client` to return this client.
- `transport()` — an `httpx.MockTransport`, for code on plain `httpx`
  (`run_service._LLM_TRANSPORT`). Its handler is async: async clients only.
- `serve()` — a stdlib HTTP server on a real port, for the e2e suite, whose backend
  is a separate process (`python -m backend.tests.fake_llm --port 8197`).

**Self-contained on purpose.** This module imports only the stdlib and httpx at
import time, and `openai` lazily inside `openai_client()`; never `conftest`, which
imports the app. It is not named `test_*`, so pytest does not collect it.

What it models:

- `GET /models` and `POST /chat/completions`, with or without a `/v1` prefix, plain
  and `stream: true`. A stream is SSE `data:` chunks ending in `data: [DONE]`; with
  `stream_options.include_usage` a last chunk carries `usage` and empty `choices`,
  as OpenAI sends it. Usage is a deterministic estimate, one token per four
  characters of message text; image parts are accepted and not counted.
- **Recording.** Every request lands in `requests` (method, path, lower-cased
  headers, parsed JSON body), the record privacy tests read. `GET /_fake/requests`
  serves it to e2e specs; `/_fake/*` requests are not recorded themselves.
- **Scripted replies.** A test pushes `Reply` objects onto `replies`, used first in
  order. Otherwise a marker in the **last user message** picks a preset (`PRESETS`),
  so a browser spec chooses one through the prompt text alone: `[[fake:refusal]]`,
  `[[fake:empty]]`, `[[fake:length]]`, `[[fake:notes]]`, `[[fake:notes-malformed]]`,
  `[[fake:settings]]`, `[[fake:settings-malformed]]`,
  `[[fake:actions]]`, `[[fake:actions-malformed]]`, `[[fake:caption-action]]`,
  `[[fake:recaption-action]]`,
  `[[fake:check-action]]`, `[[fake:label-action]]`, `[[fake:look-for-action]]`
  (`look_for "red" all`), `[[fake:caption-edit]]`
  (`replace_text "cat" "dog" all`), `[[fake:content-groups]]`,
  `[[fake:content-groups-phrases]]`, `[[fake:tool]]`, `[[fake:docs]]` (calls `search_docs`
  and `read_doc`, then cites `[[doc:captioning#delimiter-mode]]` and `[[doc:no-such-page]]`),
  `[[fake:refs]]` (calls `sample_captions` and
  `count_images`, whose answer quotes their numbered images and filter), `[[fake:view]]`
  (calls `view_images` with `{}`), `[[fake:search-visual]]` (calls `search_visual` with
  example image 1 at balanced strictness), `[[fake:near-dupes]]` (calls
  `find_near_duplicates` and cites the returned extras and all-members fixed sets plus an
  `add_label` action on the extras),
  `[[fake:no-usage]]`, `[[fake:cached]]` (its usage says 12 of the prompt's tokens came
  from a prompt cache), `[[fake:no]]` (a caption
  check's "no", with logprobs, for the one image whose caption carries it),
  `[[fake:slow]]`, `[[fake:stall]]`,
  `[[fake:429]]`, `[[fake:500]]`, `[[fake:401]]`, `[[fake:overflow]]` (llama.cpp's 400
  for a request too big for its context), `[[fake:context-full]]` (cut off at `length`
  well under the request's `max_tokens`, as a full context ends a reply). `length`
  reports the request's `max_tokens` as its completion tokens, as a real cut-off at Max
  tokens does. No marker gives `FAKE_REPLY`. An unknown marker is a 400 naming it, so a
  typo fails loudly.
- **Context sizes, off by default.** `n_ctx` maps a model to a size listed as its
  `meta.n_ctx` on `/models`, as llama.cpp-style servers do; `slots_n_ctx` serves `/slots`
  and `/props` with that size (404 while None). See `services/context_window.py`.
- **Slow and stalled replies, plain or streamed.** `Reply.chunk_delay` spaces a
  stream's chunks; a plain reply waits the same total before it answers. A stall
  sends nothing more (a stream: after `stall_after` content chunks; a plain reply:
  nothing at all) until the client gives up or `Reply.stall_seconds` pass. A stream
  then ends with no finish chunk and no `[DONE]`; a plain request's connection is
  dropped unanswered.
- **The client's read timeout is honoured in-process too.** A mock transport would
  otherwise ignore it, so a wait longer than the request's read timeout raises the
  transport's `ReadTimeout`, which the SDK reports as `APITimeoutError` — what a
  real socket gives.
- **How each chat completion ended** is appended to `endings`, the same way in both
  adapters: `done` (fully delivered), `client_gone` (the client cancelled, closed the
  stream, disconnected or timed out first) or `timeout` (a stall ran its course). A
  cancel test reads it to prove the stream was dropped.

- **Logprobs, scripted only.** `Reply.logprobs` is the `choices[0].logprobs.content` list
  (`{"token", "logprob", "top_logprobs": [...]}`), sent plain and streamed (on the finish
  chunk). A request with `logprobs: true` that nothing else answered gets a confident
  `yes` (`YES_LOGPROBS`), which is what lets the logprobs probe pass without scripting,
  except a question about a bare colour (`Does this image show: "red"?`), answered by
  the image's centre pixel (`_colour_answer`), so a look-for run gets yeses and noes.
- **The vision check is answered by looking** (`_vision_answer`): an unscripted request
  that asks the check's question with an image gets the drawn colour and shape, read from
  the image's pixels, so the check passes in e2e as it would on a model that sees.
- **`view_images`' pixels are looked at too** (`_seen_colours`): a user message right
  after tool messages is read as part of the tool answer (batch F3), and the reply names
  each image's centre colour after its `[[image:N]]`: "I see: image 3 red". Every other
  image part is accepted and ignored.

What it does not model: the legacy `/completions` endpoint, `n > 1`, sampling,
response formats (a JSON-mode request gets the scripted text as is), and any check of
the API key.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import re
import select
import socket
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

import httpx

FAKE_REPLY = "A plain test image, described by the fake LLM server."
DEFAULT_MODELS = ("fake-chat", "fake-vision")

REFUSAL_TEXT = "I'm sorry, but I can't help with that request."
LENGTH_TEXT = "The dataset has forty images, and the most pressing problem for your goal is"
NOTES_TEXT = (
    "The short captions are the main problem; I would note the resolution decision.\n\n"
    "```crucible-notes\n"
    "add decision: Dropped images under 768px; the LoRA trains at 1024.\n"
    "add open_item: Re-caption the twelve captions under five tokens.\n"
    "```\n"
)
NOTES_MALFORMED_TEXT = (
    "Here is what I would record.\n\n"
    "```crucible-notes\n"
    "add decison Dropped the blurry images\n"
    "remove open_item three\n"
    "???\n"
    "add\n"
)  # misspelt op, a word for a number, junk, an op with no text, and no closing fence
SETTINGS_TEXT = (
    "Agreed: I would record those.\n\n"
    "```crucible-notes\n"
    "set goal: A LoRA of the character Pip.\n"
    "set target_resolution: 1024\n"
    "set license: CC-BY-4.0\n"
    "dismiss small_dataset: It is a test set; its size does not matter.\n"
    "set caption_token_limit: 512\n"
    "```\n"
)  # the token limit last, so the dismissal keeps its place at index 3
SETTINGS_MALFORMED_TEXT = (
    "```crucible-notes\n"
    "set name: Pip\n"
    "set target_resolution: 20\n"
    "set caption_token_limit: 8\n"
    "set license: my own licence\n"
    "dismiss small_dataset\n"
    "dismiss not_a_finding: no such finding\n"
    "```\n"
)  # an unknown field, a resolution and a token limit out of range, free text for a licence,
# a dismissal with no reason, and a finding the context never showed

ACTIONS_TEXT = (
    "Nothing here has been scored yet, so scoring comes first.\n\n"
    "```crucible-actions\n"
    "score unscored_technical\n"
    "- Score: [[finding:unscored_aesthetic]]\n"
    "```\n"
)
THRESHOLD_ACTION_TEXT = (
    "Lowering the blur threshold to 150 will keep only genuinely soft images flagged across all datasets.\n\n"
    "```crucible-actions\n"
    "set_threshold blur_threshold 150\n"
    "```\n"
)
CAPTION_ACTION_TEXT = (
    "Some images have no caption yet.\n\n"
    "```crucible-actions\n"
    "caption_uncaptioned [[finding:uncaptioned]]\n"
    "```\n"
)
RECAPTION_ACTION_TEXT = (
    "Here is a multi-line recaption prompt that rewrites each caption.\n\n"
    "```crucible-recaption\n"
    "scope: all\n"
    "prompt:\n"
    "Describe the main subject and lighting in two short sentences.\n"
    "Refine the existing caption accurately: {previous_caption}\n"
    "```\n"
)
CHECK_ACTION_TEXT = (
    "Some captions have not been checked against their images.\n\n"
    "```crucible-actions\n"
    "check_captions [[finding:captions_unchecked]]\n"
    "```\n"
)
LABEL_ACTION_TEXT = (
    "Mark the images with no caption so you can find them later.\n\n"
    "```crucible-actions\n"
    'add_label "needs review" [[finding:uncaptioned]]\n'
    "```\n"
)
LOOK_FOR_ACTION_TEXT = (
    "I can ask the vision model which images show it.\n\n"
    "```crucible-actions\n"
    'look_for "red" all\n'
    "```\n"
)
CAPTION_EDIT_TEXT = (
    "Say dog rather than cat everywhere.\n\n"
    "```crucible-actions\n"
    'replace_text "cat" "dog" all\n'
    "```\n"
)
CONTENT_GROUPS_TEXT = (
    "Here is a custom content-group setup based on those examples.\n\n"
    "```crucible-content-groups\n"
    "strictness: balanced\n"
    'add "Alpha" | examples: images:1\n'
    'add "Beta" | examples: images:2\n'
    "```\n"
)
CONTENT_GROUPS_PHRASES_TEXT = (
    "Here is a phrase-based custom content group.\n\n"
    "```crucible-content-groups\n"
    'add "Sunsets" | phrases: sunset sky\n'
    "```\n"
)
INVENTED_REF_TEXT = "Take a look at [[filter:1]] and [[image:99]] for those matches."
ACTIONS_MALFORMED_TEXT = (
    "I would fix these.\n\n"
    "```crucible-actions\n"
    "rescore unscored_technical\n"
    "score blurry\n"
    "score unscored_everything\n"
    "score unscored_technical please\n"
    "score\n"
)  # an unknown action, a finding score does not take, an unknown finding, extra words,
# no finding, and no closing fence: nothing in it becomes an action

_MARKER_RE = re.compile(r"\[\[fake:([a-z0-9-]+)\]\]")
_MODELS_PATHS = ("/models", "/v1/models")
_CHAT_PATHS = ("/chat/completions", "/v1/chat/completions")
# llama.cpp's own routes, at the server root.
_SLOTS_PATH = "/slots"
_PROPS_PATH = "/props"


@dataclass
class Pause:
    """Wait this long before the next part."""
    seconds: float


@dataclass
class Stall:
    """Send nothing more until the client gives up or `seconds` pass, then end."""
    seconds: float


@dataclass
class Gate:
    """Deterministic in-process pause: signal `entered` when reached, then wait for
    `release` (honouring the client's read timeout)."""
    entered: asyncio.Event | None = None
    release: asyncio.Event | None = None


@dataclass
class Plan:
    """What one request is answered with, free of any HTTP library. A plain plan's
    parts are its waits followed by its body; a streamed plan's interleave them."""
    status: int
    headers: dict[str, str]
    parts: list = field(default_factory=list)  # bytes | Pause | Stall | Gate
    streaming: bool = False
    chat: bool = False  # a chat completion: its ending is recorded

    def body(self) -> bytes:
        return b"".join(p for p in self.parts if isinstance(p, bytes))

    def waits(self) -> list:
        return [p for p in self.parts if not isinstance(p, bytes)]


@dataclass
class ToolCall:
    name: str
    arguments: str = "{}"  # a JSON string, as the API carries it


@dataclass
class Reply:
    """One scripted answer to a chat completion."""
    text: str = FAKE_REPLY
    finish_reason: str = "stop"
    tool_calls: list[ToolCall] | None = None
    usage: bool = True  # False: no usage, even when the request asks for it
    status: int = 200
    error: dict | list | None = None  # the body of a non-200: OpenAI-shaped, or Gemini's list
    chunk_size: int = 8  # characters per streamed content chunk
    chunk_delay: float = 0.0
    stall_after: int | None = None  # content chunks streamed before a stall (capped at all of them)
    stall_seconds: float = 60.0
    # `choices[0].logprobs.content`: [{"token", "logprob", "top_logprobs": [{"token", "logprob"}]}].
    logprobs: list[dict] | None = None
    # The usage's `prompt_tokens` and `completion_tokens`, when not the text's own estimate.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    # The usage's `prompt_tokens_details.cached_tokens`: input read from a prompt cache.
    # None leaves the field out, as a server that does not report it does.
    cached_tokens: int | None = None
    # Deterministic in-process Event gate: sets `on_enter` when the reply reaches the
    # pause point (before the body on plain replies, after the first content chunk on
    # streamed replies) and awaits `gate` if set (honouring the client's read timeout).
    on_enter: asyncio.Event | None = None
    gate: asyncio.Event | None = None


YES_LOGPROBS = [{
    "token": "yes", "logprob": -0.03,
    "top_logprobs": [{"token": "yes", "logprob": -0.03}, {"token": "no", "logprob": -3.6}],
}]
# The mirror image, for `[[fake:no]]`: a caption check's "no" for the one image whose
# caption carries the marker.
NO_LOGPROBS = [{
    "token": "no", "logprob": -0.05,
    "top_logprobs": [{"token": "no", "logprob": -0.05}, {"token": "yes", "logprob": -3.0}],
}]


def _error(status: int, message: str, type_: str, code: str | None) -> Reply:
    return Reply(status=status, error={"error": {"message": message, "type": type_, "param": None, "code": code}})


def _first_tool(body: dict) -> Reply:
    """Call the first tool the request offers, with empty arguments."""
    tools = body.get("tools") or []
    if not tools:
        return Reply(text="[[fake:tool]] needs a request that offers tools.")
    name = (tools[0].get("function") or {}).get("name") or "unnamed"
    return Reply(text="", tool_calls=[ToolCall(name)], finish_reason="tool_calls")


def _ref_tools(body: dict) -> Reply:
    """Call the two tools that number things, `sample_captions` and `count_images`, in one
    round, for the chat's image and filter chips (docs/dev/analyst/refs.md)."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    calls = [c for c in (ToolCall("sample_captions", "{}"),
                         ToolCall("count_images", json.dumps({"filter": {"captioned": False}})))
             if c.name in offered]
    if not calls:
        return Reply(text="[[fake:refs]] needs a request that offers sample_captions or count_images.")
    return Reply(text="", tool_calls=calls, finish_reason="tool_calls")


def _view_tool(body: dict) -> Reply:
    """Call `view_images` with no scope, a sample of the whole dataset (batch F3)."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "view_images" not in offered:
        return Reply(text="[[fake:view]] needs a request that offers view_images.")
    return Reply(text="", tool_calls=[ToolCall("view_images", "{}")], finish_reason="tool_calls")


def _docs_tools(body: dict) -> Reply:
    """Call `search_docs` and `read_doc` in round 1 for the user-documentation lookup flow."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "search_docs" not in offered or "read_doc" not in offered:
        return Reply(text="[[fake:docs]] needs a request that offers search_docs and read_doc.")
    return Reply(
        text="",
        tool_calls=[
            ToolCall("search_docs", json.dumps({"query": "delimiter mode"})),
            ToolCall("read_doc", json.dumps({"doc": "captioning", "section": "delimiter-mode"})),
        ],
        finish_reason="tool_calls",
    )


def _search_visual_tool(body: dict) -> Reply:
    """Call `search_visual` with example image 1 at balanced strictness (torch-free)."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "search_visual" not in offered:
        return Reply(text="[[fake:search-visual]] needs a request that offers search_visual.")
    return Reply(
        text="",
        tool_calls=[ToolCall("search_visual", json.dumps({"example_images": [1], "strictness": "balanced"}))],
        finish_reason="tool_calls",
    )


def _visual_set_tool(body: dict) -> Reply:
    """Decision 25 Step 6: call `search_visual` with example image 1 and a small `limit`
    so the fixed set holds more matches than the preview list, then cite its `[[filter:N]]`
    and propose `add_label` on the whole set."""
    offered = {t["function"]["name"] for t in body.get("tools") or [] if isinstance(t, dict) and "function" in t}
    if "search_visual" not in offered:
        return Reply(text="[[fake:visual-set]] needs a request that offers search_visual.")
    return Reply(
        text="",
        tool_calls=[ToolCall("search_visual", json.dumps({
            "example_images": [1], "strictness": "balanced", "limit": 4,
        }))],
        finish_reason="tool_calls",
    )


def _near_dupes_tool(body: dict) -> Reply:
    """Decision 25 Step 7: call `find_near_duplicates` at 0.96, then cite the returned
    extras and all-members fixed sets and propose `add_label` on the extras."""
    offered = {t["function"]["name"] for t in body.get("tools") or [] if isinstance(t, dict) and "function" in t}
    if "find_near_duplicates" not in offered:
        return Reply(text="[[fake:near-dupes]] needs a request that offers find_near_duplicates.")
    return Reply(
        text="",
        tool_calls=[ToolCall("find_near_duplicates", json.dumps({"similarity_min": 0.96}))],
        finish_reason="tool_calls",
    )


def _narrow_filter_tool(body: dict) -> Reply:
    """Decision 25 Step 5 E2E helper: round 0 calls `breakdown(by='look_for')`; round 1
    (handled in `_pick`) reads the returned `noes: [[filter:N]]` and calls `count_images`
    combining `filter_number=N` with subfolder `ep01` and two score bounds."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "breakdown" not in offered or "count_images" not in offered:
        return Reply(text="[[fake:narrow-filter]] needs breakdown and count_images.")
    return Reply(
        text="",
        tool_calls=[ToolCall("breakdown", json.dumps({"by": "look_for"}))],
        finish_reason="tool_calls",
    )


def _make_set_tool(body: dict) -> Reply:
    """Decision 25 Step 8 E2E helper: round 0 creates 4 component filters (`scene_a`,
    `scene_b`, two-score bounds, `has_watermark`); round 1 calls `make_set` combining
    them with `all_of`, `any_of`, `none_of`, `rank_by`, `take=2`, `per='folder'`; round 2
    cites `[[filter:N]]` and proposes `add_label "curated" filter:N`."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "count_images" not in offered or "make_set" not in offered:
        return Reply(text="[[fake:make-set]] needs count_images and make_set.")
    return Reply(
        text="",
        tool_calls=[
            ToolCall("count_images", json.dumps({"filter": {"subfolder": "scene_a"}})),
            ToolCall("count_images", json.dumps({"filter": {"subfolder": "scene_b"}})),
            ToolCall("count_images", json.dumps({
                "filter": {
                    "scores": [
                        {"field": "aesthetic_score", "min": 7},
                        {"field": "blur_score", "min": 120},
                    ],
                },
            })),
            ToolCall("count_images", json.dumps({"filter": {"quality_flag": "has_watermark"}})),
        ],
        finish_reason="tool_calls",
    )


def _filter_actions_tool(body: dict) -> Reply:
    """Decision 25 Step 10 E2E helper: round 0 counts subfolder `batch1` into `[[filter:N]]`;
    round 1 proposes `score`, `check_captions`, and `move_to_rejects` on `filter:N`."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "count_images" not in offered:
        return Reply(text="[[fake:filter-actions]] needs count_images.")
    return Reply(
        text="",
        tool_calls=[ToolCall("count_images", json.dumps({"filter": {"subfolder": "batch1"}}))],
        finish_reason="tool_calls",
    )


def _folder_action_tool(body: dict) -> Reply:
    """Decision 25 Step 11 E2E helper: round 0 counts uncaptioned images into `[[filter:N]]`;
    round 1 proposes `move_to_folder "curated/picks" filter:N`."""
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    if "count_images" not in offered:
        return Reply(text="[[fake:folder-action]] needs count_images.")
    return Reply(
        text="",
        tool_calls=[ToolCall("count_images", json.dumps({"filter": {"captioned": False}}))],
        finish_reason="tool_calls",
    )


def _plan_guide_round0(marker: str) -> Callable[[dict], Reply]:
    """M13 Phase 4 E2E helper: round 0 calls `get_guide("plan")`; round 1 (in `_pick`)
    calls `propose_plan` with the preset's steps."""
    def _fn(body: dict) -> Reply:
        offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
        if "get_guide" not in offered or "propose_plan" not in offered:
            return Reply(text=f"[[fake:{marker}]] needs get_guide and propose_plan.")
        return Reply(
            text="",
            tool_calls=[ToolCall("get_guide", json.dumps({"topic": "plan"}))],
            finish_reason="tool_calls",
        )
    return _fn


_PLAN_PRESET_PAYLOADS: dict[str, dict] = {
    "plan": {
        "title": "Balanced subject curation with visual audit",
        "goal": "Tag subject types, solve a balanced 2-image quota, visually audit, and backfill dropped outliers.",
        "steps": [
            {
                "kind": "create_axes",
                "title": "Create subject axis",
                "params": {
                    "axes": [
                        {
                            "key": "subject",
                            "display_name": "Subject",
                            "kind": "single",
                            "allowed_values": [
                                {"key": "character", "label": "Character", "desc": "Person or character portrait"},
                                {"key": "scenery", "label": "Scenery", "desc": "Landscape or environment"},
                            ],
                            "rubric": "Classify by primary subject.",
                        }
                    ]
                },
            },
            {
                "kind": "tag_attributes",
                "title": "Tag subject attribute",
                "params": {"axes": ["subject"], "batch_mode": "1x1"},
            },
            {
                "kind": "solve_quota",
                "title": "Solve balanced 3-image quota",
                "params": {
                    "target_total": 3,
                    "constraints": [
                        {"axis": "subject", "value": "character", "min_count": 2},
                        {"axis": "subject", "value": "scenery", "min_count": 1},
                    ],
                    "no_dedupe": True,
                    "diversity_weight": 0.0,
                },
            },
            {
                "kind": "visual_audit",
                "title": "Visually audit selected set",
                "params": {
                    "from_step": 2,
                    "audit_goal": "Drop red-tinted outlier frames (drop-red) and keep clean sharp images.",
                    "batch_mode": "1x1",
                },
            },
            {
                "kind": "backfill_quota",
                "title": "Backfill dropped quota slots",
                "params": {"from_step": 2, "audit_step": 3},
            },
        ],
    },
    "plan-tier1": {
        "title": "Curate and label top images",
        "goal": "Build a fixed set of 2 images and apply the plan-curated label.",
        "steps": [
            {
                "kind": "make_set",
                "title": "Pick 2 images into a fixed set",
                "params": {"take": 2},
            },
            {
                "kind": "apply_action",
                "title": "Add label plan-curated",
                "params": {"action": "add_label", "arg": "plan-curated", "from_step": 0},
            },
        ],
    },
    "plan-audit": {
        "title": "Audit top 3 images",
        "goal": "Pick 3 images and run a visual audit pass.",
        "steps": [
            {
                "kind": "make_set",
                "title": "Pick 3 images",
                "params": {"take": 3},
            },
            {
                "kind": "visual_audit",
                "title": "Audit selected images",
                "params": {
                    "from_step": 0,
                    "audit_goal": "Drop red-tinted defects (drop-red) and flag blue frames (flag-blue).",
                    "batch_mode": "1x1",
                },
            },
        ],
    },
    "plan-make-set": {
        "title": "Build 3-image fixed set",
        "goal": "Pick 3 images into a fixed set for export.",
        "steps": [
            {
                "kind": "make_set",
                "title": "Pick 3 images",
                "params": {"take": 3},
            },
        ],
    },
    "plan-caption-edit": {
        "title": "Replace cat with dog in captions",
        "goal": "Replace cat with dog across all captions.",
        "steps": [
            {
                "kind": "apply_action",
                "title": "Update captions",
                "params": {
                    "action": "replace_text",
                    "arg": "cat",
                    "arg2": "dog",
                    "scope": "all",
                },
            },
        ],
    },
    "plan-cal-cap": {
        "title": "Calibrated subject tagging (slow-summary)",
        "goal": "Create subject axis and tag all images with calibration and a slow high-token summary.",
        "steps": [
            {
                "kind": "create_axes",
                "title": "Create subject axis",
                "params": {
                    "axes": [
                        {
                            "key": "subject",
                            "display_name": "Subject",
                            "kind": "single",
                            "allowed_values": [
                                {"key": "character", "label": "Character", "desc": "Person or character portrait"},
                                {"key": "scenery", "label": "Scenery", "desc": "Landscape or environment"},
                            ],
                            "rubric": "Classify by primary subject.",
                        }
                    ]
                },
            },
            {
                "kind": "tag_attributes",
                "title": "Tag subject attribute",
                "params": {"axes": ["subject"], "batch_mode": "1x1", "calibration_size": 3},
            },
        ],
    },
    "plan-slow-pause": {
        "title": "Audit pause check (slow-summary)",
        "goal": "Select 3 images, audit for red outliers, and pause before backfill with a slow summary.",
        "steps": [
            {
                "kind": "solve_quota",
                "title": "Select 3 images",
                "params": {
                    "target_total": 3,
                    "no_dedupe": True,
                    "diversity_weight": 0.0,
                },
            },
            {
                "kind": "visual_audit",
                "title": "Audit selected images",
                "params": {
                    "from_step": 0,
                    "audit_goal": "Drop red-tinted outlier frames (drop-red).",
                    "batch_mode": "1x1",
                },
            },
            {
                "kind": "backfill_quota",
                "title": "Backfill dropped quota slots",
                "params": {"from_step": 0, "audit_step": 1},
            },
        ],
    },
}


# The tool-call probe's tool (`services/tool_probe.py`) and how its prompt names the word.
PROBE_TOOL = "crucible_echo"
_PROBE_WORD_RE = re.compile(r"with the word '([^']*)'")


def _probe_call(body: dict, prompt: str) -> Reply | None:
    """When the request offers the probe's tool, call it with the word the prompt asks
    for, as a model that handles tools would. e2e cannot script replies, so this is what
    lets the probe pass against the fake."""
    names = [(t.get("function") or {}).get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
    if PROBE_TOOL not in names:
        return None
    found = _PROBE_WORD_RE.search(prompt)
    word = found.group(1) if found else ""
    return Reply(text="", tool_calls=[ToolCall(PROBE_TOOL, json.dumps({"word": word}))], finish_reason="tool_calls")


PRESETS: dict[str, Callable[[dict], Reply]] = {
    "refusal": lambda _b: Reply(text=REFUSAL_TEXT),
    "empty": lambda _b: Reply(text=""),
    # Cut off at Max tokens: the whole `max_tokens` was spent, which is how the chat tells
    # it from a full context (`chat_runner.length_ending`).
    "length": lambda b: Reply(text=LENGTH_TEXT, finish_reason="length",
                              completion_tokens=b.get("max_tokens") if isinstance(b.get("max_tokens"), int) else None),
    "context-full": lambda _b: Reply(text=LENGTH_TEXT, finish_reason="length"),
    "overflow": lambda _b: Reply(status=400, error={"error": {
        "code": 400, "type": "exceed_context_size_error",
        "message": "the request exceeds the available context size, try increasing it (fake)",
        "n_prompt_tokens": 5000, "n_ctx": 4096}}),
    "no": lambda _b: Reply(text="no", logprobs=NO_LOGPROBS),
    "notes": lambda _b: Reply(text=NOTES_TEXT),
    "notes-malformed": lambda _b: Reply(text=NOTES_MALFORMED_TEXT),
    "settings": lambda _b: Reply(text=SETTINGS_TEXT),
    "settings-malformed": lambda _b: Reply(text=SETTINGS_MALFORMED_TEXT),
    "actions": lambda _b: Reply(text=ACTIONS_TEXT),
    "threshold-action": lambda _b: Reply(text=THRESHOLD_ACTION_TEXT),
    "actions-malformed": lambda _b: Reply(text=ACTIONS_MALFORMED_TEXT),
    "invented-ref": lambda _b: Reply(text=INVENTED_REF_TEXT),
    "caption-action": lambda _b: Reply(text=CAPTION_ACTION_TEXT),
    "recaption-action": lambda _b: Reply(text=RECAPTION_ACTION_TEXT),
    "check-action": lambda _b: Reply(text=CHECK_ACTION_TEXT),
    "label-action": lambda _b: Reply(text=LABEL_ACTION_TEXT),
    "look-for-action": lambda _b: Reply(text=LOOK_FOR_ACTION_TEXT),
    "caption-edit": lambda _b: Reply(text=CAPTION_EDIT_TEXT),
    "content-groups": lambda _b: Reply(text=CONTENT_GROUPS_TEXT),
    "content-groups-phrases": lambda _b: Reply(text=CONTENT_GROUPS_PHRASES_TEXT),
    "tool": _first_tool,
    "docs": _docs_tools,
    "refs": _ref_tools,
    "view": _view_tool,
    "search-visual": _search_visual_tool,
    "visual-set": _visual_set_tool,
    "near-dupes": _near_dupes_tool,
    "narrow-filter": _narrow_filter_tool,
    "make-set": _make_set_tool,
    "filter-actions": _filter_actions_tool,
    "folder-action": _folder_action_tool,
    "plan": _plan_guide_round0("plan"),
    "plan-tier1": _plan_guide_round0("plan-tier1"),
    "plan-audit": _plan_guide_round0("plan-audit"),
    "plan-make-set": _plan_guide_round0("plan-make-set"),
    "plan-caption-edit": _plan_guide_round0("plan-caption-edit"),
    "plan-cal-cap": _plan_guide_round0("plan-cal-cap"),
    "plan-slow-pause": _plan_guide_round0("plan-slow-pause"),
    "no-usage": lambda _b: Reply(usage=False),
    "cached": lambda _b: Reply(text=FAKE_REPLY, cached_tokens=12),
    "slow": lambda _b: Reply(text=FAKE_REPLY + " It arrives slowly, a few characters at a time.",
                             chunk_delay=0.15),
    "stall": lambda _b: Reply(text=FAKE_REPLY, stall_after=2),
    "429": lambda _b: _error(429, "Rate limit reached (fake).", "rate_limit_exceeded", "rate_limit_exceeded"),
    "500": lambda _b: _error(500, "The server had an error (fake).", "server_error", None),
    "401": lambda _b: _error(401, "Incorrect API key provided (fake).", "invalid_request_error", "invalid_api_key"),
}


# The vision check's question (services/vision_probe.PROBE_PROMPT starts with it). The
# fake answers it by looking: it reads the drawn shape's colour from the centre pixel and
# its shape from the four corners of the proportional box (middle half of the square), so
# e2e sees a real pass at any `max_image_px` without the fake importing the app.
VISION_QUESTION = "What colour is the shape in this image"


def _vision_answer(content) -> Reply | None:
    """The vision check's answer, or None when `content` is not that question with an
    image."""
    if VISION_QUESTION not in _text_of(content) or not isinstance(content, list):
        return None
    url = next((p.get("image_url", {}).get("url", "") for p in content
                if isinstance(p, dict) and p.get("type") == "image_url"), "")
    if "," not in url:
        return None
    import base64
    import io

    from PIL import Image

    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
        w, h = img.size
        if w != h or w < 64:  # not the check's square drawing: nothing to read
            return None
        rgb = img.convert("RGB")
        r, g, b = rgb.getpixel((w // 2, h // 2))
        colour = "red" if r >= max(g, b) else "green" if g >= b else "blue"
        inset = max(3, round(w * 10 / 256))
        lo = w // 4 + inset
        hi = w - lo
        filled = [sum(rgb.getpixel(xy)) < 600 for xy in ((lo, lo), (hi, lo), (lo, hi), (hi, hi))]
    shape = "square" if all(filled) else "triangle" if filled[2] and filled[3] else "circle"
    return Reply(text=f"{colour.capitalize()} {shape}")


def _colour_name(r: int, g: int, b: int) -> str:
    if max(r, g, b) - min(r, g, b) < 40:
        return "white" if r > 200 else "black" if r < 60 else "grey"
    return "red" if r >= max(g, b) else "green" if g >= b else "blue"


# Only the three `_colour_name` can return for a saturated image: a white, black or grey
# question would always answer no.
_COLOUR_QUESTION_RE = re.compile(r'Does this image show: "(red|green|blue)"\?')


def _colour_answer(content) -> Reply | None:
    """A yes/no with logprobs about an image whose question names a bare colour
    (`Does this image show: "red"?`): yes when the image's centre is that colour, no
    otherwise. What lets one look-for run get yeses and noes in e2e (batch G2b), which can
    put no marker per image; a caption check never asks about a bare colour word."""
    found = _COLOUR_QUESTION_RE.search(_text_of(content))
    if found is None or not isinstance(content, list):
        return None
    url = next((p.get("image_url", {}).get("url", "") for p in content
                if isinstance(p, dict) and p.get("type") == "image_url"), "")
    if "," not in url:
        return None
    import base64
    import io

    from PIL import Image

    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
        rgb = img.convert("RGB")
        colour = _colour_name(*rgb.getpixel((rgb.width // 2, rgb.height // 2)))
    if colour == found.group(1):
        return Reply(text="yes", logprobs=YES_LOGPROBS)
    return Reply(text="no", logprobs=NO_LOGPROBS)


def _seen_colours(content) -> list[str]:
    """"image N colour" for each image part in `content`, N from the `[[image:N]]` text
    part before it: what the fake "sees" in `view_images`' message (batch F3)."""
    if not isinstance(content, list):
        return []
    import base64
    import io

    from PIL import Image

    seen, label = [], "image ?"
    for p in content:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text":
            found = re.search(r"\[\[image:(\d+)\]\]", p.get("text", ""))
            if found:
                label = f"image {found.group(1)}"
        elif p.get("type") == "image_url":
            url = (p.get("image_url") or {}).get("url", "")
            if "," not in url:
                continue
            with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
                rgb = img.convert("RGB")
                seen.append(f"{label} {_colour_name(*rgb.getpixel((rgb.width // 2, rgb.height // 2)))}")
    return seen


def _extract_image_colours(content) -> list[str]:
    """Read the centre pixel colour of every `image_url` part in `content`."""
    if not isinstance(content, list):
        return []
    import base64
    import io

    from PIL import Image

    colours: list[str] = []
    for p in content:
        if not isinstance(p, dict) or p.get("type") != "image_url":
            continue
        url = (p.get("image_url") or {}).get("url", "")
        if "," not in url:
            colours.append("grey")
            continue
        with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
            rgb = img.convert("RGB")
            colours.append(_colour_name(*rgb.getpixel((rgb.width // 2, rgb.height // 2))))
    return colours


_CELL_KEYS_RE = re.compile(r"keyed by the exact IDs \(([^)]+)\)")
_AXIS_LINE_RE = re.compile(r'^- "([^"]+)" \(([^)]+)\): (.+)$')
_QUOTED_KEY_RE = re.compile(r'"([^"]+)"')


def _vision_classifier_answer(messages: list[dict]) -> Reply | None:
    """Answer `vision_batching.py` (`attribute_tag` and `visual_audit`) prompts
    deterministically by inspecting attached image centre colours, so E2E plans run
    multi-axis tagging and visual audits without scripting."""
    if not messages:
        return None
    sys_text = _text_of(messages[0].get("content")) if messages[0].get("role") == "system" else ""
    if "precise visual dataset classifier" not in sys_text:
        return None
    last_user = next((m for m in reversed(messages) if m.get("role") == "user"), None)
    if last_user is None:
        return None
    user_text = _text_of(last_user.get("content"))
    colours = _extract_image_colours(last_user.get("content")) or ["grey"]
    m_keys = _CELL_KEYS_RE.search(user_text)
    cell_keys = _QUOTED_KEY_RE.findall(m_keys.group(1)) if m_keys else None

    # Visual audit task
    if '"verdict": "keep" | "drop" | "flag_retag"' in user_text:
        drop_red = "drop-red" in user_text
        flag_blue = "flag-blue" in user_text

        def _audit_one(col: str) -> dict[str, str]:
            if drop_red and col == "red":
                return {"verdict": "drop", "reason": "Strong red color cast outlier"}
            if flag_blue and col == "blue":
                return {"verdict": "flag_retag", "reason": "Borderline blue lighting needs review"}
            return {"verdict": "keep", "reason": "Clean and sharp on-goal frame"}

        if cell_keys:
            obj = {
                k: _audit_one(colours[i] if i < len(colours) else colours[-1])
                for i, k in enumerate(cell_keys)
            }
        else:
            obj = _audit_one(colours[0])
        return Reply(text=json.dumps(obj))

    # Multi-axis attribute tagging task
    if "Classify using ONLY these exact keys and allowed values:" in user_text:
        axes: list[tuple[str, bool, list[str]]] = []
        include_uncertain = False
        for raw_line in user_text.splitlines():
            line = raw_line.strip()
            if line.startswith('- "uncertain"'):
                include_uncertain = True
                continue
            m_ax = _AXIS_LINE_RE.match(line)
            if not m_ax:
                continue
            ax_key, kind_note, vals_part = m_ax.group(1), m_ax.group(2), m_ax.group(3)
            vals_part = vals_part.split("| Guidance:", 1)[0]
            allowed: list[str] = []
            for seg in vals_part.split(";"):
                m_v = _QUOTED_KEY_RE.search(seg)
                if m_v:
                    allowed.append(m_v.group(1))
            if allowed:
                axes.append((ax_key, "ONE" not in kind_note, allowed))
        if not axes:
            return None

        def _tag_one(col: str) -> dict:
            item: dict = {}
            for ax_key, is_multi, allowed in axes:
                # Deterministic mapping: green -> index 1 (e.g. scenery), others -> index 0 (e.g. character)
                idx = 1 if (col == "green" and len(allowed) > 1) else 0
                val = allowed[idx]
                item[ax_key] = [val] if is_multi else val
            if include_uncertain:
                item["uncertain"] = False
            return item

        if cell_keys:
            obj = {
                k: _tag_one(colours[i] if i < len(colours) else colours[-1])
                for i, k in enumerate(cell_keys)
            }
        else:
            obj = _tag_one(colours[0])
        return Reply(text=json.dumps(obj))

    return None


def _plan_wakeup_answer(messages: list[dict], last_user_text: str) -> Reply | None:
    """When an automated plan wakeup runs for a plan whose title/history includes
    `slow-summary`, stream a delayed high-token summary so E2E tests can deterministically
    exercise slow paused wakeups (Finding 3) and post-calibration cap exhaustion (Finding 1)."""
    if "[Crucible Plan Update:" not in last_user_text:
        return None
    all_text = "\n".join(_text_of(m.get("content")) for m in messages).lower()
    if "slow-summary" not in all_text:
        return None
    return Reply(
        text="Slow plan summary arrived cleanly after pause.",
        chunk_size=12,
        chunk_delay=0.75,
        prompt_tokens=3000,
        completion_tokens=500,
    )


def _text_of(content) -> str:
    """The text of a message's `content`: a string, or the text parts of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _sse(payload) -> bytes:
    return f"data: {payload if isinstance(payload, str) else json.dumps(payload)}\n\n".encode()


class FakeLLM:
    def __init__(self, *, models: tuple[str, ...] = DEFAULT_MODELS):
        self.models = list(models)
        self.replies: deque[Reply] = deque()
        self.requests: list[dict] = []
        self.endings: list[str] = []
        # Context sizes, off by default: per model on `/models`, and server-wide on
        # `/slots` and `/props`.
        self.n_ctx: dict[str, int] = {}
        self.slots_n_ctx: int | None = None
        # Optional tokens per `image_url` part added to `usage.prompt_tokens`; off by
        # default so existing tests see text-only prompt token counts. May be an `int`
        # or a callable `(width, height) -> int` for two-point vision_probe tests.
        self.image_tokens: int | Callable[[int, int], int] | None = None
        self._count = 0

    # ── The handler ──────────────────────────────────────────────────────────

    def handle(self, method: str, path: str, headers: dict, content: bytes) -> Plan:
        if path.startswith("/_fake/"):
            if method == "GET" and path == "/_fake/requests":
                return self._json(200, self.requests)
            return self._json(404, {"error": {"message": f"no fake route {path}"}})
        try:
            body = json.loads(content) if content else None
        except ValueError:
            body = None
        self.requests.append({
            "method": method, "path": path,
            "headers": {k.lower(): v for k, v in headers.items()},
            "json": body,
        })
        if method == "GET" and path in _MODELS_PATHS:
            return self._json(200, {"object": "list", "data": [self._model_entry(m) for m in self.models]})
        if method == "GET" and path == _SLOTS_PATH and self.slots_n_ctx is not None:
            return self._json(200, [{"id": 0, "n_ctx": self.slots_n_ctx, "is_processing": False}])
        if method == "GET" and path == _PROPS_PATH and self.slots_n_ctx is not None:
            return self._json(200, {"default_generation_settings": {"n_ctx": self.slots_n_ctx}, "total_slots": 1})
        if method == "POST" and path in _CHAT_PATHS:
            return self._chat(body if isinstance(body, dict) else {})
        return self._json(404, {"error": {"message": f"fake LLM has no route {method} {path}",
                                          "type": "invalid_request_error", "param": None, "code": None}})

    def _model_entry(self, model: str) -> dict:
        entry = {"id": model, "object": "model", "created": 0, "owned_by": "fake"}
        if model in self.n_ctx:
            entry["meta"] = {"n_ctx": self.n_ctx[model]}
        return entry

    def _pick(self, body: dict) -> Reply:
        if self.replies:
            return self.replies.popleft()
        messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
        # A tool's answer is answered in text quoting it, so a tool round trip ends
        # without scripting. Ahead of the markers: the user's `[[fake:tool]]` is still
        # the last user message, and would call the tool again forever.
        # `view_images`' pixels follow the results in a user message (batch F3): part of
        # the tool answer, not a new question.
        seen: list[str] = []
        tail = messages
        if len(messages) >= 2 and messages[-1].get("role") == "user" and messages[-2].get("role") == "tool":
            seen = _seen_colours(messages[-1].get("content"))
            tail = messages[:-1]
        if tail and tail[-1].get("role") == "tool":
            # Every answer of the round, in order: one round can make several calls.
            answers = []
            for m in reversed(tail):
                if m.get("role") != "tool":
                    break
                answers.append(_text_of(m.get("content")))
            # Multi-round `[[fake:narrow-filter]]`: after breakdown(by='look_for') returns
            # `noes: [[filter:N]]`, narrow that filter with subfolder + two scores.
            last_user = next((m for m in reversed(messages) if m.get("role") == "user"), None)
            if "[[fake:docs]]" in _text_of((last_user or {}).get("content")):
                return Reply(
                    text=(
                        "Delimiter mode controls how a new caption combines with an existing one: "
                        "**Overwrite** replaces it completely, **Append** adds after (`existing + delimiter + new`), "
                        "and **Prepend** adds before (`new + delimiter + existing`). "
                        "See [[doc:captioning#delimiter-mode]] (or [[doc:captioning.md#Delimiter-Mode]]) for full details, "
                        "check [LLM Providers](llm-providers.md#llm-providers), "
                        "write literal refs like `[[doc:captioning]]` in backticks, and note that "
                        "[[doc:no-such-page]] is not a real manual page."
                    )
                )
            if "[[fake:visual-set]]" in _text_of((last_user or {}).get("content")):
                joined = "\n".join(answers)
                m_f = re.search(r"->\s*\[\[filter:(\d+)\]\]", joined)
                if m_f:
                    n = m_f.group(1)
                    return Reply(
                        text=(
                            f"Found the full visual match in [[filter:{n}]]. "
                            "You can open it in the gallery or apply the label below.\n\n"
                            "```crucible-actions\n"
                            f'add_label "cluster-a" filter:{n}\n'
                            "```\n"
                        )
                    )
            if "[[fake:near-dupes]]" in _text_of((last_user or {}).get("content")):
                joined = "\n".join(answers)
                m_nd = re.search(
                    r"Extras:\s*\[\[filter:(\d+)\]\][^;]*;\s*all members:\s*\[\[filter:(\d+)\]\]",
                    joined,
                )
                if m_nd:
                    n_ext, n_all = m_nd.group(1), m_nd.group(2)
                    return Reply(
                        text=(
                            f"Found near-duplicates: extras in [[filter:{n_ext}]] and all group members in "
                            f"[[filter:{n_all}]]. Confirm below to label the extra copies.\n\n"
                            "```crucible-actions\n"
                            f'add_label "near-dup-extra" filter:{n_ext}\n'
                            "```\n"
                        )
                    )
            if "[[fake:make-set]]" in _text_of((last_user or {}).get("content")):
                ordered_answers = list(reversed(answers))
                joined = "\n".join(ordered_answers)
                if "Result of make_set" in joined:
                    m_ms = re.search(r"in\s+\[\[filter:(\d+)\]\]", joined)
                    if m_ms:
                        n_set = m_ms.group(1)
                        return Reply(
                            text=(
                                f"Built the curated set in [[filter:{n_set}]]. "
                                "Open it in the gallery or confirm below to label those images.\n\n"
                                "```crucible-actions\n"
                                f'add_label "curated" filter:{n_set}\n'
                                "```\n"
                            )
                        )
                elif len(ordered_answers) == 4 and all("Result of count_images" in a for a in ordered_answers):
                    fnums = []
                    for a in ordered_answers:
                        m_f = re.search(r"\[\[filter:(\d+)\]\]", a)
                        if m_f:
                            fnums.append(int(m_f.group(1)))
                    if len(fnums) == 4:
                        f_a, f_b, f_scores, f_wm = fnums
                        return Reply(
                            text="",
                            tool_calls=[ToolCall("make_set", json.dumps({
                                "all_of": [f_scores],
                                "any_of": [f_a, f_b],
                                "none_of": [f_wm],
                                "rank_by": [{"field": "blur_score"}],
                                "take": 2,
                                "per": "folder",
                            }))],
                            finish_reason="tool_calls",
                        )
            if "[[fake:filter-actions]]" in _text_of((last_user or {}).get("content")):
                joined = "\n".join(answers)
                m_fa = re.search(r"\[\[filter:(\d+)\]\]", joined)
                if m_fa:
                    n_f = m_fa.group(1)
                    return Reply(
                        text=(
                            f"Found batch1 in [[filter:{n_f}]]. Confirm any action below.\n\n"
                            "```crucible-actions\n"
                            f"score filter:{n_f}\n"
                            f"check_captions filter:{n_f}\n"
                            f"move_to_rejects filter:{n_f}\n"
                            "```\n"
                        )
                    )
            if "[[fake:folder-action]]" in _text_of((last_user or {}).get("content")):
                joined = "\n".join(answers)
                m_ff = re.search(r"\[\[filter:(\d+)\]\]", joined)
                if m_ff:
                    n_f = m_ff.group(1)
                    return Reply(
                        text=(
                            f"I counted those images in [[filter:{n_f}]]. Confirm below to file them.\n\n"
                            "```crucible-actions\n"
                            f'move_to_folder "curated/picks" filter:{n_f}\n'
                            "```\n"
                        )
                    )
            if "[[fake:narrow-filter]]" in _text_of((last_user or {}).get("content")):
                joined = "\n".join(answers)
                if "Result of breakdown" in joined:
                    m_no = re.search(r"noes: \[\[filter:(\d+)\]\]", joined)
                    if m_no:
                        return Reply(
                            text="",
                            tool_calls=[ToolCall("count_images", json.dumps({
                                "filter_number": int(m_no.group(1)),
                                "filter": {
                                    "subfolder": "ep01",
                                    "scores": [
                                        {"field": "aesthetic_score", "min": 7},
                                        {"field": "blur_score", "min": 120},
                                    ],
                                },
                            }))],
                            finish_reason="tool_calls",
                        )
            last_user_text = _text_of((last_user or {}).get("content"))
            for plan_marker, payload in _PLAN_PRESET_PAYLOADS.items():
                if f"[[fake:{plan_marker}]]" in last_user_text:
                    joined = "\n".join(answers)
                    if "Result of propose_plan" in joined:
                        return Reply(
                            text=f"I drafted the plan **{payload['title']}**. Review and approve the Plan Card below."
                        )
                    return Reply(
                        text="",
                        tool_calls=[ToolCall("propose_plan", json.dumps(payload))],
                        finish_reason="tool_calls",
                    )
            text = "The tool returned: " + "\n\n".join(reversed(answers))
            if seen:
                text += "\n\nI see: " + "; ".join(seen)
            return Reply(text=text)
        last_user = next((m for m in reversed(messages) if m.get("role") == "user"), None)
        last_user_text = _text_of((last_user or {}).get("content"))
        found = _MARKER_RE.search(last_user_text)
        if found is None:
            classifier = _vision_classifier_answer(messages)
            if classifier is not None:
                return classifier
            wakeup_reply = _plan_wakeup_answer(messages, last_user_text)
            if wakeup_reply is not None:
                return wakeup_reply
            probe = _probe_call(body, last_user_text)
            if probe is not None:
                return probe
            seen = _vision_answer((last_user or {}).get("content"))
            if seen is not None:
                return seen
            if body.get("logprobs") is True:
                coloured = _colour_answer((last_user or {}).get("content"))
                if coloured is not None:
                    return coloured
                return Reply(text="yes", logprobs=YES_LOGPROBS)
            return Reply()
        preset = PRESETS.get(found.group(1))
        if preset is None:
            return _error(400, f"unknown fake marker [[fake:{found.group(1)}]]", "invalid_request_error", None)
        return preset(body)

    def _chat(self, body: dict) -> Plan:
        reply = self._pick(body)
        if reply.status != 200:
            return self._json(reply.status, reply.error or {"error": {"message": "fake error"}})
        self._count += 1
        cid = f"chatcmpl-fake-{self._count}"
        model = body.get("model") or self.models[0]
        prompt_text = "".join(_text_of(m.get("content")) for m in body.get("messages") or [] if isinstance(m, dict))
        if reply.prompt_tokens is not None:
            prompt_tokens = reply.prompt_tokens
        else:
            prompt_tokens = _tokens(prompt_text)
            if self.image_tokens:
                image_parts = [
                    p
                    for m in body.get("messages") or []
                    if isinstance(m, dict) and isinstance(m.get("content"), list)
                    for p in m["content"]
                    if isinstance(p, dict) and p.get("type") == "image_url"
                ]
                if callable(self.image_tokens):
                    import base64
                    import io
                    from PIL import Image as _PilImage

                    for p in image_parts:
                        url = (p.get("image_url") or {}).get("url") or ""
                        if "," in url:
                            with _PilImage.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as _im:
                                prompt_tokens += int(self.image_tokens(_im.width, _im.height))
                else:
                    prompt_tokens += len(image_parts) * self.image_tokens
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": reply.completion_tokens if reply.completion_tokens is not None
            else _tokens(reply.text + "".join(t.arguments for t in reply.tool_calls or [])),
        }
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        if reply.cached_tokens is not None:
            usage["prompt_tokens_details"] = {"cached_tokens": reply.cached_tokens}
        pieces = [reply.text[i:i + reply.chunk_size] for i in range(0, len(reply.text), reply.chunk_size)]

        if not body.get("stream"):
            message: dict = {"role": "assistant", "content": reply.text if not reply.tool_calls else (reply.text or None)}
            if reply.tool_calls:
                message["tool_calls"] = [
                    {"id": f"call_fake_{i}", "type": "function",
                     "function": {"name": t.name, "arguments": t.arguments}}
                    for i, t in enumerate(reply.tool_calls)]
            choice = {"index": 0, "message": message, "finish_reason": reply.finish_reason}
            if reply.logprobs is not None:
                choice["logprobs"] = {"content": reply.logprobs}
            out = {"id": cid, "object": "chat.completion", "created": 0, "model": model, "choices": [choice]}
            if reply.usage:
                out["usage"] = usage
            plan = self._json(200, out)
            if reply.stall_after is not None:
                plan.parts.insert(0, Stall(reply.stall_seconds))
            elif reply.chunk_delay and len(pieces) > 1:
                plan.parts.insert(0, Pause(reply.chunk_delay * (len(pieces) - 1)))
            if reply.on_enter is not None or reply.gate is not None:
                plan.parts.insert(0, Gate(entered=reply.on_enter, release=reply.gate))
            plan.chat = True
            return plan

        def chunk(delta: dict, finish: str | None = None, logprobs: list[dict] | None = None) -> bytes:
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            if logprobs is not None:
                choice["logprobs"] = {"content": logprobs}
            return _sse({"id": cid, "object": "chat.completion.chunk", "created": 0, "model": model,
                         "choices": [choice]})

        parts: list = [chunk({"role": "assistant", "content": ""})]
        stall_at = None if reply.stall_after is None else min(reply.stall_after, len(pieces))
        has_gate = reply.on_enter is not None or reply.gate is not None
        gate_emitted = False
        for n, piece in enumerate(pieces):
            if n == stall_at:
                break
            if reply.chunk_delay and n:
                parts.append(Pause(reply.chunk_delay))
            parts.append(chunk({"content": piece}))
            if has_gate and not gate_emitted:
                parts.append(Gate(entered=reply.on_enter, release=reply.gate))
                gate_emitted = True
        if has_gate and not gate_emitted:
            parts.append(Gate(entered=reply.on_enter, release=reply.gate))
        if stall_at is not None:  # also when there was no text to stream first
            parts.append(Stall(reply.stall_seconds))
            return Plan(200, {"content-type": "text/event-stream"}, parts, streaming=True, chat=True)
        for i, t in enumerate(reply.tool_calls or []):
            parts.append(chunk({"tool_calls": [{"index": i, "id": f"call_fake_{i}", "type": "function",
                                                "function": {"name": t.name, "arguments": ""}}]}))
            half = len(t.arguments) // 2
            for frag in (t.arguments[:half], t.arguments[half:]):
                parts.append(chunk({"tool_calls": [{"index": i, "function": {"arguments": frag}}]}))
        parts.append(chunk({}, reply.finish_reason, reply.logprobs))
        if reply.usage and (body.get("stream_options") or {}).get("include_usage"):
            parts.append(_sse({"id": cid, "object": "chat.completion.chunk", "created": 0, "model": model,
                               "choices": [], "usage": usage}))
        parts.append(_sse("[DONE]"))
        return Plan(200, {"content-type": "text/event-stream"}, parts, streaming=True, chat=True)

    @staticmethod
    def _json(status: int, payload) -> Plan:
        return Plan(status, {"content-type": "application/json"}, [json.dumps(payload).encode()])

    # ── In-process adapters ──────────────────────────────────────────────────

    async def _wait(self, part, read: float | None, mod, request) -> bool:
        """Play one `Pause`, `Stall`, or `Gate` under the request's read timeout. Raises the
        transport's `ReadTimeout` when the client would give up first; returns True
        when a stall ran its course."""
        if isinstance(part, Gate):
            if part.entered is not None:
                part.entered.set()
            if part.release is not None:
                try:
                    if read is not None:
                        await asyncio.wait_for(part.release.wait(), timeout=read)
                    else:
                        await part.release.wait()
                except asyncio.TimeoutError:
                    raise mod.ReadTimeout(
                        "fake LLM: nothing arrived within the read timeout", request=request
                    )
            return False
        if read is not None and part.seconds > read:
            await asyncio.sleep(read)
            raise mod.ReadTimeout("fake LLM: nothing arrived within the read timeout", request=request)
        await asyncio.sleep(part.seconds)
        return isinstance(part, Stall)

    async def _stream_body(self, plan: Plan, read: float | None, mod, request):
        ending = "client_gone"  # unless the loop below says otherwise
        last = len(plan.parts) - 1
        try:
            for n, part in enumerate(plan.parts):
                if isinstance(part, bytes):
                    if n == last:
                        # Handed over in full: the SDK stops at `[DONE]` and closes
                        # the response without resuming this generator.
                        ending = "done"
                    yield part
                elif await self._wait(part, read, mod, request):
                    ending = "timeout"
                    return
            ending = "done"
        finally:
            # Also reached on a cancel, an `aclose()` and a read timeout.
            self.endings.append(ending)

    def _mock_transport(self, mod):
        async def handler(request):
            await request.aread()
            plan = self.handle(request.method, request.url.path, dict(request.headers), request.content)
            read = (request.extensions.get("timeout") or {}).get("read")
            if plan.streaming:
                return mod.Response(plan.status, headers=plan.headers,
                                    content=self._stream_body(plan, read, mod, request))
            if plan.chat:
                ending = "client_gone"
                try:
                    for part in plan.waits():
                        if await self._wait(part, read, mod, request):
                            ending = "timeout"
                            raise mod.RemoteProtocolError("fake LLM: stalled, then dropped the connection",
                                                          request=request)
                    ending = "done"
                finally:
                    self.endings.append(ending)
            return mod.Response(plan.status, headers=plan.headers, content=plan.body())
        return mod.MockTransport(handler)

    def transport(self) -> httpx.MockTransport:
        """For code on plain `httpx`. The handler is async: async clients only."""
        return self._mock_transport(httpx)

    def sdk_transport(self):
        """A mock transport of the `httpx` flavour the installed OpenAI SDK uses."""
        return self._mock_transport(_sdk_httpx())

    def openai_client(self, *, api_key: str = "test-key", timeout: float = 30.0, base_url: str = "http://fake-llm.test/v1"):
        """A real `AsyncOpenAI` wired to this fake, set up as `make_client` sets one up."""
        from openai import AsyncOpenAI

        mod = _sdk_httpx()
        return AsyncOpenAI(
            base_url=base_url, api_key=api_key or "no-key", timeout=timeout, max_retries=0,
            http_client=mod.AsyncClient(transport=self.sdk_transport()),
        )


def _sdk_httpx():
    """The `httpx` module the OpenAI SDK's own client class is built on: `httpx2`
    for current releases, `httpx` for older ones."""
    import openai

    for cls in getattr(openai, "DefaultAsyncHttpxClient", type).__mro__[1:]:
        root = cls.__module__.split(".")[0]
        if root in ("httpx", "httpx2"):
            return importlib.import_module(root)
    return httpx


# ── Socket adapter ───────────────────────────────────────────────────────────

def _client_gone(conn: socket.socket) -> bool:
    """True once the peer has closed its end: readable, and a peek reads nothing."""
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        return bool(readable) and conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def _sit_out(conn: socket.socket, part) -> str | None:
    """Wait out a `Pause` or `Stall`, watching for the client to leave. Returns
    `client_gone`, `timeout` (a stall ran its course), or None (a pause ended)."""
    if isinstance(part, Gate):
        raise TypeError("Gate is in-process only; serve() cannot use asyncio.Event gates")
    deadline = time.monotonic() + part.seconds
    while time.monotonic() < deadline:
        if _client_gone(conn):
            return "client_gone"
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    return "timeout" if isinstance(part, Stall) else None


def serve(fake: FakeLLM, host: str = "127.0.0.1", port: int = 0, quiet: bool = False) -> ThreadingHTTPServer:
    """The real-socket adapter: a stdlib HTTP server (not yet serving). Unlike
    `fake_comfy.serve`, the lock covers only `handle` — popping a reply and
    recording the request — and recording an ending, never a wait or a write, so a
    stalled reply does not block other requests. Port 0 picks a free port; read it
    back from `server.server_address[1]`."""
    lock = threading.Lock()

    def ended(plan: Plan, how: str) -> None:
        if plan.chat:
            with lock:
                fake.endings.append(how)

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self):
            length = int(self.headers.get("Content-Length") or 0)
            content = self.rfile.read(length) if length else b""
            path = self.path.split("?", 1)[0]
            with lock:
                try:
                    plan = fake.handle(self.command, path, dict(self.headers.items()), content)
                except Exception:
                    # A bug in the fake, not an LLM answer: say so in the log.
                    text = traceback.format_exc()
                    sys.stderr.write(text)
                    plan = Plan(500, {"content-type": "text/plain"}, [text.encode()])
            try:
                if plan.streaming:
                    ended(plan, self._stream(plan))
                    return
                for part in plan.waits():
                    how = _sit_out(self.connection, part)
                    if how is not None:  # gone, or a stall ran out: drop it unanswered
                        self.close_connection = True
                        ended(plan, how)
                        return
                data = plan.body()
                self.send_response(plan.status)
                for k, v in plan.headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                ended(plan, "done")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
                ended(plan, "client_gone")

        def _stream(self, plan: Plan) -> str:
            """Write a streamed plan close-delimited (no Content-Length; the
            connection ends the body) and say how it ended."""
            self.send_response(plan.status)
            for k, v in plan.headers.items():
                self.send_header(k, v)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            for part in plan.parts:
                if isinstance(part, bytes):
                    self.wfile.write(part)
                    self.wfile.flush()
                else:
                    how = _sit_out(self.connection, part)
                    if how is not None:
                        return how
            return "done"

        do_GET = do_POST = do_DELETE = _dispatch

        def log_message(self, format, *args):
            if not quiet:
                super().log_message(format, *args)

    class Server(ThreadingHTTPServer):
        # SO_REUSEADDR on Windows lets a second socket bind a port another process
        # already holds, so a stale server could answer the readiness probe.
        allow_reuse_address = sys.platform != "win32"

    return Server((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve a fake OpenAI-compatible LLM for the e2e suite.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8197)
    parser.add_argument("--verbose", action="store_true", help="log every request")
    args = parser.parse_args()
    server = serve(FakeLLM(), args.host, args.port, quiet=not args.verbose)
    print(f"fake LLM on http://{args.host}:{server.server_address[1]}/v1", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
