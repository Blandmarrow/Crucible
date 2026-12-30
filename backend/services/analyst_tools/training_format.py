"""Pure formatting, sample ordering/packing, and privacy-partitioning helpers for
Analyst training tools (`backend/services/analyst_tools/training.py`).

Every untrusted string is emitted as a non-`own` `ContextItem` under its exact
privacy category (Analyst Invariant #1). Host paths, secrets, `raw_config_text`,
`source_dir`, `import_config_json`, `rel_path`, and `checkpoint.filename` are
never emitted.
"""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

from backend.services.analyst_context import ContextItem, ImageItem, SampleImageItem, base_name
from backend.services.training.sanitize import (
    _HOST_PATH_KEYS,
    is_secret_key,
    strip_abs_host_path,
)

_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.\[\]-]+$")
_VALID_CORPUS_SOURCES = frozenset({"export", "version", "live"})
_TAG_HP_KEYS = frozenset({
    "trigger_word", "trigger_words", "class_tokens", "instance_token",
    "activation_tag", "activation_tags",
})
_PROMPT_HP_KEYS = frozenset({
    "prompt", "prompts", "neg", "negative_prompt", "negative_prompts",
    "sample_prompts", "instance_prompt", "class_prompt",
})
_CAPTION_HP_KEYS = frozenset({"default_caption", "caption"})
_IDENTITY_HP_KEYS = frozenset({"run_name", "output_name", "project_name"})
_STANDARD_METRIC_PREFIXES = ("loss", "val_loss", "lr", "epoch")

CHECKPOINTS_SHOWN_MAX = 20
LOSS_CURVE_POINTS_MAX = 12
TRAINING_SHEET_SAMPLES_MAX = 16
_GRID_2X2_LABELS = ("A1", "B1", "A2", "B2")


def fmt_num(val: Any) -> str:
    """Compact formatting for floats/ints without noisy trailing zeros."""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return "n/a"
        return "0" if val == 0 else f"{val:.4g}"
    return str(val)


def fmt_lr(val: float) -> str:
    return f"{val:.3g}" if math.isfinite(val) else "n/a"


