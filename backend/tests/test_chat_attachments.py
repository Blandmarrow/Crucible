"""Images attached to an analyst chat message (M12 follow-up batch F2), against the fake
LLM: what a send stores and numbers, what the request carries when the gates are open
and when one is shut, sent once and named after, the refusals, a failed reply leaving the
images pending, the preview's read-only numbers and estimate, a file that cannot be read,
the request-size count, and the history rule withholding a reply that saw images.
"""
import base64
import io
import json
from pathlib import Path

from PIL import Image as PilImage
from sqlalchemy import select

from backend.models import ChatMessage, ChatRef, OpenAIProvider, Image
from backend.services import analyst_images, chat_runner, yes_no_call
from backend.services.analyst_context import WITHHELD_REPLY
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import Reply
from backend.tests.test_chat_send import SECRET, _events

QUESTION = "What do these show?"


async def _setup(env, *, vision: bool = True, max_image_px: int = 128, images: int = 3, send_images=None):
    """A dataset of `images` 400x300 PNGs, a local provider whose model passed the vision
    check (unless `vision=False`), and a chat on it. Returns (dataset, provider, chat id,
    image ids)."""
    ds = await env.create_dataset("attach")
    ids = []
    for i in range(images):
        row = await upload_image(env, ds["id"], name=f"img_{i}.png",
                                 data=png_bytes((40 * i, 90, 160), size=(400, 300)))
        ids.append(row["id"])
    body = {"name": "p", "base_url": "http://localhost:9/v1", "api_key": SECRET,
            "default_model": "fake-chat", "max_tokens": 256, "max_image_px": max_image_px}
    prov = (await env.client.post(f"{API}/providers/", json=body)).json()
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, prov["id"])
        assert row is not None
        row.tools_probe = {"fake-chat": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}}
        if not vision:
            row.vision_probe = {"fake-chat": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}}
        await db.commit()
    if vision:
        r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
        assert r.status_code == 200 and r.json()["ok"], r.text
    if send_images is not None:
        # After the check, which needs the switch on: a toggle keeps the verdict.
        await env.client.patch(f"{API}/providers/{prov['id']}", json={"send_images": send_images})
    chat_id = (await env.client.post(f"{API}/datasets/{ds['id']}/chats",
                                     json={"provider_id": prov["id"]})).json()["id"]
    return ds, prov, chat_id, ids


async def _send(env, chat_id, content=QUESTION, image_ids=()):
    r = await env.client.post(f"{API}/chats/{chat_id}/messages",
                              json={"content": content, "image_ids": list(image_ids)})
    return r, (_events(r.text) if r.status_code == 200 else [])


def _last_chat_request(fake) -> dict:
    return [q["json"] for q in fake.requests if q["path"].endswith("/chat/completions")][-1]


def _parts(request: dict) -> list:
    content = request["messages"][-1]["content"]
    return content if isinstance(content, list) else [{"type": "text", "text": content}]


def _image_size(url: str) -> tuple[int, int]:
    with PilImage.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
        return img.size


async def _rows(env, chat_id) -> list[ChatMessage]:
    async with env.Session() as db:
        return list((await db.execute(
            select(ChatMessage).where(ChatMessage.chat_id == chat_id).order_by(ChatMessage.seq))).scalars())


