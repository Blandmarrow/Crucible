"""Pure formatting, sample ordering/packing, and privacy-partitioning helpers for
Analyst training tools (`backend/services/analyst_tools/training.py`).

Every untrusted string is emitted as a non-`own` `ContextItem` under its exact
privacy category (Analyst Invariant #1). Host paths, secrets, `raw_config_text`,
`source_dir`, `import_config_json`, `rel_path`, and `checkpoint.filename` are
never emitted.
"""
from __future__ import annotations

from itertools import zip_longest
import math
from collections.abc import Sequence
from typing import Any

from backend.services.analyst_context import (
    TOOL_RESULT_MAX_CHARS,
    ContextItem,
    ImageItem,
    SampleImageItem,
    base_name,
    format_tool_item,
    tool_result_budget,
)
from backend.services.analyst_tools.training_hyperparams import (
    _SAFE_KEY_RE,
    emit_diff_hyperparams,
    emit_single_hyperparams,
    fmt_num,
    format_hp_value,
    is_safe_scalar,
    partition_hyperparams,
)

_VALID_CORPUS_SOURCES = frozenset({"export", "version", "live"})
_STANDARD_METRIC_PREFIXES = ("loss", "val_loss", "lr", "epoch")

CHECKPOINTS_SHOWN_MAX = 20
LOSS_CURVE_POINTS_MAX = 12
TRAINING_SHEET_SAMPLES_MAX = 16
_GRID_2X2_LABELS = ("A1", "B1", "A2", "B2")

__all__ = [
    "CHECKPOINTS_SHOWN_MAX",
    "LOSS_CURVE_POINTS_MAX",
    "TRAINING_SHEET_SAMPLES_MAX",
    "build_sample_view_items",
    "emit_checkpoint_rows_interleaved",
    "emit_checkpoint_summary",
    "emit_checkpoints",
    "emit_diff_dataset_summary",
    "emit_diff_hyperparams",
    "emit_loss_curve",
    "emit_single_dataset_summary",
    "emit_single_hyperparams",
    "fmt_lr",
    "fmt_num",
    "format_hp_value",
    "format_loss_summary_brief",
    "is_safe_scalar",
    "order_training_samples",
    "pack_training_run_list",
    "pack_training_samples",
    "partition_hyperparams",
    "snippet",
]


def fmt_lr(val: float) -> str:
    return f"{val:.3g}" if math.isfinite(val) else "n/a"


