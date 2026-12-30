"""Periodic partial-reply flushing, final message persistence, reference validation,
deterministic wakeup fallback messages, and startup interrupted-row sweeping."""
import asyncio
import logging

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatMessage, ChatRef, OpenAIProvider
from backend.schemas.chat import ChatMessageOut
from backend.services import (
    analyst_actions,
    health_service,
    note_proposals,
    user_docs_service,
)
from backend.services.chat_runner.budgets import record_llm_usage
from backend.services.chat_runner.state import (
    _SUGGESTION_BLOCKS_RE,
    DOC_REF_RE,
    FINDING_REF_RE,
    FLUSH_EVERY_S,
    INTERRUPTED_DETAIL,
    MAX_INVALID_REFS,
    NUMBER_REF_RE,
    RELATED_MAX,
    RELATED_MIN,
    _facade_attr,
    _Provider,
    _Run,
)

logger = logging.getLogger("backend.services.chat_runner")


async def _flush_loop(run: _Run) -> None:
    """Write the reply so far to its row about once a second."""
    from backend.database import AsyncSessionLocal

    written = 0
    while True:
        await asyncio.sleep(_facade_attr("FLUSH_EVERY_S", FLUSH_EVERY_S))
        text = run.text
        if len(text) == written:
            continue
        try:
            async with AsyncSessionLocal() as s:
                await s.execute(
                    update(ChatMessage).where(ChatMessage.id == run.message_id).values(content=text)
                )
                await s.commit()
            written = len(text)
        except Exception:  # noqa: BLE001 — the final write still lands
            logger.warning("Could not save the partial reply of chat message %s", run.message_id, exc_info=True)


async def _related(db: AsyncSession, dataset_id: str, text: str) -> list[str]:
    report = await health_service.get_health(db, dataset_id, write_back=False)
    if report is None:
        return []
    known = {f.id for f in (*report.findings, *report.dismissed)}
    out: list[str] = []
    for fid in FINDING_REF_RE.findall(text):
        if fid in known and fid not in out:
            out.append(fid)
    for f in report.findings:
        if len(out) >= RELATED_MIN:
            break
        if f.id not in out:
            out.append(f.id)
    return out[:RELATED_MAX]


async def _record_ref_state(db: AsyncSession, msg: ChatMessage, text: str) -> None:
    """Record the highest committed `ChatRef.n` per kind when `msg` finished, and any
    `[[image:N]]` / `[[filter:N]]` / `[[doc:...]]` citations in prose that had not been
    issued or do not resolve to a real user-doc page/section (Decision 25 Step 3). Chips
    on the frontend link only within `refs_ceiling`, so a made-up number never binds
    retroactively once a later turn issues it."""
    rows = (await db.execute(
        select(ChatRef.kind, ChatRef.n).where(ChatRef.chat_id == msg.chat_id)
    )).all()
    issued_images = {int(n) for kind, n in rows if kind == "image"}
    issued_filters = {int(n) for kind, n in rows if kind == "filter"}
    msg.refs_ceiling = {
        "image": max(issued_images, default=0),
        "filter": max(issued_filters, default=0),
    }
    prose = _SUGGESTION_BLOCKS_RE.sub("", text or "")
    invalid: list[str] = []
    for kind, raw_n in NUMBER_REF_RE.findall(prose):
        n = int(raw_n)
        ok = (n in issued_images) if kind == "image" else (n in issued_filters)
        if not ok:
            tag = f"{kind}:{n}"
            if tag not in invalid:
                invalid.append(tag)
                if len(invalid) >= MAX_INVALID_REFS:
                    break
    doc_matches = DOC_REF_RE.findall(prose)
    if doc_matches and len(invalid) < MAX_INVALID_REFS:
        docs_index = user_docs_service.get_index()
        seen_docs: set[tuple[str, str | None]] = set()
        for raw_slug, raw_anchor in doc_matches:
            if len(invalid) >= MAX_INVALID_REFS:
                break
            slug = raw_slug.lower()
            if slug.endswith(".md"):
                slug = slug[:-3]
            anchor = raw_anchor.lower() if raw_anchor else None
            key = (slug, anchor)
            if key in seen_docs:
                continue
            seen_docs.add(key)
            if user_docs_service.resolve_doc_ref(slug, anchor, index=docs_index) is None:
                tag = f"doc:{slug}#{anchor}" if anchor else f"doc:{slug}"
                if tag not in invalid:
                    invalid.append(tag)
    msg.invalid_refs = invalid or None


