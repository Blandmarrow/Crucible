"""Look-for runs (M12 batch G, G2a): `services/look_for_service.py` and `/look-for`.

Run against the fake LLM. One run asks the same question about every image, so a test
picks which images answer "no" by wrapping `yes_no_call.ask`: the wrapper reads the image's
colour from the data URL and adds the fake's `[[fake:no]]` marker for the chosen ones. Image
`n` is uploaded with red channel `n * 30`.
"""
import base64
import io
import json
import math

import numpy as np
import pytest
from PIL import Image as PILImage
from pydantic import ValidationError

from backend.ml import yes_no_logprobs
from backend.models import BackgroundJob, Image, Label, LookForResult, LookForRun, OpenAIProvider
from backend.schemas.look_for import LookForRequest
from backend.services import analyst_refs, look_for_service, yes_no_call
from backend.services.analyst_tools import ToolFilter
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.workers.job_queue import job_queue

MODEL = "fake-vision"


async def _provider(env, *, probe_ok=True, vision_ok: bool | None = True) -> str:
    r = await env.client.post(f"{API}/providers/", json={
        "name": "p", "base_url": "http://localhost:9/v1", "api_key": "sk-test",
        "default_model": MODEL, "max_concurrent": 1, "send_images": True})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, pid)
        row.logprobs_probe = {MODEL: {"ok": probe_ok, "checked_at": "2026-12-15T00:00:00+00:00",
                                      "detail": "test", "thinking": "off"}}
        if vision_ok is not None:
            row.vision_probe = {MODEL: {"ok": vision_ok, "checked_at": "2026-12-15T00:00:00+00:00",
                                        "detail": "test"}}
        await db.commit()
    return pid


async def _dataset(env, n: int, name="look") -> tuple[str, list[str]]:
    ds = await env.create_dataset(name)
    ids = []
    for i in range(n):
        img = await upload_image(env, ds["id"], f"i{i}.png", png_bytes((i * 30, 90, 40)))
        ids.append(img["id"])
    return ds["id"], ids


def _index_of(url: str) -> int:
    data = base64.b64decode(url.split(",", 1)[1])
    with PILImage.open(io.BytesIO(data)) as img:
        return round(img.convert("RGB").getpixel((0, 0))[0] / 30)


def _answer_no_for(monkeypatch, indexes: set[int]) -> list[int]:
    """Images whose index is in `indexes` answer no. Returns the indexes asked, in order."""
    real = yes_no_call.ask
    asked: list[int] = []

    async def ask(cfg, model, url, text, extra, cap, **kw):
        n = _index_of(url)
        asked.append(n)
        if n in indexes:
            kw["question"] = (kw.get("question") or "") + " [[fake:no]]"
        return await real(cfg, model, url, text, extra, cap, **kw)

    monkeypatch.setattr(yes_no_call, "ask", ask)
    return asked


async def _start(env, ds, pid, **extra):
    return await env.client.post(f"{API}/look-for/runs", json={
        "dataset_id": ds, "provider_id": pid, "model": MODEL, "phrase": "a red cape", **extra})


async def _started(env, ds, pid, **extra) -> tuple[str, dict]:
    r = await _start(env, ds, pid, **extra)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job_id"], body
    return body["run_id"], await wait_for_job(env, body["job_id"])


async def _run_out(env, run_id) -> dict:
    r = await env.client.get(f"{API}/look-for/runs/{run_id}")
    assert r.status_code == 200, r.text
    return r.json()


async def _answers(env, run_id) -> dict[str, str | None]:
    async with env.Session() as db:
        rows = (await db.execute(
            LookForResult.__table__.select().where(LookForResult.run_id == run_id))).all()
        return {r.image_id: r.answer for r in rows}


def _chat(fake):
    return [q["json"] for q in fake.requests if q["path"].endswith("/chat/completions")]


# --- Pure helpers -----------------------------------------------------------------------


def _vec(*values) -> bytes:
    v = np.zeros(768, dtype=np.float32)
    v[: len(values)] = values
    v /= np.linalg.norm(v) or 1
    return v.astype(np.float16).tobytes()


