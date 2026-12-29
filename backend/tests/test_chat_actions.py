"""Analyst actions (M12 phase 4a): the `crucible-actions` block parsed into actions the
user confirms, each run behind a snapshot, against the fake LLM server. See
docs/dev/analyst/actions.md and docs/dev/analyst/action-lifecycle.md.

The score job itself is replaced by a recorder (`_record_score_jobs`): what is under
test is that the action calls it with the right request, after its snapshot, and never
twice; the scoring is `test_quality_*`'s, and would load real models here.
"""
import asyncio
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.database import utcnow
from backend.models import BackgroundJob, ChatAction, ChatMessage, DatasetVersion, Image
from backend.services import analyst_actions, job_retry, version_service
from backend.services.analyst_actions import MAX_ACTIONS, parse
from backend.services.dataset_busy import busy
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import ACTIONS_MALFORMED_TEXT, ACTIONS_TEXT, Reply
from backend.tests.test_chat_send import _send, _setup

# --- The parser ---------------------------------------------------------------


def test_the_parser_reads_well_formed_lines_forgivingly():
    text = (
        "Do these.\n\n```Crucible-Actions\n"
        "- Score [[finding:unscored_aesthetic]]\n"
        "* SCORE: finding:stale_scores\n"
        "1. score unscored_technical.\n"
        "score [[ finding: unscored_technical ]]\n"  # the same action again: kept once
        "```\nThen look again."
    )
    got = [(p.action, p.finding_id) for p in parse(text)]
    assert got == [("score", "unscored_aesthetic"), ("score", "stale_scores"), ("score", "unscored_technical")]


def test_the_parser_drops_what_it_cannot_read_and_caps_the_count():
    # The malformed corpus parses to the two lines whose form is right; `store` drops
    # both, since score takes neither finding.
    assert [(p.action, p.finding_id) for p in parse(ACTIONS_MALFORMED_TEXT)] == [
        ("score", "blurry"), ("score", "unscored_everything"),
    ]
    # Another fence, or none, is not an actions block; nor is a notes block.
    assert parse("```\nscore stale_scores\n```\n```crucible-notes\nscore stale_scores\n```") == []
    many = "```crucible-actions\n" + "\n".join(f"score finding_{i}" for i in range(20)) + "\n```"
    assert len(parse(many)) == MAX_ACTIONS


def test_the_parser_reads_a_bare_action_as_its_one_finding():
    # Gemini 2.5 Flash wrote `caption_uncaptioned` alone in the 4e trials. An action that
    # takes one finding has nothing to guess; one that takes several is still dropped.
    text = (
        "```crucible-actions\n"
        "caption_uncaptioned\n"
        "- Delete duplicate copies.\n"
        "score\n"
        "move_to_rejects:\n"
        "caption_uncaptioned uncaptioned\n"  # the same action again: kept once
        "check captions\n"
        "```"
    )
    got = [(p.action, p.finding_id) for p in parse(text)]
    assert got == [("caption_uncaptioned", "uncaptioned"), ("delete_duplicate_copies", "duplicates"),
                   ("check_captions", "captions_unchecked")]


def test_a_look_alike_letter_drops_its_line_not_the_reply():
    # Under IGNORECASE alone `ı` matches `i` and `ſ` matches `s`; a name spelt with them
    # once raised KeyError, and the caller then dropped every action in the reply.
    text = (
        "```crucible-actions\n"
        "score unscored_technical\n"
        "capt\u0131on_uncaptioned\n"
        "\u017fcore unscored_aesthetic\n"
        "```"
    )
    assert [(p.action, p.finding_id) for p in parse(text)] == [("score", "unscored_technical")]


def test_a_long_run_of_spaces_does_not_stall_the_parser():
    # `\s*(?::\s*|\s+)` tried a run of spaces at every split: 13.6 s at 40,000 spaces on
    # a matcher that holds the GIL, so one reply froze the whole server. Linear now; the
    # bound is far above what a slow machine needs and far below the old cost.
    import time

    gap = " " * 40_000
    lines = ["score" + gap + "!", "score" + gap + ":" + gap + "!", "score" + gap + "blurry" + gap + "!",
             "caption_uncaptioned" + gap + "!", "move to rejects:" + gap + "[[finding:" + gap + "blurry" + gap + "!"]
    text = "```crucible-actions\n" + "\n".join(lines) + "\n```"
    began = time.perf_counter()
    assert parse(text) == []
    assert time.perf_counter() - began < 2.0
    # The separators still read as they did: a colon, spaces, or both.
    spaced = "```crucible-actions\nscore   :   blurry\nscore\tstale_scores .\ncaption_uncaptioned :\n```"
    assert [(p.action, p.finding_id) for p in parse(spaced)] == [
        ("score", "blurry"), ("score", "stale_scores"), ("caption_uncaptioned", "uncaptioned")]


# --- Helpers ------------------------------------------------------------------


async def _versioning(env, mode: str) -> None:
    r = await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": mode})
    assert r.status_code == 200, r.text


