"""M6 §9 & M13 Phase 2: provider-aware GPU handoff for local LLM servers (Strata,
LM Studio, Ollama) alongside ComfyUI and Crucible's local PyTorch ML models.

With Settings → LLM Providers → Local GPU Handoff on (off by default, Decision 10),
Crucible unloads local LLM models before ComfyUI generates, asks elastic Strata to shrink
its cache (or falls back to unload) before PyTorch models allocate VRAM, evicts idle
PyTorch models before local LLM work, and guards against auto-load collisions via
HTTP 409. Everything is best effort: a server that refuses is a note, never a failure.
"""
import asyncio

import httpx

from backend.services import llm_server, run_service
from backend.tests.conftest import API, api_env, run
from backend.tests.test_comfy_run_body import _add_row, _run
from backend.tests.test_run_stepping import STUB_CAPTION, _plan, _start, wait_for_run


class FakeStrata:
    """Strata's `/health` and `/v1/unload` at one address; LM Studio's API nowhere."""

    def __init__(self, host: str = "127.0.0.1:8080", loaded: bool = True):
        self.host = host
        self.loaded = loaded
        self.calls: list[tuple[str, str, str]] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append((request.method, request.url.netloc.decode(), request.url.path))
            if request.url.netloc.decode() != self.host:
                return httpx.Response(404)
            if request.url.path == "/health":
                return httpx.Response(200, json={"service": "strata", "loaded": self.loaded})
            if request.url.path == "/v1/unload" and request.method == "POST":
                if request.headers.get("content-type") != "application/json":
                    return httpx.Response(415)
                assert request.url.params.get("wait") == "1"
                self.loaded = False
                return httpx.Response(200, json={"status": "unloaded", "loaded": False})
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    def unloads(self) -> int:
        return sum(1 for m, h, p in self.calls if p == "/v1/unload")


