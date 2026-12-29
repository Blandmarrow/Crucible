"""The fake LLM server's own tests (`fake_llm.py`), driven through the real OpenAI SDK.

`openai` is in `requirements-ci.txt` so that these run in CI: a fake checked only
against a hand-made stand-in of the SDK could drift from what the SDK parses.
"""
import asyncio
import threading
import time

import httpx
import openai
import pytest

from backend.ml import openai_compat_captioner
from backend.tests.fake_llm import (
    CONTENT_GROUPS_PHRASES_TEXT,
    CONTENT_GROUPS_TEXT,
    FAKE_REPLY,
    LENGTH_TEXT,
    NOTES_MALFORMED_TEXT,
    NOTES_TEXT,
    REFUSAL_TEXT,
    FakeLLM,
    Reply,
    ToolCall,
    serve,
)

MSG = [{"role": "user", "content": "Hello"}]


def _say(text: str) -> list[dict]:
    return [{"role": "system", "content": "You are a test."}, {"role": "user", "content": text}]


async def _complete(client, messages=MSG, **kw):
    async with client:
        return await client.chat.completions.create(model="fake-chat", messages=messages, **kw)


async def _stream(client, messages=MSG, **kw):
    """Every chunk of a streamed reply, and the text it adds up to."""
    async with client:
        stream = await client.chat.completions.create(model="fake-chat", messages=messages, stream=True, **kw)
        chunks = [c async for c in stream]
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    return chunks, text


def test_lists_its_models():
    fake = FakeLLM()

    async def go():
        async with fake.openai_client() as client:
            return [m.id async for m in client.models.list()]

    assert asyncio.run(go()) == ["fake-chat", "fake-vision"]


def test_the_default_reply_plain_and_streamed():
    fake = FakeLLM()
    resp = asyncio.run(_complete(fake.openai_client()))
    assert resp.choices[0].message.content == FAKE_REPLY
    assert resp.choices[0].finish_reason == "stop"
    assert resp.usage.completion_tokens > 0

    chunks, text = asyncio.run(_stream(fake.openai_client()))
    assert text == FAKE_REPLY
    assert len([c for c in chunks if c.choices and c.choices[0].delta.content]) > 1
    assert chunks[-1].choices[0].finish_reason == "stop"
    assert all(c.usage is None for c in chunks)  # usage only when asked for
    assert fake.endings == ["done", "done"]


def test_a_stream_reports_usage_when_asked_and_no_usage_suppresses_it():
    fake = FakeLLM()
    chunks, _ = asyncio.run(_stream(fake.openai_client(), stream_options={"include_usage": True}))
    assert chunks[-1].choices == [] and chunks[-1].usage.total_tokens > 0

    chunks, _ = asyncio.run(_stream(fake.openai_client(), _say("[[fake:no-usage]] hi"),
                                    stream_options={"include_usage": True}))
    assert all(c.usage is None for c in chunks)
    resp = asyncio.run(_complete(fake.openai_client(), _say("[[fake:no-usage]] hi")))
    assert resp.usage is None


def test_cached_input_is_reported_only_when_scripted():
    """Through the real client, so `chat_stream.cached_tokens` is read off the object the
    SDK builds, not off a stand-in."""
    from backend.ml.chat_stream import cached_tokens

    fake = FakeLLM()
    chunks, _ = asyncio.run(_stream(fake.openai_client(), stream_options={"include_usage": True}))
    assert cached_tokens(chunks[-1].usage) is None
    chunks, _ = asyncio.run(_stream(fake.openai_client(), _say("[[fake:cached]] " + "word " * 40),
                                    stream_options={"include_usage": True}))
    assert cached_tokens(chunks[-1].usage) == 12
    resp = asyncio.run(_complete(fake.openai_client(), _say("[[fake:cached]] " + "word " * 40)))
    assert cached_tokens(resp.usage) == 12


def test_usage_counts_message_text_not_image_bytes():
    fake = FakeLLM()
    image = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * 40_000}}
    messages = [{"role": "user", "content": [{"type": "text", "text": "x" * 40}, image]}]
    assert asyncio.run(_complete(fake.openai_client(), messages)).usage.prompt_tokens == 10


