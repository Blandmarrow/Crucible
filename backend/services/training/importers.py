"""Facade and registry for external LoRA trainer folder importers.

Re-exports `AIToolkitImporter` (from `aitoolkit_importer.py`),
`GenericFolderImporter` (from `generic_importer.py`), and shared constants/helpers
so existing callers and test patches on `backend.services.training.importers`
keep working unchanged.
"""

from __future__ import annotations

from backend.services.training.aitoolkit_importer import (
    _AITK_SAMPLE_RE,
    _DATASET_KEYS,
    _NETWORK_KEYS,
    _SAMPLE_KEYS,
    _TRAIN_KEYS,
    AIToolkitImporter,
    _extract_aitoolkit_process,
    _extract_aitoolkit_prompts,
    _load_aitoolkit_config,
    _pick_keys,
)
from backend.services.training.generic_importer import (
    _DEFAULT_STEP_PATTERNS,
    _KOHYA_EPOCH_ONLY_RE,
    GenericFolderImporter,
    _extract_step_with_deadline,
    _iter_generic_images,
    _load_generic_config,
    _resolve_sample_subdir,
)
from backend.services.training.loss_parser import (
    load_loss_series as _load_loss_series,
)
from backend.services.training.loss_parser import (
    resolve_epoch_at_step as _resolve_epoch_at_step,
)
from backend.services.training.types import VALID_TRAINERS, TrainerImporter
from backend.utils import REGEX_TIMEOUT_SECONDS

__all__ = [
    "AIToolkitImporter",
    "GenericFolderImporter",
    "REGEX_TIMEOUT_SECONDS",
    "_AITK_SAMPLE_RE",
    "_DATASET_KEYS",
    "_DEFAULT_STEP_PATTERNS",
    "_KOHYA_EPOCH_ONLY_RE",
    "_NETWORK_KEYS",
    "_SAMPLE_KEYS",
    "_TRAIN_KEYS",
    "_extract_aitoolkit_process",
    "_extract_aitoolkit_prompts",
    "_extract_step_with_deadline",
    "_iter_generic_images",
    "_load_aitoolkit_config",
    "_load_generic_config",
    "_load_loss_series",
    "_pick_keys",
    "_resolve_epoch_at_step",
    "_resolve_sample_subdir",
    "get_importer",
]


def get_importer(trainer: str) -> TrainerImporter:
    """Return the `TrainerImporter` instance for `trainer` (`'aitoolkit'` or `'generic'`)."""
    if trainer == "aitoolkit":
        return AIToolkitImporter()
    if trainer == "generic":
        return GenericFolderImporter()
    raise ValueError(
        f"Unsupported trainer {trainer!r}; expected one of {', '.join(VALID_TRAINERS)}"
    )
