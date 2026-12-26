"""
Central device-selection and device-aware utilities for GPU/CPU inference.

Detection priority:
  cuda  — NVIDIA or AMD ROCm (identical torch.cuda.* API on both)
  mps   — Apple Silicon Metal Performance Shaders
  cpu   — fallback

All ML modules import from here. Nothing outside this file should call
torch.cuda.* directly (except torch.cuda.OutOfMemoryError in OOM catch clauses).

**`torch` is imported lazily, inside each function that needs it.** This module is
the only one in the router import chain that touches torch at all
(`routers/captioning.py` → `ml/model_manager.py` → here), so a module-level import
made `from backend.main import app` require a ~2 GB dependency. That is what the
HTTP test harness does, and CI deliberately installs no torch-sized packages — so
importing it here took down collection of the *whole* backend suite. The per-call
cost after the first import is a `sys.modules` dict lookup. Same pattern as the
lazy `cv2` in `technical_scorer` and the lazy `tiktoken` in `utils`.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:  # annotations only — `from __future__ import annotations` defers them
    import torch

_DEVICE: str | None = None

_T = TypeVar("_T")

# ── The GPU thread (PM-035) ─────────────────────────────────────────────────────
#
# Every thread that runs CUDA math gets its own cuBLAS/cuBLASLt/cuDNN handles and a
# cuBLAS workspace (32 MiB on recent cards), and torch frees them only when that
# thread exits. asyncio's default pool has up to 32 threads that live as long as
# the server, and sequential per-image awaits still spread across them — so a
# 625-image scoring run left ~3 GB of VRAM behind after every model had unloaded
# (547 MiB → 3,671 MiB; 643 MiB on one thread). One dedicated thread keeps that
# cost to a single set. CPU-only work stays on the default pool, which stays
# parallel. `backend/tests/test_gpu_executor_guard.py` keeps GPU calls off it.

_GPU_EXECUTOR: ThreadPoolExecutor | None = None
_GPU_EXECUTOR_LOCK = threading.Lock()


def gpu_executor() -> ThreadPoolExecutor:
    """The process-wide single-thread executor that every GPU call runs on.

    Created on first use and never shut down by the app. A `ThreadPoolExecutor` is
    not tied to an event loop, so it outlives the test harness's per-scenario
    `asyncio.run` loops. At exit the interpreter joins its thread as it does the
    default pool's, so a call still running delays exit until it returns. Locked
    so two first calls from different threads cannot build two pools.

    It is one thread on every device. The cost it avoids is CUDA's per-thread
    state, so on a CPU-only or Apple (MPS) install it buys nothing, and there an
    HTTP inference request queues behind a slow CPU inference call it could have
    run beside.
    """
    global _GPU_EXECUTOR
    if _GPU_EXECUTOR is None:
        with _GPU_EXECUTOR_LOCK:
            if _GPU_EXECUTOR is None:
                _GPU_EXECUTOR = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="crucible-gpu"
                )
    return _GPU_EXECUTOR


async def run_on_gpu(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Run `fn(*args, **kwargs)` on the GPU thread and await its result.

    Use it for anything that runs torch on the accelerator: model loads, inference,
    an upscale. Calls queue one behind another, which costs nothing for the job
    queue's one-image-at-a-time loops and makes an HTTP inference request wait for
    at most the call in flight.

    **Never call it, or block on its result, from the GPU thread itself**: the
    thread would wait on a queue only it can drain. A sync function already on the
    GPU thread calls other sync GPU code directly.
    """
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs) if kwargs else fn
    return await loop.run_in_executor(gpu_executor(), call, *(() if kwargs else args))


def _reset_gpu_executor_for_tests(*, wait: bool = True) -> None:
    """Shut the GPU executor down and forget it, so a test starts with a fresh one.

    `wait=False` returns at once even when a call is stuck on the old thread.
    """
    global _GPU_EXECUTOR
    with _GPU_EXECUTOR_LOCK:
        old, _GPU_EXECUTOR = _GPU_EXECUTOR, None
    if old is not None:
        old.shutdown(wait=wait)


