"""Two-tier concurrency limiter for OpenAI-compatible LLM servers.

Shared by analyst chat, UI probes, captioning jobs, caption checks, Look For runs, and
ComfyUI prompt generation (`ml/prompt_generator.py`).

- **Priority tiers:** `INTERACTIVE = 0` (Analyst chat, UI probes, interactive one-shot
  prompt generation) always wakes ahead of `BACKGROUND = 1` (caption jobs, caption check,
  Look For, background prompt/outline/rewrite jobs). FIFO within each tier.
- **Local `server_root` keying:** Local providers (`not _is_remote(base_url)`) pointing at
  the same host+port share one limit (`local:<canonical_root>`, normalizing `localhost` /
  `[::1]` → `127.0.0.1`). While multiple provider rows contend on the same local server at
  once, the effective limit is the minimum `max_concurrent` across currently active/waiting
  rows; once a lower-limit row is idle, a higher-limit row on that port runs at its own
  configured bound. Remote APIs remain keyed by `provider_id`.
- **KV-cache grace window (`interactive_turn`):** On local servers (`shared_local=True`),
  between an Analyst chat's tool rounds, a short grace window (`grace_s = 2.0` s, started
  on slot release and always cancelled on re-acquire or turn exit) reserves 1 slot against
  `BACKGROUND` waiters so a background scan cannot steal the single local server slot and
  evict a 15k–30k token prompt cache. Remote APIs (no local KV cache) and extra slots on
  multi-slot servers (`max_concurrent > 1`) are never stalled. `INTERACTIVE` waiters are
  never delayed by the grace window.
- **Wait feedback:** `slot(..., on_wait=..., wait_notify_s=0.5)` fires `on_wait()` once if
  acquisition has not completed within `wait_notify_s` seconds (e.g. SSE `waiting_for_slot`).
- **Cooperative stop:** `slot(..., stop=...)` polls `stop` while queued and raises
  `SlotSkipped` once true so stopped jobs never send queued requests later.

Ollama has no provider row and keeps its own per-job bound. See
docs/dev/analyst/budgets.md.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import itertools
from collections.abc import AsyncIterator, Callable

from backend.schemas.openai_provider import MAX_CONCURRENT_REQUESTS, _is_remote
from backend.services.llm_server import canonical_local_root

# Priority tiers (lower value = higher priority).
INTERACTIVE = 0
BACKGROUND = 1

# How often a waiter with a `stop` checks it.
STOP_POLL_S = 0.25
# Default wait threshold before firing `on_wait` (e.g., SSE `waiting_for_slot`).
DEFAULT_WAIT_NOTIFY_S = 0.5
# Default inter-round KV-cache protection window for an active chat turn.
DEFAULT_GRACE_S = 2.0

_turn_ids = itertools.count(1)


class SlotSkipped(Exception):
    """Stop was asked for while the request waited for a slot: it was never sent."""


def limit_key(provider_id: str, base_url: str | None = None) -> str:
    """Shared limiter key: canonical local `server_root` for local servers, `provider_id`
    for remote APIs."""
    if base_url and not _is_remote(base_url):
        return f"local:{canonical_local_root(base_url)}"
    return provider_id


def clamp(size: object) -> int:
    """A stored `max_concurrent` as a usable bound: 1 to MAX_CONCURRENT_REQUESTS. Also the
    bound a job's own `InOrderCalls` window takes (the caption check)."""
    try:
        value = int(size or 1)
    except (TypeError, ValueError):
        value = 1
    return max(1, min(MAX_CONCURRENT_REQUESTS, value))


