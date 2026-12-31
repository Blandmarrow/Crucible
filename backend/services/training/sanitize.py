"""Config reading, host-path scrubbing, secret dropping, and JSON normalization.

Leaf helper module for `backend/services/training/` so `parsed_hyperparams_json`
remains safe for downstream LLM analysis (zero host filesystem paths, zero
credentials/tokens) and always JSON-serializable for SQLite storage.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from backend.services.training.types import (
    MAX_CONFIG_BYTES,
    SQLITE_INT64_MAX,
    SQLITE_INT64_MIN,
)

_MODEL_FILE_EXTS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx")
MAX_SANITIZE_DEPTH = 64

_HOST_PATH_KEYS = frozenset({
    "training_folder", "sqlite_db_path", "folder_path", "mask_path",
    "output_dir", "output_folder", "logging_dir", "log_dir", "cache_dir",
    "dataset_dir", "data_dir", "train_data_dir", "reg_data_dir",
    "conditioning_data_dir", "resume", "resume_from_checkpoint", "vae", "vae_path",
})
_MODEL_PATH_KEYS = frozenset({
    "name_or_path", "pretrained_model_name_or_path", "base_model", "model_path", "model",
})

# Matches credential/secret keys while sparing legitimate ML hyperparameters like
# `max_token_length`, `token_warmup_step`, or `num_vectors_per_token`.
_SECRET_KEY_RE = re.compile(
    r"(?:^|[_-])(?:api[_-]?key|auth[_-]?key|private[_-]?key|secret|password|passwd|credentials?)(?:$|[_-])"
    r"|(?:^|[_-])(?:hf|huggingface|hub|wandb|access|auth|bearer|refresh|oauth|personal)[_-]?token(?:$|[_-])"
    r"|(?<!per_)(?:^|[_-])token$",
    re.IGNORECASE,
)


def read_capped_text(path: Path, *, max_bytes: int = MAX_CONFIG_BYTES) -> str:
    """Read UTF-8 text from `path`, enforcing `max_bytes` before loading."""
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(
            f"Config file '{path.name}' exceeds maximum size ({size} > {max_bytes} bytes)"
        )
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Config file '{path.name}' is not valid UTF-8") from exc


def clamp_sqlite_int(val: int, *, allow_negative: bool = False) -> int | None:
    """Return `val` if it fits in a signed 64-bit SQLite INTEGER, else None."""
    lo = SQLITE_INT64_MIN if allow_negative else 0
    if lo <= val <= SQLITE_INT64_MAX:
        return val
    return None


def opt_int(val: Any, *, allow_negative: bool = False) -> int | None:
    """Parse an optional int bounded to SQLite's 64-bit signed integer range."""
    if isinstance(val, bool):
        return None
    parsed: int | None = None
    if isinstance(val, int):
        parsed = val
    elif isinstance(val, str):
        text = val.strip()
        if text:
            if allow_negative and text.startswith("-") and text[1:].isdigit():
                parsed = int(text)
            elif text.isdigit():
                parsed = int(text)
    if parsed is None:
        return None
    return clamp_sqlite_int(parsed, allow_negative=allow_negative)


def is_secret_key(key: str) -> bool:
    """True when `key` looks like an API key, token, secret, or password (snake or camelCase)."""
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    return bool(_SECRET_KEY_RE.search(normalized))


def sanitize_model_name_or_path(raw: Any) -> str | None:
    """Strip host directories from local model paths while preserving HF repo IDs."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None

    lower = cleaned.lower()
    has_drive = len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha()
    looks_local = (
        "\\" in cleaned
        or has_drive
        or cleaned.startswith(("/", "~", "."))
        or cleaned.count("/") > 1
        or lower.endswith(_MODEL_FILE_EXTS)
    )
    if not looks_local:
        return cleaned

    parts = [p for p in re.split(r"[/\\]+", cleaned) if p]
    return parts[-1] if parts else None


def strip_abs_host_path(value: str) -> str:
    """Reduce any string that looks like an absolute host path down to its basename."""
    cleaned = value.strip()
    if not cleaned:
        return value
    lower = cleaned.lower()
    if lower.startswith(("http://", "https://")):
        return value

    has_win_drive = (
        len(cleaned) >= 2
        and cleaned[0].isalpha()
        and cleaned[1] == ":"
        and (len(cleaned) == 2 or cleaned[2] in ("/", "\\"))
    )
    is_unc = cleaned.startswith("\\\\") or (cleaned.startswith("//") and len(cleaned) > 2)
    is_tilde = cleaned.startswith(("~/", "~\\"))
    is_posix_abs = (
        cleaned.startswith("/")
        and len(cleaned) > 1
        and not cleaned.startswith("//")
        and ("/" in cleaned[1:] or "." in cleaned[1:])
    )
    is_file_uri = lower.startswith("file://")

    if not (has_win_drive or is_unc or is_tilde or is_posix_abs or is_file_uri):
        return value

    body = cleaned[7:] if is_file_uri else cleaned
    parts = [p for p in re.split(r"[/\\]+", body) if p]
    if has_win_drive and len(parts) == 1 and parts[0].endswith(":"):
        return ""
    return parts[-1] if parts else ""


def _to_json_safe(value: Any, depth: int, max_depth: int, seen: set[int]) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Path):
        return value.name
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        if depth >= max_depth:
            raise ValueError(f"Configuration exceeds maximum nesting depth ({max_depth})")
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("Configuration contains a circular reference")
        seen.add(obj_id)
        try:
            if isinstance(value, dict):
                return {
                    str(k): _to_json_safe(v, depth + 1, max_depth, seen)
                    for k, v in value.items()
                }
            return [_to_json_safe(item, depth + 1, max_depth, seen) for item in value]
        finally:
            seen.remove(obj_id)
    return str(value)


def to_json_safe(value: Any, *, max_depth: int = MAX_SANITIZE_DEPTH) -> Any:
    """Recursively convert non-JSON YAML/Python types (e.g. `date`, `Path`) to JSON-safe values."""
    return _to_json_safe(value, 0, max_depth, set())


def _sanitize_hyperparams(value: Any, depth: int, max_depth: int, seen: set[int]) -> Any:
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        if depth >= max_depth:
            raise ValueError(f"Hyperparameters exceed maximum nesting depth ({max_depth})")
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("Hyperparameters contain a circular reference")
        seen.add(obj_id)
        try:
            if isinstance(value, dict):
                out: dict[str, Any] = {}
                for key, item in value.items():
                    key_str = str(key)
                    key_lower = key_str.lower()
                    if key_lower in _HOST_PATH_KEYS or is_secret_key(key_str):
                        continue
                    if key_lower in _MODEL_PATH_KEYS and isinstance(item, str):
                        sanitized = sanitize_model_name_or_path(item)
                        if sanitized is not None:
                            out[key_str] = sanitized
                        continue
                    out[key_str] = _sanitize_hyperparams(item, depth + 1, max_depth, seen)
                return out
            return [_sanitize_hyperparams(item, depth + 1, max_depth, seen) for item in value]
        finally:
            seen.remove(obj_id)
    if isinstance(value, str):
        return strip_abs_host_path(value)
    return _to_json_safe(value, depth, max_depth, seen)


def sanitize_hyperparams(value: Any, *, max_depth: int = MAX_SANITIZE_DEPTH) -> Any:
    """Drop host-path and secret keys, strip absolute host path values, and normalize for JSON."""
    return _sanitize_hyperparams(value, 0, max_depth, set())