def test_order_ranks_by_cosine_then_shuffles_the_rest():
    text = np.zeros(768, dtype=np.float32)
    text[0] = 1.0
    rows = [("a", _vec(0.2, 1)), ("b", _vec(1, 0)), ("c", None), ("d", b"short"), ("e", _vec(1, 1))]
    order = look_for_service.order_rows(rows, text, "seed")
    assert [i for i, _ in order[:3]] == ["b", "e", "a"]
    assert order[0][1] == pytest.approx(1.0, abs=1e-3)
    assert {i for i, _ in order[3:]} == {"c", "d"} and all(s is None for _, s in order[3:])
    # The rest's shuffle is fixed by the seed.
    assert look_for_service.order_rows(rows, text, "seed") == order


def test_order_without_a_text_vector_is_one_fixed_shuffle():
    rows = [(str(i), _vec(1)) for i in range(20)]
    one = look_for_service.order_rows(rows, None, "run-1")
    assert all(s is None for _, s in one)
    assert one == look_for_service.order_rows(rows, None, "run-1")
    assert one != look_for_service.order_rows(rows, None, "run-2")


def test_the_question_is_the_measured_one_without_an_exclusion():
    assert yes_no_logprobs.look_for_question("a red cape") == yes_no_logprobs.QUESTION.format(text="a red cape")
    assert yes_no_logprobs.look_for_question("glowing magic effects", "glare on glasses") == (
        'Does this image show: "glowing magic effects"? Do not count glare on glasses. '
        "Answer with one word, yes or no.")


def test_answer_leans_yes_only_above_zero():
    assert look_for_service.answer_of(0.01) == "yes"
    assert look_for_service.answer_of(0.0) == "no"
    assert look_for_service.answer_of(-3) == "no"


@pytest.mark.parametrize("phrase", ["", "   ", 'a "quoted" cape', "x" * 65])
def test_a_bad_phrase_is_refused(phrase):
    with pytest.raises(ValidationError):
        LookForRequest(dataset_id="d", provider_id="p", model="m", phrase=phrase)


def test_the_phrase_is_one_line_and_an_empty_exclusion_is_none():
    req = LookForRequest(dataset_id="d", provider_id="p", model="m", phrase="  a  red\ncape ", exclude="  ")
    assert (req.phrase, req.exclude) == ("a red cape", None)


def test_a_model_may_not_name_a_run_by_id():
    with pytest.raises(ValidationError):
        ToolFilter(look_for_run="some-run")


def test_the_filter_words_name_the_answer():
    assert analyst_refs.describe_filter({"look_for_run": "r"}) == "found by a look-for run"
    assert analyst_refs.describe_filter({"look_for_run": "r", "look_for_answer": "no"}) == "answered no by a look-for run"


# --- The run ----------------------------------------------------------------------------


def test_a_trial_asks_the_first_images_then_the_rest_asks_the_others(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 5)
            asked = _answer_no_for(monkeypatch, {1, 3})
            run_id, job = await _started(env, ds, pid, trial_size=2)
            assert job["status"] == "completed", job
            assert job["result_data"]["asked"] == 2 and job["total_items"] == 2
            out = await _run_out(env, run_id)
            assert (out["total"], out["yes"] + out["no"], out["unasked"], out["trial_size"]) == (5, 2, 3, 2)
            assert out["ordered"] is False and not out["running"]

            r = await env.client.post(f"{API}/look-for/runs/{run_id}/rest")
            assert r.status_code == 200 and r.json()["total"] == 3, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            # Every image asked exactly once across the two jobs.
            assert sorted(asked) == [0, 1, 2, 3, 4]
            answers = await _answers(env, run_id)
            assert {ids[i]: answers[ids[i]] for i in range(5)} == {
                ids[0]: "yes", ids[1]: "no", ids[2]: "yes", ids[3]: "no", ids[4]: "yes"}
            out = await _run_out(env, run_id)
            assert (out["yes"], out["no"], out["unasked"]) == (3, 2, 0)
            assert set(out["sample_yes_ids"]) == {ids[0], ids[2], ids[4]}

            r = await env.client.post(f"{API}/look-for/runs/{run_id}/rest")
            assert r.status_code == 200 and r.json()["job_id"] is None
    run(scenario())


