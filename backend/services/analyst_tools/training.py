"""Analyst tools for M14 Phase 5b LoRA training run analysis:
`list_training_runs`, `compare_training_runs`, and `view_training_samples`.

Every field is routed through `ContextItem` / `SampleImageItem` / `ImageItem`
under its exact privacy category (Analyst Invariant #1). Forbidden columns
(`source_dir`, `import_config_json`, `raw_config_text`, `TrainingCheckpoint.filename`,
`TrainingSample.clip_embedding`) are never queried by any handler; the three tool
handlers also never query `TrainingSample.rel_path` (`analyst_images.materialize_training_samples`
loads and validates `rel_path` via `resolve_sample_path` without sending it to the LLM).
"""
from __future__ import annotations

from itertools import zip_longest
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationInfo, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, DatasetVersion, Image, TrainingCheckpoint, TrainingRun, TrainingSample
from backend.services import analyst_refs
from backend.services.analyst_context import TOOL_LOOP_LIMIT_MAX, ContextItem, base_name
from backend.services.analyst_images import VIEW_PER_CALL, VIEW_PER_REPLY
from backend.services.analyst_tools.contracts import Outcome, Tool, ToolCtx, _Args, _fail, _object
from backend.services.analyst_tools.training_format import (
    TRAINING_SHEET_SAMPLES_MAX,
    build_sample_view_items,
    emit_checkpoint_rows_interleaved,
    emit_checkpoint_summary,
    emit_diff_dataset_summary,
    emit_diff_hyperparams,
    emit_loss_curve,
    emit_single_dataset_summary,
    emit_single_hyperparams,
    format_loss_summary_brief,
    order_training_samples,
    pack_training_samples,
    snippet,
)

TRAINING_RUNS_MAX = 50
TRAINING_STEPS_MAX = 12
TRAINING_SAMPLE_PAGES_MAX = 200
_SQLITE_INT64_MAX = (1 << 63) - 1

_RUN_LIST_COLS = (
    TrainingRun.id, TrainingRun.parent_run_id, TrainingRun.version_id, TrainingRun.version_dirty,
    TrainingRun.export_id, TrainingRun.name, TrainingRun.trainer, TrainingRun.status,
    TrainingRun.base_model, TrainingRun.base_model_arch, TrainingRun.loss_summary_json,
    TrainingRun.notes, TrainingRun.memorization_checked_at, TrainingRun.memorization_corpus_source,
    TrainingRun.memorization_threshold, TrainingRun.memorization_flagged_count, TrainingRun.created_at,
)
_RUN_DETAIL_COLS = (
    *_RUN_LIST_COLS,
    TrainingRun.parsed_hyperparams_json, TrainingRun.dataset_summary_json,
    TrainingRun.loss_curve_json, TrainingRun.memorization_corpus_count,
    TrainingRun.memorization_corpus_embedded, TrainingRun.last_synced_at,
)
_CKPT_SAFE_COLS = (
    TrainingCheckpoint.id, TrainingCheckpoint.run_id, TrainingCheckpoint.step, TrainingCheckpoint.epoch,
    TrainingCheckpoint.loss_mean, TrainingCheckpoint.lr, TrainingCheckpoint.metrics_json, TrainingCheckpoint.notes,
)
_SAMPLE_SAFE_COLS = (
    TrainingSample.id, TrainingSample.run_id, TrainingSample.step, TrainingSample.prompt_index,
    TrainingSample.prompt_text, TrainingSample.seed, TrainingSample.source_filename,
    TrainingSample.nn_image_id, TrainingSample.nn_cosine, TrainingSample.nn_flagged,
)


class ListTrainingRunsArgs(_Args):
    limit: int = Field(default=20, ge=1, le=TRAINING_RUNS_MAX)
    status: Literal["running", "completed", "stopped", "failed", "notes_only"] | None = None
    trainer: Literal["aitoolkit", "generic"] | None = None


