"""The analyst's vision check (M12 follow-up batch F1): the drawing and its read, the route
end to end against the fake LLM (which answers by looking at the pixels), each way of
failing, a call that reaches no verdict, the send-images switch, the daily budget, the
usage it records, and the verdicts cleared when the server changes.
"""
import asyncio
import base64
import io
from types import SimpleNamespace as NS

import pytest
from PIL import Image
from sqlalchemy import select

from backend.ml import yes_no_logprobs
from backend.models import LlmUsage, OpenAIProvider
from backend.schemas.openai_provider import vision_entries, vision_verdict
from backend.services import vision_probe
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import Reply, _vision_answer

SECRET = "sk-test-SECRET-key-1234"
ALL = [(c, s) for c in vision_probe.COLOURS for s in vision_probe.SHAPE_WORDS]


# --- The drawing and the read -----------------------------------------------------------


@pytest.mark.parametrize("size", (128, 256, 512, 1024, 2048))
@pytest.mark.parametrize("colour,shape", ALL)
def test_the_fake_sees_what_was_drawn(colour, shape, size):
    """The fake LLM's pixel reader agrees with the drawing for all nine shapes across
    provider resolutions, so e2e and unit tests see a real pass at any `max_image_px`."""
    content = vision_probe.messages(vision_probe.draw_probe_image(colour, shape, size=size))[0]["content"]
    assert _vision_answer(content).text.lower() == f"{colour} {shape}"


def test_the_drawing_is_a_small_jpeg():
    url = vision_probe.draw_probe_image("red", "triangle")
    assert url.startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
        assert img.size == (256, 256) and img.format == "JPEG"
    big = vision_probe.draw_probe_image("blue", "circle", size=1024)
    with Image.open(io.BytesIO(base64.b64decode(big.split(",", 1)[1]))) as img:
        assert img.size == (1024, 1024) and img.format == "JPEG"


@pytest.mark.parametrize("answer,ok", [
    ("Red square", True),
    ("red square.", True),
    ("The shape is a red rectangle.", True),
    ("RED, SQUARE", True),
    ("blue square", False),            # the wrong colour
    ("red or blue square", False),     # two colours: a hedge is not an answer
    ("red circle", False),             # the wrong shape
    ("red square or triangle", False), # two shapes
    ("square", False),                 # no colour
    ("red", False),                    # no shape
    ("I cannot see images.", False),
])
def test_read_answer(answer, ok):
    assert vision_probe.read_answer(answer, "red", "square") is ok


@pytest.mark.parametrize("text,answer", [
    ("Red square", "Red square"),
    ("<think>red... not a square, a circle? no, square</think>Red square", "Red square"),
    ("<think>still going, red or blue", None),
    ("<|channel|>analysis<|message|>red or blue<|end|><|start|>assistant<|channel|>final<|message|>Red square",
     "Red square"),
    ("<|channel|>analysis<|message|>red or blue, circle", None),
])
def test_the_answer_is_read_past_inline_thinking(text, answer):
    assert yes_no_logprobs.answer_after_thinking(text) == answer


def test_vision_verdict_tells_unchecked_from_failed():
    row = NS(vision_probe={"a": {"ok": True}, "b": {"ok": False}, "c": "junk", "d": {"ok": 1}})
    assert vision_verdict(row, "a") is True
    assert vision_verdict(row, "b") is False
    for model in ("c", "d", "e", None, ""):
        assert vision_verdict(row, model) is None
    assert vision_verdict(NS(vision_probe=None), "a") is None
    assert vision_verdict(NS(vision_probe=["not", "a", "dict"]), "a") is None


# --- The route -----------------------------------------------------------------------


async def _provider(env, *, billed=None, send_images=None, default_model="fake-chat", max_tokens=256) -> dict:
    body = {"name": f"p{billed}{send_images}", "base_url": "http://localhost:9/v1", "api_key": SECRET,
            "default_model": default_model, "max_tokens": max_tokens}
    if billed is not None:
        body["billed"] = billed
    if send_images is not None:
        body["send_images"] = send_images
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _probe(env, pid, model=None):
    return await env.client.post(f"{API}/providers/{pid}/probe-vision", json={"model": model} if model else {})