def test_a_send_numbers_and_shows_its_images(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            r, events = await _send(env, chat_id, image_ids=ids[:2])
            assert r.status_code == 200, r.text
            assert events[-1][1]["status"] == "complete"
            user, reply = await _rows(env, chat_id)
            assert user.attachments == [1, 2]
            async with env.Session() as db:
                refs = {k: n for k, n in (await db.execute(
                    select(ChatRef.key, ChatRef.n).where(ChatRef.chat_id == chat_id, ChatRef.kind == "image"))).all()}
            assert refs == {ids[0]: 1, ids[1]: 2}

            parts = _parts(_last_chat_request(fake_llm))
            assert parts[0]["type"] == "text" and parts[0]["text"].startswith(QUESTION)
            assert "Attached: [[image:1]], [[image:2]] (shown below)." in parts[0]["text"]
            assert [p["type"] for p in parts[1:]] == ["text", "image_url", "text", "image_url"]
            assert [parts[1]["text"], parts[3]["text"]] == ["[[image:1]]", "[[image:2]]"]
            for p in (parts[2], parts[4]):
                url = p["image_url"]["url"]
                assert url.startswith("data:image/jpeg;base64,")
                assert max(_image_size(url)) == 128  # the provider's max_image_px
            m = reply.context_manifest
            assert m["images_sent"] == [1, 2]
            assert m["categories"]["images"] == {"sent": True, "chars": 0, "items": 2}
            # The stored manifest and the reply carry no pixels.
            assert "base64" not in json.dumps(m)
            # The page reads the numbers back.
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert detail["messages"][0]["attachments"] == [1, 2]

    run(scenario())


def test_images_go_once_and_are_named_after(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            await _send(env, chat_id, image_ids=ids[:2])
            r, _ = await _send(env, chat_id, "And the second one?")
            assert r.status_code == 200
            req = _last_chat_request(fake_llm)
            assert all(isinstance(m["content"], str) for m in req["messages"])
            history = "\n".join(m["content"] for m in req["messages"])
            assert ("Attached earlier: [[image:1]], [[image:2]] (shown with that message, not sent again)."
                    in history)
            reply = (await _rows(env, chat_id))[-1]
            assert reply.context_manifest["images_sent"] == []
            assert reply.context_manifest["categories"]["images"]["sent"] is False

    run(scenario())


def test_a_shut_gate_attaches_the_number_and_says_why(fake_llm, tmp_path):
    cases = [
        ({"privacy": {"numbers": True, "images": False}}, None, True, "images are not shared in this chat"),
        ({}, False, True, "this provider is not set to receive images"),
        ({}, None, False, "this model failed Crucible's vision check"),
    ]

    async def scenario():
        for chat_patch, send_images, vision, words in cases:
            async with api_env(tmp_path / words[:8].replace(" ", "_")) as env:
                _ds, _p, chat_id, ids = await _setup(env, vision=vision, send_images=send_images)
                if chat_patch:
                    await env.client.patch(f"{API}/chats/{chat_id}", json=chat_patch)
                r, _ = await _send(env, chat_id, image_ids=ids[:1])
                assert r.status_code == 200, (words, r.text)
                parts = _parts(_last_chat_request(fake_llm))
                assert [p["type"] for p in parts] == ["text"], words
                assert f"Attached: [[image:1]] (not shown to you: {words})." in parts[0]["text"]
                user, reply = await _rows(env, chat_id)
                assert user.attachments == [1]  # still numbered: get_image and the label actions can use it
                assert reply.context_manifest["images_sent"] == []

    run(scenario())


def test_a_failed_vision_check_is_its_own_reason(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id, ids = await _setup(env)
            fake_llm.replies.append(Reply(text="Blue banana"))  # wrong for every drawing
            r = await env.client.post(f"{API}/providers/{prov['id']}/probe-vision", json={})
            assert r.json()["ok"] is False
            await _send(env, chat_id, image_ids=ids[:1])
            assert "this model failed Crucible's vision check" in _parts(_last_chat_request(fake_llm))[0]["text"]

    run(scenario())


def test_refusals_store_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            other = await env.create_dataset("other")
            stranger = (await upload_image(env, other["id"], name="x.png"))["id"]
            sent = len(fake_llm.requests)
            for image_ids in ([stranger], ids + ["nope"], ["a", "b", "c", "d", "e", "f", "g", "h", "i"]):
                r, _ = await _send(env, chat_id, image_ids=image_ids)
                assert r.status_code == 422, image_ids
            assert "no longer in this chat's dataset" in (await _send(env, chat_id, image_ids=[stranger]))[0].text
            # The preview drops an image that is not in the dataset and names it, so the
            # page can take it out of the draft; past 8 is still refused.
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                      json={"image_ids": [ids[0], stranger, "nope"]})
            assert r.status_code == 200 and r.json()["dropped_images"] == [stranger, "nope"]
            assert [p["image_id"] for p in r.json()["messages"][-1]["content"] if p["type"] == "image"] == [ids[0]]
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                      json={"image_ids": list("abcdefghi")})
            assert r.status_code == 422
            assert await _rows(env, chat_id) == []
            assert len(fake_llm.requests) == sent

    run(scenario())


def test_a_failed_reply_leaves_the_images_pending(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            fake_llm.replies.append(Reply(status=500, error={"error": {
                "message": "boom", "type": "x", "param": None, "code": None}}))
            r, events = await _send(env, chat_id, image_ids=ids[:1])
            assert events[-1][1]["status"] == "error"
            # The next message is answered with the first one's image still pending.
            await _send(env, chat_id, "Try again, please.")
            parts = _parts(_last_chat_request(fake_llm))
            assert [p["type"] for p in parts] == ["text", "text", "image_url"]
            assert "Attached: [[image:1]] (shown below)." in parts[0]["text"]

    run(scenario())


def test_the_preview_shows_peeked_numbers_and_writes_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            await _send(env, chat_id, image_ids=ids[1:2])  # ids[1] is image 1
            plain = (await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                           json={"draft": "Compare them"})).json()
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                      json={"draft": "Compare them", "image_ids": [ids[0], ids[1]]})
            assert r.status_code == 200, r.text
            preview = r.json()
            content = preview["messages"][-1]["content"]
            images = [p for p in content if p["type"] == "image"]
            # ids[1] keeps its number; ids[0] gets the next one a send would give.
            assert [(p["number"], p["image_id"]) for p in images] == [(2, ids[0]), (1, ids[1])]
            assert "Attached: [[image:2]], [[image:1]] (shown below)." in content[0]["text"]
            assert preview["manifest"]["images_sent"] == [2, 1]
            assert (preview["manifest"]["estimated_tokens"] - plain["manifest"]["estimated_tokens"]
                    >= 2 * analyst_images.IMAGE_TOKENS)
            assert "base64" not in r.text
            async with env.Session() as db:
                assert (await db.execute(select(ChatRef.key).where(ChatRef.chat_id == chat_id))).scalars().all() == [
                    ids[1]]
            # Images attached before any text still show.
            only = (await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                          json={"image_ids": [ids[2]]})).json()
            assert [p["type"] for p in only["messages"][-1]["content"]] == ["text", "text", "image"]
            # The send gives exactly the numbers the preview showed.
            await _send(env, chat_id, "Compare them", image_ids=[ids[0], ids[1]])
            assert (await _rows(env, chat_id))[-2].attachments == [2, 1]

    run(scenario())