class CompareTrainingRunsArgs(_Args):
    run_id: str = Field(min_length=1, max_length=64)
    other_run_id: str | None = Field(default=None, min_length=1, max_length=64)
    include_checkpoints: bool = True
    include_loss_curve: bool = False

    @model_validator(mode="after")
    def _check_ids(self):
        self.run_id = self.run_id.strip()
        if not self.run_id:
            raise ValueError("run_id must not be blank")
        if self.other_run_id is not None:
            self.other_run_id = self.other_run_id.strip()
            if not self.other_run_id:
                raise ValueError("other_run_id must not be blank")
            if self.other_run_id == self.run_id:
                raise ValueError("run_id and other_run_id must be different runs")
        return self


class ViewTrainingSamplesArgs(_Args):
    run_id: str = Field(min_length=1, max_length=64)
    other_run_id: str | None = Field(default=None, min_length=1, max_length=64)
    steps: list[Annotated[int, Field(ge=0, le=_SQLITE_INT64_MAX)]] | None = Field(
        default=None, min_length=1, max_length=TRAINING_STEPS_MAX,
    )
    prompt_index: int | None = Field(default=None, ge=0, le=1000)
    flagged_only: bool = False
    include_nearest_neighbor: bool = False
    batch_mode: Literal["auto", "1x1", "multi_part", "sheet_2x2"] = "auto"
    limit: int | None = Field(default=None, ge=1, le=TOOL_LOOP_LIMIT_MAX)
    page: int = Field(default=1, ge=1, le=TRAINING_SAMPLE_PAGES_MAX)

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo):
        self.run_id = self.run_id.strip()
        if not self.run_id:
            raise ValueError("run_id must not be blank")
        if self.other_run_id is not None:
            self.other_run_id = self.other_run_id.strip()
            if not self.other_run_id:
                raise ValueError("other_run_id must not be blank")
            if self.other_run_id == self.run_id:
                raise ValueError("run_id and other_run_id must be different runs")
        ctx = info.context or {}
        max_images = int(ctx.get("max_images", VIEW_PER_REPLY))
        rec_mode = str(ctx.get("recommended_batch_mode", "1x1"))
        eff_mode = rec_mode if self.batch_mode == "auto" else self.batch_mode
        use_sheet = eff_mode == "sheet_2x2" and not self.include_nearest_neighbor
        cap = min(TRAINING_SHEET_SAMPLES_MAX, max_images * 4) if use_sheet else max_images
        if self.limit is not None and self.limit > cap:
            raise ValueError(f"limit: input should be less than or equal to {cap}")
        if self.limit is None:
            self.limit = min(VIEW_PER_CALL, cap)
        return self


async def _load_link_names(
    db: AsyncSession, dataset_id: str, runs: list[Any],
) -> tuple[dict[str, str], dict[str, str]]:
    parent_ids = list({r.parent_run_id for r in runs if r.parent_run_id})
    version_ids = list({r.version_id for r in runs if r.version_id})
    parent_names = (
        dict((await db.execute(
            select(TrainingRun.id, TrainingRun.name).where(
                TrainingRun.dataset_id == dataset_id, TrainingRun.id.in_(parent_ids)
            )
        )).all())
        if parent_ids else {}
    )
    version_names = (
        {vid: vname for vid, vname in (await db.execute(
            select(DatasetVersion.id, DatasetVersion.name).where(
                DatasetVersion.dataset_id == dataset_id, DatasetVersion.id.in_(version_ids)
            )
        )).all() if vname}
        if version_ids else {}
    )
    return parent_names, version_names