async def _row(env, pid) -> OpenAIProvider:
    async with env.Session() as db:
        return await db.get(OpenAIProvider, pid)


async def _usage(env) -> list[LlmUsage]:
    async with env.Session() as db:
        return list((await db.execute(select(LlmUsage).order_by(LlmUsage.id))).scalars().all())


def test_a_model_that_thinks_inline_before_answering_passes(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("green", "triangle"))

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="<think>green... a square? no, three sides</think>Green triangle"))
            r = await _probe(env, p["id"])
            assert r.json()["ok"] is True and r.json()["detail"] == "Passed: the model named the green triangle."

    run(scenario())


def test_a_model_that_sees_passes(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            r = await _probe(env, p["id"])
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["model"] == "fake-chat" and out["ok"] is True
            assert out["detail"].startswith("Passed: the model named the ")
            # One streamed call: one user turn, the image then the question, no tools.
            req = fake_llm.requests[-1]["json"]
            assert req["stream"] is True and "tools" not in req and "logprobs" not in req
            (msg,) = req["messages"]
            assert msg["role"] == "user"
            assert msg["content"][0]["type"] == "image_url"
            assert msg["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            assert msg["content"][1] == {"type": "text", "text": vision_probe.PROBE_PROMPT}
            row = await _row(env, p["id"])
            assert vision_verdict(row, "fake-chat") is True and vision_verdict(row, "other") is None
            listed = (await env.client.get(f"{API}/providers/")).json()[0]
            assert listed["vision_probe"]["fake-chat"]["ok"] is True
            usage = await _usage(env)
            assert len(usage) == 1 and usage[0].chat_id is None and usage[0].billed is False

    run(scenario())


def test_each_way_of_failing_is_stored(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("red", "square"))
    cases = [
        (Reply(text="Blue square"), 'answered "Blue square" for a red square'),
        (Reply(text="Red or green square"), "answered"),
        (Reply(text="Red triangle"), "answered"),
        (Reply(text="I'm sorry, I can't view images. " * 5), "…\" for a red square"),
        (Reply(text="   "), "gave no answer for a red square"),
        # Thinking written inline is not the answer: two shapes in it do not fail a model
        # whose answer names one, and the answer alone is judged.
        (Reply(text="<think>a red square? or a circle</think>Blue circle"), 'answered "Blue circle"'),
        (Reply(status=400, error={"error": {"message": f"image input is not supported ({SECRET})",
                                            "type": "invalid_request_error", "param": None, "code": None}}),
         "refused a request with an image"),
    ]

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            for reply, words in cases:
                fake_llm.replies.append(reply)
                # A 4xx rejection on a >256 px probe triggers one 256 px retry, which a
                # genuinely text-only server rejects too.
                if reply.status == 400:
                    fake_llm.replies.append(reply)
                r = await _probe(env, p["id"])
                assert r.status_code == 200, (words, r.text)
                assert r.json()["ok"] is False and words in r.json()["detail"], (words, r.json())
                assert SECRET not in r.text
                assert vision_verdict(await _row(env, p["id"]), "fake-chat") is False
            # A later pass replaces the failure.
            assert (await _probe(env, p["id"])).json()["ok"] is True
            assert vision_verdict(await _row(env, p["id"]), "fake-chat") is True

    run(scenario())


def test_no_verdict_stores_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            for status in (500, 401):
                fake_llm.replies.append(Reply(status=status, error={"error": {
                    "message": f"fake {status} for {SECRET}", "type": "x", "param": None, "code": None}}))
                r = await _probe(env, p["id"])
                assert r.status_code == 502
                assert SECRET not in r.text and "***" in r.text
            # Cut off at Max tokens before answering: raise Max tokens, not a verdict. So
            # is a reply still thinking inline when Max tokens ran out.
            for text in ("", "<think>red, or is it a circle, or"):
                fake_llm.replies.append(Reply(text=text, finish_reason="length"))
                r = await _probe(env, p["id"])
                assert r.status_code == 502 and "Max tokens" in r.json()["detail"]
            assert (await _row(env, p["id"])).vision_probe is None

    run(scenario())


def test_the_whole_check_has_a_deadline(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(vision_probe, "PROBE_TOTAL_S", 0.1)

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="thinking " * 40, chunk_size=4, chunk_delay=0.02))
            r = await _probe(env, p["id"])
            assert r.status_code == 502 and "longer than" in r.json()["detail"]
            assert (await _row(env, p["id"])).vision_probe is None
            for _ in range(50):  # the usage write is shielded and may finish just after
                if await _usage(env):
                    break
                await asyncio.sleep(0.02)
            assert len(await _usage(env)) == 1

    run(scenario())


def test_send_images_off_is_refused_before_any_call(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env, send_images=False)
            sent = len(fake_llm.requests)
            r = await _probe(env, p["id"])
            assert r.status_code == 409 and "Send images" in r.json()["detail"]
            assert len(fake_llm.requests) == sent

    run(scenario())


def test_a_double_click_runs_one_check(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env, billed=True, send_images=True)
            fake_llm.replies.append(Reply(text="hmm " * 8, chunk_size=2, chunk_delay=0.005))
            a, b = await asyncio.gather(_probe(env, p["id"]), _probe(env, p["id"]))
            assert sorted([a.status_code, b.status_code]) == [200, 409]
            assert len([q for q in fake_llm.requests if q["path"].endswith("/chat/completions")]) == 1
            assert not vision_probe._probing

    run(scenario())


def test_billed_check_meets_the_daily_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # The image's 1,000 tokens and a 1,024-token reply cannot fit a 1,500-token day.
            p = await _provider(env, billed=True, send_images=True, max_tokens=1024)
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 1500})
            sent = len(fake_llm.requests)
            r = await _probe(env, p["id"])
            assert r.status_code == 409 and "daily budget" in r.json()["detail"]
            assert len(fake_llm.requests) == sent
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 100_000})
            assert (await _probe(env, p["id"])).json()["ok"] is True
            usage = await _usage(env)
            assert len(usage) == 1 and usage[0].billed and usage[0].chat_id is None

    run(scenario())


