"""The tool loop in the send path (M12 phase 3d), against the fake LLM server: a round
trip and what it stores, who gets tools, the caps on rounds, result size and calls per
round, the budget between rounds, cancel and resume mid-loop, and the manifest merge
that lets the history rule withhold a reply that quoted a tool's data.
"""
import asyncio
import json
import logging

from sqlalchemy import select

from backend.models import ChatMessage, ChatProposal, ChatToolCall, Image, LlmUsage, OpenAIProvider
from backend.services import analyst_context, chat_runner
from backend.services.analyst_context import TOOLS_PROMPT
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import SECRET, _events, _send, _start_direct, _until

SHARE_ALL = {c: True for c in ("numbers", "identity", "notes", "tags", "captions", "file_names", "sources")}


def _call(name: str, arguments: str = "{}", text: str = "") -> Reply:
    return Reply(text=text, finish_reason="tool_calls", tool_calls=[ToolCall(name, arguments)])


async def _setup(env, *, probe: bool = True, billed: bool | None = None, max_tokens: int = 256,
                 captions: bool = True, privacy: dict | None = None) -> tuple[dict, dict, str]:
    """A dataset with two images (captioned or not), a provider whose default model
    passed the tool-call probe (unless `probe=False`), and a chat on it."""
    ds = await env.create_dataset("tools")
    for i, colour in enumerate([(120, 30, 30), (30, 120, 30)]):
        await upload_image(env, ds["id"], name=f"img_{i}.png", data=png_bytes(colour))
    if captions:
        async with env.Session() as db:
            for img in (await db.execute(select(Image).where(Image.dataset_id == ds["id"]))).scalars():
                img.caption_text = f"pip, forest, {img.filename}"
            await db.commit()
    body = {"name": "p", "base_url": "http://localhost:9/v1", "api_key": SECRET,
            "default_model": "fake-chat", "max_tokens": max_tokens}
    if billed is not None:
        body["billed"] = billed
    prov = (await env.client.post(f"{API}/providers/", json=body)).json()
    if probe:
        r = await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={})
        assert r.status_code == 200 and r.json()["ok"], r.text
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, prov["id"])
        row.vision_probe = {"fake-chat": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test"}}
        if not probe:
            row.tools_probe = {"fake-chat": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test"}}
        await db.commit()
    r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})
    chat_id = r.json()["id"]
    if privacy is not None:
        assert (await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": privacy})).status_code == 200
    return ds, prov, chat_id


def _chat_requests(fake) -> list[dict]:
    """The chat requests after the probe's two."""
    return [r["json"] for r in fake.requests if r["path"].endswith("/chat/completions")
            and not any((t.get("function") or {}).get("name") == "crucible_echo" for t in r["json"].get("tools") or [])]


def _offered(request: dict) -> list[str]:
    return [t["function"]["name"] for t in request.get("tools") or []]


async def _rows(env, model):
    async with env.Session() as db:
        return list((await db.execute(select(model).order_by(model.id))).scalars().all())


def test_a_tool_round_trip(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.append(_call("list_snapshots", text="Let me look."))
            r, events = await _send(env, chat_id, "What snapshots are there?")
            assert r.status_code == 200
            names = [e for e, _ in events]
            assert names.index("tool_call") < names.index("tool_result") < names.index("done")
            final = events[-1][1]
            assert final["status"] == "complete" and final["error_kind"] is None
            # The round's text and the answer, kept apart.
            assert final["content"].startswith("Let me look.\n\nThe tool returned: Result of list_snapshots")
            [call] = final["tool_calls"]
            assert (call["name"], call["status"], call["round"]) == ("list_snapshots", "ok", 0)
            assert call["result_text"].startswith("Result of list_snapshots") and "No snapshots yet." in call["result_text"]

            first, second = _chat_requests(fake_llm)
            assert _offered(first) == ["list_snapshots", "get_finding", "sample_captions", "count_images",
                                       "get_image", "list_images", "tag_stats", "compare_snapshot", "breakdown",
                                       "source_stats", "search_visual", "find_near_duplicates", "make_set",
                                       "propose_plan", "get_guide", "search_docs", "read_doc"]
            assert first["tool_choice"] == "auto" and TOOLS_PROMPT[:40] in first["messages"][0]["content"]
            assistant, tool = second["messages"][-2:]
            assert assistant["tool_calls"][0]["function"]["name"] == "list_snapshots"
            assert assistant["content"] == "Let me look."
            assert (tool["role"], tool["tool_call_id"], tool["content"]) == (
                "tool", assistant["tool_calls"][0]["id"], call["result_text"])

            # One usage row per call, committed with the message; the message sums them.
            usage = [u for u in await _rows(env, LlmUsage) if u.message_id == final["id"]]
            assert len(usage) == 2
            assert final["tokens_in"] == sum(u.tokens_in for u in usage)
            assert final["tokens_out"] == sum(u.tokens_out for u in usage)
            assert final["context_manifest"]["tool_calls"] == 1
            assert final["context_manifest"]["tools_offered"] == _offered(first)
            # GET returns the calls with the message; a chat still counts two messages.
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert detail["messages"][-1]["tool_calls"][0]["call_id"] == call["call_id"]
            listed = (await env.client.get(f"{API}/datasets/{_ds['id']}/chats")).json()
            assert listed[0]["message_count"] == 2

    run(scenario())


def test_cached_input_is_summed_over_the_rounds_that_report_it(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            # Both calls report it: one row each, and the reply carries the sum.
            tool_round = _call("list_snapshots")
            tool_round.cached_tokens = 7
            fake_llm.replies += [tool_round, Reply(text="Done.", cached_tokens=5)]
            _r, events = await _send(env, chat_id, "What snapshots are there?")
            final = events[-1][1]
            assert final["tokens_cached"] == 12
            usage = [u for u in await _rows(env, LlmUsage) if u.message_id == final["id"]]
            assert [u.tokens_cached for u in usage] == [7, 5]
            # The running total reaches a listener as each call is recorded.
            assert [d["tokens_cached"] for e, d in events if e == "usage"] == [7, 12]

            # Only the tool round reports it: the reply still shows what was reported.
            tool_round = _call("list_snapshots")
            tool_round.cached_tokens = 4
            fake_llm.replies += [tool_round, Reply(text="Done.")]
            _r, events = await _send(env, chat_id, "And again?")
            final = events[-1][1]
            assert final["tokens_cached"] == 4
            usage = [u for u in await _rows(env, LlmUsage) if u.message_id == final["id"]]
            assert [u.tokens_cached for u in usage] == [4, None]

    run(scenario())


def test_a_rounds_numbers_are_stored_for_the_page(fake_llm, tmp_path):
    """The numbers a call gives out are committed by the loop, so the chat's `refs` name
    them once the reply is done (docs/dev/analyst/refs.md)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.append(Reply(text="", finish_reason="tool_calls", tool_calls=[
                ToolCall("sample_captions", "{}"),
                ToolCall("count_images", json.dumps({"filter": {"captioned": True}})),
            ]))
            r, events = await _send(env, chat_id, "Show me some images.")
            assert r.status_code == 200
            final = events[-1][1]
            assert final["status"] == "complete"
            assert "[[image:1]]" in final["content"] and "[[filter:1]]" in final["content"]
            refs = (await env.client.get(f"{API}/chats/{chat_id}")).json()["refs"]
            assert [i["n"] for i in refs["images"]] == [1, 2]
            assert all(i["image_id"] for i in refs["images"])
            assert refs["filters"] == [{
                "n": 1, "spec": {"captioned": True}, "label": "captioned",
                "replaced": False, "is_set": False, "gone": False,
            }]

    run(scenario())


def test_only_a_probed_model_gets_tools(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # A failed tool probe blocks tools; passing another model does not unlock it.
            # (Unchecked models auto-probe on first send; see test_model_probes.py.)
            _ds, prov, chat_id = await _setup(env, probe=False)
            await _send(env, chat_id, "Hi")
            [req] = _chat_requests(fake_llm)
            assert "tools" not in req and "tool_choice" not in req
            assert TOOLS_PROMPT[:40] not in req["messages"][0]["content"]
            await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={"model": "other"})
            await _send(env, chat_id, "Again")
            assert "tools" not in _chat_requests(fake_llm)[-1]
            preview = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={})).json()
            assert preview["manifest"]["tools_offered"] == []

    run(scenario())


def test_privacy_decides_which_tools_are_offered(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            numbers_only = {c: c == "numbers" for c in SHARE_ALL}
            _ds, _p, chat_id = await _setup(env, privacy=numbers_only)
            await _send(env, chat_id, "Hi")
            assert _offered(_chat_requests(fake_llm)[-1]) == ["list_snapshots", "get_finding", "count_images", "get_image",
                                                                "list_images", "compare_snapshot", "breakdown", "source_stats",
                                                                "search_visual", "find_near_duplicates", "make_set",
                                                                "propose_plan", "get_guide", "search_docs", "read_doc"]
            captions_only = {c: c == "captions" for c in SHARE_ALL}
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": captions_only})
            await _send(env, chat_id, "Again")
            assert _offered(_chat_requests(fake_llm)[-1]) == ["sample_captions", "search_docs", "read_doc"]
            preview = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={})).json()
            assert preview["manifest"]["tools_offered"] == ["sample_captions", "search_docs", "read_doc"]

    run(scenario())


def test_the_round_cap_ends_with_a_wrapup_notice_and_single_refusal(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_tool_rounds": 2},
            )).status_code == 200
            # Two tool rounds, then wrap-up notice under tool_choice="auto"; model answers.
            fake_llm.replies.extend([_call("list_snapshots"), _call("tag_stats")])
            _r, events = await _send(env, chat_id, "Go")
            reqs = _chat_requests(fake_llm)
            assert [q["tool_choice"] for q in reqs] == ["auto", "auto", "auto"]
            assert _offered(reqs[-1])
            # Notice is appended onto the last tool message so strict templates (e.g. Mistral)
            # never see a `user` turn straight after a `tool` turn.
            assert reqs[-1]["messages"][-1]["role"] == "tool"
            assert "tool-step limit (2 steps)" in reqs[-1]["messages"][-1]["content"]
            assert events[-1][1]["status"] == "complete" and len(events[-1][1]["tool_calls"]) == 2

            # Stubborn tool call on the wrap-up round: refused once (not run/stored), then recovers.
            before = len(_chat_requests(fake_llm))
            fake_llm.replies.extend([
                _call("list_snapshots"), _call("list_snapshots"),
                _call("tag_stats"), Reply(text="Recovered answer."),
            ])
            _r, events = await _send(env, chat_id, "Recover please")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", None)
            assert final["content"] == "Recovered answer."
            assert len(final["tool_calls"]) == 2  # the refused wrap-up call was not run or stored
            turn_reqs = _chat_requests(fake_llm)[before:]
            assert [q["tool_choice"] for q in turn_reqs] == ["auto", "auto", "auto", "auto"]
            assert turn_reqs[-1]["messages"][-1]["role"] == "tool"
            assert "Tool limit reached" in turn_reqs[-1]["messages"][-1]["content"]
            usage = [u for u in await _rows(env, LlmUsage) if u.message_id == final["id"]]
            assert len(usage) == 4  # both tool rounds + refused call + final answer

            # A model that STILL asks for tools after the single refusal ends as error_kind="tools".
            fake_llm.replies.extend([
                _call("list_snapshots"), _call("list_snapshots"),
                _call("list_snapshots"), _call("list_snapshots"),
            ])
            _r, events = await _send(env, chat_id, "Again")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "tools")
            assert len(final["tool_calls"]) == 2

    run(scenario())


def test_the_result_size_cap_stops_offering_tools(fake_llm, tmp_path, monkeypatch):
    # The fake LLM reports no window, so the send takes the default sizing, read at call
    # time from this constant (`analyst_context.default_sizing`).
    monkeypatch.setattr(analyst_context, "TOOL_TURN_MAX_CHARS", 10)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.append(_call("list_snapshots"))
            _r, events = await _send(env, chat_id, "Go")
            reqs = _chat_requests(fake_llm)
            assert [q["tool_choice"] for q in reqs] == ["auto", "auto"]
            assert reqs[-1]["messages"][-1]["role"] == "tool"
            assert "tool-result size limit" in reqs[-1]["messages"][-1]["content"]
            assert events[-1][1]["status"] == "complete"

    run(scenario())


def test_calls_past_the_per_round_cap_are_answered_not_run(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_calls_per_round": 1},
            )).status_code == 200
            fake_llm.replies.append(Reply(text="", finish_reason="tool_calls", tool_calls=[
                ToolCall("list_snapshots"), ToolCall("tag_stats"), ToolCall("no_such_tool")]))
            _r, events = await _send(env, chat_id, "Go")
            calls = events[-1][1]["tool_calls"]
            assert [(c["name"], c["status"]) for c in calls] == [
                ("list_snapshots", "ok"), ("tag_stats", "error"), ("no_such_tool", "error")]
            assert "did not" in calls[1]["result_text"]
            # Every call is answered, so the next request is well formed.
            second = _chat_requests(fake_llm)[-1]
            assert [m["tool_call_id"] for m in second["messages"] if m["role"] == "tool"] == [c["call_id"] for c in calls]

    run(scenario())


def test_a_bad_call_is_an_error_row_and_the_reply_goes_on(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.append(_call("get_finding", '{"finding_id": "nope"}'))
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert final["status"] == "complete"
            assert final["tool_calls"][0]["status"] == "error" and "No finding has the id" in final["tool_calls"][0]["result_text"]

    run(scenario())


def test_the_budget_is_checked_before_each_round(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, billed=True, max_tokens=64, privacy=SHARE_ALL)
            # A chat budget the first call fits and the second cannot.
            preview = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "Go"})).json()
            estimate = preview["budget"]["estimate"]
            if estimate < 1000:  # the setting's floor
                await env.client.patch(f"{API}/providers/{prov['id']}", json={"max_tokens": 64 + 1001 - estimate})
                preview = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "Go"})).json()
                estimate = preview["budget"]["estimate"]
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_chat_budget_tokens": estimate + 10})
            fake_llm.replies.append(_call("list_snapshots", text="Checking."))
            r, events = await _send(env, chat_id, "Go")
            assert r.status_code == 200
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", "budget")
            assert final["content"] == "Checking." and "Settings → Analyst" in final["error_detail"]
            assert len(_chat_requests(fake_llm)) == 1
            assert len([u for u in await _rows(env, LlmUsage) if u.message_id == final["id"]]) == 1

    run(scenario())


def test_a_reply_that_quoted_a_tool_is_withheld_once_its_category_is_off(fake_llm, tmp_path):
    """The context of an uncaptioned dataset sends no captions; the tool does. The merge
    into the reply's manifest is what lets the history rule see it."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, captions=False, privacy=SHARE_ALL)
            fake_llm.replies.append(_call("sample_captions"))
            _r, events = await _send(env, chat_id, "Show me captions")
            final = events[-1][1]
            assert final["tool_calls"][0]["categories"] == ["captions", "file_names", "numbers"]
            async with env.Session() as db:
                msg = await db.get(ChatMessage, final["id"])
                assert msg.context_manifest["categories"]["captions"]["sent"] is True
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**SHARE_ALL, "captions": False}})
            preview = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={})).json()
            assert preview["manifest"]["history_withheld"] == 1

    run(scenario())


