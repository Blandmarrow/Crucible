"""M13 Phase 2 tests for `device.py` torch-free safety and `ModelManager` GPU-thread eviction,
`settings.max_vram_mb` wiring, async pre-load hook, upscaler/GDINO pre-load, and exclusive leases.
"""
import builtins
import threading

import pytest

from backend.config import settings
from backend.ml import device as _device
from backend.ml.model_manager import EXCLUSIVE_MODEL_IDS, ModelEntry, ModelManager, model_manager
from backend.services import llm_server
from backend.tests.conftest import run


def test_device_empty_cache_and_mem_free_mb_are_torch_free_safe(monkeypatch):
    real_import = builtins.__import__
    smi_called = False

    def _no_torch(name, *args, **kwargs):
        if name == "torch" or name.startswith("torch."):
            raise ModuleNotFoundError("No module named 'torch'")
        return real_import(name, *args, **kwargs)

    def _fail_smi(*args, **kwargs):
        nonlocal smi_called
        smi_called = True
        return 1000

    monkeypatch.setattr(builtins, "__import__", _no_torch)
    monkeypatch.setattr(_device, "_nvidia_smi_free_mb", _fail_smi)
    # Neither helper may raise ModuleNotFoundError on a torch-free CI install.
    _device.empty_cache()
    assert _device.mem_free_mb() is None
    assert smi_called is False


def _make_fake_torch(*, free_mb: int, total_mb: int = 32606, device_index: int = 0, uuid: str | None = None, hip: str | None = None):
    import types

    props = types.SimpleNamespace(uuid=uuid)
    cuda = types.SimpleNamespace(
        is_available=lambda: True,
        mem_get_info=lambda: (free_mb * 1024 * 1024, total_mb * 1024 * 1024),
        current_device=lambda: device_index,
        get_device_properties=lambda _idx: props,
    )
    return types.SimpleNamespace(cuda=cuda, version=types.SimpleNamespace(hip=hip))


def test_mem_free_mb_uses_nvidia_smi_min_for_windows_wddm_accuracy(monkeypatch):
    import subprocess
    import sys
    import types

    fake_torch = _make_fake_torch(free_mb=27018, device_index=0, uuid="873bb9cc-1e3a-8aa0-c406-128499137974")
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(_device, "_DEVICE", "cuda")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(
            returncode=0,
            stdout="GPU-873bb9cc-1e3a-8aa0-c406-128499137974, 2494\n",
        ),
    )
    # Windows WDDM inflates torch.cuda.mem_get_info; mem_free_mb returns the lower nvidia-smi reading.
    assert _device.mem_free_mb() == 2494

    # Conversely, a lower per-process CUDA limit (mem_get_info < nvidia-smi) is still respected.
    fake_capped = _make_fake_torch(free_mb=1500, device_index=0, uuid="873bb9cc-1e3a-8aa0-c406-128499137974")
    monkeypatch.setitem(sys.modules, "torch", fake_capped)
    assert _device.mem_free_mb() == 1500


def test_mem_free_mb_matches_multi_gpu_by_uuid_and_preserves_zero(monkeypatch):
    import subprocess
    import sys
    import types

    # Under CUDA_VISIBLE_DEVICES=1, PyTorch reports device 0 with physical GPU 1's UUID.
    fake_torch = _make_fake_torch(free_mb=20000, device_index=0, uuid="bbbbbbbb-2222-2222-2222-222222222222")
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(_device, "_DEVICE", "cuda")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(
            returncode=0,
            stdout=(
                "GPU-aaaaaaaa-1111-1111-1111-111111111111, 28000\n"
                "GPU-bbbbbbbb-2222-2222-2222-222222222222, 1100\n"
            ),
        ),
    )
    assert _device.mem_free_mb() == 1100

    # Zero MiB free from nvidia-smi must return 0, not fall back to torch_free_mb.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(
            returncode=0,
            stdout="GPU-bbbbbbbb-2222-2222-2222-222222222222, 0\n",
        ),
    )
    assert _device.mem_free_mb() == 0