@pytest.mark.parametrize(("marker", "text", "finish"), [
    ("refusal", REFUSAL_TEXT, "stop"),
    ("empty", "", "stop"),
    ("length", LENGTH_TEXT, "length"),
    ("context-full", LENGTH_TEXT, "length"),
    ("notes", NOTES_TEXT, "stop"),
    ("notes-malformed", NOTES_MALFORMED_TEXT, "stop"),
    ("content-groups", CONTENT_GROUPS_TEXT, "stop"),
    ("content-groups-phrases", CONTENT_GROUPS_PHRASES_TEXT, "stop"),
])
def test_text_presets_plain_and_streamed(marker, text, finish):
    fake = FakeLLM()
    resp = asyncio.run(_complete(fake.openai_client(), _say(f"[[fake:{marker}]] go")))
    assert (resp.choices[0].message.content or "") == text
    assert resp.choices[0].finish_reason == finish
    chunks, streamed = asyncio.run(_stream(fake.openai_client(), _say(f"[[fake:{marker}]] go")))
    assert streamed == text
    assert chunks[-1].choices[0].finish_reason == finish


def test_length_spends_max_tokens_and_a_full_context_does_not():
    fake = FakeLLM()
    cut = asyncio.run(_complete(fake.openai_client(), _say("[[fake:length]] go"), max_tokens=300))
    assert cut.usage.completion_tokens == 300
    full = asyncio.run(_complete(fake.openai_client(), _say("[[fake:context-full]] go"), max_tokens=300))
    assert full.usage.completion_tokens < 300


def test_a_context_overflow_is_llama_cpps_400():
    fake = FakeLLM()
    with pytest.raises(openai.BadRequestError) as err:
        asyncio.run(_complete(fake.openai_client(), _say("[[fake:overflow]] go")))
    assert "exceeds the available context size" in str(err.value)
    assert err.value.type == "exceed_context_size_error"


def test_context_sizes_are_served_only_when_set():
    async def get(fake, path):
        async with httpx.AsyncClient(transport=fake.transport()) as client:
            return await client.get(f"http://fake-llm.test{path}")

    fake = FakeLLM()
    assert asyncio.run(get(fake, "/slots")).status_code == 404
    assert "meta" not in asyncio.run(get(fake, "/v1/models")).json()["data"][0]
    fake.slots_n_ctx = 8192
    fake.n_ctx["fake-chat"] = 4096
    assert asyncio.run(get(fake, "/slots")).json()[0]["n_ctx"] == 8192
    assert asyncio.run(get(fake, "/props")).json()["default_generation_settings"]["n_ctx"] == 8192
    assert asyncio.run(get(fake, "/v1/models")).json()["data"][0]["meta"] == {"n_ctx": 4096}


def test_a_marker_counts_only_in_the_last_user_message():
    fake = FakeLLM()
    messages = [
        {"role": "user", "content": "[[fake:refusal]] earlier"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [{"type": "text", "text": "now"},
                                     {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}]},
    ]
    resp = asyncio.run(_complete(fake.openai_client(), messages))
    assert resp.choices[0].message.content == FAKE_REPLY


def test_an_unknown_marker_is_a_400_naming_it():
    fake = FakeLLM()
    with pytest.raises(openai.BadRequestError, match=r"\[\[fake:refusel\]\]"):
        asyncio.run(_complete(fake.openai_client(), _say("[[fake:refusel]]")))


TOOLS = [{"type": "function", "function": {"name": "get_findings", "parameters": {"type": "object"}}}]


