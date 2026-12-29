"""The yes/no readout (`ml/yes_no_logprobs.py`) and the logprobs probe route (M12 phase 5b).

`read_yes_no` is tested on its own with look-alike objects; the probe end to end against the
fake LLM: a pass with thinking off, the retry when the server rejects that, a model that
needs room to think, a reply with no logprobs, the send-images switch, and what a change of
address clears.
"""
import math
from types import SimpleNamespace as NS

from sqlalchemy import select

from backend.ml import yes_no_logprobs as yn
from backend.models import LlmUsage, OpenAIProvider
from backend.schemas.openai_provider import logprobs_ok, provider_sends_images
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import Reply


def _tok(token, top, logprob=None):
    return NS(token=token, logprob=logprob if logprob is not None else (top[0][1] if top else 0.0),
              top_logprobs=[NS(token=t, logprob=lp) for t, lp in top])


def _choice(tokens, finish="stop", content="yes", reasoning=None):
    return NS(message=NS(content=content, reasoning_content=reasoning), finish_reason=finish,
              logprobs=NS(content=tokens))


# --- read_yes_no ----------------------------------------------------------------------


def test_the_log_odds_are_positive_for_yes_and_negative_for_no():
    yes = yn.read_yes_no(_choice([_tok("yes", [("yes", math.log(0.9)), ("no", math.log(0.1))])]))
    assert math.isclose(yes.logodds, math.log(9), rel_tol=1e-9)
    no = yn.read_yes_no(_choice([_tok("No", [("No", math.log(0.8)), ("yes", math.log(0.2))])], content="No"))
    assert no.logodds < 0 and math.isclose(no.logodds, -math.log(4), rel_tol=1e-9)
    assert not yn.thinking_seen(yes)


def test_case_and_spaces_are_ignored_and_variants_are_summed():
    tok = _tok(" Yes", [(" Yes", math.log(0.4)), ("yes", math.log(0.3)), ("NO", math.log(0.1)), ("no", math.log(0.1))])
    r = yn.read_yes_no(_choice([tok]))
    assert math.isclose(r.logodds, math.log(0.7) - math.log(0.2), rel_tol=1e-9)


def test_a_side_the_server_did_not_list_is_bounded_by_the_smallest_listed():
    only_yes = yn.read_yes_no(_choice([_tok("yes", [("yes", math.log(0.9)), ("maybe", math.log(0.01))])]))
    assert math.isclose(only_yes.logodds, math.log(0.9) - math.log(0.01), rel_tol=1e-9)
    only_no = yn.read_yes_no(_choice([_tok("no", [("no", math.log(0.9)), ("maybe", math.log(0.01))])], content="no"))
    assert only_no.logodds < 0 and math.isfinite(only_no.logodds)


def test_a_lone_listed_answer_is_no_reading_not_an_even_one():
    """A server that ignores `top_logprobs` and lists only the sampled token gives no
    floor for the other side; bounding it by the listed side itself scored every
    answer exactly 0 (the Opus review of 5b-1)."""
    assert yn.read_yes_no(_choice([_tok("yes", [("yes", -0.01)])])).logodds is None
    assert yn.read_yes_no(_choice([_tok("no", [("no", -0.01)])], content="no")).logodds is None


def test_neither_side_listed_is_no_reading():
    r = yn.read_yes_no(_choice([_tok("yes", [("maybe", -1.0), ("perhaps", -2.0)])]))
    assert r.logodds is None
    assert yn.read_yes_no(_choice([_tok("yes", [])])).logodds is None


def test_a_reply_cut_off_at_the_cap_is_not_an_answer():
    r = yn.read_yes_no(_choice([_tok("yes", [("yes", -0.1), ("no", -2.3)])], finish="length"))
    assert r.logodds is None and r.finish == "length" and yn.thinking_seen(r)


def test_thinking_before_think_close_is_not_the_answer():
    tokens = [
        _tok("no", [("no", -0.1), ("yes", -2.3)]),          # inside the thinking
        _tok("</think>", [("</think>", -0.01)]),
        _tok("yes", [("yes", math.log(0.9)), ("no", math.log(0.1))]),
    ]
    r = yn.read_yes_no(_choice(tokens))
    assert r.thought and yn.thinking_seen(r)
    assert math.isclose(r.logodds, math.log(9), rel_tol=1e-9)