def test_model_choice_and_refusals(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env, default_model="")
            assert (await _probe(env, p["id"])).status_code == 422
            r = await _probe(env, p["id"], model="other-model")
            assert r.status_code == 200 and r.json()["model"] == "other-model"
            assert fake_llm.requests[-1]["json"]["model"] == "other-model"
            assert (await env.client.post(f"{API}/providers/nope/probe-vision", json={})).status_code == 404

    run(scenario())


def test_verdicts_cleared_when_the_server_changes(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            assert (await _probe(env, p["id"])).json()["ok"] is True
            # A rename or a new default model keeps them.
            r = await env.client.patch(f"{API}/providers/{p['id']}", json={"name": "renamed", "default_model": "x"})
            assert r.json()["vision_probe"]["fake-chat"]["ok"] is True
            # A new address clears them.
            r = await env.client.patch(f"{API}/providers/{p['id']}", json={"base_url": "http://localhost:10/v1"})
            assert r.json()["vision_probe"] == {}
            assert (await _row(env, p["id"])).vision_probe is None
            # So does a change in whether it bills.
            assert (await _probe(env, p["id"], model="fake-chat")).json()["ok"] is True
            r = await env.client.patch(f"{API}/providers/{p['id']}", json={"billed": True, "send_images": True})
            assert r.json()["vision_probe"] == {}

    run(scenario())


def test_malformed_stored_verdicts_are_skipped(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            for junk in ({"fake-chat": {"ok": True, "checked_at": "x", "detail": "y"}, "b": "junk", "c": {"ok": 1}},
                         ["not", "a", "dict"]):
                async with env.Session() as db:
                    row = await db.get(OpenAIProvider, p["id"])
                    row.vision_probe = junk
                    await db.commit()
                r = await env.client.get(f"{API}/providers/")
                assert r.status_code == 200
                assert set(r.json()[0]["vision_probe"]) <= {"fake-chat"}
                assert set(vision_entries(await _row(env, p["id"]))) <= {"fake-chat"}

    run(scenario())


def _sent_image_size(req: dict) -> tuple[int, int]:
    url = req["messages"][0]["content"][0]["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
        return img.size


def test_probe_draws_at_max_image_px_and_measures_tokens(fake_llm, tmp_path, monkeypatch):
    from backend.services import analyst_images

    monkeypatch.setattr(vision_probe, "_pick", lambda: ("red", "square"))

    async def scenario():
        async with api_env(tmp_path) as env:
            # 1. Default 1024 px with server reporting 296 image tokens (primary + 512 px point).
            fake_llm.image_tokens = 296
            p = await _provider(env)
            r = await _probe(env, p["id"])
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["ok"] is True
            assert out["image_tokens"] == 296 and out["max_image_px"] == 1024
            assert out["image_tokens_512"] == 296
            assert out["vision_regime"] == "low_ceiling"
            assert out["recommended_batch_mode"] == "1x1"
            assert "(~296 tokens/image at 1,024 px)." in out["detail"]
            assert _sent_image_size(fake_llm.requests[-2]["json"]) == (1024, 1024)
            assert _sent_image_size(fake_llm.requests[-1]["json"]) == (512, 512)
            row = await _row(env, p["id"])
            assert analyst_images.image_tokens_for(row, "fake-chat") == 296

            # 2. Raising max_image_px keeps the vision pass (`ok=True`), but invalidates the
            #    stored token count until re-checked (falling back to scaled 2,000 at 2048 px).
            patch = await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 2048})
            assert patch.status_code == 200, patch.text
            assert patch.json()["vision_probe"]["fake-chat"]["ok"] is True
            row2 = await _row(env, p["id"])
            assert analyst_images.image_tokens_for(row2, "fake-chat") == 2000

            # Re-probing at 2048 px draws a 2048x2048 shape + 512x512 point and stores the new measurement.
            fake_llm.image_tokens = 2124
            r2 = await _probe(env, p["id"])
            assert r2.status_code == 200, r2.text
            out2 = r2.json()
            assert out2["image_tokens"] == 2124 and out2["max_image_px"] == 2048
            assert out2["image_tokens_512"] == 2124
            assert out2["vision_regime"] == "flat_cost"
            assert out2["recommended_batch_mode"] == "contact_sheet"
            assert "(~2,124 tokens/image at 2,048 px)." in out2["detail"]
            assert _sent_image_size(fake_llm.requests[-2]["json"]) == (2048, 2048)
            assert _sent_image_size(fake_llm.requests[-1]["json"]) == (512, 512)
            assert analyst_images.image_tokens_for(await _row(env, p["id"]), "fake-chat") == 2124

            # 3. Uncapped huge max_image_px is clamped to MAX_PROBE_IMAGE_PX (4096) for both
            #    drawing and `image_tokens_for` lookup so the measurement stays usable.
            assert (await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 99999})).status_code == 200
            r3 = await _probe(env, p["id"])
            assert r3.status_code == 200, r3.text
            assert _sent_image_size(fake_llm.requests[-2]["json"]) == (4096, 4096)
            assert _sent_image_size(fake_llm.requests[-1]["json"]) == (512, 512)
            assert r3.json()["max_image_px"] == 4096
            assert analyst_images.image_tokens_for(await _row(env, p["id"]), "fake-chat") == 2124

            # 4. Out-of-bounds server prompt_tokens (> MAX_MEASURED_IMAGE_TOKENS) is ignored.
            assert (await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 1024})).status_code == 200
            fake_llm.replies.append(Reply(text="Red square", prompt_tokens=100_000))
            r_huge = await _probe(env, p["id"])
            assert r_huge.status_code == 200 and r_huge.json()["ok"] is True
            assert r_huge.json()["image_tokens"] is None and r_huge.json()["max_image_px"] is None

            # 5. Malformed bool/non-int measurement fields in stored JSON coerce to None
            #    instead of becoming `1` or dropping a valid `ok: True` verdict.
            async with env.Session() as db:
                row_bad = await db.get(OpenAIProvider, p["id"])
                row_bad.vision_probe = {
                    "fake-chat": {
                        "ok": True, "checked_at": "x", "detail": "y",
                        "image_tokens": True, "max_image_px": "bad",
                    }
                }
                await db.commit()
            listed_bad = (await env.client.get(f"{API}/providers/")).json()[0]["vision_probe"]["fake-chat"]
            assert listed_bad["ok"] is True
            assert listed_bad["image_tokens"] is None and listed_bad["max_image_px"] is None

            # 6. When usage is omitted, probe_round does not count base64 bytes as prompt tokens
            #    and vision_probe leaves image_tokens as None.
            fake_llm.replies.append(Reply(text="Red square", usage=False))
            r4 = await _probe(env, p["id"])
            assert r4.status_code == 200, r4.text
            assert r4.json()["image_tokens"] is None and r4.json()["max_image_px"] is None
            last_usage = (await _usage(env))[-1]
            assert last_usage.estimated is True
            assert 1000 <= last_usage.tokens_in < 1500

    run(scenario())


