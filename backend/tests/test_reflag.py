"""Re-flagging from stored scores and out-of-date flag detection (Decision 25 Step 15).

Covers:
- Exact rounding parity between scorers (`score_technical_sync` under `needs_cv2`, and
  `aesthetic_scorer.infer_watermark` / `nsfw_scorer.score_images_nsfw_batch` under
  `needs_torch`) and `reflag_service.evaluate_flag`, including boundary values that round
  both up and down onto the threshold.
- Recording `Image.flag_thresholds` during scoring (and omitting keys on unmeasured/failed rows).
- Health out-of-date detection (both on an existing finding card and on 0 -> N transitions
  where no finding exists yet), legacy NULL-threshold rows, mixed partial-run thresholds,
  skipping `scores_stale=True` rows, and leaving watermark rows without a recorded
  `watermark_threshold` (both pre-migration and post-migration detection-synced rows) alone.
- Never re-flagging automatically on threshold change.
- Preview & execute safety: one-dataset isolation, copy-then-reassign persistence,
  preserving unrelated `quality_flags` (`is_duplicate`, `duplicate_of`, `has_ai_artifacts`,
  `gate_rejected`, `gate_reasons`), `expected_thresholds` 409 conflict, busy / running-job 409,
  user-toggleable pre-reflag snapshots (auto, off, and large-dataset background-job handoff
  in both auto and manual modes), Versions API compatibility (`source="reflag"`),
  shutdown grace (`NON_COOPERATIVE_GRACE`), and restoring a pre-reflag snapshot bringing
  back old flags + old thresholds.
- Analyst context privacy and `rejects/` parity: out-of-date summary appears strictly under
  `numbers` and reports counts outside `rejects/` to match the finding cards.
"""
from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from sqlalchemy import select

from backend.models import BackgroundJob, DatasetVersion, Image
from backend.services import reflag_service, version_service
from backend.services.dataset_busy import busy
from backend.services.reflag_service import (
    RULE_BY_CHECK,
    evaluate_flag,
    merge_flags_and_thresholds,
)
from backend.tests.conftest import (
    API,
    api_env,
    needs_cv2,
    needs_torch,
    png_bytes,
    run,
    upload_image,
    wait_for_job,
)


async def _set_image(env, img_id: str, **fields) -> None:
    async with env.Session() as db:
        row = await db.get(Image, img_id)
        for k, v in fields.items():
            setattr(row, k, v)
        await db.commit()


async def _get_image(env, img_id: str) -> Image:
    async with env.Session() as db:
        return await db.get(Image, img_id)


# ---------------------------------------------------------------------------
# 1. Pure evaluator & scorer rounding parity
# ---------------------------------------------------------------------------


def test_evaluate_flag_boundaries_and_rounding_parity():
    """Boundary values that round onto the threshold must evaluate identically on the
    rounded stored score and on the raw score."""
    blur = RULE_BY_CHECK["blur"]
    noise = RULE_BY_CHECK["noise"]
    unif = RULE_BY_CHECK["uniformity"]
    wm = RULE_BY_CHECK["watermark"]
    nsfw = RULE_BY_CHECK["nsfw"]

    # Blur (< threshold, 3 dp): 99.9997 rounds to 100.0 -> NOT < 100.0.
    assert evaluate_flag(blur, 99.9997, 100.0) is False
    assert evaluate_flag(blur, round(99.9997, 3), 100.0) is False
    assert evaluate_flag(blur, 99.999, 100.0) is True
    assert evaluate_flag(blur, 100.0, 100.0) is False
    assert evaluate_flag(blur, None, 100.0) is False

    # Noise (> threshold, 3 dp): 15.0004 rounds to 15.0 -> NOT > 15.0.
    assert evaluate_flag(noise, 15.0004, 15.0) is False
    assert evaluate_flag(noise, round(15.0004, 3), 15.0) is False
    assert evaluate_flag(noise, 15.001, 15.0) is True
    assert evaluate_flag(noise, 15.0, 15.0) is False

    # Uniformity (< threshold, 3 dp): 11.9997 rounds to 12.0 -> NOT < 12.0.
    assert evaluate_flag(unif, 11.9997, 12.0) is False
    assert evaluate_flag(unif, round(11.9997, 3), 12.0) is False
    assert evaluate_flag(unif, 11.999, 12.0) is True

    # Watermark (>= threshold, 4 dp): 0.59999 rounds to 0.6 -> >= 0.6 is True.
    assert evaluate_flag(wm, 0.59999, 0.6) is True
    assert evaluate_flag(wm, round(0.59999, 4), 0.6) is True
    assert evaluate_flag(wm, 0.5999, 0.6) is False
    assert evaluate_flag(wm, 0.6, 0.6) is True

    # NSFW (>= threshold, 4 dp): 0.49999 rounds to 0.5 -> >= 0.5 is True.
    assert evaluate_flag(nsfw, 0.49999, 0.5) is True
    assert evaluate_flag(nsfw, round(0.49999, 4), 0.5) is True
    assert evaluate_flag(nsfw, 0.4999, 0.5) is False
    assert evaluate_flag(nsfw, 0.5, 0.5) is True


