"""The caption check's scope (captioning's options plus "answered no") and its preview:
`CaptionCheckScope`, `caption_check._scope_query` and `POST /captioning/check/preview`.
Uses the helpers of `test_caption_check.py`."""
from datetime import timedelta

from backend.database import utcnow
from backend.models import Image
from backend.services import caption_check
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.test_caption_check import (
    _chat,
    _check,
    _config,
    _plant_job,
    _provider,
    _rows,
    _start,
)

NO = "a cat [[fake:no]]"


async def _seed(env, specs):
    """Upload one image per spec dict (caption, subfolder, flags, score) and set its columns."""
    ds = await env.create_dataset("check")
    ids = []
    for n, spec in enumerate(specs):
        img = await upload_image(env, ds["id"], f"i{n}.png", png_bytes((n * 30 % 255, 90, 40)),
                                 subfolder=spec.get("subfolder", ""))
        ids.append(img["id"])
    async with env.Session() as db:
        for image_id, spec in zip(ids, specs):
            row = await db.get(Image, image_id)
            row.caption_text = spec.get("caption", "a caption")
            if "flags" in spec:
                row.quality_flags = spec["flags"]
            if "score" in spec:
                row.aesthetic_score = spec["score"]
        await db.commit()
    return ds["id"], ids


async def _preview(env, ds, **scope) -> dict:
    r = await env.client.post(f"{API}/captioning/check/preview", json={"dataset_id": ds, **scope})
    assert r.status_code == 200, r.text
    return r.json()


async def _total(env, ds, pid, **extra):
    """What a start queues (waited for), or 0 when nothing is in scope."""
    r = await _start(env, ds, pid, **extra)
    assert r.status_code == 200, r.text
    if r.json()["job_id"] is None:
        return 0
    return (await wait_for_job(env, r.json()["job_id"]))["total_items"]


def test_subfolder_is_exact_and_ignored_with_ids(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _seed(env, [{"subfolder": "x"}, {"subfolder": "x/y"}, {"subfolder": ""}])
            assert (await _preview(env, ds, subfolder="x"))["captioned"] == 1
            assert await _total(env, ds, pid, subfolder="x") == 1
            assert (await _rows(env, ids))[0].caption_match_verdict == "yes"
            assert (await _rows(env, ids))[1].caption_match_verdict is None
            # With ids the subfolder is ignored, as captioning ignores it.
            assert (await _preview(env, ds, subfolder="x", image_ids=[ids[2]]))["captioned"] == 1
            assert await _total(env, ds, pid, subfolder="x", image_ids=[ids[1], ids[2]]) == 2
    run(scenario())


def test_exclude_flags_skip_flagged_images_even_with_ids(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _seed(env, [{"flags": {"is_blurry": True}}, {"flags": {"is_blurry": False}}, {}])
            assert (await _preview(env, ds, exclude_flags=["is_blurry"]))["captioned"] == 2
            assert (await _preview(env, ds, exclude_flags=["is_blurry"], image_ids=ids[:2]))["captioned"] == 1
            assert await _total(env, ds, pid, exclude_flags=["is_blurry"], image_ids=ids[:2]) == 1
            assert (await _rows(env, ids))[0].caption_match_verdict is None
            r = await env.client.post(f"{API}/captioning/check/preview",
                                      json={"dataset_id": ds, "exclude_flags": ["nonsense"]})
            assert r.status_code == 422
            r = await _start(env, ds, pid, exclude_flags=["nonsense"])
            assert r.status_code == 422
    run(scenario())


def test_min_aesthetic_score_drops_unscored_and_low_images(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _seed(env, [{"score": 7.0}, {"score": 3.0}, {}])
            assert (await _preview(env, ds, min_aesthetic_score=5))["captioned"] == 1
            assert (await _preview(env, ds, min_aesthetic_score=5, image_ids=ids))["captioned"] == 1
            assert await _total(env, ds, pid, min_aesthetic_score=5, image_ids=ids) == 1
            assert (await _rows(env, ids))[0].caption_match_verdict == "yes"
    run(scenario())


async def _answered(env, ds, pid):
    """Three captions: a current no, a current yes, and a no made stale by a caption edit."""
    ds, ids = await _seed(env, [{"caption": NO}, {"caption": "fine"}, {"caption": NO}])
    await _check(env, ds, pid)
    async with env.Session() as db:
        (await db.get(Image, ids[2])).caption_text = "edited [[fake:no]]"
        await db.commit()
    return ds, ids


def test_answered_no_selects_a_current_no_only(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _answered(env, None, pid)
            assert await _preview(env, ds) == {"captioned": 3, "needs_check": 1, "answered_no": 1}
            job = await _check(env, ds, pid, answered_no=True)
            assert job["total_items"] == 1 and job["config"]["answered_no"] is True
            asked = _chat(fake_llm)
            assert len(asked) == 3 + 1  # the first check's three, then the one current no
    run(scenario())


def test_answered_no_with_recheck_all_is_refused(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ids = await _seed(env, [{}])
            r = await _start(env, ds, pid, answered_no=True, recheck_all=True)
            assert r.status_code == 422
    run(scenario())


def test_answered_no_skips_an_image_that_turned_yes_before_it_was_asked(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _seed(env, [{"caption": NO}, {"caption": NO}])
            await _check(env, ds, pid)
            real = caption_check._run_check

            async def flip_first(job_id, dataset_id, *rest):
                # Between selection and the question: the first image's verdict becomes a yes.
                async with env.Session() as db:
                    (await db.get(Image, ids[0])).caption_match_verdict = "yes"
                    await db.commit()
                await real(job_id, dataset_id, *rest)

            monkeypatch.setattr(caption_check, "_run_check", flip_first)
            before = len(_chat(fake_llm))
            job = await _check(env, ds, pid, answered_no=True)
            assert job["total_items"] == 2
            assert job["result_data"]["skipped"] == 1 and job["result_data"]["checked"] == 1
            assert len(_chat(fake_llm)) - before == 1
    run(scenario())


def test_a_retry_of_a_stopped_answered_no_sets_checked_before(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _seed(env, [{"caption": NO}, {"caption": NO}])
            await _check(env, ds, pid)
            began = utcnow() + timedelta(milliseconds=50)
            import asyncio
            await asyncio.sleep(0.1)
            await _check(env, ds, pid, answered_no=True, image_ids=[ids[0]])  # answered since
            stopped = await _plant_job(env, "cancelled", _config(ds, pid, answered_no=True), started_at=began)
            r = await env.client.post(f"{API}/jobs/{stopped}/retry")
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["config"]["answered_no"] is True
            assert job["config"]["checked_before"].startswith(began.isoformat()[:19])
            assert job["total_items"] == 1  # only the "no" not answered since
    run(scenario())


def test_the_preview_counts_what_each_start_queues(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, ids = await _answered(env, None, pid)
            pv = await _preview(env, ds)
            assert await _total(env, ds, pid, answered_no=True) == pv["answered_no"]
            assert await _total(env, ds, pid) == pv["needs_check"]
            assert await _total(env, ds, pid, recheck_all=True) == pv["captioned"]
    run(scenario())


def test_an_empty_id_list_previews_zeros_and_starts_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env)
            ds, _ids = await _seed(env, [{}, {}])
            assert await _preview(env, ds, image_ids=[]) == {"captioned": 0, "needs_check": 0, "answered_no": 0}
            assert await _total(env, ds, pid, image_ids=[]) == 0
            r = await env.client.post(f"{API}/captioning/check/preview", json={"dataset_id": "nope"})
            assert r.status_code == 404
    run(scenario())
