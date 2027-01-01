"""Pure formatting helpers for Analyst training tools
(`backend/services/analyst_tools/training.py`). Sample ordering/packing lives in
`training_samples.py` and hyperparameter privacy partitioning lives in
`training_hyperparams.py` (re-exported here for callers).

Every untrusted string is emitted as a non-`own` `ContextItem` under its exact
privacy category (Analyst Invariant #1). Host paths, secrets, `raw_config_text`,
`source_dir`, `import_config_json`, `rel_path`, and `checkpoint.filename` are
never emitted.
"""
from __future__ import annotations

from itertools import zip_longest
import math
import re
from collections.abc import Sequence
from typing import Any

from backend.models.training import TRAINING_CHECKPOINT_VERDICTS
from backend.services.training.types import is_clip_metric_key
from backend.services.analyst_context import (
    TOOL_RESULT_MAX_CHARS,
    ContextItem,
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
from backend.services.analyst_tools.training_samples import (
    TRAINING_SHEET_SAMPLES_MAX,
    build_sample_view_items,
    order_training_samples,
    pack_training_samples,
)

_VALID_CORPUS_SOURCES = frozenset({"export", "version", "live"})
_VALID_AESTHETIC_MODELS = frozenset({"laion", "v2_5", "mixed"})
_VALID_VERDICTS = frozenset(TRAINING_CHECKPOINT_VERDICTS)
_SAFE_METRIC_KEY_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
_STANDARD_METRIC_PREFIXES = (
    "loss", "val_loss", "lr", "epoch",
    "grad_norm", "grad/", "grad_",
    "ema_loss",
    "timestep/", "t_bucket_",
    "clip_", "laion_aesthetic_", "v2_5_aesthetic_",
)

CHECKPOINTS_SHOWN_MAX = 20
LOSS_CURVE_POINTS_MAX = 12

__all__ = [
    "CHECKPOINTS_SHOWN_MAX",
    "LOSS_CURVE_POINTS_MAX",
    "TRAINING_SHEET_SAMPLES_MAX",
    "build_sample_view_items",
    "emit_checkpoint_rows_interleaved",
    "emit_checkpoint_summary",
    "emit_checkpoints",
    "emit_clip_trajectory_summary",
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


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _fmt_duration(total_sec: float) -> str:
    sec = max(0, round(total_sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        mins, rem = divmod(sec, 60)
        return f"{mins}m {rem}s" if rem else f"{mins}m"
    hours, rem = divmod(sec, 3600)
    mins = rem // 60
    return f"{hours}h {mins}m" if mins else f"{hours}h"


def _fmt_pace(sec_per_step: float) -> str:
    if sec_per_step >= 1.0:
        return f"{sec_per_step:.1f}s/it"
    if sec_per_step >= 0.01:
        return f"{sec_per_step:.2f}s/it"
    return f"{sec_per_step:.3g}s/it"


def _safe_aesthetic_model(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped:
            return None
        return stripped if stripped in _VALID_AESTHETIC_MODELS else "custom"
    return "custom"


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
    sweet_spot_steps_by_run: dict[str, list[int]] | None = None,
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
    sweet_steps = (sweet_spot_steps_by_run or {}).get(r.id)
    if sweet_steps:
        block.append(ContextItem(
            "notes",
            ", ".join(f"step {int(s)}" for s in sweet_steps),
            prefix=f"Run {r.id} sweet-spot steps: ",
        ))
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
    sweet_spot_steps_by_run: dict[str, list[int]] | None = None,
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
            sweet_spot_steps_by_run=sweet_spot_steps_by_run,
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
    am = _safe_aesthetic_model(nums.get("aesthetic_model"))
    if am is not None:
        bits.append(f"aesthetic model {am}")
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
    if "aesthetic_model" in n1 and "aesthetic_model" in n2:
        am1 = _safe_aesthetic_model(n1.get("aesthetic_model"))
        am2 = _safe_aesthetic_model(n2.get("aesthetic_model"))
        if am1 != am2:
            diffs.append(f"aesthetic_model {am1 or 'none'} -> {am2 or 'none'}")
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
    if _is_finite_num(summary.get("min_loss")):
        min_step = summary.get("min_loss_step")
        at = f" @ step {min_step}" if isinstance(min_step, int) and not isinstance(min_step, bool) else ""
        parts.append(f"min {fmt_num(summary['min_loss'])}{at}")
    if _is_finite_num(summary.get("final_loss")):
        parts.append(f"final {fmt_num(summary['final_loss'])}")
    total_pts = summary.get("total_steps")
    if isinstance(total_pts, int) and not isinstance(total_pts, bool) and total_pts > 0:
        parts.append(f"{total_pts} pts")
    pace_raw = summary.get("sec_per_step_recent")
    if not (_is_finite_num(pace_raw) and float(pace_raw) > 0):
        pace_raw = summary.get("sec_per_step_median")
    if _is_finite_num(pace_raw) and float(pace_raw) > 0:
        parts.append(_fmt_pace(float(pace_raw)))
    elapsed = summary.get("elapsed_sec")
    if _is_finite_num(elapsed) and float(elapsed) > 0:
        parts.append(f"elapsed {_fmt_duration(float(elapsed))}")
    return ", ".join(parts) if parts else None


def emit_clip_trajectory_summary(
    items: list[ContextItem], run_label: str, ckpts: Sequence[Any],
) -> None:
    """Emit a compact 1-line CLIP/aesthetic trajectory summary under `numbers` (`own=True`)
    when any checkpoint carries CLIP or aesthetic metrics."""
    def _series(key: str) -> list[tuple[int, float]]:
        pts: list[tuple[int, float]] = []
        for c in ckpts:
            mj = getattr(c, "metrics_json", None)
            if isinstance(mj, dict) and _is_finite_num(mj.get(key)):
                pts.append((int(c.step), float(mj[key])))
        return pts

    segs: list[str] = []
    style = _series("clip_style_mean")
    if len(style) >= 2:
        peak_st, peak_v = max(style, key=lambda x: x[1])
        tail = f" (peak {peak_v:.2f} @step {peak_st})" if peak_v > style[-1][1] + 1e-6 else ""
        segs.append(f"style {style[0][1]:.2f}->{style[-1][1]:.2f} (steps {style[0][0]}–{style[-1][0]}){tail}")
    elif style:
        segs.append(f"style {style[0][1]:.2f} @step {style[0][0]}")

    nn_max = _series("clip_nn_max")
    if nn_max:
        peak_st, peak_v = max(nn_max, key=lambda x: x[1])
        segs.append(f"max-NN peak {peak_v:.3f} @step {peak_st}")
    else:
        nn_mean = _series("clip_nn_mean")
        if nn_mean:
            peak_st, peak_v = max(nn_mean, key=lambda x: x[1])
            segs.append(f"mean-NN peak {peak_v:.3f} @step {peak_st}")

    inter = _series("clip_inter_prompt_sim")
    if len(inter) >= 2:
        peak_st, peak_v = max(inter, key=lambda x: x[1])
        tail = f" (peak {peak_v:.2f} @step {peak_st})" if peak_v > inter[-1][1] + 1e-6 else ""
        segs.append(f"inter-prompt sim {inter[0][1]:.2f}->{inter[-1][1]:.2f} (steps {inter[0][0]}–{inter[-1][0]}){tail}")
    elif inter:
        segs.append(f"inter-prompt sim {inter[0][1]:.2f} @step {inter[0][0]}")

    drift = _series("clip_step0_delta")
    if len(drift) >= 2:
        segs.append(f"step-0 drift {drift[0][1]:.2f}->{drift[-1][1]:.2f} (steps {drift[0][0]}–{drift[-1][0]})")
    elif drift:
        segs.append(f"step-0 drift {drift[0][1]:.2f} @step {drift[0][0]}")

    for key, label in (("v2_5_aesthetic_mean", "V2.5 aesthetic"), ("laion_aesthetic_mean", "LAION aesthetic")):
        aes = _series(key)
        if not aes:
            continue
        lo = min(v for _, v in aes)
        hi = max(v for _, v in aes)
        segs.append(f"{label} {lo:.2f}" if abs(hi - lo) < 1e-6 else f"{label} {lo:.2f}–{hi:.2f}")

    if segs:
        items.append(ContextItem("numbers", f"CLIP trajectory ({run_label}): " + ", ".join(segs) + ".", own=True))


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
        std_bits: list[str] = []
        unk_bits: list[str] = []
        for k, v in sorted(c.metrics_json.items(), key=lambda kv: str(kv[0])):
            if not _is_finite_num(v):
                continue
            ks = str(k)
            if is_clip_metric_key(ks):
                continue
            pair = f"{ks}={fmt_num(v)}"
            if _SAFE_METRIC_KEY_RE.match(ks) and ks.lower().startswith(_STANDARD_METRIC_PREFIXES):
                std_bits.append(pair)
            else:
                unk_bits.append(pair)
        if std_bits:
            items.append(ContextItem("numbers", f"{step_tag} metrics: " + ", ".join(std_bits), own=True))
        if unk_bits:
            items.append(ContextItem("numbers", ", ".join(unk_bits), prefix=f"{step_tag} custom metrics: "))
    verdict = getattr(c, "verdict", None)
    if isinstance(verdict, str) and verdict in _VALID_VERDICTS:
        items.append(ContextItem("notes", verdict, prefix=f"{step_tag} verdict: "))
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