@needs_cv2
def test_score_technical_sync_matches_evaluate_flag_at_exact_threshold(tmp_path):
    """A full technical score right at the stored score value must give the exact same
    flags as re-flagging from that stored score on textured images whose raw scores round
    both up and down (a solid colour is 0.0 everywhere and never tests rounding)."""
    from PIL import Image as PILImage

    from backend.ml.technical_scorer import score_technical_sync

    for seed in range(12):
        rng = np.random.default_rng(seed)
        p = tmp_path / f"{seed}.png"
        PILImage.fromarray(rng.integers(100, 140, (48, 48, 3), dtype=np.uint8)).save(p)
        base = score_technical_sync(str(p))
        assert base["blur_score"] > 0
        assert base["noise_score"] > 0
        assert base["uniformity_score"] > 0

        # Re-run with thresholds set EXACTLY equal to the stored rounded scores.
        at_edge = score_technical_sync(
            str(p),
            blur_threshold=base["blur_score"],
            noise_threshold=base["noise_score"],
            uniformity_threshold=base["uniformity_score"],
        )
        assert at_edge["is_blurry"] is evaluate_flag(RULE_BY_CHECK["blur"], at_edge["blur_score"], base["blur_score"])
        assert at_edge["is_noisy"] is evaluate_flag(RULE_BY_CHECK["noise"], at_edge["noise_score"], base["noise_score"])
        assert at_edge["is_uniform"] is evaluate_flag(RULE_BY_CHECK["uniformity"], at_edge["uniformity_score"], base["uniformity_score"])
        # All three technical rules are strict (<, >, <), so equality must be False.
        assert (at_edge["is_blurry"], at_edge["is_noisy"], at_edge["is_uniform"]) == (False, False, False), seed


