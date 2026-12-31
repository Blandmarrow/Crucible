"""`view_images` in the tool loop (M12 follow-up batch F3), against the fake LLM: the
pixels in a user message after the tool results, what the call stores and the manifest
records, the per-reply cap across rounds, images kept for later rounds, a file that cannot
be read, who is offered the tool, the history rule, and the "look again" line under an
earlier attachment.
"""
import base64
import io
import re
from pathlib import Path

from PIL import Image as PilImage
from sqlalchemy import select

from backend.models import Chat, ChatMessage, ChatToolCall, Image, OpenAIProvider
from backend.services.analyst_context import WITHHELD_REPLY
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import SECRET, _events

ALL = ("numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts")
COLOURS = [(220, 20, 20), (20, 200, 20), (20, 20, 220)]
NAMES = ["red", "green", "blue"]


def _call(name: str, arguments: str = "{}") -> Reply:
    return Reply(text="", finish_reason="tool_calls", tool_calls=[ToolCall(name, arguments)])


async def _setup(env, *, name: str = "view", images: int = 5, tools: bool = True, vision: bool = True,
                 send_images=None, privacy: dict | None = None):
    """A dataset of `images` PNGs, each red, green or blue in turn, a local provider whose
    model passed the tool-call probe and the vision check (unless told not), and a chat
    on it. Returns (dataset, provider, chat id, image ids)."""
    ds = await env.create_dataset(name)
    ids = []
    for i in range(images):
        row = await upload_image(env, ds["id"], name=f"img_{i:02d}.png",
                                 data=png_bytes(COLOURS[i % 3], size=(400, 300)))
        ids.append(row["id"])
    body = {"name": name, "base_url": "http://localhost:9/v1", "api_key": SECRET,
            "default_model": "fake-chat", "max_tokens": 256, "max_image_px": 128}
    prov = (await env.client.post(f"{API}/providers/", json=body)).json()
    if tools:
        r = await env.client.post(f"{API}/providers/{prov['id']}/probe-tools", json={})
        assert r.status_code == 200 and r.json()["ok"], r.text
    if vision:
        r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
        assert r.status_code == 200 and r.json()["ok"], r.text
    if not tools or not vision:
        async with env.Session() as db:
            row = await db.get(OpenAIProvider, prov["id"])
            assert row is not None
            fail = {"fake-chat": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}}
            if not tools:
                row.tools_probe = dict(fail)
            if not vision:
                row.vision_probe = dict(fail)
            await db.commit()
    if send_images is not None:
        await env.client.patch(f"{API}/providers/{prov['id']}", json={"send_images": send_images})
    chat_id = (await env.client.post(f"{API}/datasets/{ds['id']}/chats",
                                     json={"provider_id": prov["id"]})).json()["id"]
    if privacy is not None:
        assert (await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": privacy})).status_code == 200
    return ds, prov, chat_id, ids


async def _send(env, chat_id, content="Look at some images.", image_ids=()):
    r = await env.client.post(f"{API}/chats/{chat_id}/messages",
                              json={"content": content, "image_ids": list(image_ids)})
    assert r.status_code == 200, r.text
    return _events(r.text)


def _chat_requests(fake) -> list[dict]:
    """The chat's own requests: those with a system message (the probes send none)."""
    return [q["json"] for q in fake.requests if q["path"].endswith("/chat/completions")
            and (q["json"].get("messages") or [{}])[0].get("role") == "system"]


def _offered(request: dict) -> list[str]:
    return [t["function"]["name"] for t in request.get("tools") or []]


def _image_parts(request: dict) -> list[dict]:
    return [p for m in request["messages"] if isinstance(m.get("content"), list)
            for p in m["content"] if p.get("type") == "image_url"]


def _size(part: dict) -> tuple[int, int]:
    with PilImage.open(io.BytesIO(base64.b64decode(part["image_url"]["url"].split(",", 1)[1]))) as img:
        return img.size


async def _calls(env) -> list[ChatToolCall]:
    async with env.Session() as db:
        return list((await db.execute(select(ChatToolCall).order_by(ChatToolCall.id))).scalars())


async def _colour_of(env, chat_id: str, n: int) -> str:
    """The colour the image numbered `n` in this chat was drawn in."""
    from backend.services import analyst_refs

    async with env.Session() as db:
        chat = await db.get(Chat, chat_id)
        img, why = await analyst_refs.resolve_image(db, chat_id, chat.dataset_id, n)
        assert img is not None, why
        return NAMES[int(re.search(r"img_(\d+)", img.filename).group(1)) % 3]


def test_view_images_sends_pixels_after_the_results(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, _ids = await _setup(env)
            fake_llm.replies.append(_call("view_images"))
            events = await _send(env, chat_id)
            final = events[-1][1]
            assert final["status"] == "complete", final
            first, second = _chat_requests(fake_llm)
            assert "view_images" in _offered(first)
            # The result, then one user message with each image after its number.
            tool, pictures = second["messages"][-2], second["messages"][-1]
            assert tool["role"] == "tool" and "They follow in the next message" in tool["content"]
            assert pictures["role"] == "user" and isinstance(pictures["content"], list)
            parts = pictures["content"]
            assert parts[0] == {"type": "text", "text": "The images from view_images, as its result said:"}
            numbers = [int(m) for p in parts if p["type"] == "text"
                       for m in re.findall(r"^\[\[image:(\d+)\]\]$", p["text"])]
            assert len(numbers) == 4 and sum(p["type"] == "image_url" for p in parts) == 4
            for p in parts[1:]:
                assert p["type"] in ("text", "image_url")
            # At the provider's max_image_px.
            assert all(max(_size(p)) == 128 for p in parts if p["type"] == "image_url")
            # The fake looked: each number's colour is the colour that image was drawn in.
            for n in numbers:
                assert f"image {n} {await _colour_of(env, chat_id, n)}" in final["content"]
            # The call stores the numbers whose pixels went; the manifest counts them.
            [call] = await _calls(env)
            assert call.images == numbers and "images" in call.categories
            assert final["tool_calls"][0]["images"] == numbers
            async with env.Session() as db:
                reply = await db.get(ChatMessage, final["id"])
                images = reply.context_manifest["categories"]["images"]
            assert images["sent"] is True and images["items"] == 4
            # Sent with this reply only: the next turn carries no pixels.
            await _send(env, chat_id, "Thanks.")
            assert _image_parts(_chat_requests(fake_llm)[-1]) == []

    run(scenario())


def test_eight_per_reply_and_kept_for_later_rounds(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, _ids = await _setup(env, images=12)
            r = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_local_max_images_per_reply": 8},
            )
            assert r.status_code == 200, r.text
            fake_llm.replies.extend([_call("view_images"), _call("view_images", '{"page": 2}'),
                                     _call("view_images", '{"page": 3}')])
            final = (await _send(env, chat_id))[-1][1]
            assert final["status"] == "complete", final
            calls = await _calls(env)
            assert [len(c.images or []) for c in calls] == [4, 4, 0]
            assert calls[2].status == "error" and "already been shown 8 images" in calls[2].result_text
            requests = _chat_requests(fake_llm)
            # Each round's request still carries the images earlier rounds were shown.
            assert [len(_image_parts(r)) for r in requests] == [0, 4, 8, 8]

    run(scenario())


def test_single_call_uses_remaining_budget_and_follows_settings(fake_llm, tmp_path):
    """Decision 25 Step 4: one `view_images` call can request up to the reply's remaining
    image budget (local default 16), and lowering the setting tightens both schema and cap."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, _ids = await _setup(env, images=12)
            # One call requests 10 images (past the old hardcoded 4 per call), and a second
            # asks for 4 more -> 10 + 2 = 12 images (all images in the dataset fit inside 16).
            fake_llm.replies.extend([
                _call("view_images", '{"limit": 10}'),
                _call("view_images", '{"limit": 10, "page": 2}'),
            ])
            final = (await _send(env, chat_id))[-1][1]
            assert final["status"] == "complete", final
            calls = await _calls(env)
            assert [len(c.images or []) for c in calls] == [10, 2]
            # The schema offered to a local provider advertises max 16.
            first_req = _chat_requests(fake_llm)[0]
            view_spec = next(t for t in first_req["tools"] if t["function"]["name"] == "view_images")
            assert view_spec["function"]["parameters"]["properties"]["limit"]["maximum"] == 16
            assert view_spec["function"]["parameters"]["properties"]["images"]["maxItems"] == 16

            # Lowering the local setting to 2 tightens schema, default `limit`, and rejection.
            r = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_local_max_images_per_reply": 2},
            )
            assert r.status_code == 200, r.text
            before_calls = len(await _calls(env))
            fake_llm.replies.extend([
                _call("view_images", '{"limit": 3}'),  # refused by per-send cap of 2
                _call("view_images"),                  # omitted limit defaults to min(4, 2) = 2
                _call("view_images", '{"page": 2}'),   # 0 remaining -> cap error naming 2
            ])
            final2 = (await _send(env, chat_id, "Check with cap 2"))[-1][1]
            assert final2["status"] == "complete", final2
            c_bad, c_ok, c_over = (await _calls(env))[before_calls:]
            assert c_bad.status == "error" and "less than or equal to 2" in c_bad.result_text
            assert c_ok.status == "ok" and len(c_ok.images or []) == 2
            assert c_over.status == "error" and "already been shown 2 images" in c_over.result_text

    run(scenario())


def test_a_file_that_cannot_be_read_is_not_counted_as_seen(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env, images=2)
            async with env.Session() as db:
                Path((await db.get(Image, ids[0])).file_path).unlink()
            fake_llm.replies.append(_call("view_images"))
            final = (await _send(env, chat_id))[-1][1]
            assert final["status"] == "complete", final
            [call] = await _calls(env)
            parts = _chat_requests(fake_llm)[-1]["messages"][-1]["content"]
            unread = [p["text"] for p in parts if p["type"] == "text" and "could not be read" in p["text"]]
            assert len(unread) == 1 and sum(p["type"] == "image_url" for p in parts) == 1
            assert len(call.images) == 1

    run(scenario())


def test_offered_only_with_every_gate_open(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            cases = [
                ({}, True),
                ({"vision": False}, False),
                ({"send_images": False}, False),
                ({"privacy": {c: True for c in ALL} | {"images": False}}, False),
            ]
            for i, (kwargs, expected) in enumerate(cases):
                _ds, _p, chat_id, _ids = await _setup(env, name=f"view{i}", **kwargs)
                await _send(env, chat_id, "Hello.")
                request = _chat_requests(fake_llm)[-1]
                assert ("view_images" in _offered(request)) is expected, kwargs
                # The prompt describes the tool only when it is offered (the F3 review).
                assert ("view_images shows you images" in request["messages"][0]["content"]) is expected, kwargs
            # No tool probe, no tools at all.
            _ds, _p, chat_id, _ids = await _setup(env, name="untooled", tools=False)
            await _send(env, chat_id, "Hello.")
            assert _offered(_chat_requests(fake_llm)[-1]) == []

    run(scenario())


def test_images_off_later_withholds_a_reply_that_viewed_images(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, _ids = await _setup(env)
            fake_llm.replies.extend([_call("view_images"), Reply(text="A red one and a green one.")])
            await _send(env, chat_id)
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {
                c: True for c in ALL} | {"images": False}})
            await _send(env, chat_id, "Go on.")
            history = [m["content"] for m in _chat_requests(fake_llm)[-1]["messages"]]
            assert WITHHELD_REPLY in history and not any("A red one" in str(h) for h in history)

    run(scenario())


def test_an_earlier_attachment_says_the_model_can_look_again(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env, images=1)
            await _send(env, chat_id, "What is this?", image_ids=ids)
            await _send(env, chat_id, "And now?")
            history = "\n".join(m["content"] for m in _chat_requests(fake_llm)[-1]["messages"])
            assert ("Attached earlier: [[image:1]] (shown with that message, not sent again). "
                    "Call view_images to look again.") in history

    run(scenario())


def test_the_preview_states_the_caps(fake_llm, tmp_path):
    """The page reads `view_images`' caps from the preview, following local/billed settings."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id, _ids = await _setup(env, images=1)
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            images = r.json()["images"]
            assert images["sendable"] is True
            assert (images["view_per_call"], images["view_per_reply"]) == (16, 16)

            # Updating the local setting updates the preview immediately.
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_local_max_images_per_reply": 25},
            )).status_code == 200
            r2 = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            assert (r2.json()["images"]["view_per_call"], r2.json()["images"]["view_per_reply"]) == (25, 25)

            # A billed provider uses the billed default (8), untouched by local settings.
            assert (await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})).status_code == 200
            r3 = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            assert (r3.json()["images"]["view_per_call"], r3.json()["images"]["view_per_reply"]) == (8, 8)

    run(scenario())