async def _provider(env, name: str, base_url: str) -> str:
    r = await env.client.post(f"{API}/providers/", json={
        "name": name, "base_url": base_url, "default_model": "local-model",
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _handoff(env, on: bool) -> None:
    r = await env.client.patch(f"{API}/settings/thresholds", json={"llm_gpu_handoff": on})
    assert r.status_code == 200, r.text
    assert r.json()["llm_gpu_handoff"] is on


def test_the_setting_is_off_by_default_and_then_nothing_is_unloaded(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            r = await env.client.get(f"{API}/settings/thresholds")
            assert r.json()["llm_gpu_handoff"] is False
            strata = FakeStrata()
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            assert await llm_server.free_local_llm_servers() == []
            assert strata.calls == []  # not even a /health
    run(go())


def test_only_a_loaded_local_strata_is_unloaded_and_once_per_server(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = FakeStrata()
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            # Two provider rows on one server (say "Strata" and "llama.cpp"), an
            # LM Studio (its /health is a 404 here) and a remote API.
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")
            await _provider(env, "llama.cpp", "http://127.0.0.1:8080/v1/")
            await _provider(env, "LM Studio", "http://localhost:1234/v1")
            await _provider(env, "Remote", "https://api.example.com/v1")

            notes = await llm_server.free_local_llm_servers()
            assert notes == ["Unloaded Strata's model from the GPU"]
            assert strata.unloads() == 1
            assert not any(h == "api.example.com" for m, h, p in strata.calls)

            # Already unloaded: a /health per server, and nothing else.
            assert await llm_server.free_local_llm_servers() == []
            assert strata.unloads() == 1
    run(go())


def test_a_server_that_fails_to_unload_is_a_note(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"service": "strata", "loaded": True})
        return httpx.Response(503)

    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))
    note = asyncio.run(llm_server.unload_strata("http://127.0.0.1:8080/v1", label="Strata"))
    assert note == "Strata did not unload its model (HTTPStatusError); continuing"


def test_a_run_unloads_strata_at_the_handoff_and_after_captioning(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            fake, ds, plan_id = await _plan(env, monkeypatch)
            await _add_row(env, plan_id, "a knight")
            strata = FakeStrata()
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            provider_id = await _provider(env, "Strata", "http://127.0.0.1:8080/v1")
            import backend.ml.openai_compat_captioner as mod

            async def _caption(image_path, **kwargs):
                strata.loaded = True  # the first request reloads Strata by itself
                return STUB_CAPTION

            monkeypatch.setattr(mod, "caption_image", _caption)

            code, body = await _start(
                env, ds["id"], plan_id,
                ["handoff_to_comfy", "generate", "caption", "free_caption_model"],
                caption={"model": f"openai_compat:{provider_id}:local-model"},
            )
            assert code == 200, body
            done = await wait_for_run(env, body["id"])
            assert done["status"] == "completed", done
            by_key = {s["key"]: s for s in done["stages"]}
            assert "Unloaded Strata's model from the GPU" in by_key["handoff_to_comfy"]["summary"]
            assert by_key["free_caption_model"]["summary"] == "Unloaded Strata's model from the GPU"
            # The generate job found Strata already unloaded: no second unload before it.
            assert strata.unloads() == 2
    run(go())


def test_with_the_setting_off_a_run_leaves_strata_loaded_and_says_so(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            fake, ds, plan_id = await _plan(env, monkeypatch)
            await _add_row(env, plan_id, "a knight")
            strata = FakeStrata()
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            provider_id = await _provider(env, "Strata", "http://127.0.0.1:8080/v1")
            import backend.ml.openai_compat_captioner as mod

            async def _caption(image_path, **kwargs):
                return STUB_CAPTION

            monkeypatch.setattr(mod, "caption_image", _caption)

            code, body = await _start(
                env, ds["id"], plan_id, ["generate", "caption", "free_caption_model"],
                caption={"model": f"openai_compat:{provider_id}:local-model"},
            )
            assert code == 200, body
            done = await wait_for_run(env, body["id"])
            assert done["status"] == "completed", done
            # Off means exactly the pre-§9 behaviour: LM Studio's API, Strata's 404 for it.
            assert "no unload API" in _summary(done, "free_caption_model")
            assert not any(p == "/health" for m, h, p in strata.calls)
            assert strata.unloads() == 0
            assert strata.loaded is True
    run(go())


def test_a_generation_started_by_hand_unloads_strata_first(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            fake, ds, plan_id = await _plan(env, monkeypatch)
            await _add_row(env, plan_id, "a knight")
            strata = FakeStrata()
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            job = await _run(env, plan_id)
            assert job["status"] == "completed", job
            assert strata.unloads() == 1
            assert strata.loaded is False
    run(go())


def _summary(done: dict, key: str) -> str:
    return next(s["summary"] for s in done["stages"] if s["key"] == key) or ""


# ── M13 Phase 2: /v1/vram elastic shrink, fallback, unified LM Studio/Ollama, 409 guard ──


class ElasticFakeStrata(FakeStrata):
    """Strata 0.2.28 with `/v1/status`, `/v1/vram` (`reserve_mib: int | null`), and `/v1/unload`."""

    def __init__(self, host: str = "127.0.0.1:8080", *, loaded: bool = True, elastic: bool = True):
        super().__init__(host=host, loaded=loaded)
        self.elastic = elastic
        self.vram_requests: list[dict] = []
        self.reserve_mib: int | None = None

    def transport(self) -> httpx.MockTransport:
        base_handler = super().transport().handler

        def handler(request: httpx.Request) -> httpx.Response:
            netloc = request.url.netloc.decode()
            if netloc == self.host and request.url.path == "/v1/status":
                self.calls.append((request.method, netloc, request.url.path))
                return httpx.Response(200, json={
                    "service": "strata",
                    "loaded": self.loaded,
                    "auto_load": True,
                    "vram": {"elastic": self.elastic},
                })
            if netloc == self.host and request.url.path == "/v1/vram" and request.method == "POST":
                import json as _json

                self.calls.append((request.method, netloc, request.url.path))
                body = _json.loads(request.content.decode())
                self.vram_requests.append(body)
                if not self.elastic:
                    return httpx.Response(400, json={"error": {"message": "this engine cannot resize its VRAM use"}})
                self.reserve_mib = body.get("reserve_mib")
                if not self.loaded:
                    return httpx.Response(200, json={"status": "not loaded", "reserve_mib": self.reserve_mib})
                return httpx.Response(200, json={"status": "ok", "vram_free_mib": self.reserve_mib or 1536})
            return base_handler(request)

        return httpx.MockTransport(handler)


def test_elastic_strata_shrinks_and_restores_with_null_never_zero(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            # Before shrink: 1000 MiB free; after shrink: 6000 MiB free.
            free_seq = iter([1000, 6000])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_seq, 6000))
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500, used_pytorch_mb=500)
            assert forced is False
            assert any("Shrank Strata" in n for n in notes)
            assert strata.unloads() == 0
            # reserve_mib = used (500) + needed (3500) + headroom (1024) = 5024
            assert strata.vram_requests == [{"reserve_mib": 5024}]

            # When PyTorch is idle, restore sends null (startup reserve), never 0.
            await llm_server.restore_strata_vram_if_idle()
            assert strata.vram_requests[-1] == {"reserve_mib": None}
            assert strata.vram_requests[-1]["reserve_mib"] is None
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_insufficient_free_vram_after_shrink_resets_null_and_falls_back_to_unload(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            # Shrink reports 200, but actual CUDA free VRAM stays too low (1200 < 3500 + 512).
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 1200)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500, used_pytorch_mb=0)
            assert forced is True
            assert strata.unloads() == 1
            assert strata.loaded is False
            assert strata.vram_requests == [{"reserve_mib": 4524}, {"reserve_mib": None}]
            assert any("Unloaded Strata" in n for n in notes)
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_partial_shrink_retries_once_to_cover_wddm_accounting_gap(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            # Initial 2665 MiB -> first shrink (4524) frees ~970 MiB to 3635 (< 4012)
            # -> one adaptive retry (+889 shortfall => 5413) reaches 4700 (>= 4012) with no unload.
            free_seq = iter([2665, 3635, 4700])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_seq, 4700))
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500, used_pytorch_mb=0)
            assert forced is False
            assert strata.unloads() == 0
            assert strata.loaded is True
            assert strata.vram_requests == [{"reserve_mib": 4524}, {"reserve_mib": 5413}]
            assert any("Shrank Strata" in n and "5413" in n for n in notes)

            await llm_server.restore_strata_vram_if_idle()
            assert strata.vram_requests[-1] == {"reserve_mib": None}
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_partial_shrink_still_falls_back_to_unload_if_retry_stays_short(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            # First shrink makes slight progress (1000 -> 2000), retry still lands at 2500 (< 4012).
            free_seq = iter([1000, 2000, 2500])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_seq, 2500))
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500, used_pytorch_mb=0)
            assert forced is True
            assert strata.unloads() == 1
            assert strata.loaded is False
            assert strata.vram_requests == [
                {"reserve_mib": 4524},
                {"reserve_mib": 7048},
                {"reserve_mib": None},
            ]
            assert any("Unloaded Strata" in n for n in notes)
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_non_elastic_strata_falls_back_to_unload(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=False)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 500)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500)
            assert forced is True
            assert strata.vram_requests == []  # /v1/status reported elastic=False
            assert strata.unloads() == 1
            assert any("Unloaded Strata" in n for n in notes)
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_sufficient_free_vram_skips_handoff_for_non_exclusive_load(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            # 10,000 MiB already free > 3,500 + 1,024 headroom -> no-op.
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 10_000)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500)
            assert notes == [] and forced is False
            assert strata.calls == []
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_exclusive_pytorch_load_unloads_even_elastic_strata(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 20_000)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(17000, exclusive=True, reason="JoyCaption")
            assert forced is True
            assert strata.vram_requests == []
            assert strata.unloads() == 1
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_startup_and_shutdown_reset_strata_reserve_only_when_enabled(tmp_path, monkeypatch):
    llm_server.reset_state_for_tests()

    async def go():
        async with api_env(tmp_path) as env:
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            # Setting OFF: startup sends zero requests (Decision 10).
            await llm_server.on_startup()
            assert strata.calls == []

            # Setting ON: startup probes elastic Strata and resets reserve_mib to null.
            await _handoff(env, True)
            await llm_server.on_startup()
            assert strata.vram_requests == [{"reserve_mib": None}]

            # Shutdown resets any tracked shrunk server to null.
            llm_server._set_server_state("http://127.0.0.1:8080/v1", "shrunk", reserve_mib=4000)
            await llm_server.on_shutdown()
            assert strata.vram_requests == [{"reserve_mib": None}, {"reserve_mib": None}]
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_unified_lmstudio_and_ollama_unload_during_pytorch_handoff(tmp_path, monkeypatch):
    from backend.ml import device as _device

    llm_server.reset_state_for_tests()
    calls: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        netloc = request.url.netloc.decode()
        calls.append((request.method, netloc, request.url.path))
        if netloc == "localhost:1234":
            if request.url.path == "/api/v1/models":
                return httpx.Response(200, json={
                    "models": [{"key": "qwen", "loaded_instances": [{"id": "qwen"}]}],
                })
            if request.url.path == "/api/v1/models/unload":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404)
        if netloc == "localhost:11434":
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"name": "llava:latest"}]})
            if request.url.path == "/api/generate":
                return httpx.Response(200, json={"done": True})
        return httpx.Response(404)

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 500)
            await _provider(env, "LM Studio", "http://localhost:1234/v1")
            await _provider(env, "Remote", "https://api.example.com/v1")

            notes, forced = await llm_server.prepare_gpu_for_pytorch(3500)
            assert forced is False
            assert any("LM Studio" in n for n in notes)
            assert any("Ollama" in n for n in notes)
            assert not any(h == "api.example.com" for _, h, _ in calls)
            assert ("POST", "localhost:1234", "/api/v1/models/unload") in calls
            assert ("POST", "localhost:11434", "/api/generate") in calls
    try:
        run(go())
    finally:
        llm_server.reset_state_for_tests()


