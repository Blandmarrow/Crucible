"""Ostris AI-Toolkit run folder importer (`AIToolkitImporter`).

Read-only against `source_dir`: zero disk mutations and zero DB writes. Host
filesystem paths and secret keys are stripped from `parsed_hyperparams`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from backend.media_types import IMAGE_EXTENSIONS
from backend.services.training.loss_parser import (
    checkpoint_loss_stats,
    downsample_loss_curve,
    load_loss_series,
    resolve_epoch_at_step,
    summarize_loss_series,
)
from backend.services.training.sanitize import (
    clamp_sqlite_int,
    opt_int,
    read_capped_text,
    sanitize_hyperparams,
    sanitize_model_name_or_path,
)
from backend.services.training.types import (
    ParsedCheckpoint,
    ParsedRun,
    ParsedSample,
)

_AITK_SAMPLE_RE = re.compile(r"^(\d+)__(\d+)_(\d+)\.(jpg|jpeg|png|webp)$", re.IGNORECASE)
_AITK_TOP_LEVEL_KEYS = ("job", "meta", "model", "train", "sample", "datasets")
_MAX_UNMATCHED_FILENAMES = 10

_NETWORK_KEYS = (
    "type", "linear", "linear_alpha", "conv", "conv_alpha",
    "lokr_full_rank", "lokr_factor",
)
_TRAIN_KEYS = (
    "lr", "unet_lr", "text_encoder_lr", "optimizer", "optimizer_params",
    "lr_scheduler", "lr_scheduler_params", "steps", "batch_size",
    "gradient_accumulation", "gradient_accumulation_steps",
    "noise_scheduler", "timestep_type", "content_or_style", "loss_type",
    "dtype", "train_unet", "train_text_encoder", "ema_config",
    "do_differential_guidance", "differential_guidance_scale",
    "blank_prompt_preservation", "diff_output_preservation",
    "diff_output_preservation_multiplier",
)
_DATASET_KEYS = (
    "resolution", "num_repeats", "caption_dropout_rate", "is_reg",
    "network_weight", "flip_x", "flip_y", "caption_ext",
)
_SAMPLE_KEYS = (
    "sampler", "sample_every", "guidance_scale", "sample_steps",
    "width", "height", "seed", "walk_seed", "neg",
)


def _pick_keys(mapping: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(mapping, dict):
        return {}
    return {k: mapping[k] for k in keys if k in mapping and mapping[k] is not None}


def _update_earliest_mtime(earliest: int | None, path: Path | None) -> int | None:
    if path is None:
        return earliest
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return earliest
    return mtime_ns if earliest is None else min(earliest, mtime_ns)


def _is_recognized_aitoolkit_config(loaded: dict[str, Any]) -> bool:
    """Return True when a parsed mapping has a recognized AI-Toolkit top-level key."""
    if isinstance(loaded.get("config"), dict):
        return True
    return any(k in loaded for k in _AITK_TOP_LEVEL_KEYS)


def _extract_aitoolkit_prompts(
    sample_cfg: dict[str, Any],
) -> tuple[list[tuple[str, int | None]], list[str]]:
    """Extract `(prompt_text, seed)` specs from `sample.samples` or `sample.prompts`."""
    base_seed = opt_int(sample_cfg.get("seed"), allow_negative=True)
    walk_seed = bool(sample_cfg.get("walk_seed", False))

    raw_items: list[Any] = []
    if isinstance(sample_cfg.get("samples"), list) and sample_cfg["samples"]:
        raw_items = sample_cfg["samples"]
    elif isinstance(sample_cfg.get("prompts"), list) and sample_cfg["prompts"]:
        raw_items = sample_cfg["prompts"]

    specs: list[tuple[str, int | None]] = []
    prompt_texts: list[str] = []
    for idx, entry in enumerate(raw_items):
        per_seed: int | None = None
        has_explicit_seed = False
        if isinstance(entry, dict):
            prompt = str(entry.get("prompt") or "").strip()
            if "seed" in entry and entry.get("seed") is not None:
                has_explicit_seed = True
                per_seed = opt_int(entry.get("seed"), allow_negative=True)
        else:
            prompt = str(entry or "").strip()
        if not has_explicit_seed and per_seed is None and base_seed is not None:
            per_seed = (
                clamp_sqlite_int(base_seed + idx, allow_negative=True)
                if walk_seed
                else base_seed
            )
        specs.append((prompt, per_seed))
        prompt_texts.append(prompt)
    return specs, prompt_texts


def _load_aitoolkit_config(source_dir: Path) -> tuple[dict[str, Any], str | None, list[str]]:
    """Load `config.yaml` (512 KB cap) with fallback to `.job_config.json`."""
    warnings: list[str] = []
    yaml_path = source_dir / "config.yaml"
    json_path = source_dir / ".job_config.json"

    if yaml_path.is_file():
        raw_text = read_capped_text(yaml_path)
        try:
            loaded = yaml.safe_load(raw_text)
            if isinstance(loaded, dict):
                if _is_recognized_aitoolkit_config(loaded):
                    return loaded, raw_text, warnings
                warnings.append(
                    "config.yaml does not contain recognized AI-Toolkit keys; trying .job_config.json"
                )
            else:
                warnings.append("config.yaml did not parse to a mapping; trying .job_config.json")
        except (yaml.YAMLError, RecursionError):
            warnings.append("Failed to parse config.yaml; trying .job_config.json")

    if json_path.is_file():
        raw_text = read_capped_text(json_path)
        try:
            loaded = json.loads(raw_text)
            if isinstance(loaded, dict):
                if _is_recognized_aitoolkit_config(loaded):
                    return loaded, raw_text, warnings
                warnings.append(".job_config.json does not contain recognized AI-Toolkit keys")
            else:
                warnings.append(".job_config.json did not parse to a JSON object")
        except (ValueError, RecursionError):
            warnings.append("Failed to parse .job_config.json")

    if not yaml_path.is_file() and not json_path.is_file():
        warnings.append("No config.yaml or .job_config.json found in run directory")
    return {}, None, warnings


def _extract_aitoolkit_process(raw_cfg: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return `(config_section, first_process_dict)` from an AI-Toolkit config."""
    cfg_section = raw_cfg.get("config")
    if isinstance(cfg_section, dict):
        process = cfg_section.get("process")
        if isinstance(process, list) and process and isinstance(process[0], dict):
            return cfg_section, process[0]
        return cfg_section, {}
    if any(k in raw_cfg for k in ("model", "train", "sample", "datasets")):
        return {}, raw_cfg
    return {}, {}


