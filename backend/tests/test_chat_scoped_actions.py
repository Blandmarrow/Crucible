"""Decision 25 Step 10: `score`, `move_to_rejects`, and `check_captions` on any filter,
fixed image set, numbered image list, and `all` (where supported).

Verifies:
- `score` card multi-select `checks` and conditional `aesthetic_model`, `_filtered` on
  `images:` scopes, `scope_key` pinning, and finding cards surviving late uploads;
- `move_to_rejects` excluding `all`, skipping already-in-`rejects/` images, setting
  `gate_reasons=["analyst_rejected"]`, export & kept-count exclusions, moving back out
  clearing `gate_rejected`/`gate_reasons`, label-rename survival, and snapshot restore;
- `check_captions` working on unchecked datasets, narrowing to `needs_check`, reporting
  skipped counts, `options_key` & filter `scope_key` drift refusals, `_in_flight` per
  scope and per chat for filter/image scopes, finding cards surviving late captions, and
  snapshot restore;
- `prompt_section` (including no-tools wording), `_past_actions_section` privacy for
  `move_to_rejects`, SQLite PK lookup plans in batch helpers, and thumbnails past the id cap.
"""
import uuid

import pytest
from sqlalchemy import event, func, insert, select

from backend.models import Image
from backend.services import analyst_actions, analyst_refs, image_filters, image_set_service
from backend.services.analyst_actions import ANALYST_REJECT_REASON, prompt_section
from backend.services.blueprint_service import NOT_KEPT_FLAGS
from backend.services.image_scope import flag_exclusions
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.tests.test_caption_check_options import _probe
from backend.tests.test_chat_actions import (
    _action,
    _confirm,
    _hold_worker,
    _preview,
    _record_score_jobs,
    _versioning,
)
from backend.tests.test_chat_check_action import LINE, MODEL, _check_jobs, _checked, _verdict
from backend.tests.test_chat_file_actions import _images, _patch, _propose, _restore, _upload
from backend.tests.test_chat_label_action import _filter_number, _numbers
from backend.tests.test_chat_send import _setup


async def _make_fixed_set(env, chat_id: str, ds_id: str, image_ids: list[str]) -> int:
    """Create a `ChatImageSet` and issue a `[[filter:N]]` pointing to it."""
    async with env.Session() as db:
        img_set = await image_set_service.create_set(
            db,
            chat_id=chat_id,
            dataset_id=ds_id,
            kind="make_set",
            recipe={"all_of": []},
            privacy_categories=["numbers"],
            members=[(iid, None, "keep", None, rank) for rank, iid in enumerate(image_ids)],
        )
        n = await analyst_refs.number_filter(db, chat_id, {"image_set": img_set.id})
        await db.commit()
        return n


async def _kept_count(env, ds_id: str, subfolder: str | None = None) -> int:
    """Kept count matching `blueprint_service.NOT_KEPT_FLAGS` via `flag_exclusions`."""
    async with env.Session() as db:
        q = select(func.count(Image.id)).where(Image.dataset_id == ds_id)
        if subfolder is not None:
            q = q.where(Image.subfolder == subfolder)
        for clause in flag_exclusions(list(NOT_KEPT_FLAGS)):
            q = q.where(clause)
        return int(await db.scalar(q) or 0)


# --- score on filter, image set, images, and all ---------------------------------