def test_a_reply_that_restates_a_quoted_tool_is_withheld_with_it(fake_llm, tmp_path):
    """The reply after a tool reply calls no tool, and its own context sends no captions:
    asked to "say that again", it repeats them from the history. Its manifest carries the
    earlier reply's categories (`history_categories`), so the history rule withholds both.
    It used to go out as written, after the reply it copied was withheld (the final review
    of 2026-12-16)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, captions=False, privacy=SHARE_ALL)
            fake_llm.replies.append(_call("sample_captions"))
            await _send(env, chat_id, "Show me captions")
            _r, events = await _send(env, chat_id, "Say that again, shorter")
            async with env.Session() as db:
                again = await db.get(ChatMessage, events[-1][1]["id"])
            assert again.context_manifest["categories"]["captions"]["sent"] is False
            assert "captions" in again.context_manifest["history_categories"]

            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**SHARE_ALL, "captions": False}})
            preview = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={})).json()
            assert preview["manifest"]["history_withheld"] == 2
            # A reply written now carries neither, so it is clean of captions.
            assert "captions" not in preview["manifest"]["history_categories"]

    run(scenario())


def test_cancel_and_resume_in_the_second_round(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.extend([
                _call("list_snapshots"),
                Reply(text="word " * 200, chunk_size=40, on_enter=entered, gate=release),
            ])
            run_ = await _start_direct(env, chat_id)
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                await _until(lambda: len(run_.text) > 30)
                # A late listener gets the tool calls so far in `start`.
                listener = asyncio.create_task(env.client.get(f"{API}/chats/{chat_id}/messages/{run_.message_id}/stream"))
                await _until(lambda: len(run_.listeners) > 0)
                r = await env.client.post(f"{API}/chats/{chat_id}/messages/{run_.message_id}/cancel")
                got = r.json()
                assert got["status"] == "cancelled" and got["content"].startswith("word")
                start = _events((await listener).text)[0]
                assert start[0] == "start" and [c["name"] for c in start[1]["tool_calls"]] == ["list_snapshots"]
                # The tool round's usage and the cut-short call's, once each.
                assert len([u for u in await _rows(env, LlmUsage) if u.message_id == run_.message_id]) == 2
                assert len(await _rows(env, ChatToolCall)) == 1
            finally:
                release.set()

    run(scenario())


def test_a_stop_during_a_rounds_usage_commit_records_it_once(fake_llm, tmp_path, monkeypatch):
    """The round's usage commit is shielded, so a Stop cannot cut it short; the Stop
    then waits for it and marks the round recorded, or `_finish` would record it again."""
    original = chat_runner._record_round
    gate = asyncio.Event()
    entered: list[int] = []

    async def held(*args, **kwargs):
        entered.append(1)
        await gate.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(chat_runner, "_record_round", held)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.append(_call("list_snapshots", text="Look."))
            run_ = await _start_direct(env, chat_id)
            await _until(lambda: entered)
            stopper = asyncio.create_task(chat_runner.cancel(run_.message_id))
            await asyncio.sleep(0.02)
            gate.set()
            await stopper
            # Unfixed, the orphaned commit lands just after the Stop returns: give it time.
            await asyncio.sleep(0.05)
            usage = [u for u in await _rows(env, LlmUsage) if u.message_id == run_.message_id]
            assert len(usage) == 1
            async with env.Session() as db:
                msg = await db.get(ChatMessage, run_.message_id)
                assert msg.status == "cancelled"
                assert (msg.tokens_in, msg.tokens_out) == (usage[0].tokens_in, usage[0].tokens_out)

    run(scenario())


def test_an_empty_answer_after_a_tool_round_is_an_error(fake_llm, tmp_path):
    """Earlier rounds' text is no answer: the endings read the last call's text."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.extend([_call("list_snapshots", text="Let me look."), Reply(text="")])
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "empty")
            assert final["content"] == "Let me look."
            # The text sent back with the round's calls has no leading blank line.
            assistant = _chat_requests(fake_llm)[-1]["messages"][-2]
            assert assistant["content"] == "Let me look."
            # An ended reply's replayed `start` carries its tool calls too.
            r = await env.client.get(f"{API}/chats/{chat_id}/messages/{final['id']}/stream")
            start = _events(r.text)[0]
            assert start[0] == "start" and [c["name"] for c in start[1]["tool_calls"]] == ["list_snapshots"]

    run(scenario())


