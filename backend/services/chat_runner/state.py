"""Shared constants, dataclasses, mutable in-flight registries, and leaf helpers
for `backend/services/chat_runner/` (leaf module; zero intra-package imports)."""
import asyncio
import itertools
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from backend.models import OpenAIProvider
from backend.schemas.openai_provider import provider_is_billed
from backend.services import analyst_images, vision_batching
from backend.services.analyst_context import CHARS_PER_TOKEN

# How long the first text may take when a provider has no positive `timeout_s`, and how
# long the stream may then go quiet by default. Module constants so a test can shorten them.
FIRST_TOKEN_S = 180.0
_DEFAULT_IDLE_S = 60.0
IDLE_S = _DEFAULT_IDLE_S
# How often the reply so far is written to its row while it streams.
FLUSH_EVERY_S = 1.0
# The Related findings strip: the model's valid references first, then the most severe
# open findings until there are this many, never more than `RELATED_MAX`.
RELATED_MIN = 3
RELATED_MAX = 6
TITLE_MAX = 60
# The tool loop (phase 3d, Decision 25 Steps 2 & 4). Active limits (`max_tool_rounds`,
# `max_calls_per_round`, `max_images_per_reply`) come from `Sizing` (resolved per send from
# `ThresholdSettings`). Rounds that may call tools run until a cap is hit, then a wrap-up
# round tells the model which limit was reached (still under `tool_choice="auto"`, with a
# single tool-refusal fallback so local servers do not disable tool-call parsing and leak
# raw tags). Calls past `sizing.max_calls_per_round` in one round are answered with an
# error, not run.
WRAPUP_REFUSAL = (
    "Tool limit reached for this turn. Do not call any more tools; "
    "write your final answer now from the results above."
)
# The most of a call's raw arguments stored on its row.
ARGUMENTS_MAX_CHARS = 20_000

# Fixed patterns, so stdlib `re` is safe (CLAUDE.md § client-supplied regex).
FINDING_REF_RE = re.compile(r"\[\[finding:([a-z0-9_]+)\]\]")
NUMBER_REF_RE = re.compile(r"\[\[(image|filter):(\d{1,7})\]\]")
DOC_REF_RE = re.compile(
    r"\[\[doc:([a-z0-9-]+(?:\.md)?)(?:#([a-z0-9-]+))?\]\]",
    re.IGNORECASE,
)
_SUGGESTION_BLOCKS_RE = re.compile(
    r"```[ \t]*crucible-(?:notes|actions|content-groups|recaption)[ \t]*\r?\n.*?(?:^[ \t]*```|\Z)",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)
MAX_INVALID_REFS = 20

INTERRUPTED_DETAIL = "Crucible stopped before the reply finished."
TERMINAL_EVENTS = ("done", "error")
DELETING_MSG = "This chat is being deleted."

# A reply that ended at `finish_reason: "length"` having written less than this share of
# Max tokens was not stopped by Max tokens: the model's context filled up first.
MAX_TOKENS_SHARE = 0.95

# Cap the output-token reserve used when sizing remaining `view_images` room:
# reasoning models often configure `max_tokens` to 16,000+ as a ceiling for occasional
# long thinking, while `USABLE_WINDOW_SHARE` (0.85) already holds back 15% of the window.
IMAGE_WINDOW_OUTPUT_RESERVE_MAX = 4_000

# Plan-and-Run async wakeups (M13 Phase 4).
WAKEUP_WAIT_S = 10.0
WAKEUP_MAX_TOOL_ROUNDS = 2
WAKEUP_PROMPT_MAX_BYTES = 2048


@dataclass
class _Provider:
    """What the call needs from the provider row, read once at send time."""
    id: str
    base_url: str
    api_key: str = field(repr=False)  # never in a repr, a log line or a traceback's locals
    timeout_s: float = 0.0
    max_tokens: int = 0
    max_concurrent: int = 1
    billed: bool = False
    # The long side `view_images` sends an image at (batch F3, ruling 9).
    max_image_px: int = 0
    # Resolved per-image input token budget for this provider/model (measured in Check vision
    # when `max_image_px` matches, else fallback).
    image_tokens: int = analyst_images.IMAGE_TOKENS
    name: str = ""
    # Recommended vision batching mode from two-point `vision_probe` ("1x1" | "multi_part" | "sheet_2x2").
    recommended_batch_mode: str = "1x1"


def provider_snapshot(provider: OpenAIProvider, model: str | None = None) -> _Provider:
    """What a call needs from the provider row, read once before it starts. The probes
    (`tool_probe.py`, `vision_probe.py`, `logprobs_probe.py`) take the same snapshot."""
    resolved_model = model or getattr(provider, "default_model", None)
    return _Provider(
        id=provider.id, base_url=provider.base_url, api_key=provider.api_key or "",
        timeout_s=float(provider.timeout_s), max_tokens=int(provider.max_tokens),
        max_concurrent=int(provider.max_concurrent), billed=provider_is_billed(provider),
        max_image_px=int(provider.max_image_px or 0),
        image_tokens=analyst_images.image_tokens_for(provider, resolved_model),
        name=getattr(provider, "name", "") or "",
        recommended_batch_mode=vision_batching.resolve_batch_mode("auto", provider, resolved_model),
    )