def test_the_question_carries_the_exclusion(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 1)
            await _started(env, ds, pid, exclude="glare on glasses", trial_size=0)
            req = _chat(fake_llm)[0]
            assert req["messages"][1]["content"][1]["text"] == yes_no_logprobs.look_for_question(
                "a red cape", "glare on glasses")
            assert req["chat_template_kwargs"] == {"enable_thinking": False}
    run(scenario())


def test_a_trial_as_large_as_the_scope_is_one_job_over_all(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 3)
            run_id, job = await _started(env, ds, pid, trial_size=25)
            assert job["total_items"] == 3
            assert (await _run_out(env, run_id))["trial_size"] == 0
    run(scenario())


def test_the_scope_keeps_the_datasets_own_ids_and_an_empty_list_is_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 3)
            other, other_ids = await _dataset(env, 1, name="other")
            run_id, job = await _started(env, ds, pid, image_ids=[ids[0], other_ids[0]], trial_size=0)
            assert job["total_items"] == 1
            assert set(await _answers(env, run_id)) == {ids[0]}
            r = await _start(env, ds, pid, image_ids=[])
            assert r.status_code == 200 and r.json()["run_id"] is None
    run(scenario())


def test_clip_orders_the_trial_and_images_without_a_vector_go_last(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 4)
            async with env.Session() as db:
                # Image 2 is the best match, then 0; 1 and 3 have no vector.
                (await db.get(Image, ids[2])).clip_embedding = _vec(1, 0)
                (await db.get(Image, ids[0])).clip_embedding = _vec(0.3, 1)
                await db.commit()
            text = np.zeros(768, dtype=np.float32)
            text[0] = 1.0
            encoded = []

            async def encode(phrase, **_kw):
                encoded.append(phrase)
                return text

            monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
            monkeypatch.setattr(look_for_service, "_encode", encode)
            asked = _answer_no_for(monkeypatch, set())
            r = await env.client.post(f"{API}/look-for/preview", json={"dataset_id": ds})
            assert r.json() == {"images": 4, "with_vector": 2, "clip_available": True}
            run_id, _ = await _started(env, ds, pid, trial_size=2)
            assert encoded == ["a red cape"]
            assert asked == [2, 0]
            out = await _run_out(env, run_id)
            assert out["ordered"] is True and out["sample_yes_ids"] == [ids[2], ids[0]]
    run(scenario())


def test_no_vector_in_scope_never_loads_clip(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 2)

            async def encode(phrase, **_kw):
                raise AssertionError("CLIP was loaded for a scope with no vectors")

            monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
            monkeypatch.setattr(look_for_service, "_encode", encode)
            run_id, _ = await _started(env, ds, pid)
            assert (await _run_out(env, run_id))["ordered"] is False
    run(scenario())


def test_an_ineligible_provider_is_refused_before_a_run_is_made(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env, probe_ok=False)
            ds, _ = await _dataset(env, 1)
            r = await _start(env, ds, pid)
            assert r.status_code == 409, r.text
            async with env.Session() as db:
                assert (await db.execute(LookForRun.__table__.select())).first() is None
    run(scenario())


def test_a_failed_answer_is_asked_again_by_the_rest(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 2)
            real = yes_no_call.ask
            seen = []

            async def flaky(*a, **kw):
                seen.append(1)
                if len(seen) == 1:
                    raise ConnectionError("refused")
                return await real(*a, **kw)

            monkeypatch.setattr(yes_no_call, "ask", flaky)
            run_id, job = await _started(env, ds, pid, trial_size=0)
            assert (job["result_data"]["asked"], job["result_data"]["failed_count"]) == (1, 1)
            out = await _run_out(env, run_id)
            assert (out["failed"], out["unasked"]) == (1, 1)
            r = await env.client.post(f"{API}/look-for/runs/{run_id}/rest")
            assert r.json()["total"] == 1
            await wait_for_job(env, r.json()["job_id"])
            out = await _run_out(env, run_id)
            assert (out["yes"], out["failed"], out["unasked"]) == (2, 0, 0)
    run(scenario())