def test_wrapup_notice_merges_into_view_images_user_message(fake_llm, tmp_path):
    """When the last tool round before wrap-up sent pictures, the wrap-up notice goes into
    that same user message so strict templates never see two user messages in a row."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, privacy={**SHARE_ALL, "images": True})
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_tool_rounds": 1},
            )).status_code == 200
            r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
            assert r.status_code == 200 and r.json()["ok"], r.text
            fake_llm.replies.append(_call("view_images", '{"limit": 1}'))
            _r, events = await _send(env, chat_id, "Look at one image.")
            assert events[-1][1]["status"] == "complete"
            last_req = _chat_requests(fake_llm)[-1]
            roles = [m["role"] for m in last_req["messages"]]
            for a, b in zip(roles, roles[1:]):
                assert not (a == "user" and b == "user"), roles
            tail_user = last_req["messages"][-1]
            assert tail_user["role"] == "user" and isinstance(tail_user["content"], list)
            text_parts = [p["text"] for p in tail_user["content"] if p.get("type") == "text"]
            assert any("tool-step limit (1 step)" in t for t in text_parts)

    run(scenario())


def test_stream_leak_guard_blocks_raw_tags_on_every_round(fake_llm, tmp_path):
    """No path stores or streams a raw leaked tool-call tag as an answer: tags-only replies
    end as error_kind='tools', prose+tag keeps only the prose, and prose/code discussing the
    tag passes through untouched."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_tool_rounds": 1},
            )).status_code == 200

            # 1. Tags-only Qwen leak on round 0 (chunked across boundaries) -> error: tools
            fake_llm.replies.append(Reply(
                text="<tool_call><function=breakdown><parameter=by>subfolder</parameter></function></tool_call>",
                chunk_size=3,
            ))
            _r, events = await _send(env, chat_id, "First")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "tools")
            assert final["content"] == ""
            deltas = "".join(d["text"] for e, d in events if e == "delta")
            assert "<tool_call>" not in deltas and "<function=" not in deltas

            # 2. Unclosed Gemma 4 leak on the wrap-up round -> error: tools, no tags stored
            fake_llm.replies.extend([
                _call("list_snapshots"),
                Reply(text="<|tool_call>call:breakdown{by:subfolder}", chunk_size=2),
            ])
            _r, events = await _send(env, chat_id, "Second")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "tools")
            assert "<|tool_call>" not in final["content"]

            # 3. Prose + leaked tag -> completes with clean prose only
            fake_llm.replies.append(Reply(
                text="There are 2 images.\n<|call:list_snapshots{}<call|>",
                chunk_size=4,
            ))
            _r, events = await _send(env, chat_id, "Third")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", None)
            assert final["content"] == "There are 2 images.\n"

            # 4. Prose and fenced code discussing <tool_call> -> preserved verbatim
            discussion = (
                "Earlier replies leaked a <tool_call> tag.\n\n"
                "```xml\n<tool_call><function=example></function></tool_call>\n```"
            )
            fake_llm.replies.append(Reply(text=discussion, chunk_size=5))
            _r, events = await _send(env, chat_id, "Fourth")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", None)
            assert final["content"] == discussion

    run(scenario())


def test_history_cleans_stored_leaked_rows_without_migration(fake_llm, tmp_path):
    """Older assistant rows containing leaked tool-call tags are cleaned on read before
    `_history`'s has-content test: tags-only rows are skipped (merging adjacent user turns),
    prose+tag rows keep only the prose, and user messages stay untouched."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            async with env.Session() as db:
                db.add_all([
                    ChatMessage(chat_id=chat_id, seq=0, role="user", content="First question"),
                    ChatMessage(
                        chat_id=chat_id, seq=1, role="assistant", status="complete",
                        content="<tool_call><function=count_images></function></tool_call>",
                    ),
                    ChatMessage(chat_id=chat_id, seq=2, role="user", content="Second question about <tool_call>"),
                    ChatMessage(
                        chat_id=chat_id, seq=3, role="assistant", status="complete",
                        content="Clean answer.\n<|tool_call>call:breakdown{}<tool_call|>",
                    ),
                ])
                await db.commit()
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Third"},
            )).json()
            msgs = preview["messages"][1:]  # skip system
            # seq 1 became empty and was skipped, so seq 0 and seq 2 merged into one user turn.
            assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
            assert "First question" in msgs[0]["content"] and "Second question about <tool_call>" in msgs[0]["content"]
            assert msgs[1]["content"] == "Clean answer.\n"
            assert "<tool_call>" not in msgs[1]["content"] and "<|tool_call>" not in msgs[1]["content"]

    run(scenario())


def test_pre_round_window_check_caps_images_to_what_fits(fake_llm, tmp_path):
    """Before each round, `images_fitting_window` lowers remaining `view_images` allowance
    to what fits inside 85% of a known context window, without changing unknown windows."""
    # Direct helper checks
    assert chat_runner.images_fitting_window(None, 20_000, 256, 8) == 8
    # 10,000 * 0.85 = 8,500 usable; prompt 5,000 tokens + min(1,000, 4,000) = 6,000 -> 2,500 room -> 2 images
    assert chat_runner.images_fitting_window(10_000, 20_000, 1_000, 8) == 2
    assert chat_runner.images_fitting_window(10_000, 20_000, 1_000, 1) == 1  # never raises remaining_limit
    assert chat_runner.images_fitting_window(4_000, 20_000, 1_000, 8) == 0
    # High Max tokens (reasoning models) reserves at most IMAGE_WINDOW_OUTPUT_RESERVE_MAX (4,000):
    # Qwen 4 setup (32,768 ctx, 16,000 max_tokens, ~8,760 prompt tokens) fits all 8 images.
    assert chat_runner.images_fitting_window(32_768, 8_760 * 4, 16_000, 8) == 8
    # Tight 16,384 ctx with 8,192 max_tokens still fits 1 image instead of 0.
    assert chat_runner.images_fitting_window(16_384, 8_760 * 4, 8_192, 8) == 1

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, privacy={**SHARE_ALL, "images": True}, max_tokens=256)
            for i in range(2, 5):
                await upload_image(env, ds["id"], name=f"img_{i}.png", data=png_bytes((40, 40, 200)))
            r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
            assert r.status_code == 200 and r.json()["ok"], r.text

            # Preview prompt size first, then pick a typed window that leaves room for exactly 1 image.
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look at 4 images"},
            )).json()
            prompt_tokens = preview["manifest"]["estimated_tokens"]
            # Room needed for 1 image (1,000 tokens) + a small buffer (300), not 2 images (2,000).
            target_usable = prompt_tokens + 256 + 1_300
            tight_window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"context_tokens": tight_window})
            assert r.status_code == 200, r.text

            # Round 0: asks for 4 images -> window fits only 1; Round 1: asks for more -> 0 fit.
            fake_llm.replies.extend([
                _call("view_images", '{"limit": 4}'),
                _call("view_images", '{"limit": 2, "page": 2}'),
            ])
            _r, events = await _send(env, chat_id, "Look at 4 images")
            final = events[-1][1]
            assert final["status"] == "complete"
            c0, c1 = final["tool_calls"]
            assert c0["status"] == "ok" and len(c0["images"] or []) == 1
            assert "fit in the model's context window" in c0["result_text"]
            assert c1["status"] == "error" and c1["images"] is None
            assert "context window has no room left" in c1["result_text"]
            assert "lower Max tokens" in c1["result_text"]

    run(scenario())


def test_round_calls_cannot_push_tool_chars_past_turn_cap(fake_llm, tmp_path, monkeypatch):
    """Safeguard: `TOOL_RESULT_MIN_CHARS` times the calls run in a round must not pass
    `sizing.tool_turn_chars`. Large calls stop once less than `TOOL_RESULT_MIN_CHARS` remains,
    while short calls in the same round can still all run."""
    monkeypatch.setattr(analyst_context, "TOOL_TURN_MAX_CHARS", 6_000)
    monkeypatch.setattr(analyst_context, "TOOL_RESULT_MAX_CHARS", 1_500)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            # Add enough long captions so `sample_captions` fills its cap (~1,500 chars each).
            async with env.Session() as db:
                for i in range(18):
                    img = Image(
                        dataset_id=ds["id"],
                        filename=f"long_{i:02d}.png",
                        file_path=f"/tmp/long_{i:02d}.png",
                        width=512,
                        height=512,
                        caption_text=(f"caption_{i:02d} " + "word " * 55).strip(),
                    )
                    db.add(img)
                await db.commit()

            # 5 large calls against a 6,000-char turn cap: at most 4 can run at 1,500 chars each.
            fake_llm.replies.append(Reply(
                text="", finish_reason="tool_calls",
                tool_calls=[ToolCall("sample_captions", '{"limit": 20}') for _ in range(5)],
            ))
            _r, events = await _send(env, chat_id, "Sample lots")
            final = events[-1][1]
            assert final["status"] == "complete"
            calls = final["tool_calls"]
            assert len(calls) == 5
            ran = [c for c in calls if c["status"] == "ok"]
            refused = [c for c in calls if c["status"] == "error"]
            assert len(ran) <= 4 and len(refused) >= 1
            assert sum(len(c["result_text"]) for c in ran) <= 6_000
            assert all("tool-result size limit" in c["result_text"] for c in refused)

            # 5 short calls (list_snapshots is ~40 chars each) all fit comfortably inside 6,000.
            fake_llm.replies.append(Reply(
                text="", finish_reason="tool_calls",
                tool_calls=[ToolCall("list_snapshots", "{}") for _ in range(5)],
            ))
            _r, events = await _send(env, chat_id, "List five times")
            final = events[-1][1]
            assert final["status"] == "complete"
            assert all(c["status"] == "ok" for c in final["tool_calls"])
            assert len(final["tool_calls"]) == 5

    run(scenario())


def test_wrapup_round_with_answer_and_tool_call_completes_without_retry(fake_llm, tmp_path):
    """Finding 1: if the wrap-up round writes an answer AND also emits a structured tool
    call, keep that answer as `complete` (with note proposals stored) instead of retrying."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_tool_rounds": 1},
            )).status_code == 200
            answer = (
                "Here is the final answer from the snapshot check.\n\n"
                "```crucible-notes\n"
                "add decision: Keep all two-image checks.\n"
                "```\n"
            )
            fake_llm.replies.extend([
                _call("list_snapshots"),
                Reply(text=answer, finish_reason="tool_calls", tool_calls=[ToolCall("tag_stats")]),
            ])
            _r, events = await _send(env, chat_id, "Check snapshots")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", None)
            assert final["content"] == answer
            # Exactly 2 calls: round 0 + wrap-up round (no extra refusal retry).
            assert len(_chat_requests(fake_llm)) == 2
            # Note proposal on the clean complete reply was parsed and stored.
            proposals = [p for p in await _rows(env, ChatProposal) if p.message_id == final["id"]]
            assert len(proposals) == 1 and "Keep all two-image checks." in (proposals[0].new_text or "")

    run(scenario())


