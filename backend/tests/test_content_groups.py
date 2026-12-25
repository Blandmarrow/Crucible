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

from backend.models import ContentCustomConfig, ContentGroup, ContentGroupMember, ContentGrouping, Image
from backend.services import content_grouping
from backend.services.analyst_tools import ToolFilter
from backend.tests.conftest import API, api_env, needs_torch, run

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
            assert ref.json() == {
                "id": groups[1]["id"], "dataset_id": ds, "index": 1, "kind": "auto", "name": groups[1]["name"],
            }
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


# --- ToolFilter validation for content groups (Decision 24) ------------------------------


def test_tool_filter_content_group_validation():
    # Valid: by name, by content_group_filter number, and with content_typical.
    assert ToolFilter(content_group="Portraits").content_group == "Portraits"
    assert ToolFilter(content_group_filter=3, content_typical="most").content_group_filter == 3
    # Invalid: content_typical without group, blank content_group, or both keys together.
    with pytest.raises(ValidationError, match="content_typical requires"):
        ToolFilter(content_typical="most")
    with pytest.raises(ValidationError, match="not both"):
        ToolFilter(content_group="Portraits", content_group_filter=3)
    with pytest.raises(ValidationError, match="blank"):
        ToolFilter(content_group="   ")


# --- User-chosen custom content groups (Decision 22) -------------------------------------


def _axis_vec(axis: int) -> np.ndarray:
    v = np.zeros(768, np.float32)
    v[axis] = 1.0
    return v


def test_encode_texts_empty_and_deduplicates(monkeypatch):
    import contextlib

    from backend.ml import clip_text
    from backend.ml import device as _device
    from backend.ml.model_manager import ModelEntry, model_manager

    # Empty input must not touch model_manager at all.
    called = []
    monkeypatch.setattr(model_manager, "load_aesthetic", lambda: called.append("load"))
    empty = run(clip_text.encode_texts([]))
    assert empty.shape == (0, 768) and empty.dtype == np.float32 and called == []

    # Duplicate phrases are encoded once and mapped back in order.
    entry = ModelEntry(model={"clip": object()}, processor=None, vram_mb=1)
    seen_batches = []
    unloaded = []

    async def load_aesthetic():
        return entry

    async def unload(mid):
        unloaded.append(mid)

    async def run_on_gpu(fn, *a, **kw):
        # fn is functools.partial(_encode_batch_sync, unique, model)
        unique = fn.args[0]
        seen_batches.append(list(unique))
        return np.stack([_axis_vec(i) for i in range(len(unique))])

    monkeypatch.setattr(model_manager, "is_loaded", lambda mid: False)
    monkeypatch.setattr(model_manager, "load_aesthetic", load_aesthetic)
    monkeypatch.setattr(model_manager, "unload", unload)
    monkeypatch.setattr(model_manager, "lease", lambda e: contextlib.nullcontext(e))
    monkeypatch.setattr(_device, "run_on_gpu", run_on_gpu)

    out = run(clip_text.encode_texts(["alpha", "beta", "alpha"]))
    assert seen_batches == [["alpha", "beta"]]
    assert out.shape == (3, 768)
    assert np.array_equal(out[0], out[2])
    assert not np.array_equal(out[0], out[1])
    assert unloaded == ["aesthetic"]


def test_custom_example_only_runs_without_clip_text_and_preserves_user_order(tmp_path, monkeypatch):
    from backend.services import look_for_service

    monkeypatch.setattr(look_for_service, "clip_available", lambda: False)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            # Reverse sizes relative to user order so we prove user order beats largest-first.
            clusters = await _seed(env, ds, (6, 14, 10))
            payload = {
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    {"name": "Small First", "phrases": [], "example_image_ids": clusters[0][:2]},
                    {"name": "Big Second", "phrases": [], "example_image_ids": clusters[1][:2]},
                    {"name": "Mid Third", "phrases": [], "example_image_ids": clusters[2][:2]},
                ],
            }
            r = await env.client.post(f"{API}/content-groups/custom", json=payload)
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["grouping"]["mode"] == "custom"
            assert body["grouping"]["strictness"] == "off"
            assert body["has_custom_config"] is True
            groups = body["groups"]
            assert [g["name"] for g in groups] == ["Small First", "Big Second", "Mid Third"]
            assert [g["kind"] for g in groups] == ["custom", "custom", "custom"]
            assert [g["size"] for g in groups] == [6, 14, 10]
            assert [g["index"] for g in groups] == [0, 1, 2]
            for grp, expected_ids in zip(groups, clusters):
                grid, count, _ = await _filtered(env, ds, content_group=grp["id"])
                assert grid == set(expected_ids) and count == len(expected_ids)
    run(scenario())


def test_custom_phrases_name_fallback_blend_and_mixed_modalities(tmp_path, monkeypatch):
    from backend.ml import clip_text
    from backend.services import look_for_service

    monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
    phrase_map = {
        "red hair girl": _axis_vec(0),
        "Fallback Name": _axis_vec(1),
        "dark knight": _axis_vec(2),
    }

    async def fake_encode_texts(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
        return np.stack([phrase_map[p] for p in phrases])

    monkeypatch.setattr(clip_text, "encode_texts", fake_encode_texts)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds, (10, 12, 8))
            r = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    # Blended: explicit phrase + examples
                    {"name": "Blended", "phrases": ["red hair girl"], "example_image_ids": clusters[0][:2]},
                    # Neither phrases nor examples -> falls back to group name as phrase
                    {"name": "Fallback Name", "phrases": [], "example_image_ids": []},
                    # Phrase-only
                    {"name": "Phrase Only", "phrases": ["dark knight"], "example_image_ids": []},
                ],
            })
            assert r.status_code == 200, r.text
            groups = r.json()["groups"]
            assert [g["size"] for g in groups] == [10, 12, 8]
            assert groups[1]["phrases"] == ["Fallback Name"]
            assert groups[0]["example_image_ids"] == clusters[0][:2]
            for grp, expected_ids in zip(groups, clusters):
                grid, count, _ = await _filtered(env, ds, content_group=grp["id"])
                assert grid == set(expected_ids) and count == len(expected_ids)
    run(scenario())


def test_custom_zero_match_group_and_other_pinned_last_lowest_score_first(tmp_path, monkeypatch):
    from backend.ml import clip_text
    from backend.services import look_for_service

    monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
    phrase_map = {
        "axis zero": _axis_vec(0),
        "axis one": _axis_vec(1),
        "axis ninety nine": _axis_vec(99),  # matches nothing
    }

    async def fake_encode_texts(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
        return np.stack([phrase_map[p] for p in phrases])

    monkeypatch.setattr(clip_text, "encode_texts", fake_encode_texts)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            # Cluster 0 -> axis 0, Cluster 1 -> axis 1, Cluster 2 -> axis 2 (orthogonal -> Other!)
            clusters = await _seed(env, ds, (15, 15, 10))
            r = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "balanced",
                "groups": [
                    {"name": "Alpha", "phrases": ["axis zero"], "example_image_ids": []},
                    {"name": "Empty Group", "phrases": ["axis ninety nine"], "example_image_ids": []},
                    {"name": "Beta", "phrases": ["axis one"], "example_image_ids": []},
                ],
            })
            assert r.status_code == 200, r.text
            groups = r.json()["groups"]
            assert [g["name"] for g in groups] == ["Alpha", "Empty Group", "Beta", "Other / Unmatched"]
            assert [g["kind"] for g in groups] == ["custom", "custom", "custom", "other"]
            # Empty group preserved in user order, filterable with 0 rows
            empty_grp = groups[1]
            assert empty_grp["size"] == 0 and empty_grp["live_size"] == 0
            assert empty_grp["most_typical"] == [] and empty_grp["least_typical"] == []
            assert await _filtered(env, ds, content_group=empty_grp["id"]) == (set(), 0, set())

            # Other catches cluster 2 and ranks lowest match score first (rank 0 = clearest Other)
            other_grp = groups[3]
            other_grid, other_count, _ = await _filtered(env, ds, content_group=other_grp["id"])
            assert other_grid == set(clusters[2]) and other_count == 10
            async with env.Session() as db:
                members = (await db.execute(
                    select(ContentGroupMember)
                    .where(ContentGroupMember.group_id == other_grp["id"])
                    .order_by(ContentGroupMember.rank)
                )).scalars().all()
            cosines = [m.cosine for m in members]
            assert cosines == sorted(cosines)  # ascending: lowest best-match first
    run(scenario())


