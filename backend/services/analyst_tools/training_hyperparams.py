"""Hyperparameter privacy partitioning and formatting for Analyst training tools.

Leaf helper module extracted from `training_format.py`. Keeps numeric/boolean settings
and an explicit allowlist of technical text settings under `numbers`, routes private
text keys to `tags`/`prompts`/`captions`/`identity`, and omits unrecognized text
settings while reporting only their count (never key names or values).
"""
from __future__ import annotations

import math
import re
from typing import Any

from backend.services.analyst_context import ContextItem
from backend.services.training.sanitize import (
    _HOST_PATH_KEYS,
    is_secret_key,
    strip_abs_host_path,
)

_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.\[\]-]+$")

# Known-safe technical text settings (built from `importers.py` `_*_KEYS` plus common
# Kohya / sd-scripts / OneTrainer / musubi-tuner technical enums). `model.name` is also
# allowed by exact path match in `_classify_text_key`.
_SAFE_TEXT_NUMBERS_HP_KEYS = frozenset({
    "type", "arch", "base_model", "base_model_arch", "pretrained_model_name_or_path", "model_type",
    "optimizer", "optimizer_type", "lr_scheduler", "lr_scheduler_type", "scheduler",
    "noise_scheduler", "timestep_type", "timestep_sampling", "prediction_type",
    "model_prediction_type", "weighting_scheme", "content_or_style", "loss_type",
    "loss_weighting", "noise_offset_type",
    "dtype", "mixed_precision", "save_precision", "precision", "weight_dtype", "model_dtype",
    "t5xxl_dtype", "clip_l_dtype", "vae_dtype", "te_dtype",
    "network_module", "network_type", "algo", "lora_type", "save_model_as", "attention_backend",
    "caption_ext", "caption_extension", "sampler", "sample_sampler",
})
_TAG_HP_KEYS = frozenset({
    "trigger_word", "trigger_words", "class_tokens", "instance_token",
    "activation_tag", "activation_tags",
})
_PROMPT_HP_KEYS = frozenset({
    "prompt", "prompts", "neg", "negative_prompt", "negative_prompts",
    "sample_prompts", "instance_prompt", "class_prompt",
})
_CAPTION_HP_KEYS = frozenset({
    "default_caption", "caption", "caption_prefix", "caption_suffix",
})
_IDENTITY_HP_KEYS = frozenset({
    "name", "run_name", "output_name", "project_name",
    "wandb_run_name", "log_tracker_name", "dataset_name", "subset_name",
})
_FORBIDDEN_HP_KEYS = frozenset({"source_dir", "import_config_json", "raw_config_text"})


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


def is_safe_scalar(val: Any) -> bool:
    if val is None or isinstance(val, (bool, int)):
        return True
    if isinstance(val, float):
        return math.isfinite(val)
    if isinstance(val, list):
        return all(
            isinstance(x, (bool, int, float)) and (not isinstance(x, float) or math.isfinite(x))
            for x in val
        )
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


def _classify_text_key(kl: str, path: str) -> str:
    """Classify a text hyperparameter into its privacy bucket, or `'omitted'`."""
    if path.lower() == "model.name" or kl in _SAFE_TEXT_NUMBERS_HP_KEYS:
        return "numbers"
    if kl in _TAG_HP_KEYS:
        return "tags"
    if kl in _PROMPT_HP_KEYS or "prompt" in kl or kl.startswith("negative"):
        return "prompts"
    if kl in _CAPTION_HP_KEYS:
        return "captions"
    if (
        kl in _IDENTITY_HP_KEYS
        or kl.endswith("_name")
        or kl.startswith("metadata_")
        or "comment" in kl
        or kl.endswith("repo_id")
        or kl.endswith("_dir")
    ):
        return "identity"
    return "omitted"


def _store_text_value(
    buckets: dict[str, dict[str, Any]], cat: str, path: str, text: str, *, omit_key: str | None = None,
) -> None:
    cleaned = strip_abs_host_path(text.strip())
    if not cleaned:
        return
    if cat == "omitted":
        buckets["omitted"][omit_key or path] = True
    else:
        buckets[cat][path] = cleaned