def test_a_reasoning_field_counts_as_thinking():
    r = yn.read_yes_no(_choice([_tok("yes", [("yes", -0.1), ("no", -2.3)])], reasoning="Let me look."))
    assert r.thought and r.logodds is not None


def test_a_reply_without_logprobs_reads_as_none():
    assert yn.read_yes_no(NS(message=NS(content="yes"), finish_reason="stop", logprobs=None)).logodds is None
    assert yn.read_yes_no(_choice([])).logodds is None


_FAVOUR_YES = [("yes", math.log(0.97)), ("no", math.log(0.03))]
_FAVOUR_NO = [("no", math.log(0.97)), ("yes", math.log(0.03))]


def _channel_tokens(open_marker, close_marker):
    """Thinking that restates the question (its " yes" favours yes), then the marker split
    across tokens, then the real answer."""
    return [
        *[_tok(t, [(t, -0.1)]) for t in open_marker],
        _tok("Answer", [("Answer", -0.1)]), _tok(" with", [(" with", -0.1)]),
        _tok(" one", [(" one", -0.1)]), _tok(" word", [(" word", -0.1)]), _tok(",", [(",", -0.1)]),
        _tok(" yes", [(" yes", _FAVOUR_YES[0][1]), (" no", _FAVOUR_YES[1][1])]),
        _tok(" or", [(" or", -0.1)]), _tok(" no", [(" no", -0.1)]), _tok(".", [(".", -0.1)]),
        *[_tok(t, [(t, -0.1)]) for t in close_marker],
        _tok("no", _FAVOUR_NO),
    ]


def test_channel_format_thinking_is_not_the_answer_muse_glimmer():
    # `to=self` is decoration: only `to=user` marks the answer. The `<|message|>` before
    # the marker is what makes it thinking.
    tokens = _channel_tokens(["to", "=self", "<|message|>"], ["to", "=user", "<|message|>"])
    content = 'to=self<|message|>Answer with one word, yes or no.to=user<|message|>no'
    r = yn.read_yes_no(_choice(tokens, content=content))
    assert r.logodds is not None and r.logodds < 0
    assert r.thought and yn.thinking_seen(r) and r.answer == "no"


def test_harmony_final_channel_is_the_answer():
    tokens = _channel_tokens(["<|channel|>", "analysis", "<|message|>"],
                             ["<|end|>", "<|start|>", "assistant", "<|channel|>", "final", "<|message|>"])
    content = ("<|channel|>analysis<|message|>Answer with one word, yes or no."
               "<|end|><|start|>assistant<|channel|>final<|message|>no")
    r = yn.read_yes_no(_choice(tokens, content=content))
    assert r.logodds is not None and r.logodds < 0
    assert r.thought and r.answer == "no"


def test_a_reply_with_no_marker_reads_as_before():
    r = yn.read_yes_no(_choice([_tok("yes", _FAVOUR_YES)], content="yes"))
    assert r.logodds > 0 and not r.thought and r.answer == "yes"


def test_a_marker_after_think_close_wins():
    tokens = [_tok("yes", _FAVOUR_YES), _tok("</think>", [("</think>", -0.01)]),
              _tok("yes", _FAVOUR_YES), _tok("to=user", [("to=user", -0.1)]),
              _tok("<|message|>", [("<|message|>", -0.1)]), _tok("no", _FAVOUR_NO)]
    r = yn.read_yes_no(_choice(tokens, content="</think>yesto=user<|message|>no"))
    assert r.logodds < 0 and r.thought and r.answer == "no"