def test_stripped_leak_logs_warning_without_payload(fake_llm, tmp_path, caplog):
    """Finding 4: stripping a raw tool-call block logs chat id, model, round, and count,
    never the stripped text itself."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            secret_payload = "TOP_SECRET_DATASET_CAPTION_42"
            fake_llm.replies.append(Reply(
                text=f"Answer.\n<tool_call><function=search>{secret_payload}</function></tool_call>",
                chunk_size=6,
            ))
            with caplog.at_level(logging.WARNING, logger="backend.services.chat_runner"):
                _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", None)
            assert final["content"] == "Answer.\n"
            leak_logs = [rec.getMessage() for rec in caplog.records if "stripped" in rec.getMessage()]
            assert len(leak_logs) == 1
            msg = leak_logs[0]
            assert chat_id in msg and "fake-chat" in msg and "round=0" in msg and "1" in msg
            assert secret_payload not in msg

    run(scenario())


def test_raw_tool_leak_without_tools_offered_uses_raw_tag_error(fake_llm, tmp_path):
    """Finding 5: a model without tools offered that emits only a raw tag gets the
    raw-tool-call message rather than 'after its limit'."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, probe=False, privacy=SHARE_ALL)
            fake_llm.replies.append(Reply(
                text="<tool_call><function=count_images></function></tool_call>",
                chunk_size=4,
            ))
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "tools")
            assert "wrote only a raw tool call" in final["error_detail"]
            assert "after its limit" not in final["error_detail"]

    run(scenario())


def test_estimated_usage_counts_stripped_raw_tool_call_chars(fake_llm, tmp_path):
    """Test gap (`round_raw` and `last_raw`): when a server omits usage, estimated
    `tokens_out` counts the pre-strip raw output characters on both tool and final rounds."""
    big_leak = "<tool_call><function=breakdown>" + ("x" * 1_600) + "</function></tool_call>"

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.extend([
                Reply(text="Hi. " + big_leak, finish_reason="tool_calls",
                      tool_calls=[ToolCall("list_snapshots")], usage=False),
                Reply(text="Done. " + big_leak, finish_reason="stop", usage=False),
            ])
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert final["status"] == "complete"
            usage = [u for u in await _rows(env, LlmUsage) if u.message_id == final["id"]]
            assert len(usage) == 2
            # Each round streamed >1,600 raw chars (~400+ tokens) while clean text is <10 chars.
            assert all(u.estimated and u.tokens_out >= 400 for u in usage)

    run(scenario())


def test_early_wrapup_when_less_than_min_result_room_remains(fake_llm, tmp_path, monkeypatch):
    """Test gap (`has_result_room`): if `tool_chars < tool_turn_chars` but fewer than
    `TOOL_RESULT_MIN_CHARS` remain, `_execute` wraps up instead of running another tool round."""
    # `list_snapshots` returns ~80-150 chars; a turn cap of 1,000 leaves < 1,500 (`TOOL_RESULT_MIN_CHARS`).
    monkeypatch.setattr(analyst_context, "TOOL_TURN_MAX_CHARS", 1_000)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.extend([_call("list_snapshots"), Reply(text="Wrapped up early.")])
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert final["status"] == "complete" and final["content"] == "Wrapped up early."
            reqs = _chat_requests(fake_llm)
            assert len(reqs) == 2
            # Round 0 stayed under 1,000 chars, yet round 1 still received the size-limit wrap-up notice.
            assert len(final["tool_calls"][0]["result_text"]) < 1_000
            assert reqs[-1]["messages"][-1]["role"] == "tool"
            assert "tool-result size limit" in reqs[-1]["messages"][-1]["content"]

    run(scenario())


def test_wrapup_round_cut_off_by_length_does_not_retry(fake_llm, tmp_path):
    """Test gap (`finish_reason != 'length'` in `is_wrapup_retry`): a wrap-up round truncated
    at Max tokens with partial tool calls ends as a `length` ending without a refusal retry."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_tool_rounds": 1},
            )).status_code == 200
            fake_llm.replies.extend([
                _call("list_snapshots"),
                Reply(text="", finish_reason="length", tool_calls=[ToolCall("tag_stats")], completion_tokens=256),
            ])
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("error", "length")
            assert len(_chat_requests(fake_llm)) == 2

    run(scenario())


def test_blank_line_gap_preserved_after_wrapup_refusal(fake_llm, tmp_path):
    """Test gap (`gap = True` after refusal): text written in an earlier round is separated
    by a blank line from the answer written after a wrap-up refusal."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id = await _setup(env, privacy=SHARE_ALL)
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_tool_rounds": 1},
            )).status_code == 200
            fake_llm.replies.extend([
                _call("list_snapshots", text="Checking snapshots."),
                _call("tag_stats"),
                Reply(text="Final answer."),
            ])
            _r, events = await _send(env, chat_id, "Go")
            final = events[-1][1]
            assert (final["status"], final["error_kind"]) == ("complete", None)
            assert final["content"] == "Checking snapshots.\n\nFinal answer."

    run(scenario())


