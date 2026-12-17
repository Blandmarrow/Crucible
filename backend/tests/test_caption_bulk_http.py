"""Request-level regression tests for bulk caption find/replace/regex.

Both `/captions/dataset/{id}/find-replace` and `.../bulk-edit` rewrite the `.txt`
sidecar alongside the DB caption. The failure classes pinned here:

- a literal find-replace must touch only matching captions (DB + sidecar), never
  the rest;
- a regex `remove` collapses whitespace and reports skipped rows;
- an **invalid** regex is a 400 naming the compile error, with nothing written —
  it used to be swallowed into a 200 "nothing matched", indistinguishable from a
  valid pattern that matched nothing (GPT-031);
- an invalid **replacement template** (`\\9`) compiles with the pattern and only
  fails on a match; it is the same 400, raised before anything is written, where
  a per-item `except regex_error: continue` used to report "nothing matched";
- a regex **timeout** raises builtin `TimeoutError`, which escapes before any
  sidecar write → 408 with every caption and sidecar byte-identical.

The timeout tests set `_REGEX_TIMEOUT = 0.0`, which makes `regex_sub_deadline`
raise on its pre-check deadline before touching the engine — deterministic and
CI-safe (no reliance on a catastrophic pattern actually running slowly).
"""
from pathlib import Path

import pytest

from backend.models.image import Image
from backend.services import caption_service
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job


async def _caption(env, image_id: str, text: str) -> None:
    r = await env.client.put(
        f"{API}/captions/image/{image_id}", json={"caption_text": text}
    )
    assert r.status_code == 200, r.text


async def _db_caption(env, image_id: str) -> str:
    async with env.Session() as db:
        return (await db.get(Image, image_id)).caption_text


def _sidecar(env, image_row: dict, dataset: dict) -> Path:
    return Path(dataset["folder_path"]) / "images" / (Path(image_row["filename"]).stem + ".txt")


def test_find_replace_literal_updates_db_and_sidecars_selectively(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            await _caption(env, a["id"], "a red hat")
            await _caption(env, b["id"], "green shoes")

            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/find-replace",
                json={"find": "red", "replace": "blue", "use_regex": False},
            )
            assert r.status_code == 200, r.text
            assert r.json() == {"updated": 1}

            assert await _db_caption(env, a["id"]) == "a blue hat"
            assert await _db_caption(env, b["id"]) == "green shoes"
            assert _sidecar(env, a, ds).read_text(encoding="utf-8") == "a blue hat"
            assert _sidecar(env, b, ds).read_text(encoding="utf-8") == "green shoes"

    run(scenario())


def test_bulk_edit_regex_remove_normalizes_and_skips(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            await _caption(env, a["id"], "foo  bar baz")
            await _caption(env, b["id"], "nothing here")

            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/bulk-edit",
                json={"operation": "remove", "text": "ba[rz]", "use_regex": True},
            )
            assert r.status_code == 200, r.text
            assert r.json() == {"affected": 1, "skipped": 1}

            assert await _db_caption(env, a["id"]) == "foo"
            assert await _db_caption(env, b["id"]) == "nothing here"
            assert _sidecar(env, a, ds).read_text(encoding="utf-8") == "foo"
            assert _sidecar(env, b, ds).read_text(encoding="utf-8") == "nothing here"

    run(scenario())


def test_find_replace_invalid_regex_is_a_400(tmp_path):
    """A compile error is reported, not swallowed into `{"updated": 0}` (GPT-031)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png")
            await _caption(env, a["id"], "unchanged caption")

            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/find-replace",
                json={"find": "(", "replace": "x", "use_regex": True},
            )
            assert r.status_code == 400, r.text
            assert r.json()["detail"].startswith("Invalid regex: ")

            assert await _db_caption(env, a["id"]) == "unchanged caption"
            assert _sidecar(env, a, ds).read_text(encoding="utf-8") == "unchanged caption"

    run(scenario())


@pytest.mark.parametrize("operation", ["find_replace", "remove"])
def test_bulk_edit_invalid_regex_is_a_400(tmp_path, operation):
    """Both regex operations of `/bulk-edit` compile the pattern; an invalid one used
    to come back 200 `{affected: 0, skipped: N}` — what the toolbar toasts as "No
    captions matched" — for a pattern that never ran (GPT-031)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png")
            await _caption(env, a["id"], "a red square")

            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/bulk-edit",
                json={"operation": operation, "text": "(", "replacement": "x",
                      "use_regex": True, "image_ids": [a["id"]]},
            )
            assert r.status_code == 400, r.text
            assert r.json()["detail"].startswith("Invalid regex: ")

            assert await _db_caption(env, a["id"]) == "a red square"
            assert _sidecar(env, a, ds).read_text(encoding="utf-8") == "a red square"

    run(scenario())