async def _actions_reply(env, chat_id: str, marker: str = "[[fake:actions]]") -> list[dict]:
    r, events = await _send(env, chat_id, f"{marker} What should I fix?")
    assert r.status_code == 200, r.text
    return events[-1][1]["actions"]


async def _preview(env, chat_id: str, aid: int) -> dict:
    r = await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/preview")
    assert r.status_code == 200, r.text
    return r.json()


async def _confirm(env, chat_id: str, aid: int, count: int, choice: dict | None = None, **more):
    return await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/confirm",
                                 json={"expected_count": count, "choice": choice or {}, **more})


async def _action(env, aid: int) -> ChatAction:
    async with env.Session() as db:
        return await db.get(ChatAction, aid)


def _record_score_jobs(monkeypatch, *, raise_with: Exception | None = None,
                       job_id: str | None = "recorded-score-job") -> list:
    """Replace `start_score_job` with a recorder. Each call records its request and
    the analyst snapshots that existed at that moment, and answers `job_id` (None is
    the real function's "nothing in scope")."""
    from backend.routers import quality

    calls: list = []

    async def fake(db, body, **kwargs):
        versions = (await db.execute(
            select(DatasetVersion.id).where(DatasetVersion.source == "analyst_action"))).scalars().all()
        calls.append({"body": body, "kwargs": kwargs, "versions": list(versions)})
        if raise_with is not None:
            raise raise_with
        return {"job_id": job_id, "message": "recorded"}

    monkeypatch.setattr(quality, "start_score_job", fake)
    return calls


async def _set_scores(env, ds_id: str, per_image: list[dict]) -> None:
    """Write score columns straight onto the dataset's images, in upload order, moving
    `updated_at` on so the health report's cache sees the change."""
    async with env.Session() as db:
        imgs = (await db.execute(select(Image).where(Image.dataset_id == ds_id).order_by(Image.filename))).scalars().all()
        for i, (img, values) in enumerate(zip(imgs, per_image)):
            for k, v in values.items():
                setattr(img, k, v)
            img.updated_at = utcnow() + timedelta(seconds=i + 1)
        await db.commit()


# --- Storing ------------------------------------------------------------------


def test_an_actions_reply_stores_pending_actions(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            # The prompt carries the section, and the manifest says it was offered.
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            body = r.json()
            assert "```crucible-actions" in body["messages"][0]["content"]
            # A free provider shares Tags and Identity, so label, caption, and custom
            # content-group actions are offered too.
            assert body["manifest"]["actions_offered"] == ["score", "move_to_rejects", "move_to_folder",
                                                          "delete_duplicate_copies",
                                                          "caption_uncaptioned", "recaption", "check_captions",
                                                          "upscale", "look_for", "add_label", "remove_label", "replace_text",
                                                          "add_trigger_word", "remove_trigger_word", "merge_tags",
                                                          "set_threshold", "update_content_groups"]

            actions = await _actions_reply(env, chat_id)
            assert [(a["action"], a["finding_id"], a["status"], a["count_at_proposal"]) for a in actions] == [
                ("score", "unscored_technical", "pending", 1), ("score", "unscored_aesthetic", "pending", 1),
            ]
            # Each names itself at its proposed count, so a card needs no preview to.
            assert [a["title"] for a in actions] == [
                "Score 1 image with no technical score", "Score 1 image with no aesthetic score",
            ]
            # The chat's detail carries them too.
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert len(detail["messages"][-1]["actions"]) == 2
            assert detail["messages"][-1]["actions"][0]["title"] == actions[0]["title"]

            assert await _actions_reply(env, chat_id, "[[fake:actions-malformed]]") == []

    run(scenario())


def test_numbers_off_offers_and_stores_no_actions(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"numbers": False}})
            assert r.status_code == 200, r.text
            body = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "crucible-actions" not in body["messages"][0]["content"]
            assert body["manifest"]["actions_offered"] == []
            assert await _actions_reply(env, chat_id) == []

    run(scenario())