def test_the_tool_marker_calls_the_first_tool_plain_and_streamed():
    fake = FakeLLM()
    resp = asyncio.run(_complete(fake.openai_client(), _say("[[fake:tool]]"), tools=TOOLS))
    call = resp.choices[0].message.tool_calls[0]
    assert (call.function.name, call.function.arguments) == ("get_findings", "{}")
    assert resp.choices[0].finish_reason == "tool_calls"

    chunks, _ = asyncio.run(_stream(fake.openai_client(), _say("[[fake:tool]]"), tools=TOOLS))
    deltas = [tc for c in chunks if c.choices for tc in (c.choices[0].delta.tool_calls or [])]
    assert deltas[0].function.name == "get_findings"
    assert "".join(d.function.arguments or "" for d in deltas) == "{}"
    assert chunks[-1].choices[0].finish_reason == "tool_calls"


def test_the_search_visual_marker_calls_search_visual_when_offered():
    fake = FakeLLM()
    visual_tools = [{"type": "function", "function": {"name": "search_visual", "parameters": {"type": "object"}}}]
    expected_args = '{"example_images": [1], "strictness": "balanced"}'

    resp = asyncio.run(_complete(fake.openai_client(), _say("[[fake:search-visual]]"), tools=visual_tools))
    call = resp.choices[0].message.tool_calls[0]
    assert (call.function.name, call.function.arguments) == ("search_visual", expected_args)
    assert resp.choices[0].finish_reason == "tool_calls"

    chunks, _ = asyncio.run(_stream(fake.openai_client(), _say("[[fake:search-visual]]"), tools=visual_tools))
    deltas = [tc for c in chunks if c.choices for tc in (c.choices[0].delta.tool_calls or [])]
    assert deltas[0].function.name == "search_visual"
    assert "".join(d.function.arguments or "" for d in deltas) == expected_args
    assert chunks[-1].choices[0].finish_reason == "tool_calls"

    # Without `search_visual` offered, it returns a clear fallback message instead of calling it.
    fallback = asyncio.run(_complete(fake.openai_client(), _say("[[fake:search-visual]]"), tools=TOOLS))
    assert not fallback.choices[0].message.tool_calls
    assert "search_visual" in (fallback.choices[0].message.content or "")


def test_the_near_dupes_marker_calls_find_near_duplicates_when_offered():
    fake = FakeLLM()
    nd_tools = [{"type": "function", "function": {"name": "find_near_duplicates", "parameters": {"type": "object"}}}]
    expected_args = '{"similarity_min": 0.96}'

    resp = asyncio.run(_complete(fake.openai_client(), _say("[[fake:near-dupes]]"), tools=nd_tools))
    call = resp.choices[0].message.tool_calls[0]
    assert (call.function.name, call.function.arguments) == ("find_near_duplicates", expected_args)
    assert resp.choices[0].finish_reason == "tool_calls"

    fallback = asyncio.run(_complete(fake.openai_client(), _say("[[fake:near-dupes]]"), tools=TOOLS))
    assert not fallback.choices[0].message.tool_calls
    assert "find_near_duplicates" in (fallback.choices[0].message.content or "")


def test_a_scripted_tool_call_streams_its_arguments_in_fragments():
    fake = FakeLLM()
    args = '{"filter": {"captioned": false}, "limit": 20}'
    fake.replies.append(Reply(text="", tool_calls=[ToolCall("sample_captions", args)], finish_reason="tool_calls"))
    chunks, _ = asyncio.run(_stream(fake.openai_client()))
    frags = [tc.function.arguments for c in chunks if c.choices
             for tc in (c.choices[0].delta.tool_calls or []) if tc.function.arguments]
    assert len(frags) == 2 and "".join(frags) == args


def test_a_tool_answer_is_answered_in_text_even_under_the_tool_marker():
    """A trailing `tool` message gets text quoting it, ahead of the user's marker, so a
    `[[fake:tool]]` round trip ends instead of calling the tool forever."""
    fake = FakeLLM()
    messages = [
        {"role": "user", "content": "[[fake:tool]]"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_fake_0", "type": "function", "function": {"name": "get_findings", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_fake_0", "content": "3 findings"},
    ]
    resp = asyncio.run(_complete(fake.openai_client(), messages, tools=TOOLS))
    assert resp.choices[0].message.content == "The tool returned: 3 findings"
    assert not resp.choices[0].message.tool_calls


