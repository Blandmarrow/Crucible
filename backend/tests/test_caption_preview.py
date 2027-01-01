"""`POST /captioning/preview`: its `queued` must equal what `/run` (or `/pipeline`) queues for
the same fields, since all three read one scope builder (`_caption_scope_stmt`).

Torch-free: the provider call is stubbed, as in `test_caption_start_scope.py`.
"""
from backend.models.image import Image
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job

STUB_CAPTION = "a stub caption"

# name, subfolder, caption, aesthetic score, flags
_SPEC = [
    ("a0.png", "", "", None, None),
    ("a1.png", "", "has one", 6.0, None),
    ("a2.png", "x", "", 3.0, {"is_blurry": True}),
    ("a3.png", "x", "has two", 8.0, None),
    ("a4.png", "x", "", 9.0, None),
    ("a5.png", "", "", 7.0, {"is_blurry": True}),
]


async def _seed(env, monkeypatch):
    import backend.ml.openai_compat_captioner as mod

    async def _fake(image_path, **kwargs):
        return STUB_CAPTION

    monkeypatch.setattr(mod, "caption_image", _fake)
    ds = await env.create_dataset("d")
    ids = []
    for i, (name, sub, caption, score, flags) in enumerate(_SPEC):
        img = await upload_image(env, ds["id"], name, png_bytes(color=(i * 30, 10, 10)), subfolder=sub)
        ids.append(img["id"])
        async with env.Session() as db:
            row = await db.get(Image, img["id"])
            row.caption_text = caption
            row.aesthetic_score = score
            if flags:
                row.quality_flags = flags
            await db.commit()
    r = await env.client.post(
        f"{API}/providers/",
        json={"name": "lmstudio", "base_url": "http://127.0.0.1:1234/v1", "default_model": "qwen-vl"},
    )
    assert r.status_code == 201, r.text
    return ds, ids, f"openai_compat:{r.json()['id']}:qwen-vl"


async def _reset(env, ids):
    """A finished job wrote captions; put the seeded ones back before the next case."""
    async with env.Session() as db:
        for image_id, (_n, _s, caption, _sc, _f) in zip(ids, _SPEC):
            (await db.get(Image, image_id)).caption_text = caption
        await db.commit()


async def _preview(env, ds_id, **body):
    r = await env.client.post(f"{API}/captioning/preview", json={"dataset_id": ds_id, **body})
    assert r.status_code == 200, r.text
    return r.json()


async def _run_total(env, ds_id, model, **body):
    r = await env.client.post(f"{API}/captioning/run", json={"dataset_id": ds_id, "model": model, **body})
    assert r.status_code == 200, r.text
    out = r.json()
    if out["job_id"] is None:
        return 0
    job = await wait_for_job(env, out["job_id"])
    assert job["total_items"] == out["total"]
    return job["total_items"]