def test_a_stopped_trial_keeps_its_answers_and_a_retry_stays_a_trial(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 5)
            real = yes_no_call.ask

            async def cancel_after_first(*a, **kw):
                choice = await real(*a, **kw)
                job_queue.request_cancel(job_queue.current_job_id)
                return choice

            monkeypatch.setattr(yes_no_call, "ask", cancel_after_first)
            run_id, job = await _started(env, ds, pid, trial_size=3)
            assert job["status"] == "cancelled", job
            assert job["result_data"]["asked"] == 1
            monkeypatch.setattr(yes_no_call, "ask", real)

            r = await env.client.post(f"{API}/jobs/{job['id']}/retry")
            assert r.status_code == 200, r.text
            retry = await wait_for_job(env, r.json()["job_id"])
            assert retry["status"] == "completed" and retry["total_items"] == 2
            assert retry["label"].startswith("Retry: ")
            out = await _run_out(env, run_id)
            assert (out["yes"], out["unasked"]) == (3, 2)
    run(scenario())


def test_a_run_already_looking_refuses_another_job_and_a_delete(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 3)
            run_id, _ = await _started(env, ds, pid, trial_size=1)
            async with env.Session() as db:
                db.add(BackgroundJob(job_type="look_for", status="running", dataset_id=ds,
                                     config={"look_for_run_id": run_id}))
                await db.commit()
            assert (await _run_out(env, run_id))["running"] is True
            assert (await env.client.post(f"{API}/look-for/runs/{run_id}/rest")).status_code == 409
            assert (await env.client.delete(f"{API}/look-for/runs/{run_id}")).status_code == 409
    run(scenario())


def test_runs_list_newest_first_and_a_delete_takes_the_answers(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 2)
            first, _ = await _started(env, ds, pid, trial_size=0)
            second, _ = await _started(env, ds, pid, trial_size=0, phrase="a sword")
            r = await env.client.get(f"{API}/look-for/runs", params={"dataset_id": ds})
            assert [x["id"] for x in r.json()] == [second, first]
            assert (await env.client.delete(f"{API}/look-for/runs/{first}")).status_code == 204
            assert await _answers(env, first) == {}
            assert (await env.client.get(f"{API}/look-for/runs/{first}")).status_code == 404
    run(scenario())


def test_deleting_the_dataset_takes_its_runs(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 1)
            run_id, _ = await _started(env, ds, pid, trial_size=0)
            r = await env.client.delete(f"{API}/datasets/{ds}")
            assert r.status_code in (200, 204), r.text
            async with env.Session() as db:
                assert await db.get(LookForRun, run_id) is None
    run(scenario())


# --- The gallery filter and the label ---------------------------------------------------


def test_the_filter_agrees_across_the_grid_the_count_and_the_ids(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 6)
            _answer_no_for(monkeypatch, {0, 4, 5})
            run_id, _ = await _started(env, ds, pid, trial_size=0)
            for answer, expected in (("yes", {ids[1], ids[2], ids[3]}), ("no", {ids[0], ids[4], ids[5]})):
                params = {"dataset_id": ds, "look_for_run": run_id, "look_for_answer": answer}
                grid = (await env.client.get(f"{API}/images/", params={**params, "limit": 100})).json()
                count = (await env.client.get(f"{API}/images/count", params=params)).json()
                id_list = (await env.client.get(f"{API}/images/ids", params=params)).json()
                assert {i["id"] for i in grid} == expected
                assert count == {"count": 3}
                assert set(id_list["ids"]) == expected
            # The answer defaults to yes.
            grid = (await env.client.get(f"{API}/images/", params={"dataset_id": ds, "look_for_run": run_id})).json()
            assert {i["id"] for i in grid} == {ids[1], ids[2], ids[3]}
    run(scenario())


