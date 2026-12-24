"""The analyst's upscale action (M12 follow-up batch D3): the Upscale page's own job on
`low_resolution`, a filter or images; the model a card choice from the models folder;
Replace pre-selected and Copy offered; each result shrunk to the dataset's target short
side; and, with the snapshot setting off, the card asking whether to snapshot before it
overwrites the originals. The rulings are decision 21's batch D amendment, rulings 6 and 7;
the record is docs/dev/analyst/action-image-jobs.md § upscale.

The job itself is replaced by a recorder, as the score job is in test_chat_actions.py: it
needs torch, which CI lacks. The resize rule is tested on its own, with Pillow alone.
"""
from types import SimpleNamespace as NS

from sqlalchemy import select

from backend.models import DatasetVersion
from backend.services import analyst_actions, upscale_job
from backend.tests.conftest import api_env, run, wait_for_job
from backend.tests.test_chat_action_snapshot import _snapshot_setting
from backend.tests.test_chat_actions import _action, _confirm, _hold_worker, _preview, _versioning
from backend.tests.test_chat_file_actions import _propose
from backend.tests.test_chat_send import _setup


def _models(tmp_path, monkeypatch, *names: str):
    """A models folder holding empty files: the scan reads names, never the weights."""
    from backend.config import settings

    folder = tmp_path / "upscale_models"
    folder.mkdir(exist_ok=True)
    for n in names:
        (folder / n).write_bytes(b"")
    monkeypatch.setattr(settings, "upscale_models_dir", folder)
    return folder


def _record(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    async def fake(db, **kwargs):
        versions = (await db.execute(
            select(DatasetVersion.id).where(DatasetVersion.source == "analyst_action"))).scalars().all()
        calls.append({**kwargs, "versions": list(versions)})
        return NS(id=f"recorded-upscale-{len(calls)}")

    monkeypatch.setattr(upscale_job, "start_upscale_job", fake)
    return calls


async def _upscale_card(env, fake_llm, chat_id: str, line: str = "upscale low_resolution") -> dict:
    (a,) = await _propose(env, fake_llm, chat_id, line)
    assert a["action"] == "upscale", a
    return a


def test_the_shrink_never_enlarges():
    from PIL import Image

    from backend.ml.upscaler import _shrink_to_short_side

    assert _shrink_to_short_side(Image.new("RGB", (2048, 1024)), 512).size == (1024, 512)
    assert _shrink_to_short_side(Image.new("RGB", (1000, 3000)), 500).size == (500, 1500)
    small = Image.new("RGB", (300, 200))
    assert _shrink_to_short_side(small, 512) is small


def test_no_model_installed_is_a_refusal(fake_llm, tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch)
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            a = await _upscale_card(env, fake_llm, chat_id)
            p = await _preview(env, chat_id, a["id"])
            assert p["choices"] == []
            assert any("No upscale model is installed" in r for r in p["refusals"])
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"])
            assert r.status_code == 409 and "No upscale model is installed" in r.json()["detail"]
            assert calls == []

    run(scenario())


def test_the_card_offers_the_models_and_runs_the_upscale_job(fake_llm, tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch, "4x_test.pth")
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            a = await _upscale_card(env, fake_llm, chat_id)
            assert a["title"] == "Upscale 1 image below the target resolution"
            p = await _preview(env, chat_id, a["id"])
            model, mode = p["choices"]
            assert model["key"] == "model" and model["default"].endswith("4x_test.pth")
            # A 16 px image times 4 is still short of 1024.
            assert model["options"][0]["note"] == "4x: 1 image would still be below 1024 px."
            assert mode["default"] == "replace"
            assert p["detail"]["target_short_side"] == 1024
            # The setting is on: a snapshot, whichever mode.
            assert p["snapshot_key"] == "mode" and p["snapshot_plans"] == {"replace": [True], "copy": [True]}

            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=True)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id is not None
            assert row.result["upscale_job_id"] == "recorded-upscale-1" and row.result["mode"] == "replace"
            (call,) = calls
            assert call["replace"] is True and call["target_short_side"] == 1024
            assert call["config"]["analyst_action_id"] == a["id"] and call["config"]["target_short_side"] == 1024
            assert call["versions"] == [row.version_id]
            assert call["label"] == "Analyst: Upscale 1 image"

    run(scenario())