@needs_torch
def test_watermark_and_nsfw_scorers_match_evaluate_flag_at_threshold(monkeypatch):
    """Watermark and NSFW scorers evaluate flags on the 4-dp rounded score via
    `evaluate_flag`, agreeing with re-flagging even when raw probability rounds onto the
    threshold from below."""
    import contextlib

    import torch

    from backend.ml import aesthetic_scorer, device as _device, nsfw_scorer, prefetch

    monkeypatch.setattr(_device, "get_device", lambda: "cpu")
    monkeypatch.setattr(_device, "autocast_ctx", contextlib.nullcontext)

    # Watermark: unit text_features [[1, 0], [0, 1]] and unit img_feats [x, y] with
    # 100 * (x - y) = ln(p / (1 - p)) yields softmax prob[0] == p.
    text_features = torch.tensor([[1.0, 0.0], [0.0, 1.0]], dtype=torch.float64)
    for target_p, expected_score, expected_flag in (
        (0.59999, 0.6, True),     # rounds up onto threshold 0.6 -> >= 0.6 is True
        (0.59994, 0.5999, False), # rounds down below 0.6 -> False
    ):
        d = math.log(target_p / (1.0 - target_p)) / 100.0
        x = (d + math.sqrt(2.0 - d * d)) / 2.0
        y = x - d
        vec = torch.tensor([[x, y]], dtype=torch.float64)
        fake_clip = SimpleNamespace(encode_image=lambda _t, v=vec: v)
        res = aesthetic_scorer.infer_watermark(
            torch.zeros((1, 3, 4, 4), dtype=torch.float64),
            {"clip": fake_clip},
            text_features,
            watermark_threshold=0.6,
        )
        assert res["watermark_score"] == expected_score
        assert res["has_watermark"] is expected_flag
        assert res["has_watermark"] is evaluate_flag(RULE_BY_CHECK["watermark"], res["watermark_score"], 0.6)

    # NSFW: infer_nsfw rounds to 4 dp, and score_images_nsfw_batch flags via evaluate_flag.
    for target_p, expected_score, expected_flag in (
        (0.49999, 0.5, True),
        (0.49994, 0.4999, False),
    ):
        logits = torch.tensor([[0.0, math.log(target_p / (1.0 - target_p))]], dtype=torch.float64)
        fake_model = lambda **kw: SimpleNamespace(logits=logits)  # noqa: E731
        score = nsfw_scorer.infer_nsfw({"pixel_values": torch.zeros(1)}, {"model": fake_model, "nsfw_idx": 1})
        assert score == expected_score

        async def _fake_prefetch(*_args, s=score, **_kwargs):
            return [s, None]

        monkeypatch.setattr(prefetch, "run_prefetched", _fake_prefetch)
        batch = run(nsfw_scorer.score_images_nsfw_batch(
            ["a.png", "b.png"], {"model": fake_model, "processor": None, "nsfw_idx": 1}, threshold=0.5,
        ))
        assert batch == [
            {"nsfw_score": expected_score, "is_nsfw": expected_flag},
            {"nsfw_score": None, "is_nsfw": False},
        ]
        assert batch[0]["is_nsfw"] is evaluate_flag(RULE_BY_CHECK["nsfw"], batch[0]["nsfw_score"], 0.5)


def test_merge_flags_and_thresholds_copies_without_mutating_inputs():
    orig_flags = {"is_blurry": True, "is_duplicate": True, "duplicate_of": "root-1", "has_ai_artifacts": True}
    orig_thresh = {"blur_threshold": 100.0, "watermark_threshold": 0.6}
    new_flags, new_thresh = merge_flags_and_thresholds(
        orig_flags, orig_thresh, {"is_blurry": False}, {"blur_threshold": 50.0},
    )
    # Originals untouched (copy-then-reassign invariant).
    assert orig_flags == {"is_blurry": True, "is_duplicate": True, "duplicate_of": "root-1", "has_ai_artifacts": True}
    assert orig_thresh == {"blur_threshold": 100.0, "watermark_threshold": 0.6}
    # Unrelated flags preserved verbatim.
    assert new_flags == {"is_blurry": False, "is_duplicate": True, "duplicate_of": "root-1", "has_ai_artifacts": True}
    assert new_thresh == {"blur_threshold": 50.0, "watermark_threshold": 0.6}


# ---------------------------------------------------------------------------
# 2. Scoring records flag_thresholds
# ---------------------------------------------------------------------------


@needs_cv2
def test_technical_scoring_records_flag_thresholds_and_skips_unmeasured(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("score-thresh")
            good = await upload_image(env, ds["id"], "good.png", png_bytes((10, 200, 30)))
            bad = await upload_image(env, ds["id"], "bad.png", png_bytes((10, 20, 30)))
            # Corrupt bad.png on disk so cv2.imread returns None (_unmeasured()).
            bad_row = await _get_image(env, bad["id"])
            Path(bad_row.file_path).write_bytes(b"not an image")

            r = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"blur_threshold": 125.0, "noise_threshold": 18.0, "uniformity_threshold": 9.5},
            )
            assert r.status_code == 200, r.text

            job_resp = await env.client.post(
                f"{API}/quality/score",
                json={"dataset_id": ds["id"], "run_aesthetic": False, "run_technical": True},
            )
            assert job_resp.status_code == 200, job_resp.text
            job = await wait_for_job(env, job_resp.json()["job_id"])
            assert job["status"] == "completed", job

            good_after = await _get_image(env, good["id"])
            bad_after = await _get_image(env, bad["id"])
            assert good_after.flag_thresholds == {
                "blur_threshold": 125.0,
                "noise_threshold": 18.0,
                "uniformity_threshold": 9.5,
            }
            assert bad_after.blur_score is None
            assert bad_after.flag_thresholds is None

    run(scenario())


