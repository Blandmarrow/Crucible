"""Sending an analyst chat message and streaming its reply (M12 phase 2b), against the
fake LLM server: the stream, usage, errors and time limits, budgets, cancel, the
startup sweep, a dataset delete mid-reply, and the provider limit shared with captioning.
"""
import asyncio
import json
import logging

import pytest
from sqlalchemy import select

from backend.models import ChatMessage, Image, LlmUsage, OpenAIProvider
from backend.services import chat_runner, llm_limiter
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import FAKE_REPLY, LENGTH_TEXT, Reply

SECRET = "sk-test-SECRET-key-1234"


def _events(body: str) -> list[tuple[str, dict]]:
    """An SSE body as (event, data) pairs."""
    out = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        event, data = None, None
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
        if event:
            out.append((event, data))
    return out


async def _setup(env, *, billed: bool | None = None, max_tokens: int = 256, max_concurrent: int = 1,
                 default_model: str = "fake-chat", model: str = "", seed_probes: bool = True) -> tuple[dict, dict, str]:
    """A dataset with one uncaptioned image, a provider, and a chat on it."""
    ds = await env.create_dataset("send")
    await upload_image(env, ds["id"], name="a.png", data=png_bytes((120, 30, 30)))
    body = {"name": f"p{billed}", "base_url": "http://localhost:9/v1", "api_key": SECRET,
            "default_model": default_model, "max_tokens": max_tokens, "max_concurrent": max_concurrent}
    if billed is not None:
        body["billed"] = billed
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    prov = r.json()
    if seed_probes:
        eff_model = model or default_model
        if eff_model:
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                assert row is not None
                entry = {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}
                row.tools_probe = {eff_model: dict(entry)}
                row.vision_probe = {eff_model: dict(entry)}
                await db.commit()
    r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"], "model": model})
    return ds, prov, r.json()["id"]


async def _send(env, chat_id: str, content: str):
    r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": content})
    return r, (_events(r.text) if r.status_code == 200 else [])


async def _usage(env) -> list[LlmUsage]:
    async with env.Session() as db:
        return list((await db.execute(select(LlmUsage).order_by(LlmUsage.id))).scalars().all())


def test_a_reply_streams_and_is_stored(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            r, events = await _send(env, chat_id, "What should I fix first?")
            assert r.status_code == 200, r.text
            names = [e for e, _ in events]
            assert names[0] == "start" and names[-1] == "done" and "usage" in names
            assert "".join(d["text"] for e, d in events if e == "delta") == FAKE_REPLY
            final = events[-1][1]
            assert (final["status"], final["content"], final["model"]) == ("complete", FAKE_REPLY, "fake-chat")
            assert final["tokens_in"] > 0 and final["tokens_out"] > 0 and final["tokens_estimated"] is False
            # The dataset has open findings, so Crucible fills the strip itself.
            assert final["related_findings"]

            req = fake_llm.requests[-1]["json"]
            assert req["stream"] is True and req["stream_options"] == {"include_usage": True}
            assert req["model"] == "fake-chat" and req["max_tokens"] == 256
            assert [m["role"] for m in req["messages"]] == ["system", "user"]
            assert req["messages"][-1]["content"] == "What should I fix first?"

            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert detail["title"] == "What should I fix first?"
            assert [(m["role"], m["status"]) for m in detail["messages"]] == [("user", "complete"), ("assistant", "complete")]
            # A free local provider: the reply's manifest records what its context sent.
            assert detail["messages"][1]["context_manifest"]["categories"]["identity"]["sent"] is True
            (usage,) = await _usage(env)
            assert (usage.chat_id, usage.provider_id, usage.billed, usage.estimated) == (chat_id, prov["id"], False, False)
            assert usage.day == chat_runner.local_day()

            # The next message carries the history.
            await _send(env, chat_id, "And then?")
            roles = [m["role"] for m in fake_llm.requests[-1]["json"]["messages"]]
            assert roles == ["system", "user", "assistant", "user"]

    run(scenario())


def test_usage_counts_hidden_reasoning_as_output():
    from types import SimpleNamespace as U

    from backend.ml.chat_stream import usage_tokens

    # Gemini 2.5 Flash, measured: thinking is in the total, not in completion_tokens.
    assert usage_tokens(U(prompt_tokens=16, completion_tokens=57, total_tokens=833)) == (16, 817)
    # OpenAI counts reasoning inside completion_tokens: the two agree.
    assert usage_tokens(U(prompt_tokens=16, completion_tokens=57, total_tokens=73)) == (16, 57)
    # A server without a total keeps its completion count.
    assert usage_tokens(U(prompt_tokens=16, completion_tokens=57, total_tokens=None)) == (16, 57)
    assert usage_tokens(U()) == (None, None)
    # A total smaller than the prompt, or a negative count: never a negative output,
    # which would lower the sum a billed budget is held to.
    assert usage_tokens(U(prompt_tokens=900, completion_tokens=None, total_tokens=40)) == (900, 0)
    assert usage_tokens(U(prompt_tokens=900, completion_tokens=57, total_tokens=40)) == (900, 57)
    assert usage_tokens(U(prompt_tokens=16, completion_tokens=-5, total_tokens=None)) == (16, 0)
    assert usage_tokens(U(prompt_tokens=-900, completion_tokens=10, total_tokens=None)) == (0, 10)


def test_cached_tokens_reads_what_the_server_says_and_never_guesses():
    from types import SimpleNamespace as U

    from backend.ml.chat_stream import cached_tokens

    # OpenAI's spelling, as an object and as the dict a loose server's extra field is.
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens=640))) == 640
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details={"cached_tokens": 640})) == 640
    # DeepSeek's.
    assert cached_tokens(U(prompt_tokens=900, prompt_cache_hit_tokens=128)) == 128
    # A measured miss is 0; a server that does not say is None, never 0.
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens=0))) == 0
    assert cached_tokens(U(prompt_tokens=900)) is None
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=None)) is None
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens=None))) is None
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(audio_tokens=3))) is None
    # Part of the prompt, so never more than it, never negative, and never a non-number.
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens=5000))) == 900
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens=-4))) == 0
    assert cached_tokens(U(prompt_tokens=None, prompt_tokens_details=U(cached_tokens=12))) == 12
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens="640"))) is None
    assert cached_tokens(U(prompt_tokens=900, prompt_tokens_details=U(cached_tokens=True))) is None


