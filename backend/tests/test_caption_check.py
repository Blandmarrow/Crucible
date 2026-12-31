"""The caption check job (M12 phase 5b-2): `POST /captioning/check` and
`services/caption_check.py`.

Run against the fake LLM, which answers a logprobs request "yes" by default and "no" for a
caption carrying `[[fake:no]]`. A provider is set up as eligible by writing a passed probe
entry on its row (the probe itself is `test_logprobs_probe.py`'s).
"""
import asyncio
import base64
import io
import math

from PIL import Image as PILImage

from backend.models import BackgroundJob, Image, OpenAIProvider
from backend.services import caption_check, yes_no_call
from backend.services.caption_check import RETRY_CAP_FACTOR, config_label, verdict_of
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import NO_LOGPROBS, Reply
from backend.utils import OUT_OF_TREE_SEND_MSG, caption_hash, record_in_place
from backend.workers.job_queue import job_queue
from backend.ml import yes_no_logprobs

MODEL = "fake-vision"


def _yes(p=0.9):
    return [{"token": "yes", "logprob": math.log(p), "top_logprobs": [
        {"token": "yes", "logprob": math.log(p)}, {"token": "no", "logprob": math.log(1 - p)}]}]


async def _provider(env, *, send_images=None, probe="off", vision_ok: bool | None = True,
                    max_concurrent=1, max_image_px=None, name="p") -> str:
    body = {"name": name, "base_url": "http://localhost:9/v1", "api_key": "sk-test",
            "default_model": MODEL, "max_concurrent": max_concurrent}
    if send_images is not None:
        body["send_images"] = send_images
    if max_image_px is not None:
        body["max_image_px"] = max_image_px
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    if probe is not None:
        await _set_probe(env, pid, ok=True, thinking=probe, vision_ok=vision_ok)
    return pid


async def _set_probe(env, pid, *, ok=True, thinking="off", vision_ok: bool | None = True):
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, pid)
        row.logprobs_probe = {MODEL: {"ok": ok, "checked_at": "2026-12-07T00:00:00+00:00",
                                      "detail": "test", "thinking": thinking}}
        row.vision_probe = (
            {MODEL: {"ok": vision_ok, "checked_at": "2026-12-07T00:00:00+00:00", "detail": "test"}}
            if vision_ok is not None else {}
        )
        await db.commit()


async def _set_provider(env, pid, **cols):
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, pid)
        for k, v in cols.items():
            setattr(row, k, v)
        await db.commit()


async def _dataset(env, captions: list[str], *, size=(16, 16)) -> tuple[str, list[str]]:
    ds = await env.create_dataset("check")
    ids = []
    for n, text in enumerate(captions):
        img = await upload_image(env, ds["id"], f"i{n}.png", png_bytes((n * 30 % 255, 90, 40), size=size))
        ids.append(img["id"])
    async with env.Session() as db:
        for image_id, text in zip(ids, captions):
            (await db.get(Image, image_id)).caption_text = text
        await db.commit()
    return ds["id"], ids


async def _start(env, ds_id, pid, **extra):
    return await env.client.post(f"{API}/captioning/check",
                                 json={"dataset_id": ds_id, "provider_id": pid, "model": MODEL, **extra})


async def _check(env, ds_id, pid, **extra) -> dict:
    r = await _start(env, ds_id, pid, **extra)
    assert r.status_code == 200, r.text
    assert r.json()["job_id"], r.json()
    return await wait_for_job(env, r.json()["job_id"])


async def _rows(env, ids) -> list[Image]:
    async with env.Session() as db:
        return [await db.get(Image, i) for i in ids]


def _chat(fake):
    return [q["json"] for q in fake.requests if q["path"].endswith("/chat/completions")]


def _image_size(request) -> tuple[int, int]:
    url = request["messages"][1]["content"][0]["image_url"]["url"]
    data = base64.b64decode(url.split(",", 1)[1])
    with PILImage.open(io.BytesIO(data)) as img:
        return img.size