def test_only_active_findings_the_reply_saw_are_kept(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            manifest = {"actions_offered": ["score"]}
            content = ("```crucible-actions\nscore unscored_technical\nscore unscored_aesthetic\n"
                       "score stale_scores\n```")
            async with env.Session() as db:
                # The reply saw only unscored_technical; stale_scores is not a finding here.
                msg = ChatMessage(chat_id=chat_id, seq=99, role="assistant", content=content,
                                  context_manifest=manifest, actions=[], proposals=[],
                                  findings_summary=[{"id": "unscored_technical", "count": 1, "severity": "info"},
                                                    {"id": "stale_scores", "count": 1, "severity": "warn"}])
                db.add(msg)
                await analyst_actions.store(db, msg, ds["id"])
                assert [a.finding_id for a in msg.actions] == ["unscored_technical"]

                # A reply whose context carried no numbers stores nothing.
                msg2 = ChatMessage(chat_id=chat_id, seq=100, role="assistant", content=content,
                                   context_manifest=manifest, findings_summary=None, actions=[], proposals=[])
                db.add(msg2)
                await analyst_actions.store(db, msg2, ds["id"])
                assert msg2.actions == []
                await db.rollback()

    run(scenario())


def test_a_cut_off_reply_proposes_nothing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            # The whole Max tokens (256, `_setup`'s) spent: a Max tokens cut-off.
            fake_llm.replies.append(Reply(text=ACTIONS_TEXT, finish_reason="length", completion_tokens=256))
            r, events = await _send(env, chat_id, "What should I fix?")
            assert events[-1][1]["error_kind"] == "length"
            assert events[-1][1]["actions"] == []

    run(scenario())


# --- Confirming ---------------------------------------------------------------


def test_confirm_takes_a_snapshot_then_queues_the_score_job(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)
    # A spy around the real snapshot: the action must ask for a complete one, marked
    # as the analyst's.
    snapshots: list = []
    real_snapshot = version_service.create_snapshot

    async def spy(*args, **kwargs):
        snapshots.append(kwargs)
        return await real_snapshot(*args, **kwargs)

    monkeypatch.setattr(version_service, "create_snapshot", spy)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _aesthetic = await _actions_reply(env, chat_id)

            p = await _preview(env, chat_id, technical["id"])
            assert (p["count"], p["refusals"], p["stale"], p["choices"]) == (1, [], False, [])
            assert p["detail"] == {"checks": ["technical"]}
            assert p["title"] == "Score 1 image with no technical score"
            assert p["filter_spec"] == {"score_field": "blur_score", "score_is_null": True}

            r = await _confirm(env, chat_id, technical["id"], 1)
            assert r.status_code == 200, r.text
            assert r.json()["status"] == "running"
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["job_type"] == "analyst_action"

            a = await _action(env, technical["id"])
            assert a.status == "done" and a.version_id is not None
            assert a.result["images"] == 1 and a.result["checks"] == ["technical"]
            (call,) = calls
            # The snapshot existed before the score job was asked for.
            assert call["versions"] == [a.version_id]
            assert call["kwargs"]["extra_config"] == {"analyst_action_id": a.id}
            body = call["body"]
            assert (body.run_technical, body.run_aesthetic, body.run_watermark, body.run_nsfw) == (
                True, False, False, False)
            async with env.Session() as db:
                img_ids = (await db.execute(select(Image.id).where(Image.dataset_id == ds["id"]))).scalars().all()
                version = await db.get(DatasetVersion, a.version_id)
            assert body.image_ids == list(img_ids)
            assert version.source == "analyst_action"
            (snap,) = snapshots
            assert (snap["require_complete"], snap["source"]) == (True, "analyst_action")
            assert a.result["score_job_id"] == "recorded-score-job"
            # The Versions page can read it, alone and in the list: a source its schema
            # did not know made both answer 500.
            r = await env.client.get(f"{API}/datasets/{ds['id']}/versions/{a.version_id}")
            assert r.status_code == 200, r.text
            assert r.json()["source"] == "analyst_action"
            r = await env.client.get(f"{API}/datasets/{ds['id']}/versions")
            assert r.status_code == 200, r.text
            assert [v["id"] for v in r.json()] == [a.version_id]

            # Done is final: no second run, no undo of a run action.
            assert (await _confirm(env, chat_id, technical["id"], 1)).status_code == 409
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{technical['id']}/undo")
            assert r.status_code == 409 and "Versions page" in r.json()["detail"]

    run(scenario())


def test_a_double_confirm_runs_once(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            r1, r2 = await asyncio.gather(*(_confirm(env, chat_id, technical["id"], 1) for _ in range(2)))
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            ok = r1 if r1.status_code == 200 else r2
            await wait_for_job(env, ok.json()["job_id"])
            async with env.Session() as db:
                jobs = (await db.execute(select(BackgroundJob).where(BackgroundJob.job_type == "analyst_action"))).scalars().all()
            assert len(jobs) == 1 and len(calls) == 1

    run(scenario())


def test_every_refusal_leaves_the_action_pending(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            technical, aesthetic = await _actions_reply(env, chat_id)
            tid, aid = technical["id"], aesthetic["id"]

            # Versioning off: refused, and the preview says why.
            r = await _confirm(env, chat_id, tid, 1)
            assert r.status_code == 409 and "Versioning is off" in r.json()["detail"]
            assert (await _preview(env, chat_id, tid))["refusals"] == [analyst_actions.VERSIONING_OFF_MSG]
            await _versioning(env, "auto")

            # A count the card did not show.
            r = await _confirm(env, chat_id, tid, 5)
            assert r.status_code == 409 and "1 now, not 5" in r.json()["detail"]

            # A busy dataset.
            with busy(ds["id"], "restore"):
                r = await _confirm(env, chat_id, tid, 1)
                assert r.status_code == 409 and "busy" in r.json()["detail"]
                assert any("busy" in x for x in (await _preview(env, chat_id, tid))["refusals"])

            # Over the id cap.
            from backend.services import image_filters
            cap = image_filters.SELECT_ALL_ID_CAP
            monkeypatch.setattr(image_filters, "SELECT_ALL_ID_CAP", 0)
            r = await _confirm(env, chat_id, tid, 1)
            assert r.status_code == 409 and "more than one action can take" in r.json()["detail"]
            monkeypatch.setattr(image_filters, "SELECT_ALL_ID_CAP", cap)

            # Choices: the aesthetic card needs a model from the list, and the technical
            # card takes none.
            p = await _preview(env, chat_id, aid)
            (choice,) = p["choices"]
            assert choice["key"] == "aesthetic_model" and choice["default"] is None
            assert [o["value"] for o in choice["options"]] == ["laion", "v2_5"]
            assert (await _confirm(env, chat_id, aid, 1)).status_code == 422
            assert (await _confirm(env, chat_id, aid, 1, {"aesthetic_model": "nope"})).status_code == 422
            assert (await _confirm(env, chat_id, tid, 1, {"aesthetic_model": "laion"})).status_code == 422

            assert (await _action(env, tid)).status == "pending"
            assert (await _action(env, aid)).status == "pending"
            assert calls == []

            # Reject, a confirm refused after it, then back to pending.
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/reject")
            assert r.json()["status"] == "rejected"
            assert (await _confirm(env, chat_id, aid, 1, {"aesthetic_model": "v2_5"})).status_code == 409
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/undo")
            assert r.json()["status"] == "pending"
            assert (await env.client.post(f"{API}/chats/{chat_id}/actions/{aid}/undo")).status_code == 409

            # A finding gone since: the action turns stale. Scoring the image by hand
            # ends unscored_aesthetic.
            await _set_scores(env, ds["id"], [{"aesthetic_score": 5.0, "aesthetic_model": "laion"}])
            assert (await _preview(env, chat_id, aid))["stale"] is True
            r = await _confirm(env, chat_id, aid, 1, {"aesthetic_model": "v2_5"})
            assert r.status_code == 409
            assert (await _action(env, aid)).status == "stale"

            # Another chat's action is not found through this one.
            other = (await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={})).json()["id"]
            assert (await env.client.get(f"{API}/chats/{other}/actions/{tid}/preview")).status_code == 404

    run(scenario())


def test_a_failed_snapshot_runs_nothing(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def broken(*_a, **_k):
        raise version_service.SnapshotIncomplete("1 file(s) could not be backed up (first: a.png: locked)")

    monkeypatch.setattr(version_service, "create_snapshot", broken)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "manual")
            technical, _ = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, technical["id"], 1)
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed"
            a = await _action(env, technical["id"])
            assert a.status == "failed" and a.version_id is None
            assert "snapshot could not save every file" in a.error and "Nothing was done" in a.error
            assert calls == []

    run(scenario())


def test_a_refusal_from_the_action_keeps_the_snapshot(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch, raise_with=HTTPException(409, "Dataset is busy (restore)."))

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, technical["id"], 1)
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed"
            a = await _action(env, technical["id"])
            assert a.status == "failed" and a.version_id is not None
            assert a.error == "Dataset is busy (restore)."

    run(scenario())