async def _list_training_runs(
    db: AsyncSession, ds: Dataset, args: ListTrainingRunsArgs, ctx: ToolCtx,
) -> Outcome:
    conds = [TrainingRun.dataset_id == ds.id]
    if args.status is not None:
        conds.append(TrainingRun.status == args.status)
    if args.trainer is not None:
        conds.append(TrainingRun.trainer == args.trainer)

    total = int(await db.scalar(select(func.count(TrainingRun.id)).where(*conds)) or 0)
    if not total:
        msg = "No training runs match those filters." if (args.status or args.trainer) else "No training runs yet."
        return Outcome([ContextItem("numbers", msg, own=True)])

    rows = list((await db.execute(
        select(*_RUN_LIST_COLS).where(*conds)
        .order_by(TrainingRun.created_at.desc(), TrainingRun.id.desc())
        .limit(args.limit)
    )).all())
    run_ids = [r.id for r in rows]

    ckpt_stats = {
        rid: (int(cnt), mn, mx)
        for rid, cnt, mn, mx in (await db.execute(
            select(
                TrainingCheckpoint.run_id, func.count(TrainingCheckpoint.id),
                func.min(TrainingCheckpoint.step), func.max(TrainingCheckpoint.step),
            ).where(TrainingCheckpoint.run_id.in_(run_ids)).group_by(TrainingCheckpoint.run_id)
        )).all()
    }
    sample_counts = {
        rid: int(cnt)
        for rid, cnt in (await db.execute(
            select(TrainingSample.run_id, func.count(TrainingSample.id))
            .where(TrainingSample.run_id.in_(run_ids)).group_by(TrainingSample.run_id)
        )).all()
    }
    parent_names, version_names = await _load_link_names(db, ds.id, rows)

    items: list[ContextItem] = [ContextItem(
        "numbers",
        f"Showing {len(rows)} of {total} training run{'s' if total != 1 else ''}, newest first.",
        own=True,
    )]
    for r in rows:
        ckpt_cnt, min_step, max_step = ckpt_stats.get(r.id, (0, None, None))
        samp_cnt = sample_counts.get(r.id, 0)
        facts: list[str] = [f"id {r.id}", r.trainer, r.status, f"{r.created_at:%Y-%m-%d %H:%M}"]
        step_range = f" (steps {min_step}–{max_step})" if ckpt_cnt and min_step is not None and max_step is not None else ""
        facts.append(f"{ckpt_cnt} ckpts{step_range}")
        facts.append(f"{samp_cnt} samples")
        if r.parent_run_id:
            facts.append(f"parent {r.parent_run_id}")
        if r.version_id:
            facts.append(f"version {r.version_id}" + (" (dirty)" if r.version_dirty else ""))
        if r.export_id:
            facts.append(f"export {r.export_id}")
        if loss_brief := format_loss_summary_brief(r.loss_summary_json):
            facts.append(f"loss {loss_brief}")
        if r.memorization_checked_at is not None:
            thr = f"{r.memorization_threshold:.2f}" if r.memorization_threshold is not None else "0.92"
            facts.append(f"memorization {r.memorization_flagged_count} flagged (thr {thr}, {r.memorization_corpus_source or 'live'})")
        else:
            facts.append("memorization not checked")

        items.append(ContextItem("numbers", " · ".join(facts), own=True, label=r.name, label_category="identity"))
        model_bits = [b for b in (r.base_model, f"({r.base_model_arch})" if r.base_model_arch else None) if b]
        if model_bits:
            items.append(ContextItem("numbers", " ".join(model_bits), prefix=f"Run {r.id} base model: "))
        if r.parent_run_id and r.parent_run_id in parent_names:
            items.append(ContextItem("identity", parent_names[r.parent_run_id], prefix=f"Run {r.id} parent: "))
        if r.version_id and r.version_id in version_names:
            items.append(ContextItem("identity", version_names[r.version_id], prefix=f"Run {r.id} snapshot: "))
        if (r.notes or "").strip():
            items.append(ContextItem("notes", snippet(r.notes, 160), prefix=f"Run {r.id} notes: "))
    return Outcome(items)


def _emit_memorization_summary(
    items: list[ContextItem], run_label: str, run_row: Any, samples: list[Any],
) -> None:
    if run_row.memorization_checked_at is None:
        items.append(ContextItem("numbers", f"Memorization ({run_label}): not checked yet.", own=True))
        return
    scored = [s for s in samples if s.nn_cosine is not None]
    max_cos = max((float(s.nn_cosine) for s in scored), default=None)
    thr = run_row.memorization_threshold if run_row.memorization_threshold is not None else 0.92
    max_str = f", max cos {max_cos:.4f}" if max_cos is not None else ""
    items.append(ContextItem(
        "numbers",
        f"Memorization ({run_label}): {run_row.memorization_flagged_count} flagged "
        f"(threshold {thr:.2f}{max_str}, corpus {run_row.memorization_corpus_source or 'live'}: "
        f"{run_row.memorization_corpus_embedded or 0}/{run_row.memorization_corpus_count or 0} embedded).",
        own=True,
    ))


