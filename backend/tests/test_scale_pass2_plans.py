"""Query-plan and scaling-invariant guards for Scale Pass 2 (post-M9 features).

Follows the PM-036 / Decision 15 lesson (`test_image_sort_plan.py`, `test_stats_plan.py`):
functional tests prove results are right, while plan guards prove the queries keep using
the covering indexes, table-order pins, and streaming paths that keep them fast at scale.
"""
import pytest
from sqlalchemy import create_engine, event, func, select, text

import backend.models  # noqa: F401 — register every model on Base
from backend.database import Base
from backend.models import BackgroundJob, ContentGroup, ContentGroupMember, Image, LookForResult
from backend.models.versioning import VersionImageState
from backend.routers.images import _page_ids_query
from backend.schemas.image import ImageListParams
from backend.services import content_groups_service, look_for_service, version_service
from backend.services.dataset_service import STATS_SCAN_INDEX
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.test_image_sort_plan import _plan, _sql


@pytest.fixture()
def conn():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.connect() as c:
        yield c
    engine.dispose()


def test_similar_captions_recent_uses_captioned_at_index(conn):
    stmt = (
        select(Image.id)
        .where(
            Image.dataset_id == "d",
            Image.caption_text != "",
            Image.id != "self",
            Image.captioned_at.isnot(None),
        )
        .order_by(Image.captioned_at.desc(), Image.id.desc())
        .limit(8)
    )
    plan = _plan(conn, stmt)
    assert any("ix_images_dataset_captioned_at" in step for step in plan), plan
    # A full-table sort ("USE TEMP B-TREE FOR ORDER BY") would mean the index was missed;
    # a right-part tie-breaker sort is expected and bounded by LIMIT.
    assert not any(step == "USE TEMP B-TREE FOR ORDER BY" for step in plan), plan


def test_look_for_in_flight_uses_type_status_index(conn):
    stmt = select(func.json_extract(BackgroundJob.config, "$.look_for_run_id")).where(
        BackgroundJob.job_type == look_for_service.JOB_TYPE,
        BackgroundJob.status.in_(look_for_service._ACTIVE),
    )
    plan = _plan(conn, stmt)
    assert any("ix_background_jobs_type_status" in step for step in plan), plan
    assert not any(step.startswith("SCAN background_jobs") for step in plan), plan


def test_look_for_sample_yes_uses_run_answer_rank_index(conn):
    stmt = (
        select(LookForResult.image_id)
        .join(Image, Image.id == LookForResult.image_id)
        .where(
            LookForResult.run_id == "r1",
            LookForResult.answer == "yes",
            Image.dataset_id == "d",
        )
        .order_by(LookForResult.rank)
        .limit(look_for_service.SAMPLE_YES)
    )
    plan = _plan(conn, stmt)
    assert any("ix_look_for_results_run_answer_rank" in step for step in plan), plan
    assert not any("TEMP B-TREE" in step for step in plan), plan


def test_subfolders_count_uses_covering_subfolder_index(conn):
    stmt = (
        select(Image.subfolder, func.count().label("cnt"))
        .where(Image.dataset_id == "d")
        .group_by(Image.subfolder)
        .order_by(Image.subfolder)
    )
    plan = _plan(conn, stmt)
    assert any("COVERING INDEX ix_images_dataset_subfolder" in step for step in plan), plan


def test_style_distribution_count_uses_covering_similarity_index(conn):
    stmt = (
        select(func.count(), func.count(Image.style_similarity_score))
        .select_from(Image)
        .where(Image.dataset_id == "d")
    )
    plan = _plan(conn, stmt)
    assert any("COVERING INDEX ix_images_dataset_similarity" in step for step in plan), plan


def test_caption_tokens_filter_keeps_default_created_at_sort_index(conn):
    """Regression guard: removing `coalesce()` on `caption_tokens_min` made SQLite drop
    `ix_images_dataset_created_at` in favour of a range scan + full TEMP B-TREE sort
    (3.6 ms -> 43 ms at 100k rows)."""
    params = ImageListParams(
        dataset_id="d", sort="created_at", order="desc", page=1, limit=100, caption_tokens_min=20,
    )
    plan = _plan(conn, _page_ids_query(params))
    assert any("ix_images_dataset_created_at" in step for step in plan), plan
    assert not any("TEMP B-TREE" in step for step in plan), plan