def test_an_attached_image_does_not_move_the_historys_step(fake_llm, tmp_path, monkeypatch):
    """An attached image takes room from a window-sized history on the one send that
    carries it. The step the history is cut in must not shrink with it: every block would
    move on that send and back on the next, and a prompt cache would lose the history
    twice with the system message unchanged (the review of 2026-12-17)."""
    from backend.models import Chat
    from backend.services import analyst_context

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            steps = []
            real = analyst_context._history

            def spy(*args, **kwargs):
                steps.append(kwargs["step"])
                return real(*args, **kwargs)

            monkeypatch.setattr(analyst_context, "_history", spy)
            async with env.Session() as db:
                chat = await db.get(Chat, chat_id)
                plain = await analyst_context.build_context(
                    db, chat, draft="Compare them", window=16_000, assign_numbers=False)
                shown = await analyst_context.build_context(
                    db, chat, draft="Compare them", window=16_000, draft_images=[ids[0]], assign_numbers=False)
            assert plain.sizing.source == shown.sizing.source == "window"
            assert shown.manifest.images_sent and not plain.manifest.images_sent
            # The image does take its room from the history...
            assert shown.sizing.history_chars < plain.sizing.history_chars
            # ...and the step is the one the send without it has.
            assert steps[0] == steps[1] == int(plain.sizing.history_chars * analyst_context.HISTORY_STEP_SHARE)

    run(scenario())