def test_probe_with_inflight_max_image_px_change(fake_llm, tmp_path, monkeypatch):
    """If `max_image_px` is edited while Check vision is in flight, the probe still stores
    its pass and the resolution it actually drew, while `image_tokens_for` falls back to
    the provider's newer `max_image_px` until re-checked."""
    from backend.services import analyst_images

    monkeypatch.setattr(vision_probe, "_pick", lambda: ("red", "square"))

    async def scenario():
        async with api_env(tmp_path) as env:
            fake_llm.image_tokens = 310
            p = await _provider(env)
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(Reply(text="Red square", chunk_size=2, on_enter=entered, gate=release))
            # Start probe at 1024 px, then edit max_image_px to 2048 px while it streams.
            probe_task = asyncio.create_task(_probe(env, p["id"]))
            try:
                await asyncio.wait_for(entered.wait(), timeout=5.0)
                patch_r = await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 2048})
                assert patch_r.status_code == 200, patch_r.text
            finally:
                release.set()
            res = await probe_task
            assert res.status_code == 200, res.text
            row = await _row(env, p["id"])
            assert row.max_image_px == 2048
            assert row.vision_probe["fake-chat"]["ok"] is True
            assert row.vision_probe["fake-chat"]["max_image_px"] == 1024
            assert analyst_images.image_tokens_for(row, "fake-chat") == 2000

    run(scenario())


