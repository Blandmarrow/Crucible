"""External LoRA trainer folder importers (`AIToolkitImporter`, `GenericFolderImporter`).

All parsing is strictly read-only against `source_dir`: zero disk mutations and
zero DB writes. Host filesystem paths are stripped from `parsed_hyperparams` so
normalized configs remain safe for downstream LLM analysis.

Client-supplied regexes in `GenericFolderImporter` ALWAYS go through
`backend.utils.compile_user_regex` + `backend.utils.regex_sub_deadline` (never
stdlib `re`, per CLAUDE.md § Key invariants).
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import yaml

from backend.media_types import IMAGE_EXTENSIONS
from backend.services.training.loss_parser import (
    checkpoint_loss_stats,
    downsample_loss_curve,
    parse_aitoolkit_loss_db,
    parse_loss_csv,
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
    VALID_TRAINERS,
    LossSeries,
    ParsedCheckpoint,
    ParsedRun,
    ParsedSample,
    TrainerImporter,
)
from backend.utils import (
    REGEX_TIMEOUT_SECONDS,
    compile_user_regex,
    regex_sub_deadline,
)

_KOHYA_EPOCH_ONLY_RE = re.compile(r"_e\d{4,9}_\d{2}_\d{8,14}(?:_\d+)?\.", re.IGNORECASE)
_AITK_SAMPLE_RE = re.compile(r"^(\d+)__(\d+)_(\d+)\.(jpg|jpeg|png|webp)$", re.IGNORECASE)

# Prioritized default step-extraction patterns for GenericFolderImporter (each
# executed through `compile_user_regex` + `regex_sub_deadline`). Checked in
# order so explicit markers (`step_N`, `__N_`, Kohya `_{step}_{idx}_{ts}`) beat
# a standalone digits run and never confuse epoch tags (`_e000001_`) or `2000s`.
_DEFAULT_STEP_PATTERNS = (
    r"(?i)step[_-]?(\d+)",
    r"__(\d+)_",
    r"_(\d{5,9})_\d{2}_\d{8,14}(?:_\d+)?\.",
    r"(?<![A-Za-z0-9])(\d{4,9})(?![A-Za-z0-9])",
)

_NETWORK_KEYS = (
    "type", "linear", "linear_alpha", "conv", "conv_alpha",
    "lokr_full_rank", "lokr_factor",
)
_TRAIN_KEYS = (
    "lr", "optimizer", "optimizer_params", "steps", "batch_size",
    "gradient_accumulation", "noise_scheduler", "timestep_type",
    "content_or_style", "loss_type", "dtype", "train_unet",
    "train_text_encoder", "ema_config", "do_differential_guidance",
    "differential_guidance_scale", "blank_prompt_preservation",
    "diff_output_preservation", "diff_output_preservation_multiplier",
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


def _load_loss_series(
    source_dir: Path,
    *,
    loss_csv_path: str | Path | None = None,
    loss_csv_text: str | None = None,
    try_aitoolkit_db: bool = False,
) -> LossSeries | None:
    """Load loss series from explicit CSV override, or `loss_log.db` for AI-Toolkit."""
    if loss_csv_text is not None and loss_csv_text.strip():
        return parse_loss_csv(loss_csv_text)
    if loss_csv_path is not None and str(loss_csv_path).strip():
        return parse_loss_csv(Path(loss_csv_path))
    if try_aitoolkit_db:
        return parse_aitoolkit_loss_db(source_dir / "loss_log.db")
    return None


def _extract_step_with_deadline(compiled: Any, text: str, deadline: float) -> int | None:
    """Run a compiled `regex` pattern via `regex_sub_deadline` to extract a 64-bit step int."""
    captured: list[int] = []

    def _capture(match: Any) -> str:
        if not captured:
            for grp in match.groups():
                if grp is not None and grp.isdigit():
                    bounded = clamp_sqlite_int(int(grp), allow_negative=False)
                    if bounded is not None:
                        captured.append(bounded)
                    break
            else:
                whole = match.group(0)
                if whole.isdigit():
                    bounded = clamp_sqlite_int(int(whole), allow_negative=False)
                    if bounded is not None:
                        captured.append(bounded)
        return match.group(0)

    # `regex_sub_deadline` passes `repl` straight to `regex.Pattern.sub`, which
    # supports a match callback while enforcing the shared monotonic deadline.
    regex_sub_deadline(compiled, _capture, text, deadline)  # type: ignore[arg-type]
    return captured[0] if captured else None


def _resolve_epoch_at_step(series: LossSeries | None, step: int) -> float | None:
    """Return the epoch at or nearest before `step` if present in `series`."""
    if series is None or not series.points:
        return None
    best: float | None = None
    for pt in series.points:
        if pt.step > step:
            break
        if pt.epoch is not None:
            best = pt.epoch
    return best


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
                return loaded, raw_text, warnings
            warnings.append("config.yaml did not parse to a mapping; trying .job_config.json")
        except yaml.YAMLError as exc:
            warnings.append(f"Failed to parse config.yaml ({exc}); trying .job_config.json")

    if json_path.is_file():
        raw_text = read_capped_text(json_path)
        try:
            loaded = json.loads(raw_text)
            if isinstance(loaded, dict):
                return loaded, raw_text, warnings
            warnings.append(".job_config.json did not parse to a JSON object")
        except ValueError as exc:
            warnings.append(f"Failed to parse .job_config.json: {exc}")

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
    # Support flat process-like dicts gracefully.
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
        base_model_arch = str(raw_arch).strip() if isinstance(raw_arch, str) and raw_arch.strip() else None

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

        # Scan samples/ (skipping dot-dirs like .thumbs/.tmp and non-files).
        best_samples: dict[tuple[int, int], tuple[int, str, Path]] = {}
        samples_dir = source_dir / "samples"
        if samples_dir.is_dir():
            try:
                entries = list(samples_dir.iterdir())
            except OSError as exc:
                warnings.append(f"Failed to list samples directory: {exc}")
                entries = []
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_file():
                    continue
                match = _AITK_SAMPLE_RE.match(entry.name)
                if not match:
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

        # Scan run root for numbered (`{name}_{step:09d}.safetensors`) and final
        # unnumbered (`{name}.safetensors`) checkpoints.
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
                continue
            match = ckpt_step_re.match(entry.name)
            if match:
                step = clamp_sqlite_int(int(match.group(1)), allow_negative=False)
                if step is not None:
                    ckpt_files.setdefault(step, entry.name)

        # Read loss_log.db automatically (or optional CSV override/fallback).
        loss_series = _load_loss_series(
            source_dir,
            loss_csv_path=options.get("loss_csv_path"),
            loss_csv_text=options.get("loss_csv_text"),
            try_aitoolkit_db=True,
        )
        if loss_series is not None and loss_series.warnings:
            warnings.extend(loss_series.warnings)

        has_loss_points = loss_series is not None and bool(loss_series.points)
        loss_curve = downsample_loss_curve(loss_series.points) if has_loss_points else None
        loss_summary = summarize_loss_series(loss_series) if has_loss_points else None
        target_steps = opt_int(train_cfg.get("steps"), allow_negative=False)

        # Map AI-Toolkit's unnumbered final `{run_name}.safetensors` onto the final step.
        if final_ckpt_filename is not None:
            observed_for_final: set[int] = set(ckpt_files) | set(samples_by_step)
            if has_loss_points and loss_series is not None:
                observed_for_final.add(loss_series.points[-1].step)
            final_step: int | None = None
            if observed_for_final:
                max_obs = max(observed_for_final)
                if max_obs not in ckpt_files:
                    final_step = max_obs
                elif target_steps is not None and target_steps > max_obs:
                    final_step = target_steps
            elif target_steps is not None and target_steps > 0:
                final_step = target_steps
            if final_step is not None:
                ckpt_files.setdefault(final_step, final_ckpt_filename)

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
                    epoch=_resolve_epoch_at_step(loss_series, step),
                    filename=ckpt_files.get(step),
                    loss_mean=loss_mean,
                    lr=lr,
                    metrics_json=metrics_json,
                    samples=step_samples,
                )
            )

        observed_steps: list[int] = list(all_steps)
        if has_loss_points and loss_series is not None:
            observed_steps.append(loss_series.points[-1].step)
        max_observed_step = max(observed_steps) if observed_steps else 0
        status_inferred = target_steps is not None and target_steps > 0
        status = (
            "completed"
            if status_inferred and max_observed_step >= target_steps  # type: ignore[operator]
            else "stopped"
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
        )


def _resolve_sample_subdir(source_dir: Path, sample_subdir: str | None) -> Path:
    """Resolve an optional relative `sample_subdir` safely inside `source_dir`."""
    if not sample_subdir or not sample_subdir.strip():
        return source_dir
    raw = sample_subdir.strip()
    if "\x00" in raw:
        raise ValueError("Invalid sample_subdir")
    rel = Path(raw.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("sample_subdir must be a relative path without '..'")
    candidate = (source_dir / rel).resolve()
    if not candidate.is_relative_to(source_dir.resolve()):
        raise ValueError("sample_subdir escapes source_dir")
    return candidate


def _load_generic_config(
    config_path: str | Path | None,
) -> tuple[dict[str, Any], str | None, list[str]]:
    """Load an optional YAML or JSON config file for `GenericFolderImporter`."""
    if config_path is None or not str(config_path).strip():
        return {}, None, []
    path = Path(config_path)
    if not path.is_file():
        raise ValueError(f"Config file not found: {path}")
    raw_text = read_capped_text(path)
    warnings: list[str] = []
    if path.suffix.lower() == ".json":
        loaded = json.loads(raw_text)
    else:
        try:
            loaded = yaml.safe_load(raw_text)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML in {path.name}: {exc}") from exc
    if not isinstance(loaded, dict):
        warnings.append(f"Config '{path.name}' did not parse to a mapping; ignoring contents")
        return {}, raw_text, warnings
    return loaded, raw_text, warnings


def _iter_generic_images(scan_dir: Path) -> list[Path]:
    """Walk `scan_dir` for ingestible image files, skipping dot-dirs and hidden files."""
    if not scan_dir.is_dir():
        return []
    found: list[Path] = []
    for root, dirs, files in os.walk(scan_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        root_path = Path(root)
        for name in sorted(files):
            if name.startswith("."):
                continue
            p = root_path / name
            if p.suffix.lower() in IMAGE_EXTENSIONS:
                found.append(p)
    found.sort(key=lambda p: p.relative_to(scan_dir).as_posix().lower())
    return found


class GenericFolderImporter:
    """Importer for any external trainer's sample folder + optional YAML/JSON/CSV."""

    trainer_id: str = "generic"

    def parse_run(self, source_dir: Path, **options: Any) -> ParsedRun:
        if not source_dir.is_dir():
            raise ValueError(f"Training run folder does not exist: {source_dir}")

        warnings: list[str] = []
        scan_dir = _resolve_sample_subdir(source_dir, options.get("sample_subdir"))
        if not scan_dir.is_dir():
            warnings.append(f"Sample directory not found: {scan_dir.name}")

        custom_regex = options.get("step_regex")
        if custom_regex:
            compiled_patterns = [compile_user_regex(custom_regex)]
        else:
            compiled_patterns = [compile_user_regex(p) for p in _DEFAULT_STEP_PATTERNS]
        timeout_s = float(options.get("regex_timeout_seconds", REGEX_TIMEOUT_SECONDS))
        deadline = time.monotonic() + timeout_s

        cfg_path = options.get("config_path")
        cfg_data, raw_config_text, cfg_warnings = _load_generic_config(cfg_path)
        warnings.extend(cfg_warnings)

        parsed_hyperparams: dict[str, Any] = sanitize_hyperparams(cfg_data)
        manual_hp = options.get("manual_hyperparams")
        if isinstance(manual_hp, dict) and manual_hp:
            parsed_hyperparams.update(sanitize_hyperparams(manual_hp))

        raw_name = options.get("name") or cfg_data.get("name")
        run_name = (
            str(raw_name).strip()
            if isinstance(raw_name, str) and raw_name.strip()
            else source_dir.name
        )

        raw_base_model = (
            options.get("base_model")
            or cfg_data.get("base_model")
            or cfg_data.get("pretrained_model_name_or_path")
            or cfg_data.get("model")
        )
        base_model = sanitize_model_name_or_path(raw_base_model)
        raw_arch = options.get("base_model_arch") or cfg_data.get("base_model_arch") or cfg_data.get("arch")
        base_model_arch = (
            str(raw_arch).strip() if isinstance(raw_arch, str) and raw_arch.strip() else None
        )

        dataset_folders: list[str] = []
        for key in ("train_data_dir", "dataset_dir", "data_dir", "folder_path"):
            val = cfg_data.get(key)
            if isinstance(val, str) and val.strip():
                dataset_folders.append(val.strip())

        image_paths = _iter_generic_images(scan_dir)
        samples_by_step: dict[int, list[Path]] = {}
        unmatched_count = 0
        for img_path in image_paths:
            if not custom_regex and _KOHYA_EPOCH_ONLY_RE.search(img_path.name):
                unmatched_count += 1
                continue
            rel_posix = img_path.relative_to(scan_dir).as_posix()
            targets = (img_path.name, rel_posix) if rel_posix != img_path.name else (img_path.name,)
            step: int | None = None
            for compiled in compiled_patterns:
                for target in targets:
                    step = _extract_step_with_deadline(compiled, target, deadline)
                    if step is not None:
                        break
                if step is not None:
                    break
            if step is None:
                unmatched_count += 1
                continue
            samples_by_step.setdefault(step, []).append(img_path)

        if unmatched_count:
            warnings.append(
                f"Skipped {unmatched_count} image(s) whose filename did not match step_regex"
            )

        loss_series = _load_loss_series(
            source_dir,
            loss_csv_path=options.get("loss_csv_path"),
            loss_csv_text=options.get("loss_csv_text"),
            try_aitoolkit_db=False,
        )
        if loss_series is not None and loss_series.warnings:
            warnings.extend(loss_series.warnings)

        has_loss_points = loss_series is not None and bool(loss_series.points)
        loss_curve = downsample_loss_curve(loss_series.points) if has_loss_points else None
        loss_summary = summarize_loss_series(loss_series) if has_loss_points else None

        checkpoints: list[ParsedCheckpoint] = []
        for step in sorted(samples_by_step):
            loss_mean, lr, metrics_json = checkpoint_loss_stats(loss_series, step)
            step_samples: list[ParsedSample] = []
            for prompt_idx, img_path in enumerate(samples_by_step[step]):
                try:
                    mtime_ns = img_path.stat().st_mtime_ns
                except OSError:
                    mtime_ns = None
                step_samples.append(
                    ParsedSample(
                        step=step,
                        prompt_index=prompt_idx,
                        prompt_text="",
                        seed=None,
                        source_path=img_path,
                        source_filename=img_path.name,
                        source_mtime_ns=mtime_ns,
                        timestamp_ms=None,
                    )
                )
            checkpoints.append(
                ParsedCheckpoint(
                    step=step,
                    epoch=_resolve_epoch_at_step(loss_series, step),
                    filename=None,
                    loss_mean=loss_mean,
                    lr=lr,
                    metrics_json=metrics_json,
                    samples=tuple(step_samples),
                )
            )

        target_steps = opt_int(parsed_hyperparams.get("steps"), allow_negative=False)
        observed_steps = list(samples_by_step)
        if has_loss_points and loss_series is not None:
            observed_steps.append(loss_series.points[-1].step)
        max_observed = max(observed_steps) if observed_steps else 0
        status_inferred = target_steps is not None and target_steps > 0
        if status_inferred and max_observed < target_steps:  # type: ignore[operator]
            status = "stopped"
        else:
            status = "completed"

        config_loaded = (
            bool(cfg_data)
            if (cfg_path is not None and str(cfg_path).strip())
            else bool(manual_hp)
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
            config_loaded=config_loaded,
        )


def get_importer(trainer: str) -> TrainerImporter:
    """Return the `TrainerImporter` instance for `trainer` (`'aitoolkit'` or `'generic'`)."""
    if trainer == "aitoolkit":
        return AIToolkitImporter()
    if trainer == "generic":
        return GenericFolderImporter()
    raise ValueError(
        f"Unsupported trainer {trainer!r}; expected one of {', '.join(VALID_TRAINERS)}"
    )
