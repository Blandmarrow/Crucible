"""The analyst's vision check (M12 follow-up batch F1): the drawing and its read, the route
end to end against the fake LLM (which answers by looking at the pixels), each way of
failing, a call that reaches no verdict, the send-images switch, the daily budget, the
usage it records, the verdicts cleared when the server changes, and a verdict from the
two-word check before the background was asked read as never checked.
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
from backend.schemas.openai_provider import VISION_CHECK_VERSION, vision_entries, vision_verdict
from backend.services import vision_probe
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import Reply, _vision_answer

SECRET = "sk-test-SECRET-key-1234"
ALL = [(c, s, b) for c in vision_probe.COLOURS for s in vision_probe.SHAPE_WORDS for b in vision_probe.BACKGROUNDS]
V = VISION_CHECK_VERSION


# --- The drawing and the read -----------------------------------------------------------


@pytest.mark.parametrize("colour,shape,background", ALL)
def test_the_fake_sees_what_was_drawn(colour, shape, background):
    """The fake LLM's pixel reader agrees with the drawing for all eighteen, so e2e sees a
    real pass."""
    content = vision_probe.messages(vision_probe.draw_probe_image(colour, shape, background))[0]["content"]
    answer = _vision_answer(content).text
    assert answer.lower() == f"{colour} {shape}, {background}"
    assert vision_probe.read_answer(answer, colour, shape, background)


def test_the_drawing_is_a_small_jpeg():
    url = vision_probe.draw_probe_image("red", "triangle")
    assert url.startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
        assert img.size == (256, 256) and img.format == "JPEG"


@pytest.mark.parametrize("answer,ok", [
    ("Red square white", True),
    ("red square, white.", True),
    ("The shape is a red rectangle on a white background.", True),
    ("On a whitish background, a red square", True),  # any order: the two lists share no word
    ("RED, SQUARE, WHITE", True),
    ("Red square, off-white", True),
    ("Red square, white, with a black border", True),  # a colour on neither list is not counted
    ("Red square", False),                  # no background: the two-word answer no longer passes
    ("Red square, black", False),           # the darkened white: what the background is for
    ("red square on yellow", False),        # the wrong background
    ("red square, white or yellow", False), # two backgrounds
    ("blue square, white", False),          # the wrong colour
    ("red or blue square, white", False),   # two colours: a hedge is not an answer
    ("red circle, white", False),           # the wrong shape
    ("red square or triangle, white", False),
    ("square, white", False),               # no colour
    ("red, white", False),                  # no shape
    ("I cannot see images.", False),
])
def test_read_answer(answer, ok):
    assert vision_probe.read_answer(answer, "red", "square", "white") is ok


def test_a_yellow_background_is_read_as_yellow():
    assert vision_probe.read_answer("Blue circle on yellow", "blue", "circle", "yellow")
    assert vision_probe.read_answer("blue disc, lemon background", "blue", "circle", "yellow")
    assert not vision_probe.read_answer("Blue circle, olive", "blue", "circle", "yellow")  # darkened
    assert not vision_probe.read_answer("Blue circle, white", "blue", "circle", "yellow")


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
    row = NS(vision_probe={"a": {"ok": True, "check": V}, "b": {"ok": False, "check": V}, "c": "junk",
                           "d": {"ok": 1, "check": V},
                           # The two-word check's verdicts: neither a pass nor a fail any more.
                           "old-pass": {"ok": True}, "old-fail": {"ok": False}, "other": {"ok": True, "check": V + 1}})
    assert vision_verdict(row, "a") is True
    assert vision_verdict(row, "b") is False
    for model in ("c", "d", "e", None, "", "old-pass", "old-fail", "other"):
        assert vision_verdict(row, model) is None, model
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
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("green", "triangle", "yellow"))

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="<think>green... a square? no, three sides; white? no</think>"
                                                "Green triangle, yellow"))
            r = await _probe(env, p["id"])
            assert r.json()["ok"] is True
            assert r.json()["detail"] == "Passed: the model named the green triangle on yellow."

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
            assert row.vision_probe["fake-chat"]["check"] == VISION_CHECK_VERSION
            listed = (await env.client.get(f"{API}/providers/")).json()[0]
            assert listed["vision_probe"]["fake-chat"]["ok"] is True
            usage = await _usage(env)
            assert len(usage) == 1 and usage[0].chat_id is None and usage[0].billed is False

    run(scenario())


def test_each_way_of_failing_is_stored(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(vision_probe, "_pick", lambda: ("red", "square", "white"))
    cases = [
        (Reply(text="Blue square, white"), 'answered "Blue square, white" for a red square on white'),
        # A model that sees colours darker: the shape survives, the background does not.
        (Reply(text="Red square, black"), 'answered "Red square, black" for a red square on white'),
        (Reply(text="Red square"), "answered"),  # the two-word answer
        (Reply(text="Red or green square, white"), "answered"),
        (Reply(text="Red triangle, white"), "answered"),
        (Reply(text="I'm sorry, I can't view images. " * 5), "…\" for a red square on white"),
        (Reply(text="   "), "gave no answer for a red square on white"),
        # Thinking written inline is not the answer: two shapes in it do not fail a model
        # whose answer names one, and the answer alone is judged.
        (Reply(text="<think>a red square? or a circle</think>Blue circle, white"), 'answered "Blue circle, white"'),
        (Reply(status=400, error={"error": {"message": f"image input is not supported ({SECRET})",
                                            "type": "invalid_request_error", "param": None, "code": None}}),
         "refused a request with an image"),
    ]

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            for reply, words in cases:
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
    monkeypatch.setattr(vision_probe, "PROBE_TOTAL_S", 0.3)

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="thinking " * 40, chunk_size=4, chunk_delay=0.05))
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
            fake_llm.replies.append(Reply(text="hmm " * 20, chunk_size=2, chunk_delay=0.02))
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
            for junk in ({"fake-chat": {"ok": True, "check": V, "checked_at": "x", "detail": "y"}, "b": "junk",
                          "c": {"ok": 1, "check": V}, "d": {"check": V}},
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


def test_a_verdict_from_the_two_word_check_reads_as_never_checked(fake_llm, tmp_path):
    """A model passed by the check before the background was asked (Gemma 4 12B, which sees
    white as black, was one) is listed as unchecked and its images held back until it is
    checked again; the new check replaces the old entry."""
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                row.vision_probe = {"fake-chat": {"ok": True, "checked_at": "2026-12-12T10:00:00+00:00",
                                                  "detail": "Passed: the model named the red square."}}
                await db.commit()
            assert vision_verdict(await _row(env, p["id"]), "fake-chat") is None
            assert (await env.client.get(f"{API}/providers/")).json()[0]["vision_probe"] == {}
            assert (await _probe(env, p["id"])).json()["ok"] is True
            assert vision_verdict(await _row(env, p["id"]), "fake-chat") is True

    run(scenario())
