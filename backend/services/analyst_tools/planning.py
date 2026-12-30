"""Quota solver, curation plan drafting, workflow guides, and user-docs tools
(`solve_quota`, `propose_plan`, `get_guide`, `search_docs`, `read_doc`)."""
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset
from backend.services import analyst_refs
from backend.services.analyst_context import ContextItem, tool_result_budget
from backend.services.analyst_tools.contracts import (
    IMAGE_NUMBER_MAX,
    Outcome,
    ToolCtx,
    _Args,
    _fail,
    _object,
    plan_drafting_enabled,
)
from backend.services.analyst_tools.filter_resolve import _load_stored_filter
from backend.services.analyst_tools.sets import (
    _MAKE_SET_RANK_MAX,
    _MAKE_SET_TAKE_MAX,
    RankTerm,
)

_QUOTA_CONSTRAINTS_MAX = 64


class QuotaConstraintArg(_Args):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    axis: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=64)
    min_count: int | None = Field(default=None, ge=0, le=_MAKE_SET_TAKE_MAX)
    max_count: int | None = Field(default=None, ge=0, le=_MAKE_SET_TAKE_MAX)
    min_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    max_percent: float | None = Field(default=None, ge=0.0, le=100.0)


class SolveQuotaArgs(_Args):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    target_total: int = Field(ge=1, le=_MAKE_SET_TAKE_MAX)
    constraints: list[QuotaConstraintArg] = Field(default_factory=list, max_length=_QUOTA_CONSTRAINTS_MAX)
    balance_axes: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(
        default=None, min_length=1, max_length=20
    )
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    exclude_rejects: bool = True
    dedupe_similarity: float = Field(default=0.96, ge=0.50, le=1.0)
    no_dedupe: bool = False
    dedupe_across_videos: bool = False
    rank_by: list[RankTerm] | None = Field(default=None, min_length=1, max_length=_MAKE_SET_RANK_MAX)
    diversity_weight: float = Field(default=0.35, ge=0.0, le=1.0)


