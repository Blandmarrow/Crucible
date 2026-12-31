"""The chat routes, their cascades, the budget settings and the provider privacy
override (M12 phase 2a)."""
from sqlalchemy import select

from backend.models import Chat, ChatMessage, LlmUsage
from backend.tests.conftest import API, api_env, run


async def _provider(env, name="p", base_url="http://localhost:9/v1", **extra) -> dict:
    r = await env.client.post(f"{API}/providers/", json={"name": name, "base_url": base_url, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def test_chat_crud_and_preview(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("c")
            prov = await _provider(env)
            base = f"{API}/datasets/{ds['id']}/chats"

            r = await env.client.post(base, json={"title": "  First  ", "provider_id": prov["id"], "model": "m"})
            assert r.status_code == 201, r.text
            chat = r.json()
            assert (chat["title"], chat["provider_id"], chat["model"], chat["privacy"]) == ("First", prov["id"], "m", None)
            assert [c["id"] for c in (await env.client.get(base)).json()] == [chat["id"]]

            detail = (await env.client.get(f"{API}/chats/{chat['id']}")).json()
            assert detail["messages"] == [] and detail["message_count"] == 0

            r = await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={"draft": "Hi"})
            assert r.status_code == 200, r.text
            preview = r.json()
            assert [m["role"] for m in preview["messages"]] == ["system", "user"]
            # A localhost provider with `billed` unset is free: every category, Images too
            # (batch F). Its Send images follows the URL (on), but the model has not passed
            # the vision check, so no image could go yet.
            assert preview["manifest"]["privacy_source"] == "provider"
            assert preview["privacy"]["captions"] is True and preview["privacy"]["images"] is True
            assert preview["images"] == {"sendable": False, "reason": "unchecked", "view_per_call": 16, "view_per_reply": 16}

            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={"privacy": {"captions": False}})
            assert r.status_code == 200 and r.json()["privacy"] == {"captions": False}
            preview = (await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={})).json()
            assert preview["manifest"]["privacy_source"] == "chat"
            assert preview["privacy"]["captions"] is False and preview["privacy"]["notes"] is True
            # A set saved without Images (every set saved before batch F) follows Captions.
            assert preview["privacy"]["images"] is False
            assert preview["images"] == {"sendable": False, "reason": "privacy", "view_per_call": 16, "view_per_reply": 16}
            r = await env.client.patch(f"{API}/chats/{chat['id']}",
                                       json={"privacy": {"captions": False, "images": True}})
            assert r.status_code == 200
            preview = (await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={})).json()
            assert preview["privacy"]["images"] is True and preview["images"]["reason"] == "unchecked"

            # Explicit null clears the override; unknown names are refused.
            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={"privacy": None})
            assert r.json()["privacy"] is None
            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={"privacy": {"pixels": True}})
            assert r.status_code == 422

            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={"title": "Renamed"})
            assert r.json()["title"] == "Renamed"

            assert (await env.client.delete(f"{API}/chats/{chat['id']}")).status_code == 204
            assert (await env.client.get(f"{API}/chats/{chat['id']}")).status_code == 404
            assert (await env.client.get(f"{API}/datasets/nope/chats")).status_code == 404
            r = await env.client.post(base, json={"provider_id": "nope"})
            assert r.status_code == 404

    run(scenario())


