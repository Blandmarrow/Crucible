"""Regression tests for M14 Phase 5b review findings 1–4 and test gaps:
- Finding 1: unknown & widened text hyperparameters through generic import and manual_hyperparams
  (single-run, two-run diff, and toggle-combination privacy isolation).
- Finding 2: realistic two-run comparison at 6,000-char default cap and 1,500-char minimum cap.
- Finding 3: multi-run & unchecked tool digests built from real `compare_training_runs` output.
- Finding 4: contact-sheet `"Unavailable"` placeholder cells on missing and corrupt/truncated files
  (verifying slot pixel positions do not shift) plus all-unreadable handling.
- Sheets & allowance: multi-sheet packing, leftover fifth sample, and held-back notices."""
from __future__ import annotations

import base64
import io
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image as PilImage

from backend.models import (
    Chat,
    ChatToolCall,
    Dataset,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
)
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import analyst_context, analyst_images
from backend.services.analyst_context import TOOL_RESULT_MIN_CHARS, SampleImageItem
from backend.services.analyst_tools import run_tool
from backend.services.analyst_tools.training_hyperparams import _parse_numeric_string
from backend.services.training.storage import ensure_run_samples_dir
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}


def _privacy(on: set[str]) -> dict[str, bool]:
    return {c: c in on for c in PRIVACY_CATEGORIES}


async def _run_capped(
    env,
    ds_id: str,
    chat_id: str,
    name: str,
    args: dict,
    privacy: dict[str, bool],
    *,
    max_chars: int | None = None,
    vision: bool = False,
    images_left: int = 8,
    max_images: int = 8,
    recommended_batch_mode: str = "1x1",
):
    async with env.Session() as db:
        ds = await db.get(Dataset, ds_id)
        out = await run_tool(
            db, ds, name, json.dumps(args), privacy,
            max_chars=max_chars,
            chat_id=chat_id,
            vision=vision,
            images_left=images_left,
            max_images=max_images,
            has_training_runs=True,
            recommended_batch_mode=recommended_batch_mode,
        )
        await db.commit()
        return out


# --- Finding 1: unknown & widened text hyperparameters ----------------------------


def test_finding1_generic_and_manual_hyperparams_privacy(tmp_path):
    """Generic config import and notes-only manual_hyperparams must never leak private
    text under Numbers-only, must route widened categories accurately, and must omit
    unrecognized text settings with only a count (Decision B)."""
    cfg_v1 = {
        "model": {"name": "SAFE_MODEL_V1", "arch": "flux"},
        "config": {"name": "IDENTSENT_nested_cfg_v1"},
        "output_name": "IDENTSENT_out_v1",
        "wandb_run_name": "IDENTSENT_wandb_v1",
        "metadata_title": "IDENTSENT_meta_title_v1",
        "training_comment": "IDENTSENT_comment_v1",
        "huggingface_repo_id": "IDENTSENT_user/repo_v1",
        "image_dir": "D:/data/IDENTSENT_imgdir_v1",
        "prompt": "PROMPTSENT_base_v1",
        "validation_prompt": "PROMPTSENT_val_v1",
        "sample_prompt": "PROMPTSENT_samp_v1",
        "negative_prompt": "PROMPTSENT_neg_v1",
        "caption_prefix": "CAPTIONSENT_prefix_v1",
        "caption_suffix": "CAPTIONSENT_suffix_v1",
        "trigger_word": "TAGSENT_trig_v1",
        "dataset_config": "D:/c/UNREC_file_v1.toml",
        "custom_private_note": "UNREC_custom_v1",
        "learning_rate": 1e-4,
        "optimizer_type": "AdamW8bit",
        "lr_scheduler": "cosine",
        "mixed_precision": "bf16",
        "blank_prompt_preservation": True,
    }
    cfg_v2 = {
        **cfg_v1,
        "model": {"name": "SAFE_MODEL_V2", "arch": "flux"},
        "config": {"name": "IDENTSENT_nested_cfg_v2"},
        "validation_prompt": "PROMPTSENT_val_v2",
        "caption_prefix": "CAPTIONSENT_prefix_v2",
        "trigger_word": "TAGSENT_trig_v2",
        "dataset_config": "D:/c/UNREC_file_v2.toml",
        "learning_rate": 5e-5,
    }

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("hp-leak"))["id"]
            src1 = tmp_path / "run1"
            src1.mkdir()
            (src1 / "a_step100.png").write_bytes(png_bytes((9, 9, 9), (64, 64)))
            p1 = tmp_path / "c1.json"
            p1.write_text(json.dumps(cfg_v1), encoding="utf-8")

            src2 = tmp_path / "run2"
            src2.mkdir()
            (src2 / "a_step200.png").write_bytes(png_bytes((19, 19, 19), (64, 64)))
            p2 = tmp_path / "c2.json"
            p2.write_text(json.dumps(cfg_v2), encoding="utf-8")

            url = f"{API}/datasets/{ds_id}/training-runs"
            r1 = await env.client.post(url, json={"trainer": "generic", "source_dir": str(src1), "config_path": str(p1)})
            r2 = await env.client.post(url, json={"trainer": "generic", "source_dir": str(src2), "config_path": str(p2)})
            r_notes = await env.client.post(
                url,
                json={
                    "trainer": "generic",
                    "status": "notes_only",
                    "name": "IDENTSENT_notes_only",
                    "manual_hyperparams": {
                        "validation_prompt": "PROMPTSENT_manual",
                        "custom_trainer_field": "UNREC_manual_custom",
                        "steps": 500,
                    },
                },
            )
            assert r1.status_code == 201 and r2.status_code == 201 and r_notes.status_code == 201
            id1, id2, id_notes = r1.json()["id"], r2.json()["id"], r_notes.json()["id"]

            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id)
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            only_numbers = _privacy({"numbers"})
            # Single-run generic, two-run diff, and notes-only under Numbers-only:
            for args in (
                {"run_id": id1},
                {"run_id": id2, "other_run_id": id1},
                {"run_id": id_notes},
            ):
                out = await _run_capped(env, ds_id, chat_id, "compare_training_runs", args, only_numbers)
                assert not out.error, out.text
                assert out.categories == ["numbers"], (args, out.categories)
                for forbidden_prefix in ("IDENTSENT_", "PROMPTSENT_", "CAPTIONSENT_", "TAGSENT_", "UNREC_"):
                    assert forbidden_prefix not in out.text, (args, forbidden_prefix, out.text)
                assert "unrecognized text setting" in out.text and "omitted for privacy" in out.text
                assert "Not shared in this chat:" in out.text

            # Technical settings & model.name stay under Numbers-only.
            single_num = await _run_capped(env, ds_id, chat_id, "compare_training_runs", {"run_id": id1}, only_numbers)
            for safe_val in ("SAFE_MODEL_V1", "AdamW8bit", "cosine", "bf16", "blank_prompt_preservation=true"):
                assert safe_val in single_num.text, (safe_val, single_num.text)

            # With ALL toggles on: categorized settings appear, but unrecognized text stays omitted!
            for args in ({"run_id": id1}, {"run_id": id2, "other_run_id": id1}, {"run_id": id_notes}):
                out_all = await _run_capped(env, ds_id, chat_id, "compare_training_runs", args, ALL_ON)
                assert not out_all.error
                assert "UNREC_" not in out_all.text, (args, out_all.text)
                assert "custom_trainer_field" not in out_all.text
                assert "dataset_config" not in out_all.text
                assert "unrecognized text setting" in out_all.text

            # Verify every widened category lands in its exact toggle (single-run + diff).
            cat_checks = [
                ("identity", ("IDENTSENT_nested_cfg_v1", "IDENTSENT_out_v1", "IDENTSENT_wandb_v1",
                              "IDENTSENT_meta_title_v1", "IDENTSENT_comment_v1", "IDENTSENT_user/repo_v1",
                              "IDENTSENT_imgdir_v1")),
                ("prompts", ("PROMPTSENT_base_v1", "PROMPTSENT_val_v1", "PROMPTSENT_samp_v1", "PROMPTSENT_neg_v1")),
                ("captions", ("CAPTIONSENT_prefix_v1", "CAPTIONSENT_suffix_v1")),
                ("tags", ("TAGSENT_trig_v1",)),
            ]
            for cat, expected_vals in cat_checks:
                with_cat = await _run_capped(
                    env, ds_id, chat_id, "compare_training_runs", {"run_id": id1}, _privacy({"numbers", cat}),
                )
                assert cat in with_cat.categories
                for ev in expected_vals:
                    assert ev in with_cat.text, (cat, ev)
                # Confirm other categories still did not leak.
                for other_cat, other_vals in cat_checks:
                    if other_cat != cat:
                        for ov in other_vals:
                            assert ov not in with_cat.text, (cat, other_cat, ov)

            # Verify two-run diff also respects per-category gating.
            diff_prompts = await _run_capped(
                env, ds_id, chat_id, "compare_training_runs",
                {"run_id": id2, "other_run_id": id1}, _privacy({"numbers", "prompts"}),
            )
            assert "PROMPTSENT_val_v1" in diff_prompts.text and "PROMPTSENT_val_v2" in diff_prompts.text
            assert "IDENTSENT_" not in diff_prompts.text and "CAPTIONSENT_" not in diff_prompts.text
            assert "SAFE_MODEL_V1 -› SAFE_MODEL_V2" in diff_prompts.text

    run(scenario())