def _flatten_hyperparams(
    data: Any, prefix: str, buckets: dict[str, dict[str, Any]],
) -> None:
    if not isinstance(data, dict):
        return
    for raw_key, val in sorted(data.items(), key=lambda kv: str(kv[0])):
        key = str(raw_key)
        kl = key.lower()
        if kl in _HOST_PATH_KEYS or is_secret_key(key) or kl in _FORBIDDEN_HP_KEYS:
            continue
        if val is None:
            continue
        path = f"{prefix}.{key}" if prefix else key

        if isinstance(val, dict):
            _flatten_hyperparams(val, path, buckets)
            continue

        # Numeric and boolean scalars always stay in `numbers` (e.g. `blank_prompt_preservation`,
        # `caption_dropout_rate`) regardless of substrings in the key name.
        if isinstance(val, (bool, int, float)):
            buckets["numbers"][path] = val
            continue

        if kl == "samples" and isinstance(val, list):
            for idx, entry in enumerate(val):
                if isinstance(entry, str) and entry.strip():
                    _store_text_value(buckets, "prompts", f"{path}[{idx}]", entry)
                elif isinstance(entry, dict):
                    _flatten_hyperparams(entry, f"{path}[{idx}]", buckets)
            continue

        if isinstance(val, str):
            cat = _classify_text_key(kl, path)
            _store_text_value(buckets, cat, path, val)
            continue

        if isinstance(val, list):
            if not val:
                continue
            if all(isinstance(x, (bool, int, float)) for x in val):
                buckets["numbers"][path] = val
                continue
            cat = _classify_text_key(kl, path)
            for idx, entry in enumerate(val):
                item_path = f"{path}[{idx}]"
                if isinstance(entry, dict):
                    if cat == "prompts" and isinstance(entry.get("prompt"), str) and entry["prompt"].strip():
                        _store_text_value(buckets, "prompts", item_path, entry["prompt"])
                    else:
                        _flatten_hyperparams(entry, item_path, buckets)
                elif isinstance(entry, (bool, int, float)):
                    buckets["numbers"][item_path] = entry
                elif isinstance(entry, str):
                    _store_text_value(buckets, cat, item_path, entry, omit_key=path)
            continue


def partition_hyperparams(raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {
        "numbers": {}, "tags": {}, "prompts": {}, "captions": {}, "identity": {}, "omitted": {},
    }
    if isinstance(raw, dict):
        _flatten_hyperparams(raw, "", buckets)
    return buckets


def _emit_hp_entry(items: list[ContextItem], key: str, val_text: str, *, numeric_only: bool) -> None:
    items.append(ContextItem("numbers", f"{key}: {val_text}", own=bool(numeric_only and _SAFE_KEY_RE.match(key))))


def _emit_omitted_notice(items: list[ContextItem], omitted_count: int) -> None:
    if omitted_count > 0:
        noun = "setting" if omitted_count == 1 else "settings"
        items.append(ContextItem(
            "numbers",
            f"Hyperparams: {omitted_count} unrecognized text {noun} omitted for privacy.",
            own=True,
        ))


def emit_single_hyperparams(items: list[ContextItem], raw: dict[str, Any] | None) -> None:
    buckets = partition_hyperparams(raw)
    omitted_count = len(buckets["omitted"])
    has_known = any(buckets[c] for c in ("numbers", "tags", "prompts", "captions", "identity"))
    if not has_known and not omitted_count:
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
    _emit_omitted_notice(items, omitted_count)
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
        f"Hyperparams diff (v1 -> v2): {len(changed_num)} changed, {unchanged_num} unchanged.",
        own=True,
    ))
    for k, v1, v2 in changed_num:
        _emit_hp_entry(
            items, k, f"{format_hp_value(v1)} -> {format_hp_value(v2)}",
            numeric_only=is_safe_scalar(v1) and is_safe_scalar(v2),
        )
    omitted_count = len(set(b_old["omitted"]) | set(b_new["omitted"]))
    _emit_omitted_notice(items, omitted_count)
    for cat in ("tags", "prompts", "captions", "identity"):
        for k in sorted(set(b_old[cat]) | set(b_new[cat])):
            v1, v2 = b_old[cat].get(k), b_new[cat].get(k)
            if v1 != v2:
                items.append(ContextItem(
                    cat, f"{k}: {v1 if v1 is not None else '(none)'} -> {v2 if v2 is not None else '(none)'}",
                    prefix="Hyperparam diff: ",
                ))
