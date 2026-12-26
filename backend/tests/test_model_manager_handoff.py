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

    def _no_torch(name, *args, **kwargs):
        if name == "torch" or name.startswith("torch."):
            raise ModuleNotFoundError("No module named 'torch'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_torch)
    # Neither helper may raise ModuleNotFoundError on a torch-free CI install.
    _device.empty_cache()
    assert _device.mem_free_mb() is None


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
            assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "sam2:gdino"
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