class AIToolkitImporter:
    """Importer for Ostris AI-Toolkit output folders."""

    trainer_id: str = "aitoolkit"

    def parse_run(self, source_dir: Path, **options: Any) -> ParsedRun:
        if not source_dir.is_dir():
            raise ValueError(f"Training run folder does not exist: {source_dir}")

        raw_cfg, raw_config_text, warnings = _load_aitoolkit_config(source_dir)
        cfg_section, proc = _extract_aitoolkit_process(raw_cfg)

        earliest_mtime_ns: int | None = None
        for cfg_candidate in (source_dir / "config.yaml", source_dir / ".job_config.json"):
            if cfg_candidate.is_file():
                earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, cfg_candidate)

        meta = raw_cfg.get("meta") if isinstance(raw_cfg.get("meta"), dict) else {}
        cfg_name = cfg_section.get("name") if isinstance(cfg_section.get("name"), str) else ""
        meta_name = meta.get("name") if isinstance(meta.get("name"), str) else ""
        if cfg_name.strip() and cfg_name.strip() != "[name]":
            run_name = cfg_name.strip()
        elif meta_name.strip() and meta_name.strip() != "[name]":
            run_name = meta_name.strip()
        else:
            run_name = source_dir.name

        model_cfg = proc.get("model") if isinstance(proc.get("model"), dict) else {}
        base_model = sanitize_model_name_or_path(model_cfg.get("name_or_path"))
        raw_arch = model_cfg.get("arch")
        base_model_arch = (
            str(raw_arch).strip() if isinstance(raw_arch, str) and raw_arch.strip() else None
        )

        dataset_folders: list[str] = []
        sanitized_datasets: list[dict[str, Any]] = []
        raw_datasets = proc.get("datasets")
        if isinstance(raw_datasets, list):
            for ds in raw_datasets:
                if not isinstance(ds, dict):
                    continue
                folder_raw = ds.get("folder_path")
                if isinstance(folder_raw, str) and folder_raw.strip():
                    dataset_folders.append(folder_raw.strip())
                ds_clean = _pick_keys(ds, _DATASET_KEYS)
                if ds_clean:
                    sanitized_datasets.append(ds_clean)

        sample_cfg = proc.get("sample") if isinstance(proc.get("sample"), dict) else {}
        prompt_specs, prompt_texts = _extract_aitoolkit_prompts(sample_cfg)
        base_seed = opt_int(sample_cfg.get("seed"), allow_negative=True)
        walk_seed = bool(sample_cfg.get("walk_seed", False))

        parsed_hyperparams: dict[str, Any] = {}
        model_hp: dict[str, Any] = {}
        if base_model is not None:
            model_hp["name"] = base_model
        if base_model_arch is not None:
            model_hp["arch"] = base_model_arch
        for k in ("quantize", "low_vram"):
            if k in model_cfg and model_cfg[k] is not None:
                model_hp[k] = model_cfg[k]
        if model_hp:
            parsed_hyperparams["model"] = model_hp

        network_hp = _pick_keys(proc.get("network"), _NETWORK_KEYS)
        if network_hp:
            parsed_hyperparams["network"] = network_hp

        train_cfg = proc.get("train") if isinstance(proc.get("train"), dict) else {}
        train_hp = _pick_keys(train_cfg, _TRAIN_KEYS)
        if train_hp:
            parsed_hyperparams["train"] = train_hp

        if sanitized_datasets:
            parsed_hyperparams["datasets"] = sanitized_datasets

        trigger_word = proc.get("trigger_word")
        if isinstance(trigger_word, str) and trigger_word.strip():
            parsed_hyperparams["trigger_word"] = trigger_word.strip()

        sample_hp = _pick_keys(sample_cfg, _SAMPLE_KEYS)
        if prompt_texts:
            sample_hp["prompts"] = prompt_texts
        if sample_hp:
            parsed_hyperparams["sample"] = sample_hp

        manual_hp = options.get("manual_hyperparams")
        if isinstance(manual_hp, dict) and manual_hp:
            parsed_hyperparams.update(sanitize_hyperparams(manual_hp))
        parsed_hyperparams = sanitize_hyperparams(parsed_hyperparams)

        best_samples: dict[tuple[int, int], tuple[int, str, Path]] = {}
        unmatched_filenames: list[str] = []
        samples_dir = source_dir / "samples"
        if samples_dir.is_dir():
            try:
                entries = sorted(samples_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError as exc:
                warnings.append(f"Failed to list samples directory: {exc}")
                entries = []
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_file():
                    continue
                match = _AITK_SAMPLE_RE.match(entry.name)
                if not match:
                    if (
                        entry.suffix.lower() in IMAGE_EXTENSIONS
                        and len(unmatched_filenames) < _MAX_UNMATCHED_FILENAMES
                    ):
                        unmatched_filenames.append(entry.name)
                    continue
                ts_ms = int(match.group(1))
                step = clamp_sqlite_int(int(match.group(2)), allow_negative=False)
                prompt_idx = clamp_sqlite_int(int(match.group(3)), allow_negative=False)
                if step is None or prompt_idx is None:
                    continue
                key = (step, prompt_idx)
                existing = best_samples.get(key)
                if existing is None or (ts_ms, entry.name) > (existing[0], existing[1]):
                    best_samples[key] = (ts_ms, entry.name, entry)

        samples_by_step: dict[int, list[ParsedSample]] = {}
        for (step, prompt_idx), (ts_ms, filename, path) in sorted(best_samples.items()):
            if 0 <= prompt_idx < len(prompt_specs):
                prompt_text, seed = prompt_specs[prompt_idx]
            else:
                prompt_text = ""
                seed = (
                    (
                        clamp_sqlite_int(base_seed + prompt_idx, allow_negative=True)
                        if walk_seed
                        else base_seed
                    )
                    if base_seed is not None
                    else None
                )
            try:
                mtime_ns = path.stat().st_mtime_ns
            except OSError:
                mtime_ns = None
            if mtime_ns is not None:
                earliest_mtime_ns = (
                    mtime_ns if earliest_mtime_ns is None else min(earliest_mtime_ns, mtime_ns)
                )
            samples_by_step.setdefault(step, []).append(
                ParsedSample(
                    step=step,
                    prompt_index=prompt_idx,
                    prompt_text=prompt_text,
                    seed=seed,
                    source_path=path,
                    source_filename=filename,
                    source_mtime_ns=mtime_ns,
                    timestamp_ms=ts_ms,
                )
            )

        name_alts = [re.escape(run_name)]
        if source_dir.name and source_dir.name.lower() != run_name.lower():
            name_alts.append(re.escape(source_dir.name))
        ckpt_step_re = re.compile(
            rf"^(?:{'|'.join(name_alts)})_(\d{{9}})\.safetensors$", re.IGNORECASE
        )
        final_ckpt_names = {
            f"{run_name}.safetensors".lower(),
            f"{source_dir.name}.safetensors".lower(),
        }

        ckpt_files: dict[int, str] = {}
        final_ckpt_filename: str | None = None
        try:
            root_entries = sorted(source_dir.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            warnings.append(f"Failed to list run directory: {exc}")
            root_entries = []
        for entry in root_entries:
            if entry.name.startswith(".") or not entry.is_file():
                continue
            if entry.name.lower() in final_ckpt_names and final_ckpt_filename is None:
                final_ckpt_filename = entry.name
                earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, entry)
                continue
            match = ckpt_step_re.match(entry.name)
            if match:
                step = clamp_sqlite_int(int(match.group(1)), allow_negative=False)
                if step is not None:
                    ckpt_files.setdefault(step, entry.name)
                    earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, entry)

        loss_csv_path = options.get("loss_csv_path")
        if loss_csv_path is not None and str(loss_csv_path).strip():
            earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, Path(loss_csv_path))
        if (source_dir / "loss_log.db").is_file():
            earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, source_dir / "loss_log.db")

        loss_series = load_loss_series(
            source_dir,
            loss_csv_path=loss_csv_path,
            loss_csv_text=options.get("loss_csv_text"),
            try_aitoolkit_db=True,
        )
        if loss_series is not None and loss_series.warnings:
            warnings.extend(loss_series.warnings)

        has_loss_points = loss_series is not None and bool(loss_series.points)
        loss_curve = downsample_loss_curve(loss_series.points) if has_loss_points else None
        loss_summary = summarize_loss_series(loss_series) if has_loss_points else None
        target_steps = opt_int(train_cfg.get("steps"), allow_negative=False)

        # Compute observed steps and completion strictly before considering any
        # unnumbered final `.safetensors` (so an extended run never fabricates
        # checkpoints or marks itself completed prematurely).
        raw_observed_steps: set[int] = set(ckpt_files) | set(samples_by_step)
        if has_loss_points and loss_series is not None:
            raw_observed_steps.add(loss_series.points[-1].step)
        max_raw_observed = max(raw_observed_steps) if raw_observed_steps else 0
        status_inferred = target_steps is not None and target_steps > 0
        reached_target = bool(
            status_inferred and max_raw_observed >= target_steps  # type: ignore[operator]
        )
        status = "completed" if reached_target else "stopped"

        if final_ckpt_filename is not None:
            if status_inferred:
                if reached_target:
                    if max_raw_observed not in ckpt_files:
                        ckpt_files[max_raw_observed] = final_ckpt_filename
                    elif target_steps is not None and target_steps not in ckpt_files:
                        ckpt_files[target_steps] = final_ckpt_filename
            elif raw_observed_steps and max_raw_observed not in ckpt_files:
                ckpt_files[max_raw_observed] = final_ckpt_filename

        all_steps = sorted(set(ckpt_files) | set(samples_by_step))
        checkpoints: list[ParsedCheckpoint] = []
        for step in all_steps:
            loss_mean, lr, metrics_json = checkpoint_loss_stats(loss_series, step)
            step_samples = tuple(
                sorted(samples_by_step.get(step, ()), key=lambda s: s.prompt_index)
            )
            checkpoints.append(
                ParsedCheckpoint(
                    step=step,
                    epoch=resolve_epoch_at_step(loss_series, step),
                    filename=ckpt_files.get(step),
                    loss_mean=loss_mean,
                    lr=lr,
                    metrics_json=metrics_json,
                    samples=step_samples,
                )
            )

        return ParsedRun(
            trainer=self.trainer_id,
            name=run_name,
            status=status,
            base_model=base_model,
            base_model_arch=base_model_arch,
            parsed_hyperparams=parsed_hyperparams,
            raw_config_text=raw_config_text,
            checkpoints=tuple(checkpoints),
            loss_curve=loss_curve,
            loss_summary=loss_summary,
            dataset_folders=tuple(dataset_folders),
            warnings=tuple(warnings),
            status_inferred=status_inferred,
            config_loaded=bool(raw_cfg),
            earliest_file_mtime_ns=earliest_mtime_ns,
            unmatched_sample_filenames=tuple(unmatched_filenames),
        )