def _emit_flagged_by_step(
    items: list[ContextItem], run_label: str, run_row: Any, samples: list[Any],
) -> None:
    if run_row.memorization_checked_at is None:
        return
    per_step: dict[int, int] = {}
    for s in samples:
        if s.nn_cosine is not None and s.nn_flagged:
            per_step[s.step] = per_step.get(s.step, 0) + 1
    if per_step:
        items.append(ContextItem(
            "numbers",
            f"Flagged by step ({run_label}): " + ", ".join(f"step {st}: {cnt}" for st, cnt in sorted(per_step.items())) + ".",
            own=True,
        ))


async def _emit_memorization_samples(
    db: AsyncSession,
    ds: Dataset,
    ctx: ToolCtx,
    items: list[ContextItem],
    run_entries: list[tuple[str, Any, list[Any]]],
    *,
    multi_run: bool,
) -> None:
    """Emit interleaved top memorization samples, deduplicated culprit filenames, and
    prompts given once per `prompt_index`."""
    per_run_top: list[tuple[str, list[Any]]] = []
    for run_label, run_row, samples in run_entries:
        if run_row.memorization_checked_at is None:
            per_run_top.append((run_label, []))
            continue
        scored = [s for s in samples if s.nn_cosine is not None]
        flagged = [s for s in scored if s.nn_flagged]
        top_samples = (
            sorted(flagged, key=lambda s: (-float(s.nn_cosine), s.step, s.prompt_index))[:10]
            if flagged else sorted(scored, key=lambda s: (-float(s.nn_cosine), s.step, s.prompt_index))[:3]
        )
        per_run_top.append((run_label, top_samples))

    all_top = [s for _, tops in per_run_top for s in tops]
    if not all_top:
        return

    nn_ids = list(dict.fromkeys(s.nn_image_id for s in all_top if s.nn_image_id))
    live_map = (
        {iid: fname or "" for iid, fname in (await db.execute(
            select(Image.id, Image.filename).where(Image.dataset_id == ds.id, Image.id.in_(nn_ids))
        )).all()}
        if nn_ids else {}
    )
    live_ordered = [iid for iid in nn_ids if iid in live_map]
    nn_nums = await analyst_refs.number_images(db, ctx.chat_id, live_ordered) if live_ordered else {}
    shown_nn_files: set[int] = set()
    prompts_by_idx: dict[int, list[tuple[str, str]]] = {}

    for row_tuple in zip_longest(*(tops for _, tops in per_run_top)):
        for (run_label, _), s in zip(per_run_top, row_tuple):
            if s is None:
                continue
            flag_tag = " [FLAGGED]" if s.nn_flagged else ""
            nn_num = nn_nums.get(s.nn_image_id) if s.nn_image_id else None
            nn_ref = (
                f" -> [[image:{nn_num}]]"
                if nn_num is not None
                else (" -> nearest neighbor deleted from dataset" if s.nn_image_id else "")
            )
            sample_head = f"{run_label} step {s.step} p{s.prompt_index}" if multi_run else f"step {s.step} p{s.prompt_index}"
            items.append(ContextItem(
                "numbers", f"{sample_head}: cos {float(s.nn_cosine):.4f}{flag_tag}{nn_ref}",
                own=True, label=base_name(s.source_filename or ""), label_category="file_names",
            ))
            if nn_num is not None and nn_num not in shown_nn_files and live_map.get(s.nn_image_id or ""):
                shown_nn_files.add(nn_num)
                items.append(ContextItem("file_names", base_name(live_map[s.nn_image_id]), prefix=f"Culprit [[image:{nn_num}]]: "))
            pt = (s.prompt_text or "").strip()
            if pt:
                prompts_by_idx.setdefault(s.prompt_index, []).append((run_label, pt))

    for pidx in sorted(prompts_by_idx):
        unique_texts = list(dict.fromkeys(pt for _, pt in prompts_by_idx[pidx]))
        if len(unique_texts) == 1:
            items.append(ContextItem("prompts", unique_texts[0], prefix=f"Prompt p{pidx}: "))
        else:
            seen_pair: set[tuple[str, str]] = set()
            for run_label, pt in prompts_by_idx[pidx]:
                if (run_label, pt) in seen_pair:
                    continue
                seen_pair.add((run_label, pt))
                prefix = f"{run_label} p{pidx} prompt: " if multi_run else f"Prompt p{pidx}: "
                items.append(ContextItem("prompts", pt, prefix=prefix))