# --- Finding 2: realistic two-run comparison under 6,000 and 1,500 caps ----------


def test_finding2_compare_two_runs_budget_6000_and_1500(tmp_path):
    """Comparing two realistic runs (12 checkpoints x 8 long prompts each) must keep both
    runs' summaries and interleaved details at 6,000 chars, and keep both runs' core
    metrics (overview, loss, checkpoint count, memorization summary) even at 1,500 chars."""
    def _hp(lr: float, prompts: list[str]) -> dict:
        return {
            "model": {"name": "FLUX.1-dev", "arch": "flux", "quantize": True},
            "network": {"type": "lora", "linear": 16, "linear_alpha": 16},
            "train": {"lr": lr, "optimizer": "adamw8bit", "steps": 3000, "batch_size": 1, "dtype": "bf16"},
            "datasets": [{"resolution": [512, 768, 1024], "caption_dropout_rate": 0.05, "caption_ext": "txt"}],
            "trigger_word": "sks",
            "sample": {"sampler": "flowmatch", "sample_steps": 20, "guidance_scale": 4, "seed": 42, "prompts": prompts},
        }

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cmp-scale")
            imgs = [
                (await upload_image(env, ds["id"], name=f"i{i}.png", data=png_bytes((i * 30, 5, 5), (64, 64))))["id"]
                for i in range(6)
            ]
            prompts = [
                f"a cinematic photo of sks subject number {i}, standing in a sunlit garden with flowers, "
                "detailed skin texture, 85mm lens, shallow depth of field, natural light"
                for i in range(8)
            ]
            async with env.Session() as db:
                t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
                ids: list[str] = []
                for idx_r, (name, lr, flagged_cnt, min_l) in enumerate((("Run v1", 1e-4, 4, 0.14), ("Run v2", 5e-5, 9, 0.11))):
                    r = TrainingRun(
                        dataset_id=ds["id"],
                        name=name,
                        trainer="aitoolkit",
                        status="completed",
                        base_model="FLUX.1-dev",
                        base_model_arch="flux",
                        parsed_hyperparams_json=_hp(lr, prompts),
                        dataset_summary_json={"numbers": {"source": "live", "image_count": 40}},
                        loss_summary_json={"min_loss": min_l, "final_loss": min_l + 0.04, "total_steps": 3000},
                        memorization_checked_at=t0 + timedelta(hours=idx_r),
                        memorization_threshold=0.92,
                        memorization_flagged_count=flagged_cnt,
                        memorization_corpus_source="live",
                        memorization_corpus_count=6,
                        memorization_corpus_embedded=6,
                    )
                    db.add(r)
                    await db.flush()
                    ids.append(r.id)
                    for s in range(12):
                        c = TrainingCheckpoint(run_id=r.id, step=(s + 1) * 250, epoch=float(s + 1), loss_mean=0.2, lr=lr)
                        db.add(c)
                        await db.flush()
                        for p in range(8):
                            cos = 0.80 + 0.012 * s + 0.001 * p
                            db.add(TrainingSample(
                                run_id=r.id,
                                checkpoint_id=c.id,
                                step=c.step,
                                prompt_index=p,
                                prompt_text=prompts[p],
                                seed=42,
                                rel_path=f".training_runs/{r.id}/samples/s{s}_{p}.png",
                                source_filename=f"1766{s:02d}__{c.step:09d}_{p}.jpg",
                                nn_image_id=imgs[p % 6],
                                nn_cosine=cos,
                                nn_flagged=(cos > 0.92),
                            ))
                chat = Chat(dataset_id=ds["id"])
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            # 1. At 6,000 chars: both runs' summaries, interleaved checkpoints, and top samples survive;
            #    prompts are deduplicated once per prompt_index.
            out_6k = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs",
                {"run_id": ids[1], "other_run_id": ids[0]}, ALL_ON, max_chars=6000,
            )
            assert not out_6k.error
            assert out_6k.cut == 0, (out_6k.chars, out_6k.cut, out_6k.text)
            assert "Loss summary (v1): min 0.14" in out_6k.text
            assert "Loss summary (v2): min 0.11" in out_6k.text
            assert "Checkpoints (v1): 12." in out_6k.text
            assert "Checkpoints (v2): 12." in out_6k.text
            assert "Memorization (v1): 4 flagged" in out_6k.text
            assert "Memorization (v2): 9 flagged" in out_6k.text
            assert "v1 · step 3000" in out_6k.text and "v2 · step 3000" in out_6k.text
            assert "v1 step 3000 p7:" in out_6k.text and "v2 step 3000 p7:" in out_6k.text
            for pidx in range(8):
                assert out_6k.text.count(f"Prompt p{pidx}:") == 1, pidx

            # 2. At TOOL_RESULT_MIN_CHARS (1,500 chars): both runs' core summaries still survive.
            out_1500 = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs",
                {"run_id": ids[1], "other_run_id": ids[0]}, ALL_ON, max_chars=TOOL_RESULT_MIN_CHARS,
            )
            assert not out_1500.error
            assert out_1500.chars <= TOOL_RESULT_MIN_CHARS
            for must_have in (
                "Comparing training runs v1",
                "Loss summary (v1): min 0.14",
                "Loss summary (v2): min 0.11",
                "Checkpoints (v1): 12.",
                "Checkpoints (v2): 12.",
                "Memorization (v1): 4 flagged",
                "Memorization (v2): 9 flagged",
            ):
                assert must_have in out_1500.text, (must_have, out_1500.text)

    run(scenario())


