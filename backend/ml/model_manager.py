import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Iterator
from typing import Any

from backend.ml import device as _device

logger = logging.getLogger(__name__)


def _release_to_cpu(model: Any) -> None:
    """Move a registry entry's weights off the accelerator before it is dropped.

    Several loaders store `ModelEntry.model` as a **dict** of tenants —
    `aesthetic`'s `{"clip", "mlp", "preprocess"}`, `nsfw`'s `{"model",
    "processor", "nsfw_idx"}`, and `sam2`'s, whose `sam2_model` tenant is the
    network inside the (non-module) predictor and which Grounding DINO joins on
    first use — so a bare `entry.model.cpu()` raises `AttributeError` on the
    dict, and under the surrounding `except Exception: pass` leaves several GB
    resident. Freeing then rests entirely on the last reference dying before
    `_device.empty_cache()` runs, which no unload can guarantee: the scoring job
    binds a second reference to `aesthetic`'s dict and still holds it while its
    own `finally` runs the auto-unload, so the weights outlived the cache flush
    and the process kept ~3.5 GB until exit.

    Walking the dict's values is the fix that does not depend on refcounts. Each
    tenant is tried independently, because a dict entry mixes weights with things
    that have no `.cpu()` — `preprocess` is a transform, `nsfw_idx` an int — and
    one of those must not stop the real weights from moving.
    """
    tenants = list(model.values()) if isinstance(model, dict) else [model]
    for obj in tenants:
        try:
            obj.cpu()
        except Exception:
            pass


def _release_entries_sync(entries: list["ModelEntry"]) -> None:
    """Move each victim's weights to CPU and flush the accelerator cache.

    Runs on `device.run_on_gpu` (never asyncio's default pool or the event loop, PM-035)
    so CUDA weight frees stay on the single GPU thread and never block FastAPI requests.
    """
    for entry in entries:
        _release_to_cpu(entry.model)
        del entry.model
        del entry.processor
    if entries:
        _device.empty_cache()


# Models that require the full GPU card (never share VRAM with a shrunk local Strata).
EXCLUSIVE_MODEL_IDS = frozenset({"joycaption_alpha", "joycaption_beta", "sam3"})


class ModelInUseError(RuntimeError):
    """An unload refused because something holds a lease on the model.

    `main.py` maps it to a 409: the request was well-formed, and the same unload
    succeeds once the job holding the model finishes."""

    def __init__(self, model_id: str) -> None:
        super().__init__(
            f"{model_id} is in use by a running job; try again when it finishes."
        )
        self.model_id = model_id


class ModelEntry:
    def __init__(
        self,
        model: Any,
        processor: Any,
        vram_mb: int,
        *,
        exclusive_reason: str | None = None,
    ) -> None:
        self.model = model
        self.processor = processor
        self.vram_mb = vram_mb
        self.last_used = time.time()
        # Counted, not a flag: two holders (a job and an HTTP request, or two
        # nested scopes) must not have the first release clear the second's hold.
        # Written only through `ModelManager.lease` (or its two halves,
        # `_acquire_locked`/`_release_lease`), under `_sync_lock`.
        self.leases = 0
        # Set once the entry leaves the registry (unload or LRU eviction). An
        # entry handed out by a loader can be evicted by an executor thread before
        # its caller leases it; `lease` refuses a released entry so that race
        # fails once, loudly, instead of every later image failing on missing
        # weights.
        self.released = False
        # When set (for EXCLUSIVE_MODEL_IDS or any model whose load forced local
        # Strata to UNLOADED), holding a lease also holds an exclusive GPU claim
        # in `services/llm_server.py` so Analyst chat fails fast with HTTP 409.
        self.exclusive_reason: str | None = exclusive_reason
        self._exclusive_hold_token: int | None = None

    @property
    def in_use(self) -> bool:
        return self.leases > 0