async def _finish(
    run: _Run, cfg: _Provider, status: str, error_kind: str | None, detail: str | None,
    tokens_in: int | None, tokens_out: int | None, estimated: bool, record: bool,
    totals: list | None = None, *, cached: int | None = None,
) -> None:
    """Store the last call's usage, then the reply. `totals` are the tool rounds' tokens,
    already recorded; the message carries the sum of every call in the turn. `cached` is
    the part of the last call's input read from the server's prompt cache, when it said;
    the rounds' are on `run.tokens_cached` already."""
    from backend.database import AsyncSessionLocal

    text = run.text
    prior_in, prior_out, prior_est, rounds_before = totals or (0, 0, False, 0)
    async with AsyncSessionLocal() as s:
        msg = await s.get(ChatMessage, run.message_id)
        if record:
            await record_llm_usage(
                provider_id=cfg.id,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                tokens_cached=cached,
                estimated=estimated,
                billed=cfg.billed,
                source="chat",
                chat_id=run.chat_id if msg is not None else None,
                message_id=run.message_id if msg is not None else None,
                session=s,
            )
            # Usage before the reply: a failure writing the reply must not lose it.
            await s.commit()
            run.add_cached(cached)
        if record or rounds_before:
            sum_in = prior_in + (tokens_in if record else 0)
            sum_out = prior_out + (tokens_out if record else 0)
            sum_est = bool(prior_est or (record and estimated))
        if record:
            run.emit("usage", {"tokens_in": sum_in, "tokens_out": sum_out, "estimated": sum_est,
                               "tokens_cached": run.tokens_cached})
        if msg is None:
            payload = {"message_id": run.message_id, "status": status}
        else:
            msg.content = text
            msg.status = status
            msg.error_kind = error_kind
            msg.error_detail = detail
            if record or rounds_before:
                msg.tokens_in, msg.tokens_out, msg.tokens_estimated = sum_in, sum_out, sum_est
                msg.tokens_cached = run.tokens_cached
            if status != "error" or text:
                try:
                    msg.related_findings = await _facade_attr("_related", _related)(s, run.dataset_id, text)
                except Exception:  # noqa: BLE001 — the strip is a nicety
                    logger.warning("Could not pick related findings for chat %s", run.chat_id, exc_info=True)
                try:
                    await _facade_attr("_record_ref_state", _record_ref_state)(s, msg, text)
                except Exception:  # noqa: BLE001 — ref feedback must not lose the reply
                    logger.warning("Could not record ref state for chat %s", run.chat_id, exc_info=True)
            # Only a reply that finished: a stopped or cut-off one may hold half a block.
            if status == "complete" and error_kind is None:
                try:
                    await note_proposals.store(s, msg, run.dataset_id)
                except Exception:  # noqa: BLE001 — a reply without its proposals still stands
                    logger.warning("Could not read the note proposals of chat %s", run.chat_id, exc_info=True)
                    msg.proposals.clear()
                try:
                    await analyst_actions.store(s, msg, run.dataset_id)
                except Exception:  # noqa: BLE001 — a reply without its actions still stands
                    logger.warning("Could not read the actions of chat %s", run.chat_id, exc_info=True)
                    msg.actions.clear()
                    msg.dropped_actions = None
                if run.staged_plan is not None:
                    try:
                        from backend.services import analyst_plan_service

                        await analyst_plan_service.create_draft_plan(
                            s,
                            chat_id=run.chat_id,
                            message_id=msg.id,
                            dataset_id=run.dataset_id,
                            draft=run.staged_plan,
                        )
                    except Exception:  # noqa: BLE001 — a reply without its plan still stands
                        logger.warning("Could not persist drafted plan for chat %s", run.chat_id, exc_info=True)
            await s.commit()
            if run.staged_plan is not None:
                await s.refresh(msg, ["plans"])
            out_msg = ChatMessageOut.model_validate(msg)
            if out_msg.plans and getattr(msg, "plans", None):
                from backend.services import analyst_plan_service

                plans_by_id = {p.id: p for p in msg.plans}
                for plan_out in out_msg.plans:
                    orm_plan = plans_by_id.get(plan_out.id)
                    if orm_plan is not None:
                        plan_prov = await s.get(OpenAIProvider, orm_plan.provider_id) if orm_plan.provider_id else None
                        analyst_plan_service.enrich_plan_out(orm_plan, plan_out, provider=plan_prov)
            payload = out_msg.model_dump(mode="json")
    run.final = ("error" if status == "error" else "done", payload)
    run.emit(*run.final)