def test_local_vs_billed_default_loop_limits_are_enforced(fake_llm, tmp_path):
    """Decision 25 Step 4: local defaults allow 12 rounds / 10 calls per round, while billed
    defaults stay at 4 rounds / 5 calls per round."""
    async def scenario():
        async with api_env(tmp_path) as env:
            # Local provider: 6 tool rounds succeed cleanly without hitting the old 4-round cap,
            # and 7 calls in one round all execute under the local 10-call default.
            ds, _p, local_chat = await _setup(env, privacy=SHARE_ALL)
            fake_llm.replies.extend([_call("list_snapshots") for _ in range(6)])
            _r, events = await _send(env, local_chat, "Six rounds")
            final = events[-1][1]
            assert final["status"] == "complete" and len(final["tool_calls"]) == 6

            fake_llm.replies.append(Reply(
                text="", finish_reason="tool_calls",
                tool_calls=[ToolCall("list_snapshots", "{}") for _ in range(7)],
            ))
            _r, events = await _send(env, local_chat, "Seven calls")
            final = events[-1][1]
            assert final["status"] == "complete"
            assert len(final["tool_calls"]) == 7 and all(c["status"] == "ok" for c in final["tool_calls"])

            # Billed provider: still stops after 4 rounds and runs at most 5 calls per round.
            billed_prov = (await env.client.post(f"{API}/providers/", json={
                "name": "p_billed", "base_url": "http://localhost:9/v1", "api_key": SECRET,
                "default_model": "fake-chat", "max_tokens": 256, "billed": True,
            })).json()
            r_probe = await env.client.post(f"{API}/providers/{billed_prov['id']}/probe-tools", json={})
            assert r_probe.status_code == 200 and r_probe.json()["ok"], r_probe.text
            billed_chat = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": billed_prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{billed_chat}", json={"privacy": SHARE_ALL},
            )).status_code == 200
            fake_llm.replies.extend([_call("list_snapshots") for _ in range(4)])
            _r, events = await _send(env, billed_chat, "Four rounds billed")
            reqs = _chat_requests(fake_llm)
            assert "tool-step limit (4 steps)" in reqs[-1]["messages"][-1]["content"]
            assert len(events[-1][1]["tool_calls"]) == 4

            fake_llm.replies.append(Reply(
                text="", finish_reason="tool_calls",
                tool_calls=[ToolCall("list_snapshots", "{}") for _ in range(6)],
            ))
            _r, events = await _send(env, billed_chat, "Six calls billed")
            calls = events[-1][1]["tool_calls"]
            assert [c["status"] for c in calls] == ["ok", "ok", "ok", "ok", "ok", "error"]
            assert "Only 5 tool calls" in calls[5]["result_text"]

    run(scenario())


def test_effective_tool_turn_chars_and_result_cap():
    """Unit checks for Finding 1 Fix C: replies viewing <= 8 images or with an unknown
    window keep `sizing.tool_turn_chars`; past 8 images on a known window, remaining tool
    text is trimmed to what 85% of the window leaves (with the 4,000-token output-reserve cap)."""
    s = analyst_context.Sizing(
        history_chars=40_000, tool_turn_chars=73_218, tool_result_chars=18_304,
        source="window", max_calls_per_round=10, max_images_per_reply=16,
    )
    # 8 or fewer images: unchanged even when the prompt is huge.
    assert chat_runner.effective_tool_turn_chars(32_768, 120_000, 2_048, s, 0, viewed=0) == 73_218
    assert chat_runner.effective_tool_turn_chars(32_768, 120_000, 2_048, s, 0, viewed=8) == 73_218
    # Unknown window: unchanged even past 8 images.
    assert chat_runner.effective_tool_turn_chars(None, 120_000, 2_048, s, 0, viewed=16) == 73_218
    # Known 65,536 window, max_tokens 4,096, 16 images already in prompt (prompt ~41,200 tokens):
    # usable = int(65_536 * 0.85) = 55,705; reserve = 4,000; room = 55,705 - 41,200 - 4,000 = 10,505 tokens -> 42,020 chars.
    assert chat_runner.effective_tool_turn_chars(65_536, 41_200 * 4, 4_096, s, 500, viewed=16) == 500 + 10_505 * 4
    # Reasoning model with max_tokens=16,000 still caps reserve at IMAGE_WINDOW_OUTPUT_RESERVE_MAX (4,000).
    assert chat_runner.effective_tool_turn_chars(65_536, 41_200 * 4, 16_000, s, 500, viewed=16) == 500 + 10_505 * 4
    # No room left: cap equals already-used tool_chars.
    assert chat_runner.effective_tool_turn_chars(32_768, 30_000 * 4, 2_048, s, 1_200, viewed=12) == 1_200
    # `result_cap` shares `turn_cap - tool_chars` when given.
    assert chat_runner.result_cap(s, 0, 4, turn_cap=20_000) == 5_000
    assert chat_runner.result_cap(s, 18_000, 4, turn_cap=20_000) == analyst_context.TOOL_RESULT_MIN_CHARS


async def _setup_vision_many(env, *, count: int = 16, max_tokens: int = 2_048) -> tuple[dict, dict, str]:
    """A dataset with `count` real uploaded PNGs carrying long captions, and a vision- and
    tool-probed local chat with Images shared."""
    ds, prov, chat_id = await _setup(
        env, privacy={**SHARE_ALL, "images": True}, max_tokens=max_tokens, captions=False,
    )
    for i in range(2, count):
        await upload_image(env, ds["id"], name=f"img_{i:02d}.png", data=png_bytes((40, 40 + i * 5, 180)))
    async with env.Session() as db:
        imgs = (await db.execute(select(Image).where(Image.dataset_id == ds["id"]))).scalars().all()
        for idx, img in enumerate(imgs):
            img.caption_text = (f"item_{idx:02d} " + "detail " * 45).strip()
        await db.commit()
    r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
    assert r.status_code == 200 and r.json()["ok"], r.text
    return ds, prov, chat_id


def test_viewing_past_eight_images_trims_later_tool_text_to_fit_window(fake_llm, tmp_path):
    """Regression (Finding 1): viewing > 8 images with a known window keeps the extra images
    and trims subsequent tool-result text so the final request fits inside the window."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup_vision_many(env, count=16, max_tokens=2_048)
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Inspect 14 images then captions"},
            )).json()
            prompt_tokens = preview["manifest"]["estimated_tokens"]
            # Usable room holds prompt + 2,048 max_tokens + 14 images + ~1,100 tokens of text/overhead,
            # leaving ~2,500-3,000 chars (>= TOOL_RESULT_MIN_CHARS) for one trimmed `sample_captions`
            # call on round 1 before wrap-up fires on round 2. Without Fix C, `size_budgets`
            # (reserving only 8 images) allows > 14,000 chars of tool text after 14 images,
            # pushing later requests past `window`.
            target_usable = prompt_tokens + 2_048 + 14_000 + 1_100
            window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"context_tokens": window})
            assert r.status_code == 200, r.text

            fake_llm.replies.extend([
                _call("view_images", '{"limit": 14}'),
                _call("sample_captions", '{"limit": 20}'),
                Reply(text="Done after wrap-up."),
            ])
            _r, events = await _send(env, chat_id, "Inspect 14 images then captions")
            final = events[-1][1]
            assert final["status"] == "complete", final
            calls = final["tool_calls"]
            assert len(calls) == 2
            assert len(calls[0]["images"] or []) == 14
            assert calls[1]["status"] == "ok" and len(calls[1]["result_text"]) < 4_000
            # Wrap-up fired on round 2 once remaining room dropped below TOOL_RESULT_MIN_CHARS,
            # and the final request fits inside the context window.
            reqs = _chat_requests(fake_llm)
            last_req = reqs[-1]
            last_tokens = chat_runner.estimate_tokens(
                chat_runner._request_chars(last_req["messages"], last_req.get("tools") or []),
            )
            assert last_tokens + 2_048 <= window
            assert "tool-result size limit" in str(last_req["messages"][-1]["content"])

    run(scenario())


def test_mixed_view_images_and_text_calls_in_one_round_fit_window(fake_llm, tmp_path):
    """Regression (Finding 1, intra-round): mixing `view_images` and large text calls in the
    same round updates both remaining text room and remaining image room after each call."""
    async def scenario():
        async with api_env(tmp_path) as env:
            # Order A: `view_images` first (> 8 images), then big `sample_captions` calls in one round.
            _ds, prov, chat_id = await _setup_vision_many(env, count=16, max_tokens=2_048)
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Mixed round A"},
            )).json()
            prompt_tokens = preview["manifest"]["estimated_tokens"]
            # Room for 14 images + ~300 tokens (< TOOL_RESULT_MIN_CHARS = 1,500 chars) after images.
            target_usable = prompt_tokens + 2_048 + 14_000 + 300
            window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": window},
            )).status_code == 200

            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("view_images", '{"limit": 14}'),
                        ToolCall("sample_captions", '{"limit": 20}'),
                        ToolCall("sample_captions", '{"limit": 20}'),
                    ],
                ),
                Reply(text="Answered A."),
            ])
            _r, events = await _send(env, chat_id, "Mixed round A")
            final_a = events[-1][1]
            assert final_a["status"] == "complete", final_a
            c0, c1, c2 = final_a["tool_calls"]
            assert c0["status"] == "ok" and len(c0["images"] or []) == 14
            assert c1["status"] == "error" and "tool-result size limit" in c1["result_text"]
            assert c2["status"] == "error" and "tool-result size limit" in c2["result_text"]
            last_a = _chat_requests(fake_llm)[-1]
            last_a_tokens = chat_runner.estimate_tokens(
                chat_runner._request_chars(last_a["messages"], last_a.get("tools") or []),
            )
            assert last_a_tokens + 2_048 <= window

            # Order B: big `sample_captions` calls first, then `view_images` in the same round.
            chat_id2 = (await env.client.post(
                f"{API}/datasets/{_ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_id2}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200
            preview2 = (await env.client.post(
                f"{API}/chats/{chat_id2}/preview-context", json={"draft": "Mixed round B"},
            )).json()
            prompt_tokens2 = preview2["manifest"]["estimated_tokens"]
            # Before the round, 12 images would fit; two large `sample_captions` calls eat ~2,500+ tokens
            # so the trailing `view_images` must see fewer than 12 images left in the window.
            target_usable2 = prompt_tokens2 + 2_048 + 12_000 + 200
            window2 = int(target_usable2 / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": window2},
            )).status_code == 200

            before = len(_chat_requests(fake_llm))
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("sample_captions", '{"limit": 20}'),
                        ToolCall("sample_captions", '{"limit": 20}'),
                        ToolCall("view_images", '{"limit": 16}'),
                    ],
                ),
                Reply(text="Answered B."),
            ])
            _r, events2 = await _send(env, chat_id2, "Mixed round B")
            final_b = events2[-1][1]
            assert final_b["status"] == "complete", final_b
            b0, b1, b2 = final_b["tool_calls"]
            assert b0["status"] == "ok" and b1["status"] == "ok"
            assert b2["status"] == "ok" and len(b2["images"] or []) < 12
            assert "fit in the model's context window" in b2["result_text"]
            last_b = _chat_requests(fake_llm)[before:][-1]
            last_b_tokens = chat_runner.estimate_tokens(
                chat_runner._request_chars(last_b["messages"], last_b.get("tools") or []),
            )
            assert last_b_tokens + 2_048 <= window2

    run(scenario())


def test_viewing_up_to_eight_images_keeps_full_tool_text_budget(fake_llm, tmp_path):
    """Regression (Finding 1): viewing 8 or fewer images (already reserved up front) does not
    reduce the turn's tool-text cap below `sizing.tool_turn_chars`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup_vision_many(env, count=16, max_tokens=2_048)
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "View 8 then read captions"},
            )).json()
            prompt_tokens = preview["manifest"]["estimated_tokens"]
            # Tight enough that > 8 images would trim text, but 8 images are already reserved.
            target_usable = prompt_tokens + 2_048 + 14_000 + 600
            window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": window},
            )).status_code == 200

            fake_llm.replies.extend([
                _call("view_images", '{"limit": 8}'),
                _call("sample_captions", '{"limit": 20}'),
                _call("sample_captions", '{"limit": 20}'),
                Reply(text="Done with 8 images."),
            ])
            _r, events = await _send(env, chat_id, "View 8 then read captions")
            final = events[-1][1]
            assert final["status"] == "complete", final
            c0, c1, c2 = final["tool_calls"]
            assert len(c0["images"] or []) == 8
            # Both follow-up `sample_captions` calls ran cleanly without early trimming.
            assert c1["status"] == "ok" and c2["status"] == "ok"
            assert len(c1["result_text"]) > 2_500 and len(c2["result_text"]) > 2_500

    run(scenario())