def test_custom_single_group_strictness_rules(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds, (12, 18))
            # 1 group + off must be rejected
            bad = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [{"name": "Only One", "phrases": [], "example_image_ids": clusters[0][:3]}],
            })
            assert bad.status_code in (400, 422)

            # Default strictness for 1 group is "balanced" and splits cluster 0 from cluster 1
            ok = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{"name": "Only One", "phrases": [], "example_image_ids": clusters[0][:3]}],
            })
            assert ok.status_code == 200, ok.text
            body = ok.json()
            assert body["grouping"]["strictness"] == "balanced"
            assert [g["kind"] for g in body["groups"]] == ["custom", "other"]
            assert body["groups"][0]["size"] == 12
            assert body["groups"][1]["size"] == 18
    run(scenario())


def test_custom_config_survives_auto_regroup_and_reports_example_states(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds, (20, 20))
            ex_ok = clusters[0][0]
            ex_cleared = clusters[0][1]
            ex_deleted = clusters[0][2]

            save = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "strict",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": [ex_ok, ex_cleared, ex_deleted]},
                    {"name": "B", "phrases": [], "example_image_ids": [clusters[1][0]]},
                ],
            })
            assert save.status_code == 200, save.text
            assert save.json()["example_states"][ex_ok] == "ok"

            # Switch to Auto regroup: custom config must survive intact
            auto = await _group(env, ds)
            assert auto["grouping"]["mode"] == "auto"
            assert auto["has_custom_config"] is True

            # Mutate example images: delete one, clear another's vector
            async with env.Session() as db:
                await db.delete(await db.get(Image, ex_deleted))
                (await db.get(Image, ex_cleared)).clip_embedding = None
                await db.commit()

            cfg = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert [g["name"] for g in cfg["groups"]] == ["A", "B"]
            assert cfg["strictness"] == "strict"
            assert cfg["example_states"] == {
                ex_ok: "ok",
                ex_cleared: "no_vector",
                ex_deleted: "missing",
                clusters[1][0]: "ok",
            }

            # Re-running custom from saved config skips deleted/vectorless examples cleanly
            custom_again = await env.client.post(f"{API}/content-groups/custom", json={"dataset_id": ds})
            assert custom_again.status_code == 200, custom_again.text
            assert custom_again.json()["groups"][0]["example_image_ids"] == [ex_ok]

            # Deleting dataset cascades ContentCustomConfig
            await env.client.delete(f"{API}/datasets/{ds}")
            async with env.Session() as db:
                assert (await db.execute(select(func.count(ContentCustomConfig.id)))).scalar_one() == 0
    run(scenario())


def test_custom_minimum_one_vector_and_missing_clip_503(tmp_path, monkeypatch):
    from backend.services import look_for_service

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            # 0 vectors -> 409
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="nv.png", file_path="/nowhere/nv.png"))
                await db.commit()
            r0 = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{"name": "Any", "phrases": ["a cat"], "example_image_ids": []}],
            })
            assert r0.status_code == 409

            # 2 vectors -> Custom succeeds (example-only), Auto still 409s
            clusters = await _seed(env, ds, (1, 1))
            monkeypatch.setattr(look_for_service, "clip_available", lambda: False)
            r_phrase = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{"name": "Cat", "phrases": ["a cat"], "example_image_ids": []}],
            })
            assert r_phrase.status_code == 503
            assert "example images" in r_phrase.json()["detail"].lower()
            # The edits were saved before the failing encode, and the error says so;
            # no grouping was written.
            assert "were saved" in r_phrase.json()["detail"]
            saved = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert [g["name"] for g in saved["groups"]] == ["Cat"]
            assert (await _summary(env, ds)).get("grouping") is None

            r_ex = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    {"name": "One", "phrases": [], "example_image_ids": clusters[0]},
                    {"name": "Two", "phrases": [], "example_image_ids": clusters[1]},
                ],
            })
            assert r_ex.status_code == 200, r_ex.text
            assert r_ex.json()["grouping"]["vector_count"] == 2
    run(scenario())


def test_custom_examples_from_another_dataset_are_refused(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("mine"))["id"]
            other = (await env.create_dataset("theirs"))["id"]
            mine = await _seed(env, ds, (3,))
            theirs = await _seed(env, other, (2,), start=100)
            body = {
                "dataset_id": ds,
                "groups": [{"name": "Mixed", "phrases": [], "example_image_ids": mine[0] + theirs[0]}],
            }
            for method in ("put", "post"):
                r = await getattr(env.client, method)(f"{API}/content-groups/custom", json=body)
                assert r.status_code == 400, (method, r.text)
                assert "another dataset" in r.json()["detail"]
            cfg = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert cfg["groups"] == []

            # An id naming no image at all is kept and reported as missing.
            body["groups"][0]["example_image_ids"] = mine[0] + ["no-such-image"]
            r = await env.client.put(f"{API}/content-groups/custom", json=body)
            assert r.status_code == 200, r.text
            assert r.json()["example_states"]["no-such-image"] == "missing"
    run(scenario())


def test_candidates_endpoint_filters_and_paginates(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            await _seed(env, ds, (3,))
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="no_vec.png", original_filename="no_vec.png",
                             file_path="/nowhere/no_vec.png", subfolder="sub"))
                await db.commit()
            r_vec = (await env.client.get(
                f"{API}/content-groups/candidates", params={"dataset_id": ds, "vectors_only": True}
            )).json()
            assert r_vec["total"] == 3 and all(it["has_vector"] for it in r_vec["items"])

            r_all = (await env.client.get(
                f"{API}/content-groups/candidates", params={"dataset_id": ds, "vectors_only": False, "limit": 2}
            )).json()
            assert r_all["total"] == 4 and len(r_all["items"]) == 2

            r_sub = (await env.client.get(
                f"{API}/content-groups/candidates", params={"dataset_id": ds, "vectors_only": False, "subfolder": "sub"}
            )).json()
            assert r_sub["total"] == 1 and r_sub["items"][0]["filename"] == "no_vec.png"
            assert r_sub["items"][0]["has_vector"] is False

            # Searches visible renamed filename and escapes LIKE wildcards (% and _).
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="hero_50%_final.png", original_filename="raw.png",
                             file_path="/nowhere/hero_50%_final.png"))
                db.add(Image(dataset_id=ds, filename="hero_500_final.png", original_filename="raw2.png",
                             file_path="/nowhere/hero_500_final.png"))
                await db.commit()
            r_lit = (await env.client.get(
                f"{API}/content-groups/candidates",
                params={"dataset_id": ds, "vectors_only": False, "search": "50%"},
            )).json()
            assert [it["filename"] for it in r_lit["items"]] == ["hero_50%_final.png"]
    run(scenario())


def test_nan_and_inf_vectors_are_skipped_cleanly(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds, (6, 6))
            nan_vec = np.zeros(768, np.float16)
            nan_vec[0] = np.nan
            inf_vec = np.zeros(768, np.float16)
            inf_vec[1] = np.inf
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="nan.png", file_path="/nowhere/nan.png",
                             clip_embedding=nan_vec.tobytes()))
                db.add(Image(dataset_id=ds, filename="inf.png", file_path="/nowhere/inf.png",
                             clip_embedding=inf_vec.tobytes()))
                await db.commit()
            r = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "balanced",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": clusters[0][:2]},
                    {"name": "B", "phrases": [], "example_image_ids": clusters[1][:2]},
                ],
            })
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["grouping"]["vector_count"] == 12
            assert [g["size"] for g in body["groups"]] == [6, 6]
    run(scenario())