async def _finish_failed(run: _Run) -> None:
    """The reply could not be stored: mark the row an error if possible, record
    `refs_ceiling` / `invalid_refs` so flushed partial text cannot bind retroactively,
    and send every listener a final `error` so none waits forever."""
    from backend.database import AsyncSessionLocal

    detail = "Crucible could not save this reply; see the log."
    refs_ceiling: dict[str, int] | None = None
    invalid_refs: list[str] | None = None
    try:
        async with AsyncSessionLocal() as s:
            msg = await s.get(ChatMessage, run.message_id)
            if msg is not None:
                msg.status = "error"
                msg.error_kind = "fatal"
                msg.error_detail = detail
                msg.content = run.text
                try:
                    with s.no_autoflush:
                        await _facade_attr("_record_ref_state", _record_ref_state)(s, msg, run.text)
                    refs_ceiling = msg.refs_ceiling
                    invalid_refs = msg.invalid_refs
                except Exception:  # noqa: BLE001 — ref feedback must not block marking failed
                    logger.warning(
                        "Could not record ref state in _finish_failed for chat %s",
                        run.chat_id, exc_info=True,
                    )
                await s.commit()
    except Exception:  # noqa: BLE001 — the startup sweep catches a row left partial
        logger.error("Analyst chat %s: could not mark the reply failed", run.chat_id, exc_info=True)
    payload: dict = {
        "id": run.message_id, "status": "error", "error_kind": "fatal",
        "error_detail": detail, "content": run.text,
    }
    if refs_ceiling is not None:
        payload["refs_ceiling"] = refs_ceiling
    if invalid_refs is not None:
        payload["invalid_refs"] = invalid_refs
    run.final = ("error", payload)
    run.emit(*run.final)


async def _write_deterministic_wakeup_message(
    chat_id: str, dataset_id: str, summary_lines: list[str]
) -> None:
    """Fallback assistant message when an LLM wakeup cannot run (GPU busy, no provider,
    budget reached, or interactive send stayed busy)."""
    from backend.database import AsyncSessionLocal

    text = "\n".join(summary_lines).strip() or "Plan update recorded."
    async with AsyncSessionLocal() as s:
        if await s.get(Chat, chat_id) is None:
            return
        next_seq = int(
            await s.scalar(
                select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == chat_id)
            )
        ) + 1
        msg = ChatMessage(
            chat_id=chat_id,
            seq=next_seq,
            role="assistant",
            content=text,
            status="complete",
            model=None,
        )
        s.add(msg)
        await s.flush()
        try:
            msg.related_findings = await _facade_attr("_related", _related)(s, dataset_id, text)
        except Exception:  # noqa: BLE001
            pass
        try:
            await _facade_attr("_record_ref_state", _record_ref_state)(s, msg, text)
        except Exception:  # noqa: BLE001
            pass
        await s.commit()


async def mark_interrupted() -> int:
    """At startup: a `partial` row left by a crash becomes `error: interrupted`, recording
    `refs_ceiling` / `invalid_refs` so flushed partial text citing unissued numbers cannot
    bind retroactively once a later turn issues them."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        rows = list((await s.execute(
            select(ChatMessage).where(ChatMessage.status == "partial")
        )).scalars().all())
        if not rows:
            return 0
        for msg in rows:
            msg.status = "error"
            msg.error_kind = "interrupted"
            msg.error_detail = INTERRUPTED_DETAIL
            try:
                with s.no_autoflush:
                    await _facade_attr("_record_ref_state", _record_ref_state)(s, msg, msg.content or "")
            except Exception:  # noqa: BLE001 — ref feedback must not stop the startup sweep
                logger.warning(
                    "Could not record ref state while sweeping chat %s message %s",
                    msg.chat_id, msg.id, exc_info=True,
                )
        await s.commit()
        return len(rows)
