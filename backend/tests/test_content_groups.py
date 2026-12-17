"""Content groups (M12 batch H, H2a): `services/content_grouping.py`'s app entry point,
`services/content_groups_service.py` and `/content-groups`, and the gallery filter.

Rows are seeded straight through the session with planted CLIP vectors: three tight clusters
of 81, 59 and 41 around orthogonal directions, so the count rule's k (3 for 181 vectors)
recovers them exactly. Sizes that 4 does not divide, so the Typical quarters' ceiling runs. No model, no torch.
"""
import math

import numpy as np
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.models import ContentGroup, ContentGroupMember, ContentGrouping, Image
from backend.services import content_grouping
from backend.services.analyst_tools import ToolFilter
from backend.tests.conftest import API, api_env, run

SIZES = (81, 59, 41)
CAPTIONS = (
    "1girl, red hair, smile, portrait",                       # tag-style
    "a knight in armor standing in a dark forest at night",   # prose
    "",                                                        # uncaptioned: "Group 3"
)


def _planted(rng: np.random.Generator, cluster: int) -> bytes:
    v = np.zeros(768, np.float32)
    v[cluster] = 1.0
    v[3:] = rng.normal(0, 0.01, 765)
    v /= np.linalg.norm(v)
    return v.astype(np.float16).tobytes()


async def _seed(env, ds_id: str, sizes=SIZES, *, start=0, seed=7) -> list[list[str]]:
    """`sizes[c]` images per cluster `c`, with that cluster's caption. Returns their ids by
    cluster."""
    rng = np.random.default_rng(seed)
    out: list[list[str]] = []
    n = start
    async with env.Session() as db:
        for c, size in enumerate(sizes):
            ids = []
            for _ in range(size):
                img = Image(dataset_id=ds_id, filename=f"i{n:04d}.png", file_path=f"/nowhere/i{n:04d}.png",
                            caption_text=CAPTIONS[c], clip_embedding=_planted(rng, c))
                db.add(img)
                await db.flush()
                ids.append(img.id)
                n += 1
            out.append(ids)
        await db.commit()
    return out


async def _group(env, ds_id: str) -> dict:
    r = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds_id})
    assert r.status_code == 200, r.text
    return r.json()


async def _summary(env, ds_id: str) -> dict:
    r = await env.client.get(f"{API}/content-groups/", params={"dataset_id": ds_id})
    assert r.status_code == 200, r.text
    return r.json()


async def _filtered(env, ds_id: str, **params) -> tuple[set[str], int, set[str]]:
    params = {"dataset_id": ds_id, **params}
    grid = (await env.client.get(f"{API}/images/", params={**params, "limit": 500})).json()
    count = (await env.client.get(f"{API}/images/count", params=params)).json()["count"]
    ids = (await env.client.get(f"{API}/images/ids", params=params)).json()["ids"]
    return {i["id"] for i in grid}, count, set(ids)


# --- The algorithm's app entry point -----------------------------------------------------


@pytest.mark.parametrize("n,k", [(30, 2), (180, 3), (720, 6), (2880, 12), (100_000, 12)])
def test_k_is_the_count_rule(n, k):
    # Ruling 17: the count rule alone, as H1 judged it.
    assert content_grouping.count_k(n) == k


def test_group_by_count_is_deterministic_and_finds_the_planted_clusters():
    rng = np.random.default_rng(1)
    truth = np.repeat(np.arange(3), SIZES)
    x = np.stack([np.frombuffer(_planted(rng, c), np.float16).astype(np.float32) for c in truth])
    ids = [f"{i:04d}" for i in range(len(x))]
    caps = [CAPTIONS[c] for c in truth]
    # A copy each: `group_by_count` normalises its vectors in place, so a second call on
    # the same array got vectors normalised twice, a few ulps off the first call's. One
    # cosine then rounded to 0.96592 against 0.96593 on the Windows CI runner, and this
    # failed there alone (the manual run of 2026-12-16). The app reads its vectors fresh
    # for every grouping, so only this test ever passed one array twice.
    one = content_grouping.group_by_count(ids, x.copy(), caps)
    assert one == content_grouping.group_by_count(ids, x.copy(), caps)
    assert one["k"] == 3
    assert [g["size"] for g in one["groups"]] == list(SIZES)
    for g, c in zip(one["groups"], range(3)):
        assert {m[0] for m in g["members"]} == {ids[i] for i in np.flatnonzero(truth == c)}
        cos = [m[1] for m in g["members"]]
        assert cos == sorted(cos, reverse=True)  # centre out


# --- Grouping through the route ----------------------------------------------------------


def test_before_grouping_the_summary_has_coverage_and_no_grouping(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds, (5,))
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="nv.png", file_path="/nowhere/nv.png"))
                await db.commit()
            body = await _summary(env, ds)
            assert body["image_total"] == 6 and body["with_vector"] == 5
            assert body["min_vectors"] == 30
            assert body["grouping"] is None and body["changed"] is None and body["groups"] == []
    run(scenario())