def test_label_matches_creates_the_label_once_and_tags_the_yeses(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 3)
            _answer_no_for(monkeypatch, {1})
            run_id, _ = await _started(env, ds, pid, trial_size=0)
            r = await env.client.post(f"{API}/look-for/runs/{run_id}/label", json={"name": "Red cape"})
            assert r.status_code == 200, r.text
            body = r.json()
            assert (body["created"], body["added"], body["images"], body["name"]) == (True, 2, 2, "Red cape")
            r = await env.client.post(f"{API}/look-for/runs/{run_id}/label", json={"name": "red cape"})
            assert (r.json()["created"], r.json()["added"]) == (False, 0)
            async with env.Session() as db:
                assert len((await db.execute(Label.__table__.select())).all()) == 1
            params = {"dataset_id": ds, "label_filter": json.dumps([body["label_id"]])}
            grid = (await env.client.get(f"{API}/images/", params=params)).json()
            assert {i["id"] for i in grid} == {ids[0], ids[2]}
    run(scenario())


def test_label_matches_refuses_a_run_with_no_yes(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 2)
            _answer_no_for(monkeypatch, {0, 1})
            run_id, _ = await _started(env, ds, pid, trial_size=0)
            r = await env.client.post(f"{API}/look-for/runs/{run_id}/label", json={"name": "x"})
            assert r.status_code == 409
    run(scenario())


def test_the_measured_logodds_are_kept(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 1)
            run_id, _ = await _started(env, ds, pid, trial_size=0)
            async with env.Session() as db:
                row = await db.get(LookForResult, (run_id, ids[0]))
                assert row.answer == "yes" and row.logodds > 0 and row.answered_at is not None
                run_row = await db.get(LookForRun, run_id)
                assert run_row.config == f"{MODEL} · thinking off · 1024px"
                assert math.isfinite(row.logodds)
    run(scenario())


# --- The CLIP text helper ---------------------------------------------------------------


@pytest.mark.parametrize("resident", [False, True])
def test_encode_text_unloads_only_what_it_loaded(monkeypatch, resident):
    from backend.ml import clip_text
    from backend.ml import device as _device
    from backend.ml.model_manager import ModelEntry, model_manager

    entry = ModelEntry(model={"clip": object()}, processor=None, vram_mb=1)
    unloaded = []

    async def load_aesthetic():
        return entry

    async def unload(model_id):
        unloaded.append(model_id)

    async def run_on_gpu(fn, *a, **kw):
        return np.ones(768, dtype=np.float32)

    monkeypatch.setattr(model_manager, "is_loaded", lambda mid: resident)
    monkeypatch.setattr(model_manager, "load_aesthetic", load_aesthetic)
    monkeypatch.setattr(model_manager, "unload", unload)
    monkeypatch.setattr(model_manager, "lease", lambda e: __import__("contextlib").nullcontext(e))
    monkeypatch.setattr(_device, "run_on_gpu", run_on_gpu)
    vec = run(clip_text.encode_text("a red cape"))
    assert vec.shape == (768,)
    assert unloaded == ([] if resident else ["aesthetic"])


def test_two_overlapping_encodes_unload_once_after_the_last(monkeypatch):
    import asyncio
    import contextlib

    from backend.ml import clip_text
    from backend.ml import device as _device
    from backend.ml.model_manager import ModelEntry, model_manager

    entry = ModelEntry(model={"clip": object()}, processor=None, vram_mb=1)
    state = {"loaded": False}
    unloaded = []
    entered = 0
    both_entered = asyncio.Event()
    gate = asyncio.Event()

    async def load_aesthetic():
        state["loaded"] = True
        return entry

    async def unload(model_id):
        unloaded.append(model_id)
        state["loaded"] = False

    async def run_on_gpu(fn, *a, **kw):
        nonlocal entered
        entered += 1
        if entered == 2:
            both_entered.set()
        await gate.wait()
        return np.ones(768, dtype=np.float32)

    monkeypatch.setattr(model_manager, "is_loaded", lambda mid: state["loaded"])
    monkeypatch.setattr(model_manager, "load_aesthetic", load_aesthetic)
    monkeypatch.setattr(model_manager, "unload", unload)
    monkeypatch.setattr(model_manager, "lease", lambda e: contextlib.nullcontext(e))
    monkeypatch.setattr(_device, "run_on_gpu", run_on_gpu)

    async def both():
        a = asyncio.create_task(clip_text.encode_text("a"))
        b = asyncio.create_task(clip_text.encode_text("b"))
        await asyncio.wait_for(both_entered.wait(), timeout=5)
        assert unloaded == []
        gate.set()
        await asyncio.gather(a, b)

    run(both())
    assert unloaded == ["aesthetic"]