class _Limit:
    def __init__(self, size: int, *, shared_local: bool = False):
        self.size = size
        self.shared_local = shared_local
        self.held = 0
        self._draining = 0
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self.interactive_waiters: collections.deque[asyncio.Future] = collections.deque()
        self.background_waiters: collections.deque[asyncio.Future] = collections.deque()
        # Active `interactive_turn` scopes on this limit: {turn_id: grace_s}.
        self._active_turns: dict[int, float] = {}
        self._grace_until = 0.0
        self._grace_owner: int | None = None
        self._grace_handle: asyncio.TimerHandle | None = None
        # For shared local server roots: provider_id -> clamped max_concurrent, and
        # provider_id -> count of currently active holders + queued waiters.
        self.provider_sizes: dict[str, int] = {}
        self._active_counts: dict[str, int] = {}

    def _inc_held(self) -> None:
        self.held += 1
        self._idle_event.clear()

    def _dec_held(self) -> None:
        self.held -= 1
        if self.held <= 0:
            self.held = 0
            self._idle_event.set()

    @property
    def waiters(self) -> list[asyncio.Future]:
        return list(self.interactive_waiters) + list(self.background_waiters)

    def _effective_size(self) -> int:
        if self.shared_local:
            active_sizes = [
                self.provider_sizes[pid]
                for pid, cnt in self._active_counts.items()
                if cnt > 0 and pid in self.provider_sizes
            ]
            if active_sizes:
                return min(active_sizes)
        return self.size

    def _enter_participant(self, provider_id: str) -> None:
        self._active_counts[provider_id] = self._active_counts.get(provider_id, 0) + 1

    def _leave_participant(self, provider_id: str) -> None:
        cnt = self._active_counts.get(provider_id, 0) - 1
        if cnt <= 0:
            self._active_counts.pop(provider_id, None)
        else:
            self._active_counts[provider_id] = cnt

    def _clear_grace(self) -> None:
        self._grace_until = 0.0
        self._grace_owner = None
        if self._grace_handle is not None:
            self._grace_handle.cancel()
            self._grace_handle = None

    def _start_grace(self, loop: asyncio.AbstractEventLoop, grace_s: float, owner: int | None) -> None:
        self._clear_grace()
        if grace_s <= 0:
            return
        self._grace_until = loop.time() + grace_s
        self._grace_owner = owner
        self._grace_handle = loop.call_later(grace_s, self._on_grace_expired)

    def _on_grace_expired(self) -> None:
        self._grace_handle = None
        self._grace_until = 0.0
        self._grace_owner = None
        self._wake()

    def _in_grace(self) -> bool:
        if self._grace_until <= 0.0:
            return False
        try:
            now = asyncio.get_running_loop().time()
        except RuntimeError:
            return False
        if now >= self._grace_until:
            self._clear_grace()
            return False
        return True

    def _background_cap(self, cap: int) -> int:
        # Reserve 1 slot during an active local KV-cache grace window: for cap=1 this
        # holds all background work back; for cap>1 it leaves (cap - 1) slots usable.
        if self._in_grace():
            return max(0, cap - 1)
        return cap

    def _wake(self) -> None:
        if self._draining > 0:
            return
        cap = self._effective_size()
        # Drain INTERACTIVE waiters first; never blocked by grace.
        while self.interactive_waiters and self.held < cap:
            fut = self.interactive_waiters.popleft()
            if not fut.done():
                self._inc_held()
                self._clear_grace()
                fut.set_result(None)
        bg_cap = self._background_cap(cap)
        while self.background_waiters and self.held < bg_cap:
            fut = self.background_waiters.popleft()
            if not fut.done():
                self._inc_held()
                fut.set_result(None)

    def release(
        self,
        priority: int = BACKGROUND,
        *,
        provider_id: str | None = None,
        turn_id: int | None = None,
    ) -> None:
        self._dec_held()
        if provider_id is not None:
            self._leave_participant(provider_id)
        # Only open a KV-cache grace window on local servers (or explicit local-free unit
        # tests calling `interactive_turn` without a remote base_url) when an active turn
        # still exists and no interactive waiter is already queued.
        if priority <= INTERACTIVE and self._active_turns and not self.interactive_waiters:
            owner = turn_id if (turn_id is not None and turn_id in self._active_turns) else next(reversed(self._active_turns))
            grace_s = self._active_turns[owner]
            if grace_s > 0:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None
                if loop is not None:
                    self._start_grace(loop, grace_s, owner)
        self._wake()

    def _can_acquire_immediately(self, priority: int) -> bool:
        if self._draining > 0:
            return False
        cap = self._effective_size()
        if priority <= INTERACTIVE:
            return self.held < cap and not self.interactive_waiters
        bg_cap = self._background_cap(cap)
        return self.held < bg_cap and not self.interactive_waiters and not self.background_waiters

    async def acquire(
        self,
        stop: Callable[[], bool] | None,
        *,
        provider_id: str,
        priority: int = BACKGROUND,
        on_wait: Callable[[], None] | None = None,
        wait_notify_s: float | None = None,
    ) -> None:
        if stop is not None and stop():
            raise SlotSkipped
        self._enter_participant(provider_id)
        if self._can_acquire_immediately(priority):
            self._inc_held()
            if priority <= INTERACTIVE:
                self._clear_grace()
            return

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        queue = self.interactive_waiters if priority <= INTERACTIVE else self.background_waiters
        queue.append(fut)

        notify_handle: asyncio.TimerHandle | None = None
        if on_wait is not None:
            delay = DEFAULT_WAIT_NOTIFY_S if wait_notify_s is None else wait_notify_s

            def _fire() -> None:
                if not fut.done():
                    on_wait()

            notify_handle = loop.call_later(max(0.0, delay), _fire)

        try:
            while True:
                try:
                    await asyncio.wait_for(asyncio.shield(fut), STOP_POLL_S if stop else None)
                    return
                except TimeoutError:
                    if stop():
                        raise SlotSkipped from None
        except BaseException:
            if fut.done() and not fut.cancelled():
                self.release(priority, provider_id=provider_id)  # handed a slot while leaving: give it back
            else:
                fut.cancel()
                with contextlib.suppress(ValueError):
                    queue.remove(fut)
                self._leave_participant(provider_id)
                self._wake()
            raise
        finally:
            if notify_handle is not None:
                notify_handle.cancel()