# --- Finding 3: real tool output -> multi-run & unchecked digests -----------------


def test_finding3_digest_built_from_real_compare_output(tmp_path):
    """`format_tool_digest` fed real `compare_training_runs` output must show both runs'
    checkpoint counts and memorization counts, with explicit `unchecked` when unrun."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cmp-digest")
            t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc).replace(tzinfo=None)
            async with env.Session() as db:
                r_zero = TrainingRun(
                    dataset_id=ds["id"], name="v1_zero", trainer="aitoolkit", status="completed",
                    memorization_checked_at=t0, memorization_threshold=0.92, memorization_flagged_count=0,
                    memorization_corpus_source="live", memorization_corpus_count=4, memorization_corpus_embedded=4,
                )
                r_seven = TrainingRun(
                    dataset_id=ds["id"], name="v2_seven", trainer="aitoolkit", status="completed",
                    memorization_checked_at=t0, memorization_threshold=0.92, memorization_flagged_count=7,
                    memorization_corpus_source="live", memorization_corpus_count=4, memorization_corpus_embedded=4,
                )
                r_un1 = TrainingRun(
                    dataset_id=ds["id"], name="v3_unchecked", trainer="generic", status="completed",
                )
                r_un2 = TrainingRun(
                    dataset_id=ds["id"], name="v4_unchecked", trainer="generic", status="completed",
                )
                db.add_all([r_zero, r_seven, r_un1, r_un2])
                await db.flush()
                for st in (250, 500, 750, 1000):
                    db.add(TrainingCheckpoint(run_id=r_zero.id, step=st))
                db.add(TrainingCheckpoint(run_id=r_seven.id, step=500))
                for st in (100, 200):
                    db.add(TrainingCheckpoint(run_id=r_un1.id, step=st))
                db.add(TrainingCheckpoint(run_id=r_un2.id, step=100))
                chat = Chat(dataset_id=ds["id"])
                db.add(chat)
                await db.commit()
                chat_id = chat.id
                ids = (r_zero.id, r_seven.id, r_un1.id, r_un2.id)

            cases = [
                ({"run_id": ids[1], "other_run_id": ids[0]}, "compare_training_runs (2 runs, checkpoints 4 -> 1, flagged 0 -> 7)"),
                ({"run_id": ids[2], "other_run_id": ids[1]}, "compare_training_runs (2 runs, checkpoints 1 -> 2, flagged 7 -> unchecked)"),
                ({"run_id": ids[1], "other_run_id": ids[2]}, "compare_training_runs (2 runs, checkpoints 2 -> 1, flagged unchecked -> 7)"),
                ({"run_id": ids[3], "other_run_id": ids[2]}, "compare_training_runs (2 runs, checkpoints 2 -> 1, memorization unchecked)"),
                ({"run_id": ids[1]}, "compare_training_runs (1 run, 1 checkpoint, 7 flagged)"),
                ({"run_id": ids[2]}, "compare_training_runs (1 run, 2 checkpoints, memorization unchecked)"),
            ]
            for args, expected in cases:
                out = await _run_capped(env, ds["id"], chat_id, "compare_training_runs", args, ALL_ON)
                assert not out.error
                digest = analyst_context.format_tool_digest([
                    ChatToolCall(name="compare_training_runs", arguments=json.dumps(args), status="ok", result_text=out.text)
                ])
                assert digest == f"[Tools used: {expected}]", (args, digest)

    run(scenario())


# --- Finding 4: contact sheet placeholders on missing / corrupt files ------------


def _decode_sheet_image(part: dict) -> PilImage.Image:
    raw = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
    return PilImage.open(io.BytesIO(raw))


def _quadrant_rgb(im: PilImage.Image, col: int, row: int) -> tuple[int, int, int]:
    """Sample a pixel safely inside the image region (below header strip) of quadrant (col, row)."""
    w, h = im.size
    x = int(w * (0.25 if col == 0 else 0.75))
    y = int(h * (0.32 if row == 0 else 0.82))
    px = im.getpixel((x, y))
    return int(px[0]), int(px[1]), int(px[2])


def test_finding4_contact_sheet_missing_corrupt_and_all_unreadable(tmp_path):
    """Missing or corrupt A1 must draw an Unavailable placeholder in A1 so B1/A2/B2
    stay in their original grid cells, and all-unreadable skips the sheet cleanly."""
    colours = [
        (220, 30, 30),   # A1: red
        (30, 210, 30),   # B1: green
        (30, 30, 220),   # A2: blue
        (220, 220, 30),  # B2: yellow
    ]

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sheet-holes")
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                ds_folder = Path(ds_row.folder_path)
                run_row = TrainingRun(dataset_id=ds["id"], name="r", trainer="generic", status="completed")
                db.add(run_row)
                await db.flush()
                sdir = ensure_run_samples_dir(ds_folder, run_row.id)
                sample_ids: list[str] = []
                sample_paths: list[Path] = []
                for idx, (step, rgb) in enumerate(zip((250, 500, 750, 1000), colours)):
                    ck = TrainingCheckpoint(run_id=run_row.id, step=step)
                    db.add(ck)
                    await db.flush()
                    fname = f"step_{step:09d}_000.png"
                    p = sdir / fname
                    # Use effect_noise + solid tint on first file so truncation triggers a real PIL decode error.
                    p.write_bytes(png_bytes(rgb, (160, 160)))
                    s = TrainingSample(
                        run_id=run_row.id, checkpoint_id=ck.id, step=step, prompt_index=0,
                        rel_path=f".training_runs/{run_row.id}/samples/{fname}",
                        source_filename=fname, width=160, height=160,
                    )
                    db.add(s)
                    await db.flush()
                    sample_ids.append(s.id)
                    sample_paths.append(p)
                await db.commit()

                class _FakeProv:
                    max_image_px = 512

                items = [
                    SampleImageItem(label=f"step {step} p0", sample_id=sid, sheet_group="sheet_1")
                    for step, sid in zip((250, 500, 750, 1000), sample_ids)
                ]

                # Case A: missing A1 file.
                saved_a1 = sample_paths[0].read_bytes()
                sample_paths[0].unlink()
                parts_m, count_m = await analyst_images.materialize_training_samples(db, ds_row, items, _FakeProv())
                assert count_m == 1
                texts_m = [p["text"] for p in parts_m if p.get("type") == "text"]
                assert "(sample step 250 p0 could not be read)" in texts_m
                assert any(
                    "Contact sheet (A1=step 250 p0 [unreadable], B1=step 500 p0, A2=step 750 p0, B2=step 1000 p0):" == t
                    for t in texts_m
                ), texts_m
                img_part_m = next(p for p in parts_m if p.get("type") == "image_url")
                with _decode_sheet_image(img_part_m) as im:
                    r_a1, g_a1, b_a1 = _quadrant_rgb(im, 0, 0)
                    r_b1, g_b1, b_b1 = _quadrant_rgb(im, 1, 0)
                    r_a2, g_a2, b_a2 = _quadrant_rgb(im, 0, 1)
                    # A1 must NOT be green (B1 did not shift left); A1 is dark placeholder.
                    assert max(r_a1, g_a1, b_a1) < 120 or abs(g_a1 - r_a1) < 30, (r_a1, g_a1, b_a1)
                    # B1 must remain vivid green; A2 must remain vivid blue.
                    assert g_b1 > r_b1 + 80 and g_b1 > b_b1 + 80, (r_b1, g_b1, b_b1)
                    assert b_a2 > r_a2 + 80 and b_a2 > g_a2 + 80, (r_a2, g_a2, b_a2)

                # Case B: corrupt/truncated PNG in A1 (triggers retry path in materialize_training_samples).
                noise_buf = io.BytesIO()
                PilImage.effect_noise((256, 256), 90).save(noise_buf, format="PNG")
                raw_noise = noise_buf.getvalue()
                sample_paths[0].write_bytes(raw_noise[: len(raw_noise) // 2])
                parts_c, count_c = await analyst_images.materialize_training_samples(db, ds_row, items, _FakeProv())
                assert count_c == 1
                texts_c = [p["text"] for p in parts_c if p.get("type") == "text"]
                assert "(sample step 250 p0 could not be read)" in texts_c
                assert any(
                    "Contact sheet (A1=step 250 p0 [unreadable], B1=step 500 p0, A2=step 750 p0, B2=step 1000 p0):" == t
                    for t in texts_c
                ), texts_c
                img_part_c = next(p for p in parts_c if p.get("type") == "image_url")
                with _decode_sheet_image(img_part_c) as im:
                    r_b1, g_b1, b_b1 = _quadrant_rgb(im, 1, 0)
                    assert g_b1 > r_b1 + 80 and g_b1 > b_b1 + 80, (r_b1, g_b1, b_b1)

                # Case C: all 4 files missing -> 0 encoded images, 4 notices.
                sample_paths[0].write_bytes(saved_a1)
                for p in sample_paths:
                    p.unlink()
                parts_all, count_all = await analyst_images.materialize_training_samples(db, ds_row, items, _FakeProv())
                assert count_all == 0
                assert not any(p.get("type") == "image_url" for p in parts_all)
                notices = [p["text"] for p in parts_all if p.get("type") == "text" and "could not be read" in p["text"]]
                assert len(notices) == 4

    run(scenario())


# --- Sheets & allowance: multiple sheets, leftover 5th, held-back samples --------


def test_view_training_samples_multi_sheet_leftover_and_held_back(tmp_path):
    """Verify multi-sheet packing, a leftover 5th sample becoming standalone, and
    samples held back when the remaining image allowance is smaller than the page."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sheet-budget")
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                ds_folder = Path(ds_row.folder_path)
                run_row = TrainingRun(dataset_id=ds["id"], name="r", trainer="generic", status="completed")
                db.add(run_row)
                await db.flush()
                sdir = ensure_run_samples_dir(ds_folder, run_row.id)
                for i in range(10):
                    step = (i + 1) * 100
                    ck = TrainingCheckpoint(run_id=run_row.id, step=step)
                    db.add(ck)
                    await db.flush()
                    fname = f"step_{step:09d}_000.png"
                    (sdir / fname).write_bytes(png_bytes((20 * i, 120, 200 - 15 * i), (128, 128)))
                    db.add(TrainingSample(
                        run_id=run_row.id, checkpoint_id=ck.id, step=step, prompt_index=0,
                        rel_path=f".training_runs/{run_row.id}/samples/{fname}",
                        source_filename=fname, width=128, height=128,
                    ))
                chat = Chat(dataset_id=ds["id"])
                db.add(chat)
                await db.commit()
                chat_id, run_id = chat.id, run_row.id

            # 1. 5 samples in sheet_2x2 with images_left=2: 1 four-cell sheet + 1 standalone 5th sample.
            out5 = await _run_capped(
                env, ds["id"], chat_id, "view_training_samples",
                {"run_id": run_id, "batch_mode": "sheet_2x2", "limit": 5},
                ALL_ON, vision=True, images_left=2, max_images=8,
            )
            assert not out5.error
            assert len(out5.sample_images) == 5
            assert [s.sheet_group for s in out5.sample_images] == ["sheet_1", "sheet_1", "sheet_1", "sheet_1", None]

            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])

                class _FakeProv:
                    max_image_px = 256

                parts5, enc5 = await analyst_images.materialize_training_samples(db, ds_row, out5.sample_images, _FakeProv())
            assert enc5 == 2
            assert len([p for p in parts5 if p.get("type") == "image_url"]) == 2

            # 2. 10 samples requested in sheet_2x2 with images_left=2: 2 sheets (8 samples) shown, 2 held back.
            out10 = await _run_capped(
                env, ds["id"], chat_id, "view_training_samples",
                {"run_id": run_id, "batch_mode": "sheet_2x2", "limit": 10},
                ALL_ON, vision=True, images_left=2, max_images=8,
            )
            assert not out10.error
            assert len(out10.sample_images) == 8
            assert [s.sheet_group for s in out10.sample_images] == ["sheet_1"] * 4 + ["sheet_2"] * 4
            assert "2 more on this page omitted" in out10.text
            assert "Sheet 1 (2×2):" in out10.text and "Sheet 2 (2×2):" in out10.text

    run(scenario())


