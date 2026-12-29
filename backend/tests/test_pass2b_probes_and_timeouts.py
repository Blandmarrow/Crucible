"""Pass 2B Slice B regression tests:
- 1.2: `logprobs_probe` honors `cfg.max_tokens` as a hard ceiling in calls, budget estimate,
  and cut-off error copy.
- N13: Probe total timeout (`PROBE_TOTAL_S`) scales with `cfg.timeout_s` while honoring
  monkeypatched test values; `vision_probe` secondary 512 px timeout scales with `total_s / 2`
  clamped by remaining deadline; `chat_runner.first_token_limit` and `idle_limit` scale
  with `cfg.timeout_s` and are wired into interactive sends, plan wakeups, and `probe_round`.
- N14: `vision_probe` 256 px fallback persists `probe_px`, `capped_by_probe`, and `failed_px`
  without polluting `image_tokens` or `max_image_px`, and `VisionProbeEntry` validates
  malformed stored values resiliently.
"""
import asyncio
import math
from types import SimpleNamespace as NS

import pytest

from backend.ml import openai_compat_captioner, yes_no_logprobs as yn
from backend.ml.chat_stream import StreamResult
from backend.models import OpenAIProvider
from backend.schemas.openai_provider import VisionProbeEntry
from backend.services import (
    analyst_images,
    chat_runner,
    logprobs_probe,
    probe_round,
    tool_probe,
    vision_probe,
)
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import Reply


def _lp(token: str, p_yes: float):
    return [{
        "token": token,
        "logprob": math.log(p_yes if token == "yes" else 1 - p_yes),
        "top_logprobs": [
            {"token": "yes", "logprob": math.log(p_yes)},
            {"token": "no", "logprob": math.log(1 - p_yes)},
        ],
    }]


async def _create_provider(env, **overrides) -> dict:
    body = {
        "name": "p2b",
        "base_url": "http://localhost:9/v1",
        "api_key": "sk-test",
        "default_model": "fake-chat",
        **overrides,
    }
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _chat_reqs(fake) -> list[dict]:
    return [q["json"] for q in fake.requests if q["path"].endswith("/chat/completions")]


# --- 1.2: logprobs_probe max_tokens ceiling -------------------------------------------


def test_logprobs_probe_clamps_both_caps_to_max_tokens_and_updates_cutoff_copy(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # 1. max_tokens=4 (below CAP_OFF=8): both off_cap and think_cap clamp to 4.
            p_tiny = await _create_provider(env, name="tiny", max_tokens=4)
            fake_llm.replies.extend([
                Reply(text="let", finish_reason="length"),
                Reply(text="yes", logprobs=_lp("yes", 0.92)),
            ])
            r = await env.client.post(f"{API}/providers/{p_tiny['id']}/probe-logprobs", json={})
            assert r.status_code == 200, r.text
            reqs = _chat_reqs(fake_llm)[-2:]
            assert [req["max_tokens"] for req in reqs] == [4, 4]

            # 2. max_tokens=512 (between CAP_OFF=8 and CAP_THINKING=4096):
            #    retry uses 512, and if still cut off reports 512 + Max tokens advice.
            p_mid = await _create_provider(env, name="mid", max_tokens=512)
            fake_llm.replies.extend([
                Reply(text="a", finish_reason="length"),
                Reply(text="b", finish_reason="length"),
            ])
            r_mid = await env.client.post(f"{API}/providers/{p_mid['id']}/probe-logprobs", json={})
            assert r_mid.status_code == 502, r_mid.text
            reqs_mid = _chat_reqs(fake_llm)[-2:]
            assert [req["max_tokens"] for req in reqs_mid] == [yn.CAP_OFF, 512]
            detail_mid = r_mid.json()["detail"]
            assert "512" in detail_mid and "Max tokens" in detail_mid

            # 3. max_tokens=8192 (above CAP_THINKING=4096): retry stays at CAP_THINKING (4096).
            p_big = await _create_provider(env, name="big", max_tokens=8192)
            fake_llm.replies.extend([
                Reply(text="a", finish_reason="length"),
                Reply(text="b", finish_reason="length"),
            ])
            r_big = await env.client.post(f"{API}/providers/{p_big['id']}/probe-logprobs", json={})
            assert r_big.status_code == 502, r_big.text
            reqs_big = _chat_reqs(fake_llm)[-2:]
            assert [req["max_tokens"] for req in reqs_big] == [yn.CAP_OFF, yn.CAP_THINKING]
            detail_big = r_big.json()["detail"]
            assert str(yn.CAP_THINKING) in detail_big and "Max tokens" not in detail_big

    run(scenario())


def test_logprobs_probe_billed_budget_estimate_uses_clamped_caps(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # With max_tokens=100: estimate = 3*1000 + 2*8 + 100 = 3,116 tokens.
            # Unclamped would have been 3*1000 + 2*8 + 4096 = 7,112 tokens and failed a 3,500 budget.
            p = await _create_provider(env, name="billed-low", billed=True, send_images=True, max_tokens=100)
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 3500})
            r = await env.client.post(f"{API}/providers/{p['id']}/probe-logprobs", json={})
            assert r.status_code == 200, r.text
            assert r.json()["ok"] is True

            # Raise max_tokens to 8192 -> estimate becomes 7,112 -> refused under 5,000 budget.
            await env.client.patch(f"{API}/providers/{p['id']}", json={"max_tokens": 8192})
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 5000})
            r_over = await env.client.post(f"{API}/providers/{p['id']}/probe-logprobs", json={})
            assert r_over.status_code == 409 and "daily budget" in r_over.json()["detail"]

    run(scenario())


