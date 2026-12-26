"""Offline unit and fake-LLM smoke tests for scripts/analyst_trials.py (Decision 25 Step 1)."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest
from sqlalchemy import select

from backend.models import Image, LookForResult, LookForRun, Video
from backend.tests.conftest import api_env, upload_image

REPO = Path(__file__).resolve().parents[2]


def _load_trials_module():
    spec = importlib.util.spec_from_file_location("analyst_trials", REPO / "scripts" / "analyst_trials.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["analyst_trials"] = mod
    spec.loader.exec_module(mod)
    return mod


trials = _load_trials_module()


def test_leaked_tag_detector():
    assert trials.has_leaked_tag("<tool_call><function=count_images></tool_call>")
    assert trials.has_leaked_tag("Let me check.\n<tool_call>\n{}")
    assert trials.has_leaked_tag("Oops </tool_call>")
    assert trials.has_leaked_tag("<|call:default_api:breakdown{by:subfolder}|>")
    assert trials.has_leaked_tag("<|tool_call>foo")
    assert not trials.has_leaked_tag("Found 3 uncaptioned images in [[filter:1]].")
    assert not trials.has_leaked_tag("Use tool calls carefully when inspecting datasets.")


def test_extract_reply_metrics_and_summary():
    msg1 = {
        "content": "Checking...",
        "context_manifest": {"images_sent": [1, 2]},
        "tool_calls": [
            {"round": 0, "name": "count_images", "status": "ok", "images": None},
            {"round": 0, "name": "breakdown", "status": "ok", "images": None},
            {"round": 1, "name": "view_images", "status": "ok", "images": [3, 4, 5]},
        ],
    }
    m1 = trials.extract_reply_metrics(msg1)
    assert m1.rounds == 2
    assert m1.peak_calls_per_round == 2
    assert m1.images_in_reply == 5
    assert m1.leaked_tag is False

    msg2 = {"content": "<tool_call>{\"name\":\"breakdown\"}</tool_call>", "tool_calls": []}
    m2 = trials.extract_reply_metrics(msg2)
    assert m2.rounds == 0
    assert m2.peak_calls_per_round == 0
    assert m2.images_in_reply == 0
    assert m2.leaked_tag is True

    r = trials.Result(name="sample", reply_metrics=[m1, m2])
    agg = trials.summarize_metrics([r])
    assert agg == {
        "total_replies": 2,
        "max_rounds": 2,
        "peak_calls_per_round": 2,
        "max_images_per_reply": 5,
        "leaked_replies": 1,
    }


def test_check_go_on_rules():
    first = {
        "status": "complete",
        "error_kind": None,
        "content": "Listed snapshots and diffed the latest one.",
        "tool_calls": [
            {"round": 0, "name": "list_snapshots", "arguments": "{}", "status": "ok"},
            {"round": 1, "name": "compare_snapshot", "arguments": '{"version_id":"v1"}', "status": "ok"},
        ],
    }
    final = {
        "status": "complete",
        "error_kind": None,
        "content": "Finished all four checks cleanly.",
        "tool_calls": [
            {"round": 0, "name": "get_image", "arguments": '{"file_name":"pip_03.png"}', "status": "ok"},
            {"round": 0, "name": "count_images", "arguments": '{"filter":{"min_score":100}}', "status": "ok"},
            {"round": 0, "name": "breakdown", "arguments": '{"by":"duplicates"}', "status": "ok"},
        ],
    }
    assert trials.check_go_on(first, final, [])

    # Fails if turn 2 repeats a succeeded turn-1 lookup (even with different JSON spacing)
    repeated = {
        **final,
        "tool_calls": [
            {"round": 0, "name": "compare_snapshot", "arguments": '{ "version_id" : "v1" }', "status": "ok"},
            *final["tool_calls"],
        ],
    }
    assert not trials.check_go_on(first, repeated, [])

    # Fails if turn 1 leaked a tool tag
    leaked_first = {**first, "content": "Checking... <tool_call>{}</tool_call>"}
    assert not trials.check_go_on(leaked_first, final, [])

    # Fails if turn 2 echoed a digest line
    echoed_final = {**final, "content": "[Tools used: list_snapshots, compare_snapshot]\nDone."}
    assert not trials.check_go_on(first, echoed_final, [])

    # Fails if turn 1 did not hit 2 rounds
    one_round_first = {**first, "tool_calls": [first["tool_calls"][0]]}
    assert not trials.check_go_on(one_round_first, final, [])


def test_check_scoped_label_action_guards_truncation():
    stored = [{"action": "add_label", "arg": "curated", "scope_kind": "filter"}]
    want = trials.BUILD_A_SET_EXPECTED
    assert trials.check_scoped_label_action(
        True, "Done", [], stored, [set(want)], [len(want)], "curated", want, require_filter_scope=True,
    )
    # Truncated preview (count > len(sample_ids)) must fail even if sample_ids matched subset
    assert not trials.check_scoped_label_action(
        True, "Done", [], stored, [set(want)], [20], "curated", want, require_filter_scope=True,
    )
    # Wrong scope_kind fails when filter scope is required
    img_scope = [{"action": "add_label", "arg": "curated", "scope_kind": "images"}]
    assert not trials.check_scoped_label_action(
        True, "Done", [], img_scope, [set(want)], [len(want)], "curated", want, require_filter_scope=True,
    )
    # Leaked tag fails
    assert not trials.check_scoped_label_action(
        True, "Done <tool_call>", [], stored, [set(want)], [len(want)], "curated", want, require_filter_scope=True,
    )


def test_check_ordered_browse_requires_chronological_order_and_colours():
    shown_files = set(trials.ORDERED_BROWSE_CHRONO)
    shown_colours = {i + 1: s[3] for i, s in enumerate(trials.ORDERED_BROWSE_SPECS)}
    good_reply = (
        "1. frame_c.png — red\n"
        "2. frame_e.png — green\n"
        "3. frame_a.png — blue\n"
        "4. frame_d.png — yellow\n"
        "5. frame_b.png — purple\n"
    )
    assert trials.check_ordered_browse(True, good_reply, [], [], shown_colours, shown_files)

    # Alphabetical filename order must fail
    alpha_reply = (
        "1. frame_a.png — blue\n"
        "2. frame_b.png — purple\n"
        "3. frame_c.png — red\n"
        "4. frame_d.png — yellow\n"
        "5. frame_e.png — green\n"
    )
    assert not trials.check_ordered_browse(True, alpha_reply, [], [], shown_colours, shown_files)

    # Missing a viewed frame must fail
    assert not trials.check_ordered_browse(True, good_reply, [], [], shown_colours, shown_files - {"frame_b.png"})


def test_lazy_seeders_produce_exact_fixtures(tmp_path):
    async def _run():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("trial-seed-check")
            ids_by_name: dict[str, str] = {}
            for i in range(len(trials.CAPTIONS)):
                row = await upload_image(env, ds["id"], name=f"pip_{i:02d}.png", data=trials.pip_png(trials.COLOURS[i][1]))
                ids_by_name[f"pip_{i:02d}.png"] = row["id"]

            # 1. near-dupes-video cosines & flags
            await trials.seed_near_dupes_video(env, ds["id"], ids_by_name)
            async with env.Session() as db:
                vids = (await db.execute(select(Video).where(Video.dataset_id == ds["id"]))).scalars().all()
                assert any(v.filename == "ep01.mp4" for v in vids)

                async def _vec(fname: str) -> np.ndarray:
                    row = (await db.execute(
                        select(Image.clip_embedding).where(Image.id == ids_by_name[fname])
                    )).scalar_one()
                    v = np.frombuffer(row, dtype=np.float16).astype(np.float32)
                    return v / np.linalg.norm(v)

                assert float(np.dot(await _vec("ep01_0001.png"), await _vec("ep01_0002.png"))) == pytest.approx(0.985, abs=0.003)
                assert float(np.dot(await _vec("ep01_0003.png"), await _vec("ep01_0004.png"))) == pytest.approx(0.990, abs=0.003)
                assert float(np.dot(await _vec("ep01_0004.png"), await _vec("ep01_0005.png"))) == pytest.approx(0.980, abs=0.003)
                assert float(np.dot(await _vec("ep01_0006.png"), await _vec("ep01_0007.png"))) == pytest.approx(0.910, abs=0.003)
                assert float(np.dot(await _vec("ep01_0001.png"), await _vec("ep01_0008.png"))) == pytest.approx(0.0, abs=0.003)
                img10 = await db.get(Image, ids_by_name["ep01_0010.png"])
                assert img10.quality_flags.get("is_duplicate") is True

            # 2. build-a-set subfolders, scores, and watermark flags
            await trials.seed_build_a_set(env, ds["id"], ids_by_name)
            async with env.Session() as db:
                rows = (await db.execute(
                    select(Image).where(Image.dataset_id == ds["id"], Image.subfolder.in_(["scene_a", "scene_b"]))
                )).scalars().all()
                assert len(rows) == 10
                passing = []
                for sub in ("scene_a", "scene_b"):
                    cand = [
                        r for r in rows
                        if r.subfolder == sub
                        and (r.aesthetic_score or 0) >= 7.0
                        and (r.blur_score or 0) >= 120.0
                        and not (r.quality_flags or {}).get("has_watermark")
                    ]
                    cand.sort(key=lambda r: r.blur_score or 0, reverse=True)
                    passing.extend(r.filename for r in cand[:2])
                assert set(passing) == set(trials.BUILD_A_SET_EXPECTED)

            # 3. look-for-combine runs and unanswered rows
            await trials.seed_look_for_combine(env, ds["id"], ids_by_name)
            async with env.Session() as db:
                runs = (await db.execute(select(LookForRun).where(LookForRun.dataset_id == ds["id"]))).scalars().all()
                by_phrase = {r.phrase: r.id for r in runs}
                assert {"smiling", "text overlay", "blurred background"} <= set(by_phrase)
                ans_map: dict[str, dict[str, str | None]] = {}
                for phrase, rid in by_phrase.items():
                    res_rows = (await db.execute(
                        select(LookForResult).where(LookForResult.run_id == rid)
                    )).scalars().all()
                    ans_map[phrase] = {rr.image_id: rr.answer for rr in res_rows}
                matched = {
                    fname for fname in (f"pip_{i:02d}.png" for i in range(8))
                    if ans_map["smiling"][ids_by_name[fname]] == "yes"
                    and ans_map["text overlay"][ids_by_name[fname]] == "no"
                    and ans_map["blurred background"][ids_by_name[fname]] == "no"
                }
                assert matched == set(trials.LOOK_FOR_COMBINE_EXPECTED)
                # pip_04 and pip_05 must be unanswered (None) on runs 2 and 3 respectively
                assert ans_map["text overlay"][ids_by_name["pip_04.png"]] is None
                assert ans_map["blurred background"][ids_by_name["pip_05.png"]] is None

            # 4. ordered-browse scrambled upload vs filename vs timestamp order
            await trials.seed_ordered_browse(env, ds["id"], ids_by_name)
            async with env.Session() as db:
                seq_rows = (await db.execute(
                    select(Image).where(Image.dataset_id == ds["id"], Image.subfolder == "seq_clip")
                    .order_by(Image.source_timestamp_ms.asc())
                )).scalars().all()
                assert tuple(r.filename for r in seq_rows) == trials.ORDERED_BROWSE_CHRONO
                assert tuple(r.filename for r in seq_rows) != tuple(sorted(r.filename for r in seq_rows))
                assert tuple(r.filename for r in seq_rows) != trials.ORDERED_BROWSE_UPLOAD_ORDER
                assert all(r.caption_text == "" for r in seq_rows)

            # 5. narrow-filter subfolder, two scores, and motion-blur look-for run
            await trials.seed_narrow_filter(env, ds["id"], ids_by_name)
            async with env.Session() as db:
                mb_run = (await db.execute(
                    select(LookForRun).where(LookForRun.dataset_id == ds["id"], LookForRun.phrase == "motion blur")
                )).scalar_one()
                mb_ans = {
                    rr.image_id: rr.answer
                    for rr in (await db.execute(
                        select(LookForResult).where(LookForResult.run_id == mb_run.id)
                    )).scalars().all()
                }
                nf_rows = (await db.execute(
                    select(Image).where(Image.dataset_id == ds["id"], Image.subfolder.in_(["nf_clip", "other_clip"]))
                )).scalars().all()
                matched_nf = {
                    r.filename for r in nf_rows
                    if r.subfolder == "nf_clip"
                    and mb_ans.get(r.id) == "no"
                    and (r.aesthetic_score or 0) >= 7.0
                    and (r.blur_score or 0) >= 120.0
                }
                assert matched_nf == set(trials.NARROW_FILTER_EXPECTED)
                assert mb_ans[ids_by_name["nf_04.png"]] is None

    asyncio.run(_run())


def test_trial_smoke_new_five_against_fake_llm(fake_llm):
    """Running `trial()` with `--only` on the 5 Step-1 + Step-5 conversations completes cleanly
    and exercises the 2-turn `go-on` flow via `ThresholdSettings` loop limits."""
    async def _run():
        only = {"go-on", "near-dupes-video", "build-a-set", "look-for-combine", "ordered-browse", "narrow-filter"}
        probe, results = await trials.trial(
            {"base_url": "http://fake.local/v1", "api_key": "", "model": "fake-model", "max_tokens": 1024},
            pause=0.0,
            only=only,
        )
        assert [r.name for r in results] == [
            "go-on", "near-dupes-video", "build-a-set", "look-for-combine", "ordered-browse", "narrow-filter"
        ]
        assert len(results[0].reply_metrics) == 2  # go-on has 2 turns
        text = trials.report(
            {"base_url": "http://fake.local/v1", "model": "fake-model", "max_tokens": 1024}, probe, results
        )
        assert "max rounds" in text and "leaked-tag replies" in text

        # Also smoke-test wrapup_probe against fake_llm (control + variant A + variant B)
        rows = await trials.wrapup_probe(
            {"base_url": "http://fake.local/v1", "api_key": "", "model": "fake-model", "max_tokens": 1024}
        )
        assert len(rows) >= 3
        wtext = trials.wrapup_report(
            {"base_url": "http://fake.local/v1", "model": "fake-model", "max_tokens": 1024}, rows
        )
        assert "control: tool_choice=none" in wtext and "variant B (call 1)" in wtext

    asyncio.run(_run())


def test_summarize_guides_and_new_conversations_smoke(fake_llm):
    r_expected = trials.Result(
        name="content-groups-create",
        reply_metrics=[trials.ReplyMetrics(rounds=1, guide_topics=["content_groups"])],
    )
    r_unprompted = trials.Result(
        name="rank",
        reply_metrics=[trials.ReplyMetrics(rounds=1, guide_topics=["recaption"])],
    )
    r_clean = trials.Result(name="filter-link", reply_metrics=[trials.ReplyMetrics(rounds=1)])
    gagg = trials.summarize_guides([r_expected, r_unprompted, r_clean])
    assert gagg == {
        "expected_guide_used": 1,
        "expected_guide_total": 1,
        "unprompted_guide_calls": 1,
        "unprompted_guide_names": ["rank(recaption)"],
    }

    async def _run():
        only = {"recaption-rewrite", "set-threshold"}
        probe, results = await trials.trial(
            {"base_url": "http://fake.local/v1", "api_key": "", "model": "fake-model", "max_tokens": 1024},
            pause=0.0,
            only=only,
            no_tools=True,
        )
        assert probe["ok"] is None and "--no-tools" in probe["detail"]
        assert [r.name for r in results] == ["recaption-rewrite", "set-threshold"]

    asyncio.run(_run())