def get_device() -> str:
    """Return 'cuda', 'mps', or 'cpu'. Result is cached after first call."""
    import torch

    global _DEVICE
    if _DEVICE is None:
        if torch.cuda.is_available():
            _DEVICE = "cuda"
        elif (
            hasattr(torch.backends, "mps")
            and torch.backends.mps.is_available()
            and torch.backends.mps.is_built()
        ):
            _DEVICE = "mps"
        else:
            _DEVICE = "cpu"
    return _DEVICE


_GET_DEVICE_ORIG = get_device


async def get_device_off_loop() -> str:
    """`get_device()` for a coroutine: the first call imports torch, which would freeze the
    event loop for seconds, so it runs on the GPU thread. Cached afterwards."""
    if _DEVICE is not None and get_device is _GET_DEVICE_ORIG:
        return _DEVICE
    return await asyncio.get_running_loop().run_in_executor(gpu_executor(), get_device)


def is_gpu_available() -> bool:
    """True when get_device() returns 'cuda' or 'mps'."""
    return get_device() in ("cuda", "mps")


def memory_allocated_bytes() -> int:
    """
    Bytes currently allocated on the active accelerator.
      cuda → torch.cuda.memory_allocated()
      mps  → torch.mps.current_allocated_memory() (PyTorch >= 2.0), else 0
      cpu  → 0, and so is a torch-free install (see the try below)
    """
    # Both the import and get_device() sit *inside* the try: on a torch-free
    # install the lazy import raises at **call** time, which every caller's
    # `try: from … import … / except ImportError: lambda: 0` guard is powerless to
    # catch — it guards importing the *function*, which succeeds. A reporter whose
    # documented answer for "no accelerator" is already 0 has no business raising.
    try:
        import torch

        dev = get_device()
        if dev == "cuda":
            return torch.cuda.memory_allocated()
        if dev == "mps" and hasattr(torch.mps, "current_allocated_memory"):
            return torch.mps.current_allocated_memory()
    except Exception:
        pass
    return 0


def memory_reserved_mb() -> int:
    """
    Reserved (cached) VRAM in MiB — used for SSE progress events.
      cuda → torch.cuda.memory_reserved() // 1024 // 1024
      mps  → torch.mps.current_allocated_memory() // 1024 // 1024
             (MPS has no 'reserved' concept; allocated is the best proxy)
      cpu  → 0, and so is a torch-free install (see memory_allocated_bytes)
    """
    try:
        import torch

        dev = get_device()
        if dev == "cuda":
            return torch.cuda.memory_reserved() // (1024 * 1024)
        if dev == "mps" and hasattr(torch.mps, "current_allocated_memory"):
            return torch.mps.current_allocated_memory() // (1024 * 1024)
    except Exception:
        pass
    return 0


def _nvidia_smi_free_mb(device_index: int = 0, device_uuid: str | None = None) -> int | None:
    """Query card-wide dedicated free VRAM in MiB via `nvidia-smi`.

    On Windows WDDM, `torch.cuda.mem_get_info()` includes evictable shared budget and can
    report tens of GiB free while another process (Strata, LM Studio, Ollama, ComfyUI) fills
    dedicated VRAM. Returns None if `nvidia-smi` is absent, fails, or times out.
    """
    import subprocess

    try:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 5.0,
        }
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            kwargs["creationflags"] = create_no_window
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=uuid,memory.free",
                "--format=csv,noheader,nounits",
            ],
            **kwargs,
        )
        if proc.returncode != 0:
            return None
        rows: list[tuple[str, int]] = []
        for raw in proc.stdout.splitlines():
            parts = [p.strip() for p in raw.split(",")]
            if len(parts) < 2:
                continue
            try:
                rows.append((parts[0], int(parts[1])))
            except ValueError:
                continue
        if not rows:
            return None
        if device_uuid:
            target = device_uuid.lower()
            target_prefixed = target if target.startswith("gpu-") else f"gpu-{target}"
            for row_uuid, free_mb in rows:
                low = row_uuid.lower()
                if low == target or low == target_prefixed:
                    return free_mb
        if 0 <= device_index < len(rows):
            return rows[device_index][1]
        return rows[0][1]
    except Exception:
        return None