async def _send_images(env, chat_id: str, content: str, image_ids: list[str]):
    r = await env.client.post(
        f"{API}/chats/{chat_id}/messages", json={"content": content, "image_ids": image_ids},
    )
    return r, _events(r.text)


def test_measured_image_tokens_size_context_and_view_images(fake_llm, tmp_path):
    """Per-model `image_tokens` measured in Check vision drives `build_context`,
    `images_fitting_window`, `_request_chars`, and `effective_tool_turn_chars`:
    - Efficient models (~300 tok/img) gain history room and fit more images.
    - Heavy 2048 px / uncapped models cap the upfront `view_images` reserve at 8 x 1,000
      so chat history is never starved (Finding 1), while attached images use their
      size-adjusted token count (Finding 3) and runtime `view_images` uses full `image_tokens`."""
    # Direct unit checks on per-model `image_tokens` and upward-only `prompt_tokens`.
    assert chat_runner.images_fitting_window(10_000, 20_000, 1_000, 16, image_tokens=300) == 8  # 2500 // 300
    assert chat_runner.images_fitting_window(10_000, 20_000, 1_000, 16, image_tokens=2_100) == 1  # 2500 // 2100
    # Higher real `prompt_tokens` tightens `images_fitting_window`.
    assert chat_runner.images_fitting_window(10_000, 20_000, 1_000, 8, prompt_tokens=6_500) == 1  # 8500 - 7500 = 1000
    assert chat_runner._effective_prompt_tokens(20_000, last_actual_in=6_500, last_prompt_chars=20_000) == 6_500
    assert chat_runner._effective_prompt_tokens(20_000, last_actual_in=1_000, last_prompt_chars=20_000) == 5_000
    s = analyst_context.Sizing(
        history_chars=40_000, tool_turn_chars=73_218, tool_result_chars=18_304,
        source="window", max_calls_per_round=10, max_images_per_reply=16,
    )
    # Finding 4: server overshoot keeps the 6,000 floor when prompt + remaining floor + reserve fit `window`
    # (7,000 + 1,375 + 1,000 = 9,375 <= 10,000), and trims below 6,000 once the whole window is full
    # (8,000 + 1,375 + 1,000 = 10,375 > 10,000).
    assert chat_runner.effective_tool_turn_chars(
        10_000, 20_000, 1_000, s, 500, viewed=4, prompt_tokens=7_000,
    ) == analyst_context.TOOL_TURN_MIN_CHARS
    assert chat_runner.effective_tool_turn_chars(
        10_000, 20_000, 1_000, s, 500, viewed=4, prompt_tokens=8_000,
    ) == 500
    # Finding 1 + 4 consistency: heavy images (2,119 tok/img) pass the 8,000-token upfront reserve
    # at 4 viewed images (4 * 2,119 = 8,476 > 8,000), trimming strictly to 85% without the 6,000 floor.
    assert chat_runner.effective_tool_turn_chars(
        10_000, 20_000, 1_000, s, 500, viewed=4, prompt_tokens=7_000, image_tokens=2_119,
    ) == 500 + (8_500 - 7_000 - 1_000) * 4

    async def scenario():
        async with api_env(tmp_path) as env:
            # 1. Efficient vision model: 300 tokens/image at 1024 px.
            fake_llm.image_tokens = 300
            ds, prov, chat_id = await _setup_vision_many(env, count=10, max_tokens=256)
            # Set known 1024x1024 dimensions on the dataset images.
            async with env.Session() as db:
                imgs = (await db.execute(select(Image).where(Image.dataset_id == ds["id"]))).scalars().all()
                for im in imgs:
                    im.width, im.height = 1024, 1024
                await db.commit()
            img_ids = [im["id"] for im in (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"]})).json()]

            # Compare 32k history_budget_chars: 300 tok/img vs 1,000 tok/img baseline vs 2,119 tok/img vs 4,000 fallback.
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": 32_768, "max_tokens": 2_048},
            )).status_code == 200
            pv_300 = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look"},
            )).json()
            pv_300_att = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look", "image_ids": [img_ids[0]]},
            )).json()
            # Attached image adds ~300 tokens (plus short "Attached: [[image:1]]..." line), far below 1,000.
            delta_300 = pv_300_att["manifest"]["estimated_tokens"] - pv_300["manifest"]["estimated_tokens"]
            assert 300 <= delta_300 < 400
            # Attached image in `size_budgets` lowers history_budget_chars by ~300*4/2 = 600 chars (not 2,000).
            hist_drop_300 = pv_300["manifest"]["history_budget_chars"] - pv_300_att["manifest"]["history_budget_chars"]
            assert 550 <= hist_drop_300 <= 700

            # Measure at 1,000 tok/img baseline (same 32k window): 300 tok/img must have strictly more history room.
            fake_llm.image_tokens = 1_000
            assert (await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})).status_code == 200
            pv_1000 = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look"},
            )).json()
            assert pv_300["manifest"]["history_budget_chars"] - pv_1000["manifest"]["history_budget_chars"] == 11_200

            # Finding 1: raising max_image_px to 2048 (fallback 2,000) or 99999 (fallback 4,000) or measuring
            # 2,119 tok/img must NEVER shrink history_budget_chars below the 1,000 tok/img baseline!
            assert (await env.client.patch(f"{API}/providers/{prov['id']}", json={"max_image_px": 2048})).status_code == 200
            pv_fb_2k = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look"},
            )).json()
            assert pv_fb_2k["manifest"]["history_budget_chars"] == pv_1000["manifest"]["history_budget_chars"]

            assert (await env.client.patch(f"{API}/providers/{prov['id']}", json={"max_image_px": 99999})).status_code == 200
            pv_fb_4k = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look"},
            )).json()
            assert pv_fb_4k["manifest"]["history_budget_chars"] == pv_1000["manifest"]["history_budget_chars"]

            assert (await env.client.patch(f"{API}/providers/{prov['id']}", json={"max_image_px": 2048})).status_code == 200
            fake_llm.image_tokens = 2_119
            r_probe = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
            assert r_probe.status_code == 200 and r_probe.json()["image_tokens"] == 2_119
            pv_2119 = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look"},
            )).json()
            assert pv_2119["manifest"]["history_budget_chars"] == pv_1000["manifest"]["history_budget_chars"]

            # Test Gap 4: attaching a full-size 2048x2048 image reduces history_budget_chars by ~2,119*4/2 = 4,238 chars.
            async with env.Session() as db:
                im0 = await db.get(Image, img_ids[0])
                im1 = await db.get(Image, img_ids[1])
                im0.width, im0.height = 2048, 2048
                im1.width, im1.height = 2048, 2048
                await db.commit()
            pv_2119_att = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look", "image_ids": [img_ids[0]]},
            )).json()
            hist_drop_2119 = pv_2119["manifest"]["history_budget_chars"] - pv_2119_att["manifest"]["history_budget_chars"]
            assert 4_200 <= hist_drop_2119 <= 4_350

            # Test Gap 6: `_execute` counts images in `messages` at `cfg.image_tokens` (2,119), not default 1,000.
            # Send 2 attached 2048x2048 images (= 4,238 tokens vs 2,000 at default 1,000) and call `view_images`
            # with `usage=False` so `_effective_prompt_tokens` relies purely on `_execute`'s `_request_chars`.
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"max_tokens": 256},
            )).status_code == 200
            pv_2att = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context",
                json={"draft": "Look with 2", "image_ids": [img_ids[0], img_ids[1]]},
            )).json()
            # Usable room leaves ~2,600 tokens beyond the 2 attached images (at 2,119 each):
            # - Counting attached images at 2,119 -> 2,600 // 2,119 == 1 viewed image fits.
            # - Counting attached images at default 1,000 would under-count by 2,238 tokens -> 2 images would fit!
            target_usable_gap6 = pv_2att["manifest"]["estimated_tokens"] + 256 + 2_600
            win_gap6 = int(target_usable_gap6 / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": win_gap6},
            )).status_code == 200
            fake_llm.replies.extend([
                Reply(text="", finish_reason="tool_calls", tool_calls=[ToolCall("view_images", '{"limit": 8}')], usage=False),
                Reply(text="Saw one extra."),
            ])
            _r_g6, ev_g6 = await _send_images(env, chat_id, "Look with 2", [img_ids[0], img_ids[1]])
            c0_g6 = ev_g6[-1][1]["tool_calls"][0]
            assert c0_g6["status"] == "ok" and len(c0_g6["images"] or []) == 1

            # 2. Efficient model (300 tok/img) fits 5-7 viewed images in ~2,100 usable tokens.
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"max_image_px": 1024},
            )).status_code == 200
            fake_llm.image_tokens = 300
            assert (await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})).status_code == 200
            chat_eff = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_eff}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200
            plain = (await env.client.post(
                f"{API}/chats/{chat_eff}/preview-context", json={"draft": "Look"},
            )).json()
            target_usable = plain["manifest"]["estimated_tokens"] + 256 + 2_100
            tight_window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": tight_window},
            )).status_code == 200
            fake_llm.replies.extend([_call("view_images", '{"limit": 8}'), Reply(text="Saw them.")])
            _r, events = await _send(env, chat_eff, "Look")
            c0 = events[-1][1]["tool_calls"][0]
            assert c0["status"] == "ok" and 5 <= len(c0["images"] or []) <= 7

            # 3. Finding 3: small 512x512 attached images under uncapped max_image_px + 16,384 tok/img
            #    are priced at the 1,000-token floor, passing a 200,000 billed budget with 80,000 used.
            async with env.Session() as db:
                for iid in img_ids[:8]:
                    im = await db.get(Image, iid)
                    im.width, im.height = 512, 512
                await db.commit()
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}",
                json={"max_image_px": 99999, "billed": True, "send_images": True, "context_tokens": 1_000_000},
            )).status_code == 200
            assert (await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={})).json()["ok"]
            chat_f3 = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_f3}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200
            from backend.models import LlmUsage, OpenAIProvider
            async with env.Session() as db:
                prow = await db.get(OpenAIProvider, prov["id"])
                prow.vision_probe = {
                    "fake-chat": {
                        "ok": True, "checked_at": "x", "detail": "y",
                        "image_tokens": 16_384, "max_image_px": 4096,
                    }
                }
                db.add(LlmUsage(
                    day=chat_runner.local_day(), chat_id=chat_f3, provider_id=prov["id"],
                    tokens_in=80_000, tokens_out=0, estimated=False, billed=True,
                ))
                await db.commit()
            pv_f3 = (await env.client.post(
                f"{API}/chats/{chat_f3}/preview-context",
                json={"draft": "Look at 8 small", "image_ids": img_ids[:8]},
            )).json()
            assert pv_f3["manifest"]["estimated_tokens"] < 20_000
            fake_llm.replies.append(Reply(text="Saw small images."))
            r_f3, ev_f3 = await _send_images(env, chat_f3, "Look at 8 small", img_ids[:8])
            assert r_f3.status_code == 200 and ev_f3[-1][1]["status"] == "complete"

    run(scenario())