# --- N13: Probe total timeout scaling & monkeypatch compatibility ---------------------


@pytest.mark.parametrize("mod", [vision_probe, logprobs_probe, tool_probe])
def test_probe_total_s_scales_with_timeout_and_honors_monkeypatch(mod, monkeypatch):
    # Default PROBE_TOTAL_S = 300.0 -> floor at 300.0, scales up with cfg.timeout_s.
    assert mod._probe_total_s(NS(timeout_s=60)) == 300.0
    assert mod._probe_total_s(NS(timeout_s=300)) == 300.0
    assert mod._probe_total_s(NS(timeout_s=1200)) == 1200.0
    assert mod._probe_total_s(NS(timeout_s=3600)) == 3600.0

    # Shortened monkeypatch (< 300.0) in tests is preserved even when cfg.timeout_s is high.
    monkeypatch.setattr(mod, "PROBE_TOTAL_S", 0.25)
    assert mod._probe_total_s(NS(timeout_s=1200)) == 0.25
    assert mod._probe_total_s(NS(timeout_s=60)) == 0.25


def test_probes_pass_scaled_total_timeout_to_wait_for(fake_llm, tmp_path, monkeypatch):
    """End-to-end verification that vision, logprobs, and tool probes pass the scaled
    `timeout_s` (e.g. 1200 s) to `asyncio.wait_for`."""
    seen_timeouts: list[float] = []
    real_wait_for = asyncio.wait_for

    async def spy_wait_for(coro, timeout):
        seen_timeouts.append(timeout)
        return await real_wait_for(coro, timeout)

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _create_provider(env, name="slow-reasoning", timeout_s=1200, max_image_px=512)
            for mod, path in (
                (vision_probe, "probe-vision"),
                (logprobs_probe, "probe-logprobs"),
                (tool_probe, "probe-tools"),
            ):
                seen_timeouts.clear()
                monkeypatch.setattr(mod.asyncio, "wait_for", spy_wait_for)
                r = await env.client.post(f"{API}/providers/{p['id']}/{path}", json={})
                assert r.status_code == 200, (path, r.text)
                assert 1200.0 in seen_timeouts, (path, seen_timeouts)

    run(scenario())