# ---------------------------------------------------------------------------
# 3. Health out-of-date detection & never re-flagging automatically
# ---------------------------------------------------------------------------


def test_threshold_change_marks_health_outdated_without_mutating_flags(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("health-outdated")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 10, 10)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((20, 20, 20)))
            c = await upload_image(env, ds["id"], "c.png", png_bytes((30, 30, 30)))

            # Scored at default blur_threshold=100: only a (50) is blurry; b (120) and c (250) are not.
            await _set_image(env, a["id"], blur_score=50.0, quality_flags={"is_blurry": True}, flag_thresholds={"blur_threshold": 100.0})
            await _set_image(env, b["id"], blur_score=120.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0})
            await _set_image(env, c["id"], blur_score=250.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0})

            h1 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert h1["outdated_flags"] == []
            blur_f1 = next(f for f in h1["findings"] if f["id"] == "blurry")
            assert blur_f1["count"] == 1
            assert "flagged_at_threshold" not in blur_f1["numbers"]

            # Raise blur_threshold to 150. Stored flags MUST NOT change on their own.
            r = await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 150.0})
            assert r.status_code == 200, r.text

            b_still = await _get_image(env, b["id"])
            assert b_still.quality_flags["is_blurry"] is False
            assert b_still.flag_thresholds == {"blur_threshold": 100.0}

            h2 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert len(h2["outdated_flags"]) == 1
            od = h2["outdated_flags"][0]
            assert od["check"] == "blur"
            assert od["finding_id"] == "blurry"
            assert od["current_threshold"] == 150.0
            assert od["recorded_min"] == 100.0
            assert od["recorded_max"] == 100.0
            assert od["has_legacy"] is False
            assert od["outdated_count"] == 3
            assert od["before_count"] == 1
            assert od["after_count"] == 2
            assert od["changed_count"] == 1

            blur_f2 = next(f for f in h2["findings"] if f["id"] == "blurry")
            assert blur_f2["count"] == 1  # still matches stored flags / filter_spec
            assert blur_f2["numbers"]["blur_threshold"] == 150.0
            assert blur_f2["numbers"]["flagged_at_threshold"] == 100.0
            assert blur_f2["numbers"]["outdated_images"] == 3
            assert blur_f2["numbers"]["would_be_count"] == 2

    run(scenario())