# --- Pre-v1.11.0 review: Findings 6, 7, 8, 9A, 9B, and 32 (analyst) -------------


def test_finding6_numeric_strings_and_omitted_diff_count(tmp_path):
    """Numeric strings ('1e-4', '768,768', '1024x1024') parse into `numbers` before text
    classification, and omitted unrecognized text diffs report how many differ without
    leaking keys or values."""
    assert _parse_numeric_string("1e-4") == 1e-4
    assert _parse_numeric_string("5e-5") == 5e-5
    assert _parse_numeric_string("42") == 42
    assert _parse_numeric_string("-3.5") == -3.5
    assert _parse_numeric_string("768,768") == [768, 768]
    assert _parse_numeric_string("1024x1024") == [1024, 1024]
    assert _parse_numeric_string("1024X1024") == [1024, 1024]
    assert _parse_numeric_string("1024×1024") == [1024, 1024]
    assert _parse_numeric_string("512, 768, 1024") == [512, 768, 1024]
    for bad in ("", "inf", "-inf", "nan", "1e400", "512,768x1024", "768,", "1024x", "2026-12-30", "10_char", "AdamW8bit"):
        assert _parse_numeric_string(bad) is None, bad

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f6-numstr")
            async with env.Session() as db:
                r1 = TrainingRun(
                    dataset_id=ds["id"], name="v1", trainer="generic", status="completed",
                    parsed_hyperparams_json={
                        "learning_rate": "1e-4",
                        "resolution": "768,768",
                        "buckets": ["512x512", "768x768"],
                        "custom_setting_a": "VAL_A_ONE",
                        "custom_config_file": "C:/host1/same.toml",
                    },
                )
                r2 = TrainingRun(
                    dataset_id=ds["id"], name="v2", trainer="generic", status="completed",
                    parsed_hyperparams_json={
                        "learning_rate": "5e-5",
                        "resolution": "1024x1024",
                        "buckets": ["512x512", "1024x1024"],
                        "custom_setting_a": "VAL_A_TWO",
                        "custom_config_file": "D:/host2/same.toml",
                    },
                )
                r3 = TrainingRun(
                    dataset_id=ds["id"], name="v3", trainer="generic", status="completed",
                    parsed_hyperparams_json={
                        "learning_rate": 5e-5,
                        "resolution": [1024, 1024],
                        "buckets": [[512, 512], [1024, 1024]],
                        "custom_setting_a": "VAL_A_TWO",
                        "custom_config_file": "E:/host3/same.toml",
                    },
                )
                chat = Chat(dataset_id=ds["id"])
                db.add_all([r1, r2, r3, chat])
                await db.commit()
                chat_id, id1, id2, id3 = chat.id, r1.id, r2.id, r3.id

            only_num = _privacy({"numbers"})
            # Single-run shows numeric strings under Numbers-only.
            single = await _run_capped(env, ds["id"], chat_id, "compare_training_runs", {"run_id": id1}, only_num)
            assert not single.error
            assert "learning_rate=0.0001" in single.text
            assert "resolution=[768, 768]" in single.text
            assert "buckets=[[512, 512], [768, 768]]" in single.text
            assert "2 unrecognized text settings omitted for privacy." in single.text

            # Diff v1 -> v2: all 3 numeric-string params diff, and 1 of 2 omitted differs.
            diff12 = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs", {"run_id": id2, "other_run_id": id1}, ALL_ON,
            )
            assert not diff12.error
            assert "Hyperparams diff (v1 -> v2): 3 changed, 0 unchanged." in diff12.text
            assert "learning_rate: 0.0001 -> 5e-05" in diff12.text
            assert "resolution: [768, 768] -> [1024, 1024]" in diff12.text
            assert "2 unrecognized text settings omitted for privacy (1 differ between runs)." in diff12.text
            for leaked in ("custom_setting_a", "custom_config_file", "VAL_A_ONE", "VAL_A_TWO", "same.toml"):
                assert leaked not in diff12.text

            # Diff v2 -> v3: string vs native numeric values match; omitted settings identical.
            diff23 = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs", {"run_id": id3, "other_run_id": id2}, ALL_ON,
            )
            assert not diff23.error
            assert "Hyperparams diff (v1 -> v2): 0 changed, 3 unchanged." in diff23.text
            assert "2 unrecognized text settings omitted for privacy (none differ between runs)." in diff23.text

    run(scenario())