def test_vision_probe_512px_secondary_cap_scales_with_total_s_and_clamps_to_deadline(monkeypatch):
    """Secondary 512 px call uses `min(total_s / 2.0, avail)` instead of hardcoded 60.0."""
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("red", "square"))
    captured_timeouts: list[float] = []

    async def fake_probe_512(_cfg, _model, *, timeout_s=None):
        captured_timeouts.append(timeout_s)
        return 300

    monkeypatch.setattr(vision_probe, "_probe_512_tokens", fake_probe_512)

    async def scenario():
        # Case 1: timeout_s=1200 -> total_s=1200, primary takes 10s -> avail=1185 -> cap=600.0 (not 60.0).
        clock = [1000.0]

        async def fast_primary(_cfg, _model, _msgs, label=""):
            clock[0] += 10.0
            return "red square", NS(tokens_in=1100, tokens_out=2, finish_reason="stop")

        monkeypatch.setattr(vision_probe, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(vision_probe, "round_trip", fast_primary)
        cfg = NS(id="p1", api_key="", max_image_px=1024, timeout_s=1200)
        ok, _detail, extra = await vision_probe._verdict(cfg, "m", deadline=clock[0] + 1200.0)
        assert ok is True and extra["image_tokens_512"] == 300
        assert captured_timeouts[-1] == pytest.approx(600.0)

        # Case 2: timeout_s=1200, primary takes 1050s -> avail = 1200 - 1050 - 5 = 145.0 -> clamped to 145.0.
        clock[0] = 2000.0

        async def slow_primary(_cfg, _model, _msgs, label=""):
            clock[0] += 1050.0
            return "red square", NS(tokens_in=1100, tokens_out=2, finish_reason="stop")

        monkeypatch.setattr(vision_probe, "round_trip", slow_primary)
        ok2, _detail2, extra2 = await vision_probe._verdict(cfg, "m", deadline=clock[0] + 1200.0)
        assert ok2 is True and extra2["image_tokens_512"] == 300
        assert captured_timeouts[-1] == pytest.approx(145.0)

    run(scenario())


# --- N13: first_token_limit & idle_limit scaling --------------------------------------


@pytest.mark.parametrize("timeout_s,want_first,want_idle", [
    (0, 180.0, 60.0),
    (-10, 180.0, 60.0),
    (30, 30.0, 30.0),
    (60, 60.0, 60.0),
    (120, 120.0, 60.0),
    (300, 300.0, 150.0),
    (1200, 1200.0, 600.0),
    (3600, 3600.0, 1800.0),
])
def test_first_token_limit_and_idle_limit_scaling(timeout_s, want_first, want_idle):
    cfg = NS(timeout_s=timeout_s)
    assert chat_runner.first_token_limit(cfg) == want_first
    assert chat_runner.idle_limit(cfg) == want_idle


def test_idle_limit_honors_monkeypatched_idle_s(monkeypatch):
    for patched in (0.3, 10.0):
        monkeypatch.setattr(chat_runner, "IDLE_S", patched)
        assert chat_runner.idle_limit(NS(timeout_s=30)) == patched
        assert chat_runner.idle_limit(NS(timeout_s=1200)) == patched


def test_probe_round_passes_scaled_first_token_and_idle_limits(monkeypatch):
    seen: list[tuple[float, float, float]] = []

    class _FakeClient:
        def __init__(self, timeout_s):
            self.timeout_s = timeout_s

        async def close(self):
            pass

    def fake_make_client(_url, _key, timeout_s):
        return _FakeClient(timeout_s)

    async def fake_stream_chat(client, **kwargs):
        seen.append((client.timeout_s, kwargs["first_token_s"], kwargs["idle_s"]))
        return StreamResult(finish_reason="stop", tokens_in=1, tokens_out=1)

    async def noop_record(*_args, **_kwargs):
        pass

    monkeypatch.setattr(openai_compat_captioner, "make_client", fake_make_client)
    monkeypatch.setattr(probe_round, "stream_chat", fake_stream_chat)
    monkeypatch.setattr(probe_round, "_record_usage", noop_record)

    for timeout_s, want_first, want_idle in ((30, 30.0, 30.0), (1200, 1200.0, 600.0)):
        seen.clear()
        cfg = NS(id="p1", base_url="http://localhost:9/v1", api_key="k",
                 max_tokens=64, max_concurrent=1, timeout_s=timeout_s, billed=False)
        run(probe_round.round_trip(cfg, "m", [{"role": "user", "content": "hi"}]))
        assert seen == [(want_first, want_first, want_idle)]


def test_chat_send_passes_scaled_idle_limit_to_stream_chat(fake_llm, tmp_path, monkeypatch):
    seen: list[tuple[float, float]] = []
    orig_stream = chat_runner.stream_chat

    async def spy_stream(client, *args, **kwargs):
        seen.append((kwargs["first_token_s"], kwargs["idle_s"]))
        return await orig_stream(client, *args, **kwargs)

    monkeypatch.setattr(chat_runner, "stream_chat", spy_stream)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("timeouts")
            prov = await _create_provider(env, name="chat-t", timeout_s=30)
            chat = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()

            async with env.client.stream(
                "POST", f"{API}/chats/{chat['id']}/messages", json={"content": "Hi"},
            ) as resp:
                assert resp.status_code == 200
                async for _ in resp.aiter_lines():
                    pass
            assert seen[-1] == (30.0, 30.0)

            await env.client.patch(f"{API}/providers/{prov['id']}", json={"timeout_s": 1200})
            async with env.client.stream(
                "POST", f"{API}/chats/{chat['id']}/messages", json={"content": "Again"},
            ) as resp:
                assert resp.status_code == 200
                async for _ in resp.aiter_lines():
                    pass
            assert seen[-1] == (1200.0, 600.0)

    run(scenario())


# --- N14: vision_probe 256 px fallback metadata & schema resilience -------------------


def test_vision_probe_256px_fallback_persists_metadata_without_polluting_measurements(
    fake_llm, tmp_path, monkeypatch,
):
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("blue", "triangle"))

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _create_provider(env, name="fallback-v", max_image_px=1024)
            fake_llm.replies.append(Reply(status=400, error={"error": {
                "message": "request exceeds maximum context length",
                "type": "invalid_request_error",
                "param": None,
                "code": None,
            }}))
            r = await env.client.post(f"{API}/providers/{p['id']}/probe-vision", json={})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["ok"] is True
            assert out["probe_px"] == 256
            assert out["capped_by_probe"] is True
            assert out["failed_px"] == 1024
            assert out["image_tokens"] is None
            assert out["max_image_px"] is None

            # Persisted in DB and exposed via GET /providers/
            listed = (await env.client.get(f"{API}/providers/")).json()[0]["vision_probe"]["fake-chat"]
            assert listed["ok"] is True
            assert listed["probe_px"] == 256
            assert listed["capped_by_probe"] is True
            assert listed["failed_px"] == 1024
            assert listed["image_tokens"] is None
            assert listed["max_image_px"] is None

            # `image_tokens_for` falls back to its default estimate (not polluted by 256 px).
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
            assert analyst_images.image_tokens_for(row, "fake-chat") == analyst_images.IMAGE_TOKENS

            # Subsequent clean pass at 1024 px clears capped_by_probe/probe_px/failed_px.
            fake_llm.image_tokens = 320
            r_clean = await env.client.post(f"{API}/providers/{p['id']}/probe-vision", json={})
            assert r_clean.status_code == 200, r_clean.text
            clean = r_clean.json()
            assert clean["ok"] is True
            assert clean["capped_by_probe"] is False
            assert clean["probe_px"] is None
            assert clean["failed_px"] is None
            assert clean["image_tokens"] == 320
            assert clean["max_image_px"] == 1024

    run(scenario())


def test_vision_probe_entry_coerces_malformed_n14_fields():
    entry = VisionProbeEntry.model_validate({
        "ok": True,
        "checked_at": "2026-12-29T00:00:00+00:00",
        "detail": "Passed",
        "probe_px": True,
        "failed_px": "1024",
        "capped_by_probe": "yes",
    })
    assert entry.ok is True
    assert entry.probe_px is None
    assert entry.failed_px is None
    assert entry.capped_by_probe is False