def test_the_checks_and_the_model_follow_the_finding(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)  # a.png
            for name in ("b.png", "c.png"):
                await upload_image(env, ds["id"], name=name, data=png_bytes((len(name) * 20, 90, 9)))
            await _versioning(env, "auto")
            # Three stale images: two scored with V2.5, one with LAION, one with a
            # watermark score too. None has an NSFW score.
            await _set_scores(env, ds["id"], [
                {"scores_stale": True, "blur_score": 1.0, "aesthetic_score": 5.0, "aesthetic_model": "v2_5",
                 "watermark_score": 0.1},
                {"scores_stale": True, "aesthetic_score": 4.0, "aesthetic_model": "v2_5"},
                {"scores_stale": True, "aesthetic_score": 6.0, "aesthetic_model": "laion"},
            ])
            fake_llm.replies.append(Reply(text="```crucible-actions\nscore stale_scores\n```"))
            r, events = await _send(env, chat_id, "Fix the stale ones")
            (stale,) = events[-1][1]["actions"]
            assert stale["count_at_proposal"] == 3

            p = await _preview(env, chat_id, stale["id"])
            assert p["detail"] == {"checks": ["technical", "aesthetic", "watermark"]}
            (choice,) = p["choices"]
            assert choice["default"] == "v2_5"
            assert choice["note"] == "Scored now with 2 v2_5, 1 laion."
            assert p["title"] == "Re-score 3 images with stale scores"

            # No choice sent: the pre-selection is what runs, and what is stored.
            r = await _confirm(env, chat_id, stale["id"], 3)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            a = await _action(env, stale["id"])
            assert a.status == "done" and a.choice == {"aesthetic_model": "v2_5"}
            body = calls[-1]["body"]
            assert (body.run_technical, body.run_aesthetic, body.run_watermark, body.run_nsfw) == (
                True, True, True, False)
            assert body.aesthetic_model == "v2_5" and len(body.image_ids) == 3

    run(scenario())


