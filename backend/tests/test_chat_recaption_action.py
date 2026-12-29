"""Tests for Decision 25 Step 12: confirmed `recaption` action with multi-line prompts,
`{previous_caption}`, prompt-taking model picker with remote/billed warnings,
unconditional snapshot asking (`Action.asks = True`), 5-image trial with in-card sample
inspection and `continue` full run, and non-empty ID list guards against `fake_llm`."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from backend.models import BackgroundJob, Chat, ChatAction
from backend.services import analyst_actions, analyst_context, analyst_recaption, caption_setup
from backend.services.analyst_actions import Scope
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.tests.fake_llm import FAKE_REPLY, Reply
from backend.tests.test_chat_actions import _action, _confirm, _hold_worker, _preview, _versioning
from backend.tests.test_chat_caption_action import _job_row, _provider, _save_setup
from backend.tests.test_chat_file_actions import _images, _patch, _restore, _upload
from backend.tests.test_chat_send import _setup


async def _propose_block(env, fake_llm, chat_id: str, block_text: str) -> list[dict]:
    fake_llm.replies.append(Reply(text=f"Suggested.\n\n{block_text}\n"))
    r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": "Recaption them"})
    assert r.status_code == 200, r.text
    r = await env.client.get(f"{API}/chats/{chat_id}")
    assert r.status_code == 200, r.text
    return r.json()["messages"][-1]["actions"]


async def _set_snapshot_setting(env, enabled: bool) -> None:
    r = await env.client.patch(
        f"{API}/settings/thresholds",
        json={"analyst_snapshot_before_action": enabled},
    )
    assert r.status_code == 200, r.text


def _choice_by_key(p: dict, key: str) -> dict:
    return next(c for c in p["choices"] if c["key"] == key)


def test_parser_multiline_styles_scopes_and_linear_time():
    text = (
        "Here is the plan.\n\n"
        "```crucible-recaption\n"
        "scope: [[filter:3]]\n"
        "style: tags\n"
        "prompt:\n"
        "List the character's outfit and lighting: keep it concise.\n"
        "- Preserve details from: {previous_caption}\n"
        "```\n\n"
        "```crucible-recaption\n"
        "scope: images:4, 7, 4\n"
        "style: prose\n"
        "prompt: Single line prompt.\n"
        "```\n\n"
        "```crucible-recaption\n"
        "scope: [[finding:short_captions]]\n"
        "prompt:\n"
        "Expand to two sentences.\n"
        "```\n\n"
        "```crucible-recaption\n"
        "scope: all\n"
        "prompt:\n"
        "Rewrite everything cleanly.\n"
        "```\n"
    )
    items, dropped = analyst_recaption.parse_with_dropped(text)
    assert dropped == []
    assert len(items) == 4
    assert items[0].scope_kind == "filter" and items[0].numbers == (3,)
    assert items[0].style == "tags"
    assert items[0].prompt == (
        "List the character's outfit and lighting: keep it concise.\n"
        "- Preserve details from: {previous_caption}"
    )
    assert items[1].scope_kind == "images" and items[1].numbers == (4, 7)
    assert items[1].style == "detailed"  # "prose" normalized
    assert items[1].prompt == "Single line prompt."
    assert items[2].scope_kind == "finding" and items[2].finding_id == "short_captions"
    assert items[3].scope_kind == "all"

    # Malformed blocks produce privacy-safe drop reasons (never echoing secret text).
    bad = (
        "```crucible-recaption\n"
        "prompt:\n"
        "SECRET_TEXT_1\n"
        "```\n"
        "```crucible-recaption\n"
        "scope: all\n"
        "prompt:\n"
        "   \n"
        "```\n"
        "```crucible-recaption\n"
        "scope: all\n"
        "style: made_up_style\n"
        "prompt: SECRET_TEXT_2\n"
        "```\n"
        "```crucible-recaption\n"
        "scope: all\n"
        f"prompt: {'x' * 4001}\n"
        "```\n"
        "```crucible-recaption\n"
        f"scope: images:{','.join(str(i) for i in range(1, 105))}\n"
        "prompt: ok\n"
        "```\n"
    )
    ok_items, bad_reasons = analyst_recaption.parse_with_dropped(bad)
    assert ok_items == []
    assert len(bad_reasons) == 5
    joined = " | ".join(bad_reasons)
    assert "SECRET_TEXT" not in joined and "made_up_style" not in joined
    assert "missing a scope" in bad_reasons[0]
    assert "missing a prompt" in bad_reasons[1]
    assert "invalid style" in bad_reasons[2]
    assert "too long" in bad_reasons[3]
    assert "too many images" in bad_reasons[4]

    # Writing `recaption` inside `crucible-actions` explains it uses `crucible-recaption`.
    parsed_actions, dropped_actions = analyst_actions.parse_with_dropped(
        '```crucible-actions\nrecaption "describe it" all\n```'
    )
    assert parsed_actions == []
    assert dropped_actions == [{"action": "recaption", "reason": "recaption uses a crucible-recaption block"}]

    # Strictly linear time on hostile inputs both just under and over MAX_BLOCK_CHARS.
    hostile_inputs = [
        f"```crucible-recaption\nscope:{' ' * 8000}all\nprompt: hi\n```",
        f"```crucible-recaption\nscope: images:{'1,' * 99}{' ' * 7500}100\nprompt: hi\n```",
        f"```crucible-recaption\n{' ' * 4000}scope{' ' * 3900}\nprompt: hi\n```",
        f"```crucible-recaption\nscope: [[image:1]]{' ' * 7800}[[image:2]]\nprompt: hi\n```",
        f"```crucible-recaption\nscope:{' ' * 40000}all\nprompt: hi\n```",
    ]
    for sample in hostile_inputs:
        t0 = time.monotonic()
        analyst_recaption.parse_with_dropped(sample)
        assert time.monotonic() - t0 < 0.5, f"slow parse on len={len(sample)}"


def test_privacy_gating_and_past_actions_withholding(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, _prov, chat_id = await _setup(env)
            # `captions=False` still offers `recaption` (images go to the user-picked model).
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"captions": False}})
            assert r.status_code == 200
            prev = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "recaption" in prev["manifest"]["actions_offered"]
            assert "crucible-recaption" in prev["messages"][0]["content"]

            # `numbers=False` hides and drops `crucible-recaption`.
            r = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"numbers": False}})
            assert r.status_code == 200
            prev = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})).json()
            assert "recaption" not in prev["manifest"]["actions_offered"]
            assert "crucible-recaption" not in prev["messages"][0]["content"]

            fake_llm.replies.append(Reply(text="```crucible-recaption\nscope: all\nprompt: SECRET_PROMPT\n```"))
            r = await env.client.post(f"{API}/chats/{chat_id}/messages", json={"content": "hi"})
            assert r.status_code == 200
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            last = detail["messages"][-1]
            assert last["actions"] == []
            assert any(d["action"] == "recaption" for d in (last["dropped_actions"] or []))

            # Re-enable `numbers` and `captions`, give `a.png` a caption so `captions` is
            # actually sent in the reply's manifest, propose a recaption, then turn
            # `captions` off and verify `parent_withheld` hides the prompt in
            # `## Actions in this chat`.
            await _patch(env, _ds["id"], {"a.png": {"caption_text": "existing caption"}})
            r = await env.client.patch(
                f"{API}/chats/{chat_id}",
                json={"privacy": {"numbers": True, "captions": True}},
            )
            assert r.status_code == 200
            actions = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt:\nSECRET_LINE_ONE\nLine two.\n```",
            )
            assert len(actions) == 1

            async with env.Session() as db:
                chat = await db.get(Chat, chat_id)
                sec_visible, _, _ = await analyst_context._past_actions_section(
                    db, chat, {c: True for c in analyst_context.PRIVACY_CATEGORIES}
                )
                assert sec_visible is not None and "SECRET_LINE_ONE" in sec_visible.text
                # Turning `captions` off withholds the reply that had `captions` on.
                priv_off = {c: True for c in analyst_context.PRIVACY_CATEGORIES}
                priv_off["captions"] = False
                sec_hidden, _, _ = await analyst_context._past_actions_section(db, chat, priv_off)
                assert sec_hidden is not None
                assert "SECRET_LINE_ONE" not in sec_hidden.text
                assert "(prompt not shared)" in sec_hidden.text

    run(scenario())


def test_model_choices_filter_prompt_takers_and_show_warnings(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            cloud = await _provider(env, "cloud", "https://api.example.com/v1", "vision-1", send_images=True)
            lan_paid = await _provider(env, "lan", "http://localhost:5000/v1", "local-1", billed=True)
            # Saved model does not take a custom prompt -> excluded, choice note explains why.
            await _save_setup(env, {"selectedModel": "florence2_large"})

            (a,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt:\nDescribe carefully.\n```",
            )
            p = await _preview(env, chat_id, a["id"])
            model_choice = _choice_by_key(p, "model")
            opts = {o["value"]: o for o in model_choice["options"]}

            assert model_choice["default"] is None
            assert "does not take a custom prompt" in (model_choice["note"] or "")
            assert not any(v.startswith(("florence2", "paligemma2", "wd14:")) for v in opts)
            assert any(v.startswith("joycaption_") for v in opts)
            assert f"openai_compat:{prov['id']}:fake-chat" in opts
            assert opts[f"openai_compat:{prov['id']}:fake-chat"]["warning"] is None
            assert (
                opts[f"openai_compat:{cloud['id']}:vision-1"]["warning"]
                == "Sends the images to api.example.com, off this machine, and each image is a paid call."
            )
            assert (
                opts[f"openai_compat:{lan_paid['id']}:local-1"]["warning"]
                == "Each image is a paid call to this provider."
            )

            # Provider billing changed after preview -> 409 before confirm.
            r = await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})
            assert r.status_code == 200, r.text
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={
                    "expected_count": 1,
                    "choice": {"model": f"openai_compat:{prov['id']}:fake-chat"},
                    "detail": p["detail"],
                    "snapshot": True,
                },
            )
            assert r.status_code == 409 and "changed since the card" in r.text

    run(scenario())


def test_snapshot_asking_when_setting_off_and_versioning_off(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}"})
            (a,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt:\nNew caption.\n```",
            )
            model_val = f"openai_compat:{prov['id']}:fake-chat"

            # Setting ON + versioning OFF -> refuses confirm.
            await _versioning(env, "off")
            await _set_snapshot_setting(env, True)
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot_asks_always"] is True
            assert p["snapshot_options"] == [True]
            assert p["snapshot_refusal"] == analyst_actions.VERSIONING_OFF_MSG
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={"expected_count": 1, "choice": {"model": model_val}, "detail": p["detail"], "snapshot": True},
            )
            assert r.status_code == 409 and "Versioning is off" in r.text

            # Setting OFF + versioning ON -> offers [True, False], refuses omitted snapshot.
            await _versioning(env, "auto")
            await _set_snapshot_setting(env, False)
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot_options"] == [True, False]
            assert p["snapshot_refusal"] is None
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={"expected_count": 1, "choice": {"model": model_val}, "detail": p["detail"]},
            )
            assert r.status_code == 409 and "Pick whether to take a snapshot first" in r.text

            # Setting flipped back ON before confirm -> 409 SNAPSHOT_CHANGED_MSG.
            await _set_snapshot_setting(env, True)
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={"expected_count": 1, "choice": {"model": model_val}, "detail": p["detail"], "snapshot": False},
            )
            assert r.status_code == 409 and "snapshot setting has changed" in r.text

            # Setting OFF + versioning OFF -> offers [False] only and runs without snapshot.
            await _versioning(env, "off")
            await _set_snapshot_setting(env, False)
            p = await _preview(env, chat_id, a["id"])
            assert p["snapshot_options"] == [False]
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={"expected_count": 1, "choice": {"model": model_val}, "detail": p["detail"], "snapshot": False},
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id is None and row.snapshot is False
            assert (await wait_for_job(env, row.result["caption_job_id"]))["status"] == "completed"
            imgs = await _images(env, ds["id"])
            assert imgs["a.png"].caption_text == FAKE_REPLY

    run(scenario())


def test_trial_of_5_continue_full_run_and_restore(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)  # a.png
            await _versioning(env, "auto")
            await _set_snapshot_setting(env, True)
            extra_names = [f"img_{i}.png" for i in range(2, 8)]
            await _upload(env, ds["id"], extra_names)
            all_names = ["a.png", *extra_names]
            originals = {name: f"old caption for {name}" for name in all_names}
            await _patch(env, ds["id"], {name: {"caption_text": cap} for name, cap in originals.items()})
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}", "stripHedges": True})

            block = (
                "```crucible-recaption\n"
                "scope: all\n"
                "prompt:\n"
                "Describe the scene in two sentences.\n"
                "Rewrite accurately from: {previous_caption}\n"
                "```"
            )
            (a,) = await _propose_block(env, fake_llm, chat_id, block)
            assert (a["action"], a["scope_kind"], a["count_at_proposal"]) == ("recaption", "all", 7)
            assert a["title"] == "Recaption 7 images"

            p = await _preview(env, chat_id, a["id"])
            assert (p["count"], p["refusals"]) == (7, [])
            model_val = f"openai_compat:{prov['id']}:fake-chat"
            assert _choice_by_key(p, "model")["default"] == model_val
            assert _choice_by_key(p, "run_mode")["default"] == "trial"
            assert p["detail"]["verb"] == "recaption"
            assert p["detail"]["uses_previous_caption"] is True
            assert "Describe the scene in two sentences.\nRewrite accurately from: {previous_caption}" == p["detail"]["prompt"]
            assert any("Overwrites existing captions on all 7 images" in n for n in p["detail"]["notes"])

            # 1) Confirm trial of 5.
            fake_llm.requests.clear()
            r = await _confirm(env, chat_id, a["id"], 7)
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert row.status == "done" and row.version_id is not None
            assert row.result["trial"] is True
            assert row.result["images"] == 5 and row.result["remaining_count"] == 2
            trial_ids = row.result["trial_ids"]
            assert len(trial_ids) == 5
            trial_version_id = row.version_id

            trial_job_id = row.result["caption_job_id"]
            assert (await wait_for_job(env, trial_job_id))["status"] == "completed"
            trial_cfg = (await _job_row(env, trial_job_id)).config
            assert trial_cfg["image_ids"] == trial_ids
            assert (trial_cfg["overwrite"], trial_cfg["rename_on_caption"], trial_cfg["delimiter_mode"]) == (
                True, False, "overwrite"
            )
            assert trial_cfg["strip_hedges"] is True
            assert trial_cfg["analyst_action_id"] == a["id"]

            imgs = await _images(env, ds["id"])
            by_id = {img.id: img for img in imgs.values()}
            for tid in trial_ids:
                assert by_id[tid].caption_text == FAKE_REPLY
            remaining_ids = [img.id for img in imgs.values() if img.id not in set(trial_ids)]
            assert len(remaining_ids) == 2
            for rid in remaining_ids:
                assert by_id[rid].caption_text == originals[by_id[rid].filename]

            # Every trial call received the multi-line prompt with that image's previous caption filled in.
            sent_texts = [str(req["json"]) for req in fake_llm.requests]
            assert len(sent_texts) == 5
            for tid in trial_ids:
                fname = by_id[tid].filename
                assert any(
                    "Describe the scene in two sentences." in s and f"old caption for {fname}" in s
                    for s in sent_texts
                )

            # 2) Inspect continue-preview.
            cp_r = await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/continue-preview")
            assert cp_r.status_code == 200, cp_r.text
            cp = cp_r.json()
            assert cp["remaining_count"] == 2
            assert cp["refusals"] == []
            assert len(cp["trial_samples"]) == 5
            assert all(s["caption_text"] == FAKE_REPLY for s in cp["trial_samples"])

            # 3) Continue onto the rest — concurrent double-click runs once.
            fake_llm.requests.clear()
            c1, c2 = await asyncio.gather(
                env.client.post(
                    f"{API}/chats/{chat_id}/actions/{a['id']}/continue",
                    json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
                ),
                env.client.post(
                    f"{API}/chats/{chat_id}/actions/{a['id']}/continue",
                    json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
                ),
            )
            statuses = sorted([c1.status_code, c2.status_code])
            assert statuses == [200, 409], (c1.text, c2.text)
            winner = c1 if c1.status_code == 200 else c2
            assert (await wait_for_job(env, winner.json()["job_id"]))["status"] == "completed"

            row = await _action(env, a["id"])
            assert row.status == "done"
            assert row.version_id is not None and row.version_id != trial_version_id
            assert row.result["trial_version_id"] == trial_version_id
            rest_job_id = row.result["rest_job_id"]
            assert rest_job_id and row.result["rest_images"] == 2 and row.result["remaining_count"] == 0
            assert (await wait_for_job(env, rest_job_id))["status"] == "completed"

            rest_cfg = (await _job_row(env, rest_job_id)).config
            assert set(rest_cfg["image_ids"]) == set(remaining_ids)
            assert len(fake_llm.requests) == 2
            for rid in remaining_ids:
                fname = by_id[rid].filename
                assert any(f"old caption for {fname}" in str(req["json"]) for req in fake_llm.requests)

            imgs = await _images(env, ds["id"])
            assert all(img.caption_text == FAKE_REPLY for img in imgs.values())

            # 4) Restore the trial snapshot -> all 7 captions & sidecars return to originals.
            await _restore(env, ds["id"], trial_version_id)
            imgs = await _images(env, ds["id"])
            for name, orig in originals.items():
                assert imgs[name].caption_text == orig
                txt = Path(imgs[name].file_path).with_suffix(".txt")
                assert txt.read_text(encoding="utf-8").strip() == orig

    run(scenario())


def test_direct_full_run_and_small_scope_no_trial_choice(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}"})
            model_val = f"openai_compat:{prov['id']}:fake-chat"

            # Small scope (3 <= 5): no `run_mode` choice offered.
            await _upload(env, ds["id"], ["b.png", "c.png"])
            (a_small,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt: Small scope prompt.\n```",
            )
            p_small = await _preview(env, chat_id, a_small["id"])
            assert [c["key"] for c in p_small["choices"]] == ["model"]

            # Larger scope (6 > 5) with `run_mode="all"` runs all 6 directly.
            await _upload(env, ds["id"], ["d.png", "e.png", "f.png"])
            (a_all,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt: All six at once.\n```",
            )
            p_all = await _preview(env, chat_id, a_all["id"])
            assert [c["key"] for c in p_all["choices"]] == ["model", "run_mode"]
            r = await _confirm(env, chat_id, a_all["id"], 6, {"model": model_val, "run_mode": "all"})
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a_all["id"])
            assert row.status == "done" and row.result["trial"] is False and row.result["images"] == 6
            assert (await wait_for_job(env, row.result["caption_job_id"]))["status"] == "completed"
            imgs = await _images(env, ds["id"])
            assert all(img.caption_text == FAKE_REPLY for img in imgs.values())

            # Continuing a non-trial recaption is refused.
            cp = await env.client.get(f"{API}/chats/{chat_id}/actions/{a_all['id']}/continue-preview")
            assert cp.status_code == 409

    run(scenario())


def test_continue_snapshot_asking_empty_id_guard_and_in_flight(fake_llm, tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _set_snapshot_setting(env, False)
            await _upload(env, ds["id"], [f"p_{i}.png" for i in range(2, 8)])
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}"})
            model_val = f"openai_compat:{prov['id']}:fake-chat"

            # Direct empty-id guard on `_recaption_execute`: NEVER calls `start_caption_job`.
            called = False

            async def _boom(*args, **kwargs):
                nonlocal called
                called = True
                raise AssertionError("start_caption_job must not be called with an empty id list")

            from backend.routers import captioning as cap_router

            with monkeypatch.context() as mp:
                mp.setattr(cap_router, "start_caption_job", _boom)
                async with env.Session() as db:
                    out = await analyst_actions._recaption_execute(
                        db, ds["id"], Scope("all", refs={"prompt": "hi"}), [],
                        {"model": model_val}, action_id=1, confirmed={},
                    )
            assert out.status == "stale" and not called

            # Propose two different recaption cards on the same `all` scope.
            (a1,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt: Prompt one.\n```",
            )
            (a2,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt: Prompt two.\n```",
            )

            # Hold worker while a1 is queued -> a2 is blocked by `_in_flight` even though its prompt differs!
            gate = await _hold_worker(env)
            p1 = await _preview(env, chat_id, a1["id"])
            r1 = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a1['id']}/confirm",
                json={
                    "expected_count": 7,
                    "choice": {"model": model_val, "run_mode": "trial"},
                    "detail": p1["detail"],
                    "snapshot": False,
                },
            )
            assert r1.status_code == 200, r1.text
            p2 = await _preview(env, chat_id, a2["id"])
            assert analyst_actions.IN_FLIGHT_MSG in p2["refusals"]
            gate.set()

            assert (await wait_for_job(env, r1.json()["job_id"]))["status"] == "completed"
            row1 = await _action(env, a1["id"])
            assert row1.version_id is None and row1.snapshot is False
            assert (await wait_for_job(env, row1.result["caption_job_id"]))["status"] == "completed"

            # Setting is OFF + versioning ON: continue-preview offers [True, False] and asks!
            cp = (await env.client.get(f"{API}/chats/{chat_id}/actions/{a1['id']}/continue-preview")).json()
            assert cp["snapshot_options"] == [True, False]
            r_no_snap = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a1['id']}/continue",
                json={"expected_count": 2, "detail": cp["detail"]},
            )
            assert r_no_snap.status_code == 409 and "Pick whether to take a snapshot first" in r_no_snap.text

            # User chooses `snapshot=True` for the rest even though trial had no snapshot!
            r_cont = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a1['id']}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert r_cont.status_code == 200, r_cont.text
            assert (await wait_for_job(env, r_cont.json()["job_id"]))["status"] == "completed"
            row1 = await _action(env, a1["id"])
            assert row1.status == "done" and row1.version_id is not None and row1.snapshot is True
            assert row1.result["trial_version_id"] is None
            assert (await wait_for_job(env, row1.result["rest_job_id"]))["status"] == "completed"

            # Calling continue again after rest already ran is refused.
            r_again = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a1['id']}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert r_again.status_code == 409 and "already queued" in r_again.text

    run(scenario())


def test_continue_refused_when_trial_running_or_no_remaining_or_drift(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _set_snapshot_setting(env, True)
            await _upload(env, ds["id"], [f"q_{i}.png" for i in range(2, 8)])
            await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}"})

            (a,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt: Check guards.\n```",
            )
            r = await _confirm(env, chat_id, a["id"], 7)
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            trial_job_id = row.result["caption_job_id"]
            assert (await wait_for_job(env, trial_job_id))["status"] == "completed"

            # Simulate trial job still running -> continue refused.
            async with env.Session() as db:
                j = await db.get(BackgroundJob, trial_job_id)
                j.status = "running"
                await db.commit()
            cp_running = (await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/continue-preview")).json()
            assert any("Wait for the 5-image trial" in msg for msg in cp_running["refusals"])
            r_run = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/continue",
                json={"expected_count": 2, "detail": cp_running["detail"], "snapshot": True},
            )
            assert r_run.status_code == 409 and "Wait for the 5-image trial" in r_run.text
            async with env.Session() as db:
                j = await db.get(BackgroundJob, trial_job_id)
                j.status = "completed"
                await db.commit()

            # Provider drift before continue -> 409.
            cp = (await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/continue-preview")).json()
            r_prov = await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})
            assert r_prov.status_code == 200
            r_drift = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert r_drift.status_code == 409 and "changed since the card" in r_drift.text

            # Delete the 2 remaining images -> remaining_count becomes 0, refused cleanly.
            imgs = await _images(env, ds["id"])
            trial_set = set(row.result["trial_ids"])
            rem_ids = [img.id for img in imgs.values() if img.id not in trial_set]
            for rid in rem_ids:
                dr = await env.client.delete(f"{API}/images/{rid}")
                assert dr.status_code == 204
            cp_empty = (await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/continue-preview")).json()
            assert cp_empty["remaining_count"] == 0
            assert any("No remaining images" in msg for msg in cp_empty["refusals"])
            r_empty = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/continue",
                json={"expected_count": 0, "detail": cp_empty["detail"], "snapshot": True},
            )
            assert r_empty.status_code == 409 and "No remaining images" in r_empty.text

    run(scenario())


async def _run_trial_fixture(env, fake_llm, *, replies=(), snapshot=True, captions=True, block=None):
    """Helper: 7 images, finished 5-image trial, and its continue-preview."""
    ds, prov, chat_id = await _setup(env)  # a.png
    await _versioning(env, "auto")
    await _set_snapshot_setting(env, snapshot)
    names = ["a.png"] + [f"img_{i}.png" for i in range(2, 8)]
    await _upload(env, ds["id"], names[1:])
    if captions:
        await _patch(env, ds["id"], {n: {"caption_text": f"old {n}"} for n in names})
    await _save_setup(env, {"selectedModel": f"openai_compat:{prov['id']}"})
    block_text = block or "```crucible-recaption\nscope: all\nprompt: Describe it.\n```"
    (a,) = await _propose_block(env, fake_llm, chat_id, block_text)
    p = await _preview(env, chat_id, a["id"])
    fake_llm.replies.extend(replies)
    r = await env.client.post(
        f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
        json={"expected_count": 7, "choice": {}, "detail": p["detail"], "snapshot": snapshot},
    )
    assert r.status_code == 200, r.text
    await wait_for_job(env, r.json()["job_id"])
    row = await _action(env, a["id"])
    await wait_for_job(env, row.result["caption_job_id"])
    cp = (await env.client.get(f"{API}/chats/{chat_id}/actions/{a['id']}/continue-preview")).json()
    return ds, prov, chat_id, a["id"], row, cp


def test_failed_partial_hand_edited_and_restored_trial_images(fake_llm, tmp_path):
    """Bug 1: failed/partial/restored trial images return to remaining_ids, while
    succeeded trial images and post-trial hand edits stay out."""
    async def scenario():
        # 1) All 5 trial calls fail -> remaining_count == 7, samples marked captioned=False,
        # and Run the rest captions all 7.
        async with api_env(tmp_path / "all_fail") as env:
            bad = [Reply(status=400, error={"error": {"message": "bad model"}}) for _ in range(5)]
            ds, _prov, chat_id, aid, _row, cp = await _run_trial_fixture(env, fake_llm, replies=bad)
            assert cp["remaining_count"] == 7
            assert len(cp["trial_samples"]) == 5
            assert all(s["captioned"] is False and s["caption_text"] == "" for s in cp["trial_samples"])
            rc = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 7, "detail": cp["detail"], "snapshot": True},
            )
            assert rc.status_code == 200, rc.text
            assert (await wait_for_job(env, rc.json()["job_id"]))["status"] == "completed"
            row = await _action(env, aid)
            assert (await wait_for_job(env, row.result["rest_job_id"]))["status"] == "completed"
            imgs = await _images(env, ds["id"])
            assert all(img.caption_text == FAKE_REPLY for img in imgs.values())

        # 2) Partial failure (2 succeed, 3 fail) + hand edit on 1 failed image ->
        # remaining_count == 4, and Run the rest leaves the 2 succeeded + 1 hand edit intact.
        async with api_env(tmp_path / "partial") as env:
            mixed = [
                Reply(text="trial cap 1"),
                Reply(text="trial cap 2"),
                Reply(status=500, error={"error": {"message": "boom"}}),
                Reply(status=500, error={"error": {"message": "boom"}}),
                Reply(status=500, error={"error": {"message": "boom"}}),
            ]
            ds, _prov, chat_id, aid, _row, cp = await _run_trial_fixture(env, fake_llm, replies=mixed)
            assert cp["remaining_count"] == 5
            ok_samples = [s for s in cp["trial_samples"] if s["captioned"]]
            failed_samples = [s for s in cp["trial_samples"] if not s["captioned"]]
            assert len(ok_samples) == 2 and len(failed_samples) == 3
            assert all(s["caption_text"] == "" for s in failed_samples)

            # Hand-edit one of the failed trial images -> counts as done.
            edited_id = failed_samples[0]["id"]
            er = await env.client.put(f"{API}/captions/image/{edited_id}", json={"caption_text": "manual edit"})
            assert er.status_code == 200, er.text
            cp2 = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            assert cp2["remaining_count"] == 4

            rc = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 4, "detail": cp2["detail"], "snapshot": True},
            )
            assert rc.status_code == 200, rc.text
            assert (await wait_for_job(env, rc.json()["job_id"]))["status"] == "completed"
            row = await _action(env, aid)
            assert (await wait_for_job(env, row.result["rest_job_id"]))["status"] == "completed"
            imgs_by_id = {img.id: img for img in (await _images(env, ds["id"])).values()}
            assert imgs_by_id[edited_id].caption_text == "manual edit"
            for s in ok_samples:
                assert imgs_by_id[s["id"]].caption_text in ("trial cap 1", "trial cap 2")

        # 3) Restoring the pre-trial snapshot resets `captioned_at`, returning all 5
        # restored trial images to `remaining_ids`.
        async with api_env(tmp_path / "restore") as env:
            ds, _prov, chat_id, aid, trial_row, cp = await _run_trial_fixture(env, fake_llm)
            assert cp["remaining_count"] == 2
            await _restore(env, ds["id"], trial_row.version_id)
            cp_after = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            assert cp_after["remaining_count"] == 7
            assert all(s["captioned"] is False and s["caption_text"] == "" for s in cp_after["trial_samples"])

    run(scenario())


def test_rest_reuses_trial_settings_and_catches_provider_drift(fake_llm, tmp_path):
    """Bug 3: Run the rest reuses the trial's settings even after Captioning page edits,
    while still catching live provider host/billing changes."""
    async def scenario():
        async with api_env(tmp_path) as env:
            _ds, prov, chat_id, aid, trial_row, _cp = await _run_trial_fixture(env, fake_llm)
            # Change every Captioning page setting, including selectedModel -> non-prompt model.
            await _save_setup(env, {
                "selectedModel": "florence2_large",
                "style": "tags",
                "dedupeTags": True,
                "stripRefusals": False,
                "stripHedges": True,
            })
            cp = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            assert cp["refusals"] == [] and cp["remaining_count"] == 2

            rc = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert rc.status_code == 200, rc.text
            assert (await wait_for_job(env, rc.json()["job_id"]))["status"] == "completed"
            row = await _action(env, aid)
            assert (await wait_for_job(env, row.result["rest_job_id"]))["status"] == "completed"

            first_cfg = (await _job_row(env, trial_row.result["caption_job_id"])).config
            rest_cfg = (await _job_row(env, row.result["rest_job_id"])).config
            for key in ("model", "style", "dedupe_tags", "strip_refusals", "strip_hedges"):
                assert rest_cfg[key] == first_cfg[key], (key, rest_cfg[key], first_cfg[key])

    run(scenario())


def test_continuation_failures_cancel_stop_restart_and_pm039_revert_to_done(fake_llm, tmp_path):
    """Bugs 2 & 4 + PM-039: a continuation that never queues a rest job reverts cleanly to
    `done` with the trial record, `version_id`, and `snapshot` restored, honest `rest_error`
    (never 'Nothing was done'), and retrying succeeds."""
    async def scenario():
        async with api_env(tmp_path) as env:
            from backend.workers.job_queue import job_queue

            ds, prov, chat_id, aid, trial_row, cp = await _run_trial_fixture(env, fake_llm)
            trial_version_id = trial_row.version_id
            trial_ids = trial_row.result["trial_ids"]

            # 1) Queued continuation cancelled via DELETE /jobs/{id}.
            gate = await _hold_worker(env)
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            assert (await env.client.delete(f"{API}/jobs/{job_id}")).status_code == 204
            gate.set()
            await wait_for_job(env, job_id)
            row = await _action(env, aid)
            assert row.status == "done" and row.error is None
            assert row.version_id == trial_version_id and row.snapshot is True
            assert row.result["trial_ids"] == trial_ids
            assert row.result["rest_error"] and "Nothing was done" not in row.result["rest_error"]
            cp_retry = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            assert cp_retry["refusals"] == []

            # 2) Versioning turned off while continuation waits -> reverts to done with trial intact.
            gate = await _hold_worker(env)
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp_retry["detail"], "snapshot": True},
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            await _versioning(env, "off")
            gate.set()
            assert (await wait_for_job(env, job_id))["status"] == "failed"
            row = await _action(env, aid)
            assert row.status == "done" and row.version_id == trial_version_id
            assert row.result["trial_ids"] == trial_ids
            assert "Versioning was turned off" in row.result["rest_error"]
            await _versioning(env, "auto")

            # 3) Provider billing changed while continuation waits -> reverts to done with trial intact.
            cp3 = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            gate = await _hold_worker(env)
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp3["detail"], "snapshot": True},
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            assert (await env.client.patch(f"{API}/providers/{prov['id']}", json={"billed": True})).status_code == 200
            gate.set()
            assert (await wait_for_job(env, job_id))["status"] == "failed"
            row = await _action(env, aid)
            assert row.status == "done" and row.version_id == trial_version_id
            assert row.result["trial_ids"] == trial_ids
            assert "provider" in row.result["rest_error"].lower()

            # 4) Running continuation stopped cooperatively before starting rest.
            cp4 = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            gate = await _hold_worker(env)
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp4["detail"], "snapshot": True},
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            job_queue.request_cancel(job_id)
            gate.set()
            assert (await wait_for_job(env, job_id))["status"] == "cancelled"
            row = await _action(env, aid)
            assert row.status == "done" and row.version_id == trial_version_id
            assert "Nothing was done" not in row.result["rest_error"]
            assert "Nothing else was captioned" in row.result["rest_error"]

            # 5) Startup `mark_interrupted()` while continuation is running -> reverts to done.
            async with env.Session() as db:
                interrupted_job = BackgroundJob(
                    job_type=analyst_actions.JOB_TYPE,
                    label="Analyst: Recaption remaining 2 images",
                    dataset_id=ds["id"],
                    status="running",
                    total_items=2,
                )
                db.add(interrupted_job)
                await db.flush()
                act = await db.get(ChatAction, aid)
                act.status = "running"
                act.version_id = None
                act.snapshot = True
                act.job_id = interrupted_job.id
                await db.commit()
            assert await analyst_actions.mark_interrupted() == 1
            row = await _action(env, aid)
            assert row.status == "done" and row.version_id == trial_version_id and row.snapshot is True
            assert "Nothing was done" not in row.result["rest_error"]
            assert "Nothing else was captioned" in row.result["rest_error"]

            # 6) Retrying Run the rest after all those failures clears `rest_error` and succeeds!
            cp_ok = (await env.client.get(f"{API}/chats/{chat_id}/actions/{aid}/continue-preview")).json()
            assert cp_ok["refusals"] == []
            r_ok = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp_ok["detail"], "snapshot": True},
            )
            assert r_ok.status_code == 200, r_ok.text
            assert (await wait_for_job(env, r_ok.json()["job_id"]))["status"] == "completed"
            row = await _action(env, aid)
            assert row.status == "done" and row.result.get("rest_job_id")
            assert "rest_error" not in row.result
            assert (await wait_for_job(env, row.result["rest_job_id"]))["status"] == "completed"

        # 7) PM-039 guard: deleted chat + reused rowid during queued continuation never
        # modifies another chat's card.
        async with api_env(tmp_path / "pm039") as env:
            ds, prov, chat_id, aid, _trial_row, cp = await _run_trial_fixture(env, fake_llm)
            gate = await _hold_worker(env)
            r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert r.status_code == 200, r.text
            cont_job_id = r.json()["job_id"]
            assert (await env.client.delete(f"{API}/chats/{chat_id}")).status_code == 204
            # Create a second chat whose new action reuses the freed `aid`.
            c2 = (await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"provider_id": prov["id"]})).json()
            (new_a,) = await _propose_block(
                env, fake_llm, c2["id"],
                "```crucible-recaption\nscope: all\nprompt: Innocent card.\n```",
            )
            assert new_a["id"] == aid
            await _versioning(env, "off")
            gate.set()
            await wait_for_job(env, cont_job_id)
            innocent = await _action(env, new_a["id"])
            assert innocent.status == "pending" and innocent.result is None and innocent.error is None

    run(scenario())


def test_prose_prompt_defaults_over_saved_tag_style_and_preserves_commas(fake_llm, tmp_path):
    """Bug 7: a recaption block with no `style:` defaults to prose (`detailed`) even when
    the Captioning page saved a tag style + `dedupeTags`, so commas in prose are never cut."""
    setup = caption_setup.parse_setup({"selectedModel": "openai_compat:p", "style": "tags", "dedupeTags": True})
    fields = analyst_recaption.build_request_fields(setup, "openai_compat:p:m", "Describe it in two sentences.", None)
    assert fields["style"] == "detailed"
    assert not (fields["style"] == "tags" and fields["dedupe_tags"])
    # Explicit `style: tags` still applies tag post-processing.
    tag_fields = analyst_recaption.build_request_fields(setup, "openai_compat:p:m", "List tags.", "tags")
    assert tag_fields["style"] == "tags" and tag_fields["dedupe_tags"] is True

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _save_setup(env, {
                "selectedModel": f"openai_compat:{prov['id']}",
                "style": "tags",
                "dedupeTags": True,
            })
            (a,) = await _propose_block(
                env, fake_llm, chat_id,
                "```crucible-recaption\nscope: all\nprompt: Describe the scene in prose.\n```",
            )
            prose = "Behind her, a car, a dog and a red dress with a car in the distance."
            fake_llm.replies.append(Reply(text=prose))
            r = await _confirm(env, chat_id, a["id"], 1)
            assert r.status_code == 200, r.text
            assert (await wait_for_job(env, r.json()["job_id"]))["status"] == "completed"
            row = await _action(env, a["id"])
            assert (await wait_for_job(env, row.result["caption_job_id"]))["status"] == "completed"
            imgs = await _images(env, ds["id"])
            assert imgs["a.png"].caption_text == prose

    run(scenario())


def test_finding_scope_end_to_end_trial_and_rest(fake_llm, tmp_path):
    """Finding scope (`uncaptioned`) runs end to end through the 5-image trial and Run the rest."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, aid, _trial_row, cp = await _run_trial_fixture(
                env, fake_llm, captions=False,
                block="```crucible-recaption\nscope: [[finding:uncaptioned]]\nprompt: Caption it.\n```",
            )
            assert cp["remaining_count"] == 2
            assert len(cp["trial_samples"]) == 5
            assert all(s["captioned"] is True and s["caption_text"] == FAKE_REPLY for s in cp["trial_samples"])
            rc = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert rc.status_code == 200, rc.text
            assert (await wait_for_job(env, rc.json()["job_id"]))["status"] == "completed"
            row = await _action(env, aid)
            assert (await wait_for_job(env, row.result["rest_job_id"]))["status"] == "completed"
            imgs = await _images(env, ds["id"])
            assert all(img.caption_text == FAKE_REPLY for img in imgs.values())

    run(scenario())


def test_trial_without_snapshot_rest_with_snapshot_preserves_trial_snapshot_flag(fake_llm, tmp_path):
    """Bug 5 backend contract: trial without snapshot + rest with snapshot keeps
    `trial_snapshot=False` so the card knows the rest snapshot does not undo the trial."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id, aid, _trial_row, cp = await _run_trial_fixture(env, fake_llm, snapshot=False)
            rc = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{aid}/continue",
                json={"expected_count": 2, "detail": cp["detail"], "snapshot": True},
            )
            assert rc.status_code == 200, rc.text
            assert (await wait_for_job(env, rc.json()["job_id"]))["status"] == "completed"
            row = await _action(env, aid)
            assert (await wait_for_job(env, row.result["rest_job_id"]))["status"] == "completed"
            assert row.result["trial_snapshot"] is False
            assert row.result["trial_version_id"] is None
            assert row.version_id is not None
            await _restore(env, ds["id"], row.version_id)
            captions = [img.caption_text for img in (await _images(env, ds["id"])).values()]
            assert captions.count(FAKE_REPLY) == 5

    run(scenario())