def test_mem_free_mb_falls_back_when_nvidia_smi_unavailable_or_on_rocm(monkeypatch):
    import subprocess
    import sys
    import types

    fake_torch = _make_fake_torch(free_mb=9500, device_index=0, uuid="873bb9cc-1e3a-8aa0-c406-128499137974")
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(_device, "_DEVICE", "cuda")

    def _missing(*a, **kw):
        raise FileNotFoundError("nvidia-smi")

    monkeypatch.setattr(subprocess, "run", _missing)
    assert _device.mem_free_mb() == 9500

    # Non-zero exit or [N/A] output also falls back cleanly.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(returncode=1, stdout=""),
    )
    assert _device.mem_free_mb() == 9500

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout="GPU-873bb9cc, [N/A]\n"),
    )
    assert _device.mem_free_mb() == 9500

    # On AMD ROCm (torch.version.hip set), nvidia-smi is skipped entirely.
    called = False

    def _should_not_run(*a, **kw):
        nonlocal called
        called = True
        return types.SimpleNamespace(returncode=0, stdout="GPU-0, 100\n")

    fake_rocm = _make_fake_torch(free_mb=12345, hip="6.2.41133")
    monkeypatch.setitem(sys.modules, "torch", fake_rocm)
    monkeypatch.setattr(subprocess, "run", _should_not_run)
    assert _device.mem_free_mb() == 12345
    assert called is False


def test_model_manager_singleton_reads_settings_max_vram_mb():
    assert model_manager.max_vram_mb == settings.max_vram_mb
    fresh = ModelManager()
    assert fresh.max_vram_mb == settings.max_vram_mb


def test_unload_evict_all_and_lru_async_run_on_the_gpu_thread(monkeypatch):
    threads: list[str] = []

    class _TrackedWeights:
        def cpu(self):
            threads.append(threading.current_thread().name)
            return self

    monkeypatch.setattr(_device, "empty_cache", lambda: threads.append(f"flush:{threading.current_thread().name}"))

    async def scenario():
        mm = ModelManager(max_vram_mb=2000)
        mm._registry["a"] = ModelEntry(_TrackedWeights(), None, vram_mb=1200)
        await mm.unload("a")
        assert any(t.startswith("crucible-gpu") for t in threads), threads

        threads.clear()
        mm._registry["b"] = ModelEntry(_TrackedWeights(), None, vram_mb=1500)
        await mm._evict_lru_async(1000)
        assert "b" not in mm._registry
        assert any(t.startswith("crucible-gpu") for t in threads), threads

        threads.clear()
        mm._registry["c"] = ModelEntry(_TrackedWeights(), None, vram_mb=1000)
        assert await mm.evict_all() == ["c"]
        assert any(t.startswith("crucible-gpu") for t in threads), threads

    run(scenario())


def test_over_budget_all_leased_does_not_deadlock(monkeypatch):
    monkeypatch.setattr(_device, "empty_cache", lambda: None)

    class _W:
        def cpu(self):
            return self

    async def scenario():
        mm = ModelManager(max_vram_mb=1500)
        e = ModelEntry(_W(), None, vram_mb=1200)
        mm._registry["held"] = e
        with mm.lease(e):
            # Needs 1000 MB -> over 1500 MB budget, but everything is leased -> stops cleanly.
            await mm._evict_lru_async(1000)
            assert "held" in mm._registry

    run(scenario())


