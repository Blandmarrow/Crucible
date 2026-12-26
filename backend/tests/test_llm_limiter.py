"""The per-provider limit shared by analyst chats and caption jobs (`services/llm_limiter`)."""
import asyncio

import pytest

from backend.services import llm_limiter
from backend.services.llm_limiter import SlotSkipped, in_use, resize, slot


def _run(coro):
    return asyncio.run(coro)


def test_slots_are_first_come_first_served_and_released_on_cancel():
    async def scenario():
        order: list[int] = []
        gate = asyncio.Event()

        async def holder():
            async with slot("p", 1):
                await gate.wait()

        async def waiter(n: int):
            async with slot("p", 1):
                order.append(n)

        first = asyncio.create_task(holder())
        await asyncio.sleep(0)
        waiters = [asyncio.create_task(waiter(n)) for n in range(3)]
        await asyncio.sleep(0.01)
        assert in_use("p") == 1 and order == []
        # A waiter cancelled while queued gives up its place without taking a slot.
        waiters[1].cancel()
        gate.set()
        await asyncio.gather(first, waiters[0], waiters[2], return_exceptions=True)
        assert order == [0, 2]
        assert in_use("p") == 0

    _run(scenario())


def test_resize_applies_in_place_whatever_size_callers_pass():
    async def scenario():
        gate = asyncio.Event()
        running = 0
        peak = 0

        async def call(size_seen: int):
            nonlocal running, peak
            # Each caller passes its own, possibly stale, copy of the setting.
            async with slot("q", size_seen):
                running += 1
                peak = max(peak, running)
                await gate.wait()
                running -= 1

        tasks = [asyncio.create_task(call(1)), asyncio.create_task(call(4)), asyncio.create_task(call(4))]
        await asyncio.sleep(0.01)
        assert in_use("q") == 1  # made at size 1; a caller's 4 does not split it
        resize("q", 3)
        await asyncio.sleep(0.01)
        assert in_use("q") == 3
        gate.set()
        await asyncio.gather(*tasks)
        assert peak == 3 and in_use("q") == 0

    _run(scenario())


def test_a_waiter_with_stop_gives_up_unsent(monkeypatch):
    monkeypatch.setattr(llm_limiter, "STOP_POLL_S", 0.02)

    async def scenario():
        stop = False
        gate = asyncio.Event()

        async def holder():
            async with slot("r", 1):
                await gate.wait()

        h = asyncio.create_task(holder())
        await asyncio.sleep(0)

        async def stoppable():
            async with slot("r", 1, stop=lambda: stop):
                return "sent"

        w = asyncio.create_task(stoppable())
        await asyncio.sleep(0.05)
        stop = True
        with pytest.raises(SlotSkipped):
            await w
        assert in_use("r") == 1  # only the holder
        gate.set()
        await h
        assert in_use("r") == 0
        # Stop already set: refused at once, even with a slot free.
        with pytest.raises(SlotSkipped):
            async with slot("r", 1, stop=lambda: True):
                pass

    _run(scenario())


def test_a_new_loop_gets_a_new_limit():
    async def hold():
        async with slot("s", 1):
            return in_use("s")

    assert _run(hold()) == 1
    # A limit left on a closed loop is not reused, so nothing is still "held".
    assert _run(hold()) == 1


# ── M13 Phase 2: 2-tier priority, server_root keying, KV-cache grace, on_wait, prompt_generator ──


