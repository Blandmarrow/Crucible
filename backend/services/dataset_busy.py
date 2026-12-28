"""In-process dataset busy locks (layered holds + plan-scoped ContextVar).

Versioning jobs (restore, checkout, snapshot, branch-init, prune) and active Analyst
Plan-and-Run sessions (`running` / `waking`, Decision 27) rewrite or depend on dataset
state; an interactive edit landing mid-run would race them. Background jobs are already
serialized by the single job queue — only the direct mutation endpoints need a guard,
and the app is single-process, so in-memory holds are sufficient.

Layered holds:
- Every `with busy(dataset_id, reason):` pushes a distinct token and pops only its own
  token on exit, so nested or overlapping holds never prematurely clear an outer lock.
- Active plans acquire a plan-scoped hold (`acquire_plan_busy(dataset_id, plan_id)`) and
  release it when paused, waiting on calibration, completed, or cancelled.
- Plan-owned steps run inside `plan_busy_scope(plan_id)`, which sets a `ContextVar` so
  `ensure_not_busy(dataset_id)` allows the plan's *own* steps through while still
  blocking external HTTP mutations (HTTP 409) and still refusing if an unrelated
  non-plan hold is active.
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import uuid4

from fastapi import HTTPException

_current_plan_id: ContextVar[str | None] = ContextVar("crucible_current_plan_id", default=None)


@dataclass(frozen=True)
class _BusyHold:
    token: str
    reason: str
    owner_plan_id: str | None = None


_holds: dict[str, list[_BusyHold]] = {}


def _push_hold(dataset_id: str, reason: str, *, owner_plan_id: str | None = None) -> str:
    token = str(uuid4())
    _holds.setdefault(dataset_id, []).append(
        _BusyHold(token=token, reason=reason, owner_plan_id=owner_plan_id)
    )
    return token


def _pop_hold(dataset_id: str, token: str) -> None:
    holds = _holds.get(dataset_id)
    if not holds:
        return
    remaining = [h for h in holds if h.token != token]
    if remaining:
        _holds[dataset_id] = remaining
    else:
        _holds.pop(dataset_id, None)


class busy:
    """Mark a dataset busy for the duration of the block.

    Supports both ``with busy(...)`` and ``async with busy(...)`` — setting and
    clearing the hold is pure sync work (no awaiting), so the async protocol just
    delegates to the sync one. Reentrant and safe inside an active plan's
    `plan_busy_scope`: popping this hold never removes an outer hold.
    """

    def __init__(self, dataset_id: str, reason: str):
        self._dataset_id = dataset_id
        self._reason = reason
        self._token: str | None = None

    def __enter__(self):
        self._token = _push_hold(
            self._dataset_id,
            self._reason,
            owner_plan_id=_current_plan_id.get(),
        )
        return self

    def __exit__(self, *exc):
        if self._token is not None:
            _pop_hold(self._dataset_id, self._token)
            self._token = None
        return False

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, *exc):
        return self.__exit__(*exc)


class plan_busy_scope:
    """Bind the current execution context to `plan_id` so the plan's own steps
    pass `ensure_not_busy` against that plan's hold while external callers still
    receive HTTP 409."""

    def __init__(self, plan_id: str | None):
        self._plan_id = plan_id
        self._ctx_token: Token[str | None] | None = None

    def __enter__(self):
        self._ctx_token = _current_plan_id.set(self._plan_id)
        return self

    def __exit__(self, *exc):
        if self._ctx_token is not None:
            _current_plan_id.reset(self._ctx_token)
            self._ctx_token = None
        return False

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, *exc):
        return self.__exit__(*exc)


def acquire_plan_busy(
    dataset_id: str, plan_id: str, reason: str = "analyst plan running"
) -> None:
    """Register (idempotently) a plan-scoped busy hold for an active AnalystPlan."""
    holds = _holds.get(dataset_id, [])
    if any(h.owner_plan_id == plan_id and h.token == f"plan:{plan_id}" for h in holds):
        return
    _holds.setdefault(dataset_id, []).append(
        _BusyHold(token=f"plan:{plan_id}", reason=reason, owner_plan_id=plan_id)
    )


def release_plan_busy(dataset_id: str, plan_id: str) -> None:
    """Release the plan-scoped busy hold for `plan_id`, leaving any other holds intact."""
    _pop_hold(dataset_id, f"plan:{plan_id}")


def release_plan_busy_by_id(plan_id: str) -> None:
    """Release `plan:{plan_id}` across all datasets (safe even after the plan row was deleted)."""
    target_token = f"plan:{plan_id}"
    for ds_id in list(_holds):
        _pop_hold(ds_id, target_token)


def has_plan_busy(dataset_id: str, plan_id: str | None = None) -> bool:
    """Return True if `dataset_id` currently has a plan-scoped hold (for `plan_id` if given)."""
    holds = _holds.get(dataset_id, [])
    if plan_id is not None:
        return any(h.token == f"plan:{plan_id}" for h in holds)
    return any(h.token.startswith("plan:") for h in holds)


def blocking_reason(dataset_id: str, *, allow_plan_id: str | None = None) -> str | None:
    """Return the first active busy reason blocking this caller, or None."""
    active_plan = allow_plan_id if allow_plan_id is not None else _current_plan_id.get()
    for hold in _holds.get(dataset_id, ()):
        if hold.owner_plan_id is not None and hold.owner_plan_id == active_plan:
            continue
        return hold.reason
    return None


def ensure_not_busy(dataset_id: str, *, allow_plan_id: str | None = None) -> None:
    reason = blocking_reason(dataset_id, allow_plan_id=allow_plan_id)
    if reason is not None:
        raise HTTPException(
            409, f"Dataset is busy ({reason}). Try again when the job finishes."
        )
