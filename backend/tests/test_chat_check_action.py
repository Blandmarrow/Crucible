"""The analyst's `check_captions` action (M12 phase 5b-4): the caption check the Captioning
page's panel runs, on the `captions_unchecked` finding's images. Its model is a card choice
from the providers that may receive images and the models that passed their logprobs
probe; the card starts on the configuration most of the dataset's current verdicts came
from, else the measured one (the user's ruling 15 of 2026-12-08). The record is
docs/dev/analyst/action-kinds.md § `check_captions`.

The check runs for real against the fake LLM, which answers a logprobs request "yes" and
"no" for a caption carrying `[[fake:no]]`.
"""
import pytest
from sqlalchemy import select

from backend.models import BackgroundJob, OpenAIProvider
from backend.services import analyst_actions
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.tests.test_caption_check_options import _probe
from backend.tests.test_chat_actions import _action, _confirm, _hold_worker, _preview, _versioning
from backend.tests.test_chat_file_actions import _images, _patch, _propose, _restore, _upload
from backend.tests.test_chat_send import _setup
from backend.utils import caption_hash

MODEL = "fake-chat"
LINE = "check_captions [[finding:captions_unchecked]]"
FAKE_CHAT = "fake-chat · thinking off · 1024px"
GEMMA = "gemma-4-31b-it · thinking off · 1024px"
# The split and its notes count a model at an image side, thinking on or off together.
FAKE_CHAT_SIDE = "fake-chat · 1024px"
GEMMA_SIDE = "gemma-4-31b-it · 1024px"


async def _checked(env, *, b_caption: str = "[[fake:no]] a blue car") -> tuple[dict, dict, str]:
    """A dataset where a real check answered a.png "yes" and b.png is captioned and
    unchecked, so `captions_unchecked` counts 1; versioning on."""
    ds, prov, chat_id = await _setup(env)
    await _versioning(env, "auto")
    await _upload(env, ds["id"], ["b.png"])
    await _patch(env, ds["id"], {"a.png": {"caption_text": "a red square"}, "b.png": {"caption_text": b_caption}})
    await _probe(env, prov["id"], {MODEL: (True, "off")})
    imgs = await _images(env, ds["id"])
    r = await env.client.post(f"{API}/captioning/check", json={
        "dataset_id": ds["id"], "provider_id": prov["id"], "model": MODEL, "image_ids": [imgs["a.png"].id]})
    assert r.status_code == 200, r.text
    assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
    return ds, prov, chat_id


def _verdict(config: str, text: str = "a caption") -> dict:
    """Columns for a current verdict written straight onto a row."""
    return {"caption_text": text, "caption_match_verdict": "yes", "caption_match_logodds": 2.0,
            "caption_match_model": config, "caption_match_hash": caption_hash(text)}


async def _remote(env, models: dict, name: str = "remote") -> str:
    """A remote provider the user let receive images, its probe entries as given."""
    r = await env.client.post(f"{API}/providers/", json={
        "name": name, "base_url": "https://api.example.com/v1", "api_key": "k", "default_model": "m",
        "send_images": True})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    await _probe(env, pid, models)
    return pid


def _choice(p: dict) -> dict:
    (choice,) = p["choices"]
    assert choice["key"] == "model"
    return choice


def _options(p: dict) -> dict[str, dict]:
    return {o["value"]: o for o in _choice(p)["options"]}


async def _confirm_card(env, chat_id: str, aid: int, p: dict):
    """Confirm as the card does, sending the preview's count and detail."""
    return await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/confirm",
                                 json={"expected_count": p["count"], "choice": {}, "detail": p["detail"]})


async def _check_jobs(env) -> list[BackgroundJob]:
    async with env.Session() as db:
        return list((await db.execute(
            select(BackgroundJob).where(BackgroundJob.job_type == "caption_check")
            .order_by(BackgroundJob.created_at))).scalars().all())