def test_interactive_jumps_ahead_of_background_waiters():
    async def scenario():
        order: list[str] = []
        gate = asyncio.Event()

        async def holder():
            async with slot("prio", 1, priority=llm_limiter.BACKGROUND):
                await gate.wait()

        async def waiter(label: str, prio: int):
            async with slot("prio", 1, priority=prio):
                order.append(label)

        h = asyncio.create_task(holder())
        await asyncio.sleep(0)
        b1 = asyncio.create_task(waiter("bg1", llm_limiter.BACKGROUND))
        b2 = asyncio.create_task(waiter("bg2", llm_limiter.BACKGROUND))
        await asyncio.sleep(0.01)
        i1 = asyncio.create_task(waiter("chat1", llm_limiter.INTERACTIVE))
        i2 = asyncio.create_task(waiter("chat2", llm_limiter.INTERACTIVE))
        await asyncio.sleep(0.01)
        assert llm_limiter.waiting("prio") == 4

        gate.set()
        await asyncio.gather(h, b1, b2, i1, i2)
        assert order == ["chat1", "chat2", "bg1", "bg2"]

    _run(scenario())


def test_local_providers_share_server_root_and_min_concurrency():
    async def scenario():
        gate = asyncio.Event()

        async def hold_a():
            async with slot("prov_a", 3, base_url="http://127.0.0.1:8080/v1"):
                await gate.wait()

        async def hold_b():
            # Second row on same local server with max_concurrent=1 tightens the shared limit to 1.
            async with slot("prov_b", 1, base_url="http://127.0.0.1:8080/v1/"):
                return "ran_b"

        ta = asyncio.create_task(hold_a())
        await asyncio.sleep(0.01)
        tb = asyncio.create_task(hold_b())
        await asyncio.sleep(0.02)
        assert not tb.done(), "second local provider on same server_root must share concurrency=1"
        assert llm_limiter.in_use("prov_a", base_url="http://127.0.0.1:8080/v1") == 1
        assert llm_limiter.waiting("prov_b", base_url="http://127.0.0.1:8080/v1") == 1

        # Remote providers with the same URL stay isolated by provider_id.
        async with slot("rem_1", 1, base_url="https://api.example.com/v1"):
            async with slot("rem_2", 1, base_url="https://api.example.com/v1"):
                assert llm_limiter.in_use("rem_1", base_url="https://api.example.com/v1") == 1
                assert llm_limiter.in_use("rem_2", base_url="https://api.example.com/v1") == 1

        # Raising prov_b's concurrency to 2 wakes tb immediately (min(3, 2) == 2).
        llm_limiter.sync_provider("prov_b", "http://127.0.0.1:8080/v1", 2)
        assert await asyncio.wait_for(tb, timeout=1.0) == "ran_b"
        gate.set()
        await ta

    _run(scenario())


def test_interactive_turn_grace_protects_kv_cache_between_tool_rounds():
    async def scenario():
        order: list[str] = []
        round1_done = asyncio.Event()
        bg_started = asyncio.Event()

        async def chat_two_rounds():
            async with llm_limiter.interactive_turn("kv", "http://127.0.0.1:8080/v1", size=1, grace_s=0.15):
                async with slot("kv", 1, base_url="http://127.0.0.1:8080/v1", priority=llm_limiter.INTERACTIVE):
                    order.append("chat_r1")
                    round1_done.set()
                    await asyncio.sleep(0.02)
                # Simulate 40 ms local tool execution (< grace_s=150 ms).
                await asyncio.sleep(0.04)
                async with slot("kv", 1, base_url="http://127.0.0.1:8080/v1", priority=llm_limiter.INTERACTIVE):
                    order.append("chat_r2")

        async def bg_job():
            await round1_done.wait()
            bg_started.set()
            async with slot("kv", 1, base_url="http://127.0.0.1:8080/v1", priority=llm_limiter.BACKGROUND):
                order.append("bg")

        t_chat = asyncio.create_task(chat_two_rounds())
        t_bg = asyncio.create_task(bg_job())
        await asyncio.gather(t_chat, t_bg)
        # Background waited through the short tool gap and woke immediately when turn exited.
        assert order == ["chat_r1", "chat_r2", "bg"]

    _run(scenario())