def test_prepare_gpu_for_local_llm_evicts_idle_pytorch_models(tmp_path, monkeypatch):
    from backend.ml import device as _device
    from backend.ml.model_manager import ModelEntry, model_manager

    llm_server.reset_state_for_tests()

    class _FakeModel:
        def __init__(self):
            self.moved = False

        def cpu(self):
            self.moved = True
            return self

    fake_model = _FakeModel()
    model_manager._registry["nsfw"] = ModelEntry(fake_model, None, vram_mb=1000)

    async def go():
        async with api_env(tmp_path) as env:
            monkeypatch.setattr(_device, "empty_cache", lambda: None)
            # Off: leaves idle PyTorch model alone.
            await llm_server.prepare_gpu_for_local_llm("http://127.0.0.1:8080/v1")
            assert "nsfw" in model_manager._registry

            # On, remote URL: still leaves idle PyTorch model alone.
            await _handoff(env, True)
            await llm_server.prepare_gpu_for_local_llm("https://api.example.com/v1")
            assert "nsfw" in model_manager._registry

            # On, local URL: evicts idle PyTorch model on GPU thread.
            await llm_server.prepare_gpu_for_local_llm("http://127.0.0.1:8080/v1")
            assert "nsfw" not in model_manager._registry
            assert fake_model.moved is True
    try:
        run(go())
    finally:
        model_manager._registry.pop("nsfw", None)
        llm_server.reset_state_for_tests()


