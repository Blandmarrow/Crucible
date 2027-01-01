"""Shared types, constants, and importer protocol for M14 training runs.

Leaf module with zero upward imports so `loss_parser.py`, `sidecar.py`,
`importers.py`, `service.py`, and downstream routers/schemas can share one
canonical contract without circular dependencies.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

# On-disk folder under `{dataset.folder_path}` storing imported training samples.
TRAINING_RUNS_DIR = ".training_runs"

# File size caps checked before reading into memory.
MAX_CONFIG_BYTES = 512 * 1024
MAX_CSV_BYTES = 20 * 1024 * 1024

# CLIP cosine memorization default threshold (M14-02).
DEFAULT_MEMORIZATION_THRESHOLD = 0.92

# Loss curve downsampling and checkpoint windowed averaging defaults.
LOSS_CURVE_MAX_POINTS = 160
CHECKPOINT_LOSS_WINDOW = 25

# Wall-time gap cap (seconds) above which step intervals are treated as pauses (T2-1).
PAUSE_GAP_CAP_SEC = 1800.0

# Deterministic cap on auxiliary extra metric keys parsed from loss logs (T2-3).
MAX_EXTRA_METRIC_KEYS = 16

# Canonical checkpoint `metrics_json` keys and prefixes written by CLIP / aesthetic trajectories.
CLIP_METRIC_KEYS: tuple[str, ...] = (
    "clip_nn_mean",
    "clip_nn_max",
    "clip_style_mean",
    "clip_memorization_gap",
    "clip_step0_delta",
    "clip_step_delta",
    "clip_inter_prompt_sim",
    "laion_aesthetic_mean",
    "laion_aesthetic_min",
    "v2_5_aesthetic_mean",
    "v2_5_aesthetic_min",
)
CLIP_METRIC_PREFIXES: tuple[str, ...] = (
    "clip_",
    "laion_aesthetic_",
    "v2_5_aesthetic_",
)
_CLIP_METRIC_KEY_SET: frozenset[str] = frozenset(CLIP_METRIC_KEYS)


def _normalize_metric_key(key: str) -> str:
    """Normalize a metric key for case-, whitespace-, and `/`-insensitive matching."""
    return str(key).strip().lower().replace("/", "_")


def is_clip_metric_key(key: str) -> bool:
    """True when `key` is a CLIP trajectory or aesthetic metric key (case/slash-insensitive)."""
    low = _normalize_metric_key(key)
    return low in _CLIP_METRIC_KEY_SET or any(low.startswith(prefix) for prefix in CLIP_METRIC_PREFIXES)


def merge_loss_metrics(
    existing: Mapping[str, Any] | None,
    parsed_loss: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Return a new checkpoint `metrics_json` preserving CLIP keys and sanitizing loss keys.

    Never mutates `existing` or `parsed_loss`. Existing CLIP/aesthetic keys survive;
    non-CLIP keys are replaced by `parsed_loss` with any hostile CLIP/aesthetic keys stripped.
    """
    merged: dict[str, Any] = {}
    if isinstance(existing, Mapping):
        for k, v in existing.items():
            if is_clip_metric_key(k):
                merged[k] = v
    if isinstance(parsed_loss, Mapping):
        for k, v in parsed_loss.items():
            if not is_clip_metric_key(k):
                merged[k] = v
    return merged or None


def merge_clip_metrics(
    existing: Mapping[str, Any] | None,
    new_clip: Mapping[str, Any] | None,
    *,
    clear_prefixes: Sequence[str] = CLIP_METRIC_PREFIXES,
    clear_keys: Collection[str] = (),
) -> dict[str, Any] | None:
    """Return a new checkpoint `metrics_json` clearing selected prefixes/keys and merging `new_clip`.

    Never mutates `existing` or `new_clip`. Prefix and key matching is case-insensitive
    and normalizes surrounding whitespace and `/` delimiters to `_`.
    """
    norm_prefixes = tuple(_normalize_metric_key(p) for p in clear_prefixes)
    norm_clear_keys = {_normalize_metric_key(k) for k in clear_keys}
    merged: dict[str, Any] = {}
    if isinstance(existing, Mapping):
        for k, v in existing.items():
            low = _normalize_metric_key(k)
            if low in norm_clear_keys or any(low.startswith(p) for p in norm_prefixes):
                continue
            merged[k] = v
    if isinstance(new_clip, Mapping):
        for k, v in new_clip.items():
            merged[k] = v
    return merged or None

# Allowed enum values for training runs.
VALID_TRAINERS = ("aitoolkit", "generic")
VALID_RUN_STATUSES = ("running", "completed", "stopped", "failed", "notes_only")

# SQLite INTEGER / BigInteger signed 64-bit bounds.
SQLITE_INT64_MIN = -(1 << 63)
SQLITE_INT64_MAX = (1 << 63) - 1


@dataclass(frozen=True)
class ParsedSample:
    """One training sample image discovered on disk before copying into Crucible."""

    step: int
    prompt_index: int
    prompt_text: str
    seed: int | None
    source_path: Path
    source_filename: str
    source_mtime_ns: int | None = None
    timestamp_ms: int | None = None


@dataclass(frozen=True)
class ParsedCheckpoint:
    """One training checkpoint step plus its attached samples and loss stats."""

    step: int
    epoch: float | None = None
    filename: str | None = None
    loss_mean: float | None = None
    lr: float | None = None
    metrics_json: dict[str, float] | None = None
    samples: tuple[ParsedSample, ...] = ()


@dataclass(frozen=True)
class LossPoint:
    """One logged training step's loss, learning rate, and optional extra metrics."""

    step: int
    loss: float
    lr: float | None = None
    epoch: float | None = None
    extras: dict[str, float] | None = None
    wall_time: float | None = None


@dataclass(frozen=True)
class LossSeries:
    """Parsed sequence of loss points from AI-Toolkit SQLite or CSV."""

    source: str
    points: tuple[LossPoint, ...]
    metric_keys: tuple[str, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SidecarLink:
    """Verified provenance link resolved from `.crucible-export.json` (M14-01)."""

    export_id: str | None
    dataset_id: str | None
    dataset_name: str | None
    version_id: str | None
    version_name: str | None
    version_dirty: bool | None
    image_set_id: str | None
    image_set_part: str | None
    export_kind: str | None
    image_count: int | None
    stale: bool
    matched_export: bool
    matched_dataset: bool
    sidecar_path: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class ParsedRun:
    """Complete trainer-agnostic parse result for preview, import, or sync."""

    trainer: str
    name: str
    status: str
    base_model: str | None
    base_model_arch: str | None
    parsed_hyperparams: dict[str, Any]
    raw_config_text: str | None
    checkpoints: tuple[ParsedCheckpoint, ...]
    loss_curve: list[dict[str, Any]] | None
    loss_summary: dict[str, Any] | None
    dataset_folders: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    status_inferred: bool = False
    config_loaded: bool = False
    earliest_file_mtime_ns: int | None = None
    unmatched_sample_filenames: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncDiff:
    """Delta summary returned by `sync_run()` after refreshing a run from disk."""

    checkpoints_added: int
    checkpoints_updated: int
    samples_added: int
    samples_updated: int
    loss_steps_total: int | None
    new_samples_need_clip_check: bool
    warnings: tuple[str, ...] = ()
    loss_updated: bool = False


@runtime_checkable
class TrainerImporter(Protocol):
    """Contract implemented by every external trainer folder importer."""

    trainer_id: str

    def parse_run(self, source_dir: Path, **options: Any) -> ParsedRun:
        """Parse an external training run folder without mutating disk or DB."""
        ...