def test_score_on_filter_and_set_offers_checks_and_conditional_aesthetic_model(
    fake_llm, tmp_path, monkeypatch,
):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["s1.png", "s2.png"], subfolder="ep01")
            await _patch(env, ds["id"], {
                "s1.png": {"blur_score": 120.0, "noise_score": 1.0, "uniformity_score": 0.1,
                           "color_score": 0.5, "saturation_score": 0.5, "luminance_score": 0.5,
                           "aesthetic_score": 6.5, "aesthetic_model": "v2_5"},
            })
            f_sub = await _filter_number(env, chat_id, {"subfolder": "ep01"})
            (a,) = await _propose(env, fake_llm, chat_id, f"score filter:{f_sub}")
            assert (a["action"], a["scope_kind"], a["count_at_proposal"]) == ("score", "filter", 2)
            assert a["title"] == "Score 2 images"

            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 2 and p["refusals"] == []
            assert p["scope_words"] == f"filter {f_sub}"
            assert "checks" not in p["detail"]
            assert isinstance(p["detail"]["scope_key"], str)
            assert any(f"filter {f_sub}" in n for n in p["detail"]["notes"])

            # Two choices: multi-select `checks` (default None) + conditional `aesthetic_model`.
            assert [c["key"] for c in p["choices"]] == ["checks", "aesthetic_model"]
            checks_c, model_c = p["choices"]
            assert checks_c["multiple"] is True and checks_c["default"] is None
            assert [o["value"] for o in checks_c["options"]] == [
                "technical", "aesthetic", "watermark", "nsfw", "embeddings", "dino",
            ]
            assert "1 technical" in checks_c["note"] and "1 aesthetic" in checks_c["note"]
            assert model_c["when_key"] == "checks" and model_c["when_value"] == "aesthetic"
            # Pre-selects majority aesthetic model in scope (`v2_5`).
            assert model_c["default"] == "v2_5" and "1 v2_5" in model_c["note"]

            # Empty checks -> 422; unknown check -> 422.
            r = await _confirm(env, chat_id, a["id"], 2, {}, detail=p["detail"])
            assert r.status_code == 422
            r = await _confirm(env, chat_id, a["id"], 2, {"checks": "bogus"}, detail=p["detail"])
            assert r.status_code == 422

            # Confirm with technical + watermark + embeddings: no aesthetic_model required.
            r = await _confirm(
                env, chat_id, a["id"], 2,
                {"checks": "embeddings,technical,watermark"},
                detail=p["detail"],
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id
            # Canonical option order stored on choice & result.
            assert row.choice == {"checks": "technical,watermark,embeddings"}
            assert row.result["checks"] == ["technical", "watermark", "embeddings"]
            assert row.result["aesthetic_model"] is None

            body = calls[-1]["body"]
            imgs = await _images(env, ds["id"])
            assert set(body.image_ids) == {imgs["s1.png"].id, imgs["s2.png"].id}
            assert (body.run_technical, body.run_aesthetic, body.run_watermark,
                    body.run_nsfw, body.run_embeddings, body.run_dino) == (
                True, False, True, False, True, False,
            )

            # Fixed image set works the same way and honors aesthetic + dino.
            f_set = await _make_fixed_set(env, chat_id, ds["id"], [imgs["a.png"].id, imgs["s2.png"].id])
            (a2,) = await _propose(env, fake_llm, chat_id, f"score [[filter:{f_set}]]")
            p2 = await _preview(env, chat_id, a2["id"])
            assert p2["count"] == 2
            # Neither image in the set has an aesthetic score -> default None -> 422 without model.
            assert p2["choices"][1]["default"] is None
            r = await _confirm(env, chat_id, a2["id"], 2, {"checks": "aesthetic,dino"}, detail=p2["detail"])
            assert r.status_code == 422
            r = await _confirm(
                env, chat_id, a2["id"], 2,
                {"checks": "aesthetic,dino", "aesthetic_model": "laion"},
                detail=p2["detail"],
            )
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            body2 = calls[-1]["body"]
            assert set(body2.image_ids) == {imgs["a.png"].id, imgs["s2.png"].id}
            assert (body2.run_aesthetic, body2.aesthetic_model, body2.run_dino, body2.run_technical) == (
                True, "laion", True, False,
            )

    run(scenario())


def test_score_on_images_and_all_scopes_and_scope_key_drift(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png", "c.png"])
            # Score a.png with v2_5 and b.png with laion: `images:` scope for b.png alone
            # must see only b.png's split (`1 laion`), proving `_filtered` scopes `images:`.
            await _patch(env, ds["id"], {
                "a.png": {"aesthetic_score": 8.0, "aesthetic_model": "v2_5"},
                "b.png": {"aesthetic_score": 5.0, "aesthetic_model": "laion"},
            })
            nums = await _numbers(env, chat_id, ds["id"], ["b.png"])
            (a_img,) = await _propose(env, fake_llm, chat_id, f'score images:{nums["b.png"]}')
            p_img = await _preview(env, chat_id, a_img["id"])
            assert p_img["count"] == 1 and p_img["filter_spec"] is None
            assert p_img["choices"][1]["default"] == "laion"
            assert p_img["choices"][1]["note"] == "Scored now with 1 laion."

            # `score all` covers all 3 images.
            (a_all,) = await _propose(env, fake_llm, chat_id, "score all")
            p_all = await _preview(env, chat_id, a_all["id"])
            assert p_all["count"] == 3 and p_all["title"] == "Score 3 images"
            r = await _confirm(env, chat_id, a_all["id"], 3, {"checks": "nsfw"}, detail=p_all["detail"])
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            assert calls[-1]["body"].run_nsfw is True and len(calls[-1]["body"].image_ids) == 3

            # Scope-key drift: filter matches 1 image (`b.png`), swap subfolder to `c.png`
            # while job waits -> count stays 1, scope_key differs -> job fails, nothing scored.
            await _patch(env, ds["id"], {"b.png": {"subfolder": "swap"}})
            f_swap = await _filter_number(env, chat_id, {"subfolder": "swap"})
            (a_drift,) = await _propose(env, fake_llm, chat_id, f"score filter:{f_swap}")
            p_drift = await _preview(env, chat_id, a_drift["id"])
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a_drift["id"], 1, {"checks": "technical"}, detail=p_drift["detail"])
            assert r.status_code == 200, r.text
            await _patch(env, ds["id"], {"b.png": {"subfolder": ""}, "c.png": {"subfolder": "swap"}})
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed"
            row = await _action(env, a_drift["id"])
            assert row.status == "failed" and "changed between confirming" in row.error
            assert len(calls) == 1  # only `a_all` ran

    run(scenario())


# --- move_to_rejects on filter, image set, and images ----------------------------


def test_move_to_rejects_on_filter_sets_analyst_reason_excludes_export_kept_and_clears_on_move_out(
    fake_llm, tmp_path,
):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["p1.png", "p2.png"], subfolder="ep01")
            await _upload(env, ds["id"], ["already.png"], subfolder="rejects/ep01")
            await _patch(env, ds["id"], {
                "already.png": {"quality_flags": {"gate_rejected": True, "gate_reasons": ["is_blurry"]}},
            })

            # `move_to_rejects all` is refused at store (never reject whole dataset at once).
            assert await _propose(env, fake_llm, chat_id, "move_to_rejects all") == []

            # Filter matches ep01 + rejects/ep01 via subfolder=None (all images with blur is null
            # or an explicit fixed set containing both an active image and one already in rejects/).
            imgs = await _images(env, ds["id"])
            f_set = await _make_fixed_set(
                env, chat_id, ds["id"],
                [imgs["p1.png"].id, imgs["p2.png"].id, imgs["already.png"].id],
            )
            (a,) = await _propose(env, fake_llm, chat_id, f"move_to_rejects filter:{f_set}")
            assert (a["action"], a["scope_kind"], a["count_at_proposal"]) == ("move_to_rejects", "filter", 2)
            assert a["title"] == "Move 2 images to rejects/"

            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 2 and p["refusals"] == []
            assert p["filter_spec"]["in_rejects"] is False
            assert p["detail"]["folders"] == {"rejects/ep01": 2}
            assert any("1 image already in rejects/" in n for n in p["detail"]["notes"])

            # Before move: 3 kept images (a.png, p1.png, p2.png); export preview with
            # exclude_flags=gate_rejected includes all 3.
            assert await _kept_count(env, ds["id"]) == 3
            exp_before = (await env.client.get(
                f"{API}/export/preview/{ds['id']}", params={"exclude_flags": "gate_rejected"},
            )).json()
            assert exp_before["will_export"] == 3

            # Confirm move.
            r = await _confirm(env, chat_id, a["id"], 2, detail=p["detail"])
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id

            imgs = await _images(env, ds["id"])
            assert imgs["p1.png"].subfolder == "rejects/ep01"
            assert imgs["p2.png"].subfolder == "rejects/ep01"
            # Already-rejected image was never double-nested under rejects/rejects/...
            assert imgs["already.png"].subfolder == "rejects/ep01"
            for name in ("p1.png", "p2.png"):
                assert imgs[name].quality_flags["gate_rejected"] is True
                assert imgs[name].quality_flags["gate_reasons"] == [ANALYST_REJECT_REASON]

            # Export and kept count both leave the moved images out.
            assert await _kept_count(env, ds["id"]) == 1
            exp_after = (await env.client.get(
                f"{API}/export/preview/{ds['id']}", params={"exclude_flags": "gate_rejected"},
            )).json()
            assert exp_after["will_export"] == 1

            # Moving p1.png back out of rejects/ clears gate_rejected & gate_reasons and
            # restores it to exports and kept counts.
            mv = await env.client.post(f"{API}/images/batch/move-subfolder", json={
                "image_ids": [imgs["p1.png"].id], "subfolder": "ep01", "rename_on_move": False,
            })
            assert mv.status_code == 200, mv.text
            imgs = await _images(env, ds["id"])
            assert imgs["p1.png"].subfolder == "ep01"
            assert "gate_rejected" not in (imgs["p1.png"].quality_flags or {})
            assert "gate_reasons" not in (imgs["p1.png"].quality_flags or {})
            assert await _kept_count(env, ds["id"]) == 2
            exp_back = (await env.client.get(
                f"{API}/export/preview/{ds['id']}", params={"exclude_flags": "gate_rejected"},
            )).json()
            assert exp_back["will_export"] == 2

            # Snapshot restore brings everything back to before the move.
            await _restore(env, ds["id"], row.version_id)
            imgs = await _images(env, ds["id"])
            assert (imgs["p1.png"].subfolder, imgs["p2.png"].subfolder) == ("ep01", "ep01")
            assert "gate_rejected" not in (imgs["p2.png"].quality_flags or {})

    run(scenario())