def test_zero_to_nonzero_threshold_change_surfaces_on_health_and_reflags(tmp_path):
    """When 0 images were blurry under threshold 50 and threshold rises to 150, no `blurry`
    finding exists yet — Health's `outdated_flags` must still warn and allow re-flagging."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("zero-to-n")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 2, 3)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((4, 5, 6)))
            await _set_image(env, a["id"], blur_score=80.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 50.0})
            await _set_image(env, b["id"], blur_score=90.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 50.0})

            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 150.0})
            h1 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert not any(f["id"] == "blurry" for f in h1["findings"])
            assert len(h1["outdated_flags"]) == 1
            assert h1["outdated_flags"][0]["before_count"] == 0
            assert h1["outdated_flags"][0]["after_count"] == 2

            rf = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"], "checks": ["blur"]})
            assert rf.status_code == 200, rf.text
            body = rf.json()
            assert body["updated_images"] == 2
            assert body["changed_images"] == 2
            assert body["per_check"]["blur"] == {"before": 0, "after": 2, "changed": 2}

            h2 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert h2["outdated_flags"] == []
            blur_f = next(f for f in h2["findings"] if f["id"] == "blurry")
            assert blur_f["count"] == 2

    run(scenario())


def test_legacy_null_flag_thresholds_quiet_when_matching_and_flagged_when_drifted(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("legacy-rows")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((40, 50, 60)))
            # Pre-Step-15 rows: flag_thresholds is None, flags match default blur_threshold=100.
            await _set_image(env, a["id"], blur_score=60.0, quality_flags={"is_blurry": True}, flag_thresholds=None)
            await _set_image(env, b["id"], blur_score=140.0, quality_flags={"is_blurry": False}, flag_thresholds=None)

            h1 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert h1["outdated_flags"] == []

            # Raise threshold to 180 -> b disagrees -> marked out of date as legacy.
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 180.0})
            h2 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert len(h2["outdated_flags"]) == 1
            od = h2["outdated_flags"][0]
            assert od["has_legacy"] is True
            assert od["recorded_min"] is None
            assert od["before_count"] == 1
            assert od["after_count"] == 2

    run(scenario())


def test_partial_scoring_mixed_thresholds_and_stale_and_detection_watermark_skipped(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("mixed-and-stale")
            a = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((2, 2, 2)))
            stale_wm = await upload_image(env, ds["id"], "stale.png", png_bytes((3, 3, 3)))
            det_wm = await upload_image(env, ds["id"], "det.png", png_bytes((4, 4, 4)))

            # Mixed blur thresholds (80 and 120) against current 150.
            await _set_image(env, a["id"], blur_score=90.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 80.0})
            await _set_image(env, b["id"], blur_score=110.0, quality_flags={"is_blurry": True}, flag_thresholds={"blur_threshold": 120.0})

            # Stale watermark-inpainted row: old score 0.92, flag cleared to False, scores_stale=True.
            await _set_image(
                env, stale_wm["id"],
                watermark_score=0.92, scores_stale=True,
                quality_flags={"has_watermark": False},
                flag_thresholds={"watermark_threshold": 0.6},
            )
            # Detection-sourced watermark row: CLIP score 0.10, detection set has_watermark=True.
            await _set_image(
                env, det_wm["id"],
                watermark_score=0.10, scores_stale=False,
                quality_flags={"has_watermark": True},
                flag_thresholds={"watermark_source": "detection"},
            )

            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 150.0, "watermark_threshold": 0.4})
            preview = (await env.client.get(
                f"{API}/quality/reflag/preview", params={"dataset_id": ds["id"]},
            )).json()
            by_check = {c["check"]: c for c in preview["checks"]}

            assert by_check["blur"]["recorded_min"] == 80.0
            assert by_check["blur"]["recorded_max"] == 120.0
            assert by_check["blur"]["before_count"] == 1
            assert by_check["blur"]["after_count"] == 2
            # Watermark: stale_wm skipped for scores_stale, det_wm skipped for watermark_source="detection".
            assert by_check["watermark"]["eligible_count"] == 0
            assert by_check["watermark"]["outdated_count"] == 0
            assert by_check["watermark"]["skipped_stale_count"] == 1
            assert by_check["watermark"]["before_count"] == 1
            assert by_check["watermark"]["after_count"] == 1
            assert preview["skipped_stale_count"] == 1

            # Execute reflag over all 5 checks -> stale_wm and det_wm flags MUST stay intact.
            rf = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
            assert rf.status_code == 200, rf.text
            stale_after = await _get_image(env, stale_wm["id"])
            det_after = await _get_image(env, det_wm["id"])
            assert stale_after.quality_flags["has_watermark"] is False
            assert det_after.quality_flags["has_watermark"] is True
            assert det_after.flag_thresholds == {"watermark_source": "detection"}

    run(scenario())


# ---------------------------------------------------------------------------
# 4. Dataset isolation, unrelated flags preservation, guards & snapshot toggle
# ---------------------------------------------------------------------------


def test_reflag_one_dataset_only_and_preserves_unrelated_flags(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds1 = await env.create_dataset("ds-one")
            ds2 = await env.create_dataset("ds-two")
            i1 = await upload_image(env, ds1["id"], "one.png", png_bytes((10, 10, 10)))
            i2 = await upload_image(env, ds2["id"], "two.png", png_bytes((20, 20, 20)))

            unrelated = {
                "is_blurry": False,
                "is_duplicate": True,
                "duplicate_of": "some-root",
                "has_ai_artifacts": True,
                "gate_rejected": True,
                "gate_reasons": ["low_res"],
            }
            await _set_image(env, i1["id"], blur_score=110.0, quality_flags=dict(unrelated), flag_thresholds={"blur_threshold": 100.0})
            await _set_image(env, i2["id"], blur_score=110.0, quality_flags=dict(unrelated), flag_thresholds={"blur_threshold": 100.0})

            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 150.0})
            r = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds1["id"], "checks": ["blur"]})
            assert r.status_code == 200, r.text

            # Fresh session read proves copy-then-reassign persisted cleanly.
            r1 = await _get_image(env, i1["id"])
            r2 = await _get_image(env, i2["id"])
            assert r1.quality_flags == {**unrelated, "is_blurry": True}
            assert r1.flag_thresholds == {"blur_threshold": 150.0}
            # Dataset 2 untouched!
            assert r2.quality_flags == unrelated
            assert r2.flag_thresholds == {"blur_threshold": 100.0}

    run(scenario())


def test_reflag_guards_expected_thresholds_busy_and_running_job(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("guards")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((5, 5, 5)))
            await _set_image(env, img["id"], blur_score=90.0, quality_flags={"is_blurry": True}, flag_thresholds={"blur_threshold": 100.0})
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 150.0})

            # Pinned expected_thresholds mismatch -> 409.
            r_drift = await env.client.post(
                f"{API}/quality/reflag",
                json={"dataset_id": ds["id"], "checks": ["blur"], "expected_thresholds": {"blur_threshold": 120.0}},
            )
            assert r_drift.status_code == 409

            # Dataset busy -> 409 and preview reports refusal.
            with busy(ds["id"], "restore"):
                prev = (await env.client.get(f"{API}/quality/reflag/preview", params={"dataset_id": ds["id"]})).json()
                assert any("busy" in m.lower() for m in prev["refusals"])
                r_busy = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
                assert r_busy.status_code == 409

            # Pending quality_score job on same dataset -> 409.
            async with env.Session() as db:
                db.add(BackgroundJob(job_type="quality_score", dataset_id=ds["id"], status="running"))
                await db.commit()
            r_job = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
            assert r_job.status_code == 409

    run(scenario())


def test_reflag_snapshot_toggle_and_restore_roundtrip(tmp_path):
    """Snapshot is a user toggle:
    - versioning=off + take_snapshot=True -> 400; take_snapshot=False/omitted -> ok, no snapshot.
    - versioning=auto + take_snapshot=False -> ok, no snapshot created (user's choice).
    - versioning=auto + take_snapshot=True -> creates source='reflag' snapshot; restoring it
      brings back old quality_flags AND old flag_thresholds so Health marks it out of date again.
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("snap-toggle")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((7, 8, 9)))
            await _set_image(env, img["id"], blur_score=110.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0})

            # 1. Versioning off: explicit take_snapshot=True refuses with 400.
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "off", "blur_threshold": 150.0})
            r_off_snap = await env.client.post(
                f"{API}/quality/reflag", json={"dataset_id": ds["id"], "checks": ["blur"], "take_snapshot": True},
            )
            assert r_off_snap.status_code == 400

            # 2. Versioning auto + take_snapshot=False: succeeds with NO snapshot created.
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "auto"})
            r_nosnap = await env.client.post(
                f"{API}/quality/reflag", json={"dataset_id": ds["id"], "checks": ["blur"], "take_snapshot": False},
            )
            assert r_nosnap.status_code == 200, r_nosnap.text
            assert r_nosnap.json()["snapshot_taken"] is False
            assert r_nosnap.json()["version_id"] is None
            async with env.Session() as db:
                vers = (await db.execute(select(DatasetVersion).where(DatasetVersion.dataset_id == ds["id"]))).scalars().all()
            assert vers == []

            # 3. Raise blur_threshold again to 200 and re-flag WITH take_snapshot=True.
            await _set_image(env, img["id"], blur_score=160.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 150.0})
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 200.0})
            r_snap = await env.client.post(
                f"{API}/quality/reflag", json={"dataset_id": ds["id"], "checks": ["blur"], "take_snapshot": True},
            )
            assert r_snap.status_code == 200, r_snap.text
            body = r_snap.json()
            assert body["snapshot_taken"] is True
            assert body["version_id"] is not None

            async with env.Session() as db:
                v = await db.get(DatasetVersion, body["version_id"])
                assert v is not None and v.source == "reflag"
            after_reflag = await _get_image(env, img["id"])
            assert after_reflag.quality_flags["is_blurry"] is True
            assert after_reflag.flag_thresholds == {"blur_threshold": 200.0}

            # 4. Restore the pre-reflag snapshot -> old flag (False) AND old threshold (150.0) come back,
            #    so Health immediately marks blur out of date again against live 200.0!
            async with env.Session() as db:
                await version_service.restore_snapshot(
                    db, ds["id"], body["version_id"], pre_restore_snapshot=False,
                )
            restored = await _get_image(env, img["id"])
            assert restored.quality_flags["is_blurry"] is False
            assert restored.flag_thresholds == {"blur_threshold": 150.0}

            h = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert len(h["outdated_flags"]) == 1
            assert h["outdated_flags"][0]["recorded_min"] == 150.0
            assert h["outdated_flags"][0]["current_threshold"] == 200.0

    run(scenario())