def test_probe_falls_back_to_256px_when_large_image_rejected_or_overflows(fake_llm, tmp_path, monkeypatch):
    """Finding 2: when a high `max_image_px` probe image is rejected (e.g. unrecognized
    overflow wording) or overflows context, Check vision retries once at 256 px and stores
    a pass without a measurement instead of failing a model that sees smaller images fine,
    and never overwrites an earlier pass when the retry is also inconclusive."""
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("green", "square"))

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            # First establish an earlier pass at 1024 px with a measurement.
            fake_llm.image_tokens = 320
            r0 = await _probe(env, p["id"])
            assert r0.status_code == 200 and r0.json()["ok"] is True and r0.json()["image_tokens"] == 320

            # Raise max_image_px to uncapped (draws 4096 px).
            assert (await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 99999})).status_code == 200

            # 1. Server refuses images > 2000 px with an unrecognized 400 (`rejected`), e.g. vLLM wording.
            #    Retry at 256 px succeeds -> stores ok=True with no measurement, never overwrites with False.
            vllm_400 = Reply(status=400, error={"error": {
                "message": "The decoder prompt (length 16421) is longer than the maximum model length of 8192.",
                "type": "BadRequestError", "param": None, "code": None,
            }})
            fake_llm.replies.append(vllm_400)
            r1 = await _probe(env, p["id"])
            assert r1.status_code == 200, r1.text
            out1 = r1.json()
            assert out1["ok"] is True and out1["image_tokens"] is None and out1["max_image_px"] is None
            assert out1["probe_px"] == 256 and out1["capped_by_probe"] is True and out1["failed_px"] == 4096
            assert "at 256 px" in out1["detail"] and "4,096 px" in out1["detail"]
            assert _sent_image_size(fake_llm.requests[-2]["json"]) == (4096, 4096)
            assert _sent_image_size(fake_llm.requests[-1]["json"]) == (256, 256)
            assert vision_verdict(await _row(env, p["id"]), "fake-chat") is True

            # 2. Server refuses 4096 px with llama.cpp context overflow (`context`) on a never-checked model.
            #    Retry at 256 px succeeds -> returns 200 and stores ok=True with no measurement.
            llama_400 = Reply(status=400, error={"error": {
                "message": "request (16421 tokens) exceeds the available context size (8192 tokens)",
                "type": "exceed_context_size_error", "param": None, "code": None,
            }})
            fake_llm.replies.append(llama_400)
            r2 = await _probe(env, p["id"], model="fresh-model")
            assert r2.status_code == 200, r2.text
            out2 = r2.json()
            assert out2["ok"] is True and out2["image_tokens"] is None and out2["max_image_px"] is None
            assert out2["probe_px"] == 256 and out2["capped_by_probe"] is True and out2["failed_px"] == 4096
            assert vision_verdict(await _row(env, p["id"]), "fresh-model") is True

            # 3. When BOTH 4096 px and the 256 px retry overflow (`context`), returns 502 and
            #    leaves the earlier pass untouched.
            fake_llm.replies.extend([llama_400, llama_400])
            r3 = await _probe(env, p["id"])
            assert r3.status_code == 502, r3.text
            assert vision_verdict(await _row(env, p["id"]), "fake-chat") is True

    run(scenario())


