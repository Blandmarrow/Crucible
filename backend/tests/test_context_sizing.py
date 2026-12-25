"""The history budget and tool caps sized to the model's context window (M12 follow-up
batch A). See docs/dev/analyst/chat-history.md § Sizing to the window.
"""
import math

from sqlalchemy import select

from backend.models import ChatMessage
from backend.services import analyst_context as ac
from backend.services import chat_runner
from backend.services.analyst_context import ContextItem, render_tool_result, size_budgets
from backend.tests.conftest import API, api_env, run
from backend.tests.test_analyst_tools import ALL_ON
from backend.tests.test_chat_send import _send
from backend.tests.test_chat_tools import SHARE_ALL, _setup


def _usable_room(window: int, fixed: int, max_tokens: int) -> int:
    return (int(window * ac.USABLE_WINDOW_SHARE) - math.ceil(fixed / ac.CHARS_PER_TOKEN) - max_tokens) * ac.CHARS_PER_TOKEN


# --- The rule ---------------------------------------------------------------------


def test_an_unknown_window_keeps_the_fixed_sizes():
    s = size_budgets(None, fixed_chars=10_000, max_tokens=4096, tools_offered=True, billed=False, billed_cap=24_000, local_cap=96_000)
    assert (s.history_chars, s.tool_turn_chars, s.tool_result_chars, s.source) == (24_000, 24_000, 6_000, "default")
    assert size_budgets(0, fixed_chars=0, max_tokens=1, tools_offered=False, billed=False, billed_cap=9, local_cap=96_000).source == "default"


def test_a_billed_provider_with_no_window_takes_the_setting():
    """Most remote APIs report no window: the setting is still what sizes a billed send."""
    s = size_budgets(None, fixed_chars=10_000, max_tokens=4096, tools_offered=True, billed=True, billed_cap=50_000, local_cap=96_000)
    assert (s.history_chars, s.tool_turn_chars, s.tool_result_chars, s.source) == (50_000, 50_000, 12_500, "billed cap")
    s = size_budgets(None, fixed_chars=10_000, max_tokens=4096, tools_offered=False, billed=True, billed_cap=8_000, local_cap=96_000)
    assert (s.history_chars, s.tool_turn_chars, s.source) == (8_000, 24_000, "billed cap")


def test_a_round_of_calls_shares_what_the_turn_has_left():
    s = ac.Sizing(history_chars=40_000, tool_turn_chars=40_000, tool_result_chars=10_000, source="window")
    assert chat_runner.result_cap(s, 0, 1) == 10_000           # one call: the result cap
    assert chat_runner.result_cap(s, 0, 5) == 8_000            # five calls share the 40,000
    assert chat_runner.result_cap(s, 36_000, 2) == 2_000       # little left: each gets its share
    assert chat_runner.result_cap(s, 39_900, 5) == ac.TOOL_RESULT_MIN_CHARS  # never below the floor
    assert chat_runner.result_cap(s, 0, 9) == 8_000            # calls past the fifth do not run
    # With a higher per-round call limit (local default 10), all 10 share the turn.
    s10 = ac.Sizing(
        history_chars=40_000, tool_turn_chars=40_000, tool_result_chars=10_000,
        source="window", max_calls_per_round=10,
    )
    assert chat_runner.result_cap(s10, 0, 10) == 4_000