def test_interactive_turn_grace_expires_on_slow_tool_and_cleans_up_on_cancel():
    async def scenario():
        bg_ran = asyncio.Event()

        async def slow_tool_turn():
            async with llm_limiter.interactive_turn("kv2", size=1, grace_s=0.05):
                async with slot("kv2", 1, priority=llm_limiter.INTERACTIVE):
                    pass
                # Slow tool takes longer than grace_s -> background must wake once grace expires.
                await asyncio.wait_for(bg_ran.wait(), timeout=1.0)

        async def bg_job():
            await asyncio.sleep(0.01)
            async with slot("kv2", 1, priority=llm_limiter.BACKGROUND):
                bg_ran.set()

        await asyncio.gather(slow_tool_turn(), bg_job())
        assert bg_ran.is_set()

        # Cancelled turn releases grace immediately so background doesn't stall.
        bg2_ran = asyncio.Event()

        async def cancelled_turn():
            async with llm_limiter.interactive_turn("kv3", size=1, grace_s=5.0):
                async with slot("kv3", 1, priority=llm_limiter.INTERACTIVE):
                    pass
                await asyncio.sleep(10.0)

        t = asyncio.create_task(cancelled_turn())
        await asyncio.sleep(0.01)
        t_bg = asyncio.create_task(_acquire_and_set("kv3", bg2_ran))
        await asyncio.sleep(0.01)
        assert not bg2_ran.is_set()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.wait_for(bg2_ran.wait(), timeout=0.5)
        await t_bg

    async def _acquire_and_set(key: str, ev: asyncio.Event):
        async with slot(key, 1, priority=llm_limiter.BACKGROUND):
            ev.set()

    _run(scenario())


def test_on_wait_fires_only_when_queued_past_threshold():
    async def scenario():
        fired: list[str] = []
        gate = asyncio.Event()

        # Immediate acquire: never fires.
        async with slot("w", 1, on_wait=lambda: fired.append("immediate"), wait_notify_s=0.01):
            pass
        assert fired == []

        # Queued past threshold: fires once.
        async def holder():
            async with slot("w", 1):
                await gate.wait()

        h = asyncio.create_task(holder())
        await asyncio.sleep(0)

        async def queued():
            async with slot("w", 1, on_wait=lambda: fired.append("queued"), wait_notify_s=0.02):
                pass

        q = asyncio.create_task(queued())
        await asyncio.sleep(0.06)
        assert fired == ["queued"]
        gate.set()
        await asyncio.gather(h, q)

    _run(scenario())


def test_prompt_generator_rewrite_session_honors_limiter_and_stop():
    from types import SimpleNamespace
    from backend.ml.prompt_generator import RewriteSession

    class _FakeClient:
        def __init__(self):
            self.calls = 0
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            self.calls += 1
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content='{"prompts": ["a sunlit forest"]}'),
                    finish_reason="stop",
                )]
            )

    async def scenario():
        client = _FakeClient()
        gate = asyncio.Event()

        async def hold():
            async with slot("pg_prov", 1, base_url="http://127.0.0.1:9999/v1"):
                await gate.wait()

        h = asyncio.create_task(hold())
        await asyncio.sleep(0.01)

        # Stopped while waiting -> SlotSkipped, zero requests sent.
        sess_stop = RewriteSession(
            base_url="http://127.0.0.1:9999/v1", api_key="", model_name="m", client=client,
            provider_id="pg_prov", max_concurrent=1, stop=lambda: True,
        )
        with pytest.raises(SlotSkipped):
            await sess_stop.rewrite(["template"], [])
        assert client.calls == 0

        # Normal call waits behind holder, then succeeds once slot frees.
        sess = RewriteSession(
            base_url="http://127.0.0.1:9999/v1", api_key="", model_name="m", client=client,
            provider_id="pg_prov", max_concurrent=1,
        )
        t = asyncio.create_task(sess.rewrite(["template"], []))
        await asyncio.sleep(0.02)
        assert client.calls == 0
        gate.set()
        out = await t
        await h
        assert out == ["a sunlit forest"]
        assert client.calls == 1

    _run(scenario())