def test_billed_probe_budget_accounts_for_256px_fallback(fake_llm, tmp_path):
    """For a billed provider with `max_image_px > 256`, the pre-call daily budget check
    covers both the primary call and a potential 256 px retry; at `<= 256` px it checks one."""
    async def scenario():
        async with api_env(tmp_path) as env:
            # At 1024 px with max_tokens=1024: one call is ~2,049 tokens, two calls ~4,098.
            p = await _provider(env, billed=True, send_images=True, max_tokens=1024)
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 3_000})
            sent = len(fake_llm.requests)
            r = await _probe(env, p["id"])
            assert r.status_code == 409 and "daily budget" in r.json()["detail"]
            assert len(fake_llm.requests) == sent

            # At 256 px, no retry is possible, so a 3,000-token daily budget covers the one call.
            assert (await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 256})).status_code == 200
            r_small = await _probe(env, p["id"])
            assert r_small.status_code == 200 and r_small.json()["ok"] is True

    run(scenario())


def test_two_point_probe_classifies_all_regimes_and_degrades_cleanly(fake_llm, tmp_path, monkeypatch):
    """Two-point probe (`512 px` + `max_image_px`) stores `image_tokens_512`, `vision_regime`,
    and `recommended_batch_mode` for `flat_cost`, `area_scaled`, and `low_ceiling`, degrades
    gracefully if the secondary 512 px call fails, and coerces malformed stored values."""
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("blue", "circle"))

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)

            # 1. Flat-cost encoder (Gemini-like: 1,089 tokens at both 512 and 1024 px).
            fake_llm.image_tokens = lambda w, h: 1089
            r_flat = await _probe(env, p["id"], model="flat-m")
            assert r_flat.status_code == 200, r_flat.text
            out_flat = r_flat.json()
            assert out_flat["image_tokens"] == 1089
            assert out_flat["image_tokens_512"] == 1089
            assert out_flat["vision_regime"] == "flat_cost"
            assert out_flat["recommended_batch_mode"] == "contact_sheet"

            # 2. Area-scaled encoder (Qwen-like: 258 @ 512 px, 1,026 @ 1024 px).
            fake_llm.image_tokens = lambda w, h: 258 if w <= 512 else 1026
            r_area = await _probe(env, p["id"], model="area-m")
            assert r_area.status_code == 200, r_area.text
            out_area = r_area.json()
            assert out_area["image_tokens"] == 1026
            assert out_area["image_tokens_512"] == 258
            assert out_area["vision_regime"] == "area_scaled"
            assert out_area["recommended_batch_mode"] == "multi_part"

            # 3. Low-ceiling encoder (Gemma-like: 123 @ 512 px, 258 @ 1024 px).
            fake_llm.image_tokens = lambda w, h: 123 if w <= 512 else 258
            r_low = await _probe(env, p["id"], model="low-m")
            assert r_low.status_code == 200, r_low.text
            out_low = r_low.json()
            assert out_low["image_tokens"] == 258
            assert out_low["image_tokens_512"] == 123
            assert out_low["vision_regime"] == "low_ceiling"
            assert out_low["recommended_batch_mode"] == "1x1"

            # 4. Secondary 512 px call fails (500): primary pass stays ok=True, degrades to single_point/1x1.
            fake_llm.image_tokens = lambda w, h: 1089
            fake_llm.replies.extend([
                Reply(text="Blue circle", prompt_tokens=1106),
                Reply(status=500, error={"error": {"message": "transient boom"}}),
            ])
            r_deg = await _probe(env, p["id"], model="deg-m")
            assert r_deg.status_code == 200, r_deg.text
            out_deg = r_deg.json()
            assert out_deg["ok"] is True
            assert out_deg["image_tokens"] is not None
            assert out_deg["image_tokens_512"] is None
            assert out_deg["vision_regime"] == "single_point"
            assert out_deg["recommended_batch_mode"] == "1x1"

            # 5. Provider set to max_image_px == 512 runs only one call and stores image_tokens_512.
            assert (await env.client.patch(f"{API}/providers/{p['id']}", json={"max_image_px": 512})).status_code == 200
            before = len(fake_llm.requests)
            fake_llm.image_tokens = lambda w, h: 258
            r_512 = await _probe(env, p["id"], model="m512")
            assert r_512.status_code == 200, r_512.text
            assert len(fake_llm.requests) - before == 1
            assert r_512.json()["image_tokens_512"] == 258
            assert r_512.json()["vision_regime"] == "low_ceiling"
            assert r_512.json()["recommended_batch_mode"] == "1x1"

            # 6. Malformed regime/mode values in stored JSON degrade to None on GET /providers/.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                row.vision_probe = {
                    "bad-m": {
                        "ok": True,
                        "checked_at": "2026-12-27T00:00:00+00:00",
                        "detail": "ok",
                        "image_tokens_512": True,
                        "vision_regime": "bogus_regime",
                        "recommended_batch_mode": "sheet_9x9",
                    }
                }
                await db.commit()
            listed = (await env.client.get(f"{API}/providers/")).json()[0]["vision_probe"]["bad-m"]
            assert listed["ok"] is True
            assert listed["image_tokens_512"] is None
            assert listed["vision_regime"] is None
            assert listed["recommended_batch_mode"] is None

    run(scenario())