def test_run_loader_warms_cache_before_handoff_and_restores_on_failure(monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(_device, "empty_cache", lambda: None)

    async def fake_warm(repo_id, **kwargs):
        events.append(f"warm:{repo_id}")

    async def fake_prepare(needed_mb, **kwargs):
        events.append(f"handoff:{needed_mb}:{kwargs.get('exclusive')}")
        return [], False

    async def fake_restore():
        events.append("restore")

    import backend.ml.download_progress as dp

    monkeypatch.setattr(dp, "warm_hf_cache", fake_warm)
    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", fake_prepare)
    monkeypatch.setattr(llm_server, "restore_strata_vram_if_idle", fake_restore)

    def _failing_sync():
        events.append("sync_load")
        raise RuntimeError("boom")

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        with pytest.raises(RuntimeError, match="boom"):
            await mm._run_loader(
                "florence2_large", 5500, _failing_sync,
                hf_repo="microsoft/Florence-2-large", job_id="j1",
            )
        assert events == [
            "warm:microsoft/Florence-2-large",
            "handoff:5500:False",
            "sync_load",
            "restore",
        ]

    run(scenario())


def test_exclusive_model_lease_sets_and_clears_exclusive_gpu_hold():
    llm_server.reset_state_for_tests()
    assert "joycaption_alpha" in EXCLUSIVE_MODEL_IDS
    assert "sam3" in EXCLUSIVE_MODEL_IDS

    mm = ModelManager()
    entry = ModelEntry(object(), None, vram_mb=17000, exclusive_reason="JoyCaption Alpha Two")
    mm._registry["joycaption_alpha"] = entry
    llm_server._set_server_state("http://127.0.0.1:8080/v1", "unloaded", label="Strata")

    assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None
    with mm.lease(entry):
        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "JoyCaption Alpha Two"
        # Nested lease keeps the same hold until outer exits.
        with mm.lease(entry):
            assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "JoyCaption Alpha Two"
        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "JoyCaption Alpha Two"
    assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None
    llm_server.reset_state_for_tests()


def test_prepare_upscaler_and_sam2_gdino_call_preload_hook(monkeypatch):
    seen: list[tuple[str, int]] = []

    async def fake_prepare(needed_mb, **kwargs):
        seen.append((kwargs.get("reason", ""), needed_mb))
        return [], False

    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", fake_prepare)
    monkeypatch.setattr(_device, "empty_cache", lambda: None)

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        await mm.prepare_upscaler("/models/4x.pth")
        assert seen == [("Upscaler", 3000)]

        # Already loaded upscaler skips handoff.
        mm._registry["upscale:/models/4x.pth"] = ModelEntry(object(), 4, vram_mb=3000)
        await mm.prepare_upscaler("/models/4x.pth")
        assert len(seen) == 1

        # SAM2 GDINO lazy load prepares 700 MB when not yet loaded into entry dict.
        sam2_entry = ModelEntry({"predictor": object()}, None, vram_mb=1800)
        await mm.prepare_sam2_gdino(sam2_entry)
        assert seen[-1][1] == 700

        # Once gdino_model is present, skips handoff.
        sam2_entry.model["gdino_model"] = object()
        await mm.prepare_sam2_gdino(sam2_entry)
        assert len(seen) == 2

    run(scenario())


def test_run_loader_holds_exclusive_gpu_claim_during_run_on_gpu(monkeypatch):
    observed: list[str | None] = []
    monkeypatch.setattr(_device, "empty_cache", lambda: None)

    async def fake_prepare(needed_mb, **kwargs):
        llm_server._set_server_state("http://127.0.0.1:8080/v1", "unloaded", label="Strata")
        return ["Unloaded Strata"], True

    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", fake_prepare)

    def _sync_load():
        observed.append(llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1"))
        return ModelEntry(object(), None, vram_mb=17000)

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        entry = await mm._run_loader("joycaption_alpha", 17000, _sync_load)
        assert observed == ["JoyCaption Alpha Two"]
        # After _run_loader returns (before lease), the temporary load hold is released.
        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None
        with mm.lease(entry):
            assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "JoyCaption Alpha Two"
        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None

    run(scenario())


def test_upscaler_gpu_scope_and_sam2_gdino_hold_exclusive_claim_and_restore_on_failure(monkeypatch):
    restored: list[bool] = []
    monkeypatch.setattr(_device, "empty_cache", lambda: None)

    async def fake_prepare(needed_mb, **kwargs):
        llm_server._set_server_state("http://127.0.0.1:8080/v1", "unloaded", label="Strata")
        return ["Unloaded Strata"], True

    async def fake_restore():
        restored.append(True)

    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", fake_prepare)
    monkeypatch.setattr(llm_server, "restore_strata_vram_if_idle", fake_restore)

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        with pytest.raises(RuntimeError, match="bad weights"):
            async with mm.upscaler_gpu_scope("/models/4x.pth"):
                assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "Upscaler"
                raise RuntimeError("bad weights")
        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None
        assert restored == [True]

        # Already-leased SAM2 entry promoted to exclusive hold when GDINO forces Strata unload.
        sam2_entry = ModelEntry({"predictor": object()}, None, vram_mb=1800)
        mm._registry["sam2"] = sam2_entry
        with mm.lease(sam2_entry):
            assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None
            await mm.prepare_sam2_gdino(sam2_entry)
            assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "Grounding DINO (SAM2)"
        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None

    run(scenario())


def test_sam2_uses_pt_sentinel_for_hf_cache_warm(monkeypatch):
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(_device, "empty_cache", lambda: None)

    async def fake_warm(repo_id, *, sentinel="config.json", **kwargs):
        seen.append((repo_id, sentinel))

    async def fake_prepare(needed_mb, **kwargs):
        return [], False

    import backend.ml.download_progress as dp
    import backend.ml.sam2_predictor as sp

    monkeypatch.setattr(dp, "warm_hf_cache", fake_warm)
    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", fake_prepare)
    monkeypatch.setattr(sp, "_load_sam2_sync", lambda *a, **k: ModelEntry({"predictor": object()}, None, vram_mb=1800))

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        await mm.load_sam2(job_id="j1")
        assert seen == [("facebook/sam2.1-hiera-large", "sam2.1_hiera_large.pt")]

    run(scenario())


def test_chat_during_model_load_keeps_strata_shrunk(tmp_path, monkeypatch):
    """Finding 1a: an integrated load with real prepare_gpu_for_pytorch and
    prepare_gpu_for_local_llm must keep Strata shrunk while sync_fn runs."""
    import asyncio

    from backend.services import run_service
    from backend.tests.conftest import api_env
    from backend.tests.test_llm_gpu_handoff import ElasticFakeStrata, _handoff, _provider

    class _W:
        def cpu(self):
            return self

    async def scenario():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            url = "http://127.0.0.1:8080/v1"
            await _provider(env, "Strata", url)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            free_calls = iter([1000, 7000])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_calls, 7000))
            monkeypatch.setattr(_device, "empty_cache", lambda: None)

            started, finish = threading.Event(), threading.Event()
            seen: list[int | None] = []

            def _load():
                seen.append(strata.reserve_mib)
                started.set()
                finish.wait(5)
                seen.append(strata.reserve_mib)
                return ModelEntry(_W(), None, 5500)

            try:
                task = asyncio.create_task(model_manager._run_loader("florence2_large", 5500, _load))
                deadline = asyncio.get_running_loop().time() + 5.0
                while not started.is_set():
                    assert asyncio.get_running_loop().time() < deadline, "loader never started"
                    await asyncio.sleep(0.01)
                await llm_server.prepare_gpu_for_local_llm(url)
                finish.set()
                await task
                assert seen[0] is not None and seen[1] == seen[0], seen
            finally:
                finish.set()
                model_manager._registry.clear()
                model_manager._locks.clear()

    run(scenario())