def test_stale_images_with_no_scores_run_the_technical_check(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _set_scores(env, ds["id"], [{"scores_stale": True}])
            fake_llm.replies.append(Reply(text="```crucible-actions\nscore stale_scores\n```"))
            r, events = await _send(env, chat_id, "Fix it")
            (stale,) = events[-1][1]["actions"]
            p = await _preview(env, chat_id, stale["id"])
            assert p["detail"] == {"checks": ["technical"]} and p["choices"] == []
            r = await _confirm(env, chat_id, stale["id"], 1)
            await wait_for_job(env, r.json()["job_id"])
            body = calls[-1]["body"]
            assert (body.run_technical, body.run_aesthetic) == (True, False)

    run(scenario())


def test_the_aesthetic_choice_reaches_the_score_job(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            _technical, aesthetic = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, aesthetic["id"], 1, {"aesthetic_model": "v2_5"})
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            body = calls[-1]["body"]
            assert (body.run_technical, body.run_aesthetic, body.aesthetic_model) == (False, True, "v2_5")

    run(scenario())


# --- The job's edges ----------------------------------------------------------


def test_an_analyst_action_is_not_retryable(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch, raise_with=HTTPException(409, "Dataset is busy (restore)."))
    assert "analyst_action" not in job_retry._HANDLERS

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, technical["id"], 1)
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed" and job["retryable"] is False
            assert (await env.client.post(f"{API}/jobs/{job['id']}/retry")).status_code >= 400

    run(scenario())


def test_the_startup_sweep_fails_an_action_left_running(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            technical, aesthetic = await _actions_reply(env, chat_id)
            async with env.Session() as db:
                (await db.get(ChatAction, technical["id"])).status = "running"
                await db.commit()
            assert await analyst_actions.mark_interrupted() == 1
            a = await _action(env, technical["id"])
            # Still queued at the restart: it took no snapshot, so it names none.
            assert a.status == "failed" and a.error == analyst_actions.INTERRUPTED_EARLY_MSG
            assert "Versions page" not in a.error
            assert (await _action(env, aesthetic["id"])).status == "pending"

            # One that had taken its snapshot is sent to it.
            async with env.Session() as db:
                version = DatasetVersion(dataset_id=ds["id"], name="before", source="analyst_action")
                db.add(version)
                await db.flush()
                row = await db.get(ChatAction, aesthetic["id"])
                row.status, row.version_id = "running", version.id
                await db.commit()
            assert await analyst_actions.mark_interrupted() == 1
            b = await _action(env, aesthetic["id"])
            assert b.status == "failed" and "Check its snapshot on the Versions page" in b.error
            assert (await _action(env, technical["id"])).error == analyst_actions.INTERRUPTED_EARLY_MSG

    run(scenario())


def test_confirm_takes_a_label_for_its_job(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, aesthetic = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, technical["id"], 1, label="x" * 201)
            assert r.status_code == 422, r.text
            r = await _confirm(env, chat_id, technical["id"], 1, label="Nightly tidy")
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["label"] == "Nightly tidy"
            # Without one, the card's title, as before.
            r = await _confirm(env, chat_id, aesthetic["id"], 1, {"aesthetic_model": "laion"})
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["label"] == "Analyst: Score 1 image with no aesthetic score"

    run(scenario())


def test_deleting_the_chat_while_the_job_waits_is_harmless(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            # Hold the worker so the action's job waits behind it.
            gate = asyncio.Event()
            from backend.workers.job_queue import job_queue

            blocker = BackgroundJob(job_type="test_block", label="hold")
            async with env.Session() as db:
                db.add(blocker)
                await db.commit()

            async def _hold(job_id):  # the queue passes it by name
                await gate.wait()

            await job_queue.enqueue(blocker, _hold)
            r = await _confirm(env, chat_id, technical["id"], 1)
            assert (await env.client.get(f"{API}/jobs/{r.json()['job_id']}")).json()["status"] == "pending"
            assert (await env.client.delete(f"{API}/chats/{chat_id}")).status_code == 204
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed" and calls == []

    run(scenario())


def test_a_waiting_job_never_runs_the_card_that_took_its_deleted_actions_id(fake_llm, tmp_path, monkeypatch):
    """`chat_actions.id` is a plain integer key, and SQLite gives a freed id to the next
    row. A chat deleted while its action's job waits frees its ids; a new chat's reply
    takes them. The job must not run that card, which nobody confirmed, nor write an
    outcome on it (the final review of 2026-12-16: it ended `done` with its score job
    queued)."""
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, technical["id"], 1)
            assert r.status_code == 200, r.text
            assert (await env.client.delete(f"{API}/chats/{chat_id}")).status_code == 204
            second = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"], "model": ""})).json()["id"]
            again, _ = await _actions_reply(env, second)
            # The premise: without the reused id this test proves nothing.
            assert again["id"] == technical["id"]
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            card = await _action(env, again["id"])
            assert job["status"] == "completed" and calls == []
            assert (card.status, card.result, card.error, card.job_id) == ("pending", None, None, None)
            # And the card still works: it is confirmed and runs as its own.
            r = await _confirm(env, second, again["id"], 1)
            assert r.status_code == 200, r.text
            await wait_for_job(env, r.json()["job_id"])
            assert (await _action(env, again["id"])).status == "done" and len(calls) == 1

    run(scenario())


def test_deleting_the_chat_while_the_snapshot_is_taken_ends_the_job_quietly(fake_llm, tmp_path, monkeypatch):
    """The window the waiting test cannot reach: the job has loaded its action, and the
    chat goes while the snapshot is taken. It ends as a chat deleted while it waited does,
    completed with nothing done and the snapshot kept, not failed on an UPDATE of the row
    the delete removed ("0 were matched")."""
    from backend.models import Chat

    calls = _record_score_jobs(monkeypatch)
    real = version_service.create_snapshot

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)

            async def snapshot_then_delete(*args, **kwargs):
                version = await real(*args, **kwargs)
                async with env.Session() as db:
                    await db.delete(await db.get(Chat, chat_id))
                    await db.commit()
                return version

            monkeypatch.setattr(version_service, "create_snapshot", snapshot_then_delete)
            r = await _confirm(env, chat_id, technical["id"], 1)
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert calls == []
            async with env.Session() as db:
                assert await db.get(ChatAction, technical["id"]) is None
                snaps = (await db.execute(select(DatasetVersion).where(DatasetVersion.dataset_id == ds["id"]))).scalars().all()
                assert any(v.source == "analyst_action" for v in snaps)

    run(scenario())