# --- Pure helpers -----------------------------------------------------------------------


def test_verdict_leans_no_only_below_zero():
    assert verdict_of(-0.01) == "no"
    assert verdict_of(0.0) == "yes"
    assert verdict_of(2.3) == "yes"


def test_config_label_names_model_thinking_and_side():
    assert config_label("gemma", False, 768) == "gemma · thinking off · 768px"
    assert config_label("qwen", True, 512) == "qwen · thinking on · 512px"


# --- The job ----------------------------------------------------------------------------


def test_verdicts_and_logodds_come_from_the_answers(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["a red square", "a cat [[fake:no]]"], size=(1600, 900))
            job = await _check(env, ds, pid)
            assert job["status"] == "completed", job
            yes_row, no_row = await _rows(env, ids)
            assert yes_row.caption_match_verdict == "yes" and yes_row.caption_match_logodds > 0
            assert no_row.caption_match_verdict == "no" and no_row.caption_match_logodds < 0
            for row in (yes_row, no_row):
                assert row.caption_match_hash == caption_hash(row.caption_text) == row.caption_hash
                assert row.caption_match_model == f"{MODEL} · thinking off · 1024px"
                assert row.caption_match_at is not None
            data = job["result_data"]
            assert (data["checked"], data["yes"], data["no"], data["calls"], data["failed_count"]) == (2, 1, 1, 2, 0)
            assert job["done_items"] == 2
            reqs = _chat(fake_llm)
            assert all(r["logprobs"] is True and r["max_tokens"] == yes_no_logprobs.CAP_OFF for r in reqs)
            assert all(r["chat_template_kwargs"] == {"enable_thinking": False} for r in reqs)
            # Follows provider.max_image_px (default 1024): long side shrinks to 1024, aspect kept.
            assert _image_size(reqs[0]) == (1024, 576)
    run(scenario())


def test_the_image_side_follows_a_smaller_max_image_px(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env, max_image_px=512)
            ds, ids = await _dataset(env, ["a red square"], size=(1000, 1000))
            await _check(env, ds, pid)
            assert _image_size(_chat(fake_llm)[0]) == (512, 512)
            assert (await _rows(env, ids))[0].caption_match_model.endswith("· 512px")
    run(scenario())


def test_one_client_serves_the_whole_job(fake_llm, tmp_path, monkeypatch):
    from backend.ml import openai_compat_captioner

    made = []
    real = openai_compat_captioner.make_client

    def counting(*a, **kw):
        made.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(openai_compat_captioner, "make_client", counting)

    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, ["one", "two", "three"])
            await _check(env, ds, pid)
            assert len(made) == 1
    run(scenario())