def test_the_probe_tool_is_called_with_the_word_asked_for():
    """The analyst's tool-call probe passes against the fake with no scripting, since
    e2e cannot script replies: an offered `crucible_echo` is called with the prompt's word."""
    fake = FakeLLM()
    echo = [{"type": "function", "function": {"name": "crucible_echo", "parameters": {"type": "object"}}}]
    resp = asyncio.run(_complete(
        fake.openai_client(), _say("Call the crucible_echo tool with the word 'ember'."), tools=echo))
    call = resp.choices[0].message.tool_calls[0]
    assert (call.function.name, call.function.arguments) == ("crucible_echo", '{"word": "ember"}')
    # Without the probe's tool on offer, an unmarked message is the plain reply.
    resp = asyncio.run(_complete(fake.openai_client(), _say("with the word 'ember'"), tools=TOOLS))
    assert resp.choices[0].message.content == FAKE_REPLY


@pytest.mark.parametrize(("marker", "exc"), [
    ("429", openai.RateLimitError),
    ("500", openai.InternalServerError),
    ("401", openai.AuthenticationError),
])
def test_error_markers_raise_the_sdks_own_errors(marker, exc):
    fake = FakeLLM()
    with pytest.raises(exc) as raised:
        asyncio.run(_complete(fake.openai_client(), _say(f"[[fake:{marker}]]")))
    # The SDK read the OpenAI-shaped body, not just the status.
    assert "(fake)" in raised.value.message
    assert raised.value.body["type"]
    with pytest.raises(exc):
        asyncio.run(_stream(fake.openai_client(), _say(f"[[fake:{marker}]]")))


def test_scripted_replies_come_first_and_in_order():
    fake = FakeLLM()
    fake.replies.extend([Reply(text="one"), Reply(text="two")])
    texts = [asyncio.run(_complete(fake.openai_client(), _say("[[fake:refusal]]"))).choices[0].message.content
             for _ in range(3)]
    assert texts == ["one", "two", REFUSAL_TEXT]


def test_a_logprobs_request_gets_a_confident_yes_and_a_script_overrides_it():
    fake = FakeLLM()
    r = asyncio.run(_complete(fake.openai_client(), MSG, logprobs=True, top_logprobs=20))
    ch = r.choices[0]
    assert ch.message.content == "yes"
    (tok,) = ch.logprobs.content
    assert tok.token == "yes" and [t.token for t in tok.top_logprobs] == ["yes", "no"]
    # Without logprobs asked for, the plain default.
    assert asyncio.run(_complete(fake.openai_client())).choices[0].logprobs is None
    # A scripted reply wins, plain and streamed, and carries its own logprobs.
    own = [{"token": "no", "logprob": -0.1, "top_logprobs": [{"token": "no", "logprob": -0.1}]}]
    fake.replies.append(Reply(text="no", logprobs=own))
    r = asyncio.run(_complete(fake.openai_client(), MSG, logprobs=True))
    assert r.choices[0].logprobs.content[0].token == "no"
    fake.replies.append(Reply(text="no", logprobs=own))
    chunks, _ = asyncio.run(_stream(fake.openai_client(), MSG, logprobs=True))
    assert [c.choices[0].logprobs.content[0].token for c in chunks if c.choices and c.choices[0].logprobs] == ["no"]


def test_every_request_is_recorded_with_its_body_and_headers():
    fake = FakeLLM()
    asyncio.run(_complete(fake.openai_client(api_key="sk-secret"), _say("sentinel-ABC")))
    (req,) = fake.requests
    assert req["path"] == "/v1/chat/completions"
    assert req["json"]["messages"][1]["content"] == "sentinel-ABC"
    assert req["headers"]["authorization"] == "Bearer sk-secret"
    assert fake.endings == ["done"]