@pytest.mark.parametrize("bad", ["score", "score unscored_technical please", "rescore stale_scores"])
def test_a_line_that_does_not_parse_is_never_guessed_at(bad):
    assert parse(f"```crucible-actions\n{bad}\n```") == []


def test_a_finding_fixed_while_the_job_waits_ends_it_stale(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            _technical, aesthetic = await _actions_reply(env, chat_id)
            gate = asyncio.Event()
            from backend.workers.job_queue import job_queue

            blocker = BackgroundJob(job_type="test_block", label="hold")
            async with env.Session() as db:
                db.add(blocker)
                await db.commit()

            async def _hold(job_id):  # the queue passes it by name
                await gate.wait()

            await job_queue.enqueue(blocker, _hold)
            r = await _confirm(env, chat_id, aesthetic["id"], 1, {"aesthetic_model": "laion"})
            assert r.status_code == 200, r.text
            assert (await env.client.get(f"{API}/jobs/{r.json()['job_id']}")).json()["status"] == "pending"
            # Scored by hand before the action's turn comes.
            await _set_scores(env, ds["id"], [{"aesthetic_score": 5.0, "aesthetic_model": "laion"}])
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed"
            a = await _action(env, aesthetic["id"])
            assert a.status == "stale" and a.version_id is None and "Nothing was done" in a.error
            assert calls == []

    run(scenario())


async def _hold_worker(env) -> asyncio.Event:
    """Queue a job that holds the single worker until the returned event is set, so the
    next job waits in the queue."""
    from backend.workers.job_queue import job_queue

    gate = asyncio.Event()
    blocker = BackgroundJob(job_type="test_block", label="hold")
    async with env.Session() as db:
        db.add(blocker)
        await db.commit()

    async def _hold(job_id):
        await gate.wait()

    await job_queue.enqueue(blocker, _hold)
    return gate


def test_cancelling_a_queued_action_settles_it(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, technical["id"], 1)
            job_id = r.json()["job_id"]
            assert (await env.client.delete(f"{API}/jobs/{job_id}")).status_code == 204
            # Settled at once, not when the worker reaches the job.
            a = await _action(env, technical["id"])
            assert a.status == "failed" and "cancelled before it ran" in a.error
            gate.set()
            job = await wait_for_job(env, job_id)
            assert job["status"] == "cancelled"
            assert (await _action(env, technical["id"])).status == "failed" and calls == []

    run(scenario())


def test_versioning_turned_off_while_the_job_waits_runs_nothing(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, technical["id"], 1)
            await _versioning(env, "off")
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed"
            a = await _action(env, technical["id"])
            assert a.status == "failed" and a.version_id is None and "turned off" in a.error
            assert calls == []

    run(scenario())


def test_checks_that_changed_since_the_card_are_not_run(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _set_scores(env, ds["id"], [{"scores_stale": True, "blur_score": 1.0}])
            fake_llm.replies.append(Reply(text="```crucible-actions\nscore stale_scores\n```"))
            _r, events = await _send(env, chat_id, "Fix it")
            (stale,) = events[-1][1]["actions"]
            assert (await _preview(env, chat_id, stale["id"]))["detail"] == {"checks": ["technical"]}
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, stale["id"], 1)
            # A watermark score arrives before the job's turn: the card never listed it.
            await _set_scores(env, ds["id"], [{"watermark_score": 0.2}])
            gate.set()
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed"
            a = await _action(env, stale["id"])
            assert a.status == "failed" and a.version_id is not None
            assert "technical, watermark" in a.error and "Nothing was scored" in a.error
            assert calls == []

    run(scenario())


def test_confirm_refuses_checks_that_changed_since_the_card(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _set_scores(env, ds["id"], [{"scores_stale": True, "blur_score": 1.0}])
            fake_llm.replies.append(Reply(text="```crucible-actions\nscore stale_scores\n```"))
            _r, events = await _send(env, chat_id, "Fix it")
            (stale,) = events[-1][1]["actions"]
            shown = (await _preview(env, chat_id, stale["id"]))["detail"]
            assert shown == {"checks": ["technical"]}
            # An aesthetic score arrives after the card was shown; the count is unchanged,
            # so only the detail the card sends can catch it.
            await _set_scores(env, ds["id"], [{"aesthetic_score": 5.0, "aesthetic_model": "laion"}])
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{stale['id']}/confirm",
                                      json={"expected_count": 1, "choice": {}, "detail": shown})
            assert r.status_code == 409 and "changed since the card" in r.json()["detail"]
            assert (await _action(env, stale["id"])).status == "pending"
            assert calls == []
            # With the card's new detail it runs.
            fresh = (await _preview(env, chat_id, stale["id"]))["detail"]
            assert fresh == {"checks": ["technical", "aesthetic"]}
            r = await env.client.post(f"{API}/chats/{chat_id}/actions/{stale['id']}/confirm",
                                      json={"expected_count": 1, "choice": {}, "detail": fresh})
            assert r.status_code == 200, r.text

    run(scenario())


def test_a_score_job_that_queues_nothing_ends_the_action_stale(fake_llm, tmp_path, monkeypatch):
    _record_score_jobs(monkeypatch, job_id=None)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, technical["id"], 1)
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed"
            a = await _action(env, technical["id"])
            assert a.status == "stale" and a.version_id is not None

    run(scenario())