def test_summary_omits_deleted_example_ids(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("c"))["id"]
            clusters = await _seed(env, ds, (6, 6))
            ex_keep, ex_del = clusters[0][0], clusters[0][1]
            r = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": [ex_keep, ex_del]},
                    {"name": "B", "phrases": [], "example_image_ids": [clusters[1][0]]},
                ],
            })
            assert r.status_code == 200, r.text
            async with env.Session() as db:
                await db.delete(await db.get(Image, ex_del))
                await db.commit()
            body = await _summary(env, ds)
            assert body["groups"][0]["example_image_ids"] == [ex_keep]
    run(scenario())


def test_content_group_rank_sort_orders_images_and_ids(tmp_path):
    """`sort=content_group_rank` orders by stored group rank (asc = most typical / clearest
    first, desc = least typical / borderline first) across pages and `/images/ids`, and
    degrades cleanly to `created_at` when `content_group` is absent."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("ranked"))["id"]
            # Build 12 images in cluster 0 with strictly decreasing cosine to axis 0 so
            # every member has a distinct rank, plus 6 images in cluster 1.
            rng = np.random.default_rng(7)
            a_ids: list[str] = []
            async with env.Session() as db:
                for i in range(12):
                    # Increasing noise pushes later images further from axis 0.
                    v = np.zeros(768, np.float32)
                    v[0] = 1.0
                    v[2:] = rng.normal(0.0, 0.01 * (i + 1), size=766).astype(np.float32)
                    v /= np.linalg.norm(v)
                    img = Image(
                        dataset_id=ds,
                        filename=f"a_{i:02d}.png",
                        original_filename=f"a_{i:02d}.png",
                        file_path=f"/nowhere/a_{i:02d}.png",
                        clip_embedding=v.astype(np.float16).tobytes(),
                    )
                    db.add(img)
                    await db.flush()
                    a_ids.append(img.id)
                b_ids: list[str] = []
                for i in range(6):
                    v = np.zeros(768, np.float32)
                    v[1] = 1.0
                    v[2:] = rng.normal(0.0, 0.01 * (i + 1), size=766).astype(np.float32)
                    v /= np.linalg.norm(v)
                    img = Image(
                        dataset_id=ds,
                        filename=f"b_{i:02d}.png",
                        original_filename=f"b_{i:02d}.png",
                        file_path=f"/nowhere/b_{i:02d}.png",
                        clip_embedding=v.astype(np.float16).tobytes(),
                    )
                    db.add(img)
                    await db.flush()
                    b_ids.append(img.id)
                await db.commit()

            r = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    {"name": "Alpha", "phrases": [], "example_image_ids": [a_ids[0]]},
                    {"name": "Beta", "phrases": [], "example_image_ids": [b_ids[0]]},
                ],
            })
            assert r.status_code == 200, r.text
            alpha = r.json()["groups"][0]
            gid = alpha["id"]
            # `most_typical` is all 12 images in exact rank 0..11 order.
            expected_asc = list(alpha["most_typical"])
            expected_desc = list(alpha["least_typical"])
            assert len(expected_asc) == 12
            assert expected_desc == list(reversed(expected_asc))

            # Paged `/images/` and `/images/ids` match exact rank order in both directions.
            for order, expected in (("asc", expected_asc), ("desc", expected_desc)):
                paged: list[str] = []
                for page in (1, 2, 3):
                    resp = await env.client.get(f"{API}/images/", params={
                        "dataset_id": ds,
                        "content_group": gid,
                        "sort": "content_group_rank",
                        "order": order,
                        "page": page,
                        "limit": 5,
                    })
                    assert resp.status_code == 200, resp.text
                    paged.extend(it["id"] for it in resp.json())
                assert paged == expected, (order, paged, expected)

                ids_resp = await env.client.get(f"{API}/images/ids", params={
                    "dataset_id": ds,
                    "content_group": gid,
                    "sort": "content_group_rank",
                    "order": order,
                })
                assert ids_resp.status_code == 200, ids_resp.text
                assert ids_resp.json()["ids"] == expected

            # Combined with `content_typical=least` + `order=desc`: worst 3, worst first.
            least_resp = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds,
                "content_group": gid,
                "content_typical": "least",
                "sort": "content_group_rank",
                "order": "desc",
                "limit": 50,
            })
            assert least_resp.status_code == 200, least_resp.text
            assert [it["id"] for it in least_resp.json()] == expected_desc[:3]

            # Without `content_group`, `sort=content_group_rank` degrades cleanly (200).
            fallback = await env.client.get(f"{API}/images/", params={
                "dataset_id": ds,
                "sort": "content_group_rank",
                "order": "asc",
                "limit": 50,
            })
            assert fallback.status_code == 200, fallback.text
            assert len(fallback.json()) == 18
    run(scenario())


def test_custom_exclude_phrases_push_away_lookalikes_and_persist(tmp_path, monkeypatch):
    """`exclude_phrases` shifts the group prototype away from excluded concepts in one batched
    CLIP encode call, persists on both `content_custom_configs` and `content_groups`, and
    works for both phrase-based and example-only groups."""
    from backend.ml import clip_text
    from backend.services import look_for_service

    monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
    calls: list[list[str]] = []
    phrase_map = {
        "glowing magic": _axis_vec(0),
        "glasses": _axis_vec(1),
    }

    async def fake_encode_texts(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
        calls.append(list(phrases))
        return np.stack([phrase_map[p] for p in phrases])

    monkeypatch.setattr(clip_text, "encode_texts", fake_encode_texts)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("excl"))["id"]
            # Build 4 images:
            # - pure_pos: strong axis 0 (magic only)
            # - mixed: axis 0 + axis 1 (magic + glasses lookalike, slightly higher on axis 0
            #   than pure_pos when unexcluded, but strongly on axis 1)
            # - neg_only: axis 1 (glasses only)
            # - bg: axis 2 (unrelated background)
            v_pure = np.zeros(768, np.float32)
            v_pure[0] = 0.90
            v_pure[2] = 0.4359
            v_pure /= np.linalg.norm(v_pure)

            v_mixed = np.zeros(768, np.float32)
            v_mixed[0] = 0.92
            v_mixed[1] = 0.3919
            v_mixed /= np.linalg.norm(v_mixed)

            v_neg = _axis_vec(1)
            v_bg = _axis_vec(2)

            ids: dict[str, str] = {}
            async with env.Session() as db:
                for label, vec in (("pure", v_pure), ("mixed", v_mixed), ("neg", v_neg), ("bg", v_bg)):
                    img = Image(
                        dataset_id=ds,
                        filename=f"{label}.png",
                        original_filename=f"{label}.png",
                        file_path=f"/nowhere/{label}.png",
                        clip_embedding=vec.astype(np.float16).tobytes(),
                    )
                    db.add(img)
                    await db.flush()
                    ids[label] = img.id
                await db.commit()

            # 1. Without exclude_phrases, `mixed` (0.92 on axis 0) outranks `pure` (0.90).
            r_base = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "loose",
                "groups": [{"name": "Magic", "phrases": ["glowing magic"], "example_image_ids": []}],
            })
            assert r_base.status_code == 200, r_base.text
            assert r_base.json()["groups"][0]["most_typical"][:2] == [ids["mixed"], ids["pure"]]
            assert r_base.json()["groups"][0]["exclude_phrases"] == []

            # 2. With exclude_phrases=["glasses"], `pure` outranks `mixed`, and both phrases
            #    are encoded in a single batched call.
            calls.clear()
            r_excl = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "loose",
                "groups": [{
                    "name": "Magic",
                    "phrases": ["glowing magic"],
                    "exclude_phrases": ["glasses", "glasses"],
                    "example_image_ids": [],
                }],
            })
            assert r_excl.status_code == 200, r_excl.text
            assert calls == [["glowing magic", "glasses"]]
            body = r_excl.json()
            assert body["groups"][0]["exclude_phrases"] == ["glasses"]
            assert body["groups"][0]["most_typical"][:2] == [ids["pure"], ids["mixed"]]

            # Persisted in custom config.
            cfg = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert cfg["groups"][0]["exclude_phrases"] == ["glasses"]

            # 3. Example-only group with exclude_phrases also applies the exclusion.
            calls.clear()
            r_ex_only = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "loose",
                "groups": [{
                    "name": "Magic",
                    "phrases": [],
                    "exclude_phrases": ["glasses"],
                    "example_image_ids": [ids["pure"], ids["mixed"]],
                }],
            })
            assert r_ex_only.status_code == 200, r_ex_only.text
            assert calls == [["glasses"]]
            assert r_ex_only.json()["groups"][0]["exclude_phrases"] == ["glasses"]
            assert r_ex_only.json()["groups"][0]["most_typical"][0] == ids["pure"]
    run(scenario())


def test_custom_exclude_phrases_edge_cases_and_validation(tmp_path, monkeypatch):
    """Covers exclude_phrases boundary/error paths: 503 with saved settings when CLIP is
    absent on an example-only group, schema limits (>20 phrases, >200 chars, whitespace),
    identical positive/exclude vector (`v_pos == v_neg`), single-image dataset (`n == 1`),
    and a blended group combining phrases + examples + exclude_phrases."""
    from backend.ml import clip_text
    from backend.services import look_for_service

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("excl-edge"))["id"]
            clusters = await _seed(env, ds, (4, 4))

            # 1. Schema validation: >20 exclude phrases -> 422; >200 char phrase -> 422;
            #    whitespace-only entries are stripped.
            r_many = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{
                    "name": "TooMany",
                    "phrases": [],
                    "exclude_phrases": [f"neg-{i}" for i in range(21)],
                    "example_image_ids": [],
                }],
            })
            assert r_many.status_code == 422, r_many.text

            r_long = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{
                    "name": "TooLong",
                    "phrases": [],
                    "exclude_phrases": ["x" * 201],
                    "example_image_ids": [],
                }],
            })
            assert r_long.status_code == 422, r_long.text

            r_ws = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{
                    "name": "Clean",
                    "phrases": [],
                    "exclude_phrases": ["  ", "", "  glasses  "],
                    "example_image_ids": [],
                }],
            })
            assert r_ws.status_code == 200, r_ws.text
            assert r_ws.json()["groups"][0]["exclude_phrases"] == ["glasses"]

            # 2. Example-only + exclude_phrases when CLIP is unavailable -> 503 AND settings saved.
            monkeypatch.setattr(look_for_service, "clip_available", lambda: False)
            r_503 = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "balanced",
                "groups": [{
                    "name": "ExOnlyNeg",
                    "phrases": [],
                    "exclude_phrases": ["glasses"],
                    "example_image_ids": clusters[0][:2],
                }],
            })
            assert r_503.status_code == 503, r_503.text
            assert "Your group settings were saved." in r_503.json()["detail"]
            cfg = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert cfg["groups"][0]["name"] == "ExOnlyNeg"
            assert cfg["groups"][0]["exclude_phrases"] == ["glasses"]

            # 3. Identical positive and exclude phrase (`v_pos == v_neg`) + blended group
            #    (`phrases` + `examples` + `exclude_phrases`): stays finite and succeeds.
            monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
            vec_map = {"magic": _axis_vec(0), "other": _axis_vec(1)}

            async def fake_encode(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
                return np.stack([vec_map[p] for p in phrases])

            monkeypatch.setattr(clip_text, "encode_texts", fake_encode)

            r_same = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    {
                        "name": "SameVec",
                        "phrases": ["magic"],
                        "exclude_phrases": ["magic"],
                        "example_image_ids": clusters[0][:2],
                    },
                    {
                        "name": "Blended",
                        "phrases": ["other"],
                        "exclude_phrases": ["magic"],
                        "example_image_ids": clusters[1][:2],
                    },
                ],
            })
            assert r_same.status_code == 200, r_same.text
            assert sum(g["size"] for g in r_same.json()["groups"]) == 8

            # 4. Single-image dataset (`n == 1`) with example-only + exclude_phrases: no NaN.
            ds_one = (await env.create_dataset("one-img"))["id"]
            one_cluster = await _seed(env, ds_one, (1,))
            r_one = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds_one,
                "strictness": "loose",
                "groups": [{
                    "name": "Solo",
                    "phrases": [],
                    "exclude_phrases": ["other"],
                    "example_image_ids": one_cluster[0],
                }],
            })
            assert r_one.status_code == 200, r_one.text
            assert sum(g["size"] for g in r_one.json()["groups"]) == 1
    run(scenario())


# --- Clear / delete, paused groups, and independent CLIP search mode --------------------


def test_clear_endpoint_and_empty_draft_clear_rules(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("clear-ds"))["id"]
            clusters = await _seed(env, ds, (16, 16))

            # Unknown dataset -> 404.
            r_404 = await env.client.delete(f"{API}/content-groups/", params={"dataset_id": "missing"})
            assert r_404.status_code == 404

            # Start with a custom grouping + saved draft.
            r_custom = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "loose",
                "groups": [
                    {"name": "Alpha", "phrases": [], "example_image_ids": clusters[0][:2]},
                    {"name": "Beta", "phrases": [], "example_image_ids": clusters[1][:2]},
                ],
            })
            assert r_custom.status_code == 200, r_custom.text
            assert r_custom.json()["grouping"]["mode"] == "custom"
            assert r_custom.json()["live_grouped"] == 32

            # DELETE without clear_saved drops active grouping but keeps saved custom config.
            r_del = await env.client.delete(f"{API}/content-groups/", params={"dataset_id": ds})
            assert r_del.status_code == 200, r_del.text
            assert r_del.json()["grouping"] is None
            assert r_del.json()["groups"] == []
            assert r_del.json()["live_grouped"] == 0
            assert r_del.json()["has_custom_config"] is True

            cfg = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert [g["name"] for g in cfg["groups"]] == ["Alpha", "Beta"]

            # Re-run from saved config, then PUT groups=[] clears the active custom grouping.
            r_rerun = await env.client.post(f"{API}/content-groups/custom", json={"dataset_id": ds})
            assert r_rerun.status_code == 200, r_rerun.text
            assert r_rerun.json()["grouping"]["mode"] == "custom"

            r_empty = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [],
                "strictness": "loose",
            })
            assert r_empty.status_code == 200, r_empty.text
            s_after_empty = await _summary(env, ds)
            assert s_after_empty["grouping"] is None
            assert s_after_empty["has_custom_config"] is False

            # PUT groups=[] leaves an active Auto grouping untouched.
            r_auto = await _group(env, ds)
            assert r_auto["grouping"]["mode"] == "auto"
            r_save_auto = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{"name": "KeepMe", "phrases": [], "example_image_ids": clusters[0][:1]}],
            })
            assert r_save_auto.status_code == 200
            r_empty_auto = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [],
            })
            assert r_empty_auto.status_code == 200
            s_auto = await _summary(env, ds)
            assert s_auto["grouping"]["mode"] == "auto"
            assert s_auto["has_custom_config"] is False

            # DELETE with clear_saved=true removes both active grouping and saved custom config.
            await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [{"name": "Temp", "phrases": [], "example_image_ids": clusters[0][:1]}],
            })
            r_del_all = await env.client.delete(
                f"{API}/content-groups/", params={"dataset_id": ds, "clear_saved": "true"}
            )
            assert r_del_all.status_code == 200, r_del_all.text
            assert r_del_all.json()["grouping"] is None
            assert r_del_all.json()["has_custom_config"] is False
    run(scenario())


def test_paused_groups_round_trip_and_skip_clip_encoding(tmp_path, monkeypatch):
    from backend.ml import clip_text
    from backend.services import look_for_service

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("paused-ds"))["id"]
            clusters = await _seed(env, ds, (6, 6))

            # All paused inline -> 422.
            r_all_paused = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": clusters[0][:1], "enabled": False},
                ],
            })
            assert r_all_paused.status_code == 422, r_all_paused.text

            # Save all paused as draft -> allowed, then POST without inline groups -> 400.
            r_save_paused = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [
                    {"name": "A", "phrases": ["unused phrase"], "example_image_ids": [], "enabled": False},
                ],
            })
            assert r_save_paused.status_code == 200, r_save_paused.text
            assert r_save_paused.json()["groups"][0]["enabled"] is False

            r_run_paused = await env.client.post(f"{API}/content-groups/custom", json={"dataset_id": ds})
            assert r_run_paused.status_code == 400, r_run_paused.text
            assert "paused" in r_run_paused.json()["detail"].lower()

            # Mixed: paused group has phrases, active group is example-only -> zero CLIP calls.
            monkeypatch.setattr(look_for_service, "clip_available", lambda: False)

            async def fail_encode(_phrases, **_kw):
                raise AssertionError("Paused group must not trigger CLIP text encoding")

            monkeypatch.setattr(clip_text, "encode_texts", fail_encode)

            r_run = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "balanced",
                "groups": [
                    {"name": "ActiveEx", "phrases": [], "example_image_ids": clusters[0][:2], "enabled": True},
                    {"name": "PausedText", "phrases": ["red armor"], "example_image_ids": [], "enabled": False},
                ],
            })
            assert r_run.status_code == 200, r_run.text
            custom_names = [g["name"] for g in r_run.json()["groups"] if g["kind"] == "custom"]
            assert custom_names == ["ActiveEx"]

            # Saved config keeps both groups with their enabled flags.
            cfg = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert [(g["name"], g["enabled"]) for g in cfg["groups"]] == [
                ("ActiveEx", True),
                ("PausedText", False),
            ]

            # Raised cap: saving 25 groups succeeds, 101 groups is rejected (422).
            r_25 = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [
                    {"name": f"G{i}", "phrases": [], "example_image_ids": [], "enabled": i == 0}
                    for i in range(25)
                ],
            })
            assert r_25.status_code == 200, r_25.text
            assert len(r_25.json()["groups"]) == 25

            r_101 = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "groups": [
                    {"name": f"G{i}", "phrases": [], "example_image_ids": [], "enabled": False}
                    for i in range(101)
                ],
            })
            assert r_101.status_code == 422, r_101.text
    run(scenario())


def test_independent_mode_overlap_invariance_stats_and_analyst(tmp_path):
    from backend.models import Dataset
    from backend.services import analyst_breakdown, content_groups_service

    def _vec(values: dict[int, float], rng: np.random.Generator) -> bytes:
        v = np.zeros(768, np.float32)
        for idx, val in values.items():
            v[idx] = val
        v[10:] = rng.normal(0, 0.005, 758)
        v /= np.linalg.norm(v)
        return v.astype(np.float16).tobytes()

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("indep-ds"))["id"]
            rng = np.random.default_rng(42)
            ids_a, ids_b, ids_both, ids_orth = [], [], [], []
            async with env.Session() as db:
                for i in range(6):
                    img = Image(dataset_id=ds, filename=f"a{i}.png", file_path=f"/nowhere/a{i}.png",
                                clip_embedding=_vec({0: 1.0}, rng))
                    db.add(img)
                    await db.flush()
                    ids_a.append(img.id)
                for i in range(6):
                    img = Image(dataset_id=ds, filename=f"b{i}.png", file_path=f"/nowhere/b{i}.png",
                                clip_embedding=_vec({1: 1.0}, rng))
                    db.add(img)
                    await db.flush()
                    ids_b.append(img.id)
                for i in range(2):
                    img = Image(dataset_id=ds, filename=f"ab{i}.png", file_path=f"/nowhere/ab{i}.png",
                                clip_embedding=_vec({0: 1.0, 1: 1.0}, rng))
                    db.add(img)
                    await db.flush()
                    ids_both.append(img.id)
                for i in range(6):
                    img = Image(dataset_id=ds, filename=f"o{i}.png", file_path=f"/nowhere/o{i}.png",
                                clip_embedding=_vec({2: 1.0}, rng))
                    db.add(img)
                    await db.flush()
                    ids_orth.append(img.id)
                await db.commit()

            # strictness="off" is rejected in independent mode (inline 422 and save 422).
            r_off_run = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "independent": True,
                "strictness": "off",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": ids_a[:2]},
                    {"name": "B", "phrases": [], "example_image_ids": ids_b[:2]},
                ],
            })
            assert r_off_run.status_code == 422, r_off_run.text
            r_off_save = await env.client.put(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "independent": True,
                "strictness": "off",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": ids_a[:2]},
                    {"name": "B", "phrases": [], "example_image_ids": ids_b[:2]},
                ],
            })
            assert r_off_save.status_code == 422, r_off_save.text

            # Independence invariant: Group A alone produces exact same members & scores as A + B.
            r_solo = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "independent": True,
                "strictness": "loose",
                "groups": [{"name": "A", "phrases": [], "example_image_ids": ids_a[:2]}],
            })
            assert r_solo.status_code == 200, r_solo.text
            solo_a_id = next(g["id"] for g in r_solo.json()["groups"] if g["name"] == "A")
            async with env.Session() as db:
                solo_members = (await db.execute(
                    select(ContentGroupMember.image_id, ContentGroupMember.cosine)
                    .where(ContentGroupMember.group_id == solo_a_id)
                    .order_by(ContentGroupMember.rank)
                )).all()

            r_both = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "independent": True,
                "strictness": "loose",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": ids_a[:2]},
                    {"name": "B", "phrases": [], "example_image_ids": ids_b[:2]},
                ],
            })
            assert r_both.status_code == 200, r_both.text
            body = r_both.json()
            assert body["grouping"]["independent"] is True
            assert body["live_grouped"] == 20  # 20 unique images, NOT sum of overlapping sizes.

            by_name = {g["name"]: g for g in body["groups"]}
            assert by_name["A"]["id"] != solo_a_id
            async with env.Session() as db:
                both_a_members = (await db.execute(
                    select(ContentGroupMember.image_id, ContentGroupMember.cosine)
                    .where(ContentGroupMember.group_id == by_name["A"]["id"])
                    .order_by(ContentGroupMember.rank)
                )).all()
            assert [img_id for img_id, _ in both_a_members] == [img_id for img_id, _ in solo_members]
            # 1-column GEMV (solo) vs 2-column GEMM (A+B) can differ by 1 float32 ULP, which
            # flips a score sitting on a 5-decimal rounding midpoint (1.357015 -> .01 vs .02).
            assert [cos for _, cos in both_a_members] == pytest.approx(
                [cos for _, cos in solo_members], abs=1e-5,
            )

            # Overlapping images land in BOTH A and B; orthogonal images land in Other / Unmatched.
            set_a, _, _ = await _filtered(env, ds, content_group=by_name["A"]["id"])
            set_b, _, _ = await _filtered(env, ds, content_group=by_name["B"]["id"])
            set_o, _, _ = await _filtered(env, ds, content_group=by_name["Other / Unmatched"]["id"])
            assert set(ids_both) <= set_a
            assert set(ids_both) <= set_b
            assert set(ids_orth) == set_o

            # Shares divide by unique live_grouped (20), not the sum of sizes.
            assert math.isclose(by_name["A"]["share"], by_name["A"]["live_size"] / 20, abs_tol=1e-3)

            # Deleting one overlapping image increments changed.removed by 1 (not 2).
            async with env.Session() as db:
                await db.delete(await db.get(Image, ids_both[0]))
                await db.commit()
            s_after_del = await _summary(env, ds)
            assert s_after_del["live_grouped"] == 19
            assert s_after_del["changed"]["removed"] == 1
            assert s_after_del["changed"]["added"] == 0
            assert s_after_del["changed"]["cleared"] == 0

            # Analyst summary & breakdown report independent mode without double-counting.
            async with env.Session() as db:
                ds_obj = await db.get(Dataset, ds)
                an_info = await content_groups_service.summary_for_analyst(db, ds)
                assert an_info["grouping"].independent is True
                items = await analyst_breakdown.breakdown(db, ds_obj, "content", limit=1)
                texts = " ".join(it.text for it in items)
                assert "independent" in texts.lower()
                assert "Match cutoff: loose" in texts
                assert "more content groups." in texts
                assert any(it.label_category == "identity" for it in items)

            # Overlapping image pixel-edited (vector cleared) -> changed.cleared == 1 (not 2).
            async with env.Session() as db:
                img_clear = await db.get(Image, ids_both[1])
                img_clear.clip_embedding = None
                await db.commit()
            s_cleared = await _summary(env, ds)
            assert s_cleared["live_grouped"] == 19
            assert s_cleared["changed"]["cleared"] == 1
            assert s_cleared["changed"]["removed"] == 1
            assert s_cleared["changed"]["added"] == 0

            # Add one new vector image -> changed.added == 1.
            async with env.Session() as db:
                db.add(Image(dataset_id=ds, filename="new_vec.png", file_path="/nowhere/new_vec.png",
                             clip_embedding=_vec({0: 1.0}, rng)))
                await db.commit()
            s_added = await _summary(env, ds)
            assert s_added["changed"]["added"] == 1

            # Move one overlapping image to another dataset -> removed increments by 1 (not 2).
            other_ds = (await env.create_dataset("indep-other"))["id"]
            async with env.Session() as db:
                moved = await db.get(Image, ids_both[1])
                moved.dataset_id = other_ds
                await db.commit()
            s_moved = await _summary(env, ds)
            assert s_moved["live_grouped"] == 18
            assert s_moved["changed"]["removed"] == 2
            assert s_moved["changed"]["cleared"] == 0

            # Service-level 400 checks for strictness="off" vs saved independent=True.
            r_off_saved_ind = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "off",
                "groups": [
                    {"name": "A", "phrases": [], "example_image_ids": ids_a[:2]},
                    {"name": "B", "phrases": [], "example_image_ids": ids_b[:2]},
                ],
            })
            assert r_off_saved_ind.status_code == 400, r_off_saved_ind.text

            # Legacy JSON lacking "enabled" defaults cleanly to True.
            async with env.Session() as db:
                cfg = (await db.execute(
                    select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == ds)
                )).scalar_one()
                cfg.groups = [{"name": "Legacy", "phrases": [], "example_image_ids": ids_a[:1]}]
                cfg.strictness = "off"
                cfg.independent = False
                await db.commit()
            cfg_out = (await env.client.get(f"{API}/content-groups/custom", params={"dataset_id": ds})).json()
            assert cfg_out["groups"][0]["enabled"] is True

            # Switching saved strictness="off" config to independent=True without strictness -> 400.
            async with env.Session() as db:
                cfg = (await db.execute(
                    select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == ds)
                )).scalar_one()
                cfg.groups = [
                    {"name": "A", "phrases": [], "example_image_ids": ids_a[:1]},
                    {"name": "B", "phrases": [], "example_image_ids": ids_b[:1]},
                ]
                cfg.strictness = "off"
                cfg.independent = False
                await db.commit()
            r_ind_vs_off = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "independent": True,
            })
            assert r_ind_vs_off.status_code == 400, r_ind_vs_off.text

            # Single-image and identical-vector independent runs stay finite with no NaN.
            ds_tiny = (await env.create_dataset("indep-tiny"))["id"]
            tiny_ids = await _seed(env, ds_tiny, (1,))
            r_tiny = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds_tiny,
                "independent": True,
                "strictness": "loose",
                "groups": [{"name": "Solo", "phrases": [], "example_image_ids": tiny_ids[0]}],
            })
            assert r_tiny.status_code == 200, r_tiny.text
            assert r_tiny.json()["live_grouped"] == 1
            assert not any(g["kind"] == "other" for g in r_tiny.json()["groups"])  # all matched
    run(scenario())


def test_group_custom_external_example_vecs_and_regroup_cpu_setting(tmp_path, monkeypatch):
    """External `example_vecs` shape the prototype without entering candidate `ids` (used by
    `search_visual` with `filter_number`), and `regroup_custom` forwards `clip_text_on_cpu`."""
    from backend.ml import clip_text
    from backend.services import content_grouping, look_for_service

    # Pure-numpy check: 3 candidates on axes 0, 1, 2; external example "ext-0" on axis 0.
    ids = ["c0", "c1", "c2"]
    x = np.stack([_axis_vec(0), _axis_vec(1), _axis_vec(2)])
    res = content_grouping.group_custom(
        ids,
        x.copy(),
        [{"name": "Search", "phrases": [], "exclude_phrases": [], "example_image_ids": ["ext-0"]}],
        {},
        "balanced",
        independent=True,
        example_vecs={"ext-0": _axis_vec(0)},
    )
    members = res["groups"][0]["members"]
    assert [m[0] for m in members] == ["c0"]
    assert all(m[0] != "ext-0" for g in res["groups"] for m in g["members"])

    # Service check: regroup_custom reads ThresholdSettings.clip_text_on_cpu and forwards on_cpu=True.
    seen_on_cpu: list[bool] = []

    async def fake_encode(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
        seen_on_cpu.append(on_cpu)
        return np.stack([_axis_vec(0) for _ in phrases])

    monkeypatch.setattr(look_for_service, "clip_available", lambda: True)
    monkeypatch.setattr(clip_text, "encode_texts", fake_encode)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("cpu-flag"))["id"]
            await _seed(env, ds, (4, 4, 4))
            await env.client.patch(f"{API}/settings/thresholds", json={"clip_text_on_cpu": True})
            r = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds,
                "strictness": "balanced",
                "groups": [{"name": "Alpha", "phrases": ["red"], "example_image_ids": []}],
            })
            assert r.status_code == 200, r.text
            assert seen_on_cpu == [True]

    run(scenario())


# --- Step 15b: phrase cache, meta-device CLIP build, one-pass stats, bulk write ----------


def test_clip_text_phrase_cache_hits_partial_device_separation_and_lru(monkeypatch):
    """Cached phrases skip model load, partial misses encode only missing phrases, GPU and
    CPU caches stay separate, LRU evicts past `PHRASE_CACHE_MAX`, and returned vectors are
    writable copies that cannot mutate cached entries."""
    import contextlib

    from backend.ml import clip_text
    from backend.ml import device as _device
    from backend.ml.model_manager import ModelEntry, model_manager

    monkeypatch.setattr(clip_text, "PHRASE_CACHE_MAX", 3)
    gpu_loads = 0
    gpu_unloads = 0
    gpu_batches: list[list[str]] = []
    cpu_loads = 0
    cpu_unloads = 0
    cpu_batches: list[list[str]] = []
    entry = ModelEntry(model={"clip": object()}, processor=None, vram_mb=1)

    async def load_aesthetic():
        nonlocal gpu_loads
        gpu_loads += 1
        return entry

    async def unload(_mid):
        nonlocal gpu_unloads
        gpu_unloads += 1

    async def run_on_gpu(fn, *a, **kw):
        # fn is functools.partial(_encode_batch_sync, missing, model) or _encode_sync
        if fn.func is clip_text._encode_batch_sync:
            missing = list(fn.args[0])
            gpu_batches.append(missing)
            return np.stack([_axis_vec(hash(("gpu", p)) % 100) for p in missing])
        p = fn.args[0]
        gpu_batches.append([p])
        return _axis_vec(hash(("gpu", p)) % 100)

    def load_cpu():
        nonlocal cpu_loads
        cpu_loads += 1
        return {"clip": object()}

    def unload_cpu(_entry):
        nonlocal cpu_unloads
        cpu_unloads += 1

    def encode_batch_cpu(phrases, _model_entry, *, device=None):
        assert device == "cpu"
        cpu_batches.append(list(phrases))
        # Deliberately distinct axis from GPU so cross-contamination fails loudly.
        return np.stack([_axis_vec(200 + (hash(("cpu", p)) % 100)) for p in phrases])

    monkeypatch.setattr(_device, "get_device", lambda: "cuda")
    monkeypatch.setattr(model_manager, "is_loaded", lambda _m: False)
    monkeypatch.setattr(model_manager, "load_aesthetic", load_aesthetic)
    monkeypatch.setattr(model_manager, "unload", unload)
    monkeypatch.setattr(model_manager, "lease", lambda e: contextlib.nullcontext(e))
    monkeypatch.setattr(_device, "run_on_gpu", run_on_gpu)
    monkeypatch.setattr(clip_text, "_load_clip_cpu_sync", load_cpu)
    monkeypatch.setattr(clip_text, "_unload_clip_cpu_sync", unload_cpu)
    monkeypatch.setattr(clip_text, "_encode_batch_sync", encode_batch_cpu)

    # 1. Cold GPU batch encodes both phrases and unloads CLIP.
    v1 = run(clip_text.encode_texts(["a", "b"], on_cpu=False))
    assert gpu_loads == 1 and gpu_unloads == 1
    assert gpu_batches == [["a", "b"]]

    # 2. Full hit loads no model and returns identical values; mutating output never mutates cache.
    v1_copy = v1.copy()
    v1[:] = 999.0
    v2 = run(clip_text.encode_texts(["b", "a", "b"], on_cpu=False))
    assert gpu_loads == 1 and gpu_unloads == 1
    assert np.array_equal(v2[0], v1_copy[1])
    assert np.array_equal(v2[1], v1_copy[0])
    assert np.array_equal(v2[2], v1_copy[1])

    # 3. Partial hit encodes only the new phrase ("c"), keeping CLIP unloaded afterward.
    v3 = run(clip_text.encode_texts(["a", "c"], on_cpu=False))
    assert gpu_loads == 2 and gpu_unloads == 2
    assert gpu_batches == [["a", "b"], ["c"]]
    assert np.array_equal(v3[0], v1_copy[0])

    # 4. Device separation: same phrase "a" on CPU misses the GPU entry and returns CPU's vector.
    # Cache max is 3: inserting ("cpu", "a") evicts oldest ("cuda", "b") since "a" was just touched.
    v_cpu = run(clip_text.encode_text("a", on_cpu=True))
    assert cpu_loads == 1 and cpu_unloads == 1
    assert cpu_batches == [["a"]]
    assert not np.array_equal(v_cpu, v1_copy[0])

    # 5. Second CPU hit for "a" loads nothing; ("cuda", "b") was evicted by LRU so it re-encodes.
    v_cpu2 = run(clip_text.encode_texts(["a"], on_cpu=True))[0]
    assert cpu_loads == 1 and np.array_equal(v_cpu2, v_cpu)
    run(clip_text.encode_text("b", on_cpu=False))
    assert gpu_loads == 3 and gpu_batches[-1] == ["b"]


def test_grouping_stats_matches_sql_truth_across_mutations(tmp_path, monkeypatch):
    """One-pass `_grouping_stats` matches direct SQL counts in both Linked and Independent
    modes with simultaneous added (with/without vector), deleted, moved, cleared, and
    wrong-length vector mutations, including 0-match groups."""
    from backend.ml import clip_text
    from backend.services import content_groups_service, look_for_service

    # Force small chunk size so multi-chunk covering-index reads are exercised too.
    monkeypatch.setattr(content_groups_service, "_STATS_GROUP_CHUNK", 2)
    monkeypatch.setattr(look_for_service, "clip_available", lambda: True)

    async def fake_encode(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
        mapping = {"alpha": _axis_vec(0), "beta": _axis_vec(1), "ghost": _axis_vec(50)}
        return np.stack([mapping[p] for p in phrases])

    monkeypatch.setattr(clip_text, "encode_texts", fake_encode)

    async def scenario():
        async with api_env(tmp_path) as env:
            for independent in (False, True):
                other_ds = (await env.create_dataset(f"other-{independent}"))["id"]
                ds = (await env.create_dataset(f"parity-{independent}"))["id"]
                clusters = await _seed(env, ds, (6, 6, 4))
                specs = [
                    {"name": "Alpha", "phrases": ["alpha"], "example_image_ids": []},
                    {"name": "Beta", "phrases": ["beta"], "example_image_ids": []},
                    {"name": "Ghost", "phrases": ["ghost"], "example_image_ids": []},  # 0 matches
                ]
                r = await env.client.post(f"{API}/content-groups/custom", json={
                    "dataset_id": ds,
                    "independent": independent,
                    "strictness": "loose",
                    "groups": specs,
                })
                assert r.status_code == 200, r.text

                # Apply every mutation class at once:
                # - 1 added with valid vector
                # - 1 added without vector
                # - 1 deleted from cluster 0
                # - 1 moved to another dataset from cluster 1
                # - 1 vector cleared to NULL in cluster 0
                # - 1 vector corrupted (wrong byte length) in cluster 1
                await _seed(env, ds, (1,), start=900)
                async with env.Session() as db:
                    db.add(Image(dataset_id=ds, filename="novec.png", file_path="/nowhere/novec.png"))
                    await db.delete(await db.get(Image, clusters[0][0]))
                    (await db.get(Image, clusters[1][0])).dataset_id = other_ds
                    (await db.get(Image, clusters[0][1])).clip_embedding = None
                    (await db.get(Image, clusters[1][1])).clip_embedding = b"short"
                    await db.commit()

                body = await _summary(env, ds)
                assert body["image_total"] == 16  # 16 - 2 + 2
                assert body["with_vector"] == 13  # 16 - 2 - 2 + 1
                assert body["changed"] == {"added": 1, "removed": 2, "cleared": 2}
                assert body["live_grouped"] == 14

                # Verify each group's live_size against direct SQL truth.
                async with env.Session() as db:
                    for g in body["groups"]:
                        truth = (await db.execute(
                            select(func.count(ContentGroupMember.image_id))
                            .join(Image, Image.id == ContentGroupMember.image_id)
                            .where(ContentGroupMember.group_id == g["id"], Image.dataset_id == ds)
                        )).scalar_one()
                        assert g["live_size"] == truth, (independent, g["name"])

    run(scenario())


def test_independent_regroup_failure_mid_insert_rolls_back_atomically(tmp_path, monkeypatch):
    """Driver-level `executemany` in `_write_grouping` stays inside the session's single
    transaction: a duplicate-key failure midway rolls back the delete and preserves the
    previous Independent grouping."""
    from backend.services import content_groups_service

    monkeypatch.setattr(content_groups_service, "_INSERT_ROWS", 3)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("atomic-ind"))["id"]
            clusters = await _seed(env, ds, (5, 5))
            specs = [
                {"name": "A", "phrases": [], "example_image_ids": clusters[0][:1]},
                {"name": "B", "phrases": [], "example_image_ids": clusters[1][:1]},
            ]
            r0 = await env.client.post(f"{API}/content-groups/custom", json={
                "dataset_id": ds, "independent": True, "strictness": "balanced", "groups": specs,
            })
            assert r0.status_code == 200, r0.text
            before = r0.json()

            real = content_groups_service._compute_custom

            def broken(*args, **kwargs):
                out = real(*args, **kwargs)
                # Duplicate an existing member inside group 1 so chunked executemany hits PK error.
                out["groups"][1]["members"].append(out["groups"][1]["members"][0])
                return out

            monkeypatch.setattr(content_groups_service, "_compute_custom", broken)
            try:
                r1 = await env.client.post(f"{API}/content-groups/custom", json={
                    "dataset_id": ds, "independent": True, "strictness": "balanced", "groups": specs,
                })
                assert r1.status_code == 500
            except IntegrityError:
                pass
            after = await _summary(env, ds)
            assert after["grouping"]["id"] == before["grouping"]["id"]
            assert [g["live_size"] for g in after["groups"]] == [g["live_size"] for g in before["groups"]]

    run(scenario())


@needs_torch
def test_assert_no_meta_tensors_fails_loudly():
    """The meta-device CLIP build guard raises loudly if any parameter or buffer was not loaded."""
    from types import SimpleNamespace

    from backend.ml.aesthetic_scorer import _assert_no_meta_tensors

    cpu_t = SimpleNamespace(device=SimpleNamespace(type="cpu"))
    meta_t = SimpleNamespace(device=SimpleNamespace(type="meta"))

    ok_model = SimpleNamespace(
        named_parameters=lambda: [("w", cpu_t)],
        named_buffers=lambda: [("attn_mask", cpu_t)],
    )
    _assert_no_meta_tensors(ok_model)

    bad_param = SimpleNamespace(
        named_parameters=lambda: [("w", cpu_t), ("unloaded_w", meta_t)],
        named_buffers=lambda: [("attn_mask", cpu_t)],
    )
    with pytest.raises(RuntimeError, match="unloaded_w"):
        _assert_no_meta_tensors(bad_param)

    bad_buf = SimpleNamespace(
        named_parameters=lambda: [("w", cpu_t)],
        named_buffers=lambda: [("extra_buf", meta_t)],
    )
    with pytest.raises(RuntimeError, match="extra_buf"):
        _assert_no_meta_tensors(bad_buf)


def test_clip_text_resolves_device_off_event_loop(monkeypatch):
    """`encode_text`/`encode_texts` resolve `_device.get_device` off the event loop (on the
    GPU thread) so a cold `import torch` never freezes HTTP requests or SSE streams, keep the
    torch-free `ImportError` fallback, and skip device lookup when `on_cpu=True`."""
    import contextlib
    import threading

    from backend.ml import clip_text
    from backend.ml import device as _device
    from backend.ml.model_manager import ModelEntry, model_manager

    seen_threads: list[tuple[int, str]] = []
    loop_tid: int | None = None

    def fake_get_device() -> str:
        t = threading.current_thread()
        seen_threads.append((t.ident, t.name))
        return "cuda"

    entry = ModelEntry(model={"clip": object()}, processor=None, vram_mb=1)

    async def load_aesthetic():
        return entry

    async def unload(_mid):
        pass

    async def run_on_gpu(fn, *a, **kw):
        if fn.func is clip_text._encode_batch_sync:
            return np.stack([_axis_vec(i) for i in range(len(fn.args[0]))])
        return _axis_vec(0)

    monkeypatch.setattr(_device, "_DEVICE", None)
    monkeypatch.setattr(_device, "get_device", fake_get_device)
    monkeypatch.setattr(model_manager, "is_loaded", lambda _m: False)
    monkeypatch.setattr(model_manager, "load_aesthetic", load_aesthetic)
    monkeypatch.setattr(model_manager, "unload", unload)
    monkeypatch.setattr(model_manager, "lease", lambda e: contextlib.nullcontext(e))
    monkeypatch.setattr(_device, "run_on_gpu", run_on_gpu)

    async def scenario():
        nonlocal loop_tid
        loop_tid = threading.get_ident()
        await clip_text.encode_texts(["alpha"], on_cpu=False)
        await clip_text.encode_text("beta", on_cpu=False)

    run(scenario())
    assert len(seen_threads) == 2
    for tid, name in seen_threads:
        assert tid != loop_tid
        assert name.startswith("crucible-gpu")

    # Torch-free CI fallback: ImportError from get_device maps to "default".
    def raise_import_error() -> str:
        raise ImportError("no torch")

    monkeypatch.setattr(_device, "get_device", raise_import_error)
    assert run(clip_text._cache_device_key(False)) == "default"
    # CPU path never calls get_device.
    assert run(clip_text._cache_device_key(True)) == "cpu"


@needs_torch
def test_suppress_no_weights_filter_handles_both_wordings_and_thread_isolation():
    """`_SuppressNoWeightsFilter` suppresses both open_clip 3.0.0 ('initialized partially')
    and 3.x/4.x ('No pretrained weights loaded') warnings on its own thread only."""
    import logging

    from backend.ml.aesthetic_scorer import _SuppressNoWeightsFilter

    filt = _SuppressNoWeightsFilter(thread_id=101)

    def _rec(msg: str, tid: int) -> logging.LogRecord:
        r = logging.LogRecord("open_clip.factory", logging.WARNING, __file__, 1, msg, (), None)
        r.thread = tid
        return r

    assert not filt.filter(_rec("No pretrained weights loaded for model 'ViT-L-14'.", 101))
    assert not filt.filter(_rec("Model 'ViT-L-14' initialized partially.", 101))
    assert filt.filter(_rec("Some unrelated warning", 101))
    assert filt.filter(_rec("No pretrained weights loaded for model 'ViT-L-14'.", 202))
    assert filt.filter(_rec("Model 'ViT-L-14' initialized partially.", 202))


@needs_torch
def test_build_clip_vit_l14_meta_build_matches_standard_open_clip_bit_for_bit():
    """Fast meta-device `build_clip_vit_l14()` matches open_clip's standard build across
    every parameter, buffer, preprocess config, and encoded text vector."""
    import open_clip
    import torch
    from huggingface_hub import try_to_load_from_cache

    from backend.ml.aesthetic_scorer import build_clip_vit_l14

    repo = "timm/vit_large_patch14_clip_224.openai"
    names = ("open_clip_model.safetensors", "open_clip_pytorch_model.bin")
    if not any(isinstance(try_to_load_from_cache(repo, n), str) for n in names):
        pytest.skip("the CLIP ViT-L/14 checkpoint is not cached; never download it in a test")

    fast_model, fast_pp = build_clip_vit_l14(quick_gelu=True)
    ref_model, _, ref_pp = open_clip.create_model_and_transforms(
        "ViT-L-14", pretrained="openai", force_quick_gelu=True,
    )
    ref_model = ref_model.eval()

    fast_params = list(fast_model.named_parameters())
    ref_params = list(ref_model.named_parameters())
    assert len(fast_params) == len(ref_params)
    for (n1, t1), (n2, t2) in zip(fast_params, ref_params):
        assert n1 == n2 and t1.dtype == t2.dtype and t1.device == t2.device
        assert torch.equal(t1, t2), f"parameter mismatch: {n1}"

    fast_bufs = list(fast_model.named_buffers())
    ref_bufs = list(ref_model.named_buffers())
    assert len(fast_bufs) == len(ref_bufs)
    for (n1, b1), (n2, b2) in zip(fast_bufs, ref_bufs):
        assert n1 == n2 and b1.dtype == b2.dtype and b1.device == b2.device
        assert torch.equal(b1, b2), f"buffer mismatch: {n1}"

    assert repr(fast_pp) == repr(ref_pp)

    tokenizer = open_clip.get_tokenizer("ViT-L-14")
    tokens = tokenizer(["a red fox in snow", "an anime portrait"])
    with torch.no_grad():
        f1 = fast_model.encode_text(tokens)
        f2 = ref_model.encode_text(tokens)
    assert torch.equal(f1, f2)