def test_scope_skips_current_verdicts_unless_recheck_all(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two", ""])
            first = await _check(env, ds, pid)
            assert first["total_items"] == 2  # the uncaptioned image is never asked
            r = await _start(env, ds, pid)
            assert r.status_code == 200 and r.json()["job_id"] is None, r.json()
            # A caption edit makes that one stale, so the default scope asks it alone.
            async with env.Session() as db:
                (await db.get(Image, ids[1])).caption_text = "two, edited"
                await db.commit()
            again = await _check(env, ds, pid)
            assert again["total_items"] == 1
            everything = await _check(env, ds, pid, recheck_all=True)
            assert everything["total_items"] == 2
            assert len(_chat(fake_llm)) == 5
    run(scenario())


def test_an_empty_id_list_checks_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two"])
            r = await _start(env, ds, pid, image_ids=[])
            assert r.status_code == 200 and r.json()["job_id"] is None
            job = await _check(env, ds, pid, image_ids=[ids[1]])
            assert job["total_items"] == 1
            first, second = await _rows(env, ids)
            assert first.caption_match_verdict is None and second.caption_match_verdict == "yes"
    run(scenario())


def test_a_cut_off_answer_is_asked_again_with_four_times_the_cap(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one"])
            fake_llm.replies.extend([Reply(text="ye", finish_reason="length"), Reply(text="yes", logprobs=_yes())])
            job = await _check(env, ds, pid)
            assert job["result_data"]["checked"] == 1 and job["result_data"]["calls"] == 2
            caps = [r["max_tokens"] for r in _chat(fake_llm)]
            assert caps == [yes_no_logprobs.CAP_OFF, yes_no_logprobs.CAP_OFF * RETRY_CAP_FACTOR]
            assert (await _rows(env, ids))[0].caption_match_verdict == "yes"
    run(scenario())


def test_an_answer_still_cut_off_fails_and_a_rerun_asks_again(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one"])
            fake_llm.replies.extend([Reply(text="ye", finish_reason="length")] * 2)
            job = await _check(env, ds, pid)
            data = job["result_data"]
            assert job["status"] == "completed"
            assert (data["checked"], data["failed_count"], data["cut_off"]) == (0, 1, 1)
            assert "cut off" in data["failure_summary"]
            assert (await _rows(env, ids))[0].caption_match_verdict is None
            rerun = await _check(env, ds, pid)
            assert rerun["result_data"]["checked"] == 1
    run(scenario())


def test_a_server_refusing_the_thinking_off_fields_is_asked_without_them(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, ["one", "two"])
            fake_llm.replies.append(Reply(status=400, error={"error": {"message": "unknown field", "type": "invalid_request_error"}}))
            job = await _check(env, ds, pid)
            assert job["result_data"]["checked"] == 2
            reqs = _chat(fake_llm)
            assert len(reqs) == 3
            assert "chat_template_kwargs" in reqs[0]
            # Once refused, never sent again in this job.
            assert all("chat_template_kwargs" not in r and "reasoning_effort" not in r for r in reqs[1:])
    run(scenario())


def test_a_model_that_thinks_gets_room_and_no_thinking_off_fields(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env, probe="on")
            ds, ids = await _dataset(env, ["one"])
            await _check(env, ds, pid)
            req = _chat(fake_llm)[0]
            # Clamped to provider.max_tokens (default 2048) rather than overshooting to CAP_THINKING (4096).
            assert req["max_tokens"] == min(yes_no_logprobs.CAP_THINKING, 2048) and "chat_template_kwargs" not in req
            assert (await _rows(env, ids))[0].caption_match_model == f"{MODEL} · thinking on · 1024px"
    run(scenario())


def _edit_during_the_question(monkeypatch, env, image_id, edit):
    """Run `edit(row)` on the image while its question is out, then answer."""
    real = yes_no_call.ask

    async def ask(*a, **kw):
        choice = await real(*a, **kw)
        async with env.Session() as db:
            edit(await db.get(Image, image_id))
            await db.commit()
        return choice

    monkeypatch.setattr(yes_no_call, "ask", ask)


def test_a_caption_edited_during_the_check_keeps_its_old_verdict_stale(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["a cat [[fake:no]]"])
            await _check(env, ds, pid)
            before = (await _rows(env, ids))[0]
            assert before.caption_match_verdict == "no"

            def edit(row):
                row.caption_text = "a dog"

            _edit_during_the_question(monkeypatch, env, ids[0], edit)
            job = await _check(env, ds, pid, recheck_all=True)
            assert (job["result_data"]["changed"], job["result_data"]["checked"]) == (1, 0)
            after = (await _rows(env, ids))[0]
            # Nothing overwritten: the old verdict stays, and now reads as stale.
            assert (after.caption_match_verdict, after.caption_match_hash) == ("no", before.caption_match_hash)
            assert after.caption_match_hash != after.caption_hash
    run(scenario())


def test_a_pixel_rewrite_during_the_check_drops_the_answer(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one"])
            _edit_during_the_question(monkeypatch, env, ids[0], lambda row: record_in_place(row, "resize", width=8))
            job = await _check(env, ds, pid)
            assert job["result_data"]["changed"] == 1
            assert (await _rows(env, ids))[0].caption_match_verdict is None
    run(scenario())


def test_a_provider_not_set_up_for_checks_is_refused_at_start(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _ = await _dataset(env, ["one"])
            off = await _provider(env, send_images=False, name="off")
            r = await _start(env, ds, off)
            assert r.status_code == 409 and "Send images" in r.json()["detail"]
            failed = await _provider(env, name="failed")
            await _set_probe(env, failed, ok=False)
            assert (await _start(env, ds, failed)).status_code == 409
            assert (await _start(env, ds, "no-such-provider")).status_code == 404
            assert _chat(fake_llm) == []
            # Unprobed model is accepted at start and auto-probed at Step 0.
            unprobed = await _provider(env, probe=None, name="unprobed")
            r = await _start(env, ds, unprobed)
            assert r.status_code == 200 and r.json()["job_id"] is not None
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed"
    run(scenario())


def test_a_provider_switched_off_while_the_job_waited_is_not_sent_anything(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one"])
            real = caption_check._run_check

            async def switched_off_first(*a, **kw):
                await _set_provider(env, pid, send_images=False)
                return await real(*a, **kw)

            monkeypatch.setattr(caption_check, "_run_check", switched_off_first)
            job = await _check(env, ds, pid)
            assert job["status"] == "failed" and "Send images" in job["error_msg"], job
            assert _chat(fake_llm) == []
            assert (await _rows(env, ids))[0].caption_match_verdict is None
    run(scenario())


async def _plant_job(env, status, config, **cols) -> str:
    async with env.Session() as db:
        job = BackgroundJob(job_type="caption_check", status=status, dataset_id=config["dataset_id"],
                            config=config, **cols)
        db.add(job)
        await db.commit()
        return job.id


def _config(ds, pid, **extra):
    return {"dataset_id": ds, "provider_id": pid, "model": MODEL, "image_ids": None,
            "recheck_all": False, "checked_before": None, "label": None, **extra}


def test_a_retry_resumes_a_plain_check_and_checks_the_provider_again(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two"])
            await _check(env, ds, pid, image_ids=[ids[0]])
            stopped = await _plant_job(env, "cancelled", _config(ds, pid))
            r = await env.client.post(f"{API}/jobs/{stopped}/retry")
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            # Only the image the first run did not reach.
            assert job["total_items"] == 1 and job["label"].startswith("Retry: ")
            assert job["config"]["retry_of"] == stopped

            failed = await _plant_job(env, "failed", _config(ds, pid))
            await _set_provider(env, pid, send_images=False)
            r = await env.client.post(f"{API}/jobs/{failed}/retry")
            assert r.status_code == 409 and "Send images" in r.json()["detail"]
    run(scenario())


def test_a_retry_resumes_a_stopped_recheck(fake_llm, tmp_path):
    from datetime import timedelta

    from backend.database import utcnow

    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two", "three"])
            await _check(env, ds, pid)  # every verdict current, from before the re-check
            began = utcnow() + timedelta(milliseconds=50)
            await asyncio.sleep(0.1)
            # The stopped re-check had answered the first image before it stopped.
            await _check(env, ds, pid, image_ids=[ids[0]], recheck_all=True)
            stopped = await _plant_job(env, "cancelled", _config(ds, pid, recheck_all=True), started_at=began)
            r = await env.client.post(f"{API}/jobs/{stopped}/retry")
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["total_items"] == 2, job
            assert job["config"]["recheck_all"] is True
            assert job["config"]["checked_before"].startswith(began.isoformat()[:19])
            asked = [_image_size(q) for q in _chat(fake_llm)]
            assert len(asked) == 3 + 1 + 2

            # A retry of that retry keeps the first start, so everything answered since is
            # done and nothing is left; with its own later start it would ask all three.
            again = await _plant_job(env, "cancelled", job["config"] | {"retry_of": stopped},
                                     started_at=utcnow())
            r = await env.client.post(f"{API}/jobs/{again}/retry")
            assert r.status_code == 200 and r.json()["job_id"] is None, r.json()
    run(scenario())


def test_an_aware_checked_before_reads_as_utc():
    from datetime import datetime, timedelta, timezone

    from backend.schemas.caption_check import CaptionCheckRequest

    body = CaptionCheckRequest(dataset_id="d", provider_id="p", model="m",
                               checked_before=datetime(2026, 12, 7, 12, tzinfo=timezone(timedelta(hours=2))))
    assert body.checked_before == datetime(2026, 12, 7, 10)


def test_a_file_outside_the_datasets_folder_is_never_sent(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one"])
            outside = tmp_path / "elsewhere.png"
            outside.write_bytes(png_bytes())
            async with env.Session() as db:
                (await db.get(Image, ids[0])).file_path = str(outside)
                await db.commit()
            job = await _check(env, ds, pid)
            data = job["result_data"]
            assert (data["failed_count"], data["out_of_tree"]) == (1, 1)
            assert data["failed"][0]["error"] == OUT_OF_TREE_SEND_MSG
            assert _chat(fake_llm) == []
    run(scenario())


def test_failed_calls_are_counted_and_the_job_completes(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one [[fake:500]]", "two [[fake:429]]", "three"])
            job = await _check(env, ds, pid)
            data = job["result_data"]
            assert job["status"] == "completed"
            assert (data["checked"], data["failed_count"], data["rate_limited"]) == (1, 2, 1)
            assert "429" in data["failure_summary"]
            assert [r.caption_match_verdict for r in await _rows(env, ids)] == [None, None, "yes"]
    run(scenario())


def test_a_connection_error_fails_one_image(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two"])
            real = yes_no_call.ask
            seen = []

            async def flaky(*a, **kw):
                seen.append(1)
                if len(seen) == 1:
                    raise ConnectionError("refused")
                return await real(*a, **kw)

            monkeypatch.setattr(yes_no_call, "ask", flaky)
            job = await _check(env, ds, pid)
            assert job["status"] == "completed"
            assert (job["result_data"]["checked"], job["result_data"]["failed_count"]) == (1, 1)
    run(scenario())


def test_a_cancel_keeps_the_answers_and_the_counts(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two", "three"])
            real = yes_no_call.ask

            async def cancel_after_first(*a, **kw):
                choice = await real(*a, **kw)
                job_queue.request_cancel(job_queue.current_job_id)
                return choice

            monkeypatch.setattr(yes_no_call, "ask", cancel_after_first)
            job = await _check(env, ds, pid)
            assert job["status"] == "cancelled", job
            assert job["result_data"]["checked"] == 1
            verdicts = [r.caption_match_verdict for r in await _rows(env, ids)]
            assert verdicts == ["yes", None, None]
    run(scenario())


def test_no_logprobs_in_the_fake_no_answer_reads_negative():
    # The preset's numbers read as a confident "no".
    choice = type("C", (), {})()
    choice.finish_reason = "stop"
    choice.message = type("M", (), {"content": "no", "reasoning_content": None})()
    tokens = []
    for t in NO_LOGPROBS:
        tok = type("T", (), {})()
        tok.token, tok.logprob = t["token"], t["logprob"]
        tops = []
        for c in t["top_logprobs"]:
            top = type("P", (), {})()
            top.token, top.logprob = c["token"], c["logprob"]
            tops.append(top)
        tok.top_logprobs = tops
        tokens.append(tok)
    choice.logprobs = type("L", (), {"content": tokens})()
    assert yes_no_logprobs.read_yes_no(choice).logodds < 0


# --- From the Opus review of the diff ----------------------------------------------------


def test_a_400_about_one_image_does_not_turn_the_thinking_fields_off(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two"])
            bad = Reply(status=400, error={"error": {"message": "context exceeded", "type": "invalid_request_error"}})
            fake_llm.replies.extend([bad, bad])
            job = await _check(env, ds, pid)
            assert (job["result_data"]["failed_count"], job["result_data"]["checked"]) == (1, 1)
            reqs = _chat(fake_llm)
            assert len(reqs) == 3
            # The plain retry failed too, so the fields were not the problem: the next image
            # still sends them.
            assert "chat_template_kwargs" in reqs[2]
    run(scenario())


def test_a_stop_while_the_last_question_waits_for_a_slot_ends_cancelled(fake_llm, tmp_path):
    from backend.services import llm_limiter

    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one"])
            async with llm_limiter.slot(pid, 1):  # a chat holds the provider's only slot
                r = await _start(env, ds, pid)
                job_id = r.json()["job_id"]
                for _ in range(100):
                    if (await env.client.get(f"{API}/jobs/{job_id}")).json()["status"] == "running":
                        break
                    await asyncio.sleep(0.02)
                await asyncio.sleep(0.1)
                assert (await env.client.delete(f"{API}/jobs/{job_id}")).status_code == 204
                job = await wait_for_job(env, job_id)
            assert job["status"] == "cancelled", job
            assert _chat(fake_llm) == []
            assert job["result_data"]["calls"] == 0
    run(scenario())


def test_several_questions_in_flight(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env, max_concurrent=3)
            captions = [f"image {n}" for n in range(6)]
            captions[4] += " [[fake:no]]"
            ds, ids = await _dataset(env, captions)
            job = await _check(env, ds, pid)
            assert (job["result_data"]["checked"], job["result_data"]["no"], job["done_items"]) == (6, 1, 6)
            verdicts = [r.caption_match_verdict for r in await _rows(env, ids)]
            assert verdicts == ["yes", "yes", "yes", "yes", "no", "yes"]
    run(scenario())


def test_a_timeout_is_counted_and_named(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, ["one"])

            async def times_out(*a, **kw):
                raise yes_no_call.CallFailed("Request timed out.", kind="timeout")

            monkeypatch.setattr(yes_no_call, "ask", times_out)
            job = await _check(env, ds, pid)
            assert job["result_data"]["timed_out"] == 1
            assert "timed out" in job["result_data"]["failure_summary"]
            assert "300s timeout" in job["result_data"]["failure_summary"]  # no "300.0s"
    run(scenario())


def test_a_missing_file_fails_its_image_only(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two"])
            first = (await _rows(env, ids))[0]
            from pathlib import Path
            Path(first.file_path).unlink()
            job = await _check(env, ds, pid)
            assert job["status"] == "completed"
            assert (job["result_data"]["failed_count"], job["result_data"]["checked"]) == (1, 1)
    run(scenario())


def test_the_check_writes_batch_job_usage_rows(fake_llm, tmp_path):
    """Caption checks record per-call `LlmUsage` rows with `source='batch_job'` and
    `job_id` so daily budgets see them while interactive chat budgets stay isolated."""
    from sqlalchemy import select
    from backend.models import LlmUsage

    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, ["one", "two"])
            job = await _check(env, ds, pid)
            async with env.Session() as db:
                rows = list((await db.execute(select(LlmUsage).order_by(LlmUsage.id))).scalars().all())
            assert len(rows) == 2
            assert all(r.source == "batch_job" and r.job_id == job["id"] and r.chat_id is None for r in rows)
    run(scenario())


def test_send_images_switched_off_mid_check_stops_it(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, ["one", "two", "three"])
            real = yes_no_call.ask

            async def then_switch_off(*a, **kw):
                choice = await real(*a, **kw)
                await _set_provider(env, pid, send_images=False)
                return choice

            monkeypatch.setattr(yes_no_call, "ask", then_switch_off)
            job = await _check(env, ds, pid)
            assert job["status"] == "failed" and "Send images" in job["error_msg"], job
            assert job["result_data"]["checked"] == 1
            assert len(_chat(fake_llm)) == 1
            assert [r.caption_match_verdict for r in await _rows(env, ids)] == ["yes", None, None]
    run(scenario())


def test_a_reply_without_logprobs_says_so(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, ["one"])
            fake_llm.replies.append(Reply(text="yes"))
            job = await _check(env, ds, pid)
            assert job["result_data"]["failed"][0]["error"] == "The reply carried no logprobs to read."
    run(scenario())
