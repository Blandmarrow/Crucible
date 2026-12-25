"""Decision 25 Step 16: `set_threshold` analyst action.

Lets the analyst suggest a global score-derived quality flag threshold (blur, noise,
uniformity, watermark, NSFW) inside `crucible-actions`, previewing the exact before/after
flag counts in the current dataset via `reflag_service.preview_reflag`, clearly stating
that thresholds are shared by every dataset, running inline at Confirm with one-click
Undo, and refusing Undo if the user edited that threshold manually in Settings since.
"""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import delete, select

from backend.models import ChatActionChange, Image
from backend.models.threshold_settings import ThresholdSettings
from backend.services import analyst_actions, reflag_service
from backend.services.threshold_service import format_threshold_value
from backend.tests.conftest import API, api_env, run
from backend.tests.fake_llm import Reply
from backend.tests.test_chat_file_actions import _images, _upload
from backend.tests.test_chat_send import _send, _setup


async def _set_image_fields(env, img_id: str, **fields) -> None:
    async with env.Session() as db:
        row = await db.get(Image, img_id)
        for k, v in fields.items():
            setattr(row, k, v)
        await db.commit()


async def _get_thresholds(env) -> dict:
    r = await env.client.get(f"{API}/settings/thresholds")
    assert r.status_code == 200, r.text
    return r.json()


async def _send_reply(env, fake_llm, chat_id: str, reply_text: str) -> dict:
    fake_llm.replies.append(Reply(text=reply_text))
    r, events = await _send(env, chat_id, "Check thresholds")
    assert r.status_code == 200, r.text
    return events[-1][1]


async def _get_preview(env, chat_id: str, action_id: int) -> dict:
    r = await env.client.get(f"{API}/chats/{chat_id}/actions/{action_id}/preview")
    assert r.status_code == 200, r.text
    return r.json()