def test_localhost_and_127_0_0_1_share_the_same_local_limiter_key():
    assert llm_limiter.limit_key("p1", "http://localhost:8080/v1") == llm_limiter.limit_key(
        "p2", "http://127.0.0.1:8080/v1/"
    )
    assert llm_limiter.limit_key("p1", "http://[::1]:8080/v1") == llm_limiter.limit_key(
        "p2", "http://127.0.0.1:8080/v1"
    )


def test_interactive_turn_does_not_block_remote_or_extra_slots_and_handles_overlap():
    async def scenario():
        # 1. Remote provider: interactive_turn is a no-op (never holds back background).
        bg_remote_ran = asyncio.Event()
        async with llm_limiter.interactive_turn("rem", "https://api.example.com/v1", size=1, grace_s=5.0):
            async with slot("rem", 1, base_url="https://api.example.com/v1", priority=llm_limiter.INTERACTIVE):
                pass
            async with slot("rem", 1, base_url="https://api.example.com/v1", priority=llm_limiter.BACKGROUND):
                bg_remote_ran.set()
        assert bg_remote_ran.is_set()

        # 2. Multi-slot local server (size=3): grace reserves only 1 slot, leaving 2 slots for background.
        bg_multi_ran = asyncio.Event()
        async with llm_limiter.interactive_turn("multi", "http://127.0.0.1:8081/v1", size=3, grace_s=5.0):
            async with slot("multi", 3, base_url="http://127.0.0.1:8081/v1", priority=llm_limiter.INTERACTIVE):
                pass
            async with slot("multi", 3, base_url="http://127.0.0.1:8081/v1", priority=llm_limiter.BACKGROUND):
                bg_multi_ran.set()
        assert bg_multi_ran.is_set()

        # 3. Overlapping turns: Turn A's exit cancels Turn A's grace even while Turn B stays active.
        bg_overlap_ran = asyncio.Event()
        turn_b_entered = asyncio.Event()
        turn_a_done = asyncio.Event()

        async def turn_b():
            async with llm_limiter.interactive_turn("ov", "http://127.0.0.1:8082/v1", size=1, grace_s=0.05):
                turn_b_entered.set()
                await turn_a_done.wait()
                await asyncio.wait_for(bg_overlap_ran.wait(), timeout=0.5)

        async def turn_a():
            await turn_b_entered.wait()
            async with llm_limiter.interactive_turn("ov", "http://127.0.0.1:8082/v1", size=1, grace_s=5.0):
                async with slot("ov", 1, base_url="http://127.0.0.1:8082/v1", priority=llm_limiter.INTERACTIVE):
                    pass
            # Turn A exited -> its 5 s grace timer must be cancelled immediately!
            turn_a_done.set()

        async def bg_waiter():
            await turn_a_done.wait()
            async with slot("ov", 1, base_url="http://127.0.0.1:8082/v1", priority=llm_limiter.BACKGROUND):
                bg_overlap_ran.set()

        await asyncio.gather(turn_b(), turn_a(), bg_waiter())
        assert bg_overlap_ran.is_set()

    _run(scenario())


