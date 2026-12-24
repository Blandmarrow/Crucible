"""`GET /images/`'s `sort` param: the allowlist, the coercion, and the two
frame-lineage orderings.

The ordering block reaches `Image` by `getattr`, and `Image` has attributes that
are not columns. `?sort=metadata`, `?sort=dataset` (the relationship) and
`?sort=has_dino_layer_embeddings` (the `@property`) each returned something
SQLAlchemy cannot order by and raised a **500** — the `getattr` default only ever
caught names that do not exist at all. An allowlist plus coercion closes that,
and coercion rather than a 400 is deliberate: `sortIdx` is persisted as an array
index in `gallery-state-${datasetId}`, so a stale one must degrade to a working
gallery rather than break it.

The two lineage sorts need explicit nulls-last handling. The generic branch has
none, so an ASC sort on `source_timestamp_ms` would float every image that never
came from a video to the top of the list — which is most of a typical dataset.

The allowlist is *not* the score-filter set: it is that set plus `nsfw_score`,
which is excluded from filtering (and from the Stats histograms) on purpose but
has always been orderable. `sort_order` sits in neither nulls-last group — its
own branch matches first and ignores `order` by design.

No cv2: lineage is written straight onto the rows. What is under test is the
ordering SQL, not extraction.
"""
from sqlalchemy import select

from backend.models.image import Image
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image


def _names(payload) -> list[str]:
    rows = payload["images"] if isinstance(payload, dict) else payload
    return [r["filename"] for r in rows]


async def _frames(env, dataset_id: str, spec: list[tuple[str, int | None, int | None]]) -> None:
    """Upload each `(name, timestamp_ms, shot_index)`; None means "not a frame"."""
    for i, (name, ts, shot) in enumerate(spec):
        await upload_image(env, dataset_id, name, png_bytes((10 * i + 5, 20, 30)))
    async with env.Session() as db:
        for name, ts, shot in spec:
            row = (await db.execute(
                select(Image).where(Image.dataset_id == dataset_id, Image.filename == name)
            )).scalar_one()
            row.source_timestamp_ms = ts
            row.source_shot_index = shot
        await db.commit()


def test_a_non_column_attribute_no_longer_500s(tmp_path):
    """The regression. All three of these are real attributes on `Image` and none
    is orderable, so each reached SQLAlchemy and blew up server-side."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await upload_image(env, ds["id"], "a.png")
            await upload_image(env, ds["id"], "b.png")

            baseline = _names((await env.client.get(
                f"{API}/images/", params={"dataset_id": ds["id"], "sort": "created_at",
                                          "order": "asc"})).json())

            for bad in ("metadata", "dataset", "has_dino_layer_embeddings"):
                r = await env.client.get(
                    f"{API}/images/",
                    params={"dataset_id": ds["id"], "sort": bad, "order": "asc"},
                )
                assert r.status_code == 200, f"{bad}: {r.status_code} {r.text}"
                assert _names(r.json()) == baseline, bad

    run(scenario())


def test_an_unknown_sort_name_still_falls_back_silently(tmp_path):
    """A stale persisted `sortIdx` must degrade, never 400 — the gallery would be
    unusable until the user found the sort dropdown."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await upload_image(env, ds["id"], "a.png")

            r = await env.client.get(
                f"{API}/images/",
                params={"dataset_id": ds["id"], "sort": "not_a_column_at_all"},
            )
            assert r.status_code == 200, r.text
            assert _names(r.json()) == ["a.png"]

    run(scenario())


def test_video_timeline_sorts_frames_ascending_with_non_frames_last(tmp_path):
    """The "Video timeline" gallery option. Nulls last is the load-bearing half:
    without it every ordinary upload in the dataset sorts ahead of every frame."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _frames(env, ds["id"], [
                ("late.png", 9000, 2),
                ("plain.png", None, None),
                ("early.png", 1000, 0),
                ("mid.png", 5000, 1),
            ])

            r = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "source_timestamp_ms", "order": "asc",
            })
            assert r.status_code == 200, r.text
            assert _names(r.json()) == ["early.png", "mid.png", "late.png", "plain.png"]

    run(scenario())


def test_shot_order_sorts_ascending_with_non_frames_last(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _frames(env, ds["id"], [
                ("c.png", 3000, 5),
                ("plain.png", None, None),
                ("a.png", 1000, 1),
                ("b.png", 2000, 3),
            ])

            r = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "source_shot_index", "order": "asc",
            })
            assert r.status_code == 200, r.text
            assert _names(r.json()) == ["a.png", "b.png", "c.png", "plain.png"]

    run(scenario())


def test_equal_timestamps_break_ties_by_insertion_order(tmp_path):
    """Two frames cut from the same held shot share a timestamp. Without the
    tiebreak their relative order is SQLite's scan order, so the gallery reshuffles
    between two identical requests."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _frames(env, ds["id"], [
                ("first.png", 4000, 1),
                ("second.png", 4000, 1),
                ("third.png", 4000, 1),
            ])

            seen = set()
            for _ in range(3):
                r = await env.client.get(f"{API}/images/", params={
                    "dataset_id": ds["id"], "sort": "source_timestamp_ms", "order": "asc",
                })
                assert r.status_code == 200, r.text
                seen.add(tuple(_names(r.json())))
            assert len(seen) == 1, f"unstable ordering across identical requests: {seen}"
            # Upload order is rowid order, which is the declared tiebreak.
            assert seen.pop() == ("first.png", "second.png", "third.png")

    run(scenario())