def test_finding7_compare_snapshot_hint_order_matches_diff_direction(tmp_path):
    """Following the `compare_snapshot(...)` hint emitted by `compare_training_runs`
    must report additions in the same v1 -> v2 direction as the run diff."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            ds = await env.create_dataset("f7-snap")
            for i in range(2):
                await upload_image(env, ds["id"], name=f"a{i}.png", data=png_bytes((20 * i, 10, 10)))

            async def _snap(name: str) -> str:
                r = await env.client.post(f"{API}/datasets/{ds['id']}/versions", json={"name": name, "description": ""})
                assert r.status_code in (200, 201, 202), r.text
                if "job_id" in r.json():
                    assert (await wait_for_job(env, r.json()["job_id"], timeout=60))["status"] == "completed"
                vers = (await env.client.get(f"{API}/datasets/{ds['id']}/versions")).json()
                vers = vers["items"] if isinstance(vers, dict) else vers
                return next(v["id"] for v in vers if v["name"] == name)

            s1 = await _snap("S1")
            for i in range(3):
                await upload_image(env, ds["id"], name=f"b{i}.png", data=png_bytes((10, 40 * i, 10)))
            s2 = await _snap("S2")

            async with env.Session() as db:
                r1 = TrainingRun(
                    dataset_id=ds["id"], name="v1", trainer="generic", status="completed",
                    version_id=s1, dataset_summary_json={"numbers": {"source": "version", "image_count": 2}},
                )
                r2 = TrainingRun(
                    dataset_id=ds["id"], name="v2", trainer="generic", status="completed",
                    version_id=s2, dataset_summary_json={"numbers": {"source": "version", "image_count": 5}},
                )
                chat = Chat(dataset_id=ds["id"])
                db.add_all([r1, r2, chat])
                await db.commit()
                chat_id, id1, id2 = chat.id, r1.id, r2.id

            cmp_out = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs", {"run_id": id2, "other_run_id": id1}, ALL_ON,
            )
            assert not cmp_out.error
            assert "images 2 -> 5 (+3)" in cmp_out.text
            m = re.search(r"compare_snapshot\(version_id='([^']+)', other_version_id='([^']+)'\)", cmp_out.text)
            assert m is not None, cmp_out.text
            assert m.group(1) == s1 and m.group(2) == s2

            snap_out = await _run_capped(
                env, ds["id"], chat_id, "compare_snapshot",
                {"version_id": m.group(1), "other_version_id": m.group(2)}, ALL_ON,
            )
            assert not snap_out.error
            assert "3 images added, 0 removed" in snap_out.text

    run(scenario())


def test_finding8_unchecked_samples_after_sync_reported_in_both_tools(tmp_path):
    """Checked runs with newly synced unchecked samples (`nn_cosine IS NULL`) must report
    the unchecked count in both `list_training_runs` and `compare_training_runs` while
    preserving `_DIGEST_TR_MEM_RE` matching."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f8-unchecked")
            t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
            async with env.Session() as db:
                r_many = TrainingRun(
                    dataset_id=ds["id"], name="synced_3", trainer="generic", status="running",
                    memorization_checked_at=t0, memorization_threshold=0.92,
                    memorization_flagged_count=0, memorization_corpus_source="live",
                    memorization_corpus_count=5, memorization_corpus_embedded=5,
                    created_at=t0, updated_at=t0,
                )
                r_one = TrainingRun(
                    dataset_id=ds["id"], name="synced_1", trainer="generic", status="running",
                    memorization_checked_at=t0, memorization_threshold=0.92,
                    memorization_flagged_count=0, memorization_corpus_source="live",
                    memorization_corpus_count=5, memorization_corpus_embedded=5,
                    created_at=t0 + timedelta(minutes=1), updated_at=t0 + timedelta(minutes=1),
                )
                db.add_all([r_many, r_one])
                await db.flush()
                ck1 = TrainingCheckpoint(run_id=r_many.id, step=500)
                ck2 = TrainingCheckpoint(run_id=r_one.id, step=500)
                db.add_all([ck1, ck2])
                await db.flush()
                # 2 checked + 3 unchecked on r_many
                for idx in range(2):
                    db.add(TrainingSample(
                        run_id=r_many.id, checkpoint_id=ck1.id, step=500, prompt_index=idx,
                        rel_path=f".training_runs/{r_many.id}/samples/c{idx}.png",
                        source_filename=f"c{idx}.png", nn_cosine=0.72, nn_flagged=False,
                    ))
                for idx in range(3):
                    db.add(TrainingSample(
                        run_id=r_many.id, checkpoint_id=ck1.id, step=500, prompt_index=idx + 2,
                        rel_path=f".training_runs/{r_many.id}/samples/u{idx}.png",
                        source_filename=f"u{idx}.png", nn_cosine=None, nn_flagged=False,
                    ))
                # 1 unchecked on r_one
                db.add(TrainingSample(
                    run_id=r_one.id, checkpoint_id=ck2.id, step=500, prompt_index=0,
                    rel_path=f".training_runs/{r_one.id}/samples/u0.png",
                    source_filename="u0.png", nn_cosine=None, nn_flagged=False,
                ))
                chat = Chat(dataset_id=ds["id"])
                db.add(chat)
                await db.commit()
                chat_id, id_many, id_one = chat.id, r_many.id, r_one.id

            listed = await _run_capped(env, ds["id"], chat_id, "list_training_runs", {}, ALL_ON)
            assert not listed.error
            assert "memorization 0 flagged (thr 0.92, live; 3 samples not checked since the last Sync)" in listed.text
            assert "memorization 0 flagged (thr 0.92, live; 1 sample not checked since the last Sync)" in listed.text

            cmp_out = await _run_capped(env, ds["id"], chat_id, "compare_training_runs", {"run_id": id_many}, ALL_ON)
            assert not cmp_out.error
            assert "; 3 samples not checked since the last Sync)." in cmp_out.text
            cmp_one = await _run_capped(env, ds["id"], chat_id, "compare_training_runs", {"run_id": id_one}, ALL_ON)
            assert not cmp_one.error
            assert "; 1 sample not checked since the last Sync)." in cmp_one.text
            digest = analyst_context.format_tool_digest([
                ChatToolCall(name="compare_training_runs", arguments="{}", status="ok", result_text=cmp_out.text),
            ])
            assert digest == "[Tools used: compare_training_runs (1 run, 1 checkpoint, 0 flagged)]", digest

    run(scenario())