def _model_text(r: Any) -> str:
    bits = [b for b in (r.base_model, f"({r.base_model_arch})" if r.base_model_arch else None) if b]
    return " ".join(bits)


async def _compare_training_runs(
    db: AsyncSession, ds: Dataset, args: CompareTrainingRunsArgs, ctx: ToolCtx,
) -> Outcome:
    run = (await db.execute(
        select(*_RUN_DETAIL_COLS).where(TrainingRun.id == args.run_id, TrainingRun.dataset_id == ds.id)
    )).one_or_none()
    if run is None:
        return _fail(f"No training run with id {args.run_id!r} exists in this dataset.")
    other = None
    if args.other_run_id is not None:
        other = (await db.execute(
            select(*_RUN_DETAIL_COLS).where(TrainingRun.id == args.other_run_id, TrainingRun.dataset_id == ds.id)
        )).one_or_none()
        if other is None:
            return _fail(f"No training run with id {args.other_run_id!r} exists in this dataset.")

    multi_run = other is not None
    labeled_runs: list[tuple[str, Any]] = [("v1", other), ("v2", run)] if multi_run else [(run.id, run)]
    target_runs = [r for _, r in labeled_runs]
    run_ids = [r.id for r in target_runs]
    ckpts_by_run: dict[str, list[Any]] = {rid: [] for rid in run_ids}
    for c in (await db.execute(
        select(*_CKPT_SAFE_COLS).where(TrainingCheckpoint.run_id.in_(run_ids))
        .order_by(TrainingCheckpoint.step.asc(), TrainingCheckpoint.id.asc())
    )).all():
        ckpts_by_run[c.run_id].append(c)

    samples_by_run: dict[str, list[Any]] = {rid: [] for rid in run_ids}
    sample_counts_by_run_step: dict[str, dict[int, int]] = {rid: {} for rid in run_ids}
    for s in (await db.execute(
        select(*_SAMPLE_SAFE_COLS).where(TrainingSample.run_id.in_(run_ids))
        .order_by(TrainingSample.step.asc(), TrainingSample.prompt_index.asc(), TrainingSample.id.asc())
    )).all():
        samples_by_run[s.run_id].append(s)
        sample_counts_by_run_step[s.run_id][s.step] = sample_counts_by_run_step[s.run_id].get(s.step, 0) + 1

    parent_names, version_names = await _load_link_names(db, ds.id, target_runs)
    items: list[ContextItem] = []

    # 1. Header, run overviews, base model, and identity links.
    if multi_run and other is not None:
        items.append(ContextItem("numbers", f"Comparing training runs v1 ({other.id}) -> v2 ({run.id}).", own=True))

    for lbl, r in labeled_runs:
        head = lbl if multi_run else f"Training run {r.id}"
        facts = [
            head, r.trainer, r.status, f"created {r.created_at:%Y-%m-%d %H:%M}",
            f"{len(ckpts_by_run[r.id])} ckpts", f"{len(samples_by_run[r.id])} samples",
        ]
        if r.parent_run_id:
            facts.append(f"parent {r.parent_run_id}")
        if r.version_id:
            facts.append(f"version {r.version_id}" + (" (dirty)" if r.version_dirty else ""))
        if r.export_id:
            facts.append(f"export {r.export_id}")
        if r.last_synced_at is not None:
            facts.append(f"synced {r.last_synced_at:%Y-%m-%d %H:%M}")
        items.append(ContextItem("numbers", " · ".join(facts), own=True))

    model_texts = [(lbl, _model_text(r)) for lbl, r in labeled_runs]
    if multi_run and model_texts[0][1] and model_texts[0][1] == model_texts[1][1]:
        items.append(ContextItem("numbers", model_texts[0][1], prefix="Base model (both): "))
    else:
        for lbl, mtxt in model_texts:
            if mtxt:
                prefix = f"{lbl} base model: " if multi_run else "Base model: "
                items.append(ContextItem("numbers", mtxt, prefix=prefix))

    for lbl, r in labeled_runs:
        name_prefix = f"{lbl} name: " if multi_run else f"Run {r.id} name: "
        items.append(ContextItem("identity", r.name, prefix=name_prefix))
        if r.parent_run_id and r.parent_run_id in parent_names:
            items.append(ContextItem("identity", parent_names[r.parent_run_id], prefix=f"{lbl} parent name: "))
        if r.version_id and r.version_id in version_names:
            items.append(ContextItem("identity", version_names[r.version_id], prefix=f"{lbl} snapshot name: "))

    # 2. Core metrics for both runs up front so both survive even tight caps (1,500 chars).
    for lbl, r in labeled_runs:
        brief = format_loss_summary_brief(r.loss_summary_json)
        items.append(ContextItem("numbers", f"Loss summary ({lbl}): {brief or 'none recorded'}.", own=True))
    for lbl, r in labeled_runs:
        emit_checkpoint_summary(items, lbl, ckpts_by_run[r.id], include_rows=args.include_checkpoints)
    for lbl, r in labeled_runs:
        _emit_memorization_summary(items, lbl, r, samples_by_run[r.id])

    # 3. Snapshot link hint and frozen dataset stats / diff.
    if multi_run and other is not None and other.version_id and run.version_id and other.version_id != run.version_id:
        items.append(ContextItem(
            "numbers",
            f"Snapshots differ: call compare_snapshot(version_id={run.version_id!r}, other_version_id={other.version_id!r}) for image-level changes.",
            own=True,
        ))
    elif not multi_run and run.version_id:
        items.append(ContextItem(
            "numbers",
            f"Linked snapshot: call compare_snapshot(version_id={run.version_id!r}) to diff against the live dataset.",
            own=True,
        ))

    if not multi_run:
        emit_single_dataset_summary(items, run.dataset_summary_json)
        emit_single_hyperparams(items, run.parsed_hyperparams_json)
    else:
        assert other is not None
        emit_diff_dataset_summary(items, other.dataset_summary_json, run.dataset_summary_json)
        emit_diff_hyperparams(items, other.parsed_hyperparams_json, run.parsed_hyperparams_json)

    # 4. Run notes.
    for lbl, r in labeled_runs:
        if (r.notes or "").strip():
            prefix = f"{lbl} notes: " if multi_run else "Run notes: "
            items.append(ContextItem("notes", r.notes.strip(), prefix=prefix))

    # 5. Optional loss curves (both runs).
    if args.include_loss_curve:
        for lbl, r in labeled_runs:
            emit_loss_curve(items, lbl, r.loss_curve_json)

    # 6. Flagged-by-step summaries (both runs).
    for lbl, r in labeled_runs:
        _emit_flagged_by_step(items, lbl, r, samples_by_run[r.id])

    # 7. Interleaved checkpoint rows.
    if args.include_checkpoints:
        emit_checkpoint_rows_interleaved(
            items,
            [(lbl, ckpts_by_run[r.id], sample_counts_by_run_step[r.id]) for lbl, r in labeled_runs],
            multi_run=multi_run,
        )

    # 8. Interleaved top memorization samples, deduplicated culprits, and deduplicated prompts.
    await _emit_memorization_samples(
        db, ds, ctx, items,
        [(lbl, r, samples_by_run[r.id]) for lbl, r in labeled_runs],
        multi_run=multi_run,
    )
    return Outcome(items)