def mem_free_mb() -> int | None:
    """
    Free VRAM on the active CUDA device in MiB, or None when unavailable.
      cuda (NVIDIA) → min(torch.cuda.mem_get_info(), nvidia-smi memory.free) in MiB,
                      falling back to torch.cuda.mem_get_info() if nvidia-smi is absent
      cuda (ROCm)   → torch.cuda.mem_get_info()[0] // 1024 // 1024
      mps / cpu / torch-free → None
    """
    try:
        import torch

        if get_device() == "cuda":
            free_bytes, _total_bytes = torch.cuda.mem_get_info()
            torch_free_mb = int(free_bytes) // (1024 * 1024)
            # ROCm exposes torch.cuda.* with torch.version.hip set; nvidia-smi is NVIDIA-only.
            if not getattr(getattr(torch, "version", None), "hip", None):
                dev_idx = 0
                dev_uuid: str | None = None
                try:
                    dev_idx = int(torch.cuda.current_device())
                    props = torch.cuda.get_device_properties(dev_idx)
                    raw_uuid = getattr(props, "uuid", None)
                    if raw_uuid is not None:
                        dev_uuid = str(raw_uuid)
                except Exception:
                    pass
                smi_free_mb = _nvidia_smi_free_mb(device_index=dev_idx, device_uuid=dev_uuid)
                if smi_free_mb is not None:
                    return min(torch_free_mb, smi_free_mb)
            return torch_free_mb
    except Exception:
        pass
    return None


def empty_cache() -> None:
    """
    Release cached allocations on the active accelerator.
      cuda → torch.cuda.empty_cache()
      mps  → torch.mps.empty_cache()
      cpu / torch-free → no-op
    """
    try:
        import torch

        dev = get_device()
        if dev == "cuda":
            torch.cuda.empty_cache()
        elif dev == "mps" and hasattr(torch.mps, "empty_cache"):
            torch.mps.empty_cache()
    except Exception:
        pass


@contextlib.contextmanager
def autocast_ctx(dtype: torch.dtype | None = None):
    """
    Context manager for mixed-precision inference.
      cuda/mps → torch.autocast(device_type, dtype=dtype)
      cpu      → torch.autocast('cpu', dtype=torch.bfloat16)
                 (bfloat16 autocast is supported on CPU since PyTorch 1.10)
    Passing dtype=None uses the framework default for the device.
    """
    import torch

    dev = get_device()
    if dev in ("cuda", "mps"):
        kwargs: dict = {}
        if dtype is not None:
            kwargs["dtype"] = dtype
        with torch.autocast(dev, **kwargs):
            yield
    else:
        with torch.autocast("cpu", dtype=torch.bfloat16):
            yield


def safe_dtype_for_device(requested: torch.dtype) -> torch.dtype:
    """
    Return a dtype that is safe to use explicitly on the current device.
      cuda → pass-through (any dtype)
      mps  → pass-through (bfloat16 and float16 both supported on MPS >= PyTorch 2.0)
      cpu  → torch.float32 (explicit half-precision without autocast has no benefit on CPU)
    """
    import torch

    dev = get_device()
    if dev == "cpu" and requested in (torch.float16, torch.bfloat16):
        return torch.float32
    return requested


def is_oom_error(exc: BaseException) -> bool:
    """
    Return True when the exception represents a GPU out-of-memory condition.

    NVIDIA/ROCm raise torch.cuda.OutOfMemoryError (a subclass of RuntimeError).
    MPS raises a plain RuntimeError with 'out of memory' in the message.

    Recommended catch pattern:
        except (torch.cuda.OutOfMemoryError, RuntimeError) as _e:
            if not device.is_oom_error(_e):
                raise
            device.empty_cache()
            raise RuntimeError("GPU out of memory during ...")
    """
    import torch

    return isinstance(exc, torch.cuda.OutOfMemoryError) or (
        isinstance(exc, RuntimeError) and "out of memory" in str(exc).lower()
    )