def test_check_captions_checks_the_unchecked_and_restores(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _checked(env)
            before = (await _images(env, ds["id"]))["a.png"].caption_match_at
            (a,) = await _propose(env, fake_llm, chat_id, LINE)
            assert (a["action"], a["finding_id"], a["count_at_proposal"]) == ("check_captions", "captions_unchecked", 1)
            assert a["title"] == "Check 1 caption against its image"

            p = await _preview(env, chat_id, a["id"])
            assert (p["count"], p["refusals"]) == (1, [])
            value = f"{prov['id']}:{MODEL}"
            # The configuration that made the dataset's one current verdict (ruling 15).
            assert _choice(p)["default"] == value and _choice(p)["note"] is None
            opt = _options(p)[value]
            assert opt["label"] == f"{prov['name']} · {MODEL}"
            assert opt["note"] == f"Writes verdicts as {FAKE_CHAT}. Made 1 current verdict."
            assert opt["warning"] is None  # localhost, and not billed
            assert "current verdicts are kept" in " ".join(p["detail"]["notes"])

            r = await _confirm_card(env, chat_id, a["id"], p)
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id and row.choice == {"model": value}
            job_id = row.result["check_job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job

            imgs = await _images(env, ds["id"])
            (check,) = [j for j in await _check_jobs(env) if j.id == job_id]
            assert check.config["image_ids"] == [imgs["b.png"].id] and check.config["analyst_action_id"] == a["id"]
            assert check.label.startswith("Analyst: ")
            assert (check.result_data["checked"], check.result_data["no"]) == (1, 1)
            assert imgs["b.png"].caption_match_verdict == "no"
            assert imgs["b.png"].caption_match_model == FAKE_CHAT
            # The current verdict is left alone.
            assert imgs["a.png"].caption_match_verdict == "yes" and imgs["a.png"].caption_match_at == before

            await _restore(env, ds["id"], row.version_id)
            imgs = await _images(env, ds["id"])
            assert imgs["b.png"].caption_match_verdict is None
            assert imgs["a.png"].caption_match_verdict == "yes"

    run(scenario())


def test_the_options_are_passed_models_of_providers_that_send_images(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _checked(env)
            remote = await _remote(env, {"gemma-4-31b-it": (True, "off"), "broken": (False, None)})
            r = await env.client.post(f"{API}/providers/", json={
                "name": "off", "base_url": "http://localhost:9/v1", "api_key": "k", "default_model": "m",
                "send_images": False})
            assert r.status_code == 201, r.text
            off = r.json()["id"]
            await _probe(env, off, {"m": (True, "off")})

            (a,) = await _propose(env, fake_llm, chat_id, LINE)
            p = await _preview(env, chat_id, a["id"])
            # The failed model, the provider with images off, and the provider's unprobed
            # default model are all left out.
            assert set(_options(p)) == {f"{prov['id']}:{MODEL}", f"{remote}:gemma-4-31b-it"}
            gemma = _options(p)[f"{remote}:gemma-4-31b-it"]
            assert gemma["note"] == f"Writes verdicts as {GEMMA}. Measured: recommended."
            assert gemma["warning"] == ("Sends the images to api.example.com, off this machine, "
                                        "and each image is a paid call.")
            # The configuration the dataset's verdicts came from wins over the measured one.
            assert _choice(p)["default"] == f"{prov['id']}:{MODEL}"

            # Confirm refuses a model the server did not offer.
            r = await _confirm(env, chat_id, a["id"], 1, {"model": f"{remote}:broken"})
            assert r.status_code == 422, r.text

    run(scenario())


def test_the_card_falls_back_to_the_measured_model_then_to_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _checked(env)
            remote = await _remote(env, {"gemma-4-31b-it": (True, "off"), "alpha": (True, "on")})
            (a,) = await _propose(env, fake_llm, chat_id, LINE)

            # Two configurations made current verdicts: the note gives the split, and the
            # one that made more is picked.
            await _upload(env, ds["id"], ["c.png", "d.png"])
            await _patch(env, ds["id"], {"c.png": _verdict(GEMMA, "c"), "d.png": _verdict(GEMMA, "d")})
            p = await _preview(env, chat_id, a["id"])
            assert _choice(p)["default"] == f"{remote}:gemma-4-31b-it"
            assert _choice(p)["note"] == f"Current verdicts: 2 from {GEMMA_SIDE}, 1 from {FAKE_CHAT_SIDE}."

            # The most-used configuration no longer offered: the measured one stands in.
            await _patch(env, ds["id"], {"c.png": _verdict(FAKE_CHAT, "c"), "d.png": _verdict(FAKE_CHAT, "d")})
            await _probe(env, prov["id"], {})
            p = await _preview(env, chat_id, a["id"])
            assert _choice(p)["default"] == f"{remote}:gemma-4-31b-it"
            assert _choice(p)["note"] == f"Most current verdicts came from {FAKE_CHAT_SIDE}, which is not offered now."

            # Neither: the user picks.
            await _probe(env, remote, {"alpha": (True, "on")})
            p = await _preview(env, chat_id, a["id"])
            assert _choice(p)["default"] is None
            assert list(_options(p)) == [f"{remote}:alpha"]
            assert _options(p)[f"{remote}:alpha"]["note"] == "Writes verdicts as alpha · thinking on · 1024px."

    run(scenario())


def test_the_card_prefers_a_local_provider_and_reads_a_verdict_by_model(fake_llm, tmp_path):
    """Two providers offering one model: the card starts on the local, unpaid one, even
    when the paid one sorts first. A verdict labelled thinking on (the model thought
    although its probe said it need not) still counts for that model."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _checked(env)
            paid = await _remote(env, {MODEL: (True, "off")}, name="a-paid")  # sorts before "pNone"
            await _upload(env, ds["id"], ["c.png", "d.png"])
            thought = "fake-chat · thinking on · 1024px"
            await _patch(env, ds["id"], {"c.png": _verdict(thought, "c"), "d.png": _verdict(GEMMA, "d")})
            (a,) = await _propose(env, fake_llm, chat_id, LINE)
            p = await _preview(env, chat_id, a["id"])
            assert list(_options(p))[0] == f"{paid}:{MODEL}"  # the panel's order is kept
            assert _choice(p)["default"] == f"{prov['id']}:{MODEL}"
            assert _choice(p)["note"] == f"Current verdicts: 2 from {FAKE_CHAT_SIDE}, 1 from {GEMMA_SIDE}."
            assert _options(p)[f"{prov['id']}:{MODEL}"]["note"].endswith("Made 2 current verdicts.")

            # The measured fallback prefers the local provider too.
            await _probe(env, prov["id"], {"gemma-4-31b-it": (True, "off")})
            await _probe(env, paid, {"gemma-4-31b-it": (True, "off")})
            await _patch(env, ds["id"], {"d.png": _verdict(thought, "d")})
            p = await _preview(env, chat_id, a["id"])
            assert _choice(p)["default"] == f"{prov['id']}:gemma-4-31b-it"

    run(scenario())


def test_nothing_that_can_check_is_a_refusal(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            # One verdict, written straight onto the row, so the finding exists.
            await _patch(env, ds["id"], {"a.png": _verdict(FAKE_CHAT), "b.png": {"caption_text": "unchecked"}})
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"send_images": False})
            assert r.status_code == 200, r.text
            (a,) = await _propose(env, fake_llm, chat_id, LINE)

            p = await _preview(env, chat_id, a["id"])
            assert p["choices"] == []
            (refusal,) = p["refusals"]
            assert refusal.startswith("No provider can check captions yet")
            assert refusal.endswith("(1 provider has Send images off.)")
            r = await _confirm_card(env, chat_id, a["id"], p)
            assert r.status_code == 409 and "No provider can check captions yet" in r.text
            assert (await _action(env, a["id"])).status == "pending"

    run(scenario())


def test_a_provider_changed_before_or_after_confirm_checks_nothing(fake_llm, tmp_path):
    """The options are pinned as `providers_key` pins caption_uncaptioned's: a probe re-run
    in another mode, or a provider marked billed, changes what the card's choice rests on."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _checked(env)
            await _probe(env, prov["id"], {MODEL: (True, "off"), "fake-vision": (True, "off")})
            (a,) = await _propose(env, fake_llm, chat_id, LINE)
            p = await _preview(env, chat_id, a["id"])

            # Another model's probe re-run with thinking on, before confirm: refused.
            await _probe(env, prov["id"], {MODEL: (True, "off"), "fake-vision": (True, "on")})
            r = await _confirm_card(env, chat_id, a["id"], p)
            assert r.status_code == 409 and "changed since the card" in r.text
            assert (await _action(env, a["id"])).status == "pending"

            # Marked billed after confirm, while the job waits: nothing is sent.
            p = await _preview(env, chat_id, a["id"])
            gate = await _hold_worker(env)
            r = await _confirm_card(env, chat_id, a["id"], p)
            assert r.status_code == 200, r.text
            r2 = await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})
            assert r2.status_code == 200, r2.text
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "Nothing was checked" in row.error and row.version_id
            assert len(await _check_jobs(env)) == 1  # only `_checked`'s own

    run(scenario())


def test_an_empty_id_list_never_reaches_the_check(monkeypatch):
    from backend.services import caption_check

    async def boom(*_a, **_k):
        raise AssertionError("start_caption_check was called")

    monkeypatch.setattr(caption_check, "start_caption_check", boom)
    out = run(analyst_actions._check_execute(None, "ds", None, [], {"model": "x"}, action_id=1, confirmed={}))
    assert out.status == "stale"


def test_confirmed_unchecked_model_runs_when_another_model_becomes_verified(fake_llm, tmp_path):
    """Finding 6: confirming check_captions on an unchecked model m1 still executes even if
    another model m2 becomes verified while m1 stays unchecked."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _patch(env, ds["id"], {"a.png": {"caption_text": "[[fake:no]] a blue car"}})

            (a,) = await _propose(env, fake_llm, chat_id, "check_captions all")
            # Clear vision & logprobs so `MODEL` is unchecked before preview.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                row.vision_probe = {}
                row.logprobs_probe = {}
                await db.commit()

            p = await _preview(env, chat_id, a["id"])
            value = f"{prov['id']}:{MODEL}"
            assert value in _options(p)
            assert "Checks vision and logprobs automatically on start." in _options(p)[value]["note"]

            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], p["count"], {"model": value}, detail=p["detail"])
            assert r.status_code == 200, r.text
            # Another model passes both probes while our picked model stays unchecked.
            await _probe(env, prov["id"], {"other-vision": (True, "off")})
            gate.set()

            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert row.status == "done", (row.status, row.error)
            check_job = await wait_for_job(env, row.result["check_job_id"])
            assert check_job["status"] == "completed", check_job
            imgs = await _images(env, ds["id"])
            assert imgs["a.png"].caption_match_verdict == "no"

    run(scenario())


@pytest.mark.parametrize(
    "patch_body",
    [
        {"billed": True},
        {"max_image_px": 512},
        {"base_url": "https://api.example.com/v1", "send_images": True},
    ],
)
def test_confirmed_unchecked_model_fails_on_provider_settings_change(fake_llm, tmp_path, patch_body):
    """Changing provider settings (billed, max_image_px, or URL host) after confirming an
    unchecked model still aborts cleanly with nothing checked."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _patch(env, ds["id"], {"a.png": {"caption_text": "a red square"}})

            (a,) = await _propose(env, fake_llm, chat_id, "check_captions all")
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                row.vision_probe = {}
                row.logprobs_probe = {}
                await db.commit()

            p = await _preview(env, chat_id, a["id"])
            value = f"{prov['id']}:{MODEL}"

            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], p["count"], {"model": value}, detail=p["detail"])
            assert r.status_code == 200, r.text
            r_patch = await env.client.patch(f"{API}/providers/{prov['id']}", json=patch_body)
            assert r_patch.status_code == 200, r_patch.text
            gate.set()

            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "failed"
            row = await _action(env, a["id"])
            assert row.status == "failed" and "Nothing was checked" in row.error
            assert await _check_jobs(env) == []

    run(scenario())