def test_ordered_browse_tool_loop_video_order(fake_llm, tmp_path):
    """Decision 25 Step 14: simulate the `ordered-browse` flow (`breakdown(by='video_frames')` ->
    `list_images(filter_number=1, sort_by='video_order')` -> `view_images(filter_number=1,
    sort_by='video_order', limit=5)`) against `fake_llm`, confirming frames arrive in exact
    chronological timestamp order even when upload and filename orders disagree."""
    from backend.models import Video

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, _ids = await _setup(env, name="ordered-browse-loop", images=0)
            async with env.Session() as db:
                vid = Video(dataset_id=ds["id"], filename="clip_seq.mp4", file_path="videos/clip_seq.mp4")
                db.add(vid)
                await db.commit()
                video_id = vid.id

            # Upload order and filename order both disagree with chronological timestamp order.
            chrono = [
                ("frame_c.png", 1000, 0, COLOURS[0]),
                ("frame_e.png", 2000, 1, COLOURS[1]),
                ("frame_a.png", 3000, 2, COLOURS[2]),
                ("frame_d.png", 4000, 3, COLOURS[0]),
                ("frame_b.png", 5000, 4, COLOURS[1]),
            ]
            by_name = {f: (ts, shot, rgb) for f, ts, shot, rgb in chrono}
            uploaded: dict[str, str] = {}
            for fname in ("frame_d.png", "frame_a.png", "frame_e.png", "frame_b.png", "frame_c.png"):
                _ts, _shot, rgb = by_name[fname]
                row = await upload_image(env, ds["id"], name=fname, data=png_bytes(rgb, size=(256, 256)),
                                         subfolder="seq_clip")
                uploaded[fname] = row["id"]
            async with env.Session() as db:
                for fname, ts, shot, _rgb in chrono:
                    img = await db.get(Image, uploaded[fname])
                    img.source_video_id = video_id
                    img.source_timestamp_ms = ts
                    img.source_shot_index = shot
                await db.commit()

            fake_llm.replies.extend([
                _call("breakdown", '{"by": "video_frames"}'),
                _call("list_images", '{"filter_number": 1, "sort_by": "video_order"}'),
                _call("view_images", '{"filter_number": 1, "sort_by": "video_order", "limit": 5}'),
            ])
            events = await _send(env, chat_id, "Browse clip_seq.mp4 in chronological order.")
            final = events[-1][1]
            assert final["status"] == "complete", final
            calls = await _calls(env)
            assert [c.name for c in calls] == ["breakdown", "list_images", "view_images"]
            assert all(c.status == "ok" for c in calls), [(c.name, c.result_text) for c in calls]

            # `list_images` listed all 5 frames in exact chronological order.
            list_text = calls[1].result_text
            expected_names = [f for f, *_ in chrono]
            positions = [list_text.index(f) for f in expected_names]
            assert positions == sorted(positions), list_text

            # `view_images` sent all 5 images in the exact same chronological order.
            view_text = calls[2].result_text
            view_positions = [view_text.index(f) for f in expected_names]
            assert view_positions == sorted(view_positions), view_text
            assert calls[2].images == [1, 2, 3, 4, 5]

    run(scenario())