def test_cached_input_is_stored_with_the_usage_and_the_reply(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            # A server that does not report it: nothing is stored, and nothing is guessed.
            _r, events = await _send(env, chat_id, "First?")
            assert events[-1][1]["tokens_cached"] is None
            assert [d["tokens_cached"] for e, d in events if e == "usage"] == [None]
            (first,) = await _usage(env)
            assert first.tokens_cached is None

            fake_llm.replies.append(Reply(text="Again.", cached_tokens=9))
            _r, events = await _send(env, chat_id, "And then?")
            final = events[-1][1]
            assert final["tokens_cached"] == 9 and final["tokens_in"] > 9
            assert [d["tokens_cached"] for e, d in events if e == "usage"] == [9]
            _first, second = await _usage(env)
            # The cached part is inside tokens_in, which a budget still counts whole.
            assert (second.tokens_cached, second.tokens_in) == (9, final["tokens_in"])
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert [m["tokens_cached"] for m in detail["messages"]] == [None, None, None, 9]

            # A measured miss is stored as 0, not left empty.
            fake_llm.replies.append(Reply(text="Once more.", cached_tokens=0))
            _r, events = await _send(env, chat_id, "And now?")
            assert events[-1][1]["tokens_cached"] == 0
            assert (await _usage(env))[-1].tokens_cached == 0

    run(scenario())


def test_finding_references_and_the_related_strip(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            fake_llm.replies.append(Reply(text="See [[finding:uncaptioned]] and [[finding:made_up]]."))
            _r, events = await _send(env, chat_id, "Hi")
            related = events[-1][1]["related_findings"]
            assert related[0] == "uncaptioned" and "made_up" not in related
            assert 1 <= len(related) <= chat_runner.RELATED_MAX

    run(scenario())


def test_no_usage_is_estimated_and_length_is_marked(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            _r, events = await _send(env, chat_id, "[[fake:no-usage]]")
            final = events[-1][1]
            assert final["status"] == "complete" and final["tokens_estimated"] is True
            assert final["tokens_out"] == chat_runner.estimate_tokens(len(FAKE_REPLY))
            assert (await _usage(env))[-1].estimated is True

            _r, events = await _send(env, chat_id, "[[fake:length]]")
            final = events[-1][1]
            assert (final["status"], final["error_kind"], final["content"]) == ("complete", "length", LENGTH_TEXT)
            assert "Max tokens" in final["error_detail"]

    run(scenario())


def test_errors_are_sorted_scrubbed_and_unbilled_when_refused(fake_llm, tmp_path, caplog):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            r, events = await _send(env, chat_id, "[[fake:429]]")
            assert r.status_code == 200 and events[-1][0] == "error"
            assert (events[-1][1]["status"], events[-1][1]["error_kind"]) == ("error", "transient")
            # Refused before any text: nothing was used, nothing recorded.
            assert await _usage(env) == []

            fake_llm.replies.append(Reply(status=401, error={"error": {"message": f"bad key {SECRET}"}}))
            r, events = await _send(env, chat_id, "again")
            final = events[-1][1]
            assert final["error_kind"] == "fatal"
            assert SECRET not in r.text and "***" in final["error_detail"]
            async with env.Session() as db:
                for m in (await db.execute(select(ChatMessage))).scalars():
                    assert SECRET not in (m.content + (m.error_detail or ""))

    with caplog.at_level(logging.DEBUG):
        run(scenario())
    # Crucible's own log lines. aiosqlite's DEBUG trace echoes every bound parameter,
    # the test's own provider INSERT included, so it is left out.
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("backend")]
    assert ours and not any(SECRET in line for line in ours)


def test_a_stalled_stream_times_out_keeping_its_text_and_usage(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_runner, "IDLE_S", 0.3)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            _r, events = await _send(env, chat_id, "[[fake:stall]]")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "timeout")
            assert final["content"] == FAKE_REPLY[:16]  # two 8-character chunks arrived
            (usage,) = await _usage(env)
            assert usage.estimated is True and usage.tokens_out > 0

    run(scenario())


def test_refusals_store_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, default_model="")
            r, _ = await _send(env, chat_id, "Hi")
            assert r.status_code == 422 and "model" in r.json()["detail"]
            bare = (await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={})).json()
            r, _ = await _send(env, bare["id"], "Hi")
            assert r.status_code == 422 and "provider" in r.json()["detail"]
            r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": "   "})
            assert r.status_code == 422
            async with env.Session() as db:
                assert (await db.execute(select(ChatMessage))).first() is None

    run(scenario())