async def _solve_quota(db: AsyncSession, ds: Dataset, args: SolveQuotaArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import quota_solver

    scope_spec: dict | None = None
    if args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        scope_spec = stored

    rank_pairs = [(t.field, t.direction) for t in args.rank_by] if args.rank_by is not None else None
    dedupe_sim = None if args.no_dedupe else args.dedupe_similarity

    try:
        res = await quota_solver.solve_and_save_quota_set(
            db,
            dataset_id=ds.id,
            target_total=args.target_total,
            constraints=[c.model_dump(exclude_none=True) for c in args.constraints],
            balance_axes=args.balance_axes,
            scope_spec=scope_spec,
            exclude_rejects=args.exclude_rejects,
            dedupe_similarity=dedupe_sim,
            dedupe_across_videos=args.dedupe_across_videos,
            rank_by=rank_pairs,
            diversity_weight=args.diversity_weight,
            chat_id=ctx.chat_id,
            save_set=True,
            seed=f"{ctx.chat_id}:{ds.id}:{args.target_total}",
        )
    except ValueError as exc:
        return _fail(str(exc))

    sel_n = len(res.selected_ids)
    ru_n = len(res.runner_up_ids)
    if sel_n == 0 or res.set_id is None:
        return Outcome([ContextItem(
            "numbers",
            f"Solved 0 images out of {res.candidate_count} candidates (target {res.target_total}); no set was saved.",
            own=True,
        )])

    keep_spec = {"image_set": res.set_id, "image_set_part": "keep"}
    keep_ref = await analyst_refs.number_filter(db, ctx.chat_id, keep_spec)
    ru_ref: int | None = None
    if ru_n > 0:
        ru_spec = {"image_set": res.set_id, "image_set_part": "runner_up"}
        ru_ref = await analyst_refs.number_filter(db, ctx.chat_id, ru_spec)

    items: list[ContextItem] = [
        ContextItem(
            "numbers",
            f"Selected {sel_n} of target {res.target_total} images -> [[filter:{keep_ref}]]"
            + (f" ({ru_n} runner-ups -> [[filter:{ru_ref}]])" if ru_ref is not None else "")
            + f" from {res.candidate_count} candidates ({res.unique_group_count} unique dedupe groups, "
            f"{res.dedupe_groups_collapsed} near-duplicate copies collapsed).",
            own=True,
        ),
    ]
    if res.missing_vector_count:
        items.append(ContextItem(
            "numbers",
            f"{res.missing_vector_count} candidate(s) had no CLIP vector (treated as singleton groups).",
            own=True,
        ))
    if res.missing_score_count:
        items.append(ContextItem(
            "numbers",
            f"{res.missing_score_count} candidate(s) missed one or more rank_by scores (ranked with neutral fallback).",
            own=True,
        ))
    if res.mixed_aesthetic_models:
        items.append(ContextItem(
            "numbers",
            "Note: aesthetic_score spans multiple models (" + ", ".join(res.mixed_aesthetic_models) + ").",
            own=True,
        ))
    if res.stale_selected_count or res.stale_candidate_count:
        items.append(ContextItem(
            "numbers",
            f"Note: {res.stale_selected_count} selected image(s) "
            f"({res.stale_candidate_count} of {res.candidate_count} candidates) "
            "carry stale attribute tags on solved axes (pixels changed or rubric edited since tagging).",
            own=True,
        ))

    shortfalls = [r for r in res.constraint_reports if r.shortfall > 0]
    if shortfalls:
        total_short = sum(r.shortfall for r in shortfalls)
        cap_blocked = any(r.supply_groups >= r.min_count for r in shortfalls)
        note = (
            " Some constraints had enough single-axis supply, so cross-axis caps or solver limits "
            "prevented meeting them."
            if cap_blocked
            else ""
        )
        items.append(ContextItem(
            "numbers",
            f"{len(shortfalls)} constraint(s) had shortfalls totaling {total_short} images.{note}",
            own=True,
        ))
    for r in res.constraint_reports:
        cap_str = f", max {r.max_count}" if r.max_count is not None else ""
        if r.shortfall > 0 and r.supply_groups >= r.min_count:
            sf_str = (
                f" [SHORTFALL {r.shortfall} — prevented by cross-axis caps or solver limits, "
                "not single-axis supply]"
            )
        elif r.shortfall > 0:
            sf_str = f" [SHORTFALL {r.shortfall}]"
        else:
            sf_str = " [ok]"
        items.append(ContextItem(
            "identity",
            f"{r.axis}={r.value}: selected {r.selected_count} (min {r.min_count}{cap_str}; "
            f"supply {r.supply_groups} groups){sf_str}",
            prefix="Quota: ",
        ))
    for ax_key, counts in res.balance_summary.items():
        bits = ", ".join(f"{vk}={cnt}" for vk, cnt in counts.items() if cnt > 0)
        if bits:
            items.append(ContextItem("identity", f"{ax_key}: {bits}", prefix="Distribution: "))

    items.append(ContextItem(
        "numbers",
        f"Fixed quota set: write [[filter:{keep_ref}]] in your reply so the user can inspect it in Gallery, "
        "click Save as Label, or click Export this Set.",
        own=True,
    ))
    return Outcome(items)


# --- propose_plan ------------------------------------------------------------------


class PlanStepArg(_Args):
    kind: Literal[
        "ensure_scores",
        "create_axes",
        "tag_attributes",
        "find_near_duplicates",
        "solve_quota",
        "visual_audit",
        "backfill_quota",
        "make_set",
        "apply_action",
    ]
    title: str = Field(min_length=1, max_length=120)
    params: dict = Field(default_factory=dict)


class ProposePlanArgs(_Args):
    title: str = Field(min_length=1, max_length=120)
    goal: str = Field(min_length=1, max_length=500)
    steps: list[PlanStepArg] = Field(min_length=1, max_length=12)


async def _propose_plan(db: AsyncSession, ds: Dataset, args: ProposePlanArgs, ctx: ToolCtx) -> Outcome:
    if ctx.in_wakeup:
        return _fail(
            "Cannot propose a new plan during an automated plan update; "
            "wait for the user to ask in chat."
        )
    from backend.models import Chat
    from backend.services import analyst_plan_service

    chat = await db.get(Chat, ctx.chat_id)
    raw = {
        "title": args.title,
        "goal": args.goal,
        "steps": [s.model_dump() for s in args.steps],
    }
    res = await analyst_plan_service.validate_and_dry_run_plan(
        db, ds, chat, raw, ctx.privacy
    )
    if res.error:
        return _fail(res.error)

    items: list[ContextItem] = [
        ContextItem(
            "numbers",
            f"Plan staged: {len(res.draft['steps'])} step{'s' if len(res.draft['steps']) != 1 else ''} "
            f"(~{res.draft['estimated_tokens']:,} est. tokens).",
            own=True,
        ),
        ContextItem("identity", res.draft["title"], prefix="Plan: "),
    ]
    for st in res.draft["steps"]:
        tier_tag = "Tier 1 (opt-in)" if st["tier"] == 1 else "Tier 0"
        est_note = ""
        est = st.get("estimate") or {}
        if est.get("images"):
            est_note = f", ~{int(est['images']):,} imgs"
        if est.get("tokens"):
            est_note += f", ~{int(est['tokens']):,} tok"
        items.append(ContextItem(
            "numbers",
            f"Step {st['step_index'] + 1} [{st['kind']}, {tier_tag}{est_note}].",
            own=True,
        ))
    for w in res.warnings:
        items.append(ContextItem("numbers", f"Note: {w}", own=True))
    items.append(ContextItem(
        "numbers",
        "The Plan Card will attach to this reply once you finish answering; nothing runs until the user approves it.",
        own=True,
    ))
    return Outcome(items, staged_plan=res.draft)


class GetGuideArgs(_Args):
    topic: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _normalize_topic(self) -> "GetGuideArgs":
        self.topic = self.topic.strip().lower()
        if not self.topic:
            raise ValueError("Topic must not be blank.")
        return self


async def _get_guide(db: AsyncSession, ds: Dataset, args: GetGuideArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import analyst_guides

    available = {
        g.topic: g
        for g in analyst_guides.offered_guides(
            ctx.privacy, has_training_runs=ctx.has_training_runs
        )
    }
    guide = available.get(args.topic)
    if guide is None:
        if args.topic == "plan" and not plan_drafting_enabled():
            return _fail("The 'plan' guide is not available yet.")
        if args.topic == "training" and not ctx.has_training_runs:
            return _fail(
                "The 'training' guide is not available: this dataset has no training runs yet."
            )
        if args.topic in analyst_guides.GUIDES:
            return _fail(
                f"The {args.topic!r} guide is not available under this chat's privacy settings."
            )
        opts = ", ".join(available)
        return _fail(
            f"Unknown guide topic. Available topics: {opts}." if opts
            else "No guides are available under this chat's privacy settings."
        )
    return Outcome([ContextItem("numbers", sec, own=True) for sec in guide.render(True)])


def _get_guide_parameters(topics: list[str] | None = None) -> dict:
    from backend.services import analyst_guides

    enum = topics if topics is not None else list(analyst_guides.GUIDES)
    return _object(
        {"topic": {"type": "string", "enum": enum, "description": "Guide topic to load."}},
        ("topic",),
    )


class SearchDocsArgs(_Args):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=6, ge=1, le=12)

    @model_validator(mode="after")
    def _not_blank(self):
        if not self.query.strip():
            raise ValueError("query must not be blank")
        return self


class ReadDocArgs(_Args):
    doc: str = Field(min_length=1, max_length=80)
    section: str | None = Field(default=None, min_length=1, max_length=120)
    offset: int = Field(default=0, ge=0, le=500_000)

    @model_validator(mode="after")
    def _not_blank(self):
        if not self.doc.strip():
            raise ValueError("doc must not be blank")
        if self.section is not None and not self.section.strip():
            raise ValueError("section must not be blank")
        return self


async def _search_docs(db: AsyncSession, ds: Dataset, args: SearchDocsArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import user_docs_service

    hits = user_docs_service.search_docs(args.query, limit=args.limit)
    noun = "match" if len(hits) == 1 else "matches"
    items: list[ContextItem] = [ContextItem(None, f"Docs search: {len(hits)} {noun}.", own=True)]
    if not hits:
        items.append(ContextItem(
            None,
            "No documentation sections matched. Try broader keywords, or call read_doc with a topic slug "
            "(e.g. captioning, gallery, export, scoring, comfyui, settings).",
            own=True,
        ))
        return Outcome(items)
    for hit in hits:
        label = f"{hit.ref} — {hit.doc_title} · {hit.heading}" if hit.anchor else f"{hit.ref} — {hit.doc_title}"
        line = f"{label}: {hit.excerpt}" if hit.excerpt else label
        items.append(ContextItem(None, line, own=True))
    items.append(ContextItem(
        None,
        'Call read_doc(doc="<slug>", section="<anchor>") to read a section in full, '
        "and cite [[doc:...]] references in your reply.",
        own=True,
    ))
    return Outcome(items)


async def _read_doc(db: AsyncSession, ds: Dataset, args: ReadDocArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import user_docs_service

    def _header_for(res: user_docs_service.DocReadResult) -> str:
        if res.mode == "outline":
            return f"Doc outline: [[doc:{res.doc_slug}]] — {res.doc_title}"
        if res.mode == "section":
            range_note = (
                f" (chars {res.offset}–{res.next_offset or res.total_chars} of {res.total_chars})"
                if (res.offset > 0 or res.next_offset is not None)
                else ""
            )
            if res.is_intro:
                return f"Doc: [[doc:{res.doc_slug}]] — {res.doc_title} · Intro{range_note}"
            return f"Doc: [[doc:{res.doc_slug}#{res.anchor}]] — {res.doc_title} · {res.heading}{range_note}"
        return f"Doc: [[doc:{res.doc_slug}]] — {res.doc_title}"

    budget = tool_result_budget("Result of read_doc", ctx.max_chars)
    content_budget = max(400, min(user_docs_service.DEFAULT_READ_MAX_CHARS, budget - 260))
    res = user_docs_service.read_doc(
        args.doc,
        section=args.section,
        offset=args.offset,
        max_chars=content_budget,
    )
    if not res.ok:
        return _fail(res.error or "Documentation page or section not found.")
    header = _header_for(res)
    # Re-budget against the actual rendered header length (+32 chars headroom in case
    # tightening adds a char-range suffix to the header) so `render_tool_result` never
    # drops `res.content`.
    if (len(header) + 3) + (len(res.content) + 3) > budget:
        exact_budget = max(200, budget - (len(header) + 3) - 3 - 32)
        res = user_docs_service.read_doc(
            args.doc,
            section=args.section,
            offset=args.offset,
            max_chars=exact_budget,
        )
        if not res.ok:
            return _fail(res.error or "Documentation page or section not found.")
        header = _header_for(res)
    return Outcome([
        ContextItem(None, header, own=True),
        ContextItem(None, res.content, own=True),
    ])