def test_chat_between_upscaled_images_keeps_upscaler_and_second_run_holds_claim(tmp_path, monkeypatch):
    """Findings 1b, 5, and Small Issue 1: upscaler_gpu_scope protects between images,
    carries exclusive claim into a second run, and restores Strata if zero models loaded."""
    from backend.services import run_service
    from backend.tests.conftest import api_env
    from backend.tests.test_llm_gpu_handoff import ElasticFakeStrata, _handoff, _provider

    class _W:
        def cpu(self):
            return self

    def _upscale_one(strata_obj, loads):
        mid = "upscale:/m/4x.pth"
        with model_manager._sync_lock:
            e = model_manager._registry.get(mid)
            if e is None:
                loads.append(strata_obj.reserve_mib)
                e = model_manager._registry[mid] = ModelEntry(_W(), 4, 3000)
            model_manager._acquire_locked(e)
        model_manager._release_lease(e)

    async def scenario():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            url = "http://127.0.0.1:8080/v1"
            await _provider(env, "Strata", url)
            monkeypatch.setattr(_device, "empty_cache", lambda: None)

            # Finding 1b: elastic Strata stays shrunk and upscaler stays resident between images.
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            free_calls = iter([1000, 7000])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_calls, 7000))
            loads: list[int | None] = []
            try:
                async with model_manager.upscaler_gpu_scope("/m/4x.pth"):
                    await _device.run_on_gpu(_upscale_one, strata, loads)
                    await llm_server.prepare_gpu_for_local_llm(url)
                    await _device.run_on_gpu(_upscale_one, strata, loads)
                assert len(loads) == 1 and strata.reserve_mib is not None

                # Small Issue 1: upscale job where every image failed (no model loaded) restores Strata.
                model_manager._registry.clear()
                strata.reserve_mib = None
                free_calls2 = iter([1000, 7000])
                monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_calls2, 7000))
                async with model_manager.upscaler_gpu_scope("/m/bad.pth"):
                    pass
                assert not model_manager.has_resident_models()
                assert strata.reserve_mib is None

                # Finding 5: non-elastic Strata — both run 1 and run 2 hold the exclusive claim.
                llm_server.reset_state_for_tests()
                strata_ne = ElasticFakeStrata(elastic=False)
                monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata_ne.transport())
                monkeypatch.setattr(_device, "mem_free_mb", lambda: 500)
                for n in (1, 2):
                    async with model_manager.upscaler_gpu_scope("/m/4x.pth"):
                        await _device.run_on_gpu(_upscale_one, strata_ne, [])
                        assert llm_server.active_exclusive_gpu_reason(url) == "Upscaler", f"run {n}"
            finally:
                model_manager._registry.clear()
                model_manager._locks.clear()

    run(scenario())