@pytest.mark.parametrize("route", ["find-replace", "bulk-edit"])
def test_invalid_replacement_template_is_a_400(tmp_path, route):
    """`\\9` names a group the pattern lacks. It compiles with the pattern and fails
    only on a match, so the per-item loop used to skip that caption and answer 200
    "nothing matched" — GPT-031's symptom for the replacement half. One caption
    matches and one does not: neither may change."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            await _caption(env, a["id"], "a red square")
            await _caption(env, b["id"], "green shoes")

            body = (
                {"find": "(red)", "replace": r"\9", "use_regex": True}
                if route == "find-replace"
                else {"operation": "find_replace", "text": "(red)", "replacement": r"\9",
                      "use_regex": True, "image_ids": [a["id"], b["id"]]}
            )
            r = await env.client.post(f"{API}/captions/dataset/{ds['id']}/{route}", json=body)
            assert r.status_code == 400, r.text
            assert r.json()["detail"].startswith("Invalid regex: ")

            assert await _db_caption(env, a["id"]) == "a red square"
            assert await _db_caption(env, b["id"]) == "green shoes"
            assert _sidecar(env, a, ds).read_text(encoding="utf-8") == "a red square"

    run(scenario())


def test_bulk_edit_valid_regex_that_matches_nothing_is_still_a_200(tmp_path):
    """The control the probe paired with the bug: a *valid* pattern that matches
    nothing keeps its 200 no-op, so the two cases are now distinguishable."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png")
            await _caption(env, a["id"], "a red square")

            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/bulk-edit",
                json={"operation": "find_replace", "text": "zzz+", "replacement": "x",
                      "use_regex": True, "image_ids": [a["id"]]},
            )
            assert r.status_code == 200, r.text
            assert r.json() == {"affected": 0, "skipped": 1}

    run(scenario())


def test_find_replace_regex_timeout_408_leaves_captions_untouched(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            await _caption(env, a["id"], "a" * 20_000 + "b")
            await _caption(env, b["id"], "safe caption")

            before_a = _sidecar(env, a, ds).read_bytes()
            before_b = _sidecar(env, b, ds).read_bytes()

            monkeypatch.setattr(caption_service, "_REGEX_TIMEOUT", 0.0)
            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/find-replace",
                json={"find": "(a+)+$", "replace": "x", "use_regex": True},
            )
            assert r.status_code == 408, r.text

            assert await _db_caption(env, a["id"]) == "a" * 20_000 + "b"
            assert await _db_caption(env, b["id"]) == "safe caption"
            assert _sidecar(env, a, ds).read_bytes() == before_a
            assert _sidecar(env, b, ds).read_bytes() == before_b

    run(scenario())


def test_bulk_edit_regex_timeout_408(tmp_path, monkeypatch):
    """Same timeout guarantee via the separate `/bulk-edit` code path
    (`caption_service.py:104-143`)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            await _caption(env, a["id"], "a" * 20_000 + "b")
            before_a = _sidecar(env, a, ds).read_bytes()

            monkeypatch.setattr(caption_service, "_REGEX_TIMEOUT", 0.0)
            r = await env.client.post(
                f"{API}/captions/dataset/{ds['id']}/bulk-edit",
                json={"operation": "find_replace", "text": "(a+)+$",
                      "replacement": "x", "use_regex": True},
            )
            assert r.status_code == 408, r.text

            assert await _db_caption(env, a["id"]) == "a" * 20_000 + "b"
            assert _sidecar(env, a, ds).read_bytes() == before_a

    run(scenario())


# ---- clear (issue #24) and the empty-caption sidecar rule ------------------------
#
# An empty caption has no sidecar: `_write_txt_sidecar` deletes the `.txt` rather than
# writing an empty file, so `clear` and every edit that empties a caption remove it.


async def _row(env, image_id: str) -> Image:
    async with env.Session() as db:
        return await db.get(Image, image_id)


async def _row_sidecar(env, image_id: str) -> Path:
    """The sidecar beside the row's stored file — subfolder-aware, unlike `_sidecar`."""
    return Path((await _row(env, image_id)).file_path).with_suffix(".txt")