def test_reading_the_record_is_not_recorded_and_other_models_paths_are_404():
    fake = FakeLLM()

    async def go():
        async with httpx.AsyncClient(transport=fake.transport(), base_url="http://llm") as client:
            await client.post("/v1/chat/completions", json={"model": "m", "messages": MSG})
            record = (await client.get("/_fake/requests")).json()
            # LM Studio's own listing, which `run_service` unloads through, is not OpenAI's.
            lmstudio = await client.get("/api/v1/models")
            return record, lmstudio.status_code

    record, status = asyncio.run(go())
    assert [r["path"] for r in record] == ["/v1/chat/completions"]
    assert status == 404
    assert [r["path"] for r in fake.requests] == ["/v1/chat/completions", "/api/v1/models"]


def test_the_httpx_transport_serves_plain_httpx_callers_plain_and_streamed():
    fake = FakeLLM()

    async def go():
        async with httpx.AsyncClient(transport=fake.transport(), base_url="http://llm") as client:
            models = (await client.get("/v1/models")).json()
            async with client.stream("POST", "/v1/chat/completions",
                                     json={"model": "m", "messages": MSG, "stream": True}) as resp:
                lines = [line async for line in resp.aiter_lines() if line]
            return models, lines

    models, lines = asyncio.run(go())
    assert [m["id"] for m in models["data"]] == ["fake-chat", "fake-vision"]
    assert lines[-1] == "data: [DONE]"
    assert fake.endings == ["done"]


# ── Slow replies, stalls and the client leaving ──────────────────────────────

def test_a_stall_ends_cleanly_when_the_caller_gives_up():
    fake = FakeLLM()
    fake.replies.append(Reply(text="x" * 64, stall_after=2))
    received: list[str] = []

    async def go():
        async with fake.openai_client() as client:
            stream = await client.chat.completions.create(model="fake-chat", messages=MSG, stream=True)

            async def read():
                async for c in stream:
                    if c.choices and c.choices[0].delta.content:
                        received.append(c.choices[0].delta.content)

            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(read(), 0.3)

    asyncio.run(go())
    assert "".join(received) == "x" * 16  # two chunks of eight, then nothing
    assert fake.endings == ["client_gone"]


def test_closing_a_stream_early_is_recorded_as_the_client_leaving():
    fake = FakeLLM()

    async def go():
        async with fake.openai_client() as client:
            stream = await client.chat.completions.create(model="fake-chat", messages=MSG, stream=True)
            seen = 0
            async for _ in stream:
                seen += 1
                if seen == 2:
                    break
            await stream.close()

    asyncio.run(go())
    assert fake.endings == ["client_gone"]


@pytest.mark.parametrize("stream", [True, False])
def test_the_clients_read_timeout_is_honoured_in_process(stream):
    # A mock transport ignores timeouts on its own; a phase 2 idle-timeout test needs it.
    fake = FakeLLM()
    fake.replies.append(Reply(text="x" * 64, stall_after=1, stall_seconds=5))
    started = time.monotonic()
    with pytest.raises(openai.APITimeoutError):
        if stream:
            asyncio.run(_stream(fake.openai_client(timeout=0.2)))
        else:
            asyncio.run(_complete(fake.openai_client(timeout=0.2)))
    assert time.monotonic() - started < 2
    assert fake.endings == ["client_gone"]


def test_a_short_stall_times_out_and_ends_the_stream_unfinished():
    fake = FakeLLM()
    fake.replies.append(Reply(text="x" * 64, stall_after=1, stall_seconds=0.05))
    chunks, text = asyncio.run(_stream(fake.openai_client()))
    assert text == "x" * 8
    assert all(c.choices[0].finish_reason is None for c in chunks if c.choices)
    assert fake.endings == ["timeout"]


def test_a_plain_stall_that_runs_out_drops_the_connection():
    fake = FakeLLM()
    fake.replies.append(Reply(stall_after=0, stall_seconds=0.05))
    with pytest.raises(openai.APIConnectionError):
        asyncio.run(_complete(fake.openai_client()))
    assert fake.endings == ["timeout"]