@dataclass
class _Run:
    chat_id: str
    dataset_id: str
    message_id: int
    user_message_id: int
    parts: list[str] = field(default_factory=list)
    listeners: set[asyncio.Queue] = field(default_factory=set)
    task: asyncio.Task | None = None
    user_cancelled: bool = False
    # Set once the call is over and the reply is being stored: from then on a Stop, a
    # delete or a shutdown waits for the store instead of cancelling it.
    ending: bool = False
    final: tuple[str, dict] | None = None
    # The stored tool calls so far, as `ToolCallOut` payloads, for a listener that joins
    # mid-reply.
    tool_calls: list[dict] = field(default_factory=list)
    # This send's hold on the daily budget (`_hold`), None for a provider that is not billed.
    hold: int | None = None
    # Input tokens read from the server's prompt cache, summed over the turn's recorded
    # calls that said (`chat_stream.cached_tokens`); None while none has.
    tokens_cached: int | None = None
    # Active queue-wait notice (`waiting_for_slot`), replayed in `start` on page reload.
    waiting_reason: str = ""
    # Staged `propose_plan` draft from this reply's tool loop; persisted only on clean complete.
    staged_plan: dict | None = None

    def add_cached(self, cached: int | None) -> None:
        if cached is not None:
            self.tokens_cached = (self.tokens_cached or 0) + cached

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def start_event(self) -> tuple[str, dict]:
        return "start", {
            "chat_id": self.chat_id,
            "message_id": self.message_id,
            "user_message_id": self.user_message_id,
            "content": self.text,
            "tool_calls": list(self.tool_calls),
            "waiting_reason": self.waiting_reason,
        }

    def emit(self, event: str, data: dict) -> None:
        for q in list(self.listeners):
            q.put_nowait((event, data))


# message id -> its run, while the reply is being written.
_runs: dict[int, _Run] = {}


@dataclass
class _Starting:
    dataset_id: str
    # Set when `start` has left: its run is registered by then, or the send was refused.
    done: asyncio.Event = field(default_factory=asyncio.Event)


# Chats with a send between its refusal checks and its run being registered: `start`
# awaits several times in that window, and a double-click must not slip a second send in.
# A delete waits for it too (`_starts_settled`).
_starting: dict[str, _Starting] = {}
# Chats and datasets a delete route is working on (`deleting`): `start` refuses them.
_deleting_chats: set[str] = set()
_deleting_datasets: set[str] = set()

# The estimates of billed sends still in flight. A reply records its usage only when its
# call ends, so until then the rows say nothing of it: two chats on one billed provider,
# sent together, each passed the daily budget's check on the same room and went past it
# between them (the final review of 2026-12-16). A send holds its estimate from before
# its check until its task is done, and every other check counts the holds. In memory
# only: a restart ends the replies in flight with it. The chat's own budget needs none,
# since a chat writes one reply at a time. A caption check or look-for job is not held:
# it records each call as it ends, so only its calls in flight are unseen.
_holds: dict[int, int] = {}
_hold_ids = itertools.count(1)


def active_for_chat(chat_id: str) -> _Run | None:
    return next((r for r in _runs.values() if r.chat_id == chat_id), None)


def get_run(message_id: int) -> _Run | None:
    return _runs.get(message_id)


def local_day() -> str:
    """The daily budget's key: the machine's local calendar date."""
    return datetime.now().strftime("%Y-%m-%d")


def scrub(text: str, secret: str) -> str:
    """An error message fit to store and show: without the key, at most 500 chars."""
    if secret and len(secret) >= 4:
        text = text.replace(secret, "***")
    return text[:500]


def estimate_tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


def _hold(estimate: int) -> int:
    key = next(_hold_ids)
    _holds[key] = estimate
    return key


def _release(key: int | None) -> None:
    if key is not None:
        _holds.pop(key, None)


def held(own: int | None = None) -> int:
    """Tokens held for billed replies still being written, `own`'s aside."""
    return sum(estimate for key, estimate in _holds.items() if key != own)


def _held_words(day_held: int) -> str:
    return f" (and {day_held:,} more held for replies still being written)" if day_held else ""


def _facade_attr(name: str, default: Any) -> Any:
    """Read an attribute from the `backend.services.chat_runner` facade when loaded so
    tests monkeypatching `chat_runner.<attr>` intercept calls from submodules."""
    pkg = sys.modules.get("backend.services.chat_runner")
    return getattr(pkg, name, default) if pkg is not None else default