def test_reflag_manual_mode_large_dataset_runs_background_job(tmp_path, monkeypatch):
    monkeypatch.setattr(reflag_service, "REFLAG_SNAPSHOT_INLINE_LIMIT", 1)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("manual-job")
            i1 = await upload_image(env, ds["id"], "1.png", png_bytes((1, 2, 3)))
            i2 = await upload_image(env, ds["id"], "2.png", png_bytes((4, 5, 6)))
            await _set_image(env, i1["id"], blur_score=120.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0})
            await _set_image(env, i2["id"], blur_score=130.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0})

            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual", "blur_threshold": 150.0})
            r = await env.client.post(
                f"{API}/quality/reflag", json={"dataset_id": ds["id"], "checks": ["blur"], "take_snapshot": True},
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            assert job_id is not None

            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job
            assert job["result_data"]["updated_images"] == 2
            assert job["result_data"]["changed_images"] == 2
            assert job["result_data"]["version_id"] is not None

            r1 = await _get_image(env, i1["id"])
            assert r1.quality_flags["is_blurry"] is True
            assert r1.flag_thresholds == {"blur_threshold": 150.0}

    run(scenario())


def test_reflag_auto_mode_large_dataset_runs_background_job(tmp_path, monkeypatch):
    monkeypatch.setattr(reflag_service, "REFLAG_SNAPSHOT_INLINE_LIMIT", 1)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("auto-job")
            for i in range(2):
                img = await upload_image(env, ds["id"], f"{i}.png", png_bytes((i, 2, 3)))
                await _set_image(
                    env, img["id"], blur_score=120.0,
                    quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0},
                )
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "auto", "blur_threshold": 150.0})
            r = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["job_id"] is not None
            job = await wait_for_job(env, body["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["version_id"] is not None

    run(scenario())


def test_versions_endpoints_work_after_reflag_snapshot(tmp_path):
    """Bug 1 regression: VersionOut.source must accept 'reflag' across list, detail, and pin."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("versions-reflag")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((7, 8, 9)))
            await _set_image(
                env, img["id"], blur_score=110.0,
                quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0},
            )
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "auto", "blur_threshold": 150.0})
            r = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
            assert r.status_code == 200, r.text
            vid = r.json()["version_id"]
            assert r.json()["snapshot_taken"] is True and vid is not None

            listed = await env.client.get(f"{API}/datasets/{ds['id']}/versions")
            assert listed.status_code == 200, listed.text
            assert [v["source"] for v in listed.json()] == ["reflag"]

            detail = await env.client.get(f"{API}/datasets/{ds['id']}/versions/{vid}")
            assert detail.status_code == 200, detail.text
            assert detail.json()["source"] == "reflag"

            pinned = await env.client.patch(
                f"{API}/datasets/{ds['id']}/versions/{vid}", json={"is_pinned": True},
            )
            assert pinned.status_code == 200, pinned.text
            assert pinned.json()["is_pinned"] is True
            assert pinned.json()["source"] == "reflag"

    run(scenario())


def test_legacy_watermark_without_recorded_threshold_is_not_overwritten(tmp_path):
    """Bug 2 regression: a detection sync from before migration left flag_thresholds=None.
    Even when the same row is visited for another check (blur), has_watermark stays intact."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("legacy-watermark")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((7, 8, 9)))
            await _set_image(
                env, img["id"], watermark_score=0.10, blur_score=110.0,
                quality_flags={"has_watermark": True, "is_blurry": False}, flag_thresholds=None,
            )
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "off", "blur_threshold": 150.0})
            health = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert [o["check"] for o in health["outdated_flags"]] == ["blur"]

            r = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
            assert r.status_code == 200, r.text
            row = await _get_image(env, img["id"])
            assert row.quality_flags["has_watermark"] is True
            assert row.quality_flags["is_blurry"] is True

    run(scenario())