def test_budgets_refuse_count_failures_and_skip_free_providers(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_runner, "IDLE_S", 0.3)

    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_chat_budget_tokens": 1000, "analyst_daily_budget_tokens": 1000,
            })
            # Free: a reply that could use far more than the budget still goes.
            _ds, _p, free_chat = await _setup(env, max_tokens=5000)
            r, events = await _send(env, free_chat, "Hi")
            assert r.status_code == 200 and events[-1][1]["status"] == "complete"

            # Billed: the estimate (context + a full reply) passes the budget.
            ds2 = await env.create_dataset("billed")
            paid = (await env.client.post(f"{API}/providers/", json={
                "name": "paid", "base_url": "http://localhost:9/v1", "default_model": "fake-chat",
                "max_tokens": 5000, "billed": True,
            })).json()
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, paid["id"])
                assert row is not None
                row.tools_probe = {"fake-chat": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}}
                await db.commit()
            chat = (await env.client.post(f"{API}/datasets/{ds2['id']}/chats", json={"provider_id": paid["id"]})).json()
            r, _ = await _send(env, chat["id"], "Hi")
            assert r.status_code == 409
            assert r.headers.get("x-crucible-error-code") is None
            assert "1,000" in r.json()["detail"] and "Settings → Analyst" in r.json()["detail"]
            preview = (await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={"draft": "Hi"})).json()
            assert preview["budget"]["billed"] is True and preview["budget"]["would_exceed"] is True
            async with env.Session() as db:
                assert (await db.execute(select(ChatMessage).where(ChatMessage.chat_id == chat["id"]))).first() is None

            # A failed billed call still counts against the budget.
            await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_chat_budget_tokens": 100_000, "analyst_daily_budget_tokens": 100_000,
            })
            _r, events = await _send(env, chat["id"], "[[fake:stall]]")
            assert events[-1][1]["error_kind"] == "timeout"
            preview = (await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={})).json()
            assert preview["budget"]["chat_used"] > 0 and preview["budget"]["day_used"] > 0
            # The free chat's usage is not billed and counts toward nothing.
            assert preview["budget"]["day_used"] == preview["budget"]["chat_used"]

    run(scenario())


def test_a_provider_deleted_mid_reply_keeps_the_usage_and_the_reply(fake_llm, tmp_path):
    """`llm_usage.provider_id` is an enforced foreign key, so the insert failed once the
    provider was gone: a billed call left no row, and the reply, which had arrived whole,
    was stored as "could not save this reply" (the final review of 2026-12-16)."""
    from backend.models import Chat

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, billed=True, max_tokens=256)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            async with env.Session() as db:
                reply = await chat_runner.start(db, await db.get(Chat, chat_id), "Go")
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(reply.text) > 10)
                assert (await env.client.delete(f"{API}/providers/{prov['id']}")).status_code == 204
            finally:
                release.set()
            await asyncio.wait({reply.task})
            async with env.Session() as db:
                row = await db.get(ChatMessage, reply.message_id)
                (usage,) = (await db.execute(select(LlmUsage))).scalars().all()
            assert (row.status, row.error_kind) == ("complete", None) and row.content == reply.text
            # Still counted: `billed` is on the row, and the budgets sum on it alone.
            assert usage.provider_id is None and usage.billed is True and usage.message_id == row.id

    run(scenario())


def test_a_send_in_flight_holds_its_estimate_against_the_daily_budget(fake_llm, tmp_path):
    """A reply records its usage only when its call ends, so two chats on one billed
    provider, sent together, each passed the daily budget's check on the same room: with
    the budget at one and a half sends, the day ended at 3,136 of 2,623 tokens (the final
    review of 2026-12-16)."""
    from backend.models import Chat

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, first = await _setup(env, billed=True, max_tokens=256, max_concurrent=2)
            second = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})).json()["id"]

            async def preview(chat_id):
                r = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "Go"})
                return r.json()["budget"]

            estimate = (await preview(first))["estimate"]
            budget = int(estimate * 1.5)
            await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_chat_budget_tokens": 10_000_000, "analyst_daily_budget_tokens": budget})
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            async with env.Session() as db:
                reply = await chat_runner.start(db, await db.get(Chat, first), "Go")
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(reply.text) > 10)

                # Nothing is recorded yet, and the other chat is refused all the same.
                held = await preview(second)
                assert (held["day_used"], held["day_held"], held["would_exceed"]) == (0, estimate, True)
                r, _ = await _send(env, second, "Go")
                assert r.status_code == 409 and "held for replies still being written" in r.json()["detail"]
                # The chat that holds it does not count its own hold twice.
                assert chat_runner.held(reply.hold) == 0
            finally:
                release.set()

            await asyncio.wait({reply.task})
            await _until(lambda: chat_runner.held() == 0)
            after = await preview(second)
            # Its usage is in the rows now, and still leaves no room for a second send.
            assert after["day_held"] == 0 and 0 < after["day_used"] <= budget and after["would_exceed"] is True
            # A refused send holds nothing after it.
            r, _ = await _send(env, second, "Go")
            assert r.status_code == 409 and chat_runner.held() == 0

    run(scenario())