def snippet(text: str, limit: int = 160) -> str:
    cleaned = " ".join((text or "").split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


def is_safe_scalar(val: Any) -> bool:
    if val is None or isinstance(val, (bool, int)):
        return True
    if isinstance(val, float):
        return math.isfinite(val)
    if isinstance(val, list):
        return all(isinstance(x, (bool, int, float)) and (not isinstance(x, float) or math.isfinite(x)) for x in val)
    return False


def format_hp_value(val: Any) -> str:
    if val is None:
        return "none"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return fmt_num(val)
    if isinstance(val, list):
        return "[" + ", ".join(format_hp_value(x) for x in val) + "]"
    if isinstance(val, str):
        return strip_abs_host_path(val)
    return str(val)


def _flatten_hyperparams(
    data: Any, prefix: str, buckets: dict[str, dict[str, Any]], *, top_level: bool = False,
) -> None:
    if not isinstance(data, dict):
        return
    for raw_key, val in sorted(data.items(), key=lambda kv: str(kv[0])):
        key = str(raw_key)
        kl = key.lower()
        if kl in _HOST_PATH_KEYS or is_secret_key(key) or kl in ("source_dir", "import_config_json", "raw_config_text"):
            continue
        path = f"{prefix}.{key}" if prefix else key

        if kl in _IDENTITY_HP_KEYS or (top_level and kl == "name"):
            if isinstance(val, str) and val.strip():
                buckets["identity"][path] = val.strip()
            continue
        if kl in _TAG_HP_KEYS:
            if isinstance(val, list):
                for idx, item in enumerate(val):
                    if isinstance(item, str) and item.strip():
                        buckets["tags"][f"{path}[{idx}]"] = item.strip()
            elif isinstance(val, str) and val.strip():
                buckets["tags"][path] = val.strip()
            continue
        if kl in _PROMPT_HP_KEYS:
            if isinstance(val, list):
                for idx, item in enumerate(val):
                    if isinstance(item, str) and item.strip():
                        buckets["prompts"][f"{path}[{idx}]"] = item.strip()
                    elif isinstance(item, dict) and isinstance(item.get("prompt"), str) and item["prompt"].strip():
                        buckets["prompts"][f"{path}[{idx}]"] = item["prompt"].strip()
            elif isinstance(val, str) and val.strip():
                buckets["prompts"][path] = val.strip()
            continue
        if kl in _CAPTION_HP_KEYS:
            if isinstance(val, str) and val.strip():
                buckets["captions"][path] = val.strip()
            continue
        if kl == "samples" and isinstance(val, list):
            for idx, entry in enumerate(val):
                if isinstance(entry, str) and entry.strip():
                    buckets["prompts"][f"{path}[{idx}]"] = entry.strip()
                elif isinstance(entry, dict):
                    _flatten_hyperparams(entry, f"{path}[{idx}]", buckets, top_level=False)
            continue

        if isinstance(val, dict):
            _flatten_hyperparams(val, path, buckets, top_level=False)
        elif isinstance(val, list):
            if val and any(isinstance(x, (dict, list)) for x in val):
                for idx, entry in enumerate(val):
                    if isinstance(entry, dict):
                        _flatten_hyperparams(entry, f"{path}[{idx}]", buckets, top_level=False)
                    elif entry is not None:
                        buckets["numbers"][f"{path}[{idx}]"] = entry
            elif val:
                buckets["numbers"][path] = val
        elif val is not None:
            buckets["numbers"][path] = val


def partition_hyperparams(raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {
        "numbers": {}, "tags": {}, "prompts": {}, "captions": {}, "identity": {},
    }
    if isinstance(raw, dict):
        _flatten_hyperparams(raw, "", buckets, top_level=True)
    return buckets


def _emit_hp_entry(items: list[ContextItem], key: str, val_text: str, *, numeric_only: bool) -> None:
    items.append(ContextItem("numbers", f"{key}: {val_text}", own=bool(numeric_only and _SAFE_KEY_RE.match(key))))


def emit_single_hyperparams(items: list[ContextItem], raw: dict[str, Any] | None) -> None:
    buckets = partition_hyperparams(raw)
    if not any(buckets.values()):
        items.append(ContextItem("numbers", "Hyperparameters: none recorded.", own=True))
        return
    if buckets["numbers"]:
        by_group: dict[str, list[tuple[str, Any]]] = {}
        for k, v in buckets["numbers"].items():
            by_group.setdefault(k.split(".", 1)[0].split("[", 1)[0], []).append((k, v))
        for grp, pairs in by_group.items():
            safe_pairs: list[str] = []
            text_pairs: list[tuple[str, str]] = []
            for k, v in pairs:
                short_k = k.removeprefix(f"{grp}.") if k.startswith(f"{grp}.") else k
                formatted = format_hp_value(v)
                if is_safe_scalar(v) and _SAFE_KEY_RE.match(k):
                    safe_pairs.append(f"{short_k}={formatted}")
                else:
                    text_pairs.append((k, formatted))
            if safe_pairs:
                items.append(ContextItem(
                    "numbers", f"Hyperparams ({grp}): " + ", ".join(safe_pairs), own=bool(_SAFE_KEY_RE.match(grp)),
                ))
            for k, formatted in text_pairs:
                _emit_hp_entry(items, f"Hyperparam {k}", formatted, numeric_only=False)
    for cat in ("tags", "prompts", "captions", "identity"):
        for k, v in buckets[cat].items():
            items.append(ContextItem(cat, f"{k}: {v}", prefix="Hyperparam: "))


def emit_diff_hyperparams(
    items: list[ContextItem], other_raw: dict[str, Any] | None, primary_raw: dict[str, Any] | None,
) -> None:
    b_old, b_new = partition_hyperparams(other_raw), partition_hyperparams(primary_raw)
    changed_num: list[tuple[str, Any, Any]] = []
    unchanged_num = 0
    for k in sorted(set(b_old["numbers"]) | set(b_new["numbers"])):
        v1, v2 = b_old["numbers"].get(k), b_new["numbers"].get(k)
        if v1 == v2:
            unchanged_num += 1
        else:
            changed_num.append((k, v1, v2))
    items.append(ContextItem(
        "numbers",
        f"Hyperparams diff (other -> primary): {len(changed_num)} changed, {unchanged_num} unchanged.",
        own=True,
    ))
    for k, v1, v2 in changed_num:
        _emit_hp_entry(
            items, k, f"{format_hp_value(v1)} -> {format_hp_value(v2)}",
            numeric_only=is_safe_scalar(v1) and is_safe_scalar(v2),
        )
    for cat in ("tags", "prompts", "captions", "identity"):
        for k in sorted(set(b_old[cat]) | set(b_new[cat])):
            v1, v2 = b_old[cat].get(k), b_new[cat].get(k)
            if v1 != v2:
                items.append(ContextItem(
                    cat, f"{k}: {v1 if v1 is not None else '(none)'} -> {v2 if v2 is not None else '(none)'}",
                    prefix="Hyperparam diff: ",
                ))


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
        items.append(ContextItem("numbers", "Frozen dataset diff (other -> primary): " + "; ".join(diffs) + ".", own=True))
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


def emit_checkpoints(
    items: list[ContextItem], run_label: str, ckpts: Sequence[Any], sample_counts_by_step: dict[int, int],
) -> None:
    if not ckpts:
        items.append(ContextItem("numbers", f"Checkpoints ({run_label}): 0.", own=True))
        return
    n = len(ckpts)
    picked = (
        list(ckpts)
        if n <= CHECKPOINTS_SHOWN_MAX
        else [ckpts[i] for i in sorted({round(j * (n - 1) / (CHECKPOINTS_SHOWN_MAX - 1)) for j in range(CHECKPOINTS_SHOWN_MAX)})]
    )
    extra = f" (showing {len(picked)}, evenly sampled)" if len(picked) < n else ""
    items.append(ContextItem("numbers", f"Checkpoints ({run_label}): {n}{extra}.", own=True))
    for c in picked:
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
        items.append(ContextItem("numbers", f"  {run_label} · " + ", ".join(bits), own=True))
        if isinstance(c.metrics_json, dict) and c.metrics_json:
            custom_bits = [f"{k}={fmt_num(v)}" for k, v in sorted(c.metrics_json.items()) if isinstance(v, (int, float))]
            if custom_bits:
                all_std = all(
                    _SAFE_KEY_RE.match(str(k)) and str(k).lower().startswith(_STANDARD_METRIC_PREFIXES)
                    for k in c.metrics_json
                )
                items.append(ContextItem("numbers", f"{run_label} step {c.step} metrics: " + ", ".join(custom_bits), own=all_std))
        if (c.notes or "").strip():
            items.append(ContextItem("notes", c.notes.strip(), prefix=f"{run_label} step {c.step} note: "))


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