def test_move_to_rejects_on_images_scope_and_all_already_in_rejects(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"], subfolder="rejects")
            nums = await _numbers(env, chat_id, ds["id"], ["a.png", "b.png"])

            (a,) = await _propose(env, fake_llm, chat_id, f'move_to_rejects images:{nums["a.png"]},{nums["b.png"]}')
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1 and p["filter_spec"] is None
            assert p["detail"]["folders"] == {"rejects": 1}
            assert any("1 image already in rejects/" in n for n in p["detail"]["notes"])

            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"])
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            imgs = await _images(env, ds["id"])
            assert imgs["a.png"].subfolder == "rejects"
            assert imgs["a.png"].quality_flags["gate_reasons"] == [ANALYST_REJECT_REASON]
            assert imgs["b.png"].subfolder == "rejects"

            # Proposing again when every image is already in rejects/ previews count 0 cleanly.
            (a2,) = await _propose(env, fake_llm, chat_id, f'move_to_rejects images:{nums["a.png"]}')
            p2 = await _preview(env, chat_id, a2["id"])
            assert p2["count"] == 0 and p2["refusals"]
            assert not any("Files them in ," in n for n in p2["detail"]["notes"])

    run(scenario())


# --- check_captions on filter, image set, images, and all ------------------------


def test_check_captions_on_filter_and_all_works_without_prior_verdicts_and_narrows_scope(
    fake_llm, tmp_path,
):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _probe(env, prov["id"], {MODEL: (True, "off")})
            await _upload(env, ds["id"], ["c1.png", "c2.png", "uncap.png"], subfolder="ep02")
            await _patch(env, ds["id"], {
                "a.png": {"caption_text": "outside folder"},
                "c1.png": {"caption_text": "[[fake:no]] wrong caption"},
                "c2.png": _verdict("fake-chat · thinking off · 768px", "already checked"),
                "uncap.png": {"caption_text": ""},
            })

            # Filter ep02 holds 3 images: 1 needs_check (c1), 1 current (c2), 1 uncaptioned.
            f_ep = await _filter_number(env, chat_id, {"subfolder": "ep02"})
            (a,) = await _propose(env, fake_llm, chat_id, f"check_captions filter:{f_ep}")
            assert (a["action"], a["scope_kind"], a["count_at_proposal"]) == ("check_captions", "filter", 1)
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1 and p["refusals"] == []
            assert p["filter_spec"]["caption_match"] == "needs_check"
            notes_joined = " ".join(p["detail"]["notes"])
            assert "1 uncaptioned image" in notes_joined and "1 image with a current verdict" in notes_joined

            value = f"{prov['id']}:{MODEL}"
            r = await _confirm(env, chat_id, a["id"], 1, {"model": value}, detail=p["detail"])
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id
            check_job = await wait_for_job(env, row.result["check_job_id"])
            assert check_job["status"] == "completed"

            imgs = await _images(env, ds["id"])
            assert imgs["c1.png"].caption_match_verdict == "no"
            assert imgs["c2.png"].caption_match_verdict == "yes"  # current verdict untouched
            assert imgs["a.png"].caption_match_verdict is None  # outside filter
            assert imgs["uncap.png"].caption_match_verdict is None

            # Restore clears c1's verdict.
            await _restore(env, ds["id"], row.version_id)
            imgs = await _images(env, ds["id"])
            assert imgs["c1.png"].caption_match_verdict is None

            # `check_captions all` on a dataset with zero prior verdicts (clear c2 too).
            await _patch(env, ds["id"], {
                "c2.png": {"caption_match_verdict": None, "caption_match_hash": None, "caption_match_model": None},
            })
            (a_all,) = await _propose(env, fake_llm, chat_id, "check_captions all")
            p_all = await _preview(env, chat_id, a_all["id"])
            # 3 captioned images (a, c1, c2), 1 uncaptioned skipped.
            assert p_all["count"] == 3 and p_all["filter_spec"] == {"caption_match": "needs_check"}
            r = await _confirm(env, chat_id, a_all["id"], 3, {"model": value}, detail=p_all["detail"])
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row_all = await _action(env, a_all["id"])
            check_all = await wait_for_job(env, row_all.result["check_job_id"])
            assert (check_all["result_data"]["checked"], check_all["result_data"]["no"]) == (3, 1)

    run(scenario())


def test_check_captions_on_image_set_and_images_guards_drift_and_in_flight(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _probe(env, prov["id"], {MODEL: (True, "off")})
            await _upload(env, ds["id"], ["b.png"])
            await _patch(env, ds["id"], {
                "a.png": {"caption_text": "cap a"},
                "b.png": {"caption_text": "cap b"},
            })
            imgs = await _images(env, ds["id"])
            f_set = await _make_fixed_set(env, chat_id, ds["id"], [imgs["a.png"].id])
            f_set2 = await _make_fixed_set(env, chat_id, ds["id"], [imgs["b.png"].id])
            value = f"{prov['id']}:{MODEL}"

            # Two cards on the same set: second is blocked while first is in flight; a card on
            # a different set is allowed.
            c1, c2 = await _propose(env, fake_llm, chat_id, f"check_captions filter:{f_set}",
                                    f"check_captions filter:{f_set2}")
            (c1_dup,) = await _propose(env, fake_llm, chat_id, f"check_captions filter:{f_set}")
            p1 = await _preview(env, chat_id, c1["id"])
            p2 = await _preview(env, chat_id, c2["id"])
            gate = await _hold_worker(env)
            r1 = await _confirm(env, chat_id, c1["id"], 1, {"model": value}, detail=p1["detail"])
            assert r1.status_code == 200, r1.text
            r_dup = await _confirm(env, chat_id, c1_dup["id"], 1, {"model": value}, detail=p1["detail"])
            assert r_dup.status_code == 409 and r_dup.json()["detail"] == analyst_actions.IN_FLIGHT_MSG
            r2 = await _confirm(env, chat_id, c2["id"], 1, {"model": value}, detail=p2["detail"])
            assert r2.status_code == 200, r2.text
            gate.set()
            assert (await wait_for_job(env, r1.json()["job_id"]))["status"] == "completed"
            assert (await wait_for_job(env, r2.json()["job_id"]))["status"] == "completed"
            for row_id in (c1["id"], c2["id"]):
                row = await _action(env, row_id)
                assert (await wait_for_job(env, row.result["check_job_id"]))["status"] == "completed"

            # Provider probe change while job waits -> fails with nothing checked.
            await _upload(env, ds["id"], ["c.png"])
            await _patch(env, ds["id"], {"c.png": {"caption_text": "cap c"}})
            nums = await _numbers(env, chat_id, ds["id"], ["c.png"])
            (c3,) = await _propose(env, fake_llm, chat_id, f'check_captions images:{nums["c.png"]}')
            p3 = await _preview(env, chat_id, c3["id"])
            before_jobs = len(await _check_jobs(env))
            gate = await _hold_worker(env)
            r3 = await _confirm(env, chat_id, c3["id"], 1, {"model": value}, detail=p3["detail"])
            assert r3.status_code == 200, r3.text
            await _probe(env, prov["id"], {MODEL: (True, "on")})
            gate.set()
            assert (await wait_for_job(env, r3.json()["job_id"]))["status"] == "failed"
            row3 = await _action(env, c3["id"])
            assert row3.status == "failed" and "Nothing was checked" in row3.error
            assert len(await _check_jobs(env)) == before_jobs

    run(scenario())


# --- Prompt section and past actions summary -------------------------------------


def test_prompt_section_advertises_step_10_scopes_respecting_tools():
    with_tools = prompt_section(tools=True)
    without_tools = prompt_section(tools=False)

    assert "filter:3" in with_tools and "images:4,7,12" in with_tools and "`all` (every image)" in with_tools
    assert "filter:3" not in without_tools and "images:4,7,12" not in without_tools and "`all` (every image)" in without_tools

    score_line = next(l for l in with_tools.splitlines() if l.startswith("- score:"))
    rejects_line = next(l for l in with_tools.splitlines() if l.startswith("- move_to_rejects:"))
    check_line = next(l for l in with_tools.splitlines() if l.startswith("- check_captions:"))

    assert "filter:N" in score_line and "images:N,M" in score_line and "| all." in score_line
    assert "filter:N" in rejects_line and "images:N,M" in rejects_line and "| all." not in rejects_line
    assert "filter:N" in check_line and "images:N,M" in check_line and "| all." in check_line

    score_no_tools = next(l for l in without_tools.splitlines() if l.startswith("- score:"))
    rejects_no_tools = next(l for l in without_tools.splitlines() if l.startswith("- move_to_rejects:"))
    assert "filter" not in score_no_tools and "images:" not in score_no_tools and "| all." in score_no_tools
    assert "filter" not in rejects_no_tools and "| all." not in rejects_no_tools


def test_check_captions_on_filter_refuses_scope_key_drift(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _probe(env, prov["id"], {MODEL: (True, "off")})
            await _upload(env, ds["id"], ["b.png", "c.png"])
            await _patch(env, ds["id"], {
                "b.png": {"caption_text": "cap b", "subfolder": "swap"},
                "c.png": {"caption_text": "cap c", "subfolder": ""},
            })
            f_swap = await _filter_number(env, chat_id, {"subfolder": "swap"})
            (a,) = await _propose(env, fake_llm, chat_id, f"check_captions filter:{f_swap}")
            p = await _preview(env, chat_id, a["id"])
            assert p["count"] == 1
            before_jobs = len(await _check_jobs(env))
            value = f"{prov['id']}:{MODEL}"
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, a["id"], 1, {"model": value}, detail=p["detail"])
            assert r.status_code == 200, r.text
            # Swap which image matches the filter while the job waits: count stays 1, scope_key drifts.
            await _patch(env, ds["id"], {"b.png": {"subfolder": ""}, "c.png": {"subfolder": "swap"}})
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed"
            row = await _action(env, a["id"])
            assert row.status == "failed" and "changed between confirming" in row.error
            assert len(await _check_jobs(env)) == before_jobs

    run(scenario())


# --- Review regressions (finding cards, PK plans, chat-local in-flight, label rename, cap thumbnails) ---


def test_check_captions_finding_survives_a_new_caption(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat = await _checked(env)
            await _upload(env, ds["id"], ["c.png"])
            (a,) = await _propose(env, fake_llm, chat, LINE)
            p = await _preview(env, chat, a["id"])
            gate = await _hold_worker(env)
            r = await _confirm(env, chat, a["id"], p["count"], {}, detail=p["detail"])
            assert r.status_code == 200, r.text
            await _patch(env, ds["id"], {"c.png": {"caption_text": "just captioned"}})
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done", row.error

    run(scenario())


def test_score_finding_survives_an_upload(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat = await _setup(env)
            await _versioning(env, "auto")
            (a,) = await _propose(env, fake_llm, chat, "score unscored_technical")
            p = await _preview(env, chat, a["id"])
            gate = await _hold_worker(env)
            r = await _confirm(env, chat, a["id"], p["count"], {}, detail=p["detail"])
            assert r.status_code == 200, r.text
            await _upload(env, ds["id"], ["late.png"])
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done", row.error

    run(scenario())


async def _bulk_images(env, ds_id: str, n: int) -> None:
    async with env.Session() as db:
        for s in range(0, n, 2000):
            await db.execute(insert(Image), [dict(
                id=str(uuid.uuid4()), dataset_id=ds_id, filename=f"f{i}.png", original_filename=f"f{i}.png",
                file_path=f"/x/f{i}.png", width=1024, height=1024, format="PNG", file_size_bytes=1,
                caption_text="a caption " * 20, subfolder="a",
            ) for i in range(s, min(s + 2000, n))])
        await db.commit()


@pytest.mark.parametrize("helper", ["_check_scope_data", "_rejects_detail", "_folder_scope_data"])
def test_batches_look_ids_up_by_primary_key(fake_llm, tmp_path, helper):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat = await _setup(env)
            await _bulk_images(env, ds["id"], 4000)
            seen: list[tuple] = []
            async with env.Session() as db:
                conn = await db.connection()

                def _record(_c, _cur, statement, params, _ctx, _many):
                    if "images.id IN" in statement:
                        seen.append((statement, params))

                event.listen(conn.sync_connection, "before_cursor_execute", _record)
                await getattr(analyst_actions, helper)(
                    db, ds["id"], analyst_actions.Scope("all", spec={}, chat_id=chat))
                event.remove(conn.sync_connection, "before_cursor_execute", _record)
                plans = set()
                for statement, params in seen:
                    rows = (await conn.exec_driver_sql("EXPLAIN QUERY PLAN " + statement, params)).all()
                    plans.update(r[3] for r in rows if "images" in r[3])
            assert seen, f"expected PK-chunked queries on images for {helper}"
            assert plans, f"expected EXPLAIN QUERY PLAN entries for {helper}"
            assert not [p for p in plans if "dataset_id=?" in p], plans

    run(scenario())


def test_another_chats_filter_number_does_not_block(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, c1 = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["x.png"], subfolder="one")
            await _upload(env, ds["id"], ["y.png"], subfolder="two")
            c2 = (await env.client.post(f"{API}/datasets/{ds['id']}/chats",
                                        json={"provider_id": prov["id"], "model": ""})).json()["id"]
            f1 = await _filter_number(env, c1, {"subfolder": "one"})
            f2 = await _filter_number(env, c2, {"subfolder": "two"})
            assert f1 == f2
            (a1,) = await _propose(env, fake_llm, c1, f"score filter:{f1}")
            (a2,) = await _propose(env, fake_llm, c2, f"score filter:{f2}")
            p1 = await _preview(env, c1, a1["id"])
            gate = await _hold_worker(env)
            r = await _confirm(env, c1, a1["id"], 1, {"checks": "technical"}, detail=p1["detail"])
            assert r.status_code == 200, r.text
            refusals = (await _preview(env, c2, a2["id"]))["refusals"]
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            assert refusals == []

    run(scenario())


def test_label_rename_does_not_fail_move_to_rejects(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat = await _setup(env)
            await _versioning(env, "auto")
            img = (await _images(env, ds["id"]))["a.png"]
            label = (await env.client.post(f"{API}/labels/", json={"name": "bad"})).json()["id"]
            r = await env.client.post(f"{API}/labels/assign", json={"image_ids": [img.id], "add": [label]})
            assert r.status_code == 200, r.text
            n = await _filter_number(env, chat, {"label_filter": f'["{label}"]'})
            (a,) = await _propose(env, fake_llm, chat, f"move_to_rejects filter:{n}")
            p = await _preview(env, chat, a["id"])
            assert p["count"] == 1
            gate = await _hold_worker(env)
            r = await _confirm(env, chat, a["id"], 1, {}, detail=p["detail"])
            assert r.status_code == 200, r.text
            assert (await env.client.patch(f"{API}/labels/{label}", json={"name": "poor"})).status_code == 200
            gate.set()
            await wait_for_job(env, r.json()["job_id"])
            row = await _action(env, a["id"])
            assert row.status == "done", row.error

    run(scenario())


def test_finding_card_past_the_cap_keeps_its_thumbnails(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            await _patch(env, ds["id"], {n: {"quality_flags": {"is_blurry": True}} for n in ("a.png", "b.png")})
            (a,) = await _propose(env, fake_llm, chat, "move_to_rejects blurry")
            monkeypatch.setattr(image_filters, "SELECT_ALL_ID_CAP", 1)
            p = await _preview(env, chat, a["id"])
            assert p["count"] == 2 and p["refusals"]
            assert len(p["sample_ids"]) == 2

    run(scenario())


def test_past_actions_section_reports_scoped_actions_with_file_names_privacy(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["s1.png"], subfolder="secret_ep")
            f_sub = await _filter_number(env, chat_id, {"subfolder": "secret_ep"})
            (a,) = await _propose(env, fake_llm, chat_id, f"move_to_rejects filter:{f_sub}")
            p = await _preview(env, chat_id, a["id"])
            r = await _confirm(env, chat_id, a["id"], 1, detail=p["detail"])
            assert r.status_code == 200
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"

            # With file_names on: folder name appears under Actions in this chat.
            ctx_on = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            text_on = "\n".join(m["content"] for m in ctx_on["messages"] if isinstance(m["content"], str))
            assert f"move_to_rejects ([[filter:{f_sub}]]):" in text_on
            assert "rejects/secret_ep/" in text_on

            # With file_names off: subfolder name is redacted to generic rejects/.
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"file_names": False}})
            ctx_off = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            text_off = "\n".join(m["content"] for m in ctx_off["messages"] if isinstance(m["content"], str))
            assert f"move_to_rejects ([[filter:{f_sub}]]):" in text_off
            assert "secret_ep" not in text_off and "to rejects/" in text_off

    run(scenario())