def test_already_unloaded_strata_still_records_unloaded_state_and_normalizes_localhost(tmp_path, monkeypatch):
    from backend.ml import device as _device

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(host="127.0.0.1:8080", loaded=False, elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            threads: list[str] = []

            def _tracked_free():
                import threading

                threads.append(threading.current_thread().name)
                return 500

            monkeypatch.setattr(_device, "mem_free_mb", _tracked_free)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            # ComfyUI pre-generation handoff sees loaded=False and still records "unloaded".
            assert await llm_server.free_local_llm_servers() == []
            async with llm_server.exclusive_gpu_hold("ComfyUI generation (Plan)"):
                # Both 127.0.0.1 and localhost resolve to the same canonical local key!
                assert llm_server.active_exclusive_gpu_reason("http://127.0.0.1:8080/v1") == "ComfyUI generation (Plan)"
                assert llm_server.active_exclusive_gpu_reason("http://localhost:8080/v1") == "ComfyUI generation (Plan)"

            # Non-exclusive prepare runs mem_free_mb on the crucible-gpu thread (never event loop).
            llm_server.reset_state_for_tests()
            _notes, forced = await llm_server.prepare_gpu_for_pytorch(3500, exclusive=False)
            assert forced is False
            assert threads and all(t.startswith("crucible-gpu") for t in threads), threads

            # Exclusive prepare with already-unloaded Strata marks forced_unload=True.
            _notes, forced = await llm_server.prepare_gpu_for_pytorch(17000, exclusive=True)
            assert forced is True
            assert llm_server.server_was_unloaded("http://localhost:8080/v1")

    run(go())


def test_free_local_llm_servers_also_unloads_lmstudio_and_ollama_for_comfyui(tmp_path, monkeypatch):
    calls: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        netloc = request.url.netloc.decode()
        calls.append((request.method, netloc, request.url.path))
        if netloc == "localhost:1234":
            if request.url.path == "/api/v1/models":
                return httpx.Response(200, json={
                    "models": [{"key": "qwen", "loaded_instances": [{"id": "qwen"}]}],
                })
            if request.url.path == "/api/v1/models/unload":
                return httpx.Response(200, json={"ok": True})
        if netloc == "localhost:11434":
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"name": "llava:latest"}]})
            if request.url.path == "/api/generate":
                return httpx.Response(200, json={"done": True})
        return httpx.Response(404)

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))
            await _provider(env, "LM Studio", "http://localhost:1234/v1")
            notes = await llm_server.free_local_llm_servers()
            assert any("LM Studio" in n for n in notes)
            assert any("Ollama" in n for n in notes)

    run(go())


