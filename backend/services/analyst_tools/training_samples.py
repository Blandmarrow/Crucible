"""Sample ordering/packing, sample view item builders, and memorization emitters
for Analyst training tools (`backend/services/analyst_tools/training.py`).

Every untrusted string is emitted as a non-`own` `ContextItem` under its exact
privacy category (Analyst Invariant #1).
"""
from __future__ import annotations

from itertools import zip_longest
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, Image
from backend.services import analyst_refs
from backend.services.analyst_context import (
    ContextItem,
    ImageItem,
    SampleImageItem,
    base_name,
)
from backend.services.analyst_tools.contracts import ToolCtx
from backend.services.analyst_tools.training_hyperparams import fmt_num

TRAINING_SHEET_SAMPLES_MAX = 16
_GRID_2X2_LABELS = ("A1", "B1", "A2", "B2")
_HOT_CULPRIT_MIN_COS = 0.85
_HOT_CULPRITS_MAX = 5

__all__ = [
    "TRAINING_SHEET_SAMPLES_MAX",
    "_GRID_2X2_LABELS",
    "_emit_flagged_by_step",
    "_emit_memorization_samples",
    "_emit_memorization_summary",
    "build_sample_view_items",
    "order_training_samples",
    "pack_training_samples",
]


def _emit_memorization_summary(
    items: list[ContextItem], run_label: str, run_row: Any, samples: list[Any],
) -> None:
    if run_row.memorization_checked_at is None:
        items.append(ContextItem("numbers", f"Memorization ({run_label}): not checked yet.", own=True))
        return
    scored = [s for s in samples if s.nn_cosine is not None]
    unchecked = len(samples) - len(scored)
    max_cos = max((float(s.nn_cosine) for s in scored), default=None)
    thr = run_row.memorization_threshold if run_row.memorization_threshold is not None else 0.92
    max_str = f", max cos {max_cos:.4f}" if max_cos is not None else ""
    unchk_str = (
        f"; {unchecked} sample{'s' if unchecked != 1 else ''} not checked since the last Sync"
        if unchecked > 0 else ""
    )
    items.append(ContextItem(
        "numbers",
        f"Memorization ({run_label}): {run_row.memorization_flagged_count} flagged "
        f"(threshold {thr:.2f}{max_str}, corpus {run_row.memorization_corpus_source or 'live'}: "
        f"{run_row.memorization_corpus_embedded or 0}/{run_row.memorization_corpus_count or 0} embedded"
        f"{unchk_str}).",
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
    """Emit Top-5 Hot Culprits rollup, interleaved top memorization samples, deduplicated
    culprit filenames, and prompts given once per `prompt_index`."""
    per_run_top: list[tuple[str, list[Any]]] = []
    culprit_acc: dict[str, list[Any]] = {}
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
        for s in samples:
            cid = s.nn_image_id
            if not cid:
                continue
            cos = float(s.nn_cosine) if (s.nn_cosine is not None and math.isfinite(float(s.nn_cosine))) else None
            if not s.nn_flagged and (cos is None or cos < _HOT_CULPRIT_MIN_COS):
                continue
            rec = culprit_acc.get(cid)
            if rec is None:
                rec = [0, -1.0, 0, []]  # [hit_count, peak_cos, flag_count, run_labels]
                culprit_acc[cid] = rec
            rec[0] += 1
            if cos is not None and cos > rec[1]:
                rec[1] = cos
            if s.nn_flagged:
                rec[2] += 1
            if run_label not in rec[3]:
                rec[3].append(run_label)

    hot_culprits = sorted(
        culprit_acc.items(),
        key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]),
    )[:_HOT_CULPRITS_MAX]
    all_top = [s for _, tops in per_run_top for s in tops]
    if not all_top and not hot_culprits:
        return

    nn_ids = list(dict.fromkeys([
        *(s.nn_image_id for s in all_top if s.nn_image_id),
        *(cid for cid, _ in hot_culprits),
    ]))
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

    checked_run_count = sum(1 for _, run_row, _ in run_entries if run_row.memorization_checked_at is not None)
    culprit_file_pairs: list[str] = []
    for rank, (cid, (hits, peak_cos, flag_cnt, run_lbls)) in enumerate(hot_culprits, 1):
        cos_part = f" max {peak_cos:.3f}" if peak_cos >= 0 else ""
        flag_part = f" ({flag_cnt} flagged)" if flag_cnt > 0 else ""
        runs_part = (
            f" [{','.join(run_lbls)}]"
            if checked_run_count > 1 and len(run_lbls) < checked_run_count
            else ""
        )
        nn_num = nn_nums.get(cid)
        if nn_num is not None:
            items.append(ContextItem(
                "numbers",
                f"[[image:{nn_num}]] {hits}×{cos_part}{flag_part}{runs_part}",
                own=True,
                prefix=f"Hot culprit #{rank}: ",
            ))
            fname = live_map.get(cid, "")
            if fname and nn_num not in shown_nn_files:
                shown_nn_files.add(nn_num)
                culprit_file_pairs.append(f"[[image:{nn_num}]]={base_name(fname)}")
        else:
            items.append(ContextItem(
                "numbers",
                f"deleted image {hits}×{cos_part}{flag_part}{runs_part}",
                own=True,
                prefix=f"Hot culprit #{rank}: ",
            ))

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
                culprit_file_pairs.append(f"[[image:{nn_num}]]={base_name(live_map[s.nn_image_id])}")
            pt = (s.prompt_text or "").strip()
            if pt:
                prompts_by_idx.setdefault(s.prompt_index, []).append((run_label, pt))

    if culprit_file_pairs:
        items.append(ContextItem("file_names", ", ".join(culprit_file_pairs), prefix="Culprit files: "))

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