def _gated_reply(on_enter: asyncio.Event, gate: asyncio.Event) -> Reply:
    """A reply that streams its first 60 chars and pauses deterministically until `gate` is set."""
    return Reply(text="word " * 200, chunk_size=60, on_enter=on_enter, gate=gate)


async def _until(predicate, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "timed out waiting"
        await asyncio.sleep(0.01)


def test_cancel_keeps_the_partial_reply(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            sending = asyncio.create_task(_send(env, chat_id, "Talk at length"))
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: (r := chat_runner.active_for_chat(chat_id)) is not None and len(r.text) > 20)
                run_ = chat_runner.active_for_chat(chat_id)

                # A second send while one is running is refused.
                r, _ = await _send(env, chat_id, "Me too")
                assert r.status_code == 409
                assert r.headers.get("x-crucible-error-code") is None

                r = await env.client.post(f"{API}/chats/{chat_id}/messages/{run_.message_id}/cancel")
                assert r.status_code == 200
                got = r.json()
                assert got["status"] == "cancelled" and 20 < len(got["content"]) < len("word " * 200)
            finally:
                release.set()
            _resp, events = await sending
            assert events[-1] == ("done", got)
            assert len(await _usage(env)) == 1

            # Cancelling again is a no-op that returns the reply as it is.
            r = await env.client.post(f"{API}/chats/{chat_id}/messages/{run_.message_id}/cancel")
            assert r.json()["status"] == "cancelled"
            # And the stream of an ended reply replays its start and end.
            r = await env.client.get(f"{API}/chats/{chat_id}/messages/{run_.message_id}/stream")
            assert [e for e, _ in _events(r.text)] == ["start", "done"]

    run(scenario())


async def _start_direct(env, chat_id: str, content: str = "Go"):
    """Start a send without listening to it, as a closed tab would leave it."""
    from backend.models import Chat

    async with env.Session() as db:
        return await chat_runner.start(db, await db.get(Chat, chat_id), content)


def test_the_reply_finishes_with_nobody_listening(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_runner, "FLUSH_EVERY_S", 0.01)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            run_ = await _start_direct(env, chat_id)
            try:
                # Flushed while it streams: a reload mid-reply sees the text so far.
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(run_.text) > 50)
                deadline = asyncio.get_running_loop().time() + 5.0
                partial = None
                while asyncio.get_running_loop().time() < deadline:
                    async with env.Session() as db:
                        partial = await db.get(ChatMessage, run_.message_id)
                    if partial and partial.content:
                        break
                    await asyncio.sleep(0.01)
                assert partial is not None and partial.status == "partial" and partial.content
            finally:
                release.set()
            await run_.task
            assert run_.listeners == set()  # nobody listened, start to end
            async with env.Session() as db:
                done = await db.get(ChatMessage, run_.message_id)
                assert (done.status, done.content) == ("complete", "word " * 200)

    run(scenario())


def test_a_late_listener_resumes_mid_reply(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            run_ = await _start_direct(env, chat_id)
            stream_task = None
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(run_.text) > 50)
                stream_task = asyncio.create_task(
                    env.client.get(f"{API}/chats/{chat_id}/messages/{run_.message_id}/stream")
                )
                await _until(lambda: len(run_.listeners) > 0)
            finally:
                release.set()
            r = await stream_task
            events = _events(r.text)
            # The text so far in `start`, then the rest live: together, the whole reply.
            assert events[0][0] == "start" and events[0][1]["content"]
            rest = "".join(d["text"] for e, d in events if e == "delta")
            assert events[0][1]["content"] + rest == "word " * 200
            assert events[-1][1]["content"] == "word " * 200

    run(scenario())