def test_too_few_vectors_is_a_409_and_stores_nothing(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds, (29,))
            r = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds})
            assert r.status_code == 409
            assert "29 of 29" in r.json()["detail"] and "Quality" in r.json()["detail"]
            async with env.Session() as db:
                assert (await db.execute(select(func.count(ContentGrouping.id)))).scalar_one() == 0
            missing = await env.client.post(f"{API}/content-groups/", json={"dataset_id": "nope"})
            assert missing.status_code == 404
    run(scenario())


def test_grouping_stores_the_groups_their_names_and_both_ends(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds)
            async with env.Session() as db:  # an image without a vector is left out and counted
                db.add(Image(dataset_id=ds, filename="nv.png", file_path="/nowhere/nv.png", caption_text="x"))
                await db.commit()
            body = await _group(env, ds)
            assert body["image_total"] == 182 and body["with_vector"] == 181
            g = body["grouping"]
            assert g["k"] == 3 and g["image_total"] == 182 and g["vector_count"] == 181
            assert body["changed"] == {"added": 0, "removed": 0, "cleared": 0}
            groups = body["groups"]
            assert [x["index"] for x in groups] == [0, 1, 2]
            assert [x["size"] for x in groups] == list(SIZES) == [x["live_size"] for x in groups]
            assert sum(x["share"] for x in groups) == pytest.approx(1.0, abs=1e-3)
            # Names from the captions: tags, prose words, and none for the uncaptioned group.
            # Every term is in all of a group's captions here, so the tie goes by the term.
            assert (groups[0]["category"], groups[0]["name"]) == ("Tags", "1girl, portrait, red hair")
            assert (groups[1]["category"], groups[1]["name"]) == ("Captions", "armor, dark, forest")
            assert groups[2]["name"] is None and groups[2]["terms"] == []
            assert all(t["group"] == 1.0 and t["rest"] == 0.0 for t in groups[0]["terms"])
            for grp, ids in zip(groups, clusters):
                assert len(grp["most_typical"]) == 12 == len(grp["least_typical"])
                assert set(grp["most_typical"]) | set(grp["least_typical"]) <= set(ids)
                assert not set(grp["most_typical"]) & set(grp["least_typical"])
            async with env.Session() as db:
                members = (await db.execute(
                    select(ContentGroupMember).where(ContentGroupMember.group_id == groups[0]["id"])
                    .order_by(ContentGroupMember.rank))).scalars().all()
            assert [m.image_id for m in members[:12]] == groups[0]["most_typical"]
            assert [m.image_id for m in members[::-1][:12]] == groups[0]["least_typical"]
            assert [m.rank for m in members] == list(range(81))
            ref = await env.client.get(f"{API}/content-groups/groups/{groups[1]['id']}")
            assert ref.status_code == 200
            assert ref.json() == {"id": groups[1]["id"], "dataset_id": ds, "index": 1, "name": groups[1]["name"]}
    run(scenario())


def test_regroup_replaces_the_grouping_and_its_old_filters_match_nothing(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds)
            old = (await _group(env, ds))["groups"][0]["id"]
            new = (await _group(env, ds))["groups"][0]["id"]
            assert new != old
            async with env.Session() as db:
                assert (await db.execute(select(func.count(ContentGrouping.id)))).scalar_one() == 1
                assert (await db.execute(select(func.count(ContentGroup.id)))).scalar_one() == 3
                assert (await db.execute(select(func.count()).select_from(ContentGroupMember))).scalar_one() == 181
            assert await _filtered(env, ds, content_group=old) == (set(), 0, set())
            assert (await env.client.get(f"{API}/content-groups/groups/{old}")).status_code == 404
            grid, count, _ = await _filtered(env, ds, content_group=new)
            assert count == 81 == len(grid)
    run(scenario())


def test_a_failed_regroup_keeps_the_old_grouping(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds, (20, 20))
            await _group(env, ds)
            async with env.Session() as db:  # 39 vectors left after clearing two
                for image_id in clusters[0][:2]:
                    (await db.get(Image, image_id)).clip_embedding = None
                await db.commit()
            assert (await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds})).status_code == 200
            async with env.Session() as db:
                for image_id in clusters[0][2:12]:
                    (await db.get(Image, image_id)).clip_embedding = None
                await db.commit()
            r = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds})
            assert r.status_code == 409
            assert (await _summary(env, ds))["grouping"]["vector_count"] == 38
    run(scenario())


def test_a_regroup_that_fails_mid_insert_keeps_the_old_grouping(tmp_path, monkeypatch):
    # The delete and the inserts are one transaction: a failure after the delete rolls it
    # back. A duplicate member breaks the key partway through the inserts.
    from backend.services import content_groups_service

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds)
            before = await _group(env, ds)
            real = content_groups_service._compute

            def broken(*args):
                out = real(*args)
                out["groups"][1]["members"].append(out["groups"][1]["members"][0])
                return out

            monkeypatch.setattr(content_groups_service, "_compute", broken)
            try:
                r = await env.client.post(f"{API}/content-groups/", json={"dataset_id": ds})
                assert r.status_code == 500
            except IntegrityError:
                pass  # raised through the test client rather than answered
            after = await _summary(env, ds)
            assert after["grouping"]["id"] == before["grouping"]["id"]
            assert [g["id"] for g in after["groups"]] == [g["id"] for g in before["groups"]]
            assert [g["live_size"] for g in after["groups"]] == list(SIZES)
    run(scenario())