def order_training_samples(
    raw_samples: list[Any], *, other_run_id: str | None, flagged_only: bool,
) -> list[Any]:
    """Order samples for single-run progression or cross-run `(prompt_index, step)` interleaving."""
    if other_run_id is not None:
        grouped: dict[tuple[int, int], tuple[list[Any], list[Any]]] = {}
        for s in raw_samples:
            pair = grouped.setdefault((s.prompt_index, s.step), ([], []))
            (pair[0] if s.run_id == other_run_id else pair[1]).append(s)
        keys = (
            sorted(
                grouped,
                key=lambda k: (
                    -max((float(x.nn_cosine) for x in (*grouped[k][0], *grouped[k][1]) if x.nn_cosine is not None), default=-1.0),
                    k[0], k[1],
                ),
            )
            if flagged_only
            else sorted(grouped)
        )
        ordered: list[Any] = []
        for k in keys:
            o_list, p_list = grouped[k]
            for idx in range(max(len(o_list), len(p_list))):
                if idx < len(o_list):
                    ordered.append(o_list[idx])
                if idx < len(p_list):
                    ordered.append(p_list[idx])
        return ordered
    if flagged_only:
        return sorted(
            raw_samples,
            key=lambda s: (-(float(s.nn_cosine) if s.nn_cosine is not None else -1.0), s.step, s.prompt_index, s.id),
        )
    return raw_samples


def pack_training_samples(
    page_samples: list[Any],
    *,
    use_sheet: bool,
    left: int,
    include_nearest_neighbor: bool,
    live_nn_map: dict[str, str],
) -> tuple[list[Any], list[str], set[str]]:
    """Select the prefix of `page_samples` that fits inside `left` image slots."""
    if use_sheet:
        return page_samples[: min(len(page_samples), left * 4, TRAINING_SHEET_SAMPLES_MAX)], [], set()
    shown: list[Any] = []
    emitted_nn_ids: list[str] = []
    emitted_nn_set: set[str] = set()
    omitted_nn_samples: set[str] = set()
    slots_used = 0
    for s in page_samples:
        has_new_nn = (
            include_nearest_neighbor
            and s.nn_image_id is not None
            and s.nn_image_id in live_nn_map
            and s.nn_image_id not in emitted_nn_set
        )
        needed = 2 if has_new_nn else 1
        if slots_used + needed <= left:
            shown.append(s)
            slots_used += needed
            if has_new_nn and s.nn_image_id is not None:
                emitted_nn_ids.append(s.nn_image_id)
                emitted_nn_set.add(s.nn_image_id)
        elif slots_used == 0 and left >= 1:
            shown.append(s)
            slots_used += 1
            if has_new_nn:
                omitted_nn_samples.add(s.id)
        else:
            break
    return shown, emitted_nn_ids, omitted_nn_samples