@pytest.mark.parametrize("reply", [
    Reply(text="", tool_calls=[ToolCall("t")], finish_reason="tool_calls", stall_after=0, stall_seconds=0.05),
    Reply(text="x" * 16, stall_after=9, stall_seconds=0.05),  # past the text: stall after all of it
])
def test_a_stall_needs_no_text_to_stall_before(reply):
    fake = FakeLLM()
    fake.replies.append(reply)
    chunks, text = asyncio.run(_stream(fake.openai_client()))
    assert text == reply.text
    assert all(c.choices[0].finish_reason is None and not c.choices[0].delta.tool_calls
               for c in chunks if c.choices)
    assert fake.endings == ["timeout"]


@pytest.mark.parametrize("stream", [True, False])
def test_slow_spaces_the_reply_plain_or_streamed(stream):
    fake = FakeLLM()
    fake.replies.append(Reply(text="x" * 32, chunk_delay=0.03))  # four chunks, three gaps
    started = time.monotonic()
    if stream:
        _, text = asyncio.run(_stream(fake.openai_client()))
    else:
        text = asyncio.run(_complete(fake.openai_client())).choices[0].message.content
    assert text == "x" * 32
    assert time.monotonic() - started >= 0.08


def test_the_fixture_routes_make_client_to_the_fake(fake_llm, tmp_path):
    from PIL import Image

    path = tmp_path / "a.png"
    Image.new("RGB", (16, 16), (200, 30, 30)).save(path)
    caption = asyncio.run(openai_compat_captioner.caption_image(
        str(path), base_url="http://ignored/v1", api_key="k", model_name="fake-vision"))
    assert caption == openai_compat_captioner.CaptionResult(FAKE_REPLY, truncated=False)
    (req,) = fake_llm.requests
    parts = req["json"]["messages"][0]["content"]
    assert parts[0]["type"] == "image_url"


# ── Over a real socket ───────────────────────────────────────────────────────

@pytest.fixture
def served():
    fake = FakeLLM()
    server = serve(fake, port=0, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake, f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


def _socket_client(url: str, timeout: float = 10):
    return openai.AsyncOpenAI(base_url=url, api_key="k", max_retries=0, timeout=timeout)


def _await_ending(fake: FakeLLM, count: int = 1) -> None:
    """A socket handler records its ending on its own thread, after the client returns."""
    deadline = time.monotonic() + 5
    while len(fake.endings) < count and time.monotonic() < deadline:
        time.sleep(0.05)


def test_a_real_socket_streams_to_the_sdk(served):
    fake, url = served
    chunks, text = asyncio.run(_stream(_socket_client(url), stream_options={"include_usage": True}))
    assert text == FAKE_REPLY
    assert chunks[-1].usage is not None
    assert asyncio.run(_complete(_socket_client(url))).choices[0].message.content == FAKE_REPLY
    assert httpx.get(url.removesuffix("/v1") + "/_fake/requests").json()[0]["path"] == "/v1/chat/completions"
    _await_ending(fake, 2)
    assert fake.endings == ["done", "done"]


def test_a_stalled_socket_stream_ends_when_the_client_leaves(served):
    fake, url = served
    fake.replies.append(Reply(text="x" * 64, stall_after=2))

    async def go():
        client = _socket_client(url)
        try:
            stream = await client.chat.completions.create(model="fake-chat", messages=MSG, stream=True)

            async def read():
                async for _ in stream:
                    pass

            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(read(), 0.3)
        finally:
            await client.close()

    asyncio.run(go())
    _await_ending(fake)
    assert fake.endings == ["client_gone"]
    # The stall held no lock: the server still answers.
    assert asyncio.run(_complete(_socket_client(url))).choices[0].message.content == FAKE_REPLY


@pytest.mark.parametrize("stream", [True, False])
def test_a_socket_read_timeout_raises_what_the_in_process_one_does(served, stream):
    fake, url = served
    fake.replies.append(Reply(text="x" * 64, stall_after=1, stall_seconds=5))
    client = _socket_client(url, timeout=0.2)
    with pytest.raises(openai.APITimeoutError):
        asyncio.run(_stream(client) if stream else _complete(client))
    _await_ending(fake)
    assert fake.endings == ["client_gone"]