def test_clip_watermark_with_recorded_threshold_is_reflagged(tmp_path):
    """Guard for Bug 2: a CLIP watermark flag with a recorded watermark_threshold still re-flags."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("clip-watermark")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((7, 8, 9)))
            await _set_image(
                env, img["id"], watermark_score=0.7,
                quality_flags={"has_watermark": True}, flag_thresholds={"watermark_threshold": 0.6},
            )
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "off", "watermark_threshold": 0.8})
            health = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert [o["check"] for o in health["outdated_flags"]] == ["watermark"]
            r = await env.client.post(f"{API}/quality/reflag", json={"dataset_id": ds["id"]})
            assert r.status_code == 200, r.text
            assert (await _get_image(env, img["id"])).quality_flags["has_watermark"] is False

    run(scenario())


def test_reflag_job_has_snapshot_shutdown_grace():
    """Bug 3 regression: snapshot-backed quality_reflag gets the 120 s shutdown grace."""
    from backend.workers.job_queue import NON_COOPERATIVE_GRACE

    assert "quality_reflag" in NON_COOPERATIVE_GRACE
    assert NON_COOPERATIVE_GRACE["quality_reflag"] >= 120.0


def test_analyst_context_outdated_counts_exclude_rejects(tmp_path):
    """Bug 5 regression: Health and analyst context out-of-date counts exclude rejects/ so
    they match the finding cards."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("rejects-parity")
            kept = await upload_image(env, ds["id"], "kept.png", png_bytes((1, 2, 3)))
            rej = await upload_image(env, ds["id"], "rej.png", png_bytes((4, 5, 6)), subfolder="rejects")
            for img in (kept, rej):
                await _set_image(
                    env, img["id"], blur_score=80.0,
                    quality_flags={"is_blurry": True}, flag_thresholds={"blur_threshold": 100.0},
                )
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 50.0})

            health = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            od = health["outdated_flags"][0]
            assert od["before_count"] == 2
            assert od["after_count"] == 0
            assert od["before_outside_rejects"] == 1
            assert od["after_outside_rejects"] == 0
            blur_f = next(f for f in health["findings"] if f["id"] == "blurry")
            assert blur_f["count"] == 1
            assert blur_f["numbers"]["would_be_count"] == 0

            chat_r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"title": "t"})
            chat_id = chat_r.json()["id"]
            ctx = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"content": "hi"})
            text = "\n".join(
                m["content"] if isinstance(m["content"], str) else str(m["content"])
                for m in ctx.json()["messages"]
            )
            assert "Blur (made at 100, now 50: 1 -> 0 flagged)" in text

    run(scenario())