def test_two_sends_at_once_one_is_refused(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            fake_llm.replies.append(Reply(text="unused"))

            t1 = asyncio.create_task(_send(env, chat_id, "One"))
            t2 = asyncio.create_task(_send(env, chat_id, "Two"))
            try:
                # One send enters the gated LLM stream while the other is rejected with 409.
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                done, _pending = await asyncio.wait(
                    {t1, t2}, timeout=5.0, return_when=asyncio.FIRST_COMPLETED,
                )
                assert done, "the second concurrent send did not finish with 409 while the first was active"
            finally:
                release.set()
            (r1, _e1), (r2, _e2) = await asyncio.gather(t1, t2)
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            async with env.Session() as db:
                users = (await db.execute(select(ChatMessage).where(ChatMessage.role == "user"))).scalars().all()
                assert len(users) == 1

    run(scenario())


def test_a_stop_while_the_reply_is_stored_waits_for_it(fake_llm, tmp_path, monkeypatch):
    entered_related, release_related = asyncio.Event(), asyncio.Event()

    async def slow_related(db, dataset_id, text):
        entered_related.set()
        await release_related.wait()
        return []

    monkeypatch.setattr(chat_runner, "_related", slow_related)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            run_ = await _start_direct(env, chat_id, "Hi")
            try:
                await asyncio.wait_for(entered_related.wait(), timeout=5.0)
                assert run_.ending
                cancelling = asyncio.create_task(
                    env.client.post(f"{API}/chats/{chat_id}/messages/{run_.message_id}/cancel")
                )
                await asyncio.sleep(0.01)
                assert not cancelling.done()
            finally:
                release_related.set()
            r = await cancelling
            # The call had already ended: the reply is stored whole, never left partial.
            assert (r.json()["status"], r.json()["content"]) == ("complete", FAKE_REPLY)
            assert run_.final is not None and run_.final[0] == "done"

    run(scenario())


def test_a_failed_store_still_ends_the_reply(fake_llm, tmp_path, monkeypatch):
    async def broken_finish(*_a, **_kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(chat_runner, "_finish", broken_finish)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            r, events = await _send(env, chat_id, "Hi")
            assert events[-1][0] == "error" and events[-1][1]["error_kind"] == "fatal"
            async with env.Session() as db:
                row = (await db.execute(select(ChatMessage).where(ChatMessage.role == "assistant"))).scalar_one()
                assert (row.status, row.content) == ("error", FAKE_REPLY)

    run(scenario())


class _HangingClient:
    """An `AsyncOpenAI` stand-in whose request goes out and never answers."""

    class _Completions:
        def __init__(self, on_enter: asyncio.Event | None = None):
            self._on_enter = on_enter

        async def create(self, **_kwargs):
            if self._on_enter is not None:
                self._on_enter.set()
            await asyncio.sleep(3600)

    def __init__(self, on_enter: asyncio.Event | None = None):
        self.chat = type("_Chat", (), {"completions": self._Completions(on_enter)})()

    async def close(self):
        pass


def test_a_billed_request_cut_short_before_any_answer_is_recorded(tmp_path, monkeypatch):
    from backend.ml import openai_compat_captioner

    monkeypatch.setattr(openai_compat_captioner, "make_client", lambda *a, **k: _HangingClient())
    monkeypatch.setattr(chat_runner, "first_token_limit", lambda _cfg: 0.2)

    async def scenario():
        async with api_env(tmp_path) as env:
            # Free: a request that never answered used nothing worth recording.
            _ds, _p, free_chat = await _setup(env)
            _r, events = await _send(env, free_chat, "Hi")
            assert events[-1][1]["error_kind"] == "timeout"
            assert await _usage(env) == []

            # Billed: it was sent and may have been billed, so it is recorded as an estimate.
            ds2 = await env.create_dataset("paid")
            paid = (await env.client.post(f"{API}/providers/", json={
                "name": "paid", "base_url": "http://localhost:9/v1", "default_model": "m", "billed": True,
            })).json()
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, paid["id"])
                assert row is not None
                row.tools_probe = {"m": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}}
                await db.commit()
            chat = (await env.client.post(f"{API}/datasets/{ds2['id']}/chats", json={"provider_id": paid["id"]})).json()
            _r, events = await _send(env, chat["id"], "Hi")
            assert events[-1][1]["error_kind"] == "timeout"
            (usage,) = await _usage(env)
            assert (usage.billed, usage.estimated) == (True, True) and usage.tokens_in > 0

            # A Stop while the request is out counts the same way.
            entered = asyncio.Event()
            monkeypatch.setattr(openai_compat_captioner, "make_client", lambda *a, **k: _HangingClient(entered))
            monkeypatch.setattr(chat_runner, "first_token_limit", lambda _cfg: 30.0)
            run_ = await _start_direct(env, chat["id"])
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
            finally:
                await chat_runner.cancel(run_.message_id)
            assert len(await _usage(env)) == 2

    run(scenario())


def test_startup_sweep_and_dataset_delete_mid_reply(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _p, chat_id = await _setup(env)
            async with env.Session() as db:
                db.add(ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="half", status="partial"))
                await db.commit()
            assert await chat_runner.mark_interrupted() == 1
            async with env.Session() as db:
                row = (await db.execute(select(ChatMessage))).scalar_one()
                assert (row.status, row.error_kind, row.content) == ("error", "interrupted", "half")

            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            async with env.Session() as db:
                from backend.models import Chat
                run_ = await chat_runner.start(db, await db.get(Chat, chat_id), "Go")
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(run_.text) > 10)
                assert (await env.client.delete(f"{API}/datasets/{ds['id']}")).status_code == 204
            finally:
                release.set()
            assert run_.task.done() and chat_runner.get_run(run_.message_id) is None
            # The usage outlives the chat, unattached.
            (usage,) = await _usage(env)
            assert usage.chat_id is None and usage.tokens_out > 0

    run(scenario())


def test_first_token_limit_honors_provider_timeout(fake_llm, tmp_path, monkeypatch):
    """First-token wait respects positive `cfg.timeout_s` directly, passed to both client and stream."""
    seen: list[tuple[float, float]] = []
    orig_stream = chat_runner.stream_chat

    async def spy_stream(client, *args, **kwargs):
        seen.append((client.timeout, kwargs["first_token_s"]))
        return await orig_stream(client, *args, **kwargs)

    monkeypatch.setattr(chat_runner, "stream_chat", spy_stream)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env)
            # Provider timeout_s < FIRST_TOKEN_S -> honors cfg.timeout_s directly (60 s)
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"timeout_s": 60})
            assert r.status_code == 200
            _r, events = await _send(env, chat_id, "Short timeout")
            assert events[-1][1]["status"] == "complete"
            assert seen[-1] == (60.0, 60.0)

            # Provider timeout_s > FIRST_TOKEN_S -> uses cfg.timeout_s (600 s)
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"timeout_s": 600})
            assert r.status_code == 200
            _r, events = await _send(env, chat_id, "Long timeout")
            assert events[-1][1]["status"] == "complete"
            assert seen[-1] == (600.0, 600.0)

    run(scenario())


