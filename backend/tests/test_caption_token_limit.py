"""A dataset's caption token limit shapes the Stats token histogram and the analyst's
context line. The health finding's side is in `test_health_findings.py`, the API field's
in `test_notes_http.py`.

The Stats labels are built on the frontend too (`StatsPage.tsx`'s `tcLabels`), from the
`caption_token_edges` the payload carries; the rule is pinned here.
"""
from backend.models.image import Image
from backend.services.dataset_service import (
    DEFAULT_CAPTION_TOKEN_LIMIT,
    caption_token_edges,
    caption_token_labels,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image


def test_the_default_keeps_the_old_buckets():
    edges = caption_token_edges(DEFAULT_CAPTION_TOKEN_LIMIT)
    assert edges == [1, 20, 40, 60, 77]
    assert caption_token_labels(edges) == ["No caption", "1–19", "20–39", "40–59", "60–76", "77+"]


def test_a_set_limit_is_split_into_quarters():
    edges = caption_token_edges(512)
    assert edges == [1, 128, 256, 384, 512]
    assert caption_token_labels(edges) == ["No caption", "1–127", "128–255", "256–383", "384–511", "512+"]
    # The smallest limit the schema takes still makes strictly rising edges.
    assert caption_token_edges(16) == [1, 4, 8, 12, 16]


async def _seed_tokens(env, ds_id: str, counts: list[int]) -> None:
    for i, n in enumerate(counts):
        img = await upload_image(env, ds_id, f"t{i}.png", png_bytes((i * 30 % 256, 20, 20)))
        async with env.Session() as db:
            row = await db.get(Image, img["id"])
            row.caption_text = "x"
            row.caption_token_count = n
            await db.commit()


def test_stats_buckets_follow_the_limit(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("tokens")
            await _seed_tokens(env, ds["id"], [50, 100, 300, 600])
            stats = (await env.client.get(f"{API}/datasets/{ds['id']}/stats")).json()
            assert stats["caption_token_edges"] == [1, 20, 40, 60, 77]
            assert stats["caption_token_distribution"]["77+"] == 3

            # Editing the limit rebuilds the cached stats with the new buckets.
            r = await env.client.patch(f"{API}/datasets/{ds['id']}", json={"caption_token_limit": 512})
            assert r.status_code == 200, r.text
            stats = (await env.client.get(f"{API}/datasets/{ds['id']}/stats")).json()
            assert stats["caption_token_edges"] == [1, 128, 256, 384, 512]
            assert stats["caption_token_distribution"] == {
                "1–127": 2, "256–383": 1, "512+": 1,
            }

    run(scenario())