def test_drain_waits_for_in_flight_slot_and_holds_new_waiters_until_exit():
    async def scenario():
        events: list[str] = []
        holder_entered = asyncio.Event()
        release_holder = asyncio.Event()
        drain_entered = asyncio.Event()
        release_drain = asyncio.Event()

        async def holder():
            async with slot("lms1", 1, base_url="http://localhost:1234/v1", priority=llm_limiter.INTERACTIVE):
                events.append("holder_start")
                holder_entered.set()
                await release_holder.wait()
                events.append("holder_end")

        async def drainer():
            await holder_entered.wait()
            # Different hostname spelling (127.0.0.1 vs localhost) shares the same local root.
            async with llm_limiter.drain("http://127.0.0.1:1234/v1", timeout_s=2.0) as drained:
                assert drained is True
                events.append("drain_ready")
                drain_entered.set()
                await release_drain.wait()
                events.append("drain_exit")

        async def queued_interactive():
            await holder_entered.wait()
            await asyncio.sleep(0.01)
            async with slot("lms2", 1, base_url="http://127.0.0.1:1234/v1", priority=llm_limiter.INTERACTIVE):
                events.append("queued_interactive")

        async def queued_bg():
            await holder_entered.wait()
            await asyncio.sleep(0.01)
            async with slot("lms1", 1, base_url="http://localhost:1234/v1", priority=llm_limiter.BACKGROUND):
                events.append("queued_bg")

        t_h = asyncio.create_task(holder())
        t_d = asyncio.create_task(drainer())
        await asyncio.sleep(0.01)
        t_qi = asyncio.create_task(queued_interactive())
        t_qb = asyncio.create_task(queued_bg())
        await asyncio.sleep(0.02)
        assert not drain_entered.is_set()

        release_holder.set()
        await asyncio.wait_for(drain_entered.wait(), timeout=1.0)
        # Neither queued waiter may sneak in while drain() holds the gate.
        await asyncio.sleep(0.02)
        assert events == ["holder_start", "holder_end", "drain_ready"]

        release_drain.set()
        await asyncio.gather(t_h, t_d, t_qi, t_qb)
        assert events == [
            "holder_start", "holder_end", "drain_ready", "drain_exit",
            "queued_interactive", "queued_bg",
        ]

    _run(scenario())


def test_drain_timeout_and_cancel_release_gate_cleanly():
    async def scenario():
        holder_entered = asyncio.Event()
        release_holder = asyncio.Event()

        async def holder():
            async with slot("lms_to", 1, base_url="http://127.0.0.1:1235/v1"):
                holder_entered.set()
                await release_holder.wait()

        h = asyncio.create_task(holder())
        await holder_entered.wait()

        # 1. Timeout yields False and clears _draining on exit.
        async with llm_limiter.drain("http://127.0.0.1:1235/v1", timeout_s=0.03) as drained:
            assert drained is False

        # 2. Cancelling a waiting drainer releases _draining so queued waiters proceed.
        async def cancelled_drainer():
            async with llm_limiter.drain("http://127.0.0.1:1235/v1", timeout_s=5.0):
                pass

        d = asyncio.create_task(cancelled_drainer())
        await asyncio.sleep(0.01)
        d.cancel()
        with pytest.raises(asyncio.CancelledError):
            await d

        waiter_ran = asyncio.Event()

        async def waiter():
            async with slot("lms_to", 1, base_url="http://127.0.0.1:1235/v1"):
                waiter_ran.set()

        w = asyncio.create_task(waiter())
        release_holder.set()
        await asyncio.wait_for(w, timeout=1.0)
        await h
        assert waiter_ran.is_set()

    _run(scenario())


def test_drain_before_provider_never_clamps_higher_max_concurrent():
    async def scenario():
        # Drain an untouched local root first, then run a provider with max_concurrent=4.
        async with llm_limiter.drain("http://127.0.0.1:1236/v1", timeout_s=1.0) as drained:
            assert drained is True

        gate = asyncio.Event()
        peak = 0
        running = 0

        async def worker():
            nonlocal peak, running
            async with slot("lms4", 4, base_url="http://127.0.0.1:1236/v1"):
                running += 1
                peak = max(peak, running)
                await gate.wait()
                running -= 1

        tasks = [asyncio.create_task(worker()) for _ in range(4)]
        await asyncio.sleep(0.02)
        assert peak == 4
        gate.set()
        await asyncio.gather(*tasks)

        # Remote URLs are a no-op.
        async with llm_limiter.drain("https://api.example.com/v1", timeout_s=0.01) as drained:
            assert drained is True

    _run(scenario())