async def _do_confirm(env, chat_id: str, action_id: int, preview: dict) -> dict:
    r = await env.client.post(
        f"{API}/chats/{chat_id}/actions/{action_id}/confirm",
        json={
            "expected_count": preview["count"],
            "choice": {},
            "detail": preview["detail"],
            "snapshot": preview["snapshot"],
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _get_action(env, chat_id: str, action_id: int) -> dict:
    detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
    for m in detail["messages"]:
        for a in m.get("actions") or []:
            if a["id"] == action_id:
                return a
    raise AssertionError(f"action {action_id} not found")


# --- Parser & linear-time safety ----------------------------------------------


def test_parse_set_threshold_forgiving_strict_and_linear():
    parsed, dropped = analyst_actions.parse_with_dropped(
        "```crucible-actions\n"
        "set_threshold blur_threshold 150\n"
        "- set threshold blur: 150.0\n"
        'set_threshold: "watermark" = "0.75"\n'
        "set-threshold nsfw_threshold 0.6\n"
        "set_threshold noise 22.5\n"
        "set_threshold uniformity 8\n"
        "```"
    )
    # `blur_threshold 150` and `blur: 150.0` deduplicate into one ParsedAction, leaving
    # 5 distinct threshold suggestions (at `MAX_ACTIONS = 5`).
    assert len(parsed) == 5
    assert dropped == []
    assert [(p.action, p.scope_kind, p.arg, p.arg2) for p in parsed] == [
        ("set_threshold", "threshold", "blur_threshold", "150"),
        ("set_threshold", "threshold", "watermark_threshold", "0.75"),
        ("set_threshold", "threshold", "nsfw_threshold", "0.6"),
        ("set_threshold", "threshold", "noise_threshold", "22.5"),
        ("set_threshold", "threshold", "uniformity_threshold", "8"),
    ]

    # Invalid keys, duplicate_threshold, out-of-range values, and malformed syntax drop
    # with privacy-safe fixed reasons (never echoing unknown names).
    parsed2, dropped2 = analyst_actions.parse_with_dropped(
        "```crucible-actions\n"
        "set_threshold duplicate_threshold 10\n"
        "set_threshold SECRET_UNKNOWN_KEY 50\n"
        "set_threshold watermark_threshold 1.5\n"
        "set_threshold blur_threshold 0\n"
        "set_threshold blur_threshold -20\n"
        "set_threshold blur_threshold notanumber\n"
        "```"
    )
    assert parsed2 == []
    assert len(dropped2) == 6
    assert all(d["action"] == "set_threshold" for d in dropped2)
    assert "duplicate_threshold" in dropped2[0]["reason"]
    assert "SECRET_UNKNOWN_KEY" not in dropped2[1]["reason"]
    assert dropped2[1]["reason"] == "unknown threshold name for set_threshold"
    assert dropped2[2]["reason"] == "threshold value out of range for set_threshold"
    assert dropped2[3]["reason"] == "threshold value out of range for set_threshold"
    assert "set_threshold needs a threshold name" in dropped2[4]["reason"]
    assert "set_threshold needs a threshold name" in dropped2[5]["reason"]

    # Hostile 40k-space line must fail in strictly linear time (no ReDoS).
    hostile = f"```crucible-actions\nset_threshold{' ' * 40_000}blur_threshold 150 bad\n```"
    t0 = time.perf_counter()
    p_bad, d_bad = analyst_actions.parse_with_dropped(hostile)
    elapsed = time.perf_counter() - t0
    assert p_bad == []
    assert len(d_bad) == 1
    assert elapsed < 0.5, f"parser took {elapsed:.2f}s on 40k spaces"


def test_prompt_section_offers_set_threshold_even_without_tools():
    text = analyst_actions.prompt_section(["set_threshold"], tools=False)
    assert "set_threshold blur_threshold 150" in text
    assert "shared by every dataset" in text
    assert "watermark_threshold" in text
    assert "nsfw_threshold" in text


# --- Privacy & past-actions context -------------------------------------------


def test_set_threshold_privacy_and_past_actions(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, billed=True)
            ds_id = ds["id"]
            await _upload(env, ds_id, ["a.png"])
            # Billed provider defaults to `numbers=True` only (all other categories off):
            # `set_threshold` is still offered and storable.
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            assert r.status_code == 200, r.text
            assert "set_threshold" in r.json()["manifest"]["actions_offered"]
            assert "set_threshold" in r.json()["messages"][0]["content"]

            msg = await _send_reply(
                env, fake_llm, chat_id,
                "Raise blur.\n\n```crucible-actions\nset_threshold blur_threshold 150\n```",
            )
            assert len(msg["actions"]) == 1
            a = msg["actions"][0]
            assert a["action"] == "set_threshold"
            assert a["scope_kind"] == "threshold"
            assert a["title"] == "Set blur threshold to 150"
            assert a["changes_images"] is False
            assert a["invalidates"] == "thresholds"

            # Past-actions section shows allowlisted key + value under `numbers` only,
            # with zero extra privacy categories marked sent.
            r2 = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})
            assert r2.status_code == 200, r2.text
            sys_text = r2.json()["messages"][0]["content"]
            assert "set_threshold blur_threshold=150 (all datasets): pending" in sys_text
            cats = r2.json()["manifest"]["categories"]
            assert cats["numbers"]["sent"] is True
            for other in ("identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images"):
                assert cats[other]["sent"] is False

            # Turning `numbers` off hides `set_threshold` from the prompt and drops it.
            r_off = await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"numbers": False}})
            assert r_off.status_code == 200, r_off.text
            r3 = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "hi"})
            assert "set_threshold" not in r3.json()["manifest"]["actions_offered"]
            msg_off = await _send_reply(
                env, fake_llm, chat_id,
                "Try again.\n\n```crucible-actions\nset_threshold blur_threshold 200\n```",
            )
            assert msg_off["actions"] == []
            assert msg_off["dropped_actions"]

    run(go())


# --- Preview parity, Confirm, Undo, Drift, and Reflag integration -------------