def test_unloading_state_blocks_409_in_flight_and_reverts_on_failure(monkeypatch):
    """Finding 2: while /v1/unload?wait=1 is in flight, server mode is 'unloading' and
    blocks new chats; if unload fails, mode reverts cleanly."""
    url = "http://127.0.0.1:8080/v1"
    seen_during_unload: list[str | None] = []

    class _SlowFailTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/unload":
                seen_during_unload.append(llm_server.active_exclusive_gpu_reason(url))
                return httpx.Response(503)
            return httpx.Response(404)

    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", _SlowFailTransport())

    async def go():
        note = await llm_server.unload_strata(url, label="Strata", reason="JoyCaption Beta One")
        assert "did not unload" in note
        assert seen_during_unload == ["JoyCaption Beta One"]
        # After failed unload, state reverted so chats are not stuck blocked.
        assert llm_server.active_exclusive_gpu_reason(url) is None

    run(go())


def test_turning_handoff_off_restores_shrunk_strata_before_clearing(tmp_path, monkeypatch):
    """Finding 4: disabling llm_gpu_handoff sends reserve_mib: null to any shrunk Strata."""
    from backend.ml import device as _device

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            free_seq = iter([1000, 6000])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_seq, 6000))
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            await llm_server.prepare_gpu_for_pytorch(3500)
            assert strata.reserve_mib == 4524

            await _handoff(env, False)
            assert strata.reserve_mib is None
            assert strata.vram_requests[-1] == {"reserve_mib": None}

    run(go())


def test_named_ollama_unload_reaches_non_loopback_while_general_handoff_skips_it(monkeypatch):
    """Finding 7: explicit run-stage ollama:<model> unload works on non-loopback hosts
    (e.g. host.docker.internal), while general handoff (name=None) still skips remote URLs."""
    from backend.config import settings

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        return httpx.Response(200, json={"models": [{"name": "llava"}]})

    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(settings, "ollama_base_url", "http://host.docker.internal:11434")

    # General handoff skips non-loopback Ollama.
    assert asyncio.run(llm_server.unload_ollama(name=None)) == ""
    assert calls == []

    # Explicit named unload during a run reaches it.
    note = asyncio.run(run_service._free_llm("ollama:llava"))
    assert "Unloaded llava" in note
    assert calls == [("POST", "http://host.docker.internal:11434/api/generate")]