def test_slow_second_512px_call_respects_remaining_deadline_and_keeps_pass(fake_llm, tmp_path, monkeypatch):
    """Finding 10: a slow primary pass leaves a bounded time budget (minus margin) for the
    secondary 512 px call so a slow/stalled second call degrades cleanly instead of 502ing."""
    from types import SimpleNamespace

    monkeypatch.setattr(vision_probe, "_pick", lambda: ("red", "circle"))

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)

            # Case 1: primary consumes most of PROBE_TOTAL_S; secondary stalls and hits capped inner timeout.
            clock = [100.0]
            calls: list[str] = []
            stall_gate = asyncio.Event()

            async def _stalling_second(cfg, model, msgs, label=""):
                calls.append(label)
                if len(calls) == 1:
                    clock[0] += 0.35  # 0.15 s left out of 0.5 s -> minus 0.075 s margin = 0.075 s cap
                    return "red circle", SimpleNamespace(tokens_in=1000, tokens_out=2, finish_reason="stop")
                await stall_gate.wait()
                return "red circle", SimpleNamespace(tokens_in=500, tokens_out=2, finish_reason="stop")

            monkeypatch.setattr(vision_probe, "PROBE_TOTAL_S", 0.5)
            monkeypatch.setattr(vision_probe, "_monotonic", lambda: clock[0])
            monkeypatch.setattr(vision_probe, "round_trip", _stalling_second)

            r1 = await _probe(env, p["id"], model="slow-second")
            assert r1.status_code == 200, r1.text
            assert r1.json()["ok"] is True and r1.json()["vision_regime"] == "single_point"
            assert len(calls) == 2

            # Case 2: primary leaves less than margin + min_budget -> secondary skipped outright.
            calls.clear()

            async def _almost_out_of_time(cfg, model, msgs, label=""):
                calls.append(label)
                clock[0] += 0.45  # only 0.05 s left (< 0.075 s margin)
                return "red circle", SimpleNamespace(tokens_in=1000, tokens_out=2, finish_reason="stop")

            monkeypatch.setattr(vision_probe, "round_trip", _almost_out_of_time)
            r2 = await _probe(env, p["id"], model="no-time-left")
            assert r2.status_code == 200, r2.text
            assert r2.json()["ok"] is True and r2.json()["vision_regime"] == "single_point"
            assert len(calls) == 1

    run(scenario())
