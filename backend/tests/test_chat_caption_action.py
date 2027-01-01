"""The analyst's `caption_uncaptioned` action (M12 phase 4d): the Captioning page's saved
setup with ruling 10's overrides, the model a card choice from the server's list (ruling
11), started on the saved model (ruling 12), and a warning for a remote or billed provider
(ruling 13). The rulings are decision 21's amendment of 2026-12-05 (`docs/dev/decisions/21-dataset-analyst-phases.md`); the record is
docs/dev/analyst/action-kinds.md.

The caption job runs for real against the fake LLM, which answers the provider's vision
call as it answers the chat.
"""
from pathlib import Path

from sqlalchemy import select

from backend.models import BackgroundJob
from backend.services import analyst_actions
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.tests.fake_llm import FAKE_REPLY
from backend.tests.test_chat_actions import _action, _confirm, _hold_worker, _preview, _versioning
from backend.tests.test_chat_file_actions import _images, _patch, _propose, _restore, _upload
from backend.tests.test_chat_send import _setup


async def _save_setup(env, value: dict) -> None:
    r = await env.client.put(f"{API}/app-data/captioning-workflow", json={"value": value})
    assert r.status_code == 200, r.text


async def _provider(env, name: str, base_url: str, default_model: str, **extra) -> dict:
    r = await env.client.post(f"{API}/providers/", json={"name": name, "base_url": base_url, "api_key": "k",
                                                       "default_model": default_model, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _options(p: dict) -> dict[str, dict]:
    (choice,) = p["choices"]
    assert choice["key"] == "model"
    return {o["value"]: o for o in choice["options"]}


async def _job_row(env, job_id: str) -> BackgroundJob:
    async with env.Session() as db:
        return await db.get(BackgroundJob, job_id)


def test_caption_uncaptioned_runs_the_saved_setup_and_restores(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)  # a.png, uncaptioned
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            await _patch(env, ds["id"], {"b.png": {"caption_text": "already written"}})
            await _save_setup(env, {
                "selectedModel": f"openai_compat:{prov['id']}", "providerModelInput": "",
                "customPrompt": "Say what is shown.", "stripHedges": True,
                # Ruling 10's overrides: none of these may reach the job.
                "renameOnCaption": True, "delimiterMode": "append", "scope": "all",
                "additionalSteps": [{"model": "wd14:vit"}],
            })
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned [[finding:uncaptioned]]")
            assert (a["action"], a["finding_id"], a["count_at_proposal"]) == ("caption_uncaptioned", "uncaptioned", 1)
            assert a["title"] == "Caption 1 image with no caption"

            p = await _preview(env, chat_id, a["id"])
            assert (p["count"], p["refusals"]) == (1, [])
            value = f"openai_compat:{prov['id']}:fake-chat"
            opt = _options(p)[value]
            # A provider saved with no model of its own starts on its default (ruling 12).
            assert p["choices"][0]["default"] == value
            assert opt["warning"] is None  # localhost, and not billed
            assert opt["note"] == "Style: detailed."
            notes = " ".join(p["detail"]["notes"])
            assert "your prompt “Say what is shown.”" in notes and "strip hedges" in notes
            assert "1 more step; only step 1 runs here" in notes
            # A local captioner takes no prompt, and its option says so.
            assert "your saved prompt is not used" in _options(p)["florence2_large"]["note"]

            r = await _confirm(env, chat_id, a["id"], 1)
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id and row.choice == {"model": value}
            caption_job_id = row.result["caption_job_id"]
            assert (await wait_for_job(env, caption_job_id))["status"] == "completed"

            cfg = (await _job_row(env, caption_job_id)).config
            imgs = await _images(env, ds["id"])
            assert cfg["image_ids"] == [imgs["a.png"].id] and cfg["analyst_action_id"] == a["id"]
            assert (cfg["overwrite"], cfg["rename_on_caption"], cfg["delimiter_mode"]) == (False, False, "overwrite")
            assert cfg["custom_prompt"] == "Say what is shown." and cfg["strip_hedges"] is True
            assert imgs["a.png"].caption_text == FAKE_REPLY
            txt = Path(imgs["a.png"].file_path).with_suffix(".txt")
            assert txt.read_text(encoding="utf-8").strip() == FAKE_REPLY
            assert imgs["a.png"].filename == "a.png"  # no rename
            assert imgs["b.png"].caption_text == "already written"
            sent = [q for q in fake_llm.requests if "Say what is shown." in str(q["json"])]
            assert sent and sent[-1]["json"]["model"] == "fake-chat"

            await _restore(env, ds["id"], row.version_id)
            imgs = await _images(env, ds["id"])
            assert imgs["a.png"].caption_text == ""
            assert not txt.exists() or not txt.read_text(encoding="utf-8").strip()

    run(scenario())


def test_remote_and_billed_providers_are_warned_about_and_a_provider_without_a_default_is_left_off(
        fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            cloud = await _provider(env, "cloud", "https://api.example.com/v1", "vision-1", send_images=True)
            lan_paid = await _provider(env, "lan", "http://localhost:5000/v1", "local-1", billed=True)
            await _provider(env, "bare", "http://localhost:6000/v1", "")
            # Saved with a model of its own: offered beside the default, and started on.
            await _save_setup(env, {"selectedModel": f"openai_compat:{cloud['id']}", "providerModelInput": "vision-2"})
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            p = await _preview(env, chat_id, a["id"])
            opts = _options(p)
            remote = opts[f"openai_compat:{cloud['id']}:vision-1"]
            assert remote["warning"] == "Sends the images to api.example.com, off this machine, and each image is a paid call."
            saved = opts[f"openai_compat:{cloud['id']}:vision-2"]
            assert saved["label"] == "cloud: vision-2 (your saved model)" and saved["warning"] == remote["warning"]
            assert p["choices"][0]["default"] == f"openai_compat:{cloud['id']}:vision-2"
            assert opts[f"openai_compat:{lan_paid['id']}:local-1"]["warning"] == "Each image is a paid call to this provider."
            assert not [v for v in opts if v.startswith("openai_compat:") and "bare" in opts[v]["label"]]

    run(scenario())


def test_a_saved_model_not_on_offer_starts_the_card_on_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            # Ollama is down in tests (conftest refuses its transport), so it offers nothing.
            await _save_setup(env, {"selectedModel": "ollama:llava"})
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            p = await _preview(env, chat_id, a["id"])
            (choice,) = p["choices"]
            assert choice["default"] is None
            assert choice["note"] == "Your saved model (ollama:llava) is not available now, so pick one."
            assert not [v for v in _options(p) if v.startswith("ollama:")]
            r = await _confirm(env, chat_id, a["id"], 1)
            assert r.status_code == 422 and "Pick a value" in r.text
            r = await _confirm(env, chat_id, a["id"], 1, {"model": "ollama:llava"})
            assert r.status_code == 422 and "not one of the choices" in r.text
            assert (await _action(env, a["id"])).status == "pending"

    run(scenario())


def test_nothing_saved_uses_the_job_defaults(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            p = await _preview(env, chat_id, a["id"])
            assert p["detail"]["notes"] == ["Nothing is saved on the Captioning page, so the caption job's defaults apply."]
            assert p["detail"]["setup"]["saved"] is False
            (choice,) = p["choices"]
            assert (choice["default"], choice["note"]) == (None, None)

    run(scenario())


def test_a_setup_changed_after_confirm_captions_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}", "style": "short"})
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            p = await _preview(env, chat_id, a["id"])

            # Changed before confirm: the card's detail is refused.
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}", "style": "tags"})
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                                      json={"expected_count": 1, "choice": {}, "detail": p["detail"]})
            assert r.status_code == 409 and "changed since the card" in r.text

            # Changed after confirm, while the job waits: the job refuses.
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], 1)
            assert r.status_code == 200, r.text
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}", "style": "booru"})
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "Nothing was captioned" in row.error
            async with env.Session() as db:
                jobs = (await db.execute(select(BackgroundJob).where(BackgroundJob.job_type == "caption"))).scalars().all()
            assert jobs == []

    run(scenario())


