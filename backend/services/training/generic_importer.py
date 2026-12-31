"""Generic folder / Kohya / OneTrainer sample folder importer (`GenericFolderImporter`).

Read-only against `source_dir`: zero disk mutations and zero DB writes. Client-
supplied regexes ALWAYS go through `backend.utils.compile_user_regex` +
`backend.utils.regex_sub_deadline` (never stdlib `re`, per CLAUDE.md § Key invariants).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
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
from backend.utils import (
    REGEX_TIMEOUT_SECONDS,
    compile_user_regex,
    regex_sub_deadline,
)

_KOHYA_EPOCH_ONLY_RE = re.compile(r"_e\d{4,9}_\d{2}_\d{8,14}(?:_\d+)?\.", re.IGNORECASE)
_GENERIC_CONFIG_EXTS = frozenset({".yaml", ".yml", ".json"})
_MAX_UNMATCHED_FILENAMES = 10

# Prioritized default step-extraction patterns for GenericFolderImporter (each
# executed through `compile_user_regex` + `regex_sub_deadline`). Checked in
# order so explicit markers (`step_N`, `__N_`, Kohya `_{step}_{idx}_{ts}`,
# OneTrainer `training-sample-{step}-{epoch}-{idx}`) beat a standalone digits
# run, and the bare-digits fallback skips ISO dates and compact timestamps while
# preserving zero-padded 6/8-digit step numbers.
_DEFAULT_STEP_PATTERNS = (
    r"(?i)step[_-]?(\d+)",
    r"__(\d+)_",
    r"_(\d{5,9})_\d{2}_\d{8,14}(?:_\d+)?\.",
    r"(?i)training-sample-(\d+)-\d+-\d+",
    (
        r"(?<![A-Za-z0-9])"
        r"(?!(?:19|20)\d{2}[-_](?:0[1-9]|1[0-2])[-_](?:0[1-9]|[12]\d|3[01])(?![0-9]))"
        r"(?!(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
        r"(?:(?:[01]\d|2[0-3])[0-5]\d[0-5]\d)?(?![0-9]))"
        r"(?<!(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[-_])"
        r"(\d{4,9})(?![A-Za-z0-9])"
    ),
)


def _update_earliest_mtime(earliest: int | None, path: Path | None) -> int | None:
    if path is None:
        return earliest
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return earliest
    return mtime_ns if earliest is None else min(earliest, mtime_ns)


def _resolve_regex_timeout(options: dict[str, Any]) -> float:
    explicit = options.get("regex_timeout_seconds")
    if explicit is not None:
        return float(explicit)
    facade = sys.modules.get("backend.services.training.importers")
    if facade is not None and hasattr(facade, "REGEX_TIMEOUT_SECONDS"):
        return float(facade.REGEX_TIMEOUT_SECONDS)
    return float(REGEX_TIMEOUT_SECONDS)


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
    """Load an optional `.yaml`, `.yml`, or `.json` config file for `GenericFolderImporter`."""
    if config_path is None or not str(config_path).strip():
        return {}, None, []
    path = Path(config_path)
    if not path.is_file():
        raise ValueError(f"Config file not found: {path}")
    suffix = path.suffix.lower()
    if suffix not in _GENERIC_CONFIG_EXTS:
        raise ValueError(
            f"Unsupported config file extension for '{path.name}'; expected .yaml, .yml, or .json"
        )
    raw_text = read_capped_text(path)
    warnings: list[str] = []
    if suffix == ".json":
        try:
            loaded = json.loads(raw_text)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid JSON in {path.name}") from exc
    else:
        try:
            loaded = yaml.safe_load(raw_text)
        except (yaml.YAMLError, RecursionError) as exc:
            raise ValueError(f"Invalid YAML in {path.name}") from exc
    if not isinstance(loaded, dict):
        warnings.append(f"Config '{path.name}' did not parse to a mapping; ignoring contents")
        return {}, None, warnings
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
        deadline = time.monotonic() + _resolve_regex_timeout(options)

        earliest_mtime_ns: int | None = None
        cfg_path = options.get("config_path")
        cfg_data, raw_config_text, cfg_warnings = _load_generic_config(cfg_path)
        warnings.extend(cfg_warnings)
        if cfg_path is not None and str(cfg_path).strip():
            earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, Path(cfg_path))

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
        raw_arch = (
            options.get("base_model_arch")
            or cfg_data.get("base_model_arch")
            or cfg_data.get("arch")
        )
        base_model_arch = (
            str(raw_arch).strip() if isinstance(raw_arch, str) and raw_arch.strip() else None
        )

        dataset_folders: list[str] = []
        for key in ("train_data_dir", "dataset_dir", "data_dir", "folder_path"):
            val = cfg_data.get(key)
            if isinstance(val, str) and val.strip():
                dataset_folders.append(val.strip())

        image_paths = _iter_generic_images(scan_dir)
        samples_by_step: dict[int, list[tuple[Path, str]]] = {}
        unmatched_count = 0
        unmatched_filenames: list[str] = []
        for img_path in image_paths:
            earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, img_path)
            rel_posix = img_path.relative_to(scan_dir).as_posix()
            if not custom_regex and _KOHYA_EPOCH_ONLY_RE.search(img_path.name):
                unmatched_count += 1
                if len(unmatched_filenames) < _MAX_UNMATCHED_FILENAMES:
                    unmatched_filenames.append(rel_posix)
                continue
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
                if len(unmatched_filenames) < _MAX_UNMATCHED_FILENAMES:
                    unmatched_filenames.append(rel_posix)
                continue
            samples_by_step.setdefault(step, []).append((img_path, rel_posix))

        if unmatched_count:
            warnings.append(
                f"Skipped {unmatched_count} image(s) whose filename did not match step_regex"
            )

        loss_csv_path = options.get("loss_csv_path")
        if loss_csv_path is not None and str(loss_csv_path).strip():
            earliest_mtime_ns = _update_earliest_mtime(earliest_mtime_ns, Path(loss_csv_path))

        loss_series = load_loss_series(
            source_dir,
            loss_csv_path=loss_csv_path,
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
            for prompt_idx, (img_path, rel_posix) in enumerate(samples_by_step[step]):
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
                        source_filename=rel_posix,
                        source_mtime_ns=mtime_ns,
                        timestamp_ms=None,
                    )
                )
            checkpoints.append(
                ParsedCheckpoint(
                    step=step,
                    epoch=resolve_epoch_at_step(loss_series, step),
                    filename=None,
                    loss_mean=loss_mean,
                    lr=lr,
                    metrics_json=metrics_json,
                    samples=tuple(step_samples),
                )
            )

        target_steps = opt_int(parsed_hyperparams.get("steps"), allow_negative=False)
        if target_steps is None:
            target_steps = opt_int(parsed_hyperparams.get("max_train_steps"), allow_negative=False)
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
            earliest_file_mtime_ns=earliest_mtime_ns,
            unmatched_sample_filenames=tuple(unmatched_filenames),
        )