# --- Stop, and two actions at once (the M12 branch review) ----------------------


def test_a_stop_pressed_during_the_snapshot_runs_nothing(fake_llm, tmp_path, monkeypatch):
    """The Stop button only raises the queue's flag. The action has to read it: before
    this it went on to queue the score job (or delete the duplicates) regardless."""
    calls = _record_score_jobs(monkeypatch)
    real_snapshot = version_service.create_snapshot

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)

            async def stopped_meanwhile(*args, **kwargs):
                # The TopBar's × on the running job, while the snapshot is being taken.
                assert (await env.client.delete(f"{API}/jobs/{kwargs['job_id']}")).status_code == 204
                return await real_snapshot(*args, **kwargs)

            monkeypatch.setattr(version_service, "create_snapshot", stopped_meanwhile)
            r = await _confirm(env, chat_id, technical["id"], 1)
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "cancelled", job
            a = await _action(env, technical["id"])
            assert a.status == "failed" and a.error.startswith(analyst_actions.STOPPED_EARLY_MSG)
            # The snapshot was already taken, and the card says so.
            assert a.version_id is not None and "snapshot it took is kept" in a.error
            assert calls == []

    run(scenario())


def test_a_stop_pressed_before_the_snapshot_takes_none(fake_llm, tmp_path, monkeypatch):
    calls = _record_score_jobs(monkeypatch)
    real_active = analyst_actions._active

    async def scenario():
        async with api_env(tmp_path) as env:
            from backend.workers.job_queue import job_queue

            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            technical, _ = await _actions_reply(env, chat_id)

            async def stopped_meanwhile(*args, **kwargs):
                # Confirm reads the findings too, with no job running: only the job's
                # own read is stopped.
                if job_queue.current_job_id is not None:
                    job_queue.request_cancel(job_queue.current_job_id)
                return await real_active(*args, **kwargs)

            monkeypatch.setattr(analyst_actions, "_active", stopped_meanwhile)
            r = await _confirm(env, chat_id, technical["id"], 1)
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "cancelled", job
            a = await _action(env, technical["id"])
            assert (a.status, a.error, a.version_id) == ("failed", analyst_actions.STOPPED_EARLY_MSG, None)
            assert calls == []

    run(scenario())


def _hand_on_score_jobs(monkeypatch) -> list[str]:
    """Replace `start_score_job` with one that leaves a real `pending` job row, as the
    real one does, and never runs it: the job an action handed its work to, still
    waiting. Returns the rows' ids."""
    from backend.routers import quality

    made: list[str] = []

    async def fake(db, body, **kwargs):
        # The config the real one stores, so a retry can rebuild the request from it.
        job = BackgroundJob(job_type="quality_score", label="handed on", dataset_id=body.dataset_id,
                            total_items=len(body.image_ids),
                            config={**body.model_dump(), **(kwargs.get("extra_config") or {})})
        db.add(job)
        await db.commit()
        made.append(job.id)
        return {"job_id": job.id, "message": "queued"}

    monkeypatch.setattr(quality, "start_score_job", fake)
    return made