def test_think_close_after_a_marker_wins_for_the_answer_too():
    # The answer line follows the same cut as the score: the text after `</think>`.
    tokens = [_tok("to=user", [("to=user", -0.1)]), _tok("<|message|>", [("<|message|>", -0.1)]),
              _tok("no", _FAVOUR_NO), _tok("</think>", [("</think>", -0.01)]), _tok("yes", _FAVOUR_YES)]
    r = yn.read_yes_no(_choice(tokens, content="to=user<|message|>no</think>yes"))
    assert r.logodds > 0 and r.thought and r.answer == "yes"


def test_an_answer_only_channel_reply_did_not_think():
    # No earlier channel body: the probe must not take this for thinking, or it retries
    # with the large cap and labels a thinking-off model "thinking on".
    for marker, content in (
        (["to", "=user", "<|message|>"], "to=user<|message|>no"),
        (["<|start|>", "assistant", "<|channel|>", "final", "<|message|>"],
         "<|start|>assistant<|channel|>final<|message|>no"),
    ):
        tokens = [*[_tok(t, [(t, -0.1)]) for t in marker], _tok("no", _FAVOUR_NO)]
        r = yn.read_yes_no(_choice(tokens, content=content))
        assert r.logodds < 0 and not r.thought and not yn.thinking_seen(r) and r.answer == "no"


def test_a_marker_the_tokens_do_not_show_gives_no_reading():
    # The content shows the marker, but the server sent its special token's text empty,
    # so the tokens cannot be cut. Reading them would score the echo's "yes" beside an
    # answer line that says "no"; no reading fails the probe visibly instead.
    tokens = [_tok("to", [("to", -0.1)]), _tok("=self", [("=self", -0.1)]), _tok("", []),
              _tok(" yes", _FAVOUR_YES), _tok("to", [("to", -0.1)]), _tok("=user", [("=user", -0.1)]),
              _tok("", []), _tok("no", _FAVOUR_NO)]
    r = yn.read_yes_no(_choice(tokens, content="to=self<|message|> yesto=user<|message|>no"))
    assert r.logodds is None and r.thought and r.answer == "no"


def test_messages_carry_the_image_and_the_question():
    m = yn.messages("data:image/jpeg;base64,AAA", "a cat")
    assert m[0]["role"] == "system" and m[1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg")
    assert '"a cat"' in m[1]["content"][1]["text"]


# --- The probe ------------------------------------------------------------------------


def _lp(token, p_yes):
    return [{"token": token, "logprob": math.log(p_yes if token == "yes" else 1 - p_yes), "top_logprobs": [
        {"token": "yes", "logprob": math.log(p_yes)}, {"token": "no", "logprob": math.log(1 - p_yes)}]}]


async def _provider(env, *, base_url="http://localhost:9/v1", send_images=None, name="p") -> dict:
    body = {"name": name, "base_url": base_url, "api_key": "sk-test", "default_model": "fake-chat"}
    if send_images is not None:
        body["send_images"] = send_images
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _probe(env, pid, model=None):
    return await env.client.post(f"{API}/providers/{pid}/probe-logprobs", json={"model": model} if model else {})


async def _row(env, pid) -> OpenAIProvider:
    async with env.Session() as db:
        return await db.get(OpenAIProvider, pid)


def _chat(fake):
    return [q["json"] for q in fake.requests if q["path"].endswith("/chat/completions")]


def test_a_pass_with_thinking_off(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            r = await _probe(env, p["id"])
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["ok"] is True and out["thinking"] == "off" and out["model"] == "fake-chat"
            assert out["detail"].startswith("P(yes) 0.97") and "thinking off" in out["detail"]
            (sent,) = _chat(fake_llm)
            assert sent["logprobs"] is True and sent["top_logprobs"] == 20
            assert sent["max_tokens"] == yn.CAP_OFF
            # The server's own temperature applies (the user's ruling of 2026-12-10).
            assert "temperature" not in sent
            for k, v in yn.THINKING_OFF.items():
                assert sent[k] == v
            parts = sent["messages"][1]["content"]
            assert parts[0]["type"] == "image_url" and parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            row = await _row(env, p["id"])
            assert logprobs_ok(row, "fake-chat") and row.logprobs_probe["fake-chat"]["thinking"] == "off"
            listed = (await env.client.get(f"{API}/providers/")).json()[0]
            assert listed["logprobs_probe"]["fake-chat"]["ok"] is True
            async with env.Session() as db:
                usage = list((await db.execute(select(LlmUsage))).scalars().all())
            assert len(usage) == 1 and usage[0].chat_id is None and usage[0].billed is False

    run(scenario())


def test_a_cut_off_reply_is_asked_again_with_room_to_think(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="Let me", finish_reason="length"))
            fake_llm.replies.append(Reply(text="yes", logprobs=_lp("yes", 0.9)))
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is True and r.json()["thinking"] == "on"
            first, second = _chat(fake_llm)
            assert first["max_tokens"] == yn.CAP_OFF and "reasoning_effort" in first
            # Default provider max_tokens is 2048, which caps CAP_THINKING (4096) at 2048.
            assert second["max_tokens"] == min(yn.CAP_THINKING, p["max_tokens"]) and "reasoning_effort" not in second
            assert "chat_template_kwargs" not in second

    run(scenario())


def test_a_channel_format_retry_is_read_past_its_thinking(fake_llm, tmp_path):
    """Cut off at the cap, then the retry's reply echoes the question inside its thinking:
    the verdict must be the answer after the marker (a "no"), not the echo's "yes"."""
    def tok(t, top):
        return {"token": t, "logprob": top[0][1], "top_logprobs": [{"token": a, "logprob": b} for a, b in top]}
    echo = [("yes", math.log(0.97)), ("no", math.log(0.03))]
    answer = [("no", math.log(0.97)), ("yes", math.log(0.03))]
    logprobs = [tok("to=self<|message|>", [("x", -0.1)]), tok(" yes", echo),
                tok("to=user", [("x", -0.1)]), tok("<|message|>", [("x", -0.1)]), tok("no", answer)]

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="to=self<|message|>", finish_reason="length"))
            fake_llm.replies.append(Reply(text="to=self<|message|> yesto=user<|message|>no", logprobs=logprobs))
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is True and r.json()["thinking"] == "on"
            assert r.json()["detail"].startswith("P(yes) 0.03")

    run(scenario())