def test_analyst_context_surfaces_outdated_flags_only_under_numbers(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("ctx-outdated")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((1, 1, 1)))
            await _set_image(env, img["id"], blur_score=120.0, quality_flags={"is_blurry": False}, flag_thresholds={"blur_threshold": 100.0})
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 150.0})

            chat_r = await env.client.post(f"{API}/datasets/{ds['id']}/chats", json={"title": "t"})
            assert chat_r.status_code == 201, chat_r.text
            chat_id = chat_r.json()["id"]

            # Default privacy shares `numbers`: out-of-date notice appears.
            r_on = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"content": "hi"})
            assert r_on.status_code == 200, r_on.text
            text_on = "\n".join(
                m["content"] if isinstance(m["content"], str) else str(m["content"])
                for m in r_on.json()["messages"]
            )
            assert "Out-of-date quality flags" in text_on
            assert "Blur (made at 100, now 150: 0 -> 1 flagged)" in text_on

            # With `numbers` off, out-of-date notice is withheld.
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {"numbers": False}})
            r_off = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"content": "hi"})
            assert r_off.status_code == 200, r_off.text
            text_off = "\n".join(
                m["content"] if isinstance(m["content"], str) else str(m["content"])
                for m in r_off.json()["messages"]
            )
            assert "Out-of-date quality flags" not in text_off

    run(scenario())