def test_a_second_action_on_a_finding_waits_for_the_first(fake_llm, tmp_path, monkeypatch):
    """An action that hands its work to a job is done once that job is queued, and its
    images still match the finding until the job reaches them. A second card for the
    finding, confirmed in between, took the same images: every caption written twice
    and every call paid twice. Confirm refuses it while the first is in flight."""
    made = _hand_on_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            first, aesthetic = await _actions_reply(env, chat_id)
            second, _ = await _actions_reply(env, chat_id)
            assert (first["action"], first["finding_id"]) == (second["action"], second["finding_id"])

            # The first action's own job is waiting for the worker.
            gate = await _hold_worker(env)
            r = await _confirm(env, chat_id, first["id"], 1)
            assert r.status_code == 200, r.text
            refused = await _confirm(env, chat_id, second["id"], 1)
            assert (refused.status_code, refused.json()["detail"]) == (409, analyst_actions.IN_FLIGHT_MSG)
            assert analyst_actions.IN_FLIGHT_MSG in (await _preview(env, chat_id, second["id"]))["refusals"]
            assert (await _action(env, second["id"])).status == "pending"
            # The same action on another finding runs other checks: not held back.
            other = await _confirm(env, chat_id, aesthetic["id"], 1, {"aesthetic_model": "laion"})
            assert other.status_code == 200, other.text

            gate.set()
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            assert (await wait_for_job(env, other.json()["job_id"]))["status"] == "completed"
            assert (await _action(env, first["id"])).status == "done" and len(made) == 2

            # Now the job it handed the images to is waiting, and they still have no score.
            refused = await _confirm(env, chat_id, second["id"], 1)
            assert (refused.status_code, refused.json()["detail"]) == (409, analyst_actions.IN_FLIGHT_MSG)

            # Once that job has ended, the second card runs.
            async with env.Session() as db:
                for job_id in made:
                    (await db.get(BackgroundJob, job_id)).status = "completed"
                await db.commit()
            assert (await _preview(env, chat_id, second["id"]))["refusals"] == []
            r = await _confirm(env, chat_id, second["id"], 1)
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            assert len(made) == 3

    run(scenario())


def test_two_confirms_at_once_hand_the_images_on_once(fake_llm, tmp_path, monkeypatch):
    """Two confirms landing together can both pass confirm's check. The job checks
    again when its turn comes, and the second finds the first one's job in the queue."""
    made = _hand_on_score_jobs(monkeypatch)
    real_check = analyst_actions._in_flight

    async def nothing_in_flight(*_a, **_k):
        return False

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            first, _ = await _actions_reply(env, chat_id)
            second, _ = await _actions_reply(env, chat_id)

            gate = await _hold_worker(env)
            # As each of two simultaneous confirms sees it: no job of the other's yet.
            monkeypatch.setattr(analyst_actions, "_in_flight", nothing_in_flight)
            r1 = await _confirm(env, chat_id, first["id"], 1)
            r2 = await _confirm(env, chat_id, second["id"], 1)
            assert (r1.status_code, r2.status_code) == (200, 200)
            monkeypatch.setattr(analyst_actions, "_in_flight", real_check)

            gate.set()
            assert (await wait_for_job(env, r1.json()["job_id"]))["status"] == "completed"
            assert (await wait_for_job(env, r2.json()["job_id"]))["status"] == "failed"
            a = await _action(env, second["id"])
            assert a.status == "failed" and a.version_id is None
            assert "would have repeated its work" in a.error and "Nothing was done" in a.error
            assert len(made) == 1

    run(scenario())


def test_a_retried_job_still_holds_a_second_action_back(fake_llm, tmp_path, monkeypatch):
    """A handed-on job the user stopped and then retried from the Logs page is still the
    first action's work: the retry carries `analyst_action_id` on, so the guard sees it."""
    made = _hand_on_score_jobs(monkeypatch)

    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            first, _ = await _actions_reply(env, chat_id)
            second, _ = await _actions_reply(env, chat_id)
            r = await _confirm(env, chat_id, first["id"], 1)
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            (handed_on,) = made

            # Stopped: nothing is in flight, and the second card could run.
            async with env.Session() as db:
                (await db.get(BackgroundJob, handed_on)).status = "cancelled"
                await db.commit()
            assert (await _preview(env, chat_id, second["id"]))["refusals"] == []

            # Retried: the new job is the first action's work again.
            r = await env.client.post(f"{API}/jobs/{handed_on}/retry")
            assert r.status_code == 200, r.text
            retried = made[-1]
            assert retried != handed_on
            async with env.Session() as db:
                config = (await db.get(BackgroundJob, retried)).config
            assert (config["retry_of"], config["analyst_action_id"]) == (handed_on, first["id"])
            refused = await _confirm(env, chat_id, second["id"], 1)
            assert (refused.status_code, refused.json()["detail"]) == (409, analyst_actions.IN_FLIGHT_MSG)

    run(scenario())