def snippet(text: str, limit: int = 160) -> str:
    cleaned = " ".join((text or "").split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


def _build_training_run_items(
    r: Any,
    *,
    ckpt_stats: dict[str, tuple[int, int | None, int | None]],
    sample_stats: dict[str, tuple[int, int]],
    parent_names: dict[str, str],
    version_names: dict[str, str],
) -> list[ContextItem]:
    ckpt_cnt, min_step, max_step = ckpt_stats.get(r.id, (0, None, None))
    samp_cnt, unchecked_cnt = sample_stats.get(r.id, (0, 0))
    facts: list[str] = [f"id {r.id}", r.trainer, r.status, f"{r.created_at:%Y-%m-%d %H:%M}"]
    step_range = (
        f" (steps {min_step}–{max_step})"
        if ckpt_cnt and min_step is not None and max_step is not None else ""
    )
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
        unchk = (
            f"; {unchecked_cnt} sample{'s' if unchecked_cnt != 1 else ''} not checked since the last Sync"
            if unchecked_cnt > 0 else ""
        )
        facts.append(
            f"memorization {r.memorization_flagged_count} flagged "
            f"(thr {thr}, {r.memorization_corpus_source or 'live'}{unchk})"
        )
    else:
        facts.append("memorization not checked")

    block: list[ContextItem] = [
        ContextItem("numbers", " · ".join(facts), own=True, label=r.name, label_category="identity"),
    ]
    model_bits = [b for b in (r.base_model, f"({r.base_model_arch})" if r.base_model_arch else None) if b]
    if model_bits:
        block.append(ContextItem("numbers", " ".join(model_bits), prefix=f"Run {r.id} base model: "))
    if r.parent_run_id and r.parent_run_id in parent_names:
        block.append(ContextItem("identity", parent_names[r.parent_run_id], prefix=f"Run {r.id} parent: "))
    if r.version_id and r.version_id in version_names:
        block.append(ContextItem("identity", version_names[r.version_id], prefix=f"Run {r.id} snapshot: "))
    if (r.notes or "").strip():
        block.append(ContextItem("notes", snippet(r.notes, 160), prefix=f"Run {r.id} notes: "))
    return block


def _training_run_list_header(
    *, offset: int, count: int, total: int, cap: int, capped: bool,
) -> ContextItem:
    start = offset + 1
    end = offset + count
    noun = "run" if total == 1 else "runs"
    cap_note = f" (capped to fit the {cap:,}-char tool result limit)" if capped else ""
    tail = f" Next: offset={offset + count}." if offset + count < total else " End of list."
    return ContextItem(
        "numbers",
        f"Showing {start}–{end} of {total} training {noun}, newest first{cap_note}.{tail}",
        own=True,
    )


def pack_training_run_list(
    rows: Sequence[Any],
    *,
    total: int,
    offset: int,
    privacy: dict[str, bool],
    max_chars: int | None,
    ckpt_stats: dict[str, tuple[int, int | None, int | None]],
    sample_stats: dict[str, tuple[int, int]],
    parent_names: dict[str, str],
    version_names: dict[str, str],
) -> tuple[list[ContextItem], str | None]:
    """Pack whole training-run item blocks to `tool_result_budget` so `render_tool_result`
    never cuts a run mid-entry, returning `(items, error)`."""
    cap = max_chars or TOOL_RESULT_MAX_CHARS
    total_budget = tool_result_budget("Result of list_training_runs", max_chars)

    candidates: list[tuple[list[ContextItem], int]] = []
    for r in rows:
        block = _build_training_run_items(
            r,
            ckpt_stats=ckpt_stats,
            sample_stats=sample_stats,
            parent_names=parent_names,
            version_names=version_names,
        )
        block_chars = 0
        for item in block:
            rendered, _, _ = format_tool_item(item, privacy)
            if rendered is not None:
                block_chars += len(rendered) + 1
        candidates.append((block, block_chars))

    kept_blocks: list[list[ContextItem]] = []
    used_chars = 0
    total_candidates = len(candidates)
    for idx, (block, block_chars) in enumerate(candidates, 1):
        hdr = _training_run_list_header(
            offset=offset, count=idx, total=total, cap=cap, capped=(idx < total_candidates),
        )
        hdr_line, _, _ = format_tool_item(hdr, privacy)
        assert hdr_line is not None
        if len(hdr_line) + 1 + used_chars + block_chars > total_budget:
            break
        kept_blocks.append(block)
        used_chars += block_chars

    if not kept_blocks:
        return [], (
            f"The remaining tool-result budget ({cap:,} chars) is too small to list a training run; "
            "retry with fewer parallel tool calls."
        )

    header_item = _training_run_list_header(
        offset=offset,
        count=len(kept_blocks),
        total=total,
        cap=cap,
        capped=len(kept_blocks) < total_candidates,
    )
    packed: list[ContextItem] = [header_item]
    for block in kept_blocks:
        packed.extend(block)
    return packed, None


def _safe_summary_parts(
    summary: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, dict[str, int]], int, dict[str, Any]]:
    if not isinstance(summary, dict):
        return {}, {}, 0, {}
    nums = summary.get("numbers") if isinstance(summary.get("numbers"), dict) else {}
    tags = summary.get("tags") if isinstance(summary.get("tags"), dict) else {}
    ident = summary.get("identity") if isinstance(summary.get("identity"), dict) else {}
    raw_attrs = tags.get("attributes")
    attrs: dict[str, dict[str, int]] = {}
    if isinstance(raw_attrs, dict):
        for ax, vals in sorted(raw_attrs.items()):
            if isinstance(vals, dict):
                attrs[str(ax)] = {str(vk): int(cnt) for vk, cnt in sorted(vals.items()) if isinstance(cnt, int)}
    return nums, attrs, int(tags.get("axis_count") or len(attrs)), ident