def test_set_threshold_preview_confirm_undo_and_reflag(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, billed=False)
            ds_id = ds["id"]
            await _upload(env, ds_id, ["sharp.png", "soft.png", "rejected.png", "stale.png"])
            imgs = await _images(env, ds_id)

            # Seed realistic scores at default blur_threshold=100:
            # - sharp.png: 220 (not blurry at 100 or 150)
            # - soft.png: 120 (not blurry at 100, WOULD be blurry at 150)
            # - rejected.png: 80 in rejects/ (already blurry at 100 and 150, excluded from outside_rejects)
            # - stale.png: 50 with scores_stale=True (skipped by re-flag)
            await _set_image_fields(
                env, imgs["sharp.png"].id,
                blur_score=220.0, quality_flags={"is_blurry": False},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=False,
            )
            await _set_image_fields(
                env, imgs["soft.png"].id,
                blur_score=120.0, quality_flags={"is_blurry": False},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=False,
            )
            await _set_image_fields(
                env, imgs["rejected.png"].id,
                subfolder="rejects", blur_score=80.0,
                quality_flags={"is_blurry": True, "gate_rejected": True},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=False,
            )
            await _set_image_fields(
                env, imgs["stale.png"].id,
                blur_score=50.0, quality_flags={"is_blurry": False},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=True,
            )

            # Ensure versioning is off while analyst_snapshot_before_action is True:
            # `set_threshold` has `snapshot="never"` and `changes_images=False`, so it
            # must confirm cleanly even with versioning off.
            r_set = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"versioning_mode": "off", "analyst_snapshot_before_action": True},
            )
            assert r_set.status_code == 200

            msg = await _send_reply(
                env, fake_llm, chat_id,
                "Set blur to 150.\n\n```crucible-actions\nset_threshold blur_threshold 150\n```",
            )
            a = msg["actions"][0]
            assert a["count_at_proposal"] == 1  # soft.png outside rejects/

            # Compare preview directly against `reflag_service.preview_reflag`.
            prev = await _get_preview(env, chat_id, a["id"])
            async with env.Session() as db:
                reflag_prev = await reflag_service.preview_reflag(
                    db, ds_id, checks=["blur"], threshold_overrides={"blur_threshold": 150.0},
                )
            reflag_row = reflag_prev["checks"][0]
            assert prev["stale"] is False
            assert prev["refusals"] == []
            assert prev["count"] == reflag_row["after_outside_rejects"] == 1
            assert prev["filter_spec"] is None
            assert prev["sample_ids"] == []
            assert prev["snapshot"] is False
            assert prev["undo"] is True
            assert prev["changes_images"] is False
            notes_joined = "\n".join(prev["detail"]["notes"])
            assert "shared by every dataset" in notes_joined
            assert "would flag 1 image outside rejects/" in notes_joined
            assert "currently 0; 1 change across 3 scored images" in notes_joined
            assert "excluding rejects/" in notes_joined
            assert "1 image with stale scores would be skipped" in notes_joined
            assert "Existing flags stay as they are" in notes_joined

            # Confirm inline.
            confirmed = await _do_confirm(env, chat_id, a["id"], prev)
            assert confirmed["status"] == "done"
            assert confirmed["undoable"] is True
            assert confirmed["result"]["before"] == 100.0
            assert confirmed["result"]["after"] == 150.0
            assert confirmed["result"]["check"] == "blur"
            assert "shared by all datasets" in confirmed["result"]["summary"]

            # Global threshold updated; stored image flags untouched until user re-flags.
            live_t = await _get_thresholds(env)
            assert live_t["blur_threshold"] == 150.0
            async with env.Session() as db:
                soft = await db.get(Image, imgs["soft.png"].id)
                assert soft.quality_flags["is_blurry"] is False
                changes = (await db.execute(
                    select(ChatActionChange).where(ChatActionChange.action_id == a["id"])
                )).scalars().all()
                assert len(changes) == 1
                assert changes[0].kind == "threshold"

            # Double Confirm is refused (409).
            r_dup = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={"expected_count": prev["count"], "choice": {}, "detail": prev["detail"], "snapshot": False},
            )
            assert r_dup.status_code == 409

            # Step 15's re-flag preview now sees the outdated blur flag and flips soft.png.
            r_rf_prev = await env.client.get(
                f"{API}/quality/reflag/preview", params={"dataset_id": ds_id, "checks": ["blur"]},
            )
            assert r_rf_prev.status_code == 200
            assert r_rf_prev.json()["checks"][0]["after_outside_rejects"] == 1
            r_rf = await env.client.post(
                f"{API}/quality/reflag",
                json={
                    "dataset_id": ds_id,
                    "checks": ["blur"],
                    "expected_thresholds": {"blur_threshold": 150.0},
                    "take_snapshot": False,
                },
            )
            assert r_rf.status_code == 200, r_rf.text
            assert r_rf.json()["changed_images"] == 1
            async with env.Session() as db:
                soft = await db.get(Image, imgs["soft.png"].id)
                assert soft.quality_flags["is_blurry"] is True

            # Past-actions context records the done transition.
            r_ctx = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})
            assert "set_threshold blur_threshold=150 (all datasets): done; 100 -> 150." in r_ctx.json()["messages"][0]["content"]

            # Undo restores blur_threshold to 100.0 (and notes that already-reflagged flags stay).
            r_undo = await env.client.post(f"{API}/chats/{chat_id}/actions/{a['id']}/undo")
            assert r_undo.status_code == 200, r_undo.text
            undone = r_undo.json()
            assert undone["status"] == "undone"
            assert "Restored blur threshold to 100" in undone["result"]["undo_summary"]
            live_after_undo = await _get_thresholds(env)
            assert live_after_undo["blur_threshold"] == 100.0

    run(go())