def test_queued_matches_the_job_run_creates(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, ids, model = await _seed(env, monkeypatch)
            cases = [
                {},  # uncaptioned only
                {"overwrite": True},
                {"delimiter_mode": "append"},
                {"delimiter_mode": "prepend", "overwrite": False},
                {"image_ids": [ids[0], ids[1], ids[3]]},
                {"image_ids": [ids[0], ids[1], ids[3]], "overwrite": True},
                {"image_ids": []},  # widens to the dataset
                {"subfolder": "x"},
                {"subfolder": "x", "overwrite": True},
                {"subfolder": "x", "image_ids": [ids[0]]},  # ids win; subfolder ignored
                {"min_aesthetic_score": 6.0, "overwrite": True},  # unscored are excluded
                {"exclude_flags": ["is_blurry"]},
                {"exclude_flags": ["is_blurry"], "min_aesthetic_score": 5.0, "subfolder": "x"},
            ]
            for body in cases:
                await _reset(env, ids)
                prev = await _preview(env, ds["id"], **body)
                assert prev["queued"] == await _run_total(env, ds["id"], model, **body), body
            # The shapes themselves, not only agreement.
            await _reset(env, ids)
            assert await _preview(env, ds["id"]) == {"images": 6, "uncaptioned": 4, "answered_no": 0, "queued": 4}
            assert (await _preview(env, ds["id"], overwrite=True))["queued"] == 6
            assert (await _preview(env, ds["id"], delimiter_mode="append"))["queued"] == 6
            assert (await _preview(env, ds["id"], subfolder="x")) == {
                "images": 3, "uncaptioned": 2, "answered_no": 0, "queued": 2,
            }
            floor = await _preview(env, ds["id"], min_aesthetic_score=6.0, overwrite=True)
            assert floor == {"images": 4, "uncaptioned": 2, "answered_no": 0, "queued": 4}
            flagged = await _preview(env, ds["id"], exclude_flags=["is_blurry"])
            assert flagged == {"images": 4, "uncaptioned": 2, "answered_no": 0, "queued": 2}
            assert (await _preview(env, ds["id"], image_ids=[]))["images"] == 6

    run(scenario())


def test_pipeline_scope_equals_the_preview(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, ids, model = await _seed(env, monkeypatch)
            # The last case is the page's Selected: ids, overwrite on, the filters still applied.
            for overwrite, mode, sel in (
                (False, "overwrite", None), (False, "append", None), (True, "overwrite", None),
                (True, "overwrite", ids[:3]),
            ):
                await _reset(env, ids)
                prev = await _preview(
                    env, ds["id"], overwrite=overwrite, delimiter_mode=mode, exclude_flags=["is_blurry"],
                    **({"image_ids": sel} if sel else {}),
                )
                r = await env.client.post(f"{API}/captioning/pipeline", json={
                    "dataset_id": ds["id"],
                    "overwrite": overwrite,
                    "exclude_flags": ["is_blurry"],
                    **({"image_ids": sel} if sel else {}),
                    "steps": [{"model": model, "delimiter_mode": mode}, {"model": model}],
                })
                assert r.status_code == 200, r.text
                out = r.json()
                assert out["job_id"] is not None, out
                job = await wait_for_job(env, out["job_id"])
                assert job["total_items"] == prev["queued"] * 2, (overwrite, mode, sel)

    run(scenario())


def test_unknown_dataset_is_404_and_unknown_flag_is_422(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.post(f"{API}/captioning/preview", json={"dataset_id": "nope"})
            assert r.status_code == 404, r.text
            ds = await env.create_dataset("d")
            r = await env.client.post(
                f"{API}/captioning/preview", json={"dataset_id": ds["id"], "exclude_flags": ["bogus"]}
            )
            assert r.status_code == 422, r.text

    run(scenario())


def test_caption_match_no_scope_preview_run_and_pipeline(tmp_path, monkeypatch):
    """`caption_match="no"` targets current caption-check "no" verdicts (excluding stale
    ones) and forces `only_empty=False` so `overwrite=False` never drops captioned rows."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, ids, model = await _seed(env, monkeypatch)
            # ids[1] ("has one", root) = current "no"
            # ids[3] ("has two", subfolder="x") = current "no"
            # ids[0] ("", root) = uncaptioned with stale/bogus verdict (excluded)
            # Give ids[4] a caption with a STALE "no" verdict (must be excluded)
            async with env.Session() as db:
                r1 = await db.get(Image, ids[1])
                r1.caption_match_verdict = "no"
                r1.caption_match_hash = r1.caption_hash
                r3 = await db.get(Image, ids[3])
                r3.caption_match_verdict = "no"
                r3.caption_match_hash = r3.caption_hash
                r4 = await db.get(Image, ids[4])
                r4.caption_text = "changed caption"
                r4.caption_match_verdict = "no"
                r4.caption_match_hash = "0000000000000000"  # stale hash
                await db.commit()

            prev = await _preview(env, ds["id"], caption_match="no", overwrite=False)
            assert prev == {"images": 6, "uncaptioned": 3, "answered_no": 2, "queued": 2}
            # Subfolder narrows answered_no too.
            sub_prev = await _preview(env, ds["id"], subfolder="x", caption_match="no", overwrite=False)
            assert sub_prev == {"images": 3, "uncaptioned": 1, "answered_no": 1, "queued": 1}

            # /run with overwrite=False still queues the 2 current "no" images.
            assert await _run_total(env, ds["id"], model, caption_match="no", overwrite=False) == 2

            # Restore current "no" hashes (the run overwrote captions) and test /pipeline.
            async with env.Session() as db:
                for image_id in (ids[1], ids[3]):
                    row = await db.get(Image, image_id)
                    row.caption_match_verdict = "no"
                    row.caption_match_hash = row.caption_hash
                await db.commit()

            r = await env.client.post(f"{API}/captioning/pipeline", json={
                "dataset_id": ds["id"],
                "overwrite": False,
                "caption_match": "no",
                "steps": [
                    {"model": model, "delimiter_mode": "overwrite"},
                    {"model": model},
                ],
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["total_items"] == 4  # 2 images x 2 steps

    run(scenario())