def emit_single_dataset_summary(items: list[ContextItem], summary: dict[str, Any] | None) -> None:
    nums, attrs, axis_cnt, ident = _safe_summary_parts(summary)
    if not nums and not attrs and not ident:
        items.append(ContextItem("numbers", "Frozen dataset summary: none recorded.", own=True))
        return
    src = nums.get("source")
    bits: list[str] = [f"source {src if src in _VALID_CORPUS_SOURCES else 'unknown'}"]
    if isinstance(nums.get("image_count"), int):
        bits.append(f"{nums['image_count']} images")
    if isinstance(nums.get("captioned_count"), int):
        ratio = nums.get("captioned_ratio")
        pct = f" ({round(float(ratio) * 100)}%)" if isinstance(ratio, (int, float)) else ""
        bits.append(f"{nums['captioned_count']} captioned{pct}")
    if isinstance(nums.get("export_image_count"), int):
        bits.append(f"export {nums['export_image_count']}")
    if isinstance(nums.get("missing_live_count"), int) and nums["missing_live_count"] > 0:
        bits.append(f"{nums['missing_live_count']} deleted since export")
    if isinstance(nums.get("target_resolution"), int):
        bits.append(f"target {nums['target_resolution']}px")
    if isinstance(nums.get("caption_token_limit"), int):
        bits.append(f"token limit {nums['caption_token_limit']}")
    if nums.get("version_dirty") is True:
        bits.append("snapshot dirty")
    if axis_cnt > 0:
        bits.append(f"{axis_cnt} attribute axes")
    items.append(ContextItem("numbers", "Frozen dataset stats: " + ", ".join(bits) + ".", own=True))

    if isinstance(nums.get("export_kind"), str) and nums["export_kind"].strip():
        items.append(ContextItem("numbers", nums["export_kind"].strip(), prefix="Frozen export kind: "))

    res = nums.get("resolution") if isinstance(nums.get("resolution"), dict) else {}
    res_bits: list[str] = []
    if res.get("min_short_side") is not None and res.get("max_short_side") is not None:
        res_bits.append(
            f"short side {res['min_short_side']}–{res['max_short_side']}px (median {res.get('median_short_side')}px)"
        )
    buckets = res.get("aspect_buckets") if isinstance(res.get("aspect_buckets"), dict) else {}
    ab = ", ".join(f"{k} {int(buckets[k])}" for k in ("portrait", "square", "landscape") if isinstance(buckets.get(k), int))
    if ab:
        res_bits.append(f"aspects: {ab}")
    if res_bits:
        items.append(ContextItem("numbers", "Frozen resolution: " + "; ".join(res_bits) + ".", own=True))

    score_means = nums.get("score_means") if isinstance(nums.get("score_means"), dict) else {}
    s_bits = [f"{k} {fmt_num(v)}" for k, v in sorted(score_means.items()) if _SAFE_KEY_RE.match(str(k)) and isinstance(v, (int, float))]
    if s_bits:
        items.append(ContextItem("numbers", "Frozen score means: " + ", ".join(s_bits) + ".", own=True))

    for field, label in (("dataset_name", "Frozen dataset name: "), ("goal", "Frozen dataset goal: "), ("version_name", "Frozen snapshot name: ")):
        val = ident.get(field)
        if isinstance(val, str) and val.strip():
            items.append(ContextItem("identity", val.strip(), prefix=label))
    for ax_key, vals in attrs.items():
        if vals:
            items.append(ContextItem(
                "identity", f"{ax_key}: " + ", ".join(f"{vk}={cnt}" for vk, cnt in vals.items()),
                prefix="Frozen attribute mix: ",
            ))