def test_set_threshold_zero_flagged_already_set_drift_and_manual_undo_guard(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, billed=False)
            ds_id = ds["id"]
            await _upload(env, ds_id, ["img1.png"])
            imgs = await _images(env, ds_id)
            await _set_image_fields(
                env, imgs["img1.png"].id,
                blur_score=80.0, quality_flags={"is_blurry": True},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=False,
            )

            # 1. Relaxing threshold so 0 images would be flagged (n == 0) is valid, NOT stale.
            # Also delete ThresholdSettings row 1 first to verify Confirm creates it cleanly.
            async with env.Session() as db:
                await db.execute(delete(ThresholdSettings))
                await db.commit()

            msg0 = await _send_reply(
                env, fake_llm, chat_id,
                "Relax blur.\n\n```crucible-actions\nset_threshold blur 50\n```",
            )
            a0 = msg0["actions"][0]
            assert a0["count_at_proposal"] == 0
            prev0 = await _get_preview(env, chat_id, a0["id"])
            assert prev0["stale"] is False
            assert prev0["refusals"] == []
            assert prev0["count"] == 0

            # Drift check: changing blur_threshold in Settings before Confirm returns 409
            # and leaves the action pending.
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 90.0})
            r_drift = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a0['id']}/confirm",
                json={"expected_count": 0, "choice": {}, "detail": prev0["detail"], "snapshot": False},
            )
            assert r_drift.status_code == 409
            assert (await _get_action(env, chat_id, a0["id"]))["status"] == "pending"

            # Refetch preview at 90 -> 50 and confirm.
            prev0b = await _get_preview(env, chat_id, a0["id"])
            assert prev0b["detail"]["current_threshold"] == 90.0
            done0 = await _do_confirm(env, chat_id, a0["id"], prev0b)
            assert done0["status"] == "done"
            assert (await _get_thresholds(env))["blur_threshold"] == 50.0

            # 2. Any later change blocks Undo with 409 and leaves action `done`.
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 75.0})
            r_undo_conflict = await env.client.post(f"{API}/chats/{chat_id}/actions/{a0['id']}/undo")
            assert r_undo_conflict.status_code == 409
            assert "changed since this action ran" in r_undo_conflict.json()["detail"]
            assert "Settings" not in r_undo_conflict.json()["detail"]
            assert (await _get_action(env, chat_id, a0["id"]))["status"] == "done"
            assert (await _get_thresholds(env))["blur_threshold"] == 75.0

            # 3. Proposing the current live value (75) produces a clear refusal (leaving pending).
            msg_same = await _send_reply(
                env, fake_llm, chat_id,
                "Keep 75.\n\n```crucible-actions\nset_threshold blur_threshold 75\n```",
            )
            a_same = msg_same["actions"][0]
            prev_same = await _get_preview(env, chat_id, a_same["id"])
            assert prev_same["stale"] is False
            assert prev_same["refusals"] == ["Blur threshold is already 75."]
            r_same = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a_same['id']}/confirm",
                json={"expected_count": prev_same["count"], "choice": {}, "detail": prev_same["detail"], "snapshot": False},
            )
            assert r_same.status_code == 409
            assert (await _get_action(env, chat_id, a_same["id"]))["status"] == "pending"

            # 4. Concurrent double Confirm runs once (second gets 409).
            msg_race = await _send_reply(
                env, fake_llm, chat_id,
                "Set watermark.\n\n```crucible-actions\nset_threshold watermark 0.75\n```",
            )
            a_race = msg_race["actions"][0]
            prev_race = await _get_preview(env, chat_id, a_race["id"])
            body = {"expected_count": prev_race["count"], "choice": {}, "detail": prev_race["detail"], "snapshot": False}
            r1, r2 = await asyncio.gather(
                env.client.post(f"{API}/chats/{chat_id}/actions/{a_race['id']}/confirm", json=body),
                env.client.post(f"{API}/chats/{chat_id}/actions/{a_race['id']}/confirm", json=body),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            assert (await _get_thresholds(env))["watermark_threshold"] == 0.75

    run(go())


def test_format_threshold_value_preserves_precision_without_scientific_notation():
    assert format_threshold_value(0.0) == "0"
    assert format_threshold_value(-0.0) == "0"
    assert format_threshold_value(100) == "100"
    assert format_threshold_value(100.0) == "100"
    assert format_threshold_value(150) == "150"
    assert format_threshold_value(150.0) == "150"
    assert format_threshold_value(1234.567) == "1234.567"
    assert format_threshold_value(12345.0) == "12345"
    assert format_threshold_value(1_000_000.0) == "1000000"
    assert format_threshold_value(0.00001) == "0.00001"
    assert format_threshold_value(0.6) == "0.6"
    assert format_threshold_value(0.750) == "0.75"


def test_set_threshold_precision_context_and_two_card_undo(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, billed=False)
            await _upload(env, ds["id"], ["a.png"])

            # High-precision value (7 digits) is not rounded to 6 digits during parse or refusal.
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 1234.567})
            msg_same = await _send_reply(
                env, fake_llm, chat_id,
                "Keep.\n\n```crucible-actions\nset_threshold blur 1234.567\n```",
            )
            a_same = msg_same["actions"][0]
            prev_same = await _get_preview(env, chat_id, a_same["id"])
            assert prev_same["title"] == "Set blur threshold to 1234.567"
            assert prev_same["refusals"] == ["Blur threshold is already 1234.567."]
            assert "from 1234.567 to 1234.567" in prev_same["detail"]["notes"][1]

            # Confirm 1234.567 -> 12345 and verify exact numbers in context and past actions.
            msg_up = await _send_reply(
                env, fake_llm, chat_id,
                "Raise.\n\n```crucible-actions\nset_threshold blur 12345\n```",
            )
            a_up = msg_up["actions"][0]
            prev_up = await _get_preview(env, chat_id, a_up["id"])
            await _do_confirm(env, chat_id, a_up["id"], prev_up)
            assert (await _get_thresholds(env))["blur_threshold"] == 12345.0

            ctx1 = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            sys1 = ctx1["messages"][0]["content"]
            assert "Quality thresholds: blur < 12345," in sys1
            assert "set_threshold blur_threshold=12345 (all datasets): done; 1234.567 -> 12345." in sys1

            # Undo restores 1234.567 and records exact restored value in context.
            r_undo = await env.client.post(f"{API}/chats/{chat_id}/actions/{a_up['id']}/undo")
            assert r_undo.status_code == 200, r_undo.text
            assert (await _get_thresholds(env))["blur_threshold"] == 1234.567
            ctx2 = (await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "next"})).json()
            assert "restored to 1234.567." in ctx2["messages"][0]["content"]

            # Two confirmed cards on the same threshold: undoing the first gives a neutral 409.
            m1 = await _send_reply(env, fake_llm, chat_id, "A.\n\n```crucible-actions\nset_threshold blur 200\n```")
            c1 = m1["actions"][0]
            await _do_confirm(env, chat_id, c1["id"], await _get_preview(env, chat_id, c1["id"]))
            m2 = await _send_reply(env, fake_llm, chat_id, "B.\n\n```crucible-actions\nset_threshold blur 300\n```")
            c2 = m2["actions"][0]
            await _do_confirm(env, chat_id, c2["id"], await _get_preview(env, chat_id, c2["id"]))

            r_first = await env.client.post(f"{API}/chats/{chat_id}/actions/{c1['id']}/undo")
            assert r_first.status_code == 409
            assert "Blur threshold was changed since this action ran (now 300, expected 200)" in r_first.json()["detail"]
            assert "Settings" not in r_first.json()["detail"]

    run(go())