def test_with_the_setting_off_an_in_place_upscale_asks(fake_llm, tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch, "4x_test.pth")
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _snapshot_setting(env, False)
            first = await _upscale_card(env, fake_llm, chat_id)
            p = await _preview(env, chat_id, first["id"])
            # Replace asks, with both plans; copy follows the setting.
            assert p["snapshot_plans"] == {"replace": [True, False], "copy": [False]}
            assert p["refusals"] == []
            # No button pressed: the server will not pick for the user.
            r = await _confirm(env, chat_id, first["id"], 1, detail=p["detail"])
            assert r.status_code == 409 and "Pick whether to take a snapshot" in r.json()["detail"]
            # "Upscale without a snapshot".
            r = await _confirm(env, chat_id, first["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            assert (await _action(env, first["id"])).version_id is None

            # "Snapshot, then upscale", on a second card.
            second = await _upscale_card(env, fake_llm, chat_id)
            p = await _preview(env, chat_id, second["id"])
            r = await _confirm(env, chat_id, second["id"], 1, detail=p["detail"], snapshot=True)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            assert (await _action(env, second["id"])).version_id is not None
            assert [c["versions"] == [] for c in calls] == [True, False]

    run(scenario())


def test_with_versioning_off_only_without_is_left(fake_llm, tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch, "4x_test.pth")
    _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _snapshot_setting(env, False)
            a = await _upscale_card(env, fake_llm, chat_id)
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot_plans"] == {"replace": [False], "copy": [False]}
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=True)
            assert r.status_code == 409 and r.json()["detail"] == analyst_actions.SNAPSHOT_CHANGED_MSG
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=False)
            assert r.status_code == 200, r.text

    run(scenario())


def test_with_the_setting_on_and_versioning_off_it_is_refused(fake_llm, tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch, "4x_test.pth")
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            a = await _upscale_card(env, fake_llm, chat_id)
            p = await _preview(env, chat_id, a["id"])
            # The card shows the refusal for the mode picked; the list stays empty, since
            # which mode is picked is the card's.
            assert p["snapshot_plans"] == {"replace": [True], "copy": [True]}
            assert p["snapshot_refusal"] == analyst_actions.VERSIONING_OFF_MSG and p["refusals"] == []
            for mode in ("replace", "copy"):
                r = await _confirm(env, chat_id, a["id"], 1, {"model": p["choices"][0]["default"], "mode": mode},
                                   detail=p["detail"], snapshot=True)
                assert r.status_code == 409 and r.json()["detail"] == analyst_actions.VERSIONING_OFF_MSG
            assert calls == []

    run(scenario())


def test_copy_mode_and_a_filter_scope(fake_llm, tmp_path, monkeypatch):
    _models(tmp_path, monkeypatch, "2x_a.pth", "4x_b.safetensors")
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            from backend.tests.test_chat_label_action import _filter_number

            f = await _filter_number(env, chat_id, {"captioned": False})
            a = await _upscale_card(env, fake_llm, chat_id, f"upscale filter:{f}")
            assert a["title"] == "Upscale 1 image"
            p = await _preview(env, chat_id, a["id"])
            # Two models: none pre-selected, so Confirm waits for a pick.
            assert p["choices"][0]["default"] is None
            assert "scope_key" in p["detail"]
            picked = next(o["value"] for o in p["choices"][0]["options"] if o["value"].endswith("4x_b.safetensors"))
            r = await _confirm(env, chat_id, a["id"], 1, {"model": picked, "mode": "copy"}, detail=p["detail"],
                               snapshot=True)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            (call,) = calls
            assert call["replace"] is False and call["model_path"] == picked

    run(scenario())


def test_a_model_removed_before_the_job_upscales_nothing(fake_llm, tmp_path, monkeypatch):
    folder = _models(tmp_path, monkeypatch, "4x_test.pth")
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            a = await _upscale_card(env, fake_llm, chat_id)
            p = await _preview(env, chat_id, a["id"])
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=True)
            assert r.status_code == 200, r.text
            (folder / "4x_test.pth").unlink()
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "failed" and "no longer in the models folder" in row.error
            assert calls == []

    run(scenario())


def test_images_already_at_the_target_are_left_out(fake_llm, tmp_path, monkeypatch):
    # A filter can hold an image past the target: upscaling it only to shrink it back
    # would overwrite it smaller or lossier than it was (the Opus review of PR #240).
    _models(tmp_path, monkeypatch, "4x_test.pth")
    calls = _record(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            from backend.tests.conftest import png_bytes, upload_image
            from backend.tests.test_chat_label_action import _filter_number

            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            big = await upload_image(env, ds["id"], name="big.png", data=png_bytes(size=(1600, 1200)))
            f = await _filter_number(env, chat_id, {})
            a = await _upscale_card(env, fake_llm, chat_id, f"upscale filter:{f}")
            assert a["count_at_proposal"] == 1 and a["title"] == "Upscale 1 image"
            p = await _preview(env, chat_id, a["id"])
            assert big["id"] not in p["sample_ids"] and len(p["sample_ids"]) == 1
            assert any("already at the target are left out" in n for n in p["detail"]["notes"])
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"], snapshot=True)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            assert big["id"] not in calls[0]["image_ids"] and len(calls[0]["image_ids"]) == 1

    run(scenario())