@pytest.mark.parametrize("what", ["chat", "dataset"])
def test_a_delete_waits_for_a_send_that_is_still_starting(fake_llm, tmp_path, monkeypatch, what):
    """A send inside `_start` has no run to stop yet. The delete used to go ahead, and the
    send then failed on its own INSERT into a chat that was gone."""
    real = chat_runner.context_window.detect

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _p, chat_id = await _setup(env)
            inside, release = asyncio.Event(), asyncio.Event()

            async def held(provider, model):
                inside.set()
                await release.wait()
                return await real(provider, model)

            monkeypatch.setattr(chat_runner.context_window, "detect", held)
            reply_entered, reply_release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(reply_entered, reply_release))
            sending = asyncio.create_task(_send(env, chat_id, "Go"))
            try:
                await asyncio.wait_for(inside.wait(), 5)
                url = f"{API}/chats/{chat_id}" if what == "chat" else f"{API}/datasets/{ds['id']}"
                deleting = asyncio.create_task(env.client.delete(url))
                await asyncio.sleep(0.05)
                assert not deleting.done()  # it waits for the send to settle
                release.set()
                reply_release.set()
                r, _events = await sending
                assert r.status_code == 200, r.text
                assert (await deleting).status_code == 204
            finally:
                release.set()
                reply_release.set()
            assert chat_runner.active_for_chat(chat_id) is None and not chat_runner._starting
            assert not chat_runner._deleting_chats and not chat_runner._deleting_datasets
            async with env.Session() as db:
                assert (await db.execute(select(ChatMessage))).scalars().all() == []

    run(scenario())


@pytest.mark.parametrize("what", ["chat", "dataset"])
def test_a_send_is_refused_while_its_chat_is_being_deleted(fake_llm, tmp_path, monkeypatch, what):
    """The delete stops the reply it found, then awaits its own DELETE. A send that began
    in between had nothing waiting for it: it failed on its INSERT, or ran a billed call
    against rows the cascade was about to remove."""
    real_stop = chat_runner._stop

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _p, chat_id = await _setup(env)
            stopping, release = asyncio.Event(), asyncio.Event()

            async def held(run_, *, by_user):
                await real_stop(run_, by_user=by_user)
                stopping.set()
                await release.wait()

            monkeypatch.setattr(chat_runner, "_stop", held)
            reply_entered, reply_release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(reply_entered, reply_release))
            run_ = await _start_direct(env, chat_id)
            try:
                await asyncio.wait_for(reply_entered.wait(), timeout=5.0)
                await _until(lambda: len(run_.text) > 10)
                url = f"{API}/chats/{chat_id}" if what == "chat" else f"{API}/datasets/{ds['id']}"
                deleting = asyncio.create_task(env.client.delete(url))
                await asyncio.wait_for(stopping.wait(), 5)
                # The first reply is stopped and the delete has not committed: the gap.
                r, _events = await _send(env, chat_id, "Again")
                assert r.status_code == 409 and r.json()["detail"] == chat_runner.DELETING_MSG
                assert r.headers.get("x-crucible-error-code") is None
                assert len(fake_llm.requests) == 1
            finally:
                release.set()
                reply_release.set()
            assert (await deleting).status_code == 204
            assert not chat_runner._deleting_chats and not chat_runner._deleting_datasets
            async with env.Session() as db:
                assert (await db.execute(select(ChatMessage))).scalars().all() == []

    run(scenario())


def test_shutdown_marks_replies_interrupted(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(_gated_reply(entered, release))
            async with env.Session() as db:
                from backend.models import Chat
                run_ = await chat_runner.start(db, await db.get(Chat, chat_id), "Go")
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(run_.text) > 10)
                await chat_runner.stop_all()
            finally:
                release.set()
            async with env.Session() as db:
                row = await db.get(ChatMessage, run_.message_id)
                assert (row.status, row.error_kind) == ("error", "interrupted") and row.content

    run(scenario())


def test_only_shared_categories_reach_the_provider(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _p, chat_id = await _setup(env)
            await env.client.patch(f"{API}/datasets/{ds['id']}", json={"goal": "GOALSENT"})
            async with env.Session() as db:
                for img in (await db.execute(select(Image))).scalars():
                    img.caption_text = "CAPSENT on a red field"
                await db.commit()
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {
                "numbers": True, "identity": False, "notes": False, "tags": False,
                "captions": False, "file_names": False, "sources": False,
            }})
            await _send(env, chat_id, "Hi")
            sent = json.dumps(fake_llm.requests[-1]["json"])
            assert "GOALSENT" not in sent and "CAPSENT" not in sent and "a.png" not in sent
            assert "## Findings" in sent

    run(scenario())


def _waiting(provider_id: str) -> int:
    """Waiters queued on the provider's limiter on this loop (mirrors `llm_limiter.in_use`)."""
    return llm_limiter.waiting(provider_id)