async def _view_training_samples(
    db: AsyncSession, ds: Dataset, args: ViewTrainingSamplesArgs, ctx: ToolCtx,
) -> Outcome:
    if ctx.in_wakeup:
        return _fail("Image viewing is not available during automatic plan wakeups; summarize from the step results.")
    left, max_imgs = ctx.images_left, ctx.max_images_per_reply
    if left <= 0:
        if ctx.images_window_capped:
            return _fail(
                "The model's context window has no room left for more images in this reply. "
                "Answer from what you have; to view more images, raise the model's context "
                "window, lower Max tokens, or start a new chat."
            )
        return _fail(
            f"This reply has already been shown {max_imgs} image{'s' if max_imgs != 1 else ''}, "
            "the most one reply may see. "
            "Answer from what you saw; the user can ask you to look at more in their next message."
        )

    run = (await db.execute(
        select(TrainingRun.id, TrainingRun.name).where(TrainingRun.id == args.run_id, TrainingRun.dataset_id == ds.id)
    )).one_or_none()
    if run is None:
        return _fail(f"No training run with id {args.run_id!r} exists in this dataset.")
    other = None
    if args.other_run_id is not None:
        other = (await db.execute(
            select(TrainingRun.id, TrainingRun.name).where(TrainingRun.id == args.other_run_id, TrainingRun.dataset_id == ds.id)
        )).one_or_none()
        if other is None:
            return _fail(f"No training run with id {args.other_run_id!r} exists in this dataset.")

    run_ids = [other.id, run.id] if other is not None else [run.id]
    conds = [TrainingSample.run_id.in_(run_ids)]
    if args.steps is not None:
        conds.append(TrainingSample.step.in_(list(dict.fromkeys(args.steps))))
    if args.prompt_index is not None:
        conds.append(TrainingSample.prompt_index == args.prompt_index)
    if args.flagged_only:
        conds.append(TrainingSample.nn_flagged.is_(True))

    raw_samples = list((await db.execute(
        select(*_SAMPLE_SAFE_COLS).where(*conds)
        .order_by(TrainingSample.prompt_index.asc(), TrainingSample.step.asc(), TrainingSample.id.asc())
    )).all())
    if not raw_samples:
        return Outcome([ContextItem("numbers", "No training samples match those filters.", own=True)])

    ordered = order_training_samples(
        raw_samples, other_run_id=other.id if other is not None else None, flagged_only=args.flagged_only,
    )
    total = len(ordered)
    assert args.limit is not None
    page_size = min(args.limit, total)
    pages = (total + page_size - 1) // page_size
    if args.page > pages:
        return _fail(
            f"{total} sample{'s' if total != 1 else ''} match, {pages} page{'s' if pages != 1 else ''} of {page_size}; "
            f"page {args.page} is past the end."
        )
    page_samples = ordered[(args.page - 1) * page_size : args.page * page_size]

    effective_mode = ctx.recommended_batch_mode if args.batch_mode == "auto" else args.batch_mode
    use_sheet = effective_mode == "sheet_2x2" and len(page_samples) >= 2 and not args.include_nearest_neighbor
    all_nn_ids = list(dict.fromkeys(s.nn_image_id for s in page_samples if s.nn_image_id))
    live_nn_map = (
        {iid: fname or "" for iid, fname in (await db.execute(
            select(Image.id, Image.filename).where(Image.dataset_id == ds.id, Image.id.in_(all_nn_ids))
        )).all()}
        if all_nn_ids else {}
    )
    shown_samples, emitted_nn_ids, omitted_nn_samples = pack_training_samples(
        page_samples, use_sheet=use_sheet, left=left,
        include_nearest_neighbor=args.include_nearest_neighbor, live_nn_map=live_nn_map,
    )
    held_count = len(page_samples) - len(shown_samples)
    shown_live_nn = list(dict.fromkeys(s.nn_image_id for s in shown_samples if s.nn_image_id and s.nn_image_id in live_nn_map))
    nn_nums = await analyst_refs.number_images(db, ctx.chat_id, shown_live_nn) if shown_live_nn else {}
    return Outcome(build_sample_view_items(
        run=run, other=other, shown_samples=shown_samples, emitted_nn_ids=emitted_nn_ids,
        omitted_nn_samples=omitted_nn_samples, nn_nums=nn_nums, live_nn_map=live_nn_map,
        use_sheet=use_sheet, effective_mode=effective_mode, total=total, page=args.page,
        pages=pages, held_count=held_count, left=left, max_imgs=max_imgs,
        window_capped=ctx.images_window_capped,
    ))