def test_clip_text_on_cpu_never_touches_gpu_or_model_manager(monkeypatch):
    from backend.ml import clip_text
    from backend.ml import device as _device
    from backend.ml.model_manager import model_manager

    loads = []
    unloads = []
    devices_seen = []

    def fake_load():
        loads.append(1)
        return {"clip": object()}

    def fake_unload(entry):
        unloads.append(len(entry))
        entry.clear()

    def fake_batch(phrases, model_entry, *, device=None):
        devices_seen.append((list(phrases), device))
        out = np.zeros((len(phrases), 768), dtype=np.float32)
        for i in range(len(phrases)):
            out[i, i % 768] = 1.0
        return out

    async def fail_gpu(*_a, **_kw):
        raise AssertionError("GPU executor must not be called when on_cpu=True")

    monkeypatch.setattr(clip_text, "_load_clip_cpu_sync", fake_load)
    monkeypatch.setattr(clip_text, "_unload_clip_cpu_sync", fake_unload)
    monkeypatch.setattr(clip_text, "_encode_batch_sync", fake_batch)
    monkeypatch.setattr(_device, "run_on_gpu", fail_gpu)
    monkeypatch.setattr(_device, "get_device", lambda: (_ for _ in ()).throw(AssertionError("get_device called")))
    monkeypatch.setattr(model_manager, "is_loaded", lambda _m: (_ for _ in ()).throw(AssertionError("model_manager touched")))

    # Empty phrases short-circuits without loading CPU CLIP
    empty = run(clip_text.encode_texts([], on_cpu=True))
    assert empty.shape == (0, 768)
    assert loads == [] and unloads == []

    # Single text encode
    vec = run(clip_text.encode_text("a red cape", on_cpu=True))
    assert vec.shape == (768,)
    assert loads == [1] and unloads == [1]
    assert devices_seen == [(["a red cape"], "cpu")]

    # Batched with deduplication
    vecs = run(clip_text.encode_texts(["alpha", "beta", "alpha"], on_cpu=True))
    assert vecs.shape == (3, 768)
    assert np.allclose(vecs[0], vecs[2])
    assert not np.allclose(vecs[0], vecs[1])
    assert devices_seen[-1] == (["alpha", "beta"], "cpu")
    assert len(loads) == 2 and len(unloads) == 2


def test_overlapping_cpu_encodes_load_and_unload_once(monkeypatch):
    import asyncio
    import threading

    from backend.ml import clip_text

    loads = []
    unloads = []
    entered = threading.Barrier(2, timeout=5)

    def fake_load():
        loads.append(1)
        return {"clip": object()}

    def fake_unload(entry):
        unloads.append(1)
        entry.clear()

    def fake_batch(phrases, model_entry, *, device=None):
        assert device == "cpu"
        entered.wait()
        return np.ones((len(phrases), 768), dtype=np.float32)

    monkeypatch.setattr(clip_text, "_load_clip_cpu_sync", fake_load)
    monkeypatch.setattr(clip_text, "_unload_clip_cpu_sync", fake_unload)
    monkeypatch.setattr(clip_text, "_encode_batch_sync", fake_batch)

    async def both():
        a = asyncio.create_task(clip_text.encode_text("first", on_cpu=True))
        b = asyncio.create_task(clip_text.encode_text("second", on_cpu=True))
        r1, r2 = await asyncio.gather(a, b)
        assert r1.shape == (768,) and r2.shape == (768,)

    run(both())
    assert loads == [1]
    assert unloads == [1]
    assert clip_text._cpu_in_flight == 0
    assert clip_text._cpu_model is None