def test_still_cut_off_with_room_to_think_is_no_verdict(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.extend([Reply(text="a", finish_reason="length"), Reply(text="b", finish_reason="length")])
            r = await _probe(env, p["id"])
            assert r.status_code == 502
            assert (await _row(env, p["id"])).logprobs_probe is None

    run(scenario())


def test_a_reply_without_logprobs_is_a_stored_failure(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(text="yes"))
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is False
            assert "no logprobs" in r.json()["detail"]
            row = await _row(env, p["id"])
            assert row.logprobs_probe["fake-chat"]["ok"] is False and not logprobs_ok(row, "fake-chat")

    run(scenario())


_BAD = {"error": {"message": "unknown field", "type": "invalid_request_error", "param": None, "code": None}}


def test_a_400_on_the_thinking_off_body_is_retried_without_it(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.append(Reply(status=400, error=_BAD))
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is True
            first, second = _chat(fake_llm)
            assert "reasoning_effort" in first and "reasoning_effort" not in second
            assert second["max_tokens"] == yn.CAP_OFF

    run(scenario())


def test_a_refused_call_is_not_charged_to_a_billed_budget(fake_llm, tmp_path):
    """A 4xx is turned away before the server does the work: only the answered call
    counts, as in the tool-call probe (the Opus review of 5b-1)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            r = await env.client.patch(f"{API}/providers/{p['id']}", json={"billed": True})
            assert r.status_code == 200, r.text
            fake_llm.replies.append(Reply(status=400, error=_BAD))
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is True
            async with env.Session() as db:
                rows = (await db.execute(select(LlmUsage))).scalars().all()
            assert len(rows) == 1 and rows[0].billed is True

    run(scenario())


def test_a_4xx_on_the_plain_request_is_a_stored_failure(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.extend([Reply(status=400, error=_BAD), Reply(status=422, error=_BAD)])
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is False and "rejected" in r.json()["detail"]
            assert r.json()["thinking"] is None

    run(scenario())


def test_a_rejection_keeps_the_servers_own_reason(fake_llm, tmp_path):
    """Gemini's OpenAI-compatible endpoint wraps its 400 in a list, which the openai SDK
    does not read: the stored detail must still carry Google's message, not a bare code."""
    gemini = [{"error": {"code": 400, "status": "INVALID_ARGUMENT",
                         "message": 'Invalid JSON payload received. Unknown name "logprobs": Cannot find field.'}}]

    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            fake_llm.replies.extend([Reply(status=400, error=gemini), Reply(status=400, error=gemini)])
            r = await _probe(env, p["id"])
            assert r.status_code == 200 and r.json()["ok"] is False
            assert 'Unknown name "logprobs"' in r.json()["detail"]

    run(scenario())


def test_a_server_error_is_no_verdict(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            for status in (500, 401):
                fake_llm.replies.append(Reply(status=status, error={"error": {
                    "message": "fake sk-test", "type": "x", "param": None, "code": None}}))
                r = await _probe(env, p["id"])
                assert r.status_code == 502 and "sk-test" not in r.text
            assert (await _row(env, p["id"])).logprobs_probe is None

    run(scenario())


def test_images_go_only_to_a_provider_that_may_have_them(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            remote = await _provider(env, base_url="https://api.example.com/v1", name="remote")
            local = await _provider(env, name="local")
            local_off = await _provider(env, send_images=False, name="local-off")
            remote_on = await _provider(env, base_url="https://api.example.com/v1", send_images=True, name="remote-on")
            assert [p["sends_images"] for p in (remote, local, local_off, remote_on)] == [False, True, False, True]
            assert [p["send_images"] for p in (remote, local, local_off, remote_on)] == [None, None, False, True]
            sent = len(fake_llm.requests)
            for p in (remote, local_off):
                r = await _probe(env, p["id"])
                assert r.status_code == 409 and "images" in r.json()["detail"]
            assert len(fake_llm.requests) == sent  # refused before any call
            assert (await _probe(env, local["id"])).status_code == 200
            assert (await _probe(env, remote_on["id"])).status_code == 200
            assert (await env.client.post(f"{API}/providers/nope/probe-logprobs", json={})).status_code == 404

    run(scenario())


def test_the_switch_resets_with_the_address_and_the_verdict_is_cleared(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env, send_images=False)
            pid = p["id"]
            assert (await env.client.patch(f"{API}/providers/{pid}", json={"send_images": True})).json()["send_images"] is True
            assert (await _probe(env, pid)).status_code == 200
            # A rename keeps both.
            r = (await env.client.patch(f"{API}/providers/{pid}", json={"name": "renamed"})).json()
            assert r["send_images"] is True and r["logprobs_probe"]["fake-chat"]["ok"] is True
            # A new address resets the switch to follow the URL and clears the verdict.
            r = (await env.client.patch(f"{API}/providers/{pid}", json={"base_url": "https://api.example.com/v1"})).json()
            assert r["send_images"] is None and r["sends_images"] is False and r["logprobs_probe"] == {}
            assert (await _row(env, pid)).logprobs_probe is None
            # An explicit switch sent with the new address is kept.
            r = (await env.client.patch(f"{API}/providers/{pid}", json={
                "base_url": "http://localhost:11/v1", "send_images": False})).json()
            assert r["send_images"] is False and r["sends_images"] is False

    run(scenario())


def test_the_verdict_is_cleared_when_billing_changes(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = await _provider(env)
            assert (await _probe(env, p["id"])).status_code == 200
            r = (await env.client.patch(f"{API}/providers/{p['id']}", json={"billed": True})).json()
            assert r["logprobs_probe"] == {}

    run(scenario())


def test_provider_sends_images_follows_the_url_unless_set():
    assert provider_sends_images(NS(send_images=None, base_url="http://localhost:1/v1"))
    assert not provider_sends_images(NS(send_images=None, base_url="https://x.example/v1"))
    assert provider_sends_images(NS(send_images=True, base_url="https://x.example/v1"))
    assert not provider_sends_images(NS(send_images=False, base_url="http://localhost:1/v1"))