def test_unreachable_local_servers_short_circuit_probes_and_run_in_parallel(tmp_path, monkeypatch):
    """Finding 8: a ConnectError on /v1/status skips /health and LM Studio /api/v1/models,
    and multiple local servers are probed concurrently."""
    from backend.ml import device as _device

    seen_paths: list[tuple[str, str]] = []
    in_flight = 0
    max_in_flight = 0

    class _DeadTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            seen_paths.append((request.url.netloc.decode(), request.url.path))
            try:
                await asyncio.sleep(0.05)
                raise httpx.ConnectError("connection refused", request=request)
            finally:
                in_flight -= 1

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            await _provider(env, "Dead1", "http://127.0.0.1:18081/v1")
            await _provider(env, "Dead2", "http://127.0.0.1:18082/v1")
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", _DeadTransport())
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 100)

            notes, forced = await llm_server.prepare_gpu_for_pytorch(500)
            assert notes == [] and forced is False
            # Each dead provider was hit only once (/v1/status), never /health or /api/v1/models.
            p1_paths = [p for h, p in seen_paths if h == "127.0.0.1:18081"]
            p2_paths = [p for h, p in seen_paths if h == "127.0.0.1:18082"]
            assert p1_paths == ["/v1/status"], seen_paths
            assert p2_paths == ["/v1/status"], seen_paths
            assert max_in_flight >= 2, f"expected parallel probes, max_in_flight={max_in_flight}"

    run(go())


def test_cpu_only_pytorch_skips_handoff_while_mps_proceeds(tmp_path, monkeypatch):
    """Finding 9: CPU-only PyTorch leaves local LLMs alone; Apple Silicon MPS proceeds."""
    from backend.ml import device as _device

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=False)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            monkeypatch.setattr(_device, "mem_free_mb", lambda: None)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            monkeypatch.setattr(_device, "get_device", lambda: "cpu")
            notes, forced = await llm_server.prepare_gpu_for_pytorch(500, exclusive=True)
            assert notes == [] and forced is False and strata.loaded is True and strata.calls == []

            monkeypatch.setattr(_device, "get_device", lambda: "mps")
            notes, forced = await llm_server.prepare_gpu_for_pytorch(500)
            assert forced is True and strata.loaded is False

    run(go())


def test_self_unloaded_shrunk_strata_resets_reserve_on_next_handoff_and_startup(tmp_path, monkeypatch):
    """Finding 10: if Strata unloaded itself while shrunk, its persisted reserve is reset
    before recording 'unloaded', and startup force_probe also resets unloaded elastic servers."""
    from backend.ml import device as _device

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = ElasticFakeStrata(elastic=True)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            free_seq = iter([1000, 6000])
            monkeypatch.setattr(_device, "mem_free_mb", lambda: next(free_seq, 6000))
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            await llm_server.prepare_gpu_for_pytorch(3500)
            assert strata.reserve_mib == 4524
            strata.loaded = False  # server unloaded itself

            await llm_server.free_local_llm_servers()
            assert strata.reserve_mib is None

            # Startup force_probe also clears a stranded reserve on an unloaded elastic Strata.
            llm_server.reset_state_for_tests()
            strata.reserve_mib = 4524
            await llm_server.on_startup()
            assert strata.reserve_mib is None

    run(go())