def _view_training_samples_description(max_images: int) -> str:
    sheet_max = min(TRAINING_SHEET_SAMPLES_MAX, max_images * 4)
    return (
        f"Show training run sample images (up to {max_images} image slots; up to {sheet_max} samples in sheet_2x2 mode; "
        "pixels follow in the next message). Supports step progression, cross-run comparison (other_run_id), "
        "flagged_only memorization review, and include_nearest_neighbor."
    )


def _view_training_samples_parameters(max_images: int) -> dict:
    sheet_max = min(TRAINING_SHEET_SAMPLES_MAX, max_images * 4)
    limit_max = max(max_images, sheet_max)
    default_limit = min(VIEW_PER_CALL, limit_max)
    return _object({
        "run_id": {"type": "string", "minLength": 1, "maxLength": 64, "description": "Training run id from list_training_runs."},
        "other_run_id": {"type": "string", "minLength": 1, "maxLength": 64, "description": "Optional baseline run id for side-by-side comparison."},
        "steps": {
            "type": "array", "items": {"type": "integer", "minimum": 0},
            "minItems": 1, "maxItems": TRAINING_STEPS_MAX, "description": "Optional step numbers to filter (max 12).",
        },
        "prompt_index": {"type": "integer", "minimum": 0, "maximum": 1000, "description": "Optional prompt index (0-based)."},
        "flagged_only": {"type": "boolean", "description": "Only show memorization-flagged samples (default false)."},
        "include_nearest_neighbor": {
            "type": "boolean", "description": "Also send nearest-neighbor dataset [[image:N]] pixels (uses standalone slots; default false).",
        },
        "batch_mode": {
            "type": "string", "enum": ["auto", "1x1", "multi_part", "sheet_2x2"],
            "description": "Image batching mode (default auto; sheet_2x2 packs up to 4 samples per image slot).",
        },
        "limit": {
            "type": "integer", "minimum": 1, "maximum": limit_max,
            "description": f"Samples per page (default {default_limit}; max {max_images} standalone, up to {sheet_max} in sheet_2x2).",
        },
        "page": {"type": "integer", "minimum": 1, "maximum": TRAINING_SAMPLE_PAGES_MAX, "description": "Page (default 1)."},
    }, ("run_id",))