def emit_diff_dataset_summary(
    items: list[ContextItem], other_summary: dict[str, Any] | None, primary_summary: dict[str, Any] | None,
) -> None:
    n1, a1, ax1, id1 = _safe_summary_parts(other_summary)
    n2, a2, ax2, id2 = _safe_summary_parts(primary_summary)
    diffs: list[str] = []
    for key, label in (
        ("source", "source"), ("image_count", "images"), ("captioned_count", "captioned"),
        ("captioned_ratio", "captioned_ratio"), ("target_resolution", "target_px"),
        ("caption_token_limit", "token_limit"), ("version_dirty", "version_dirty"),
    ):
        v1, v2 = n1.get(key), n2.get(key)
        if v1 == v2:
            continue
        if key == "source":
            s1 = v1 if v1 in _VALID_CORPUS_SOURCES else "none"
            s2 = v2 if v2 in _VALID_CORPUS_SOURCES else "none"
            diffs.append(f"{label} {s1} -> {s2}")
        elif isinstance(v1, int) and isinstance(v2, int) and not isinstance(v1, bool) and not isinstance(v2, bool):
            d = v2 - v1
            diffs.append(f"{label} {v1} -> {v2} ({'+' if d > 0 else ''}{d})")
        else:
            diffs.append(f"{label} {fmt_num(v1) if v1 is not None else 'none'} -> {fmt_num(v2) if v2 is not None else 'none'}")
    if ax1 != ax2:
        diffs.append(f"attribute_axes {ax1} -> {ax2}")
    r1 = n1.get("resolution") if isinstance(n1.get("resolution"), dict) else {}
    r2 = n2.get("resolution") if isinstance(n2.get("resolution"), dict) else {}
    if r1.get("median_short_side") != r2.get("median_short_side"):
        diffs.append(f"median_short_side {r1.get('median_short_side')} -> {r2.get('median_short_side')}")
    b1 = r1.get("aspect_buckets") if isinstance(r1.get("aspect_buckets"), dict) else {}
    b2 = r2.get("aspect_buckets") if isinstance(r2.get("aspect_buckets"), dict) else {}
    for bucket in ("portrait", "square", "landscape"):
        if b1.get(bucket) != b2.get(bucket):
            diffs.append(f"{bucket} {b1.get(bucket, 0)} -> {b2.get(bucket, 0)}")
    sm1 = n1.get("score_means") if isinstance(n1.get("score_means"), dict) else {}
    sm2 = n2.get("score_means") if isinstance(n2.get("score_means"), dict) else {}
    for sk in sorted(set(sm1) | set(sm2)):
        if _SAFE_KEY_RE.match(str(sk)) and sm1.get(sk) != sm2.get(sk):
            v1 = fmt_num(sm1[sk]) if isinstance(sm1.get(sk), (int, float)) else "none"
            v2 = fmt_num(sm2[sk]) if isinstance(sm2.get(sk), (int, float)) else "none"
            diffs.append(f"{sk}_mean {v1} -> {v2}")

    if diffs:
        items.append(ContextItem("numbers", "Frozen dataset diff (v1 -> v2): " + "; ".join(diffs) + ".", own=True))
    else:
        items.append(ContextItem("numbers", f"Frozen dataset numeric stats identical ({n2.get('image_count', 0)} images).", own=True))

    for field, label in (("goal", "Frozen goal diff: "), ("version_name", "Frozen snapshot diff: ")):
        v1 = (id1.get(field) or "").strip() if isinstance(id1.get(field), str) else ""
        v2 = (id2.get(field) or "").strip() if isinstance(id2.get(field), str) else ""
        if v1 != v2:
            items.append(ContextItem("identity", f"{v1 or '(none)'} -> {v2 or '(none)'}", prefix=label))
    for ax in sorted(set(a1) | set(a2)):
        m1, m2 = a1.get(ax, {}), a2.get(ax, {})
        if m1 == m2:
            continue
        changes = [f"{vk}: {m1.get(vk, 0)}->{m2.get(vk, 0)}" for vk in sorted(set(m1) | set(m2)) if m1.get(vk, 0) != m2.get(vk, 0)]
        if changes:
            items.append(ContextItem("identity", f"{ax} ({', '.join(changes)})", prefix="Frozen attribute diff: "))


def format_loss_summary_brief(summary: dict[str, Any] | None) -> str | None:
    if not isinstance(summary, dict):
        return None
    parts: list[str] = []
    if isinstance(summary.get("min_loss"), (int, float)):
        at = f" @ step {summary['min_loss_step']}" if isinstance(summary.get("min_loss_step"), int) else ""
        parts.append(f"min {fmt_num(summary['min_loss'])}{at}")
    if isinstance(summary.get("final_loss"), (int, float)):
        parts.append(f"final {fmt_num(summary['final_loss'])}")
    if isinstance(summary.get("total_steps"), int) and summary["total_steps"] > 0:
        parts.append(f"{summary['total_steps']} pts")
    return ", ".join(parts) if parts else None