def test_history_and_the_tool_turn_split_the_room_the_window_leaves():
    room = _usable_room(32_768, 12_000, 4096)
    s = size_budgets(32_768, fixed_chars=12_000, max_tokens=4096, tools_offered=True, billed=False, billed_cap=24_000, local_cap=96_000)
    assert (s.history_chars, s.tool_turn_chars, s.tool_result_chars, s.source) == (room // 2, room // 2, room // 8, "window")
    # Without tools, history takes it all, and the tool caps stay as they were.
    s = size_budgets(32_768, fixed_chars=12_000, max_tokens=4096, tools_offered=False, billed=False, billed_cap=24_000, local_cap=96_000)
    assert (s.history_chars, s.tool_turn_chars, s.tool_result_chars) == (room, 24_000, 6_000)


def test_a_small_window_leaves_history_little_and_the_tool_caps_their_floors():
    # LM Studio's 4,096 with Max tokens 1,000 and a 2,000-token prompt: about 480 tokens left.
    s = size_budgets(4096, fixed_chars=8_000, max_tokens=1000, tools_offered=True, billed=False, billed_cap=24_000, local_cap=96_000)
    assert s.history_chars == _usable_room(4096, 8_000, 1000) // 2 < 1_000
    assert (s.tool_turn_chars, s.tool_result_chars, s.source) == (ac.TOOL_TURN_MIN_CHARS, ac.TOOL_RESULT_MIN_CHARS, "window")
    # A prompt bigger than the window leaves no room at all, never a negative one.
    s = size_budgets(4096, fixed_chars=40_000, max_tokens=1000, tools_offered=False, billed=False, billed_cap=24_000, local_cap=96_000)
    assert s.history_chars == 0


def test_a_large_window_is_capped_billed_or_local():
    local = size_budgets(131_072, fixed_chars=12_000, max_tokens=4096, tools_offered=True, billed=False, billed_cap=24_000, local_cap=96_000)
    assert (local.history_chars, local.tool_turn_chars, local.tool_result_chars, local.source) == (
        96_000, 96_000, 24_000, "local ceiling")
    billed = size_budgets(1_048_576, fixed_chars=12_000, max_tokens=8192, tools_offered=True, billed=True, billed_cap=24_000, local_cap=96_000)
    assert (billed.history_chars, billed.tool_turn_chars, billed.tool_result_chars, billed.source) == (
        24_000, 24_000, 6_000, "billed cap")
    # A lower local setting holds a large window lower still.
    held = size_budgets(131_072, fixed_chars=12_000, max_tokens=4096, tools_offered=False, billed=False,
                        billed_cap=24_000, local_cap=10_000)
    assert (held.history_chars, held.source) == (10_000, "local ceiling")


def test_a_tool_result_stops_at_its_send_s_cap():
    many = [ContextItem("captions", "x" * 290) for _ in range(40)]
    small = render_tool_result("t", many, ALL_ON, max_chars=2_000)
    assert small.chars <= 2_000 and "capped at 2,000 characters" in small.text
    big = render_tool_result("t", many, ALL_ON, max_chars=20_000)
    assert big.cut == 0 and big.chars > 6_000


# --- Preview and send ---------------------------------------------------------------


async def _stored_manifest(env, chat_id: str) -> dict:
    async with env.Session() as db:
        msg = (await db.execute(
            select(ChatMessage).where(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant")
            .order_by(ChatMessage.seq.desc())
        )).scalars().first()
        return msg.context_manifest


def test_the_preview_and_the_send_size_the_same_way(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, privacy=SHARE_ALL, max_tokens=1000)
            preview = f"{API}/chats/{chat_id}/preview-context"

            # No window the server reports: the fixed sizes.
            m = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert (m["history_budget_chars"], m["tool_turn_chars"], m["sizing"]) == (24_000, 24_000, "default")

            # A typed window of 16,384 sizes both, and the meter's tool reserve follows.
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"context_tokens": 16_384})
            assert r.status_code == 200, r.text
            out = (await env.client.post(preview, json={"draft": "hi"})).json()
            m = out["manifest"]
            assert m["sizing"] == "window" and 0 < m["history_budget_chars"] < 24_000
            assert m["tool_result_chars"] == max(m["tool_turn_chars"] // 4, ac.TOOL_RESULT_MIN_CHARS)
            assert out["context"]["tool_reserve"] == math.ceil(m["tool_turn_chars"] / ac.CHARS_PER_TOKEN)

            _r, events = await _send(env, chat_id, "hi")
            assert events[-1][1]["status"] == "complete"
            sent = await _stored_manifest(env, chat_id)
            for key in ("history_budget_chars", "tool_turn_chars", "tool_result_chars", "sizing"):
                assert sent[key] == m[key], key
    run(scenario())


def test_the_preview_keeps_the_history_the_send_keeps(fake_llm, tmp_path):
    """The draft counts against the budget and the floor in the preview as the stored
    message does in the send, so the two keep and drop the same earlier messages."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, privacy=SHARE_ALL, max_tokens=256)
            preview = f"{API}/chats/{chat_id}/preview-context"
            fixed = (await env.client.post(preview, json={"draft": ""})).json()["manifest"]["total_chars"]
            # A window that leaves history about 4,000 characters, with tools splitting it.
            window = math.ceil((math.ceil(fixed / ac.CHARS_PER_TOKEN) + 256 + 2_000) / ac.USABLE_WINDOW_SHARE) + 1
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"context_tokens": window})
            assert r.status_code == 200, r.text
            async with env.Session() as db:
                for i in range(12):
                    db.add(ChatMessage(chat_id=chat_id, seq=i, role="user" if i % 2 == 0 else "assistant",
                                       content=f"{i} " + "x" * 500, status="complete"))
                await db.commit()

            draft = "  the next question, with spaces around it  " + "y" * 300
            before = (await env.client.post(preview, json={"draft": draft})).json()["manifest"]
            assert before["history_dropped"] > 0 and before["history_messages"] >= ac.HISTORY_FLOOR_MESSAGES - 1
            _r, events = await _send(env, chat_id, draft)
            assert events[-1][1]["status"] == "complete"
            sent = await _stored_manifest(env, chat_id)
            # The send's history holds the draft as its newest stored message.
            assert sent["history_messages"] == before["history_messages"] + 1
            assert sent["history_dropped"] == before["history_dropped"]
            assert sent["total_chars"] == before["total_chars"]
    run(scenario())


def test_a_billed_provider_is_capped_by_the_setting(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, billed=True, privacy=SHARE_ALL, max_tokens=1000)
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"context_tokens": 1_000_000})
            assert r.status_code == 200, r.text
            preview = f"{API}/chats/{chat_id}/preview-context"
            m = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert (m["history_budget_chars"], m["sizing"]) == (24_000, "billed cap")

            r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_billed_history_chars": 50_000})
            assert r.status_code == 200 and r.json()["analyst_billed_history_chars"] == 50_000
            m = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert (m["history_budget_chars"], m["tool_turn_chars"], m["tool_result_chars"]) == (50_000, 50_000, 12_500)

            # Out of bounds is refused, not clamped.
            r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_billed_history_chars": 100})
            assert r.status_code == 422
    run(scenario())


def test_a_free_provider_is_capped_by_the_local_setting(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env, privacy=SHARE_ALL, max_tokens=1000)
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"context_tokens": 1_000_000})
            assert r.status_code == 200, r.text
            preview = f"{API}/chats/{chat_id}/preview-context"
            m = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert (m["history_budget_chars"], m["sizing"]) == (ac.LOCAL_HISTORY_DEFAULT_CHARS, "local ceiling")

            r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_local_history_chars": 50_000})
            assert r.status_code == 200 and r.json()["analyst_local_history_chars"] == 50_000
            # The billed setting is its own field and is left as it was.
            assert r.json()["analyst_billed_history_chars"] == ac.BILLED_HISTORY_DEFAULT_CHARS
            m = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert (m["history_budget_chars"], m["tool_turn_chars"], m["tool_result_chars"]) == (50_000, 50_000, 12_500)

            for bad in (100, ac.HISTORY_SETTING_MAX_CHARS + 4):
                r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_local_history_chars": bad})
                assert r.status_code == 422
    run(scenario())


def test_tool_loop_limit_settings_bounds_and_upfront_image_reserve_cap(fake_llm, tmp_path):
    """Decision 25 Step 4: six loop-limit columns with bounds 1..10,000, unchanged billed
    defaults (4, 5, 8), manifest reporting, and upfront `view_images` reservation capped at 8."""
    async def scenario():
        async with api_env(tmp_path) as env:
            t = (await env.client.get(f"{API}/settings/thresholds")).json()
            assert (
                t["analyst_local_max_tool_rounds"],
                t["analyst_local_max_calls_per_round"],
                t["analyst_local_max_images_per_reply"],
            ) == (12, 10, 16)
            assert (
                t["analyst_billed_max_tool_rounds"],
                t["analyst_billed_max_calls_per_round"],
                t["analyst_billed_max_images_per_reply"],
            ) == (4, 5, 8)

            # Bounds: 1 and 10,000 succeed; 0 and 10,001 are refused with 422.
            for field in (
                "analyst_local_max_tool_rounds",
                "analyst_local_max_calls_per_round",
                "analyst_local_max_images_per_reply",
                "analyst_billed_max_tool_rounds",
                "analyst_billed_max_calls_per_round",
                "analyst_billed_max_images_per_reply",
            ):
                for ok_val in (1, 10_000):
                    r = await env.client.patch(f"{API}/settings/thresholds", json={field: ok_val})
                    assert r.status_code == 200 and r.json()[field] == ok_val
                for bad_val in (0, 10_001):
                    r = await env.client.patch(f"{API}/settings/thresholds", json={field: bad_val})
                    assert r.status_code == 422

            # Restore defaults before checking upfront reservation.
            await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_local_max_tool_rounds": 12,
                "analyst_local_max_calls_per_round": 10,
                "analyst_local_max_images_per_reply": 8,
                "analyst_billed_max_tool_rounds": 4,
                "analyst_billed_max_calls_per_round": 5,
                "analyst_billed_max_images_per_reply": 8,
            })

            _ds, prov, chat_id = await _setup(env, privacy={**SHARE_ALL, "images": True}, max_tokens=1000)
            r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
            assert r.status_code == 200 and r.json()["ok"], r.text
            assert (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"context_tokens": 32_768},
            )).status_code == 200
            preview = f"{API}/chats/{chat_id}/preview-context"

            m_at_8 = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert (m_at_8["max_tool_rounds"], m_at_8["max_calls_per_round"], m_at_8["max_images_per_reply"]) == (
                12, 10, 8
            )

            # Raising max_images_per_reply to 100 must NOT reserve 100 images up front:
            # reservation caps at 8 so chat history is never starved.
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_images_per_reply": 100},
            )).status_code == 200
            m_at_100 = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert m_at_100["max_images_per_reply"] == 100
            assert abs(m_at_100["history_budget_chars"] - m_at_8["history_budget_chars"]) <= 16

            # Lowering max_images_per_reply to 2 reserves only 2 images, freeing ~6,000 tokens
            # (split across history and tool results -> ~+12,000 chars of history).
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_images_per_reply": 2},
            )).status_code == 200
            m_at_2 = (await env.client.post(preview, json={"draft": "hi"})).json()["manifest"]
            assert m_at_2["max_images_per_reply"] == 2
            assert m_at_2["history_budget_chars"] > m_at_8["history_budget_chars"] + 10_000

    run(scenario())
