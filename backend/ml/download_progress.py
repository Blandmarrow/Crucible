import asyncio
import json
import logging
import sys
import threading
import time
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

_patch_lock = threading.Lock()


def is_hf_cached(repo_id: str, filename: str) -> bool:
    """Return True if the given file is already in the HuggingFace local cache."""
    try:
        from huggingface_hub import try_to_load_from_cache
        result = try_to_load_from_cache(repo_id, filename)
        return isinstance(result, str)
    except Exception:
        return False


def _sharded_weights_cached(repo_id: str, index_filename: str) -> bool:
    """Return True if `index_filename` and every shard it references are cached locally."""
    if not is_hf_cached(repo_id, index_filename):
        return False
    try:
        from huggingface_hub import try_to_load_from_cache

        idx_path = try_to_load_from_cache(repo_id, index_filename)
        if not isinstance(idx_path, str):
            return False
        data = json.loads(Path(idx_path).read_text(encoding="utf-8"))
        weight_map = data.get("weight_map")
        if not isinstance(weight_map, dict) or not weight_map:
            return False
        shards = sorted(set(weight_map.values()))
        return all(is_hf_cached(repo_id, shard) for shard in shards)
    except Exception:
        return False


def is_hf_weights_cached(repo_id: str, sentinel: str = "config.json") -> bool:
    """Return True only when the repo's model weight file(s) are cached locally.

    Checking only `config.json` treats an interrupted first download as cached (because
    tiny config files arrive first while multi-GB weight files are still downloading).
    When an explicit weight `sentinel` (anything other than `"config.json"`) is provided,
    checks that exact file; otherwise checks `model.safetensors`, all shards in
    `model.safetensors.index.json`, `pytorch_model.bin`, or `pytorch_model.bin.index.json`.
    """
    if sentinel and sentinel != "config.json":
        return is_hf_cached(repo_id, sentinel)
    if is_hf_cached(repo_id, "model.safetensors"):
        return True
    if _sharded_weights_cached(repo_id, "model.safetensors.index.json"):
        return True
    if is_hf_cached(repo_id, "pytorch_model.bin"):
        return True
    if _sharded_weights_cached(repo_id, "pytorch_model.bin.index.json"):
        return True
    return False


# Exclude legacy/duplicate weight formats during cache-warming downloads so repos that
# ship both .safetensors and pytorch_model.bin (e.g. Florence-2, DINOv2, MiniLM) do not
# download ~2x the weight bytes on first run.
_WARM_IGNORE_PATTERNS = ["*.bin", "*.msgpack", "*.h5", "*.ot", "*.tflite", "*.onnx", "flax_model*", "tf_model*"]


def _warm_hf_cache_sync(
    repo_id: str,
    job_id: str | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
    dataset_id: str | None = None,
    allow_patterns: Sequence[str] | None = None,
) -> None:
    try:
        from huggingface_hub import snapshot_download
    except Exception:
        return
    if job_id and loop:
        emit_sync(
            job_id, loop,
            f"Downloading {repo_id} (first run, may take several minutes)...",
            -1.0, dataset_id,
        )
    try:
        dl_kwargs: dict = (
            {"allow_patterns": list(allow_patterns)}
            if allow_patterns is not None
            else {"ignore_patterns": _WARM_IGNORE_PATTERNS}
        )
        with progress_tqdm_patch(job_id, loop, f"Downloading {repo_id}...", dataset_id):
            snapshot_download(repo_id, **dl_kwargs)
    except Exception as e:
        # Best effort: the loader's own from_pretrained still runs and surfaces real
        # errors (gated auth, network failure) with its normal message.
        logger.debug("HF cache warm for %s skipped: %s", repo_id, e)


async def warm_hf_cache(
    repo_id: str,
    *,
    sentinel: str = "config.json",
    allow_patterns: Sequence[str] | None = None,
    job_id: str | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
    dataset_id: str | None = None,
) -> None:
    """Download a HuggingFace repo to local cache on a CPU thread *before* GPU handoff,
    so a multi-minute first-run download does not prematurely evict PyTorch models or a
    local LLM server. No-op when weights are already cached or when huggingface_hub is
    unavailable."""
    if is_hf_weights_cached(repo_id, sentinel):
        return
    _loop = loop or asyncio.get_running_loop()
    await _loop.run_in_executor(
        None, _warm_hf_cache_sync, repo_id, job_id, _loop, dataset_id, allow_patterns,
    )


def emit_sync(
    job_id: str,
    loop: asyncio.AbstractEventLoop,
    message: str,
    percent: float = -1.0,
    dataset_id: str | None = None,
) -> None:
    """Emit a progress SSE event from a synchronous (executor) thread."""
    from backend.workers.progress import broadcaster
    asyncio.run_coroutine_threadsafe(
        broadcaster.emit(job_id, {
            "type": "progress",
            "job_id": job_id,
            "dataset_id": dataset_id,
            "status": "running",
            "message": message,
            "done": 0,
            "total": 0,
            "percent": percent,
        }),
        loop,
    )


def _make_progress_tqdm_class(job_id, loop, base_message, dataset_id):
    """
    Create a tqdm-compatible class that emits SSE download progress.
    Subclasses tqdm.auto.tqdm with disable=True to suppress terminal output
    while forwarding byte counts to the SSE system.
    """
    from tqdm.auto import tqdm as BaseTqdm

    class ProgressTqdm(BaseTqdm):
        def __init__(self, *args, **kwargs):
            self._emit_total = kwargs.get("total")
            self._emit_n = int(kwargs.get("initial", 0))
            self._emit_unit = kwargs.get("unit", "it")
            self._last_emit_t = 0.0
            # disable=True suppresses all terminal output from the base class
            super().__init__(*args, **{**kwargs, "disable": True})

        def update(self, n=1):
            if n is None:
                n = 1
            self._emit_n += n
            now = time.monotonic()
            # throttle: emit at most twice per second
            if now - self._last_emit_t < 0.5:
                return
            self._last_emit_t = now

            if self._emit_total and self._emit_total > 0 and self._emit_unit == "B":
                done_mb = self._emit_n / 1_048_576
                total_mb = self._emit_total / 1_048_576
                pct = min(100.0, (self._emit_n / self._emit_total) * 100.0)
                msg = f"{base_message} ({done_mb:.0f} / {total_mb:.0f} MB)"
            else:
                pct = -1.0
                msg = base_message
            emit_sync(job_id, loop, msg, pct, dataset_id)

    return ProgressTqdm


@contextmanager
def progress_tqdm_patch(job_id, loop, message, dataset_id=None):
    """
    Context manager: temporarily replace huggingface_hub's tqdm with a class
    that emits SSE byte-level download progress events.

    Safe to call even when job_id/loop are None (yields without patching).
    Acquires _patch_lock for the full duration to prevent concurrent patches.
    """
    if not (job_id and loop):
        yield
        return

    # Ensure the module is imported so it appears in sys.modules
    try:
        import huggingface_hub.utils.tqdm  # noqa: F401
    except Exception:
        yield
        return

    tqdm_module = sys.modules.get("huggingface_hub.utils.tqdm")
    if tqdm_module is None:
        yield
        return

    ProgressTqdm = _make_progress_tqdm_class(job_id, loop, message, dataset_id)
    _patch_lock.acquire()
    original = tqdm_module.tqdm
    tqdm_module.tqdm = ProgressTqdm
    try:
        yield
    finally:
        tqdm_module.tqdm = original
        _patch_lock.release()