def test_content_groups_summary_lite_skips_ends_and_not_exists(tmp_path):
    """`GET /content-groups/?include_examples=false` (used by GalleryPage on mount) skips
    the per-group `_ends()` thumbnail queries, and `_grouping_stats` never runs a
    `NOT EXISTS` dataset scan against `content_group_members`."""
    import numpy as np

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            # Seed 35 images with unit CLIP vectors so Auto regroup succeeds.
            rng = np.random.default_rng(7)
            for i in range(35):
                img = await upload_image(env, ds["id"], f"i{i:02d}.png", png_bytes((i, i, i)))
                vec = rng.standard_normal(768).astype(np.float32)
                vec /= np.linalg.norm(vec)
                async with env.Session() as db:
                    row = await db.get(Image, img["id"])
                    row.clip_embedding = vec.astype(np.float16).tobytes()
                    await db.commit()

            r = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds["id"]})
            assert r.status_code == 200, r.text

            sent_full: list[str] = []
            sent_lite: list[str] = []
            active = sent_full

            def hook(c, cur, stmt, params, ctx, executemany):
                active.append(" ".join(stmt.split()))

            event.listen(env.Session.kw["bind"].sync_engine, "before_cursor_execute", hook)
            try:
                r_full = await env.client.get(f"{API}/content-groups/", params={"dataset_id": ds["id"]})
                assert r_full.status_code == 200
                active = sent_lite
                r_lite = await env.client.get(
                    f"{API}/content-groups/",
                    params={"dataset_id": ds["id"], "include_examples": "false"},
                )
                assert r_lite.status_code == 200
            finally:
                event.remove(env.Session.kw["bind"].sync_engine, "before_cursor_execute", hook)
            return r_full.json(), r_lite.json(), sent_full, sent_lite

    full_body, lite_body, sent_full, sent_lite = run(scenario())
    assert full_body["groups"] and all(g["most_typical"] for g in full_body["groups"])
    assert len(lite_body["groups"]) == len(full_body["groups"])
    assert all(g["most_typical"] == [] and g["least_typical"] == [] for g in lite_body["groups"])
    assert len(sent_lite) < len(sent_full)
    # Neither full nor lite should run a `NOT EXISTS` against `content_group_members`.
    assert not any("NOT (EXISTS" in s and "content_group_members" in s for s in sent_full), sent_full
    assert not any("NOT (EXISTS" in s and "content_group_members" in s for s in sent_lite), sent_lite


def test_live_diff_heavy_json_key_order_is_semantically_unchanged(tmp_path):
    """Streaming heavy-JSON digest comparison must fall back to semantic `json.loads`
    when raw text digests differ only by JSON key order, and still detect real edits."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            img_same = await upload_image(env, ds["id"], "same.png", png_bytes((1, 2, 3)))
            img_diff = await upload_image(env, ds["id"], "diff.png", png_bytes((4, 5, 6)))
            async with env.Session() as db:
                for iid, meta in (
                    (img_same["id"], {"a": 1, "b": {"x": 10, "y": 20}}),
                    (img_diff["id"], {"a": 1, "b": {"x": 10, "y": 20}}),
                ):
                    row = await db.get(Image, iid)
                    row.generation_metadata = meta
                await db.commit()

                ver = await version_service.create_snapshot(db, ds["id"], name="v1", description="")
                ver_id = ver.id

                # Write identical JSON with reversed key order directly to SQLite on `same`,
                # and a real value change on `diff`.
                await db.execute(
                    text("UPDATE images SET generation_metadata = :raw WHERE id = :id"),
                    {"raw": '{"b": {"y": 20, "x": 10}, "a": 1}', "id": img_same["id"]},
                )
                await db.execute(
                    text("UPDATE images SET generation_metadata = :raw WHERE id = :id"),
                    {"raw": '{"a": 2, "b": {"x": 10, "y": 20}}', "id": img_diff["id"]},
                )
                await db.commit()
                diff = await version_service.diff_version_to_live(db, ds["id"], ver_id)
                return diff, img_same["id"], img_diff["id"]

    diff, same_id, diff_id = run(scenario())
    assert diff["summary"] == {"added": 0, "removed": 0, "modified": 1, "unchanged": 1}
    assert [m["image_id"] for m in diff["modified"]] == [diff_id]
    assert diff["modified"][0]["changes"] == {"generation_metadata": {"changed": True}}