def test_a_file_that_cannot_be_read_does_not_fail_the_turn(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                Path((await db.get(Image, ids[0])).file_path).unlink()
            r, events = await _send(env, chat_id, image_ids=ids[:2])
            assert r.status_code == 200 and events[-1][1]["status"] == "complete"
            parts = _parts(_last_chat_request(fake_llm))
            assert {"type": "text", "text": "(image 1 could not be read)"} in parts
            assert sum(p["type"] == "image_url" for p in parts) == 1
            # The reply records only the image that went, so a later turn tells the model
            # it never saw image 1.
            reply = (await _rows(env, chat_id))[-1]
            assert reply.context_manifest["images_sent"] == [2]
            await _send(env, chat_id, "And now?")
            history = "\n".join(m["content"] for m in _last_chat_request(fake_llm)["messages"])
            assert ("Attached earlier: [[image:1]] (never shown to you); "
                    "[[image:2]] (shown with that message, not sent again).") in history

    run(scenario())


def test_an_image_counts_as_image_tokens_not_its_base64():
    url = "data:image/jpeg;base64," + "A" * 200_000
    messages = [{"role": "user", "content": [
        {"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": url}}]}]
    chars = chat_runner._request_chars(messages, [])
    assert analyst_images.IMAGE_CHARS < chars < analyst_images.IMAGE_CHARS + 200
    assert analyst_images.IMAGE_TOKENS == yes_no_call.IMAGE_TOKENS


def test_images_off_later_withholds_the_reply_that_saw_them(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env)
            fake_llm.replies.append(Reply(text="A blue thing and a teal thing."))
            await _send(env, chat_id, image_ids=ids[:2])
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {
                c: True for c in ("numbers", "identity", "notes", "tags", "captions", "file_names",
                                  "sources", "prompts")} | {"images": False}})
            await _send(env, chat_id, "Go on.")
            history = [m["content"] for m in _last_chat_request(fake_llm)["messages"]]
            assert WITHHELD_REPLY in history and "A blue thing and a teal thing." not in history

    run(scenario())


def test_an_image_never_shown_is_not_called_shown_later(fake_llm, tmp_path):
    """Sent while a gate was shut, then the gate opens: the next turn says the model
    never saw it, not that it was shown (the F2 review)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env, vision=False)
            await _send(env, chat_id, image_ids=ids[:1])
            r = await env.client.post(f"{API}/providers/{_p['id']}/probe-vision", json={})
            assert r.json()["ok"] is True
            await _send(env, chat_id, "What is in image 1?")
            req = _last_chat_request(fake_llm)
            assert all(isinstance(m["content"], str) for m in req["messages"])
            assert "Attached earlier: [[image:1]] (never shown to you)." in "\n".join(
                m["content"] for m in req["messages"])

    run(scenario())


def test_the_cap_across_pending_messages_says_what_it_held_back(fake_llm, tmp_path):
    """Two messages whose replies failed leave 12 images pending: the newest 8 go, and
    the lines say so for the rest instead of "shown below"."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env, images=12)
            for chunk in (ids[:6], ids[6:]):
                fake_llm.replies.append(Reply(status=500, error={"error": {
                    "message": "boom", "type": "x", "param": None, "code": None}}))
                await _send(env, chat_id, image_ids=chunk)
            await _send(env, chat_id, "Try again.")
            parts = _parts(_last_chat_request(fake_llm))
            assert sum(p["type"] == "image_url" for p in parts) == 8
            text = parts[0]["text"]
            assert "[[image:1]], [[image:2]], [[image:3]], [[image:4]] (not shown: past the limit of 8" in text
            assert "[[image:5]], [[image:6]] (shown below)" in text
            assert (await _rows(env, chat_id))[-1].context_manifest["images_sent"] == list(range(5, 13))

    run(scenario())


def test_leaked_only_stored_reply_leaves_attached_images_pending(fake_llm, tmp_path):
    """Test gap (`_attachments` cleaning): a stored assistant reply whose entire content was
    a leaked raw tool-call tag does not count as having answered earlier attached images."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _p, chat_id, ids = await _setup(env, images=2)
            # First turn attaches image 1; simulate a pre-Step-2 stored row containing only a raw tag.
            fake_llm.replies.append(Reply(text="Placeholder"))
            await _send(env, chat_id, "Look at this.", image_ids=ids[:1])
            async with env.Session() as db:
                reply = (await db.execute(
                    select(ChatMessage).where(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant")
                )).scalar_one()
                reply.content = "<tool_call><function=view_images></function></tool_call>"
                await db.commit()
            preview = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context", json={"draft": "Try again"},
            )).json()
            assert preview["manifest"]["images_sent"] == [1]
            user_text = "\n".join(
                m["content"] if isinstance(m["content"], str)
                else " ".join(p.get("text", "") for p in m["content"] if p.get("type") == "text")
                for m in preview["messages"] if m["role"] == "user"
            )
            assert "[[image:1]] (shown below)" in user_text

    run(scenario())