def test_nulls_stay_last_when_the_lineage_sort_runs_descending(tmp_path):
    """The UI only offers ascending, but the param is free-form. NULL means "not
    a video frame", which belongs at the end whichever way the frames run —
    a plain `.desc()` would put every non-frame first on most backends."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _frames(env, ds["id"], [
                ("early.png", 1000, 0),
                ("plain.png", None, None),
                ("late.png", 9000, 2),
            ])

            r = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "source_timestamp_ms", "order": "desc",
            })
            assert r.status_code == 200, r.text
            assert _names(r.json()) == ["late.png", "early.png", "plain.png"]

    run(scenario())


async def _column(env, dataset_id: str, column: str, spec: list[tuple[str, object]]) -> None:
    """Upload each `(name, value)` and write `value` into `column` on its row."""
    for i, (name, _value) in enumerate(spec):
        await upload_image(env, dataset_id, name, png_bytes((10 * i + 5, 20, 30)))
    async with env.Session() as db:
        for name, value in spec:
            row = (await db.execute(
                select(Image).where(Image.dataset_id == dataset_id, Image.filename == name)
            )).scalar_one()
            setattr(row, column, value)
        await db.commit()


def test_every_score_column_is_sortable():
    """`_ALLOWED_SORT_FIELDS` is built from `_ALLOWED_SCORE_FIELDS`, which omits
    `nsfw_score` for *filter* reasons — that set also drives the score filters, the
    Stats histograms and `score_filters`, all of which exclude NSFW deliberately.
    Sorting is a separate question, and inheriting the filter set silently removed
    an ordering that worked before the allowlist existed.

    So: the two sets are deliberately different, and this is the structural guard
    that an eleventh score column is orderable even if it is not filterable.
    """
    from backend.services.image_filters import _ALLOWED_SCORE_FIELDS, _ALLOWED_SORT_FIELDS
    from backend.utils import score_columns

    missing = score_columns(Image) - _ALLOWED_SORT_FIELDS
    assert not missing, f"these score columns cannot be sorted on: {sorted(missing)}"
    # The difference is the point, not an accident.
    assert "nsfw_score" not in _ALLOWED_SCORE_FIELDS


def test_nsfw_score_sorts_descending(tmp_path):
    """The regression: `?sort=nsfw_score` was coerced to `created_at`, so the
    dropdown entry silently did nothing."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _column(env, ds["id"], "nsfw_score", [
                ("low.png", 0.1), ("high.png", 0.9), ("mid.png", 0.5),
            ])

            r = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "nsfw_score", "order": "desc",
            })
            assert r.status_code == 200, r.text
            assert _names(r.json()) == ["high.png", "mid.png", "low.png"]

    run(scenario())


