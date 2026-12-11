"""The chat's image and filter numbers (M12 follow-up batch B, docs/dev/analyst/refs.md).

A number is per chat and per kind, the same image or filter keeps its number, a number
the chat never gave out reaches nothing, and an image that left the dataset resolves to
"no longer here" until a restore brings its row back under the same id.
"""
import json

from sqlalchemy import select

from backend.models import Chat, ChatRef, Dataset, Image
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import analyst_refs
from backend.services.analyst_refs import describe_filter
from backend.services.analyst_tools import run_tool
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image

ALL_ON = {c: c != "images" for c in PRIVACY_CATEGORIES}


async def _setup(env, n_images=3):
    ds = await env.create_dataset("refs")
    for i in range(n_images):
        await upload_image(env, ds["id"], name=f"img_{i}.png", data=png_bytes((i * 60, 20, 20)))
    async with env.Session() as db:
        chat = Chat(dataset_id=ds["id"])
        db.add(chat)
        await db.commit()
        ids = (await db.execute(select(Image.id).where(Image.dataset_id == ds["id"])
                                .order_by(Image.filename))).scalars().all()
        return ds["id"], chat.id, list(ids)


def test_numbers_are_per_chat_and_kept(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                first = await analyst_refs.number_images(db, chat_id, [ids[1], ids[0]])
                assert first == {ids[1]: 1, ids[0]: 2}
                # The same image keeps its number; a new one takes the next.
                again = await analyst_refs.number_images(db, chat_id, [ids[0], ids[2], ids[0]])
                assert again == {ids[0]: 2, ids[2]: 3}
                # Filters count on their own, and the same filter in another order is the same.
                a = await analyst_refs.number_filter(db, chat_id, {"captioned": True, "short_side_max": 768})
                b = await analyst_refs.number_filter(db, chat_id, {"short_side_max": 768, "captioned": True})
                c = await analyst_refs.number_filter(db, chat_id, {})
                assert (a, b, c) == (1, 1, 2)
                # Another chat starts again from 1.
                other = Chat(dataset_id=ds_id)
                db.add(other)
                await db.flush()
                assert await analyst_refs.number_images(db, other.id, [ids[2]]) == {ids[2]: 1}
                await db.commit()

                img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 3)
                assert img is not None and img.id == ids[2] and why is None
                img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 9)
                assert img is None and "has no image 9" in why

    run(scenario())


def test_an_image_that_left_resolves_to_nothing_until_it_returns(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            other = await env.create_dataset("elsewhere")
            async with env.Session() as db:
                await analyst_refs.number_images(db, chat_id, ids)
                await db.commit()

            # Moved to another dataset: a chat is about its own dataset.
            async with env.Session() as db:
                (await db.get(Image, ids[0])).dataset_id = other["id"]
                await db.commit()
                _img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 1)
                assert "no longer in this dataset" in why

            # Deleted, then back under its old id, as a restore re-inserts it.
            async with env.Session() as db:
                # Every column, deferred ones included, read as plain values.
                kept = dict((await db.execute(
                    select(*Image.__table__.columns).where(Image.id == ids[1]))).mappings().one())
                await db.delete(await db.get(Image, ids[1]))
                await db.commit()
                _img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 2)
                assert "no longer in this dataset" in why
                refs = await analyst_refs.chat_refs(db, chat_id, ds_id)
                assert refs["images"][1] == {"n": 2, "image_id": None, "file_name": None}
                db.add(Image(**kept))
                await db.commit()
                img, _why = await analyst_refs.resolve_image(db, chat_id, ds_id, 2)
                assert img is not None and img.id == ids[1]

            # The numbers go with the chat.
            async with env.Session() as db:
                await db.delete(await db.get(Chat, chat_id))
                await db.commit()
                assert (await db.execute(select(ChatRef).where(ChatRef.chat_id == chat_id))).first() is None

    run(scenario())


def test_the_tools_number_what_they_show(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                for img in (await db.execute(select(Image).where(Image.dataset_id == ds_id))).scalars():
                    img.caption_text = f"caption of {img.filename}"
                await db.commit()

            async def call(name, args):
                async with env.Session() as db:
                    ds = await db.get(Dataset, ds_id)
                    out = await run_tool(db, ds, name, json.dumps(args), ALL_ON, chat_id=chat_id)
                    await db.commit()
                    return out

            sample = await call("sample_captions", {"limit": 3})
            assert sample.text.count("[[image:") == 3
            # The same images keep their numbers on the next call.
            assert (await call("sample_captions", {"limit": 3})).text == sample.text

            count = await call("count_images", {"filter": {"captioned": True, "short_side_max": 768}})
            assert not count.error and "3 images match [[filter:1]]." in count.text
            assert "The filter: captioned · short side under 768 px" in count.text
            again = await call("count_images", {"filter": {"short_side_max": 768, "captioned": True}})
            assert "[[filter:1]]" in again.text

            one = await call("get_image", {"image": 1})
            assert not one.error and "[[image:1]]" in one.text and "16×16 px" in one.text
            by_name = await call("get_image", {"file_name": "IMG_2.png"})
            assert not by_name.error and "img_2.png" in by_name.text

            # The page gets every number, resolved.
            r = await env.client.get(f"{API}/chats/{chat_id}")
            assert r.status_code == 200, r.text
            refs = r.json()["refs"]
            assert [i["n"] for i in refs["images"]] == [1, 2, 3]
            assert {i["file_name"] for i in refs["images"]} == {"img_0.png", "img_1.png", "img_2.png"}
            assert refs["filters"] == [{
                "n": 1, "spec": {"captioned": True, "short_side_max": 768},
                "label": "captioned · short side under 768 px"}]

    run(scenario())


def test_describe_filter_says_what_it_opens():
    assert describe_filter({}) == "all images"
    assert describe_filter({"captioned": False, "license_missing": True}) == "uncaptioned · no licence"
    assert describe_filter({"score_field": "blur_score", "max_score_lt": 0.25}) == "blur score under 0.25"
    assert describe_filter({"score_is_null": True}) == "no aesthetic score"
    # As the filter builder reads them: a threshold beside score_is_null is ignored.
    assert describe_filter({"score_is_null": True, "max_score_lt": 0.5}) == "no aesthetic score"
    assert describe_filter({"caption_match": "needs_check", "in_rejects": False}) == (
        "outside rejects/ · caption needs a check")
    # A key it does not know is shown as itself, never dropped.
    assert describe_filter({"made_up": 3}) == "made_up: 3"