class ModelManager:
    def __init__(self, max_vram_mb: int | None = None) -> None:
        if max_vram_mb is None:
            from backend.config import settings

            max_vram_mb = settings.max_vram_mb
        self._registry: dict[str, ModelEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()
        # threading.Lock: asyncio.Lock is not usable inside executor threads. Loads now run
        # on the single GPU thread (`device.run_on_gpu`), but this lock still guards the
        # registry against the event-loop thread (lease/unload/evict_all).
        self._sync_lock = threading.Lock()
        # Ref-counted model ids pinned across a multi-image job (e.g. `upscaler_gpu_scope`),
        # preventing `unload`/`evict_all`/`_select_lru_victims` from evicting between images.
        self._pinned_models: dict[str, int] = {}
        # Strong refs to background restore tasks scheduled from the GPU thread after a cancel.
        self._bg_tasks: set[asyncio.Task] = set()
        self.max_vram_mb = max_vram_mb

    def _get_lock(self, model_id: str) -> asyncio.Lock:
        if model_id not in self._locks:
            self._locks[model_id] = asyncio.Lock()
        return self._locks[model_id]

    def _used_vram(self) -> int:
        return sum(e.vram_mb for e in self._registry.values())

    def _pin_model(self, model_id: str) -> None:
        with self._sync_lock:
            self._pinned_models[model_id] = self._pinned_models.get(model_id, 0) + 1

    def _unpin_model(self, model_id: str) -> None:
        with self._sync_lock:
            count = self._pinned_models.get(model_id, 0) - 1
            if count > 0:
                self._pinned_models[model_id] = count
            else:
                self._pinned_models.pop(model_id, None)

    def _is_busy_locked(self, model_id: str, entry: ModelEntry) -> bool:
        return entry.in_use or self._pinned_models.get(model_id, 0) > 0

    def has_resident_models(self) -> bool:
        """True if any model is currently in the registry (resident or leased)."""
        with self._sync_lock:
            return bool(self._registry)

    def _display_name(self, model_id: str) -> str:
        for m in self.list_models():
            if m["id"] == model_id:
                return str(m["name"])
        if model_id == "sam2:gdino":
            return "Grounding DINO (SAM2)"
        if model_id.startswith("upscale:"):
            return "Upscaler"
        return model_id

    def _select_lru_victims(self, needed_mb: int) -> list[ModelEntry]:
        """Choose and detach LRU victims under `_sync_lock`.

        If every resident entry is leased or pinned (`candidates` empties while still over
        `max_vram_mb`), eviction stops best-effort and lets the load proceed so an
        over-budget ceiling never deadlocks small requests.
        """
        victims: list[ModelEntry] = []
        with self._sync_lock:
            candidates = [
                (mid, entry) for mid, entry in self._registry.items()
                if not self._is_busy_locked(mid, entry)
            ]
            candidates.sort(key=lambda x: x[1].last_used)
            # keep evicting until we have enough headroom or run out of candidates
            while self._used_vram() + needed_mb > self.max_vram_mb and candidates:
                mid, entry = candidates.pop(0)
                logger.info("Evicting model %s from VRAM", mid)
                entry.released = True
                del self._registry[mid]
                self._locks.pop(mid, None)
                victims.append(entry)
        return victims

    def _evict_lru(self, needed_mb: int) -> None:
        """Sync LRU eviction — safe only on the GPU thread (e.g. `_ensure_upscaler_loaded`)
        or in sync unit tests. Async loaders use `_evict_lru_async` instead."""
        victims = self._select_lru_victims(needed_mb)
        _release_entries_sync(victims)

    async def _evict_lru_async(self, needed_mb: int) -> None:
        """Async LRU eviction: detaches under `_sync_lock` and frees weights on `run_on_gpu`."""
        victims = self._select_lru_victims(needed_mb)
        if victims:
            await _device.run_on_gpu(_release_entries_sync, victims)

    async def _prepare_for_load(
        self, model_id: str, needed_mb: int, *, exclusive: bool = False
    ) -> str | None:
        """Async pre-load hook run on the event loop after HF weight downloads and before
        `run_on_gpu` allocates VRAM.

        1. Evicts idle PyTorch models on the GPU thread if `needed_mb` exceeds `max_vram_mb`.
        2. Coordinates local LLM VRAM handoff (`llm_server.prepare_gpu_for_pytorch`).
        Returns an `exclusive_reason` label if this model should hold an exclusive GPU claim
        while leased (`exclusive` models or any load that forced Strata to `UNLOADED`).
        """
        await self._evict_lru_async(needed_mb)
        from backend.services import llm_server

        label = self._display_name(model_id)
        with self._sync_lock:
            used_mb = self._used_vram()
        _notes, forced_unload = await llm_server.prepare_gpu_for_pytorch(
            needed_mb, used_pytorch_mb=used_mb, exclusive=exclusive, reason=label,
        )
        return label if (exclusive or forced_unload) else None

    async def _restore_llm_if_idle(self) -> None:
        if self.has_resident_models():
            return
        from backend.services import llm_server

        await llm_server.restore_strata_vram_if_idle()

    def _schedule_restore_llm_if_idle(self, loop: asyncio.AbstractEventLoop) -> None:
        """Schedule `_restore_llm_if_idle()` on `loop` from a worker thread."""
        if loop.is_closed():
            return

        async def _safe_restore() -> None:
            try:
                await self._restore_llm_if_idle()
            except Exception:
                logger.debug("Deferred Strata VRAM restore failed", exc_info=True)

        def _spawn() -> None:
            task = asyncio.ensure_future(_safe_restore())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

        try:
            loop.call_soon_threadsafe(_spawn)
        except RuntimeError:
            pass

    async def prepare_upscaler(self, model_path: str) -> str | None:
        """Async pre-load hook for spandrel upscalers (called before `run_on_gpu`).
        Returns an exclusive GPU reason label if local Strata was forced `UNLOADED`."""
        model_id = f"upscale:{model_path}"
        if self.is_loaded(model_id):
            with self._sync_lock:
                entry = self._registry.get(model_id)
                if entry is not None and entry.exclusive_reason:
                    return entry.exclusive_reason
            from backend.services import llm_server

            if llm_server.server_was_unloaded():
                return self._display_name(model_id)
            return None
        return await self._prepare_for_load(model_id, 3000)

    @contextlib.asynccontextmanager
    async def upscaler_gpu_scope(self, model_path: str):
        """Coordinate GPU handoff, job-long GPU claim/pin, exclusive-GPU 409 hold, and
        idle Strata restoration around an upscaler run (`batch_upscale` or `crop_upscale`)."""
        from backend.services import llm_server

        model_id = f"upscale:{model_path}"
        gpu_claim = llm_server.acquire_gpu_claim("Upscaler")
        self._pin_model(model_id)
        exclusive_reason: str | None = None
        token: int | None = None
        try:
            exclusive_reason = await self.prepare_upscaler(model_path)
            token = llm_server.acquire_exclusive_hold(exclusive_reason) if exclusive_reason else None
            yield
        finally:
            if exclusive_reason:
                with self._sync_lock:
                    entry = self._registry.get(model_id)
                    if entry is not None and entry.exclusive_reason is None:
                        entry.exclusive_reason = exclusive_reason
            llm_server.release_exclusive_hold(token)
            self._unpin_model(model_id)
            llm_server.release_gpu_claim(gpu_claim)
            try:
                await asyncio.shield(self._restore_llm_if_idle())
            except BaseException:
                pass

    async def prepare_sam2_gdino(
        self,
        entry: ModelEntry,
        *,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> None:
        """Async pre-load hook for Grounding DINO (~700 MB), lazily added to `sam2`.
        Warms HF cache when `job_id` is set and promotes `entry` to hold an exclusive GPU
        claim if loading GDINO forced local Strata to `UNLOADED`."""
        if isinstance(entry.model, dict) and entry.model.get("gdino_model") is not None:
            return
        if job_id:
            from backend.ml.download_progress import warm_hf_cache

            await warm_hf_cache(
                "IDEA-Research/grounding-dino-tiny", job_id=job_id, loop=loop, dataset_id=dataset_id,
            )
        reason = await self._prepare_for_load("sam2:gdino", 700)
        if reason:
            from backend.services import llm_server

            with self._sync_lock:
                entry.exclusive_reason = reason
                if entry.leases > 0 and entry._exclusive_hold_token is None:
                    entry._exclusive_hold_token = llm_server.acquire_exclusive_hold(reason)

    @contextlib.contextmanager
    def lease(self, entry: ModelEntry) -> Iterator[ModelEntry]:
        """Hold `entry` resident for the duration of the block.

        While any lease is held, `unload` raises `ModelInUseError`, `evict_all`
        skips the entry and `_evict_lru` never picks it. Take it immediately after
        the `load_*` call that returned the entry — with no `await` in between —
        and hold it for as long as anything reads `entry.model`: a job that loads
        once and loops holds it for the whole loop.

        Raises `RuntimeError` for an entry that has already left the registry (an
        executor thread's `_evict_lru` can evict between a loader's return and
        this call); the caller fails once, up front, rather than on every image.

        A hard `task.cancel()` (only `JobQueue.stop()` issues one) can end an
        `await run_in_executor` while its thread is still running inference, so
        the lease exits before the thread does. That is harmless: `.cpu()` swaps
        `param.data`, so the thread's own references stay valid, and the process
        is exiting. A user cancel is cooperative and lands between awaits, never
        under one.
        """
        with self._sync_lock:
            self._acquire_locked(entry)
        try:
            yield entry
        finally:
            self._release_lease(entry)

    def _acquire_locked(self, entry: ModelEntry) -> None:
        """Take a lease on `entry`; the caller must already hold `_sync_lock`.

        For an executor-thread loader that looks an entry up (or inserts it) under
        `_sync_lock` and has to lease it before the lock drops — `lease` takes the
        lock itself, and a `threading.Lock` is not reentrant. Pair every call with
        `_release_lease` in a `finally`; `upscaler._ensure_upscaler_loaded` is the
        one user.
        """
        if entry.released:
            raise RuntimeError(
                "The model was unloaded before it could be used; run it again."
            )
        if entry.leases == 0 and entry.exclusive_reason:
            from backend.services import llm_server

            entry._exclusive_hold_token = llm_server.acquire_exclusive_hold(entry.exclusive_reason)
        entry.leases += 1

    def _release_lease(self, entry: ModelEntry) -> None:
        """Release one lease taken by `lease` or `_acquire_locked`."""
        token: int | None = None
        with self._sync_lock:
            entry.leases -= 1
            entry.last_used = time.time()
            if entry.leases <= 0 and entry._exclusive_hold_token is not None:
                token = entry._exclusive_hold_token
                entry._exclusive_hold_token = None
        if token is not None:
            from backend.services import llm_server

            llm_server.release_exclusive_hold(token)

    def leased_ids(self) -> list[str]:
        """Registry ids that something currently holds a lease or scope pin on."""
        with self._sync_lock:
            return sorted(mid for mid, e in self._registry.items() if self._is_busy_locked(mid, e))

    def is_loaded(self, model_id: str) -> bool:
        """Whether `model_id` is resident now. A snapshot: a loader or an eviction may
        change it at the next `await`."""
        with self._sync_lock:
            return model_id in self._registry

    async def get(self, model_id: str) -> ModelEntry:
        if model_id in self._registry:
            entry = self._registry[model_id]
            entry.last_used = time.time()
            return entry
        raise KeyError(f"Model {model_id} not registered or loaded")

    async def _run_loader(
        self,
        model_id: str,
        needed_mb: int,
        sync_fn,
        *args,
        hf_repo: str | None = None,
        hf_sentinel: str = "config.json",
        hf_allow_patterns: list[str] | tuple[str, ...] | None = None,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        """Common async load path: warm HF cache (when `job_id` is set), claim the GPU
        before the pre-load VRAM/LLM handoff so concurrent chats cannot expand a shrunk
        Strata mid-load, hold any exclusive GPU claim across `run_on_gpu`, and release
        holds + discard weights cleanly even if the awaiting task is cancelled (waiting
        until the GPU thread actually exits when cancelled mid-load)."""
        if hf_repo and job_id:
            from backend.ml.download_progress import warm_hf_cache

            await warm_hf_cache(
                hf_repo,
                sentinel=hf_sentinel,
                allow_patterns=hf_allow_patterns,
                job_id=job_id,
                loop=loop,
                dataset_id=dataset_id,
            )
        from backend.services import llm_server

        label = self._display_name(model_id)
        is_exclusive = model_id in EXCLUSIVE_MODEL_IDS
        gpu_claim = llm_server.acquire_gpu_claim(label)
        load_hold: int | None = llm_server.acquire_exclusive_hold(label) if is_exclusive else None
        try:
            exclusive_reason = await self._prepare_for_load(
                model_id, needed_mb, exclusive=is_exclusive,
            )
        except BaseException:
            llm_server.release_exclusive_hold(load_hold)
            llm_server.release_gpu_claim(gpu_claim)
            try:
                await asyncio.shield(self._restore_llm_if_idle())
            except BaseException:
                pass
            raise
        if exclusive_reason and load_hold is None:
            load_hold = llm_server.acquire_exclusive_hold(exclusive_reason)

        # Shared handoff state between the event loop (which may cancel the await) and
        # the single GPU thread (which cannot be interrupted once `sync_fn` starts).
        state_lock = threading.Lock()
        state: dict[str, Any] = {
            "started": False,
            "thread_done": False,
            "cancelled": False,
            "holds_released": False,
            "entry": None,
        }
        running_loop = asyncio.get_running_loop()

        def _release_holds_once() -> bool:
            with state_lock:
                if state["holds_released"]:
                    return False
                state["holds_released"] = True
            llm_server.release_exclusive_hold(load_hold)
            llm_server.release_gpu_claim(gpu_claim)
            return True

        def _wrapped_sync():
            with state_lock:
                if state["cancelled"]:
                    state["thread_done"] = True
                    return None
                state["started"] = True
            loaded = None
            try:
                loaded = sync_fn(*args)
                with state_lock:
                    if state["cancelled"]:
                        discard = True
                    else:
                        state["entry"] = loaded
                        discard = False
                if discard and loaded is not None:
                    _release_entries_sync([loaded])
                    return None
                return loaded
            finally:
                should_cleanup = False
                with state_lock:
                    state["thread_done"] = True
                    if state["cancelled"] and not state["holds_released"]:
                        should_cleanup = True
                if should_cleanup:
                    _release_holds_once()
                    self._schedule_restore_llm_if_idle(running_loop)

        try:
            entry = await _device.run_on_gpu(_wrapped_sync)
        except BaseException:
            with state_lock:
                state["cancelled"] = True
                started = state["started"]
                done = state["thread_done"]
                orphan_entry = state["entry"] if done else None
                state["entry"] = None
            if not started or done:
                _release_holds_once()
                if orphan_entry is not None:
                    try:
                        await asyncio.shield(_device.run_on_gpu(_release_entries_sync, [orphan_entry]))
                    except BaseException:
                        pass
                try:
                    await asyncio.shield(self._restore_llm_if_idle())
                except BaseException:
                    pass
            raise
        if exclusive_reason and entry.exclusive_reason is None:
            entry.exclusive_reason = exclusive_reason
        with self._sync_lock:
            self._registry[model_id] = entry
        # Released right after registering (so `has_resident_models()` is already True;
        # callers take `model_manager.lease(entry)` with no `await` in between, which
        # acquires the lease's own exclusive hold).
        _release_holds_once()
        return entry

    async def load_florence2(
        self,
        variant: str = "large",
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = f"florence2_{variant}"
        repo_map = {
            "large": "microsoft/Florence-2-large",
            "promptgen": "MiaoshouAI/Florence-2-large-PromptGen-v2.0",
        }
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry

            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 5500, self._load_florence2_sync,
                model_id, variant, job_id, _loop, dataset_id,
                hf_repo=repo_map.get(variant, repo_map["large"]),
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_florence2_sync(
        self,
        model_id: str,
        variant: str,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        import torch
        from transformers import AutoModelForCausalLM, AutoProcessor
        from backend.ml.download_progress import emit_sync, is_hf_cached, progress_tqdm_patch

        MODEL_MAP = {
            "large": "microsoft/Florence-2-large",
            "promptgen": "MiaoshouAI/Florence-2-large-PromptGen-v2.0",
        }
        model_name = MODEL_MAP.get(variant, MODEL_MAP["large"])
        logger.info("Loading %s...", model_name)

        if job_id and loop:
            needs_download = not is_hf_cached(model_name, "config.json")
            msg = (
                f"Downloading {model_name} (first run, may take several minutes)..."
                if needs_download else f"Loading {model_name} into VRAM..."
            )
            emit_sync(job_id, loop, msg, -1.0, dataset_id)

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        _fl_dtype = _device.safe_dtype_for_device(torch.bfloat16)
        # `attn_implementation="eager"`: left unset, newer transformers (seen on
        # 4.57) probes `_supports_sdpa` during the load, which Florence-2's remote
        # code reads off a sub-model its `__init__` has not built yet, so every
        # load raised AttributeError. Naming the implementation skips the probe.
        load_kwargs: dict = {
            "torch_dtype": _fl_dtype, "trust_remote_code": True, "attn_implementation": "eager",
        }

        processor = None
        model = None
        try:
            with progress_tqdm_patch(job_id, loop, f"Downloading {model_name}...", dataset_id):
                processor = AutoProcessor.from_pretrained(model_name, trust_remote_code=True)
                if variant == "promptgen":
                    # PromptGen v2's DaViT vision encoder doesn't implement _initialize_weights.
                    # Newer transformers always calls _initialize_missing_keys after loading,
                    # which hits this missing method. Patch it out for the duration of the load.
                    import transformers.modeling_utils as _mu
                    _orig = _mu.PreTrainedModel._initialize_missing_keys
                    def _safe_init_missing(self, *a, **kw):
                        try:
                            _orig(self, *a, **kw)
                        except AttributeError:
                            pass
                    _mu.PreTrainedModel._initialize_missing_keys = _safe_init_missing
                    try:
                        model = AutoModelForCausalLM.from_pretrained(model_name, **load_kwargs)
                    finally:
                        _mu.PreTrainedModel._initialize_missing_keys = _orig
                    # transformers >= 4.50: PreTrainedModel no longer inherits GenerationMixin.
                    # The PromptGen v2 model code doesn't explicitly inherit it either, so
                    # .generate() is missing on the language_model sub-component. Inject it.
                    # Also ensure generation_config is not None, which GenerationMixin.generate()
                    # dereferences unconditionally via _prepare_generation_config.
                    from transformers import GenerationMixin, GenerationConfig
                    lang_cls = type(model.language_model)
                    if not issubclass(lang_cls, GenerationMixin):
                        lang_cls.__bases__ = lang_cls.__bases__ + (GenerationMixin,)
                    if getattr(model.language_model, "generation_config", None) is None:
                        model.language_model.generation_config = GenerationConfig.from_model_config(
                            model.language_model.config
                        )
                else:
                    model = AutoModelForCausalLM.from_pretrained(model_name, **load_kwargs)
            if job_id and loop:
                emit_sync(job_id, loop, f"Loading {model_name} into VRAM...", -1.0, dataset_id)
            model = model.to(_device.get_device())
            model.eval()
        except Exception:
            if model is not None:
                try:
                    model.cpu()
                except Exception:
                    pass
            del model, processor
            _device.empty_cache()
            raise

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(5500, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry(model, processor, vram_mb=vram_used)

    async def load_paligemma2(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "paligemma2"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry

            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 6000, self._load_paligemma2_sync,
                job_id, _loop, dataset_id,
                hf_repo="google/paligemma2-3b-pt-448",
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_paligemma2_sync(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        import torch
        from transformers import AutoProcessor, PaliGemmaForConditionalGeneration
        from backend.ml.download_progress import emit_sync, is_hf_cached, progress_tqdm_patch

        # PaliGemma-2 is a gated repo and needs a HuggingFace token. It is not passed here:
        # like the other nine hub loaders in this codebase, it relies on the ambient HF_TOKEN
        # environment variable, which services/secrets_service.py::sync_env writes from the
        # .env chain at import and from the DB at startup and on every Settings -> API Keys
        # save. Passing token= as well would mean the DB->runtime path had to be correct in
        # two mechanisms, only one of which the other loaders exercise.
        model_name = "google/paligemma2-3b-pt-448"
        logger.info("Loading %s...", model_name)

        if job_id and loop:
            needs_download = not is_hf_cached(model_name, "config.json")
            msg = (
                f"Downloading {model_name} (first run, may take several minutes)..."
                if needs_download else f"Loading {model_name} into VRAM..."
            )
            emit_sync(job_id, loop, msg, -1.0, dataset_id)

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        _pg_dtype = _device.safe_dtype_for_device(torch.bfloat16)
        _active_device = _device.get_device()

        # device_map="cuda" is a HuggingFace/accelerate shorthand that places all
        # layers on CUDA device 0. It does not work on MPS or CPU — load without
        # it on those backends and move the model manually after from_pretrained.
        if _active_device == "cuda":
            kwargs: dict = {"torch_dtype": _pg_dtype, "device_map": "cuda"}
        else:
            kwargs = {"torch_dtype": _pg_dtype}

        processor = None
        model = None
        try:
            with progress_tqdm_patch(job_id, loop, f"Downloading {model_name}...", dataset_id):
                processor = AutoProcessor.from_pretrained(model_name)
                model = PaliGemmaForConditionalGeneration.from_pretrained(model_name, **kwargs)
            if _active_device != "cuda":
                model = model.to(_active_device)
            if job_id and loop:
                emit_sync(job_id, loop, f"Loading {model_name} into VRAM...", -1.0, dataset_id)
            model.eval()
        except Exception:
            if model is not None:
                try:
                    model.cpu()
                except Exception:
                    pass
            del model, processor
            _device.empty_cache()
            raise

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(6000, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry(model, processor, vram_mb=vram_used)

    async def load_joycaption(
        self,
        variant: str = "alpha",
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = f"joycaption_{variant}"
        repo_map = {
            "alpha": "fancyfeast/llama-joycaption-alpha-two-hf-llava",
            "beta": "fancyfeast/llama-joycaption-beta-one-hf-llava",
        }
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry

            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 17000, self._load_joycaption_sync,
                model_id, variant, job_id, _loop, dataset_id,
                hf_repo=repo_map.get(variant, repo_map["alpha"]),
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_joycaption_sync(
        self,
        model_id: str,
        variant: str,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        import torch
        from transformers import AutoProcessor, LlavaForConditionalGeneration
        from backend.ml.download_progress import emit_sync, is_hf_cached, progress_tqdm_patch

        MODEL_MAP = {
            "alpha": "fancyfeast/llama-joycaption-alpha-two-hf-llava",
            "beta": "fancyfeast/llama-joycaption-beta-one-hf-llava",
        }
        model_name = MODEL_MAP.get(variant, MODEL_MAP["alpha"])
        logger.info("Loading %s...", model_name)

        if job_id and loop:
            needs_download = not is_hf_cached(model_name, "config.json")
            msg = (
                f"Downloading {model_name} (first run, may take several minutes)..."
                if needs_download else f"Loading {model_name} into VRAM..."
            )
            emit_sync(job_id, loop, msg, -1.0, dataset_id)

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        _jc_dtype = _device.safe_dtype_for_device(torch.bfloat16)
        _active_device = _device.get_device()

        if _active_device == "cuda":
            kwargs: dict = {"torch_dtype": _jc_dtype, "device_map": "cuda"}
        else:
            kwargs = {"torch_dtype": _jc_dtype}

        processor = None
        model = None
        try:
            with progress_tqdm_patch(job_id, loop, f"Downloading {model_name}...", dataset_id):
                processor = AutoProcessor.from_pretrained(model_name)
                model = LlavaForConditionalGeneration.from_pretrained(model_name, **kwargs)
            if _active_device != "cuda":
                model = model.to(_active_device)
            if job_id and loop:
                emit_sync(job_id, loop, f"Loading {model_name} into VRAM...", -1.0, dataset_id)
            model.eval()
        except Exception:
            if model is not None:
                try:
                    model.cpu()
                except Exception:
                    pass
            del model, processor
            _device.empty_cache()
            raise

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(17000, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry(model, processor, vram_mb=vram_used)

    async def load_aesthetic(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "aesthetic"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 3500, self._load_aesthetic_sync,
                job_id, _loop, dataset_id,
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_aesthetic_sync(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        import torch
        from backend.config import settings
        from backend.ml.aesthetic_scorer import AestheticMLP, build_clip_vit_l14, download_weights

        logger.info("Loading aesthetic predictor...")

        # LAION's sac+logos+ava1-l14-linearMSE MLP head. The filename used to read
        # "aesthetic_predictor_v2_5.pth", which names a different model entirely —
        # Aesthetic Predictor V2.5 is a SigLIP-based predictor, and its own head
        # checkpoint really is called that. The two never collided in practice:
        # `_load_aesthetic_v2_5_sync` gets its head via torch.hub, so it lands in
        # the torch hub cache and never in `models_cache_dir`.
        weights_path = settings.models_cache_dir / "laion_aesthetic_sac_logos_ava1_l14.pth"

        if job_id and loop:
            from backend.ml.download_progress import emit_sync, is_hf_cached
            # open_clip CLIP backbone (~800 MB from OpenAI CDN) downloads separately;
            # check aesthetic weights as proxy for overall first-run status.
            weights_cached = weights_path.exists()
            clip_cached = is_hf_cached("openai/clip-vit-large-patch14", "config.json")
            if not weights_cached or not clip_cached:
                emit_sync(job_id, loop, "Downloading aesthetic predictor model (first run)...", -1.0, dataset_id)
            else:
                emit_sync(job_id, loop, "Loading aesthetic predictor into VRAM...", -1.0, dataset_id)

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        clip_model = None
        mlp = None
        try:
            clip_model, preprocess = build_clip_vit_l14()
            clip_model = clip_model.to(_device.get_device()).eval()

            if not weights_path.exists():
                if job_id and loop:
                    from backend.ml.download_progress import emit_sync
                    emit_sync(job_id, loop, "Downloading aesthetic predictor weights...", -1.0, dataset_id)
                download_weights(weights_path)

            if job_id and loop:
                from backend.ml.download_progress import emit_sync
                emit_sync(job_id, loop, "Loading aesthetic predictor into VRAM...", -1.0, dataset_id)

            mlp = AestheticMLP(768)
            mlp.load_state_dict(torch.load(weights_path, map_location="cpu"))
            mlp = mlp.to(_device.get_device()).eval()
        except Exception:
            for m in (clip_model, mlp):
                if m is not None:
                    try:
                        m.cpu()
                    except Exception:
                        pass
            del clip_model, mlp
            _device.empty_cache()
            raise

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(3500, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry({"clip": clip_model, "mlp": mlp, "preprocess": preprocess}, None, vram_mb=vram_used)

    async def load_aesthetic_v2_5(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        """Aesthetic Predictor V2.5 — the *second* aesthetic producer, and a
        separate registry entry rather than a replacement for `aesthetic`.

        `aesthetic`'s `ModelEntry.model` is a three-tenant dict whose `clip` and
        `preprocess` also serve zero-shot watermark scoring, CLIP-embedding
        extraction and the `embed-references` upload endpoint. Swapping the
        backbone under it would silently break three features that have nothing
        to do with aesthetics. Both backbones may therefore be resident during a
        single run (~2000 + ~3500 MB), which no realistic setup evicts over.
        """
        model_id = "aesthetic_v2_5"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 2000, self._load_aesthetic_v2_5_sync,
                job_id, _loop, dataset_id,
                hf_repo="google/siglip-so400m-patch14-384",
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_aesthetic_v2_5_sync(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        from aesthetic_predictor_v2_5 import convert_v2_5_from_siglip

        model_name = "google/siglip-so400m-patch14-384"
        logger.info("Loading Aesthetic Predictor V2.5 (%s)...", model_name)

        if job_id and loop:
            from backend.ml.download_progress import emit_sync, is_hf_cached
            # Two downloads land on first run, and they do not share a cache: the
            # SigLIP backbone comes from the hub (~1.6 GB), while the predictor
            # head is fetched by the package itself through
            # `torch.hub.load_state_dict_from_url` and lands in the *torch hub*
            # cache. Neither is a file under `models_cache_dir` to stat, and the
            # backbone is the one worth warning about, so it stands proxy.
            cached = is_hf_cached(model_name, "config.json")
            emit_sync(
                job_id, loop,
                "Loading Aesthetic Predictor V2.5 into VRAM..." if cached
                else "Downloading Aesthetic Predictor V2.5 (first run)...",
                -1.0, dataset_id,
            )

        # ~428M params in SigLIP-so400m's vision tower. Measured on the dev box;
        # the floor is the figure `_prepare_for_load` reserves before the load, not a
        # cap on what the entry reports afterwards.
        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        model = None
        try:
            # No `trust_remote_code=True` despite the package README: SigLIP has
            # been natively supported by `transformers` for many releases, so it
            # buys nothing here and is an arbitrary-code switch on a hub repo.
            # No `token=` either — `secrets_service.sync_env` puts HF_TOKEN in the
            # ambient environment, which every loader in this file relies on.
            model, processor = convert_v2_5_from_siglip(low_cpu_mem_usage=True)
            model = model.to(_device.get_device()).eval()
        except Exception:
            if model is not None:
                try:
                    model.cpu()
                except Exception:
                    pass
            del model
            _device.empty_cache()
            raise

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(2000, (vram_after - vram_before) // (1024 * 1024))
        # The **plain** entry shape, not `aesthetic`'s dict. `_evict_lru` and
        # `unload` now go through `_release_to_cpu`, which walks a dict's tenants
        # rather than raising on it, so the dict shape no longer leaks — but it
        # still buys nothing here, since nothing else needs the backbone.
        return ModelEntry(model, processor, vram_mb=vram_used)

    async def load_dino(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "dino"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 1200, self._load_dino_sync,
                job_id, _loop, dataset_id,
                hf_repo="facebook/dinov2-base",
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_dino_sync(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        import torch
        from transformers import AutoModel, AutoImageProcessor
        from backend.ml.download_progress import emit_sync, is_hf_cached, progress_tqdm_patch

        model_name = "facebook/dinov2-base"
        logger.info("Loading %s...", model_name)

        if job_id and loop:
            needs_download = not is_hf_cached(model_name, "config.json")
            msg = (
                f"Downloading {model_name} (first run, may take a few minutes)..."
                if needs_download else f"Loading {model_name} into VRAM..."
            )
            emit_sync(job_id, loop, msg, -1.0, dataset_id)

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        _dino_dtype = _device.safe_dtype_for_device(torch.float16)
        processor = None
        model = None
        try:
            with progress_tqdm_patch(job_id, loop, f"Downloading {model_name}...", dataset_id):
                processor = AutoImageProcessor.from_pretrained(model_name)
                model = AutoModel.from_pretrained(model_name, torch_dtype=_dino_dtype)
            if job_id and loop:
                emit_sync(job_id, loop, f"Loading {model_name} into VRAM...", -1.0, dataset_id)
            model = model.to(_device.get_device()).eval()
        except Exception:
            if model is not None:
                try:
                    model.cpu()
                except Exception:
                    pass
            del model, processor
            _device.empty_cache()
            raise

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(1200, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry(model, processor, vram_mb=vram_used)

    async def load_nsfw(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "nsfw"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            return await self._run_loader(
                model_id, 1000, self._load_nsfw_sync,
                job_id, _loop, dataset_id,
                hf_repo="Marqo/nsfw-image-detection-384",
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_nsfw_sync(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        from transformers import AutoImageProcessor, AutoModelForImageClassification
        from backend.ml.download_progress import emit_sync, is_hf_cached, progress_tqdm_patch

        model_name = "Marqo/nsfw-image-detection-384"
        logger.info("Loading %s...", model_name)

        if job_id and loop:
            needs_download = not is_hf_cached(model_name, "config.json")
            msg = (
                f"Downloading {model_name} (first run)..."
                if needs_download else f"Loading {model_name} into VRAM..."
            )
            emit_sync(job_id, loop, msg, -1.0, dataset_id)

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        processor = None
        model = None
        try:
            with progress_tqdm_patch(job_id, loop, f"Downloading {model_name}...", dataset_id):
                processor = AutoImageProcessor.from_pretrained(model_name)
                model = AutoModelForImageClassification.from_pretrained(model_name)
            if job_id and loop:
                emit_sync(job_id, loop, f"Loading {model_name} into VRAM...", -1.0, dataset_id)
            model = model.to(_device.get_device()).eval()
        except Exception:
            if model is not None:
                try:
                    model.cpu()
                except Exception:
                    pass
            del model, processor
            _device.empty_cache()
            raise

        # Resolve which output index corresponds to the "nsfw" class.
        # The model config maps label indices to class names (e.g. {0: "normal", 1: "nsfw"}).
        id2label: dict = getattr(model.config, "id2label", {})
        nsfw_idx = next(
            (int(k) for k, v in id2label.items() if v.lower() == "nsfw"),
            1,  # default: assume class 1 is nsfw if config is absent
        )

        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(1000, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry({"model": model, "processor": processor, "nsfw_idx": nsfw_idx}, None, vram_mb=vram_used)

    async def load_sam2(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "sam2"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            from backend.ml.sam2_predictor import _load_sam2_sync

            return await self._run_loader(
                model_id, 1800, _load_sam2_sync,
                job_id, _loop, dataset_id,
                hf_repo="facebook/sam2.1-hiera-large",
                hf_sentinel="sam2.1_hiera_large.pt",
                hf_allow_patterns=("sam2.1_hiera_large.pt",),
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    async def load_sam3(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "sam3"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            from backend.ml.sam3_predictor import _load_sam3_sync

            return await self._run_loader(
                model_id, 3500, _load_sam3_sync,
                job_id, _loop, dataset_id,
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    async def load_lama(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "lama"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            from backend.ml.lama_inpainter import _load_lama_sync

            return await self._run_loader(
                model_id, 2000, _load_lama_sync,
                job_id, _loop, dataset_id,
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    async def unload(self, model_id: str) -> None:
        """Release `model_id`'s weights on the single GPU thread. A no-op if not resident.

        Raises `ModelInUseError` while a lease is held: `del entry.model` under a
        running job fails every image it has left (GPT-032). The check and the
        pop share `_sync_lock` with `lease`, so no lease can be taken in between.
        """
        async with self._get_lock(model_id):
            with self._sync_lock:
                if model_id not in self._registry:
                    return
                if self._is_busy_locked(model_id, self._registry[model_id]):
                    raise ModelInUseError(model_id)
                entry = self._registry.pop(model_id)
                entry.released = True
            await _device.run_on_gpu(_release_entries_sync, [entry])
        await self._restore_llm_if_idle()

    async def evict_all(self) -> list[str]:
        """Unload every registered model nothing holds; return the ids unloaded.

        A leased model is skipped, not an error: the callers (unload-all, the
        caption pipeline between steps) want everything *idle* gone, and a model a
        concurrent request holds is not theirs to fail over. `leased_ids()` names
        what stayed.
        """
        unloaded: list[str] = []
        for model_id in list(self._registry.keys()):
            try:
                await self.unload(model_id)
            except ModelInUseError:
                logger.info("evict_all: %s is leased; leaving it resident", model_id)
                continue
            unloaded.append(model_id)
        # Each `unload()` already ran `_release_entries_sync` (including `empty_cache`) on
        # the GPU thread. Do not submit an extra `run_on_gpu(empty_cache)` when nothing was
        # unloaded, or `POST /models/unload-all` while a job is mid-inference would queue
        # behind that inference on the single GPU thread.
        await self._restore_llm_if_idle()
        return unloaded

    async def load_tag_embedder(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        model_id = "tag_embedder"
        async with self._get_lock(model_id):
            if model_id in self._registry:
                entry = self._registry[model_id]
                entry.last_used = time.time()
                return entry
            _loop = loop or asyncio.get_event_loop()
            from backend.ml.tag_embedder import MODEL_NAME

            return await self._run_loader(
                model_id, 500, self._load_tag_embedder_sync,
                job_id, _loop, dataset_id,
                hf_repo=MODEL_NAME,
                job_id=job_id, loop=_loop, dataset_id=dataset_id,
            )

    def _load_tag_embedder_sync(
        self,
        job_id: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        dataset_id: str | None = None,
    ) -> ModelEntry:
        from sentence_transformers import SentenceTransformer
        from backend.ml.tag_embedder import MODEL_NAME

        logger.info("Loading tag embedder (%s)...", MODEL_NAME)

        if job_id and loop:
            from backend.ml.download_progress import emit_sync, is_hf_cached
            cached = is_hf_cached(MODEL_NAME, "config.json")
            emit_sync(
                job_id, loop,
                "Loading tag embedder into VRAM..." if cached
                else "Downloading tag embedder model (first run)...",
                -1.0, dataset_id,
            )

        vram_before = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        model = SentenceTransformer(MODEL_NAME, device=_device.get_device())
        vram_after = _device.memory_allocated_bytes() if _device.is_gpu_available() else 0
        vram_used = max(500, (vram_after - vram_before) // (1024 * 1024))
        return ModelEntry(model, None, vram_mb=vram_used)

    def list_models(self) -> list[dict]:
        """The model registry, and the single source of truth for what each model *is*.

        `description` lives here rather than in frontend copy so it sits beside the
        loader that knows the repo id and the VRAM figure — the pickers render it
        verbatim. Only PaliGemma-2 mentions gating, deliberately: every other loader
        merely passes the ambient HF_TOKEN along and needs no token, so writing
        "ungated" on the rest would be noise.

        `kind` is singular — the model's *primary* role — and its one reader is the
        `kind == "caption"` filter in `routers/captioning.py::list_models`.
        `florence2_large` is "caption" even though detection also drives it, because
        detection's model list is static frontend copy that reads nothing from here.
        Do not generalise this to a multi-valued capability set: there is no second
        reader to justify one. A new *value* is a different matter and is fine —
        `lama` is `"edit"` because none of caption/score/embed/detect is honest for
        an inpainter, and with `kind == "caption"` the sole reader a new value is
        inert everywhere else.

        `vram_mb` is the literal below — a *forecast* — until the model is resident,
        and the loader's own `ModelEntry.vram_mb` once it is. That second figure is
        `max(literal, measured delta)`, so the swap only ever revises a number
        upward: a picker quoting the cost of a load is never understated, while
        `POST /quality/models/unload`'s `freed_mb` reports what the process actually
        held rather than what the table guessed it would.
        """
        with self._sync_lock:
            entries = dict(self._registry)
        loaded = set(entries)
        all_models = [
            {"id": "florence2_large", "name": "Florence-2-large", "vram_mb": 5500,
             "kind": "caption",
             "description": "Microsoft · short, detailed or tag output chosen by style · no free-text prompt"},
            {"id": "florence2_promptgen", "name": "Florence-2 PromptGen v2", "vram_mb": 5500,
             "kind": "caption",
             "description": "MiaoshouAI · Florence-2 finetuned for Stable Diffusion prompts · adds the promptgen style"},
            {"id": "paligemma2", "name": "PaliGemma-2 3B", "vram_mb": 6000,
             "kind": "caption",
             "description": "Google · gated: needs a HuggingFace token and the licence accepted · 4 styles, no custom prompt"},
            {"id": "joycaption_alpha", "name": "JoyCaption Alpha Two", "vram_mb": 17000,
             "kind": "caption",
             "description": "fancyfeast · Llama 3.1 8B + SigLIP · 12 styles; a custom prompt replaces the style"},
            {"id": "joycaption_beta", "name": "JoyCaption Beta One", "vram_mb": 17000,
             "kind": "caption",
             "description": "fancyfeast · Llama 3.1 8B + SigLIP2 · 12 styles; a custom prompt replaces the style"},
            {"id": "aesthetic", "name": "LAION Aesthetic Predictor", "vram_mb": 3500,
             "kind": "score",
             "description": "LAION sac+logos+ava1 MLP over CLIP ViT-L/14 · also powers watermark scoring and CLIP embeddings"},
            {"id": "aesthetic_v2_5", "name": "Aesthetic Predictor V2.5 (SigLIP)", "vram_mb": 2000,
             "kind": "score",
             "description": "SigLIP-so400m-patch14-384 with a linear head · the second producer of aesthetic_score"},
            {"id": "dino", "name": "DINOv2-base", "vram_mb": 1200,
             "kind": "embed",
             "description": "facebook/dinov2-base · DINOv2 embeddings for the style-similarity workflow"},
            {"id": "nsfw", "name": "Marqo NSFW Detector", "vram_mb": 1000,
             "kind": "score",
             "description": "Marqo/nsfw-image-detection-384 ViT · writes nsfw_score and the is_nsfw flag"},
            {"id": "sam2", "name": "Grounded SAM 2.1 Large (SAM2 + Grounding DINO)", "vram_mb": 1800,
             "kind": "detect",
             "description": "facebook/sam2.1-hiera-large with IDEA-Research/grounding-dino-tiny · segmentation from a text or point prompt"},
            {"id": "sam3", "name": "SAM 3 (text-prompt segmentation)", "vram_mb": 3500,
             "kind": "detect",
             "description": "Open-vocabulary segmentation · loaded from a local models/sam3/*.safetensors checkpoint, never downloaded"},
            {"id": "lama", "name": "LaMa (big-lama)", "vram_mb": 2000,
             "kind": "edit",
             "description": "advimman/lama · resolution-robust inpainting · downloads a 196 MB TorchScript archive on first use"},
            {"id": "tag_embedder", "name": "MiniLM Tag Embedder", "vram_mb": 500,
             "kind": "embed",
             "description": "sentence-transformers/all-MiniLM-L6-v2 · text-only; embeds the tag vocabulary for tag consolidation"},
        ]
        return [
            {
                **m,
                "loaded": m["id"] in loaded,
                **({"vram_mb": entries[m["id"]].vram_mb} if m["id"] in loaded else {}),
            }
            for m in all_models
        ]


model_manager = ModelManager()