def emit_loss_curve(items: list[ContextItem], run_label: str, curve: list[dict[str, Any]] | None) -> None:
    valid = (
        [pt for pt in curve if isinstance(pt, dict) and isinstance(pt.get("step"), int) and isinstance(pt.get("loss"), (int, float))]
        if isinstance(curve, list) else []
    )
    if not valid:
        items.append(ContextItem("numbers", f"Loss curve ({run_label}): none recorded.", own=True))
        return
    n = len(valid)
    if n <= LOSS_CURVE_POINTS_MAX:
        picked = valid
    else:
        must = {0, n - 1, min(range(n), key=lambda i: float(valid[i]["loss"]))}
        chosen = set(must) | {round(i * (n - 1) / (LOSS_CURVE_POINTS_MAX - 1)) for i in range(LOSS_CURVE_POINTS_MAX)}
        while len(chosen) > LOSS_CURVE_POINTS_MAX:
            droppable = sorted(chosen - must)
            if not droppable:
                break
            chosen.remove(droppable[len(droppable) // 2])
        picked = [valid[i] for i in sorted(chosen)]
    segs = [
        f"step {pt['step']}: {fmt_num(pt['loss'])}"
        + (f" (lr {fmt_lr(float(pt['lr']))})" if isinstance(pt.get("lr"), (int, float)) else "")
        for pt in picked
    ]
    note = f" (sampled {len(picked)} of {n} pts)" if len(picked) < n else f" ({n} pts)"
    items.append(ContextItem("numbers", f"Loss curve ({run_label}){note}: " + "; ".join(segs) + ".", own=True))


def _pick_checkpoints(ckpts: Sequence[Any]) -> list[Any]:
    n = len(ckpts)
    if n <= CHECKPOINTS_SHOWN_MAX:
        return list(ckpts)
    return [
        ckpts[i]
        for i in sorted({round(j * (n - 1) / (CHECKPOINTS_SHOWN_MAX - 1)) for j in range(CHECKPOINTS_SHOWN_MAX)})
    ]


def emit_checkpoint_summary(
    items: list[ContextItem], run_label: str, ckpts: Sequence[Any], *, include_rows: bool = True,
) -> None:
    if not ckpts:
        items.append(ContextItem("numbers", f"Checkpoints ({run_label}): 0.", own=True))
        return
    n = len(ckpts)
    picked_n = min(n, CHECKPOINTS_SHOWN_MAX)
    extra = f" (showing {picked_n}, evenly sampled)" if (include_rows and picked_n < n) else ""
    items.append(ContextItem("numbers", f"Checkpoints ({run_label}): {n}{extra}.", own=True))


def _emit_one_checkpoint_row(
    items: list[ContextItem],
    run_label: str,
    c: Any,
    sample_counts_by_step: dict[int, int],
    *,
    show_label: bool,
) -> None:
    bits: list[str] = [f"step {c.step}"]
    if c.epoch is not None:
        bits.append(f"epoch {fmt_num(c.epoch)}")
    if c.loss_mean is not None:
        bits.append(f"loss {fmt_num(c.loss_mean)}")
    if c.lr is not None:
        bits.append(f"lr {fmt_lr(c.lr)}")
    sc = sample_counts_by_step.get(c.step, 0)
    if sc:
        bits.append(f"{sc} sample{'s' if sc != 1 else ''}")
    row_head = f"  {run_label} · " if show_label else "  "
    items.append(ContextItem("numbers", row_head + ", ".join(bits), own=True))
    step_tag = f"{run_label} step {c.step}" if show_label else f"step {c.step}"
    if isinstance(c.metrics_json, dict) and c.metrics_json:
        custom_bits = [f"{k}={fmt_num(v)}" for k, v in sorted(c.metrics_json.items()) if isinstance(v, (int, float))]
        if custom_bits:
            all_std = all(
                _SAFE_KEY_RE.match(str(k)) and str(k).lower().startswith(_STANDARD_METRIC_PREFIXES)
                for k in c.metrics_json
            )
            items.append(ContextItem("numbers", f"{step_tag} metrics: " + ", ".join(custom_bits), own=all_std))
    if (c.notes or "").strip():
        items.append(ContextItem("notes", c.notes.strip(), prefix=f"{step_tag} note: "))


def emit_checkpoint_rows_interleaved(
    items: list[ContextItem],
    runs_ckpts: Sequence[tuple[str, Sequence[Any], dict[int, int]]],
    *,
    multi_run: bool,
) -> None:
    """Emit sampled checkpoint rows taking turns across runs so both runs survive tight caps."""
    picked_per_run = [(lbl, _pick_checkpoints(ckpts), sc) for lbl, ckpts, sc in runs_ckpts]
    for row_tuple in zip_longest(*(p[1] for p in picked_per_run)):
        for (lbl, _picked, sc), ckpt in zip(picked_per_run, row_tuple):
            if ckpt is not None:
                _emit_one_checkpoint_row(items, lbl, ckpt, sc, show_label=multi_run)


def emit_checkpoints(
    items: list[ContextItem], run_label: str, ckpts: Sequence[Any], sample_counts_by_step: dict[int, int],
) -> None:
    emit_checkpoint_summary(items, run_label, ckpts, include_rows=True)
    emit_checkpoint_rows_interleaved(items, [(run_label, ckpts, sample_counts_by_step)], multi_run=False)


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