# limit key -> (the loop it was made on, its limit). The loop is kept itself, not its
# id: a closed loop's id can be reused by the next one.
_limits: dict[str, tuple[asyncio.AbstractEventLoop, _Limit]] = {}
# provider_id -> last known limit key (so callers or tests omitting base_url still hit
# the same local server_root limit registered when the provider was created/updated).
_provider_keys: dict[str, str] = {}
# provider_id -> last synced clamped size (set by create/update provider).
_known_provider_sizes: dict[str, int] = {}
# Per-task current `interactive_turn` id so release() knows which turn opened a grace window.
_current_turn_id: dict[int, int] = {}


def reset_for_tests() -> None:
    """Clear all in-memory limiter state between tests."""
    for _loop, lim in list(_limits.values()):
        lim._clear_grace()
    _limits.clear()
    _provider_keys.clear()
    _known_provider_sizes.clear()
    _current_turn_id.clear()


def _resolve_key(provider_id: str, base_url: str | None) -> str:
    if base_url is not None:
        key = limit_key(provider_id, base_url)
        _provider_keys[provider_id] = key
        return key
    return _provider_keys.get(provider_id, provider_id)


def _limit(provider_id: str, size: object, *, base_url: str | None = None) -> _Limit:
    loop = asyncio.get_running_loop()
    key = _resolve_key(provider_id, base_url)
    clamped = clamp(size)
    shared_local = key.startswith("local:")
    current = _limits.get(key)
    if current is None or current[0] is not loop:
        initial = _known_provider_sizes.get(provider_id, clamped)
        lim = _Limit(initial, shared_local=shared_local)
        if shared_local:
            lim.provider_sizes[provider_id] = initial
        current = (loop, lim)
        _limits[key] = current
    else:
        lim = current[1]
        if shared_local and provider_id not in lim.provider_sizes:
            lim.provider_sizes[provider_id] = _known_provider_sizes.get(provider_id, clamped)
    return current[1]


