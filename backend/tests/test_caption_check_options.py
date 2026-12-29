"""What the caption check's panel reads (M12 phase 5b-3): `GET /captioning/check/options`,
the measured-configuration mark, the providers' shared warning wording, and the verdict on
`GET /images/{id}`. The job itself is `test_caption_check.py`'s.
"""
from datetime import datetime

from backend.models import Image, OpenAIProvider
from backend.services.analyst_actions import _option_warning
from backend.services.caption_check import MEASURED_SIDE, is_measured
from backend.services.caption_setup import ModelOption
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.utils import caption_hash


async def _provider(env, name, base_url, **body) -> str:
    r = await env.client.post(f"{API}/providers/", json={
        "name": name, "base_url": base_url, "api_key": "sk-test", "default_model": "m", **body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _probe(env, pid, entries: dict, *, vision: bool = True):
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, pid)
        row.logprobs_probe = {
            model: {"ok": ok, "checked_at": "2026-12-08T00:00:00+00:00", "detail": "d", "thinking": thinking}
            for model, (ok, thinking) in entries.items()}
        if vision:
            row.vision_probe = {
                model: {"ok": True, "checked_at": "2026-12-08T00:00:00+00:00", "detail": "d"}
                for model, (ok, _thinking) in entries.items() if ok
            }
        await db.commit()


def test_is_measured_reads_the_model_however_the_server_spells_it():
    for name in ("gemma-4-31b-it", "google/gemma-4-31B-it-Q4_K_M.gguf", "gemma4:31b", "Gemma 4 31B"):
        assert is_measured(name, "off", MEASURED_SIDE), name
    assert not is_measured("gemma-4-31b-it", "on", MEASURED_SIDE)    # thinking on was not measured
    assert not is_measured("gemma-4-31b-it", None, MEASURED_SIDE)
    assert not is_measured("gemma-4-31b-it", "off", 512)              # nor a smaller image
    assert not is_measured("gemma-4-12b-it", "off", MEASURED_SIDE)
    assert not is_measured("qwen3.8-27b", "off", MEASURED_SIDE)


def test_the_options_list_only_providers_that_send_images(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            local = await _provider(env, "b-local", "http://127.0.0.1:9/v1")
            await _provider(env, "c-remote", "https://api.example.com/v1")
            opted = await _provider(env, "a-opted", "https://api.example.com/v1", send_images=True)
            await _provider(env, "d-off", "http://localhost:9/v1", send_images=False)
            await _probe(env, local, {"zeta": (False, None), "gemma-4-31b-it": (True, "off"),
                                      "alpha": (True, "on")})

            r = await env.client.get(f"{API}/captioning/check/options")
            assert r.status_code == 200, r.text
            data = r.json()
            assert [p["id"] for p in data["providers"]] == [opted, local]  # by name
            assert data["images_off"] == 2

            o, lo = data["providers"]
            # A remote provider defaults to billed, so both halves of the warning show.
            assert (o["host"], o["is_remote"], o["is_billed"]) == ("api.example.com", True, True)
            assert o["warning"] == ("Sends the images to api.example.com, off this machine, "
                                    "and each image is a paid call.")
            assert o["models"] == []
            assert lo["warning"] is None and lo["side"] == MEASURED_SIDE and lo["default_model"] == "m"
            # Passed first, measured first among them, then by name; a failure is still listed.
            assert [(m["model"], m["ok"], m["measured"]) for m in lo["models"]] == [
                ("gemma-4-31b-it", True, True), ("alpha", True, False), ("zeta", False, False)]
            assert lo["models"][1]["thinking"] == "on"
    run(scenario())


def test_a_smaller_image_cap_is_not_the_measured_configuration(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _provider(env, "p", "http://127.0.0.1:9/v1", max_image_px=512)
            await _probe(env, pid, {"gemma-4-31b-it": (True, "off")})
            (p,) = (await env.client.get(f"{API}/captioning/check/options")).json()["providers"]
            assert p["side"] == 512 and p["models"][0]["measured"] is False
    run(scenario())


def test_the_caption_card_keeps_its_three_warnings():
    def w(remote, billed):
        return _option_warning(ModelOption("v", "l", is_remote=remote, is_billed=billed, host="h.example"))
    assert w(True, True) == "Sends the images to h.example, off this machine, and each image is a paid call."
    assert w(True, False) == "Sends the images to h.example, off this machine."
    assert w(False, True) == "Each image is a paid call to this provider."
    assert w(False, False) is None


def test_the_image_shows_its_verdict_and_when_it_went_stale(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("v")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))

            body = (await env.client.get(f"{API}/images/{img['id']}")).json()
            assert body["caption_match_verdict"] is None and body["caption_match_stale"] is False
            assert "caption_hash" not in body and "caption_match_hash" not in body

            async with env.Session() as db:
                row = await db.get(Image, img["id"])
                row.caption_text = "a cat"
                row.caption_match_verdict, row.caption_match_logodds = "no", -2.31
                row.caption_match_model = "m · thinking off · 768px"
                row.caption_match_hash = caption_hash("a cat")
                row.caption_match_at = datetime(2026, 12, 8, 12, 0)
                await db.commit()
            body = (await env.client.get(f"{API}/images/{img['id']}")).json()
            assert (body["caption_match_verdict"], body["caption_match_logodds"]) == ("no", -2.31)
            assert body["caption_match_model"] == "m · thinking off · 768px"
            assert body["caption_match_at"].startswith("2026-12-08T12:00")
            assert body["caption_match_stale"] is False

            async with env.Session() as db:
                (await db.get(Image, img["id"])).caption_text = "a dog"
                await db.commit()
            body = (await env.client.get(f"{API}/images/{img['id']}")).json()
            assert body["caption_match_verdict"] == "no" and body["caption_match_stale"] is True

            # Cleared since: `caption_match_clause("stale")` needs a caption, and so does this.
            async with env.Session() as db:
                (await db.get(Image, img["id"])).caption_text = ""
                await db.commit()
            body = (await env.client.get(f"{API}/images/{img['id']}")).json()
            assert body["caption_match_stale"] is False
    run(scenario())