def test_round2_real_tokens_in_safety_net(fake_llm, tmp_path):
    """When the server reports a real `tokens_in` higher than our character estimate on a
    completed tool round, subsequent `images_fitting_window`, `_run_tools` trimming,
    `_execute` wrap-up, and billed `_budget_stop` checks tighten immediately."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup_vision_many(env, count=16, max_tokens=256)
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Check window"},
            )).json()
            prompt_tokens = preview["manifest"]["estimated_tokens"]
            # Room for 5 images at 1,000 tok/img based on estimate alone...
            target_usable = prompt_tokens + 256 + 5_300
            window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": window},
            )).status_code == 200

            # ...but Round 0 reports real `prompt_tokens` 3,000 tokens HIGHER than estimated,
            # leaving room for only ~2 images instead of 5.
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[ToolCall("view_images", '{"limit": 6}')],
                    prompt_tokens=prompt_tokens + 3_000,
                ),
                Reply(text="Done."),
            ])
            _r, events = await _send(env, chat_id, "Check window")
            c0 = events[-1][1]["tool_calls"][0]
            assert c0["status"] == "ok" and len(c0["images"] or []) == 2
            assert "fit in the model's context window" in c0["result_text"]

            # Upward-only guarantee inside `_execute`: when the server reports a *lower*
            # `prompt_tokens` than our estimate, `images_fitting_window` does not inflate.
            chat_id_lo = (await env.client.post(
                f"{API}/datasets/{_ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_id_lo}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[ToolCall("view_images", '{"limit": 8}')],
                    prompt_tokens=100,
                ),
                Reply(text="Done low."),
            ])
            _r_lo, events_lo = await _send(env, chat_id_lo, "Check window")
            c0_lo = events_lo[-1][1]["tool_calls"][0]
            assert c0_lo["status"] == "ok" and len(c0_lo["images"] or []) == 5

            # Test Gap 2 (`prompt_tokens` in `_run_tools`): on a 64k window where normal
            # `sizing.tool_result_chars` is large (> 10,000 chars, so untrimmed `sample_captions`
            # returns > 4,000 chars), a Round 0 `prompt_tokens` filling the whole window trims
            # Call 0 down to `TOOL_RESULT_MIN_CHARS` (<= 1,700 chars) and stops Call 1.
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": 65_536},
            )).status_code == 200
            chat_id_txt = (await env.client.post(
                f"{API}/datasets/{_ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_id_txt}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200
            # Baseline untrimmed `sample_captions(limit=16)` produces > 4,000 chars.
            pv_64k = (await env.client.post(
                f"{API}/chats/{chat_id_txt}/preview-context", json={"draft": "Read captions"},
            )).json()
            assert pv_64k["manifest"]["tool_result_chars"] >= 6_000
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("sample_captions", '{"limit": 16}'),
                        ToolCall("tag_stats", "{}"),
                    ],
                    prompt_tokens=64_500,  # 64,500 + 1,500 floor + 256 > 65,536
                ),
                Reply(text="Trimmed text."),
            ])
            _r_txt, events_txt = await _send(env, chat_id_txt, "Read captions")
            c0_txt, c1_txt = events_txt[-1][1]["tool_calls"]
            assert c0_txt["status"] == "ok" and len(c0_txt["result_text"]) <= 1_700
            assert c1_txt["status"] == "error" and "tool-result size limit" in c1_txt["result_text"]

            # Test Gap 5 (`prompt_tokens` in `_execute`): Round 0 runs one tiny call (`count_images`)
            # and reports `prompt_tokens` filling the window. Before Round 1, `_execute` must
            # see `effective_tool_turn_chars` leave < TOOL_RESULT_MIN_CHARS and inject wrap-up
            # instead of executing a Round 1 tool call.
            chat_id_exec = (await env.client.post(
                f"{API}/datasets/{_ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_id_exec}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200
            before_exec = len(_chat_requests(fake_llm))
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[ToolCall("count_images", "{}")],
                    prompt_tokens=64_500,
                ),
                _call("list_snapshots"),  # must be refused on wrap-up, not executed
                Reply(text="Wrapped from _execute."),
            ])
            _r_ex, events_ex = await _send(env, chat_id_exec, "Count then wrap")
            final_ex = events_ex[-1][1]
            assert final_ex["status"] == "complete" and final_ex["content"] == "Wrapped from _execute."
            assert [c["name"] for c in final_ex["tool_calls"]] == ["count_images"]
            round1_req = _chat_requests(fake_llm)[before_exec + 1]
            assert "tool-result size limit" in round1_req["messages"][-1]["content"]

            # Billed provider: a high real `prompt_tokens` on Round 0 trips `_budget_stop`
            # before Round 1 even when the character estimate alone would have passed.
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"billed": True, "send_images": True},
            )).status_code == 200
            # Re-probe tools after switching `billed` (which clears probes).
            assert (await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={})).json()["ok"]
            chat_id2 = (await env.client.post(
                f"{API}/datasets/{_ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_chat_budget_tokens": 50_000, "analyst_daily_budget_tokens": 50_000},
            )).status_code == 200
            # Round 0 reports 30,000 real prompt tokens (leaving 20,000 in chat budget), so
            # Round 1 (estimated at >= 30,000 + 256 > 20,000 remaining) must stop on budget.
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[ToolCall("count_images", "{}")],
                    prompt_tokens=30_000,
                ),
                Reply(text="Should not run."),
            ])
            _r2, events2 = await _send(env, chat_id2, "Count them")
            final2 = events2[-1][1]
            assert final2["error_kind"] == "budget"

    run(scenario())


def test_non_default_chat_model_uses_its_own_measured_image_tokens(fake_llm, tmp_path):
    """Test Gap 3: a chat whose `model` differs from `provider.default_model` resolves
    its own measured `image_tokens` in both `build_context` and `provider_snapshot`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            # Provider's default model ("fake-chat") is measured heavy (2,100 tok/img).
            fake_llm.image_tokens = 2_100
            ds, prov, _default_chat = await _setup_vision_many(env, count=10, max_tokens=256)
            async with env.Session() as db:
                imgs = (await db.execute(select(Image).where(Image.dataset_id == ds["id"]))).scalars().all()
                for im in imgs:
                    im.width, im.height = 1024, 1024
                await db.commit()
            img_id = (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"]})).json()[0]["id"]

            # Probe a second, non-default model ("light-model") that is efficient (300 tok/img).
            assert (await env.client.post(
                f"{API}/providers/{prov['id']}/probe-tools", json={"model": "light-model"},
            )).json()["ok"]
            fake_llm.image_tokens = 300
            r_vp = await env.client.post(
                f"{API}/providers/{prov['id']}/probe-vision", json={"model": "light-model"},
            )
            assert r_vp.status_code == 200 and r_vp.json()["image_tokens"] == 300

            chat_id = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats",
                json={"provider_id": prov["id"], "model": "light-model"},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_id}", json={"privacy": {**SHARE_ALL, "images": True}},
            )).status_code == 200

            plain = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look"},
            )).json()
            attached = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Look", "image_ids": [img_id]},
            )).json()
            delta = attached["manifest"]["estimated_tokens"] - plain["manifest"]["estimated_tokens"]
            assert 300 <= delta < 400

            # Tight window leaving ~2,100 usable tokens: light-model (300 tok/img) fits 5-7 images,
            # whereas reading provider.default_model (2,100 tok/img) would fit at most 1.
            target_usable = plain["manifest"]["estimated_tokens"] + 256 + 2_100
            window = int(target_usable / analyst_context.USABLE_WINDOW_SHARE) + 1
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": window},
            )).status_code == 200
            fake_llm.replies.extend([_call("view_images", '{"limit": 8}'), Reply(text="Saw many.")])
            _r, events = await _send(env, chat_id, "Look")
            c0 = events[-1][1]["tool_calls"][0]
            assert c0["status"] == "ok" and 5 <= len(c0["images"] or []) <= 7

    run(scenario())