def test_a_chat_and_a_caption_job_share_the_providers_limit(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_runner, "IDLE_S", 10.0)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, max_concurrent=1)
            img = (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"]})).json()[0]
            # The chat streams a little, then stalls, holding the provider's one slot.
            fake_llm.replies.append(Reply(text=FAKE_REPLY, stall_after=1))
            async with env.Session() as db:
                from backend.models import Chat
                run_ = await chat_runner.start(db, await db.get(Chat, chat_id), "Go")
            await _until(lambda: len(fake_llm.requests) == 1 and run_.text)
            assert llm_limiter.in_use(prov["id"]) == 1

            r = await env.client.post(f"{API}/captioning/run", json={
                "dataset_id": ds["id"], "image_ids": [img["id"]],
                "model": f"openai_compat:{prov['id']}:fake-vision", "overwrite": True,
            })
            assert r.status_code == 200, r.text
            await _until(lambda: _waiting(prov["id"]) == 1)
            await asyncio.sleep(0.05)
            # The caption request waits for the slot: the fake has seen only the chat.
            assert len(fake_llm.requests) == 1
            await chat_runner.cancel(run_.message_id)
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert len(fake_llm.requests) == 2
            assert llm_limiter.in_use(prov["id"]) == 0

    run(scenario())


def test_a_caption_stop_drops_requests_still_waiting_for_a_slot(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_runner, "IDLE_S", 10.0)
    monkeypatch.setattr(llm_limiter, "STOP_POLL_S", 0.05)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, max_concurrent=1)
            await upload_image(env, ds["id"], name="b.png", data=png_bytes((30, 120, 30)))
            ids = [i["id"] for i in (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"]})).json()]
            fake_llm.replies.append(Reply(text=FAKE_REPLY, stall_after=1))
            run_ = await _start_direct(env, chat_id)
            await _until(lambda: len(fake_llm.requests) == 1 and run_.text)

            r = await env.client.post(f"{API}/captioning/run", json={
                "dataset_id": ds["id"], "image_ids": ids,
                "model": f"openai_compat:{prov['id']}:fake-vision", "overwrite": True,
            })
            job_id = r.json()["job_id"]
            await _until(lambda: _waiting(prov["id"]) >= 1)
            assert (await env.client.delete(f"{API}/jobs/{job_id}")).status_code == 204
            job = await wait_for_job(env, job_id)
            # Stopped while waiting: no caption request ever reached the server, and
            # nothing is counted as a failed image.
            assert job["status"] == "cancelled", job
            assert len(fake_llm.requests) == 1
            assert (job.get("result_data") or {}).get("failed_count", 0) == 0
            await chat_runner.cancel(run_.message_id)

    run(scenario())


def test_a_caption_stop_with_every_request_waiting_still_ends_cancelled(fake_llm, tmp_path, monkeypatch):
    """One image, so its request has started and waits for the slot: nothing is left
    unstarted, `calls.stopped` stays False, and the job used to end `completed` with the
    image skipped and uncounted. An automated run then moved on to its next stage."""
    monkeypatch.setattr(chat_runner, "IDLE_S", 10.0)
    monkeypatch.setattr(llm_limiter, "STOP_POLL_S", 0.05)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, max_concurrent=1)
            (img,) = (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"]})).json()
            fake_llm.replies.append(Reply(text=FAKE_REPLY, stall_after=1))
            run_ = await _start_direct(env, chat_id)
            await _until(lambda: len(fake_llm.requests) == 1 and run_.text)

            r = await env.client.post(f"{API}/captioning/run", json={
                "dataset_id": ds["id"], "image_ids": [img["id"]],
                "model": f"openai_compat:{prov['id']}:fake-vision", "overwrite": True,
            })
            job_id = r.json()["job_id"]
            await _until(lambda: _waiting(prov["id"]) == 1)
            assert (await env.client.delete(f"{API}/jobs/{job_id}")).status_code == 204
            job = await wait_for_job(env, job_id)
            assert job["status"] == "cancelled", job
            assert len(fake_llm.requests) == 1
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text in ("", None)
            await chat_runner.cancel(run_.message_id)

    run(scenario())


def test_chat_emits_waiting_for_slot_event_when_queued_behind_background(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(llm_limiter, "DEFAULT_WAIT_NOTIFY_S", 0.03)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, max_concurrent=1)
            fake_llm.replies.append(Reply(text="Done after wait."))
            bg_acquired = asyncio.Event()
            bg_release = asyncio.Event()

            async def bg_holder():
                async with llm_limiter.slot(
                    prov["id"], 1, base_url=prov["base_url"], priority=llm_limiter.BACKGROUND,
                ):
                    bg_acquired.set()
                    await bg_release.wait()

            bg = asyncio.create_task(bg_holder())
            await asyncio.wait_for(bg_acquired.wait(), timeout=5.0)

            async with env.Session() as db:
                from backend.models import Chat
                run_ = await chat_runner.start(db, await db.get(Chat, chat_id), "Hello")
            q = chat_runner.listen(run_)
            seen_events: list[tuple[str, dict]] = []

            async def release_later():
                try:
                    await _until(lambda: bool(run_.waiting_reason))
                finally:
                    bg_release.set()

            releaser = asyncio.create_task(release_later())
            try:
                while True:
                    ev, data = await asyncio.wait_for(q.get(), timeout=5.0)
                    seen_events.append((ev, data))
                    if ev in chat_runner.TERMINAL_EVENTS:
                        break
            finally:
                bg_release.set()
                chat_runner.stop_listening(run_, q)
                await asyncio.gather(bg, releaser, return_exceptions=True)

            names = [ev for ev, _ in seen_events]
            assert "waiting_for_slot" in names, names
            wait_events = [d["reason"] for ev, d in seen_events if ev == "waiting_for_slot"]
            assert any("Waiting" in r for r in wait_events)
            # Cleared immediately once the slot is acquired (before waiting on first token).
            assert wait_events[-1] == ""
            assert seen_events[-1][0] == "done"

    run(scenario())


def test_chat_refuses_with_409_when_local_strata_is_unloaded_for_exclusive_gpu_job(fake_llm, tmp_path):
    from backend.services import llm_server

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, local_prov, local_chat = await _setup(env, max_concurrent=1)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"llm_gpu_handoff": True},
            )).status_code == 200
            llm_server._set_server_state(local_prov["base_url"], "unloaded", label="Strata")
            async with llm_server.exclusive_gpu_hold("ComfyUI generation (Test Plan)"):
                r = await env.client.post(f"{API}/chats/{local_chat}/messages", json={"content": "Hi"})
                assert r.status_code == 409, r.text
                assert r.headers.get("x-crucible-error-code") == "gpu_busy"
                assert "ComfyUI generation (Test Plan)" in r.json()["detail"]
                detail = (await env.client.get(f"{API}/chats/{local_chat}")).json()
                assert detail["messages"] == []

                # A remote provider is never blocked by the local GPU hold.
                r_rem = await env.client.post(f"{API}/providers/", json={
                    "name": "Remote", "base_url": "https://api.example.com/v1", "default_model": "m",
                })
                assert r_rem.status_code == 201
                assert llm_server.active_exclusive_gpu_reason("https://api.example.com/v1") is None

                # Turning llm_gpu_handoff OFF clears server states so no stale 409 persists.
                assert (await env.client.patch(
                    f"{API}/settings/thresholds", json={"llm_gpu_handoff": False},
                )).status_code == 200
                assert llm_server.active_exclusive_gpu_reason(local_prov["base_url"]) is None
            assert llm_server.active_exclusive_gpu_reason(local_prov["base_url"]) is None

    run(scenario())