def test_cancel_during_gpu_load_releases_hold_after_gpu_thread_finishes_and_discards_weights(monkeypatch):
    """Finding 3 (torch-free CI test): cancelling _run_loader mid-load keeps the hold active
    while the GPU thread finishes, discards weights on CPU, releases holds, and restores Strata."""
    import asyncio

    started, finish = threading.Event(), threading.Event()
    moved_to_cpu: list[bool] = []
    flushed: list[bool] = []
    restored: list[bool] = []

    class _W:
        def cpu(self):
            moved_to_cpu.append(True)
            return self

    monkeypatch.setattr(_device, "empty_cache", lambda: flushed.append(True))

    async def fake_prepare(needed_mb, **kwargs):
        llm_server._set_server_state("http://127.0.0.1:8080/v1", "unloaded", label="Strata")
        return ["Unloaded Strata"], True

    async def fake_restore():
        restored.append(True)

    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", fake_prepare)
    monkeypatch.setattr(llm_server, "restore_strata_vram_if_idle", fake_restore)

    def _slow_load():
        started.set()
        finish.wait(5)
        return ModelEntry({"clip": _W()}, None, 3500)

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        task = asyncio.create_task(mm._run_loader("aesthetic", 3500, _slow_load))
        try:
            deadline = asyncio.get_running_loop().time() + 5.0
            while not started.is_set():
                assert asyncio.get_running_loop().time() < deadline, "slow loader never started"
                await asyncio.sleep(0.01)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            # While the GPU thread is still running, the hold stays active so chat cannot collide.
            assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "LAION Aesthetic Predictor"
            assert llm_server.has_gpu_claim()
        finally:
            finish.set()
        for _ in range(200):
            if not llm_server.has_gpu_claim() and restored:
                break
            await asyncio.sleep(0.01)

        assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") is None
        assert not llm_server.has_gpu_claim()
        assert not mm.has_resident_models()
        assert moved_to_cpu == [True]
        assert flushed == [True]
        assert restored == [True]

    run(scenario())