def test_small_window_server_overshoot_keeps_tool_floor_until_window_full(fake_llm, tmp_path):
    """Finding 4: on a small 16k window with images off, a modest server token overshoot
    keeps the 6,000-char `TOOL_TURN_MIN_CHARS` floor while prompt + floor + output reserve
    fit the whole window, and cuts tools off once the whole window really is full."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(
                env, privacy={**SHARE_ALL, "images": False}, max_tokens=2_048,
            )
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": 16_384},
            )).status_code == 200
            # Build enough history so the prompt sits around ~11,000 tokens (~850 tokens inside
            # 85% usable = 13,926 - 2,048 = 11,878, while full window leaves ~3,300 tokens).
            async with env.Session() as db:
                from backend.models import ChatMessage
                filler = "history context detail " * 80
                for seq in range(20):
                    db.add(ChatMessage(
                        chat_id=chat_id, seq=seq,
                        role="user" if seq % 2 == 0 else "assistant",
                        content=f"Turn {seq}: {filler}",
                        status="complete",
                    ))
                await db.commit()
            pv = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Run tools"},
            )).json()
            est = pv["manifest"]["estimated_tokens"]
            assert est < 12_000

            # Case A: server overshoot puts `used_tokens` at ~11,450 (only ~428 tokens = 1,712 chars
            # left under 85% usable = 13,926 - 2,048 = 11,878, which would block calls 1 & 2 and Round 1
            # without the floor, while 11,450 + 1,500 floor + 2,048 <= 16,384 fits the whole window).
            overshoot_in = max(est + 400, 11_450)
            assert overshoot_in + 1_500 + 2_048 <= 16_384
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("sample_captions", '{"limit": 5}'),
                        ToolCall("tag_stats", "{}"),
                        ToolCall("breakdown", '{"by": "subfolder"}'),
                    ],
                    prompt_tokens=overshoot_in,
                ),
                _call("list_snapshots"),
                Reply(text="All ran."),
            ])
            _r_ok, ev_ok = await _send(env, chat_id, "Run tools")
            final_ok = ev_ok[-1][1]
            assert final_ok["status"] == "complete"
            assert [c["name"] for c in final_ok["tool_calls"]] == [
                "sample_captions", "tag_stats", "breakdown", "list_snapshots",
            ]
            assert all(c["status"] == "ok" for c in final_ok["tool_calls"]), final_ok["tool_calls"]

            # Case B: window really is full (prompt_tokens = 13,500 -> 13,500 + 1,500 + 2,048 = 17,048 > 16,384).
            # Only the first Round 0 call runs; calls 1 and 2 hit the size limit and Round 1 wraps up.
            chat_full = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()["id"]
            assert (await env.client.patch(
                f"{API}/chats/{chat_full}", json={"privacy": {**SHARE_ALL, "images": False}},
            )).status_code == 200
            fake_llm.replies.extend([
                Reply(
                    text="", finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("sample_captions", '{"limit": 5}'),
                        ToolCall("tag_stats", "{}"),
                        ToolCall("breakdown", '{"by": "subfolder"}'),
                    ],
                    prompt_tokens=13_500,
                ),
                Reply(text="Stopped cleanly."),
            ])
            _r_full, ev_full = await _send(env, chat_full, "Run on full window")
            final_full = ev_full[-1][1]
            assert final_full["status"] == "complete"
            c0, c1, c2 = final_full["tool_calls"]
            assert c0["status"] == "ok"
            assert c1["status"] == "error" and "tool-result size limit" in c1["result_text"]
            assert c2["status"] == "error" and "tool-result size limit" in c2["result_text"]

    run(scenario())


def test_docs_tools_round_trip_with_all_dataset_privacy_off_and_invalid_doc_ref(fake_llm, tmp_path):
    """`search_docs` and `read_doc` stay offered with every dataset privacy toggle off,
    never add dataset categories to the reply manifest, and invalid `[[doc:...]]` citations
    are recorded in `invalid_refs` while valid ones are accepted."""
    async def scenario():
        async with api_env(tmp_path) as env:
            all_off = {c: False for c in SHARE_ALL}
            _ds, _p, chat_id = await _setup(env, privacy=all_off)
            r, events = await _send(env, chat_id, "How does delimiter mode work? [[fake:docs]]")
            assert r.status_code == 200
            final = events[-1][1]
            assert final["status"] == "complete"
            assert [c["name"] for c in final["tool_calls"]] == ["search_docs", "read_doc"]
            assert all(c["status"] == "ok" for c in final["tool_calls"])
            assert all(c["categories"] == [] for c in final["tool_calls"])
            assert "[[doc:captioning#delimiter-mode]]" in final["content"]
            assert final["invalid_refs"] == ["doc:no-such-page"]
            # Reading docs never marks any dataset privacy category as sent.
            sent_cats = [
                cat for cat, info in final["context_manifest"]["categories"].items()
                if (info or {}).get("sent")
            ]
            assert sent_cats == []
            first = _chat_requests(fake_llm)[0]
            assert _offered(first) == ["search_docs", "read_doc"]
            # With every dataset privacy box off, the prompt uses the short docs-only prompt
            # and never names unoffered dataset tools.
            sys_prompt = first["messages"][0]["content"]
            assert "search_docs" in sys_prompt and "read_doc" in sys_prompt
            for unoffered in (
                "count_images", "make_set", "sample_captions", "list_images",
                "view_images", "breakdown", "search_visual", "find_near_duplicates",
            ):
                assert unoffered not in sys_prompt, unoffered

    run(scenario())