TRAINING_TOOLS: tuple[Tool, ...] = (
    Tool(
        name="list_training_runs",
        description="List imported and notes-only LoRA training runs (newest first) with status, trainer, base model, "
                    "lineage/snapshot/export links, checkpoint/sample counts, loss summary, and memorization status.",
        parameters=_object({
            "limit": {"type": "integer", "minimum": 1, "maximum": TRAINING_RUNS_MAX, "description": "Max runs (default 20, max 50)."},
            "status": {"type": "string", "enum": ["running", "completed", "stopped", "failed", "notes_only"], "description": "Optional status filter."},
            "trainer": {"type": "string", "enum": ["aitoolkit", "generic"], "description": "Optional trainer filter."},
        }),
        args=ListTrainingRunsArgs, needs=frozenset({"numbers"}), handler=_list_training_runs, requires_training_runs=True,
    ),
    Tool(
        name="compare_training_runs",
        description="Inspect one training run (run_id) or diff two runs (other_run_id -> run_id): frozen dataset stats, "
                    "scrubbed hyperparams, loss summary/curve, checkpoints, notes, and CLIP memorization with [[image:N]] culprits.",
        parameters=_object({
            "run_id": {"type": "string", "minLength": 1, "maxLength": 64, "description": "Primary/newer training run id."},
            "other_run_id": {"type": "string", "minLength": 1, "maxLength": 64, "description": "Optional baseline/older run id to diff against."},
            "include_checkpoints": {"type": "boolean", "description": "Include checkpoint table (default true)."},
            "include_loss_curve": {"type": "boolean", "description": "Include ~12-point sampled loss curve (default false)."},
        }, ("run_id",)),
        args=CompareTrainingRunsArgs, needs=frozenset({"numbers"}), handler=_compare_training_runs, requires_training_runs=True,
    ),
    Tool(
        name="view_training_samples",
        description=_view_training_samples_description(VIEW_PER_REPLY),
        parameters=_view_training_samples_parameters(VIEW_PER_REPLY),
        args=ViewTrainingSamplesArgs, needs=frozenset({"numbers", "images"}), handler=_view_training_samples,
        vision=True, requires_training_runs=True,
    ),
)