def build_sample_view_items(
    *,
    run: Any,
    other: Any | None,
    shown_samples: list[Any],
    emitted_nn_ids: list[str],
    omitted_nn_samples: set[str],
    nn_nums: dict[str, int],
    live_nn_map: dict[str, str],
    use_sheet: bool,
    effective_mode: str,
    total: int,
    page: int,
    pages: int,
    held_count: int,
    left: int,
    max_imgs: int,
    window_capped: bool,
) -> list[Any]:
    """Build privacy-partitioned `ContextItem`, `SampleImageItem`, and `ImageItem` list."""
    label_counts: dict[str, int] = {}
    sample_labels: list[str] = []
    for s in shown_samples:
        # Strictly `numbers`-only Crucible label (never `run.name`, `source_filename`, or `prompt_text`).
        base_lbl = (
            f"{'v1' if s.run_id == other.id else 'v2'} ({s.run_id[:8]}) step {s.step} p{s.prompt_index}"
            if other is not None else f"step {s.step} p{s.prompt_index}"
        )
        cnt = label_counts.get(base_lbl, 0) + 1
        label_counts[base_lbl] = cnt
        sample_labels.append(f"{base_lbl} #{cnt}" if cnt > 1 else base_lbl)

    sheet_count = math.ceil(len(shown_samples) / 4) if use_sheet else 0
    total_slots = len(shown_samples) + len(emitted_nn_ids)
    mode_note = (
        f"{sheet_count} contact sheet{'s' if sheet_count != 1 else ''} (2×2)"
        if use_sheet else f"{effective_mode}, {total_slots} image slot{'s' if total_slots != 1 else ''}"
    )
    page_note = f" Page {page} of {pages}." if pages > 1 else ""
    held_note = ""
    if held_count > 0:
        why_cap = (
            f"only {left} image slot{'s' if left != 1 else ''} fit in the model's context window"
            if window_capped
            else f"this reply may be shown only {left} more image{'s' if left != 1 else ''} (at most {max_imgs} per reply)"
        )
        held_note = f" {held_count} more on this page omitted because {why_cap}."

    items: list[Any] = [ContextItem(
        "numbers",
        f"Showing {len(shown_samples)} of {total} training sample{'s' if total != 1 else ''} ({mode_note})."
        f"{page_note}{held_note} They follow in the next message.",
        own=True,
    )]
    if other is not None:
        items.append(ContextItem("identity", other.name, prefix=f"v1 ({other.id}): "))
        items.append(ContextItem("identity", run.name, prefix=f"v2 ({run.id}): "))
    else:
        items.append(ContextItem("identity", run.name, prefix=f"Run {run.id}: "))

    sample_image_items: list[SampleImageItem] = []
    if use_sheet:
        for idx_start in range(0, len(shown_samples), 4):
            chunk_s = shown_samples[idx_start : idx_start + 4]
            chunk_lbls = sample_labels[idx_start : idx_start + 4]
            if len(chunk_s) >= 2:
                sheet_idx = idx_start // 4 + 1
                legend = ", ".join(f"{cell} = {lbl}" for cell, lbl in zip(_GRID_2X2_LABELS, chunk_lbls))
                items.append(ContextItem("numbers", f"Sheet {sheet_idx} (2×2): {legend}.", own=True))
                for s, lbl in zip(chunk_s, chunk_lbls):
                    sample_image_items.append(SampleImageItem(label=lbl, sample_id=s.id, sheet_group=f"sheet_{sheet_idx}"))
            else:
                sample_image_items.append(SampleImageItem(label=chunk_lbls[0], sample_id=chunk_s[0].id, sheet_group=None))
    else:
        for s, lbl in zip(shown_samples, sample_labels):
            sample_image_items.append(SampleImageItem(label=lbl, sample_id=s.id, sheet_group=None))

    for s, lbl in zip(shown_samples, sample_labels):
        meta_bits = [lbl]
        if s.seed is not None:
            meta_bits.append(f"seed {s.seed}")
        if s.nn_cosine is not None:
            meta_bits.append(f"cos {fmt_num(float(s.nn_cosine))}" + (" [FLAGGED]" if s.nn_flagged else ""))
        if s.nn_image_id and s.nn_image_id in nn_nums:
            nn_note = f"nn [[image:{nn_nums[s.nn_image_id]}]]"
            if s.id in omitted_nn_samples:
                nn_note += " (pixels omitted: image budget full)"
            meta_bits.append(nn_note)
        elif s.nn_image_id:
            meta_bits.append("nn deleted")
        items.append(ContextItem(
            "numbers", " · ".join(meta_bits), own=True,
            label=base_name(s.source_filename or ""), label_category="file_names",
        ))
        if (s.prompt_text or "").strip():
            items.append(ContextItem("prompts", s.prompt_text.strip(), prefix=f"{lbl} prompt: "))

    for nn_id in emitted_nn_ids:
        nn_num = nn_nums[nn_id]
        if live_nn_map.get(nn_id):
            items.append(ContextItem("file_names", base_name(live_nn_map[nn_id]), prefix=f"Nearest neighbor [[image:{nn_num}]]: "))
    items.extend(sample_image_items)
    items.extend(ImageItem(number=nn_nums[nn_id], image_id=nn_id) for nn_id in emitted_nn_ids)
    return items