def test_strata_with_auto_load_false_is_left_loaded(tmp_path, monkeypatch):
    """Small Issue 5: Strata reporting auto_load=False is never unloaded (neither by
    free_local_llm_servers nor by prepare_gpu_for_pytorch)."""
    from backend.ml import device as _device

    class _NoAutoLoadStrata(ElasticFakeStrata):
        def transport(self) -> httpx.MockTransport:
            base = super().transport().handler

            def handler(request: httpx.Request) -> httpx.Response:
                if request.url.netloc.decode() == self.host and request.url.path == "/v1/status":
                    self.calls.append((request.method, self.host, request.url.path))
                    return httpx.Response(200, json={
                        "service": "strata",
                        "loaded": self.loaded,
                        "auto_load": False,
                        "vram": {"elastic": self.elastic},
                    })
                return base(request)

            return httpx.MockTransport(handler)

    async def go():
        async with api_env(tmp_path) as env:
            await _handoff(env, True)
            strata = _NoAutoLoadStrata(elastic=False)
            monkeypatch.setattr(run_service, "_LLM_TRANSPORT", strata.transport())
            monkeypatch.setattr(_device, "mem_free_mb", lambda: 500)
            await _provider(env, "Strata", "http://127.0.0.1:8080/v1")

            notes_comfy = await llm_server.free_local_llm_servers()
            assert any("auto_load is disabled" in n for n in notes_comfy)
            assert strata.unloads() == 0 and strata.loaded is True

            notes_pt, forced = await llm_server.prepare_gpu_for_pytorch(3500)
            assert forced is False
            assert any("auto_load is disabled" in n for n in notes_pt)
            assert strata.unloads() == 0 and strata.loaded is True

    run(go())


def test_unload_lmstudio_waits_for_in_flight_crucible_request_before_unloading(monkeypatch):
    from backend.services import llm_limiter

    unloaded_at: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/models":
            return httpx.Response(200, json={
                "models": [{"key": "gemma-4-e4b", "loaded_instances": [{"id": "gemma-4-e4b"}]}],
            })
        if request.url.path == "/api/v1/models/unload":
            unloaded_at.append("unload")
            return httpx.Response(200, json={"status": "unloaded"})
        return httpx.Response(404)

    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))

    async def go():
        llm_limiter.reset_for_tests()
        entered = asyncio.Event()
        finish_stream = asyncio.Event()

        async def active_chat():
            async with llm_limiter.slot(
                "lms-prov", 1, base_url="http://localhost:1234/v1", priority=llm_limiter.INTERACTIVE,
            ):
                entered.set()
                await finish_stream.wait()
                unloaded_at.append("stream_done")

        chat_task = asyncio.create_task(active_chat())
        await entered.wait()

        unload_task = asyncio.create_task(
            llm_server.unload_lmstudio("http://127.0.0.1:1234/v1", "", name=None)
        )
        await asyncio.sleep(0.03)
        # Unload must not fire while the Crucible chat holds the local LM Studio slot.
        assert unloaded_at == []

        finish_stream.set()
        note = await unload_task
        await chat_task
        assert note == "Unloaded 1 model from LM Studio"
        assert unloaded_at == ["stream_done", "unload"]

    run(go())


def test_unload_lmstudio_skips_unload_on_drain_timeout(monkeypatch):
    from backend.services import llm_limiter

    unload_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal unload_calls
        if request.url.path == "/api/v1/models":
            return httpx.Response(200, json={
                "models": [{"key": "gemma-4-e4b", "loaded_instances": [{"id": "gemma-4-e4b"}]}],
            })
        if request.url.path == "/api/v1/models/unload":
            unload_calls += 1
            return httpx.Response(200, json={"status": "unloaded"})
        return httpx.Response(404)

    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(llm_server, "_LMSTUDIO_DRAIN_TIMEOUT_S", 0.04)

    async def go():
        llm_limiter.reset_for_tests()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def stuck_chat():
            async with llm_limiter.slot("lms-prov", 1, base_url="http://127.0.0.1:1234/v1"):
                entered.set()
                await release.wait()

        chat_task = asyncio.create_task(stuck_chat())
        await entered.wait()

        note = await llm_server.unload_lmstudio("http://127.0.0.1:1234/v1", "", name=None)
        assert note == "Left LM Studio loaded (a request is still in flight); continuing"
        assert unload_calls == 0

        release.set()
        await chat_task

    run(go())