def test_set_threshold_zero_eligible_notes_for_unscored_stale_and_legacy_watermark(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, billed=False)
            ds_id = ds["id"]
            await _upload(env, ds_id, ["a.png", "b.png"])
            imgs = await _images(env, ds_id)

            # 1. Truly unscored dataset keeps the "No eligible scored images in this dataset yet" note.
            m0 = await _send_reply(env, fake_llm, chat_id, "Blur.\n\n```crucible-actions\nset_threshold blur 150\n```")
            p0 = await _get_preview(env, chat_id, m0["actions"][0]["id"])
            assert p0["detail"]["eligible_count"] == 0
            notes0 = "\n".join(p0["detail"]["notes"])
            assert "No eligible scored images in this dataset yet; the new threshold will apply on the next scoring run." in notes0
            assert "Existing flags stay as they are until you re-score." in notes0

            # 2. All scored images have scores_stale=True (eligible == 0, stale == 2, none flagged).
            await _set_image_fields(
                env, imgs["a.png"].id,
                blur_score=80.0, quality_flags={"is_blurry": False},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=True,
            )
            await _set_image_fields(
                env, imgs["b.png"].id,
                blur_score=90.0, quality_flags={"is_blurry": False},
                flag_thresholds={"blur_threshold": 100.0}, scores_stale=True,
            )
            m1 = await _send_reply(env, fake_llm, chat_id, "Blur.\n\n```crucible-actions\nset_threshold blur 160\n```")
            a1 = m1["actions"][0]
            p1 = await _get_preview(env, chat_id, a1["id"])
            assert p1["detail"]["eligible_count"] == 0
            assert p1["detail"]["skipped_stale_count"] == 2
            notes1 = "\n".join(p1["detail"]["notes"])
            assert "No eligible scored images in this dataset yet" not in notes1
            assert "No stored scores in this dataset can be re-flagged right now" in notes1
            assert "2 images with stale scores would be skipped until re-scored." in notes1
            done1 = await _do_confirm(env, chat_id, a1["id"], p1)
            assert done1["result"]["eligible_count"] == 0

            # 3. Watermark with one pre-Step-15 flagged image (no flag_thresholds) and one stale flagged image.
            await _set_image_fields(
                env, imgs["a.png"].id,
                watermark_score=0.7, quality_flags={"has_watermark": True},
                flag_thresholds=None, scores_stale=False,
            )
            await _set_image_fields(
                env, imgs["b.png"].id,
                watermark_score=0.65, quality_flags={"has_watermark": True},
                flag_thresholds={"watermark_threshold": 0.6}, scores_stale=True,
            )
            m2 = await _send_reply(
                env, fake_llm, chat_id,
                "Watermark.\n\n```crucible-actions\nset_threshold watermark 0.9\n```",
            )
            a2 = m2["actions"][0]
            p2 = await _get_preview(env, chat_id, a2["id"])
            assert p2["detail"]["eligible_count"] == 0
            assert p2["detail"]["before_outside_rejects"] == 2
            assert p2["detail"]["skipped_stale_count"] == 1
            notes2 = "\n".join(p2["detail"]["notes"])
            assert "No eligible scored images in this dataset yet" not in notes2
            assert "2 images outside rejects/ are currently flagged, but no stored scores can be re-flagged here" in notes2
            assert "1 image with stale scores would be skipped until re-scored." in notes2
            done2 = await _do_confirm(env, chat_id, a2["id"], p2)
            assert done2["result"]["eligible_count"] == 0

    run(go())
