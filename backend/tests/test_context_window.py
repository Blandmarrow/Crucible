"""The analyst chat's context window (M12): how `services/context_window.py` finds a
model's context size, the provider's typed size and its 0-means-detect rule, the
preview's `context` block, and the honest endings of a reply that outgrew the window
(`context`, `context_full`) against the fake LLM server."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from backend.services import analyst_context, chat_runner, context_window, run_service
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import LENGTH_TEXT, FakeLLM

BASE = "http://fake-llm.test/v1"


@pytest.fixture(autouse=True)
def _empty_cache():
    context_window._cache.clear()
    yield
    context_window._cache.clear()


def _provider(**kw) -> SimpleNamespace:
    return SimpleNamespace(**{"id": "p1", "base_url": BASE, "api_key": "", "context_tokens": None, **kw})


def _serve(monkeypatch, routes: dict[str, object], seen: list[str] | None = None) -> None:
    """Answer GETs by path from `routes` (a JSON body, or an int status); 404 otherwise."""
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request.url.path)
        body = routes.get(request.url.path)
        if body is None:
            return httpx.Response(404, json={"error": "no route"})
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, json=body)
    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(handler))


def _detect(provider, model="m"):
    return asyncio.run(context_window.detect(provider, model))


# --- Detection --------------------------------------------------------------------------


def test_a_typed_size_wins_and_asks_nothing(monkeypatch):
    seen: list[str] = []
    _serve(monkeypatch, {"/slots": [{"n_ctx": 8192}]}, seen)
    found = _detect(_provider(context_tokens=32768))
    assert (found.tokens, found.source) == (32768, "typed")
    assert seen == []


def test_slots_then_props_and_never_health(monkeypatch):
    seen: list[str] = []
    # Strata's /health once said 65,536 where every other route said 131,072.
    _serve(monkeypatch, {"/slots": [{"id": 0, "n_ctx": 131072}], "/props": {"default_generation_settings": {"n_ctx": 1}},
                         "/health": {"max_context": 65536, "service": "strata"}}, seen)
    found = _detect(_provider())
    assert (found.tokens, found.source) == (131072, "server")
    assert "/health" not in seen

    context_window._cache.clear()
    _serve(monkeypatch, {"/props": {"default_generation_settings": {"n_ctx": 16384}, "total_slots": 2}})
    assert _detect(_provider()).tokens == 16384


def test_the_models_own_entry_beats_the_servers_slots(monkeypatch):
    # llama-swap in front of several models: /slots is whichever is loaded.
    _serve(monkeypatch, {"/slots": [{"n_ctx": 4096}],
                         "/v1/models": {"data": [{"id": "other", "meta": {"n_ctx": 2048}},
                                                 {"id": "m", "context_length": 131072, "max_context_length": 999}]}})
    assert _detect(_provider()).tokens == 131072
    # meta.n_ctx first, and vLLM's max_model_len.
    context_window._cache.clear()
    _serve(monkeypatch, {"/v1/models": {"data": [{"id": "m", "meta": {"n_ctx": 8192}, "context_length": 1}]}})
    assert _detect(_provider()).tokens == 8192
    context_window._cache.clear()
    _serve(monkeypatch, {"/v1/models": {"data": [{"id": "m", "max_model_len": 32768}]}})
    assert _detect(_provider()).tokens == 32768


def test_lm_studio_reads_the_loaded_size_never_the_trained_maximum(monkeypatch):
    lms = {"object": "list", "data": [{"id": "m", "state": "loaded", "loaded_context_length": 4096,
                                       "max_context_length": 1048576}]}
    _serve(monkeypatch, {"/api/v0/models": lms})
    found = _detect(_provider())
    assert (found.tokens, found.source) == (4096, "server")

    context_window._cache.clear()
    lms["data"][0] = {"id": "m", "state": "not-loaded", "max_context_length": 1048576}
    found = _detect(_provider())
    assert (found.tokens, found.source) == (None, "not_loaded")
    # A model LM Studio does not list leaves the other routes to answer.
    context_window._cache.clear()
    _serve(monkeypatch, {"/api/v0/models": {"data": [{"id": "x", "state": "loaded"}]}, "/slots": [{"n_ctx": 2048}]})
    assert _detect(_provider()).tokens == 2048


@pytest.mark.parametrize("routes", [
    {},                                       # a remote API: nothing answers
    {"/slots": 500, "/props": ["not", "a", "dict"]},
    {"/slots": [{"n_ctx": True}], "/props": {"default_generation_settings": {"n_ctx": -1}}},
])
def test_no_usable_answer_is_unknown(monkeypatch, routes):
    _serve(monkeypatch, routes)
    found = _detect(_provider())
    assert (found.tokens, found.source, found.detail) == (None, "unknown", context_window.UNKNOWN_DETAIL)
    # A server that answers but reports nothing is asked again only after a while.
    expires, _ = context_window._cache[("p1", BASE, "m")]
    assert expires - context_window.time.monotonic() > context_window.UNKNOWN_TTL_S - 5


def test_an_unreachable_server_is_unknown_briefly_and_never_raises():
    # The autouse fixture refuses every LLM-server connection: not "reports nothing", but
    # "not running yet", so it is asked again soon.
    found = _detect(_provider())
    assert (found.source, found.detail) == ("unknown", context_window.UNREACHABLE_DETAIL)
    expires, _ = context_window._cache[("p1", BASE, "m")]
    assert expires - context_window.time.monotonic() <= context_window.UNREACHABLE_TTL_S


def test_the_fake_llm_reports_through_the_same_routes(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", fake.transport())
    assert _detect(_provider(), "fake-chat").source == "unknown"
    context_window._cache.clear()
    fake.slots_n_ctx = 8192
    assert _detect(_provider(), "fake-chat").tokens == 8192
    context_window._cache.clear()
    fake.n_ctx["fake-chat"] = 4096
    assert _detect(_provider(), "fake-chat").tokens == 4096


def test_answers_are_cached_and_forget_drops_them(monkeypatch):
    seen: list[str] = []
    _serve(monkeypatch, {"/slots": [{"n_ctx": 8192}]}, seen)
    _detect(_provider())
    first = len(seen)
    _detect(_provider())
    assert len(seen) == first  # cached
    _detect(_provider(base_url="http://other.test/v1"))
    assert len(seen) > first  # a new address is a new question
    asked = len(seen)
    context_window.forget("p1")
    _detect(_provider())
    assert len(seen) > asked


# --- The endings ------------------------------------------------------------------------


def test_length_ending_tells_max_tokens_from_a_full_context():
    kind, detail = chat_runner.length_ending(1000, 2048, 2048, None)
    assert kind == "length" and "Max tokens" in detail
    # Well under Max tokens, and the numbers reach the window: said for certain.
    kind, detail = chat_runner.length_ending(3900, 196, 2048, 4096)
    assert kind == "context_full" and "context of 4,096 tokens filled up" in detail
    # Well under Max tokens and well inside a known window: not the context, but the
    # server's own cap on a reply (llama.cpp's -n, a model's limit below Max tokens).
    kind, detail = chat_runner.length_ending(500, 196, 2048, 131072)
    assert kind == "length" and "server's own limit" in detail and "new chat" not in detail
    # Well under Max tokens with no window known: the context, hedged.
    kind, detail = chat_runner.length_ending(500, 196, 2048, None)
    assert kind == "context_full" and "probably" in detail
    # No usage from the server: both causes named.
    kind, detail = chat_runner.length_ending(None, None, 2048, 4096)
    assert kind == "length" and "Max tokens" in detail and "context" in detail


def test_overflow_phrases():
    from backend.ml.chat_stream import is_context_overflow

    for text in (
        "Error code: 400 - {'error': {'type': 'exceed_context_size_error'}}",
        "the request exceeds the available context size, try increasing it",
        # Strata 2026-12-08, measured: a 40,026-token prompt against 32,768.
        "Error code: 400 - request exceeds the context window: prompt (40026 tokens) leaves no room "
        "to answer in the context (32768); requests are never truncated",
        # LM Studio 2026-12-08, measured: sent mid-stream, after the request was accepted.
        "The number of tokens to keep from the initial prompt is greater than the context length "
        "(n_keep: 6020>= n_ctx: 4096). Try to load the model with a larger context length, or "
        "provide a shorter input.",
        "This model's maximum context length is 8192 tokens. However, you requested 9000 tokens.",
        "Error code: 400 - {'error': {'code': 'context_length_exceeded'}}",
        "Trying to keep the first 5000 tokens when context the overflows. However, the model is loaded "
        "with context length of only 4096 tokens, which is not enough.",
        "The input token count (1200000) exceeds the maximum number of tokens allowed (1048576).",
        "prompt is too long: 210000 tokens > 200000 maximum",
    ):
        assert is_context_overflow(Exception(text)), text
    for text in ("Rate limit reached", "Incorrect API key provided", "unknown fake marker", ""):
        assert not is_context_overflow(Exception(text)), text
    # The SDK's text is the message alone: the code or type can carry the case instead.
    coded = Exception("Error code: 400 - request too large")
    coded.code = "context_length_exceeded"
    assert is_context_overflow(coded)
    typed = Exception("Error code: 400 - bad request")
    typed.type = "exceed_context_size_error"
    assert is_context_overflow(typed)


async def _setup(env, **provider):
    ds = await env.create_dataset("ctx")
    await upload_image(env, ds["id"], name="a.png", data=png_bytes((30, 120, 30)))
    body = {"name": "p", "base_url": "http://localhost:9/v1", "default_model": "fake-chat", "max_tokens": 256, **provider}
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    prov = r.json()
    r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})
    return prov, r.json()["id"]


async def _final(env, chat_id: str, content: str) -> dict:
    from backend.tests.test_chat_send import _events

    r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return _events(r.text)[-1][1]


def test_a_refused_overflow_is_named_with_the_sizes(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _prov, chat_id = await _setup(env, context_tokens=4096)
            final = await _final(env, chat_id, "[[fake:overflow]]")
            assert (final["status"], final["error_kind"]) == ("error", "context")
            assert "too big for the model's context of 4,096 tokens" in final["error_detail"]
            # The server's own words stay, for whoever has to look into it.
            assert "exceeds the available context size" in final["error_detail"]

    run(scenario())


def test_a_reply_cut_off_by_a_full_context_is_not_blamed_on_max_tokens(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _prov, chat_id = await _setup(env)
            final = await _final(env, chat_id, "[[fake:context-full]]")
            assert (final["status"], final["error_kind"], final["content"]) == ("complete", "context_full", LENGTH_TEXT)
            assert "probably filled up" in final["error_detail"]
            # The Max tokens cut-off keeps its own wording.
            final = await _final(env, chat_id, "[[fake:length]]")
            assert (final["error_kind"], "Max tokens" in final["error_detail"]) == ("length", True)

    run(scenario())


# --- The provider's typed size and the preview ------------------------------------------


def test_typed_size_zero_detects_and_an_address_change_clears(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            prov, _chat = await _setup(env, context_tokens=0)
            assert prov["context_tokens"] is None  # 0 on create is "detect"
            url = f"{API}/providers/{prov['id']}"
            r = await env.client.post(f"{API}/providers/", json={"name": "q", "base_url": "http://x/v1", "context_tokens": 100})
            assert r.status_code == 422

            assert (await env.client.patch(url, json={"context_tokens": 8192})).json()["context_tokens"] == 8192
            assert (await env.client.patch(url, json={"name": "renamed"})).json()["context_tokens"] == 8192
            assert (await env.client.patch(url, json={"context_tokens": 0})).json()["context_tokens"] is None
            assert (await env.client.patch(url, json={"context_tokens": 511})).status_code == 422

            await env.client.patch(url, json={"context_tokens": 8192})
            r = await env.client.patch(url, json={"base_url": "http://localhost:10/v1"})
            assert r.json()["context_tokens"] is None  # a new server: detect again
            r = await env.client.patch(url, json={"base_url": "http://localhost:11/v1", "context_tokens": 4096})
            assert r.json()["context_tokens"] == 4096  # unless the same request sets one

            r = await env.client.get(f"{url}/context-window")
            assert r.json() == {"model": "fake-chat", "tokens": 4096, "source": "typed",
                                "detail": context_window.TYPED_DETAIL}
            assert (await env.client.get(f"{API}/providers/nope/context-window")).status_code == 404

    run(scenario())


def test_a_provider_update_drops_its_cached_answer(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            prov, _chat = await _setup(env)
            _serve(monkeypatch, {"/slots": [{"n_ctx": 8192}]})
            url = f"{API}/providers/{prov['id']}"
            assert (await env.client.get(f"{url}/context-window")).json()["tokens"] == 8192
            _serve(monkeypatch, {"/slots": [{"n_ctx": 16384}]})
            assert (await env.client.get(f"{url}/context-window")).json()["tokens"] == 8192  # cached
            await env.client.patch(url, json={"name": "renamed"})
            assert (await env.client.get(f"{url}/context-window")).json()["tokens"] == 16384

    run(scenario())


def test_the_preview_places_the_send_in_the_window(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            prov, chat_id = await _setup(env)
            preview = f"{API}/chats/{chat_id}/preview-context"
            url = f"{API}/providers/{prov['id']}"

            ctx = (await env.client.post(preview, json={"draft": "hi"})).json()["context"]
            assert (ctx["window"], ctx["source"], ctx["state"]) == (None, "unknown", "unknown")
            prompt = ctx["prompt"]
            assert prompt > 0 and ctx["reply_reserve"] == 256  # no tools offered: Max tokens alone

            await env.client.patch(url, json={"context_tokens": 100_000})
            ctx = (await env.client.post(preview, json={"draft": "hi"})).json()["context"]
            assert (ctx["window"], ctx["source"], ctx["state"]) == (100_000, "typed", "ok")

            # The request fits but the reply may not: tight.
            await env.client.patch(url, json={"context_tokens": max(512, prompt + 100)})
            ctx = (await env.client.post(preview, json={"draft": "hi"})).json()["context"]
            assert ctx["state"] == "tight"

            # The request alone is bigger than the window: over. A warning, never a refusal.
            await env.client.patch(url, json={"context_tokens": 512})
            ctx = (await env.client.post(preview, json={"draft": "x" * 4000})).json()["context"]
            assert ctx["state"] == "over" and ctx["prompt"] > 512

            # No provider, no meter.
            chat = await env.client.patch(f"{API}/chats/{chat_id}", json={"provider_id": None})
            assert chat.status_code == 200
            assert (await env.client.post(preview, json={"draft": "hi"})).json()["context"] is None

    run(scenario())


def test_tool_results_are_shown_but_do_not_make_a_send_tight():
    provider = SimpleNamespace(max_tokens=1000)
    tool_room = chat_runner.estimate_tokens(analyst_context.TOOL_TURN_MAX_CHARS)
    # An 8k model: room for the request and Max tokens, not for the tool results too.
    window = context_window.ContextWindow(8192, "server", "")
    plain = chat_runner.context_status(3000, provider, window, tools_offered=False)
    tools = chat_runner.context_status(3000, provider, window, tools_offered=True)
    assert (plain.reply_reserve, plain.tool_reserve, plain.state) == (1000, 0, "ok")
    assert (tools.reply_reserve, tools.tool_reserve, tools.state) == (1000, tool_room, "ok")
    assert 3000 + 1000 + tool_room > 8192  # counting them would have made it tight


# --- Finding 1 (Decision B): small context omits tools & unknown window retries once ---


def _install_ctx_limit(fake, n_ctx: int) -> None:
    import json
    from backend.tests.fake_llm import Reply

    real = fake._pick

    def pick(body):
        msgs_json = json.dumps(body.get("messages") or [])
        tools_json = json.dumps(body.get("tools") or [])
        tot = (len(msgs_json) + len(tools_json)) // 4
        if "data:image" not in msgs_json and tot > n_ctx:
            return Reply(
                status=400,
                error={
                    "error": {
                        "type": "exceed_context_size_error",
                        "code": 400,
                        "message": f"request ({tot} tokens) exceeds the available context size ({n_ctx} tokens)",
                    }
                },
            )
        return real(body)

    fake._pick = pick


def test_overflow_detail_advice_mentions_context_size_when_unknown():
    known = chat_runner.overflow_detail(8680, 4096, "exceeds")
    assert "4,096 tokens" in known
    assert "larger context" in known and "What gets sent" in known
    assert "Context size" not in known

    unknown = chat_runner.overflow_detail(8680, None, "exceeds")
    assert "larger context" in unknown
    assert "Context size" in unknown and "Settings → LLM Providers" in unknown
    assert "exceeds" in unknown


@pytest.mark.parametrize("n_ctx", [4096, 8192])
def test_known_small_context_omits_tools_and_skips_tool_probe(fake_llm, tmp_path, n_ctx):
    """Decision B (known window): a 4k/8k window omits tools before sending, records
    `tools_omitted_reason='context_window'`, and skips the wasted tool probe."""
    _install_ctx_limit(fake_llm, n_ctx)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("small-ctx")
            for i in range(3):
                await upload_image(env, ds["id"], name=f"r{i}.png", data=png_bytes((220, 20 + i, 20)))
            r = await env.client.post(f"{API}/providers/", json={
                "name": "small",
                "base_url": "http://localhost:9/v1",
                "default_model": "fake-vision",
                "max_tokens": 512,
                "context_tokens": n_ctx,
                "send_images": False,
            })
            assert r.status_code == 201, r.text
            prov = r.json()
            chat_id = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]

            # Preview reports tools omitted for context window right away.
            prev = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert prev["manifest"]["tools_offered"] == []
            assert prev["manifest"]["tools_omitted_reason"] == "context_window"

            # First and second sends complete with 0 tools and never run a tool probe.
            for prompt in ("hi", "what is wrong with my dataset?"):
                final = await _final(env, chat_id, prompt)
                assert final["status"] == "complete", final
                assert final["context_manifest"]["tools_offered"] == []
                assert final["context_manifest"]["tools_omitted_reason"] == "context_window"
            tool_probe_calls = [
                q for q in fake_llm.requests
                if "crucible_echo" in str(q["json"].get("tools") or "")
            ]
            assert tool_probe_calls == []

            # Turning every category off leaves only tiny doc tools, which DO fit 4k/8k.
            all_off = {c: False for c in (
                "numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images",
            )}
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": all_off})
            prev_off = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert prev_off["manifest"]["tools_omitted_reason"] is None
            final_off = await _final(env, chat_id, "hi")
            assert final_off["status"] == "complete", final_off
            assert set(final_off["context_manifest"]["tools_offered"]) == {"search_docs", "read_doc"}
            assert final_off["context_manifest"]["tools_omitted_reason"] is None

    run(scenario())


def test_unknown_small_context_retries_once_without_tools_on_round0_overflow(fake_llm, tmp_path):
    """Decision B (unknown window): when the server rejects round 0 with tools for
    exceeding context, chat retries once without tools and records `tools_omitted_reason`."""
    _install_ctx_limit(fake_llm, 4096)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("unknown-small")
            for i in range(3):
                await upload_image(env, ds["id"], name=f"r{i}.png", data=png_bytes((220, 20 + i, 20)))
            r = await env.client.post(f"{API}/providers/", json={
                "name": "unknown-4k",
                "base_url": "http://localhost:9/v1",
                "default_model": "fake-vision",
                "max_tokens": 512,
                "send_images": False,
            })
            assert r.status_code == 201, r.text
            prov = r.json()
            chat_id = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]

            # First send probes tools (small -> passes), overflows with tools, retries once without tools.
            final = await _final(env, chat_id, "hi")
            assert final["status"] == "complete", final
            assert final["context_manifest"]["tools_offered"] == []
            assert final["context_manifest"]["tools_omitted_reason"] == "context_window"

            # When even the tool-free prompt overflows, retry stops cleanly and reports context error.
            _install_ctx_limit(fake_llm, 100)
            failed = await _final(env, chat_id, "still too big")
            assert (failed["status"], failed["error_kind"]) == ("error", "context")
            assert "Context size" in failed["error_detail"]

    run(scenario())