def test_clip_text_on_cpu_setting_defaults_and_round_trip(tmp_path):
    from backend.services.threshold_service import DEFAULTS

    assert DEFAULTS["clip_text_on_cpu"] is False

    async def scenario():
        async with api_env(tmp_path) as env:
            r0 = await env.client.get(f"{API}/settings/thresholds")
            assert r0.status_code == 200
            assert r0.json()["clip_text_on_cpu"] is False

            r1 = await env.client.patch(f"{API}/settings/thresholds", json={"clip_text_on_cpu": True})
            assert r1.status_code == 200
            assert r1.json()["clip_text_on_cpu"] is True

            r2 = await env.client.get(f"{API}/settings/thresholds")
            assert r2.json()["clip_text_on_cpu"] is True

            r3 = await env.client.patch(f"{API}/settings/thresholds", json={"clip_text_on_cpu": False})
            assert r3.status_code == 200
            assert r3.json()["clip_text_on_cpu"] is False
    run(scenario())


def test_look_for_forwards_clip_text_on_cpu_setting(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 2)
            async with env.Session() as db:
                (await db.get(Image, ids[0])).clip_embedding = _vec(1, 0)
                await db.commit()
            seen = []

            async def fake_encode(phrase, *, on_cpu=False):
                seen.append((phrase, on_cpu))
                v = np.zeros(768, dtype=np.float32)
                v[0] = 1.0
                return v

            monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
            monkeypatch.setattr(look_for_service, "_encode", fake_encode)
            _answer_no_for(monkeypatch, set())

            await env.client.patch(f"{API}/settings/thresholds", json={"clip_text_on_cpu": True})
            await _started(env, ds, pid, trial_size=1)
            assert seen == [("a red cape", True)]
    run(scenario())


def test_a_question_mark_in_the_phrase_keeps_the_exclusion_in_place():
    assert yes_no_logprobs.look_for_question("a cat? or a dog", "toys") == (
        'Does this image show: "a cat? or a dog"? Do not count toys. Answer with one word, yes or no.')


def test_a_second_job_queued_beside_the_first_asks_nothing_twice(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ = await _dataset(env, 4)
            asked = _answer_no_for(monkeypatch, set())
            run_id, _ = await _started(env, ds, pid, trial_size=1)

            async def never(db, rid):
                return None

            # Both POSTs pass the in-flight check, as a double click can.
            monkeypatch.setattr(look_for_service, "_in_flight", never)
            first = (await env.client.post(f"{API}/look-for/runs/{run_id}/rest")).json()
            second = (await env.client.post(f"{API}/look-for/runs/{run_id}/rest")).json()
            jobs = [await wait_for_job(env, j["job_id"]) for j in (first, second) if j["job_id"]]
            assert sorted(asked) == [0, 1, 2, 3]
            assert sum(j["result_data"]["asked"] for j in jobs) == 3
    run(scenario())


def test_an_image_moved_away_leaves_the_runs_filter(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _dataset(env, 2)
            other, _ = await _dataset(env, 1, name="other")
            run_id, _ = await _started(env, ds, pid, trial_size=0)
            async with env.Session() as db:
                moved = await db.get(Image, ids[0])
                moved.dataset_id, moved.filename = other, "moved.png"
                await db.commit()
            grid = (await env.client.get(f"{API}/images/", params={"dataset_id": other, "look_for_run": run_id})).json()
            assert grid == []
            grid = (await env.client.get(f"{API}/images/", params={"dataset_id": ds, "look_for_run": run_id})).json()
            assert [i["id"] for i in grid] == [ids[1]]
    run(scenario())


def test_the_fake_answers_a_bare_colour_by_the_image(fake_llm, tmp_path):
    """The rule e2e's look-for journey relies on (fake_llm `_colour_answer`)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds = (await env.create_dataset("colours"))["id"]
            red = await upload_image(env, ds, "red.png", png_bytes((220, 20, 20)))
            blue = await upload_image(env, ds, "blue.png", png_bytes((20, 20, 220)))
            run_id, _ = await _started(env, ds, pid, phrase="red", trial_size=0)
            assert await _answers(env, run_id) == {red["id"]: "yes", blue["id"]: "no"}
    run(scenario())