@contextlib.asynccontextmanager
async def slot(
    provider_id: str,
    size: object,
    *,
    base_url: str | None = None,
    priority: int = BACKGROUND,
    stop: Callable[[], bool] | None = None,
    on_wait: Callable[[], None] | None = None,
    wait_notify_s: float | None = None,
) -> AsyncIterator[None]:
    """Hold one of the provider/server's slots for the body of the `async with`.

    For remote providers (or when `base_url` is omitted for an unknown provider), `size`
    sets the initial limit and `resize`/`sync_provider` updates it. For local servers
    sharing a `server_root`, the effective limit is `min(max_concurrent)` across currently
    active/waiting provider rows on that root.
    """
    limit = _limit(provider_id, size, base_url=base_url)
    task = asyncio.current_task()
    turn_id = _current_turn_id.get(id(task)) if task is not None else None
    await limit.acquire(
        stop, provider_id=provider_id, priority=priority, on_wait=on_wait, wait_notify_s=wait_notify_s,
    )
    try:
        yield
    finally:
        limit.release(priority, provider_id=provider_id, turn_id=turn_id)


@contextlib.asynccontextmanager
async def interactive_turn(
    provider_id: str,
    base_url: str | None = None,
    *,
    size: object = 1,
    grace_s: float | None = None,
) -> AsyncIterator[None]:
    """Protect an interactive multi-round turn's prompt KV cache between tool rounds.

    Applies to local servers (and unit tests that omit `base_url`); remote APIs have no
    local KV cache and pass through as a no-op. While inside this scope, releasing an
    `INTERACTIVE` slot opens a `grace_s` window reserving 1 slot against `BACKGROUND`
    waiters so local tool execution (~50–500 ms) does not lose a single-slot server to a
    background job. Exiting the scope cancels any grace window owned by this turn
    immediately and wakes queued `BACKGROUND` waiters.
    """
    if base_url is not None and _is_remote(base_url):
        yield
        return
    limit = _limit(provider_id, size, base_url=base_url)
    turn_id = next(_turn_ids)
    effective_grace = DEFAULT_GRACE_S if grace_s is None else grace_s
    limit._active_turns[turn_id] = max(0.0, float(effective_grace))
    task = asyncio.current_task()
    task_key = id(task) if task is not None else None
    prev_task_turn = _current_turn_id.get(task_key) if task_key is not None else None
    if task_key is not None:
        _current_turn_id[task_key] = turn_id
    try:
        yield
    finally:
        if task_key is not None:
            if prev_task_turn is None:
                _current_turn_id.pop(task_key, None)
            else:
                _current_turn_id[task_key] = prev_task_turn
        limit._active_turns.pop(turn_id, None)
        if limit._grace_owner == turn_id or not limit._active_turns:
            limit._clear_grace()
            limit._wake()


@contextlib.asynccontextmanager
async def drain(base_url: str, *, timeout_s: float = 60.0) -> AsyncIterator[bool]:
    """Pause new acquisitions on a local server root and wait for in-flight Crucible
    requests to finish before unloading (e.g. LM Studio, whose `/api/v1/models/unload`
    cuts off active streams immediately).

    Yields `True` once `held == 0` while keeping new acquisitions paused until context
    exit so no request races into the unload POST, or `False` if `timeout_s` expires
    first. Remote URLs are a no-op yielding `True`.
    """
    if not base_url or _is_remote(base_url):
        yield True
        return
    loop = asyncio.get_running_loop()
    key = limit_key("", base_url)
    current = _limits.get(key)
    if current is None or current[0] is not loop:
        lim = _Limit(1, shared_local=True)
        _limits[key] = (loop, lim)
    else:
        lim = current[1]

    lim._draining += 1
    try:
        if lim.held == 0:
            yield True
            return
        try:
            await asyncio.wait_for(lim._idle_event.wait(), timeout=timeout_s)
            drained = lim.held == 0
        except TimeoutError:
            drained = False
        yield drained
    finally:
        lim._draining = max(0, lim._draining - 1)
        lim._wake()