def test_finding9a_flat_kohya_config_packs_priority_and_preserves_notes_checkpoints_curve(tmp_path):
    """A 190-key flat Kohya config must keep notes, loss curve, checkpoints, top samples,
    and priority training params inside the default 6,000-char cap."""
    flat_cfg: dict = {f"z_extra_flag_{i:03d}": i for i in range(180)}
    flat_cfg.update({
        "learning_rate": "1e-4",
        "unet_lr": "5e-5",
        "text_encoder_lr": "1e-5",
        "network_dim": 32,
        "network_alpha": 16,
        "max_train_steps": 3000,
        "train_batch_size": 2,
        "gradient_accumulation_steps": 4,
        "max_resolution": "1024,1024",
        "optimizer_type": "AdamW8bit",
    })

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f9a-kohya")
            t0 = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
            async with env.Session() as db:
                r = TrainingRun(
                    dataset_id=ds["id"], name="kohya_190", trainer="generic", status="completed",
                    notes="Keep eye on step 1500 skin texture",
                    parsed_hyperparams_json=flat_cfg,
                    loss_summary_json={"min_loss": 0.11, "min_loss_step": 2500, "final_loss": 0.12, "total_steps": 12},
                    loss_curve_json=[{"step": s * 250, "loss": round(0.4 - 0.02 * s, 3)} for s in range(1, 13)],
                    memorization_checked_at=t0, memorization_threshold=0.92, memorization_flagged_count=1,
                    memorization_corpus_source="live", memorization_corpus_count=4, memorization_corpus_embedded=4,
                )
                db.add(r)
                await db.flush()
                for s in (500, 1000, 1500, 2000, 2500, 3000):
                    ck = TrainingCheckpoint(run_id=r.id, step=s, loss_mean=0.2, lr=5e-5)
                    db.add(ck)
                    await db.flush()
                    if s == 3000:
                        db.add(TrainingSample(
                            run_id=r.id, checkpoint_id=ck.id, step=s, prompt_index=0,
                            rel_path=f".training_runs/{r.id}/samples/s3000.png",
                            source_filename="s3000.png", nn_cosine=0.95, nn_flagged=True,
                        ))
                chat = Chat(dataset_id=ds["id"])
                db.add(chat)
                await db.commit()
                chat_id, run_id = chat.id, r.id

            out_6k = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs",
                {"run_id": run_id, "include_checkpoints": True, "include_loss_curve": True},
                ALL_ON, max_chars=6000,
            )
            assert not out_6k.error
            for must_have in (
                "Keep eye on step 1500 skin texture",
                "Loss curve (",
                "Flagged by step (",
                "step 500, loss 0.2",
                "step 3000, loss 0.2",
                "step 3000 p0: cos 0.9500 [FLAGGED]",
                "learning_rate=0.0001",
                "unet_lr=5e-05",
                "text_encoder_lr=1e-05",
                "network_dim=32",
                "max_resolution=[1024, 1024]",
            ):
                assert must_have in out_6k.text, (must_have, out_6k.text)

            # Notes, loss curve, and checkpoints appear BEFORE hyperparams; priority keys precede tail.
            hp_idx = out_6k.text.index("Hyperparams: learning_rate=0.0001")
            assert out_6k.text.index("Keep eye on step 1500") < hp_idx
            assert out_6k.text.index("Loss curve (") < hp_idx
            assert out_6k.text.index("step 3000, loss 0.2") < hp_idx
            assert hp_idx < out_6k.text.index("z_extra_flag_000=0")
            # Flat keys are packed onto wrapped lines, not 190 separate `Hyperparams (key):` items.
            assert "Hyperparams (z_extra_flag_000):" not in out_6k.text

    run(scenario())