def test_provider_change_clears_the_chat_override(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("c")
            local = await _provider(env, "local")
            paid = await _provider(env, "paid", base_url="https://api.example.com/v1")
            chat = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": local["id"]}
            )).json()
            await env.client.patch(f"{API}/chats/{chat['id']}", json={"privacy": {"captions": True}})

            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={"provider_id": paid["id"]})
            assert r.status_code == 200 and r.json()["privacy"] is None
            preview = (await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={})).json()
            assert {c for c, v in preview["privacy"].items() if v} == {"numbers"}

            # Setting the same provider again is not a change.
            await env.client.patch(f"{API}/chats/{chat['id']}", json={"privacy": {"tags": True}})
            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={"provider_id": paid["id"]})
            assert r.json()["privacy"] == {"tags": True}

            # A form that resends its toggles with a provider change is refused, and
            # nothing in the request is applied.
            r = await env.client.patch(f"{API}/chats/{chat['id']}", json={
                "title": "x", "provider_id": local["id"], "privacy": {"captions": True},
            })
            assert r.status_code == 422
            got = (await env.client.get(f"{API}/chats/{chat['id']}")).json()
            assert (got["provider_id"], got["title"], got["privacy"]) == (paid["id"], "", {"tags": True})

    run(scenario())


def test_editing_a_provider_clears_its_chats_overrides(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("c")
            prov = await _provider(env, "local")
            base = f"{API}/datasets/{ds['id']}/chats"
            chat = (await env.client.post(base, json={"provider_id": prov["id"]})).json()
            url = f"{API}/chats/{chat['id']}"

            async def privacy() -> dict | None:
                return (await env.client.get(url)).json()["privacy"]

            # A rename, a model or an override of its own: the chat's toggles stay.
            await env.client.patch(url, json={"privacy": {"captions": True}})
            await env.client.patch(f"{API}/providers/{prov['id']}", json={"name": "renamed", "max_tokens": 99})
            await env.client.patch(f"{API}/providers/{prov['id']}", json={"analyst_privacy": {"tags": True}})
            assert await privacy() == {"captions": True}

            # Ticking `billed` changes what the server is: the toggles go.
            await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})
            assert await privacy() is None

            # So does pointing it at another server.
            await env.client.patch(url, json={"privacy": {"captions": True}})
            await env.client.patch(f"{API}/providers/{prov['id']}", json={"base_url": "http://localhost:10/v1"})
            assert await privacy() is None

            # An empty override is no override.
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"analyst_privacy": {}})
            assert r.json()["analyst_privacy"] is None
            r = await env.client.post(f"{API}/providers/", json={
                "name": "empty", "base_url": "http://localhost:11/v1", "analyst_privacy": {},
            })
            assert r.json()["analyst_privacy"] is None

    run(scenario())


def test_cascades_dataset_provider_and_usage(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("c")
            prov = await _provider(env)
            keep = (await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})).json()
            gone = (await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={})).json()
            async with env.Session() as db:
                msg = ChatMessage(chat_id=gone["id"], seq=0, role="user", content="x")
                db.add(msg)
                await db.flush()
                db.add(LlmUsage(day="2026-11-18", chat_id=gone["id"], message_id=msg.id,
                                provider_id=prov["id"], tokens_in=10, tokens_out=5, billed=True))
                await db.commit()

            # Deleting a chat takes its messages, never its usage (the daily budget).
            await env.client.delete(f"{API}/chats/{gone['id']}")
            async with env.Session() as db:
                assert (await db.execute(select(ChatMessage))).first() is None
                usage = (await db.execute(select(LlmUsage))).scalar_one()
                assert (usage.chat_id, usage.message_id, usage.tokens_in) == (None, None, 10)

            # Deleting the provider keeps the chat, unassigned.
            assert (await env.client.delete(f"{API}/providers/{prov['id']}")).status_code == 204
            assert (await env.client.get(f"{API}/chats/{keep['id']}")).json()["provider_id"] is None
            async with env.Session() as db:
                assert (await db.execute(select(LlmUsage))).scalar_one().provider_id is None

            # Deleting the dataset takes its chats.
            assert (await env.client.delete(f"{API}/datasets/{ds['id']}")).status_code in (200, 204)
            async with env.Session() as db:
                assert (await db.execute(select(Chat))).first() is None

    run(scenario())


def test_budget_settings(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            got = (await env.client.get(f"{API}/settings/thresholds")).json()
            assert (got["analyst_chat_budget_tokens"], got["analyst_daily_budget_tokens"]) == (200_000, 1_000_000)
            r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_chat_budget_tokens": 50_000})
            assert r.status_code == 200 and r.json()["analyst_chat_budget_tokens"] == 50_000
            r = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 10})
            assert r.status_code == 422

    run(scenario())