async def _bulk(env, dataset_id: str, **body) -> dict:
    r = await env.client.post(f"{API}/captions/dataset/{dataset_id}/bulk-edit", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_clear_empties_captions_and_deletes_sidecars(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            empty = await upload_image(env, ds["id"], "c.png", png_bytes((3, 3, 3)))
            await _caption(env, a["id"], "a red hat")
            await _caption(env, b["id"], "green shoes")
            async with env.Session() as db:
                row = await db.get(Image, a["id"])
                row.quality_flags = {"has_ai_artifacts": True, "is_noisy": True}
                await db.commit()
            assert (await env.client.get(f"{API}/datasets/{ds['id']}")).json()["captioned_count"] == 2

            # No `text`: clear takes none, and the schema defaults it.
            assert await _bulk(env, ds["id"], operation="clear") == {"affected": 2, "skipped": 1}

            for img in (a, b):
                row = await _row(env, img["id"])
                assert row.caption_text == ""  # never NULL: the captioned count is != ""
                assert (row.caption_style, row.captioned_by, row.captioned_at) == ("", "", None)
                assert not (await _row_sidecar(env, img["id"])).exists()
            flags = (await _row(env, a["id"])).quality_flags
            assert flags["has_ai_artifacts"] is False and flags["is_noisy"] is True
            assert (await _row(env, empty["id"])).caption_text == ""
            assert (await env.client.get(f"{API}/datasets/{ds['id']}")).json()["captioned_count"] == 0

            # Rescan finds no sidecar, so nothing brings the old captions back.
            r = await env.client.post(f"{API}/datasets/{ds['id']}/rescan", json={"import_captions": True})
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert await _db_caption(env, a["id"]) == ""

    run(scenario())


def test_clear_honours_ids_subfolder_and_flag_exclusions(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            root = await upload_image(env, ds["id"], "root.png", png_bytes((1, 1, 1)))
            sub = await upload_image(env, ds["id"], "sub.png", png_bytes((2, 2, 2)), subfolder="s")
            flagged = await upload_image(env, ds["id"], "flag.png", png_bytes((3, 3, 3)), subfolder="s")
            picked = await upload_image(env, ds["id"], "pick.png", png_bytes((4, 4, 4)))
            for img in (root, sub, flagged, picked):
                await _caption(env, img["id"], "keep me")
            async with env.Session() as db:
                row = await db.get(Image, flagged["id"])
                row.quality_flags = {"is_blurry": True}
                await db.commit()

            # Subfolder scope, minus a flagged image.
            res = await _bulk(env, ds["id"], operation="clear", subfolder="s", quality_flags=["is_blurry"])
            assert res == {"affected": 1, "skipped": 0}
            assert await _db_caption(env, sub["id"]) == ""
            assert await _db_caption(env, flagged["id"]) == "keep me"
            assert await _db_caption(env, root["id"]) == "keep me"

            # An id list wins over the subfolder.
            res = await _bulk(env, ds["id"], operation="clear", image_ids=[picked["id"]], subfolder="s")
            assert res == {"affected": 1, "skipped": 0}
            assert await _db_caption(env, picked["id"]) == ""
            assert await _db_caption(env, root["id"]) == "keep me"
            assert (await _row_sidecar(env, root["id"])).read_text(encoding="utf-8") == "keep me"
            assert not (await _row_sidecar(env, picked["id"])).exists()

    run(scenario())


def test_an_edit_that_empties_a_caption_deletes_its_sidecar(tmp_path):
    """The rule is the writer's, not clear's: `remove` that leaves nothing deletes the `.txt`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            await _caption(env, a["id"], "solo")
            assert (await _row_sidecar(env, a["id"])).exists()

            assert await _bulk(env, ds["id"], operation="remove", text="solo") == {"affected": 1, "skipped": 0}
            assert await _db_caption(env, a["id"]) == ""
            assert not (await _row_sidecar(env, a["id"])).exists()

    run(scenario())


def test_bulk_edit_whole_words_leaves_longer_words_and_tidies_a_deletion(tmp_path):
    # "Whole words only" (decision 21's batch E amendment, ruling 3): the literal path
    # matches inside words, so "cat" would turn "category" into "dogegory".
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("d")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            await _caption(env, a["id"], "cat, category")
            await _caption(env, b["id"], "concatenate")

            url = f"{API}/captions/dataset/{ds['id']}/bulk-edit"
            r = await env.client.post(url, json={"operation": "find_replace", "text": "cat",
                                                 "replacement": "dog", "whole_word": True})
            assert r.status_code == 200, r.text
            assert r.json() == {"affected": 1, "skipped": 1}
            assert await _db_caption(env, a["id"]) == "dog, category"
            assert await _db_caption(env, b["id"]) == "concatenate"
            assert _sidecar(env, a, ds).read_text(encoding="utf-8") == "dog, category"

            r = await env.client.post(url, json={"operation": "remove", "text": "dog", "whole_word": True})
            assert r.status_code == 200, r.text
            assert await _db_caption(env, a["id"]) == "category"

            # Without it, the literal path still matches inside words, as before.
            r = await env.client.post(url, json={"operation": "find_replace", "text": "cat", "replacement": "dog"})
            assert r.status_code == 200, r.text
            assert await _db_caption(env, b["id"]) == "condogenate"

    run(scenario())
