"""Listener management, run cancellation, chat/dataset delete guards, idle waits, and shutdown."""
import asyncio
import contextlib

from backend.services.chat_runner.state import (
    _deleting_chats,
    _deleting_datasets,
    _facade_attr,
    _Run,
    _runs,
    _Starting,
    _starting,
    active_for_chat,
)


def listen(run: _Run) -> asyncio.Queue:
    """A queue that gets the run's `start` (with the text so far) and every event after."""
    q: asyncio.Queue = asyncio.Queue()
    q.put_nowait(run.start_event())
    if run.final is not None:
        q.put_nowait(run.final)
    else:
        run.listeners.add(q)
    return q


def stop_listening(run: _Run, q: asyncio.Queue) -> None:
    run.listeners.discard(q)


async def _stop(run: _Run, *, by_user: bool) -> None:
    """Cancel the run's call, unless it is already storing its reply, and wait until it
    has ended. `asyncio.wait` neither passes a cancel of the caller into the task nor
    swallows one aimed at the caller (PM-027)."""
    run.user_cancelled = run.user_cancelled or (by_user and not run.ending)
    task = run.task
    if task is None or task.done():
        return
    if not run.ending:
        task.cancel()
    await asyncio.wait({task})


async def cancel(message_id: int) -> bool:
    """Stop one reply, keeping its text as `cancelled`. False when none is running."""
    run = _runs.get(message_id)
    if run is None:
        return False
    await _facade_attr("_stop", _stop)(run, by_user=True)
    return True


async def _starts_settled(markers: list[_Starting]) -> None:
    """Wait for sends that are still starting. A send inside `_start` has no run to stop
    yet, and a delete that went ahead took the chat from under it: the send then failed
    on its own INSERT, a 500. Once it has settled, its run is in `_runs` to be stopped,
    or it was refused and stored nothing."""
    for marker in markers:
        await marker.done.wait()


async def cancel_chat(chat_id: str) -> None:
    """Stop the chat's reply, one still starting included."""
    await _starts_settled([m for c, m in _starting.items() if c == chat_id])
    stop_fn = _facade_attr("_stop", _stop)
    for run in [r for r in _runs.values() if r.chat_id == chat_id]:
        await stop_fn(run, by_user=True)


async def cancel_dataset(dataset_id: str) -> None:
    """Stop every reply in a dataset's chats, one still starting included."""
    await _starts_settled([m for m in _starting.values() if m.dataset_id == dataset_id])
    stop_fn = _facade_attr("_stop", _stop)
    for run in [r for r in _runs.values() if r.dataset_id == dataset_id]:
        await stop_fn(run, by_user=True)


@contextlib.asynccontextmanager
async def deleting(*, chat_id: str | None = None, dataset_id: str | None = None):
    """Hold a chat, or every chat of a dataset, closed to new sends while a route deletes
    it: stop what is running or starting, then let the route delete and commit inside the
    block.

    Stopping alone leaves a gap. `cancel_chat` waits on the replies it found, and the
    route then awaits its own delete; a send that begins in between has nothing waiting
    for it, and either fails on its INSERT once the delete commits, or commits first and
    runs a billed call against rows the cascade is about to remove. The mark goes in
    before the first await, so a send has either reached `_starting` already, and is
    waited for, or is refused with a 409."""
    from backend.services import analyst_plan_service

    marks, key = (_deleting_chats, chat_id) if chat_id is not None else (_deleting_datasets, dataset_id)
    marks.add(key)
    try:
        await analyst_plan_service.cancel_wakeups(chat_id=chat_id, dataset_id=dataset_id)
        if chat_id is not None:
            await cancel_chat(chat_id)
        else:
            await cancel_dataset(dataset_id)
        yield
    finally:
        marks.discard(key)


async def _wait_for_chat_idle(
    chat_id: str, timeout_s: float | None, *, dataset_id: str | None = None
) -> bool:
    """Wait up to `timeout_s` (or until idle when `timeout_s is None`) for any
    interactive send on `chat_id` to finish. Returns `False` immediately if the chat or
    dataset enters `deleting`, or when `timeout_s` expires."""
    deadline = (
        None if timeout_s is None else asyncio.get_running_loop().time() + timeout_s
    )
    while True:
        if chat_id in _deleting_chats or (
            dataset_id is not None and dataset_id in _deleting_datasets
        ):
            return False
        marker = _starting.get(chat_id)
        active = active_for_chat(chat_id)
        if marker is None and active is None:
            return True
        if deadline is not None:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                return False
            step = min(rem, 0.5)
        else:
            step = 0.5
        if marker is not None and not marker.done.is_set():
            try:
                await asyncio.wait_for(marker.done.wait(), timeout=step)
            except asyncio.TimeoutError:
                pass
        elif active is not None and active.task is not None and not active.task.done():
            await asyncio.wait({active.task}, timeout=step)
        else:
            await asyncio.sleep(min(step, 0.05))


async def stop_all() -> None:
    """At shutdown: every reply in flight ends as `error: interrupted`."""
    from backend.services import analyst_plan_service

    tasks = list(analyst_plan_service._wakeup_tasks)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.wait(tasks)
    stop_fn = _facade_attr("_stop", _stop)
    for run in list(_runs.values()):
        await stop_fn(run, by_user=False)