def test_provider_privacy_defaults_override_and_reset(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            local = await _provider(env, "local")
            assert local["analyst_privacy"] is None
            assert all(local["analyst_privacy_effective"].values())

            # Marking it billed flips the defaults with nothing stored.
            r = await env.client.patch(f"{API}/providers/{local['id']}", json={"billed": True})
            eff = r.json()["analyst_privacy_effective"]
            assert {c for c, v in eff.items() if v} == {"numbers"}

            r = await env.client.patch(f"{API}/providers/{local['id']}", json={"analyst_privacy": {"tags": True}})
            assert r.json()["analyst_privacy"] == {"tags": True}
            assert {c for c, v in r.json()["analyst_privacy_effective"].items() if v} == {"numbers", "tags"}

            r = await env.client.patch(f"{API}/providers/{local['id']}", json={"analyst_privacy_reset": True})
            assert r.json()["analyst_privacy"] is None

            # Images is a category like the rest since batch F; billed, it defaults off.
            r = await env.client.patch(f"{API}/providers/{local['id']}", json={"analyst_privacy": {"images": True}})
            assert r.status_code == 200
            assert {c for c, v in r.json()["analyst_privacy_effective"].items() if v} == {"numbers", "images"}
            remote = await _provider(env, "remote", base_url="https://api.example.com/v1",
                                     analyst_privacy={"captions": True})
            # Prompts came later and follows Captions in a set saved without it. Images
            # follows Captions too, but never past the layer beneath: a billed provider's
            # default has it off, so an old set does not turn it on.
            assert {c for c, v in remote["analyst_privacy_effective"].items() if v} == {
                "numbers", "captions", "prompts"}

    run(scenario())


def test_a_providers_own_override_does_not_follow_it_to_another_server(tmp_path):
    """`analyst_privacy` is the user's word about one server, as a chat's toggles are: a
    "send everything" chosen for a local server must not carry to a hosted one (the M12
    branch review)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            prov = await _provider(env, "local")
            everything = {"captions": True, "tags": True, "file_names": True}

            async def patch(body: dict) -> dict | None:
                r = await env.client.patch(f"{API}/providers/{prov['id']}", json=body)
                assert r.status_code == 200, r.text
                return r.json()["analyst_privacy"]

            assert await patch({"analyst_privacy": everything}) == everything
            # A rename or a model is the same server: the override stays.
            assert await patch({"name": "renamed", "default_model": "m"}) == everything

            # Another address: gone, and the hosted server gets the remote defaults.
            assert await patch({"base_url": "https://api.example.com/v1"}) is None

            # A change in whether it bills: gone too.
            assert await patch({"analyst_privacy": everything}) == everything
            assert await patch({"billed": False}) is None

            # One sent with the move itself is about the new server, and stays.
            moved = {"base_url": "http://localhost:12/v1", "analyst_privacy": {"tags": True}}
            assert await patch(moved) == {"tags": True}

    run(scenario())


def test_a_set_saved_before_sources_existed_keeps_its_narrowing():
    """`sources` came after users had saved their own sets. A saved set without it takes
    its File names value, not the free provider's "everything" default, so a set narrowed
    to numbers only stays narrowed; a set with it, or no set at all, is unchanged."""
    from types import SimpleNamespace

    from backend.schemas.openai_provider import provider_privacy
    from backend.services.analyst_context import effective_privacy

    old = ("numbers", "identity", "notes", "tags", "captions", "file_names")
    free = dict(billed=False, base_url="http://localhost:1/v1")

    def prov(saved):
        return provider_privacy(SimpleNamespace(**free, analyst_privacy=saved))

    assert prov(None)["sources"] is True
    assert prov({c: c == "numbers" for c in old})["sources"] is False
    assert prov({c: True for c in old})["sources"] is True
    assert prov({"tags": True})["sources"] is True  # File names is still the default
    assert prov({"file_names": False, "sources": True})["sources"] is True  # said outright

    row = SimpleNamespace(**free, analyst_privacy=None)
    narrowed = SimpleNamespace(privacy={c: c == "numbers" for c in old})
    assert effective_privacy(row, narrowed)[0]["sources"] is False
    assert effective_privacy(row, None)[0]["sources"] is True

    # `prompts` (batch B) follows Captions the same way.
    assert prov(None)["prompts"] is True
    assert prov({c: c == "numbers" for c in old})["prompts"] is False
    assert prov({"captions": False})["prompts"] is False
    assert prov({"captions": False, "prompts": True})["prompts"] is True  # said outright
    assert effective_privacy(row, narrowed)[0]["prompts"] is False


def test_model_names_are_stripped_on_write_and_read(fake_llm, tmp_path):
    """Finding 30: whitespace around model names is stripped in provider/chat schemas and
    at read time for pre-existing padded DB rows so probe verdicts match."""
    from backend.models import OpenAIProvider
    from backend.tests.test_chat_send import _events

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("strip-model")
            prov = await _provider(env, "local", default_model="  fake-vision  ", send_images=False)
            assert prov["default_model"] == "fake-vision"
            patched = (await env.client.patch(
                f"{API}/providers/{prov['id']}", json={"default_model": "  fake-chat  "},
            )).json()
            assert patched["default_model"] == "fake-chat"

            chat = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats",
                json={"provider_id": prov["id"], "model": "  fake-vision  "},
            )).json()
            assert chat["model"] == "fake-vision"
            chat2 = (await env.client.patch(
                f"{API}/chats/{chat['id']}", json={"model": "  fake-chat  "},
            )).json()
            assert chat2["model"] == "fake-chat"

            # Simulate a pre-existing DB row with trailing spaces stored before the fix.
            async with env.Session() as db:
                p_row = await db.get(OpenAIProvider, prov["id"])
                c_row = await db.get(Chat, chat["id"])
                p_row.default_model = "fake-vision "
                c_row.model = "fake-vision "
                await db.commit()

            r1 = await env.client.post(f"{API}/chats/{chat['id']}/messages", json={"content": "hi 1"})
            assert r1.status_code == 200 and _events(r1.text)[-1][1]["status"] == "complete"
            before = len(fake_llm.requests)
            r2 = await env.client.post(f"{API}/chats/{chat['id']}/messages", json={"content": "hi 2"})
            assert r2.status_code == 200
            final2 = _events(r2.text)[-1][1]
            assert final2["status"] == "complete"
            # Verdict stored under stripped key matched on read: only 1 chat call, tools offered.
            assert len(fake_llm.requests) - before == 1
            assert final2["context_manifest"]["tools_offered"]

    run(scenario())


def test_preview_context_handles_capped_by_probe_without_500(tmp_path):
    """Finding 33: `ImagesOut.reason` includes `capped_by_probe` so preview-context returns
    HTTP 200 instead of a Pydantic 500 when Check vision passed only at 256 px."""
    from backend.models import OpenAIProvider

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("capped-preview")
            prov = await _provider(env, "local", default_model="m", max_image_px=1024)
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                row.vision_probe = {
                    "m": {
                        "ok": True,
                        "checked_at": "2026-01-01T00:00:00+00:00",
                        "detail": "Passed at 256 px",
                        "probe_px": 256,
                        "capped_by_probe": True,
                        "failed_px": 1024,
                    }
                }
                await db.commit()
            chat = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]},
            )).json()
            r = await env.client.post(f"{API}/chats/{chat['id']}/preview-context", json={"draft": "hi"})
            assert r.status_code == 200, r.text
            imgs = r.json()["images"]
            assert imgs["sendable"] is False and imgs["reason"] == "capped_by_probe"

    run(scenario())