def test_a_small_groups_two_ends_overlap(tmp_path):
    # A group of 12 or fewer shows the same images from both ends, in opposite orders.
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds, (20, 10))
            small = (await _group(env, ds))["groups"][1]
            assert small["size"] == 10
            assert small["least_typical"] == small["most_typical"][::-1]
    run(scenario())


# --- What changed since ------------------------------------------------------------------


def test_changed_since_counts_added_removed_and_cleared(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds)
            await _group(env, ds)
            await _seed(env, ds, (1,), start=500)           # added, with a vector
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="nv.png", file_path="/nowhere/nv.png"))  # no vector: not "added"
                await db.delete(await db.get(Image, clusters[0][0]))                          # removed
                (await db.get(Image, clusters[1][0])).clip_embedding = None                   # cleared
                await db.commit()
            body = await _summary(env, ds)
            assert body["changed"] == {"added": 1, "removed": 1, "cleared": 1}
            assert [g["live_size"] for g in body["groups"]] == [80, 59, 41]
            assert [g["size"] for g in body["groups"]] == list(SIZES)
            assert clusters[0][0] not in body["groups"][0]["most_typical"] + body["groups"][0]["least_typical"]
    run(scenario())


# --- The gallery filter ------------------------------------------------------------------


def test_the_filter_agrees_across_the_grid_the_count_and_the_ids(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds)
            groups = (await _group(env, ds))["groups"]
            for grp, ids in zip(groups, clusters):
                grid, count, id_list = await _filtered(env, ds, content_group=grp["id"])
                assert grid == id_list == set(ids) and count == len(ids)
            # The quarters: ceil(size / 4), from the stored ranks; no size here divides by 4.
            for grp in groups:
                async with env.Session() as db:
                    ranked = (await db.execute(
                        select(ContentGroupMember.image_id).where(ContentGroupMember.group_id == grp["id"])
                        .order_by(ContentGroupMember.rank))).scalars().all()
                quarter = math.ceil(grp["size"] / 4)
                for typical, expected in (("most", set(ranked[:quarter])), ("least", set(ranked[-quarter:]))):
                    grid, count, id_list = await _filtered(env, ds, content_group=grp["id"], content_typical=typical)
                    assert grid == id_list == expected and count == quarter
    run(scenario())


def test_the_quarters_stay_put_as_images_go(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds)
            group = (await _group(env, ds))["groups"][0]
            most, _, _ = await _filtered(env, ds, content_group=group["id"], content_typical="most")
            gone = sorted(most)[0]
            async with env.Session() as db:
                await db.delete(await db.get(Image, gone))
                await db.commit()
            after, count, _ = await _filtered(env, ds, content_group=group["id"], content_typical="most")
            assert after == most - {gone} and count == math.ceil(81 / 4) - 1
    run(scenario())


def test_bad_filter_input_is_a_400(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            for params in ({"content_group": "g", "content_typical": "middle"}, {"content_typical": "most"}):
                for path in ("/images/", "/images/count", "/images/ids"):
                    r = await env.client.get(f"{API}{path}", params={"dataset_id": ds, **params})
                    assert r.status_code == 400, (path, params, r.text)
    run(scenario())


def test_an_image_moved_away_leaves_its_group(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            other = (await env.create_dataset("o"))["id"]
            clusters = await _seed(env, ds)
            group = (await _group(env, ds))["groups"][2]
            async with env.Session() as db:
                moved = await db.get(Image, clusters[2][0])
                moved.dataset_id = other
                await db.commit()
            assert await _filtered(env, other, content_group=group["id"]) == (set(), 0, set())
            _, count, _ = await _filtered(env, ds, content_group=group["id"])
            assert count == SIZES[2] - 1
            assert (await _summary(env, ds))["changed"]["removed"] == 1
    run(scenario())


def test_deleting_the_dataset_takes_its_grouping(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds)
            await _group(env, ds)
            r = await env.client.delete(f"{API}/datasets/{ds}")
            assert r.status_code in (200, 204), r.text
            async with env.Session() as db:
                for model in (ContentGrouping, ContentGroup):
                    assert (await db.execute(select(func.count(model.id)))).scalar_one() == 0
                assert (await db.execute(select(func.count()).select_from(ContentGroupMember))).scalar_one() == 0
    run(scenario())


# --- Never the chat ----------------------------------------------------------------------


@pytest.mark.parametrize("extra", [{"content_group": "g"}, {"content_typical": "most"}])
def test_the_chat_may_not_send_a_content_group(extra):
    # Ruling 16: a loose group would read as a fact in the chat.
    with pytest.raises(ValidationError, match="content groups"):
        ToolFilter(**extra)
