"""Regression tests for Pass 1 Slice 1C (1.3, 1.4-path, 1.6, 2.1, 2.3, 2.4, 2.5).

Covers:
- 1.4-path: `contained_path` gate at start of `_call` in `/captioning/run` and `/captioning/pipeline`
  (before disk read or `llm_limiter.slot` acquisition; out-of-tree fails with `OUT_OF_TREE_MSG`).
- 1.6: `vision_probe` eligibility gate in `caption_check`, `look_for`, `check_options`,
  and `analyst_actions` (`_check_options`, `options_key` pin, `_no_check_option_refusal`).
- 1.3: `LookForRun.config` refresh in `look_for_service._run_job()` on live provider/probe change
  and on observed `answer.thought`.
- 2.1: WD14 in `/captioning/run` treated as tag style even when `style="detailed"`.
- 2.3: `append_tags` + `delimiter_mode` (`append`/`prepend`) deduped tag ordering without
  downstream double concatenation in `/run` and `/pipeline`.
- 2.4: `CaptionResult` truncation flagging (`has_ai_artifacts=True`, `result_data["truncated"]`,
  clean runs keep `result_data == {}`), plus `answer_after_thinking` / `_has_thinking` /
  `_strip_thinking` handling `<thinking>` case-insensitively, unclosed tags, lone closing tags,
  and Harmony/channel markers.
- 2.5: `/pipeline` `BackgroundJob.done_items` persistence, `BaseException` call accounting,
  and fail-fast `RuntimeError` when a step's OpenAI-compat provider was deleted.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.ml import openai_compat_captioner, wd14_tagger, yes_no_logprobs
from backend.ml.openai_compat_captioner import CaptionResult
from backend.models import BackgroundJob, Image, LookForRun, OpenAIProvider
from backend.routers.captioning import _has_thinking, _strip_thinking
from backend.services import caption_check, llm_limiter
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.tests.test_caption_check_options import _probe
from backend.tests.test_chat_actions import _preview, _versioning
from backend.tests.test_chat_file_actions import _patch, _propose, _upload
from backend.tests.test_chat_send import _setup
from backend.utils import OUT_OF_TREE_MSG


async def _make_provider(env, name: str = "prov", **extra) -> dict:
    r = await env.client.post(
        f"{API}/providers/",
        json={
            "name": name,
            "base_url": "http://127.0.0.1:1234/v1",
            "default_model": "fake-vision",
            "max_tokens": 256,
            **extra,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _sidecar(dataset: dict, image_row: dict) -> Path:
    return Path(dataset["folder_path"]) / "images" / (Path(image_row["filename"]).stem + ".txt")


# ── 1.4-path: contained_path gate in /run and /pipeline ───────────────────────


def test_captioning_run_refuses_out_of_tree_path_before_disk_or_limiter(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("oob-run")
            ok_img = await upload_image(env, ds["id"], "ok.png", png_bytes((10, 20, 30)))
            bad_img = await upload_image(env, ds["id"], "bad.png", png_bytes((40, 50, 60)))

            outside = tmp_path / "secret.png"
            outside.write_bytes(png_bytes((200, 10, 10)))

            async with env.Session() as db:
                row = await db.get(Image, bad_img["id"])
                row.file_path = str(outside)
                row.caption_text = "original caption"
                await db.commit()

            prov = await _make_provider(env)

            called_paths: list[str] = []
            slot_entries = 0
            real_slot = llm_limiter.slot

            class _CountingSlot:
                def __init__(self, *a, **kw):
                    self._cm = real_slot(*a, **kw)

                async def __aenter__(self):
                    nonlocal slot_entries
                    slot_entries += 1
                    return await self._cm.__aenter__()

                async def __aexit__(self, *exc):
                    return await self._cm.__aexit__(*exc)

            async def _fake_caption(image_path, **kwargs):
                called_paths.append(image_path)
                return CaptionResult("fresh caption")

            monkeypatch.setattr(llm_limiter, "slot", _CountingSlot)
            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake_caption)

            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{prov['id']}:fake-vision",
                    "style": "detailed",
                    "overwrite": True,
                    "save_backup": True,
                    "rename_on_caption": True,
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job

            # Only the in-tree image ever reached the limiter or captioner.
            assert slot_entries == 1
            assert len(called_paths) == 1
            assert Path(called_paths[0]).name == "ok.png"

            data = job["result_data"]
            assert data["failed_count"] == 1
            assert data["failed"] == [{"file": "secret.png", "error": OUT_OF_TREE_MSG}]

            async with env.Session() as db:
                bad_after = await db.get(Image, bad_img["id"])
                ok_after = await db.get(Image, ok_img["id"])
                assert bad_after.caption_text == "original caption"
                assert bad_after.file_path == str(outside)
                assert ok_after.caption_text == "fresh caption"
            assert not outside.with_suffix(".txt").exists()
            assert not outside.with_suffix(".txt.bak").exists()

    run(scenario())


def test_captioning_pipeline_refuses_out_of_tree_path(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("oob-pipe")
            ok_img = await upload_image(env, ds["id"], "ok.png", png_bytes((10, 20, 30)))
            bad_img = await upload_image(env, ds["id"], "bad.png", png_bytes((40, 50, 60)))

            outside = tmp_path / "outside.png"
            outside.write_bytes(png_bytes((100, 10, 10)))

            async with env.Session() as db:
                row = await db.get(Image, bad_img["id"])
                row.file_path = str(outside)
                row.caption_text = "keep me"
                await db.commit()

            prov = await _make_provider(env)
            called_paths: list[str] = []

            async def _fake_caption(image_path, **kwargs):
                called_paths.append(image_path)
                return CaptionResult("step caption")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake_caption)

            r = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision", "style": "detailed"},
                        {"model": f"openai_compat:{prov['id']}:fake-vision", "style": "detailed"},
                    ],
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert len(called_paths) == 2  # ok.png on step 1 + step 2; never outside.png
            assert all(Path(p).name == "ok.png" for p in called_paths)
            assert job["result_data"]["failed_count"] == 1
            assert job["result_data"]["failed"][0]["error"] == OUT_OF_TREE_MSG

            async with env.Session() as db:
                assert (await db.get(Image, bad_img["id"])).caption_text == "keep me"
                assert (await db.get(Image, ok_img["id"])).caption_text == "step caption"

    run(scenario())


# ── 1.6: vision_probe gate in caption_check, look_for, options, analyst_actions


def test_eligibility_error_requires_vision_probe_and_distinguishes_none_vs_false():
    base = dict(base_url="http://127.0.0.1:9/v1", send_images=True)
    lp_ok = {"m": {"ok": True, "checked_at": "2026-12-29T00:00:00+00:00", "detail": "ok", "thinking": "off"}}

    unprobed = SimpleNamespace(**base, logprobs_probe=lp_ok, vision_probe={})
    err_none = caption_check.eligibility_error(unprobed, "m")
    assert err_none is not None and "has not passed Crucible's vision check" in err_none

    failed = SimpleNamespace(
        **base,
        logprobs_probe=lp_ok,
        vision_probe={"m": {"ok": False, "checked_at": "2026-12-29T00:00:00+00:00", "detail": "blind"}},
    )
    err_false = caption_check.eligibility_error(failed, "m")
    assert err_false is not None and "failed Crucible's vision check" in err_false

    passed = SimpleNamespace(
        **base,
        logprobs_probe=lp_ok,
        vision_probe={"m": {"ok": True, "checked_at": "2026-12-29T00:00:00+00:00", "detail": "ok"}},
    )
    assert caption_check.eligibility_error(passed, "m") is None


def test_check_and_look_for_refuse_model_without_vision_probe_and_options_expose_vision(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("vision-gate")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "a square"})

            prov = await _make_provider(env, name="p", max_image_px=1536)
            pid = prov["id"]
            # Logprobs passed, vision NOT probed yet.
            await _probe(env, pid, {"alpha": (True, "off"), "beta": (True, "off")}, vision=False)
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, pid)
                row.vision_probe = {
                    "beta": {"ok": True, "checked_at": "2026-12-29T00:00:00+00:00", "detail": "sees"},
                }
                await db.commit()

            # /captioning/check/options exposes vision_ok, vision_probe, max_image_px,
            # and sorts fully-ready (beta) before logprobs-only (alpha).
            opts = (await env.client.get(f"{API}/captioning/check/options")).json()
            (p_out,) = opts["providers"]
            assert p_out["max_image_px"] == 1536
            assert "beta" in p_out["vision_probe"] and p_out["vision_probe"]["beta"]["ok"] is True
            assert [(m["model"], m["ok"], m["vision_ok"]) for m in p_out["models"]] == [
                ("beta", True, True),
                ("alpha", True, None),
            ]

            # Both /captioning/check and /look-for/runs accept alpha (unchecked vision ->
            # auto-probed at Step 0) while rejecting failed vision with 409.
            r_check = await env.client.post(
                f"{API}/captioning/check",
                json={"dataset_id": ds["id"], "provider_id": pid, "model": "alpha"},
            )
            assert r_check.status_code == 200, r_check.text

            r_lf = await env.client.post(
                f"{API}/look-for/runs",
                json={"dataset_id": ds["id"], "provider_id": pid, "model": "alpha", "phrase": "red"},
            )
            assert r_lf.status_code == 200, r_lf.text

            # Failed vision probe returns the failed message.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, pid)
                row.vision_probe = {
                    "alpha": {"ok": False, "checked_at": "2026-12-29T00:00:00+00:00", "detail": "blind"},
                }
                await db.commit()
            r_check_fail = await env.client.post(
                f"{API}/captioning/check",
                json={"dataset_id": ds["id"], "provider_id": pid, "model": "alpha"},
            )
            assert r_check_fail.status_code == 409 and "failed Crucible's vision check" in r_check_fail.text

    run(scenario())


def test_analyst_check_action_requires_vision_probe_and_pins_vision_ok(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env)
            await _versioning(env, "auto")
            await _upload(env, ds["id"], ["b.png"])
            await _patch(env, ds["id"], {"a.png": {"caption_text": "c1"}, "b.png": {"caption_text": "c2"}})

            # Logprobs passed, vision NOT checked -> offered as auto-probe candidate.
            await _probe(env, prov["id"], {"fake-chat": (True, "off")}, vision=False)
            (a,) = await _propose(env, fake_llm, chat_id, 'look_for "red" all')
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                row.vision_probe = {}
                await db.commit()
            p = await _preview(env, chat_id, a["id"])
            assert p["refusals"] == [] and len(p["choices"]) == 1
            assert "Checks vision and logprobs automatically on start" in p["choices"][0]["options"][0]["note"]

            # Vision failed -> refusal names the provider and blocks confirmation.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                row.vision_probe = {
                    "fake-chat": {"ok": False, "checked_at": "2026-12-29T00:00:00+00:00", "detail": "no"}
                }
                await db.commit()
            p_fail = await _preview(env, chat_id, a["id"])
            assert p_fail["choices"] == []
            assert prov["name"] in p_fail["refusals"][0]

            # Vision passes -> model is offered; if vision is later revoked before confirm,
            # options_key drift blocks execution cleanly.
            await _probe(env, prov["id"], {"fake-chat": (True, "off")}, vision=True)
            p_ok = await _preview(env, chat_id, a["id"])
            assert p_ok["refusals"] == [] and len(p_ok["choices"]) == 1

            async with env.Session() as db:
                row = await db.get(OpenAIProvider, prov["id"])
                row.vision_probe = {}
                await db.commit()
            r_conf = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{a['id']}/confirm",
                json={"expected_count": p_ok["count"], "choice": {}, "detail": p_ok["detail"]},
            )
            assert r_conf.status_code == 409

    run(scenario())


# ── 1.3: LookForRun.config refreshed at job start & on observed thought ───────


def test_look_for_refreshes_config_on_run_the_rest_and_observed_thought(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            prov = await _make_provider(env, name="lf", base_url="http://localhost:9/v1", send_images=True)
            pid = prov["id"]
            await _probe(env, pid, {"fake-vision": (True, "off")}, vision=True)

            ds = await env.create_dataset("lf-cfg")
            for i in range(3):
                await upload_image(env, ds["id"], f"i{i}.png", png_bytes((220, 20, 20)))

            # Trial of 1 image at default 1024px / thinking off.
            r = await env.client.post(
                f"{API}/look-for/runs",
                json={
                    "dataset_id": ds["id"],
                    "provider_id": pid,
                    "model": "fake-vision",
                    "phrase": "red",
                    "trial_size": 1,
                },
            )
            assert r.status_code == 200, r.text
            run_id = r.json()["run_id"]
            await wait_for_job(env, r.json()["job_id"])
            out = (await env.client.get(f"{API}/look-for/runs/{run_id}")).json()
            assert out["config"] == "fake-vision · thinking off · 1024px"

            # Lower max_image_px to 512 before "Run the rest", and have the fake LLM think inline
            # on the next answer so observed `answer.thought` flips config to thinking on.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, pid)
                row.max_image_px = 512
                await db.commit()
            fake_llm.replies.append(
                Reply(
                    text="<think>checking colour</think>yes",
                    logprobs=[
                        {"token": "<think>", "logprob": -0.01, "top_logprobs": [{"token": "<think>", "logprob": -0.01}]},
                        {"token": "checking", "logprob": -0.01, "top_logprobs": [{"token": "checking", "logprob": -0.01}]},
                        {"token": "</think>", "logprob": -0.01, "top_logprobs": [{"token": "</think>", "logprob": -0.01}]},
                        {
                            "token": "yes",
                            "logprob": -0.1,
                            "top_logprobs": [
                                {"token": "yes", "logprob": -0.1},
                                {"token": "no", "logprob": -2.3},
                            ],
                        },
                    ],
                )
            )

            rest = await env.client.post(f"{API}/look-for/runs/{run_id}/rest")
            assert rest.status_code == 200, rest.text
            job = await wait_for_job(env, rest.json()["job_id"])
            assert job["status"] == "completed", job

            async with env.Session() as db:
                run_row = await db.get(LookForRun, run_id)
                assert run_row.config == "fake-vision · thinking on · 512px"

    run(scenario())


# ── 2.1: WD14 in /captioning/run with default style="detailed" ────────────────


def test_wd14_in_run_uses_tag_branch_even_with_default_detailed_style(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("wd14-run")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "1girl, solo"})

            monkeypatch.setattr(wd14_tagger, "ensure_loaded", lambda *a, **kw: None)
            monkeypatch.setattr(
                wd14_tagger,
                "tag_image_sync",
                lambda *a, **kw: "tail, long tail, solo, blue_eyes",
            )

            # Default style="detailed" (what ImageDetailPage & direct API callers used to send).
            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": "wd14:swinv2",
                    "style": "detailed",
                    "overwrite": True,
                    "dedupe_tags": True,
                    "append_tags": True,
                    "delimiter_mode": "append",
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job

            async with env.Session() as db:
                caption = (await db.get(Image, img["id"])).caption_text
            # Tag branch ran: `tail` subsumed by `long tail`, existing `1girl, solo` merged once
            # in append order without duplicating `solo` or doubling the caption.
            assert caption == "1girl, solo, long tail, blue_eyes"

    run(scenario())


# ── 2.3: append_tags + delimiter_mode in /run and /pipeline ───────────────────


@pytest.mark.parametrize(
    ("mode", "append_tags", "expected"),
    [
        ("append", True, "1girl, solo, blue_eyes"),
        ("prepend", True, "solo, blue_eyes, 1girl"),
        ("append", False, "1girl, solo, solo, blue_eyes"),
        ("prepend", False, "solo, blue_eyes, 1girl, solo"),
    ],
)
def test_append_tags_and_delimiter_mode_never_double_join_in_run(tmp_path, monkeypatch, mode, append_tags, expected):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset(f"merge-{mode}-{append_tags}")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "1girl, solo"})

            prov = await _make_provider(env)

            async def _fake(image_path, **kwargs):
                return CaptionResult("solo, blue_eyes")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{prov['id']}:fake-vision",
                    "style": "tags",
                    "overwrite": True,
                    "append_tags": append_tags,
                    "delimiter_mode": mode,
                    "delimiter": ", ",
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == expected

    run(scenario())


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("append", "1girl, solo, blue_eyes"),
        ("prepend", "solo, blue_eyes, 1girl"),
    ],
)
def test_append_tags_and_delimiter_mode_never_double_join_in_pipeline(tmp_path, monkeypatch, mode, expected):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset(f"pipe-merge-{mode}")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            prov = await _make_provider(env)

            replies = iter(["1girl, solo", "solo, blue_eyes"])

            async def _fake(image_path, **kwargs):
                return CaptionResult(next(replies))

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            r = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision", "style": "tags", "delimiter_mode": "overwrite"},
                        {
                            "model": f"openai_compat:{prov['id']}:fake-vision",
                            "style": "tags",
                            "append_tags": True,
                            "delimiter_mode": mode,
                            "delimiter": ", ",
                        },
                    ],
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == expected

    run(scenario())


# ── 2.4: Truncation flagging and thinking leakage ─────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("plain text", "plain text"),
        ("<think>step 1</think>answer", "answer"),
        ("<THINKING>step 1</THINKING> answer", "answer"),
        ("<Thinking>step 1</thinking>\nanswer", "answer"),
        ("<think>unclosed", None),
        ("<THINKING>unclosed", None),
        ("<think>ok</think> middle <thinking>unclosed", None),
        ("dangling thought</think>answer", "answer"),
        ("dangling thought</THINKING>answer", "answer"),
        ("<|channel|>analysis<|message|>thought<|end|><|start|>assistant<|channel|>final<|message|>answer", "answer"),
        ("to=user<|message|>answer", "answer"),
        ("<|channel|>analysis<|message|>cut off mid-channel", None),
    ],
)
def test_answer_after_thinking_covers_thinking_variants_and_channels(raw, expected):
    assert yes_no_logprobs.answer_after_thinking(raw) == expected


def test_captioning_thinking_helpers_catch_unclosed_lone_close_and_harmony():
    assert _has_thinking("<THINKING>hmm</THINKING>A blue cat") is True
    assert _strip_thinking("<THINKING>hmm</THINKING>A blue cat") == "A blue cat"

    assert _has_thinking("hmm</think>A blue cat") is True
    assert _strip_thinking("hmm</think>A blue cat") == "A blue cat"

    assert _has_thinking("<think>unclosed thoughts") is True
    assert _strip_thinking("<think>unclosed thoughts") == ""

    assert _has_thinking("<THINKING>unclosed thoughts") is True
    assert _strip_thinking("<THINKING>unclosed thoughts") == ""

    harmony = "<|channel|>analysis<|message|>inspecting<|end|><|start|>assistant<|channel|>final<|message|>A red bike"
    assert _has_thinking(harmony) is True
    assert _strip_thinking(harmony) == "A red bike"

    unclosed_channel = "<|channel|>analysis<|message|>inspecting forever"
    assert _has_thinking(unclosed_channel) is True
    assert _strip_thinking(unclosed_channel) == ""

    assert _has_thinking("A red bike on grass") is False
    assert _strip_thinking("A red bike on grass") == "A red bike on grass"


def test_truncated_caption_sets_ai_artifacts_and_result_data_in_run_and_pipeline(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("trunc")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            prov = await _make_provider(env)

            # 1) Truncated caption in /run -> has_ai_artifacts=True, result_data["truncated"]==1.
            async def _trunc(image_path, **kwargs):
                return CaptionResult("a half finished", truncated=True)

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _trunc)
            r = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": f"openai_compat:{prov['id']}:fake-vision", "overwrite": True},
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["truncated"] == 1
            assert job["result_data"]["failed_count"] == 0
            async with env.Session() as db:
                row = await db.get(Image, img["id"])
                assert row.caption_text == "a half finished"
                assert row.quality_flags.get("has_ai_artifacts") is True

            # 2) Clean caption -> result_data == {} and has_ai_artifacts cleared.
            async def _clean(image_path, **kwargs):
                return CaptionResult("a complete caption", truncated=False)

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _clean)
            r2 = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": f"openai_compat:{prov['id']}:fake-vision", "overwrite": True},
            )
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert job2["result_data"] == {}
            async with env.Session() as db:
                row = await db.get(Image, img["id"])
                assert row.caption_text == "a complete caption"
                assert not row.quality_flags.get("has_ai_artifacts")

            # 3) Truncated caption in /pipeline -> result_data["truncated"]==1 and has_ai_artifacts=True.
            seq = iter([CaptionResult("step 1 ok", truncated=False), CaptionResult("step 2 cut", truncated=True)])

            async def _pipe_stub(image_path, **kwargs):
                return next(seq)

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _pipe_stub)
            r3 = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision", "style": "detailed"},
                        {"model": f"openai_compat:{prov['id']}:fake-vision", "style": "detailed"},
                    ],
                },
            )
            job3 = await wait_for_job(env, r3.json()["job_id"])
            assert job3["status"] == "completed", job3
            assert job3["result_data"]["truncated"] == 1
            async with env.Session() as db:
                row = await db.get(Image, img["id"])
                assert row.caption_text == "step 2 cut"
                assert row.quality_flags.get("has_ai_artifacts") is True

    run(scenario())


def test_unclosed_think_protects_existing_caption_and_harmony_marks_artifacts(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("thinking-guard")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "good existing"})
            before = _sidecar(ds, img).read_bytes()
            prov = await _make_provider(env)

            # Unclosed <think> with strip_thinking=True -> Reason C keeps existing caption & sidecar.
            async def _unclosed(image_path, **kwargs):
                return CaptionResult("<think>cut off mid-thought", truncated=True)

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _unclosed)
            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{prov['id']}:fake-vision",
                    "overwrite": True,
                    "strip_thinking": True,
                },
            )
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["stripped"] == 1
            assert job["result_data"]["failed_count"] == 1
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == "good existing"
            assert _sidecar(ds, img).read_bytes() == before

            # Harmony marker with strip_thinking=True -> strips marker, saves caption, flags has_ai_artifacts.
            async def _harmony(image_path, **kwargs):
                return CaptionResult(
                    "<|channel|>analysis<|message|>thinking<|end|><|start|>assistant<|channel|>final<|message|>a crisp photo"
                )

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _harmony)
            r2 = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{prov['id']}:fake-vision",
                    "overwrite": True,
                    "strip_thinking": True,
                },
            )
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert job2["result_data"] == {}
            async with env.Session() as db:
                row = await db.get(Image, img["id"])
                assert row.caption_text == "a crisp photo"
                assert row.quality_flags.get("has_ai_artifacts") is True

    run(scenario())


# ── 2.5: /pipeline done_items, BaseException accounting & deleted provider ────


def test_pipeline_persists_done_items_and_fails_on_missing_provider(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("pipe-acct")
            for n in ("a.png", "b.png"):
                await upload_image(env, ds["id"], n, png_bytes())
            prov = await _make_provider(env)

            async def _fake(image_path, **kwargs):
                return CaptionResult("ok")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            # 1) Clean 2-step pipeline on 2 images persists done_items == 4 (total_items == 4).
            r = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                    ],
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["done_items"] == 4
            assert job["total_items"] == 4

            # 2) Deleted provider on step 2 fails fast instead of completing green.
            r_missing = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                        {"model": "openai_compat:deleted-provider-id:fake-vision"},
                    ],
                },
            )
            assert r_missing.status_code == 200, r_missing.text
            job_missing = await wait_for_job(env, r_missing.json()["job_id"])
            assert job_missing["status"] == "failed", job_missing
            assert "OpenAI-compat provider 'deleted-provider-id' not found" in (job_missing["error_msg"] or "")
            # Step 1 already completed 2 items and persisted done_items == 2 before step 2 failed.
            assert job_missing["done_items"] == 2

    run(scenario())


def test_pipeline_records_in_flight_calls_on_base_exception(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("pipe-cancel")
            for n in ("a.png", "b.png", "c.png"):
                await upload_image(env, ds["id"], n, png_bytes())
            prov = await _make_provider(env, max_concurrent=3)

            step2_started = asyncio.Event()
            release_step2 = asyncio.Event()
            call_num = 0

            async def _fake(image_path, **kwargs):
                nonlocal call_num
                call_num += 1
                my_num = call_num
                if my_num <= 3:
                    return CaptionResult("step1")
                # Step 2: 3 concurrent calls start together; first finishes, others wait while save fails.
                if my_num == 6:
                    step2_started.set()
                await step2_started.wait()
                if my_num == 4:
                    return CaptionResult("trigger-save-crash")
                await release_step2.wait()
                return CaptionResult("never")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            from backend.services import caption_service

            real_set_caption = caption_service.set_caption

            async def _boom_on_step2(session, img_id, text, *a, **kw):
                if text == "trigger-save-crash":
                    raise RuntimeError("disk full during step 2 save")
                return await real_set_caption(session, img_id, text, *a, **kw)

            monkeypatch.setattr(caption_service, "set_caption", _boom_on_step2)

            r = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                    ],
                },
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "failed", job
            assert "disk full during step 2 save" in (job["error_msg"] or "")
            # Step 1 completed 3 + step 2 started 3 calls before crashing on the first save -> done_items == 6.
            async with env.Session() as db:
                row = (await db.execute(select(BackgroundJob).where(BackgroundJob.id == job_id))).scalar_one()
                assert row.done_items == 6

    run(scenario())