def test_finding9b_list_training_runs_offset_and_whole_run_budget_packing(tmp_path):
    """20 training runs page cleanly via `offset` with zero mid-run cuts, accurate range
    headers, valid range digest, and clean out-of-range offset error."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f9b-paging")
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)
            expected_ids_newest_first: list[str] = []
            async with env.Session() as db:
                for i in range(20):
                    r = TrainingRun(
                        dataset_id=ds["id"],
                        name=f"LoRA Experiment Run {i + 1:02d}",
                        trainer="aitoolkit",
                        status="completed",
                        base_model="black-forest-labs/FLUX.1-dev",
                        base_model_arch="flux",
                        notes=f"Detailed experiment notes for run {i + 1:02d} checking convergence and lighting quality.",
                        loss_summary_json={"min_loss": 0.15, "min_loss_step": 800, "final_loss": 0.18, "total_steps": 50},
                        created_at=t0 + timedelta(hours=i),
                        updated_at=t0 + timedelta(hours=i),
                    )
                    db.add(r)
                    await db.flush()
                    expected_ids_newest_first.append(r.id)
                expected_ids_newest_first.reverse()
                chat = Chat(dataset_id=ds["id"])
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            seen_ids: list[str] = []
            offset = 0
            pages = 0
            while True:
                pages += 1
                out = await _run_capped(
                    env, ds["id"], chat_id, "list_training_runs",
                    {"limit": 50, "offset": offset}, ALL_ON, max_chars=3000,
                )
                assert not out.error, (offset, out.text)
                assert out.cut == 0, (offset, out.cut, out.text)
                assert "more items not shown" not in out.text

                m_hdr = re.search(r"Showing (\d+)–(\d+) of 20 training runs, newest first", out.text)
                assert m_hdr is not None, out.text
                start, end = int(m_hdr.group(1)), int(m_hdr.group(2))
                assert start == offset + 1
                page_count = end - start + 1

                digest = analyst_context.format_tool_digest([
                    ChatToolCall(name="list_training_runs", arguments="{}", status="ok", result_text=out.text),
                ])
                assert digest == f"[Tools used: list_training_runs ({page_count} of 20 runs)]", digest

                page_ids = re.findall(r"id ([0-9a-f-]{36})", out.text)
                assert len(page_ids) == page_count
                seen_ids.extend(page_ids)

                m_next = re.search(r"Next: offset=(\d+)\.", out.text)
                if m_next:
                    assert "(capped to fit the 3,000-char tool result limit)" in out.text
                    offset = int(m_next.group(1))
                    assert offset == end
                else:
                    assert "End of list." in out.text
                    assert end == 20
                    break

            assert pages >= 2
            assert seen_ids == expected_ids_newest_first

            # Offset past end returns clean error.
            past = await _run_capped(
                env, ds["id"], chat_id, "list_training_runs", {"offset": 20}, ALL_ON,
            )
            assert past.error and "valid offsets: 0–19" in past.text

    run(scenario())


def test_finding32_analyst_diff_train_scheduler_grad_accum_and_lrs(tmp_path):
    """Two runs differing in `train.lr_scheduler`, `train.gradient_accumulation_steps`,
    `train.unet_lr` (string '1e-4'), and `train.text_encoder_lr` diff cleanly under Numbers-only."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f32-train-keys")
            async with env.Session() as db:
                r1 = TrainingRun(
                    dataset_id=ds["id"], name="run1", trainer="aitoolkit", status="completed",
                    parsed_hyperparams_json={
                        "train": {
                            "lr_scheduler": "constant",
                            "gradient_accumulation_steps": 1,
                            "unet_lr": "1e-4",
                            "text_encoder_lr": 5e-5,
                        },
                    },
                )
                r2 = TrainingRun(
                    dataset_id=ds["id"], name="run2", trainer="aitoolkit", status="completed",
                    parsed_hyperparams_json={
                        "train": {
                            "lr_scheduler": "cosine",
                            "gradient_accumulation_steps": 4,
                            "unet_lr": 5e-5,
                            "text_encoder_lr": "1e-5",
                        },
                    },
                )
                chat = Chat(dataset_id=ds["id"])
                db.add_all([r1, r2, chat])
                await db.commit()
                chat_id, id1, id2 = chat.id, r1.id, r2.id

            out = await _run_capped(
                env, ds["id"], chat_id, "compare_training_runs",
                {"run_id": id2, "other_run_id": id1}, _privacy({"numbers"}),
            )
            assert not out.error
            assert out.categories == ["numbers"]
            assert "Hyperparams diff (v1 -> v2): 4 changed, 0 unchanged." in out.text
            assert "train.lr_scheduler: constant -› cosine" in out.text
            assert "train.gradient_accumulation_steps: 1 -> 4" in out.text
            assert "train.unet_lr: 0.0001 -> 5e-05" in out.text
            assert "train.text_encoder_lr: 5e-05 -> 1e-05" in out.text
            assert "omitted for privacy" not in out.text

    run(scenario())