def test_running_tool_reply_stops_without_sending_when_exclusive_job_unloads_strata(fake_llm, tmp_path, monkeypatch):
    """Finding 2: if an exclusive GPU job starts between tool rounds and unloads Strata,
    the running reply ends cleanly without sending another request to Strata."""
    from backend.services import llm_server
    from backend.tests.test_chat_tools import SHARE_ALL, _call, _chat_requests, _setup as _setup_tools

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup_tools(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"llm_gpu_handoff": True},
            )).status_code == 200
            fake_llm.replies.append(_call("list_snapshots"))
            real_run_tools = chat_runner._run_tools
            hold_token: list[int] = []

            async def _tools_with_exclusive_job(*args, **kwargs):
                hold_token.append(llm_server.acquire_exclusive_hold("JoyCaption Beta One"))
                llm_server._set_server_state(prov["base_url"], "unloaded", label="Strata")
                return await real_run_tools(*args, **kwargs)

            monkeypatch.setattr(chat_runner, "_run_tools", _tools_with_exclusive_job)
            try:
                r, events = await _send(env, chat_id, "Snapshots?")
                assert r.status_code == 200
                assert len(_chat_requests(fake_llm)) == 1
                final_ev, final_data = events[-1]
                assert final_ev == "error"
                assert final_data["error_kind"] == "gpu_busy"
                assert "JoyCaption Beta One" in (final_data["error_detail"] or "")
            finally:
                for tok in hold_token:
                    llm_server.release_exclusive_hold(tok)

    run(scenario())


def test_reconnect_mid_wait_replays_waiting_reason_in_start_event(fake_llm, tmp_path, monkeypatch):
    """Small Issue 2: reconnecting via listen() while queued replays waiting_reason."""
    from backend.models import Chat

    monkeypatch.setattr(llm_limiter, "DEFAULT_WAIT_NOTIFY_S", 0.03)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, max_concurrent=1)
            async with llm_limiter.slot(prov["id"], 1, base_url=prov["base_url"]):
                async with env.Session() as db:
                    reply = await chat_runner.start(db, await db.get(Chat, chat_id), "Hello")
                for _ in range(100):
                    if reply.waiting_reason:
                        break
                    await asyncio.sleep(0.01)
                q = chat_runner.listen(reply)
                ev_name, ev_data = q.get_nowait()
                chat_runner.stop_listening(reply, q)
                assert ev_name == "start"
                assert "Waiting for another LLM request" in ev_data.get("waiting_reason", "")
            await chat_runner.cancel(reply.message_id)

    run(scenario())


def test_probes_call_prepare_gpu_for_local_llm(fake_llm, tmp_path, monkeypatch):
    """Small Issue 3: tool, vision, and logprobs probes call prepare_gpu_for_local_llm."""
    from backend.services import llm_server

    prepared: list[str] = []

    async def _track_prepare(base_url: str) -> None:
        prepared.append(base_url)

    monkeypatch.setattr(llm_server, "prepare_gpu_for_local_llm", _track_prepare)

    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.post(f"{API}/providers/", json={
                "name": "Local",
                "base_url": "http://localhost:9/v1",
                "default_model": "fake-vision",
                "sends_images": True,
            })
            assert r.status_code == 201, r.text
            pid = r.json()["id"]

            assert (await env.client.post(f"{API}/providers/{pid}/probe-tools", json={})).status_code == 200
            assert (await env.client.post(f"{API}/providers/{pid}/probe-vision", json={})).status_code == 200
            assert (await env.client.post(f"{API}/providers/{pid}/probe-logprobs", json={})).status_code == 200
            assert prepared == ["http://localhost:9/v1"] * 3

    run(scenario())