def test_sam2_predownload_uses_allow_patterns_and_warm_cache_checks_weights(tmp_path, monkeypatch):
    """Finding 6 & Small Issue 4 (torch-free / huggingface_hub-free):
    - SAM2 cache warming passes allow_patterns=['sam2.1_hiera_large.pt'] so model.safetensors is skipped.
    - warm_hf_cache does not skip when only config.json is cached; skips when weights/shards exist."""
    import json
    import sys
    import types

    import backend.ml.download_progress as dp
    import backend.ml.sam2_predictor as sp

    # 1. SAM2 allow_patterns
    dl_calls: list[dict] = []
    fake_hub = types.ModuleType("huggingface_hub")
    fake_hub.snapshot_download = lambda repo, **kw: dl_calls.append({"repo": repo, **kw})  # type: ignore[attr-defined]
    fake_hub.try_to_load_from_cache = lambda repo, fn: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)
    monkeypatch.setattr(_device, "empty_cache", lambda: None)
    monkeypatch.setattr(sp, "_load_sam2_sync", lambda *a, **k: ModelEntry({"predictor": object()}, None, 1800))

    async def no_handoff(*a, **k):
        return [], False

    monkeypatch.setattr(llm_server, "prepare_gpu_for_pytorch", no_handoff)

    async def scenario():
        mm = ModelManager(max_vram_mb=20000)
        await mm.load_sam2(job_id="j1")
        assert len(dl_calls) == 1
        assert dl_calls[0]["repo"] == "facebook/sam2.1-hiera-large"
        assert dl_calls[0]["allow_patterns"] == ["sam2.1_hiera_large.pt"]
        assert "ignore_patterns" not in dl_calls[0]

        # 2. Small Issue 4: config.json alone must NOT count as cached.
        dl_calls.clear()
        cached_files: dict[str, str] = {"config.json": str(tmp_path / "config.json")}
        fake_hub.try_to_load_from_cache = lambda repo, fn: cached_files.get(fn)  # type: ignore[attr-defined]
        await dp.warm_hf_cache("org/model", job_id="j2")
        assert len(dl_calls) == 1

        # Single-file safetensors counts as cached.
        dl_calls.clear()
        cached_files["model.safetensors"] = str(tmp_path / "model.safetensors")
        await dp.warm_hf_cache("org/model", job_id="j2")
        assert dl_calls == []

        # Sharded safetensors: missing shard 2 must NOT count as cached; both shards DO.
        dl_calls.clear()
        idx_file = tmp_path / "model.safetensors.index.json"
        idx_file.write_text(json.dumps({"weight_map": {"a": "shard-1.safetensors", "b": "shard-2.safetensors"}}))
        cached_files.clear()
        cached_files["config.json"] = str(tmp_path / "config.json")
        cached_files["model.safetensors.index.json"] = str(idx_file)
        cached_files["shard-1.safetensors"] = str(tmp_path / "shard-1.safetensors")
        await dp.warm_hf_cache("org/sharded", job_id="j3")
        assert len(dl_calls) == 1

        dl_calls.clear()
        cached_files["shard-2.safetensors"] = str(tmp_path / "shard-2.safetensors")
        await dp.warm_hf_cache("org/sharded", job_id="j3")
        assert dl_calls == []

    run(scenario())