def resize(provider_id: str, size: object, *, base_url: str | None = None) -> None:
    """Apply a changed `max_concurrent` to a limit already in use on this loop."""
    clamped = clamp(size)
    _known_provider_sizes[provider_id] = clamped
    key = _resolve_key(provider_id, base_url)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    current = _limits.get(key)
    if current is not None and current[0] is loop:
        lim = current[1]
        if lim.shared_local:
            lim.provider_sizes[provider_id] = clamped
        else:
            lim.size = clamped
        lim._wake()


def sync_provider(
    provider_id: str,
    base_url: str | None,
    size: object,
    *,
    old_base_url: str | None = None,
) -> None:
    """Sync a provider row's concurrency limit after create or update (including URL changes)."""
    if old_base_url is not None and limit_key(provider_id, old_base_url) != limit_key(provider_id, base_url):
        forget_provider(provider_id, base_url=old_base_url)
    resize(provider_id, size, base_url=base_url)


def forget_provider(provider_id: str, *, base_url: str | None = None) -> None:
    """Remove a deleted or moved provider row from any shared local limit."""
    old_key = limit_key(provider_id, base_url) if base_url is not None else _provider_keys.pop(provider_id, None)
    _known_provider_sizes.pop(provider_id, None)
    if old_key is None:
        return
    if _provider_keys.get(provider_id) == old_key:
        _provider_keys.pop(provider_id, None)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    current = _limits.get(old_key)
    if current is not None and current[0] is loop:
        lim = current[1]
        if lim.shared_local and provider_id in lim.provider_sizes:
            lim.provider_sizes.pop(provider_id, None)
            lim._wake()


def in_use(provider_id: str, *, base_url: str | None = None) -> int:
    """Slots held right now on the running loop: for tests and diagnostics."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    key = limit_key(provider_id, base_url) if base_url is not None else _provider_keys.get(provider_id, provider_id)
    current = _limits.get(key)
    if current is None or current[0] is not loop:
        return 0
    return current[1].held


def waiting(provider_id: str, *, base_url: str | None = None) -> int:
    """Waiters queued right now (interactive + background) on the running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    key = limit_key(provider_id, base_url) if base_url is not None else _provider_keys.get(provider_id, provider_id)
    current = _limits.get(key)
    if current is None or current[0] is not loop:
        return 0
    return len(current[1].interactive_waiters) + len(current[1].background_waiters)


def get_local_slot_snapshot() -> dict:
    """Aggregate live slot usage across local servers (`shared_local=True`) only.

    Remote APIs are deliberately excluded so TopBar's urgent GPU / slot-wait pill stays
    silent when only remote providers are active.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {
            "waiting_interactive": 0,
            "waiting_background": 0,
            "held": 0,
            "draining": False,
            "in_grace": False,
        }
    waiting_interactive = 0
    waiting_background = 0
    held = 0
    draining = False
    in_grace = False
    for lim_loop, lim in list(_limits.values()):
        if lim_loop is not loop or not lim.shared_local:
            continue
        waiting_interactive += len(lim.interactive_waiters)
        waiting_background += len(lim.background_waiters)
        held += lim.held
        if lim._draining > 0:
            draining = True
        if lim._in_grace():
            in_grace = True
    return {
        "waiting_interactive": waiting_interactive,
        "waiting_background": waiting_background,
        "held": held,
        "draining": draining,
        "in_grace": in_grace,
    }