def test_custom_order_ignores_the_order_param(tmp_path):
    """`sort=sort_order` is ascending by definition — "custom order, descending"
    is not something the drag-and-drop grid can mean — and its branch matches
    before the nulls-last one, so an entry for it there could never be reached.
    This makes dropping that entry a provable no-op.
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _column(env, ds["id"], "sort_order", [
                ("third.png", 3), ("first.png", 1), ("unplaced.png", None), ("second.png", 2),
            ])

            expected = ["first.png", "second.png", "third.png", "unplaced.png"]
            for order in ("asc", "desc"):
                r = await env.client.get(f"{API}/images/", params={
                    "dataset_id": ds["id"], "sort": "sort_order", "order": order,
                })
                assert r.status_code == 200, r.text
                assert _names(r.json()) == expected, order

    run(scenario())


def test_every_ui_sort_option_is_on_the_allowlist():
    """The structural guard. `SORT_OPTIONS` in
    `frontend/src/constants/galleryOptions.ts` is the client's whole vocabulary;
    a name it offers that the allowlist does not hold is silently coerced to
    `created_at`, so the dropdown entry does nothing at all.
    """
    import re
    from pathlib import Path

    from backend.services.image_filters import _ALLOWED_SORT_FIELDS

    src = (
        Path(__file__).resolve().parent.parent.parent
        / "frontend" / "src" / "constants" / "galleryOptions.ts"
    ).read_text(encoding="utf-8")
    offered = set(re.findall(r'sort:\s*"([a-z_]+)"', src))
    assert offered, "could not parse SORT_OPTIONS — has the file moved?"
    missing = offered - _ALLOWED_SORT_FIELDS
    assert not missing, (
        f"the gallery offers these sorts but the backend allowlist coerces them "
        f"away: {sorted(missing)}"
    )


def test_video_order_groups_by_video_sorts_chronologically_and_puts_non_frames_last(tmp_path):
    """Decision 25 Step 14: `video_order` groups frames per video, sorts chronologically by
    timestamp then shot index then rowid, puts detached frames after live-video frames, and
    keeps non-frames last in both directions, matching `/images/ids`."""
    from backend.models import Video

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("vo")
            async with env.Session() as db:
                v1 = Video(id="00000000-0000-0000-0000-000000000001", dataset_id=ds["id"],
                           filename="ep1.mp4", file_path="videos/ep1.mp4")
                v2 = Video(id="00000000-0000-0000-0000-000000000002", dataset_id=ds["id"],
                           filename="ep2.mp4", file_path="videos/ep2.mp4")
                db.add_all([v1, v2])
                await db.commit()

            # Upload in scrambled order so rowid and filename disagree with video_order.
            spec = [
                ("plain_a.png", None, None, None),
                ("v2_late.png", v2.id, 5000, 2),
                ("v1_tie_s1.png", v1.id, 2000, 1),
                ("detached_early.png", None, 1500, 0),
                ("v1_early.png", v1.id, 1000, 0),
                ("v2_early.png", v2.id, 1000, 0),
                ("v1_tie_s0.png", v1.id, 2000, 0),
                ("plain_b.png", None, None, None),
            ]
            ids_by_name = {}
            for i, (name, _vid, _ts, _shot) in enumerate(spec):
                row = await upload_image(env, ds["id"], name, png_bytes((15 * i + 10, 30, 50)))
                ids_by_name[name] = row["id"]
            async with env.Session() as db:
                for name, vid, ts, shot in spec:
                    img = await db.get(Image, ids_by_name[name])
                    img.source_video_id = vid
                    img.source_timestamp_ms = ts
                    img.source_shot_index = shot
                await db.commit()

            r_asc = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "video_order", "order": "asc",
            })
            assert r_asc.status_code == 200, r_asc.text
            expected_asc = [
                "v1_early.png", "v1_tie_s0.png", "v1_tie_s1.png",
                "v2_early.png", "v2_late.png",
                "detached_early.png",
                "plain_a.png", "plain_b.png",
            ]
            assert _names(r_asc.json()) == expected_asc

            r_desc = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "video_order", "order": "desc",
            })
            assert r_desc.status_code == 200, r_desc.text
            expected_desc = [
                "v2_late.png", "v2_early.png",
                "v1_tie_s1.png", "v1_tie_s0.png", "v1_early.png",
                "detached_early.png",
                "plain_b.png", "plain_a.png",
            ]
            assert _names(r_desc.json()) == expected_desc

            # `/images/ids` agrees row for row in both directions.
            for order, expected in (("asc", expected_asc), ("desc", expected_desc)):
                r_ids = await env.client.get(f"{API}/images/ids", params={
                    "dataset_id": ds["id"], "sort": "video_order", "order": order,
                })
                assert r_ids.status_code == 200, r_ids.text
                assert r_ids.json()["ids"] == [ids_by_name[n] for n in expected], order

    run(scenario())


def test_gallery_keeps_nulls_first_asc_while_nulls_last_puts_unscored_last(tmp_path):
    """Gallery endpoints (`nulls_last=False`) keep SQLite's default NULL placement
    (NULLs first on ascending score sorts), while `_apply_image_ordering(..., nulls_last=True)`
    (used by the analyst) puts NULLs last in both directions."""
    from backend.services.image_filters import _apply_image_ordering

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            await _column(env, ds["id"], "blur_score", [
                ("low.png", 12.0), ("high.png", 40.0), ("unscored.png", None),
            ])

            # Gallery stays unchanged: NULLs first on asc.
            r = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds["id"], "sort": "blur_score", "order": "asc",
            })
            assert r.status_code == 200, r.text
            assert _names(r.json()) == ["unscored.png", "low.png", "high.png"]

            # `nulls_last=True` puts NULLs last in both asc and desc.
            async with env.Session() as db:
                base = select(Image.filename).where(Image.dataset_id == ds["id"])
                asc_names = list((await db.scalars(
                    _apply_image_ordering(base, "blur_score", "asc", nulls_last=True)
                )).all())
                desc_names = list((await db.scalars(
                    _apply_image_ordering(base, "blur_score", "desc", nulls_last=True)
                )).all())
                assert asc_names == ["low.png", "high.png", "unscored.png"]
                assert desc_names == ["high.png", "low.png", "unscored.png"]

    run(scenario())