def test_a_model_gone_after_confirm_captions_nothing(fake_llm, tmp_path, monkeypatch):
    """Ollama stopping between confirm and the job: its model is no longer offered. (A
    provider deleted or edited in that gap is caught earlier, by the pinned
    `providers_key`, in the test above.)"""
    from backend.ml import ollama_captioner

    listed = [{"id": "ollama:llava", "name": "llava", "size_mb": 0}]

    async def fake_list():
        return list(listed)

    monkeypatch.setattr(ollama_captioner, "list_vision_models", fake_list)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            assert "ollama:llava" in _options(await _preview(env, chat_id, a["id"]))
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], 1, {"model": "ollama:llava"})
            assert r.status_code == 200, r.text
            listed.clear()  # Ollama stopped
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "no longer offered" in row.error and row.version_id

    run(scenario())


def test_a_provider_moved_off_the_machine_after_the_card_captions_nothing(fake_llm, tmp_path):
    """Ruling 13's warning is pinned: a provider edited to a remote host, or marked
    billed, keeps its option's value, so the check is on what the warning rests on."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}"})
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            p = await _preview(env, chat_id, a["id"])
            value = f"openai_compat:{prov['id']}:fake-chat"
            assert _options(p)[value]["warning"] is None

            # Marked billed between the card and confirm: confirm refuses the card.
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})
            assert r.status_code == 200, r.text
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                                      json={"expected_count": 1, "choice": {}, "detail": p["detail"]})
            assert r.status_code == 409 and "changed since the card" in r.text
            p = await _preview(env, chat_id, a["id"])
            assert _options(p)[value]["warning"] == "Each image is a paid call to this provider."

            # Moved to a remote host after confirm, while the job waits: nothing is sent.
            gate = await _hold_worker(env)
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                                      json={"expected_count": 1, "choice": {}, "detail": p["detail"]})
            assert r.status_code == 200, r.text
            r2 = await env.client.patch(f"{API}/providers/{prov['id']}", json={"base_url": "https://api.example.com/v1"})
            assert r2.status_code == 200, r2.text
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "a provider's settings changed" in row.error
            async with env.Session() as db:
                jobs = (await db.execute(select(BackgroundJob).where(BackgroundJob.job_type == "caption"))).scalars().all()
            assert jobs == []

    run(scenario())


def test_a_style_with_no_prompt_of_its_own_says_so(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env)
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}", "style": "danbooru"})
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            opts = _options(await _preview(env, chat_id, a["id"]))
            assert opts[f"openai_compat:{prov['id']}:fake-chat"]["note"] == (
                "Style: detailed, since it has no danbooru style.")
            # JoyCaption has a danbooru style of its own; Florence-2 does not.
            assert opts["florence2_large"]["note"] == "Style: short, since it has no danbooru style."

    run(scenario())


def test_an_empty_id_list_never_reaches_the_caption_job(monkeypatch):
    """`start_caption_job` widens an empty list to the whole dataset."""
    from backend.routers import captioning

    calls = []

    async def fake(*args, **kwargs):
        calls.append(args)
        return {"job_id": "x"}

    monkeypatch.setattr(captioning, "start_caption_job", fake)
    out = run(analyst_actions._caption_execute(None, "ds", None, [], {"model": "florence2_large"},
                                               action_id=1, confirmed={}))
    assert out.status == "stale" and calls == []


def test_caption_uncaptioned_drops_previous_caption_prompt_and_says_so(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _save_setup(env, {
                "selectedModel": f"openai_compat:{prov['id']}",
                "customPrompt": "Audit this draft:\n\n{previous_caption}\n\nRemove invented claims.",
            })
            (a,) = await _propose(env, fake_llm, chat_id, "caption_uncaptioned uncaptioned")
            p = await _preview(env, chat_id, a["id"])
            notes = " ".join(p["detail"]["notes"])
            assert "{previous_caption}" in notes and "style prompt runs instead" in notes
            assert "Audit this draft" not in notes
            # Non-prompt models don't claim "your saved prompt is not used" when it's already dropped.
            assert "your saved prompt is not used" not in _options(p)["florence2_large"]["note"]

            r = await _confirm(env, chat_id, a["id"], 1)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done"
            caption_job_id = row.result["caption_job_id"]
            assert (await wait_for_job(env, caption_job_id))["status"] == "completed"
            cfg = (await _job_row(env, caption_job_id)).config
            assert cfg["custom_prompt"] == ""
            assert all("Audit this draft" not in str(q["json"]) for q in fake_llm.requests)

    run(scenario())
