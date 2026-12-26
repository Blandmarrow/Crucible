"""Unit tests for M13 Phase 1 offline measurement harness (`backend/scripts/attribute_trials.py`).

Pure Python + NumPy + Pillow: zero torch, zero network, safe for CI.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from backend.scripts import attribute_trials as at


# ── Two-point vision_probe classifier ──────────────────────────────────────────


@pytest.mark.parametrize(
    "tok_512,tok_hi,px_hi,expected_regime,expected_rec",
    [
        # Measured regimes from docs/dev/analyst/trial-runs.md (2026-12-25):
        (1089, 1089, 1024, "flat_cost", "contact_sheet"),     # Gemini 2.5 Flash
        (1089, 1089, 2048, "flat_cost", "contact_sheet"),     # Gemini 2.5 Flash @ 2048
        (258, 291, 1024, "low_ceiling", "1x1"),               # Qwen 4 35B-A3B (Strata)
        (125, 260, 1024, "low_ceiling", "1x1"),               # Gemma 4 12B QAT (llama.cpp)
        (259, 1027, 1024, "area_scaled", "multi_part"),       # Qwen 3.8 27B (llama.cpp)
        (259, 2119, 2048, "area_scaled", "multi_part"),       # Qwen 3.8 27B @ 2048
        (258, 1026, 1024, "area_scaled", "multi_part"),       # Qwen 3.8 Flash (Strata)
    ],
)
def test_classify_vision_regime_matches_measured_models(
    tok_512, tok_hi, px_hi, expected_regime, expected_rec,
):
    res = at.classify_vision_regime(tok_512, tok_hi, px_hi)
    assert res.regime == expected_regime
    assert res.recommended == expected_rec


# ── Aspect bucketing & contact sheets ──────────────────────────────────────────


def test_pack_batches_groups_by_aspect_for_sheets():
    items = [
        {"id": "l1", "width": 1920, "height": 1080},
        {"id": "p1", "width": 768, "height": 1344},
        {"id": "l2", "width": 1600, "height": 900},
        {"id": "s1", "width": 1024, "height": 1024},
        {"id": "p2", "width": 800, "height": 1200},
    ]
    grouped = at.pack_batches(items, 2, group_by_aspect=True)
    # Landscape (2), square (1), portrait (2) — never mixed in the same sheet.
    assert [[it["id"] for it in b] for b in grouped] == [["l1", "l2"], ["s1"], ["p1", "p2"]]

    flat = at.pack_batches(items, 2, group_by_aspect=False)
    assert [[it["id"] for it in b] for b in flat] == [["l1", "p1"], ["l2", "s1"], ["p2"]]


def _make_img(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> str:
    im = Image.new("RGB", size, color)
    im.save(path, format="PNG")
    im.close()
    return str(path)


def test_contact_sheet_header_is_outside_image_pixels_and_preserves_aspect(tmp_path: Path):
    paths = [
        _make_img(tmp_path / f"w{i}.png", (640, 360), (40 * i + 20, 80, 140))
        for i in range(4)
    ]
    out_jpg = tmp_path / "sheet.jpg"
    url, labels, meta = at.build_contact_sheet(paths, 2, 2, sheet_px=1024, save_path=out_jpg)
    assert url.startswith("data:image/jpeg;base64,")
    assert labels == ["A1", "B1", "A2", "B2"]
    assert out_jpg.is_file()
    # Aspect ratio of 16:9 widescreen cells is preserved (cell_w > cell_h), not square-cropped.
    assert meta["cell_w"] > meta["cell_h"] * 1.5
    assert max(meta["sheet_w"], meta["sheet_h"]) <= 1028
    # Every cell's header sits strictly above its image pixels (zero overlap).
    for lbl in labels:
        box = meta["cell_boxes"][lbl]
        assert box["header_y1"] <= box["img_y0"]
        assert box["img_y1"] > box["img_y0"]


def test_contact_sheet_partial_tail_labels_only_active_cells(tmp_path: Path):
    paths = [_make_img(tmp_path / f"s{i}.png", (300, 300), (100, 120, 140)) for i in range(2)]
    _, labels, meta = at.build_contact_sheet(paths, 2, 2, sheet_px=512)
    assert labels == ["A1", "B1"]
    assert set(meta["cell_boxes"]) == {"A1", "B1"}


# ── JSON schema & response parser ──────────────────────────────────────────────


def test_build_json_schema_is_strict_and_plain():
    schema = at.build_json_schema(at.DEFAULT_RUBRIC, ["A1", "B1"], include_uncertain=True)
    assert schema["type"] == "json_schema"
    root = schema["json_schema"]["schema"]
    assert root["required"] == ["A1", "B1"]
    assert root["additionalProperties"] is False
    a1 = root["properties"]["A1"]
    assert a1["additionalProperties"] is False
    assert "uncertain" in a1["required"]
    assert a1["properties"]["subject_type"]["enum"] == ["character", "group", "scenery", "prop", "other"]
    assert a1["properties"]["scene_tags"]["type"] == "array"


def test_parse_structured_response_strips_thinking_and_fences():
    raw = (
        "<think>Looking at A1 it is a character closeup at eye level outdoors.</think>\n"
        "```json\n"
        '{"a1": {"subject_type": "Character", "camera_distance": "closeup", '
        '"camera_angle": "eye_level", "scene_tags": ["outdoors", "outdoors"]}, '
        '"B1": {"subject_type": "scenery", "camera_distance": "wide", '
        '"camera_angle": "high_angle", "scene_tags": []}}\n'
        "```"
    )
    res = at.parse_structured_response(raw, at.DEFAULT_RUBRIC, ["A1", "B1"])
    assert res["valid"] is True
    assert res["cells"]["A1"]["subject_type"] == "character"
    assert res["cells"]["A1"]["scene_tags"] == ["outdoors"]
    assert res["cells"]["B1"]["subject_type"] == "scenery"
    assert at.detect_thought(raw, None) is True


def test_parse_rejects_positional_array_and_unclosed_thinking():
    arr = '[{"subject_type": "character", "camera_distance": "closeup", "camera_angle": "eye_level", "scene_tags": []}]'
    res = at.parse_structured_response(arr, at.DEFAULT_RUBRIC, ["A1"])
    assert res["valid"] is False
    assert res["error"] == "positional_array"

    unclosed = '<think>still reasoning {"A1": {"subject_type": "character"}}'
    res2 = at.parse_structured_response(unclosed, at.DEFAULT_RUBRIC, ["A1"])
    assert res2["valid"] is False
    assert res2["error"] == "unclosed_thinking"


def test_parse_tracks_oov_and_partial_sheet_missing_keys():
    raw = json.dumps({
        "A1": {
            "subject_type": "dragon",  # out-of-vocab!
            "camera_distance": "closeup",
            "camera_angle": "eye_level",
            "scene_tags": [],
        },
        "B1": {
            "subject_type": "prop",
            "camera_distance": "closeup",
            "camera_angle": "eye_level",
            "scene_tags": ["indoors"],
        },
        # A2 intentionally missing
    })
    res = at.parse_structured_response(raw, at.DEFAULT_RUBRIC, ["A1", "B1", "A2"])
    assert res["valid"] is False
    assert res["missing_keys"] == ["A2"]
    assert "subject_type" in res["oov_fields"]
    assert "B1" in res["cells"]
    assert "A1" in res["cell_errors"]
    assert "A2" in res["cell_errors"]


def test_detect_thinking_suppression():
    prompt_run = {
        "batches": {
            f"b{i}": {"thought_detected": True, "tokens_out": 420}
            for i in range(10)
        }
    }
    suppressed_run = {
        "batches": {
            f"b{i}": {"thought_detected": False, "tokens_out": 55}
            for i in range(10)
        }
    }
    healthy_run = {
        "batches": {
            f"b{i}": {"thought_detected": True, "tokens_out": 390}
            for i in range(10)
        }
    }
    assert at.detect_thinking_suppression(prompt_run, suppressed_run)["suppressed"] is True
    assert at.detect_thinking_suppression(prompt_run, healthy_run)["suppressed"] is False


# ── Stratified sampling & read-only DB round trip ──────────────────────────────


def test_sample_stratified_nested_and_deterministic():
    rng = np.random.default_rng(42)
    rows = []
    for i in range(60):
        vec = rng.normal(size=768).astype(np.float16).tobytes()
        rows.append({
            "id": f"img_{i:03d}",
            "width": 1920,
            "height": 1080,
            "clip_embedding": vec,
            "source_video_id": None,
            "quality_flags": {"is_blurry": True} if i < 12 else {},
            "blur_score": 10.0 if i < 12 else 80.0,
            "aesthetic_score": 4.0 if i < 12 else 6.0,
        })
    s1, f1, o1 = at.sample_stratified(rows, n_smoke=15, n_full=40, smoke_outliers=4, seed=7)
    s2, f2, o2 = at.sample_stratified(rows, n_smoke=15, n_full=40, smoke_outliers=4, seed=7)
    assert (s1, f1, o1) == (s2, f2, o2)
    assert len(s1) == 15
    assert len(f1) == 40
    assert set(s1).issubset(set(f1))
    # At least `smoke_outliers` worst outlier candidates are seeded into smoke,
    # and planted outliers are strictly disjoint from smoke.
    assert {f"img_{i:03d}" for i in range(4)}.issubset(set(s1))
    assert set(o1).isdisjoint(set(s1))


def test_cmd_sample_and_label_end_to_end_readonly(tmp_path: Path):
    db_path = tmp_path / "test.db"
    work = tmp_path / "work"
    img_dir = tmp_path / "imgs"
    img_dir.mkdir()

    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE datasets (id TEXT PRIMARY KEY, name TEXT)")
    con.execute(
        "CREATE TABLE images (id TEXT PRIMARY KEY, dataset_id TEXT, filename TEXT, "
        "file_path TEXT, width INT, height INT, clip_embedding BLOB, source_video_id TEXT, "
        "quality_flags TEXT, blur_score REAL, aesthetic_score REAL)"
    )
    con.execute("INSERT INTO datasets VALUES ('ds1', 'demo')")
    for i in range(12):
        p = _make_img(img_dir / f"f{i:02d}.png", (320, 180), (20 * i, 60, 120))
        con.execute(
            "INSERT INTO images VALUES (?, 'ds1', ?, ?, 320, 180, NULL, NULL, '{}', 60.0, 5.5)",
            (f"id_{i:02d}", f"f{i:02d}.png", p),
        )
    con.commit()
    con.close()

    at.main(["sample", "--db", str(db_path), "--dataset", "demo", "--work", str(work), "--smoke", "6", "--full", "10"])
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["smoke_ids"]) == 6
    assert len(manifest["full_ids"]) == 10
    assert (work / "rubric.json").is_file()
    assert (work / "sheets" / "preview_sheet_2x2.jpg").is_file()
    assert (work / "sheets" / "preview_sheet_3x3.jpg").is_file()

    at.main(["label", "--work", str(work)])
    html_text = (work / "label.html").read_text(encoding="utf-8")
    assert "M13 Phase 1 Smoke Labeling" in html_text
    assert len(list((work / "thumbs").glob("*.jpg"))) == 6


# ── Stress builders, consensus, cascade, audit & report ────────────────────────


def test_permutation_batches_are_strict_derangements_and_score():
    ids = [f"i{n}" for n in range(16)]
    pairs = at.build_permutation_batches(ids, batch_size=4, count=6, seed=5)
    assert len(pairs) == 6
    for pair in pairs:
        assert sorted(pair["order_a"]) == sorted(pair["order_b"])
        assert all(a != b for a, b in zip(pair["order_a"], pair["order_b"]))

    item_ok = {"subject_type": "character", "camera_distance": "closeup", "camera_angle": "eye_level", "scene_tags": []}
    item_flip = {**item_ok, "camera_angle": "high_angle"}
    run_data = {
        "batches": {
            "p_a": {"kind": "perm_a", "pair_id": "p0", "cell_to_id": {"A1": "i0"}, "parsed": {"cells": {"A1": item_ok}}},
            "p_b": {"kind": "perm_b", "pair_id": "p0", "cell_to_id": {"B1": "i0"}, "parsed": {"cells": {"B1": item_flip}}},
        }
    }
    res = at.compute_permutation_agreement(run_data, at.DEFAULT_RUBRIC)
    assert res["n_comparisons"] == 4
    assert res["agreement"] == pytest.approx(0.75)


def test_contagion_builder_and_scoring():
    truth = {f"c{i}": {"subject_type": "character"} for i in range(10)}
    truth.update({f"s{i}": {"subject_type": "scenery"} for i in range(6)})
    sheets = at.build_contagion_batches(truth, "subject_type", batch_size=4, count=8, seed=3)
    assert len(sheets) == 8
    for sh in sheets:
        assert len(sh["image_ids"]) == 4
        assert sh["image_ids"][sh["minority_slot"]] == sh["minority_id"]
        assert sh["minority_class"] != sh["majority_class"]

    run_data = {
        "batches": {
            "sh0": {
                "kind": "contagion",
                "axis": "subject_type",
                "majority_class": "character",
                "minority_class": "scenery",
                "minority_id": "s0",
                "cell_to_id": {"A1": "s0"},
                "parsed": {"cells": {"A1": {"subject_type": "character"}}},  # flipped!
            },
            "sh1": {
                "kind": "contagion",
                "axis": "subject_type",
                "majority_class": "character",
                "minority_class": "scenery",
                "minority_id": "s1",
                "cell_to_id": {"A1": "s1"},
                "parsed": {"cells": {"A1": {"subject_type": "scenery"}}},    # held!
            },
        }
    }
    base = {"s0": {"subject_type": "scenery"}, "s1": {"subject_type": "scenery"}}
    res = at.compute_contagion_rate(run_data, baseline_1x1=base)
    assert res["n"] == 2
    assert res["flipped_to_majority_rate"] == pytest.approx(0.5)
    assert res["contagion_delta"] == pytest.approx(0.5)


def test_consensus_cascade_audit_and_report_rendering():
    good = {"subject_type": "character", "camera_distance": "closeup", "camera_angle": "eye_level", "scene_tags": ["outdoors"]}
    wrong = {**good, "subject_type": "prop", "uncertain": True}

    run_a = {"meta": {"slug": "a"}, "batches": {"b0": {"kind": "main", "cell_to_id": {"_single": "i1"}, "parsed": {"cells": {"_single": good}}}}}
    run_b = {"meta": {"slug": "b"}, "batches": {"b0": {"kind": "main", "cell_to_id": {"_single": "i1"}, "parsed": {"cells": {"_single": good}}}}}
    gold = {"i1": {**good, "verified": True, "audit_verdict": "keep"}}

    cons = at.build_consensus(run_a, run_b, at.DEFAULT_RUBRIC, gold_truth=gold)
    assert cons["n_silver"] == 1
    assert cons["calibration_on_gold"]["overall_f1"] == pytest.approx(1.0)

    sim = at.simulate_cascade({"i1": wrong}, {"i1": good}, gold, at.DEFAULT_RUBRIC, ["i1"])
    assert sim["n_escalated"] == 1
    assert sim["cascade_f1"] == pytest.approx(1.0)
    assert sim["cascade_f1"] > sim["base_f1"]

    audit_res = at.score_visual_audit(
        {"d1": {"verdict": "drop"}, "d2": {"verdict": "drop"}, "k1": {"verdict": "keep"}, "k2": {"verdict": "keep"}},
        {"d1": "drop", "d2": "drop", "k1": "keep", "k2": "keep"},
    )
    assert audit_res["pass"] is True
    assert audit_res["outlier_recall"] == pytest.approx(1.0)
    assert audit_res["false_drop_rate"] == pytest.approx(0.0)

    manifest = {"dataset": "demo", "n_dataset_total": 10, "smoke_ids": ["i1"], "full_ids": ["i1"], "planted_outlier_ids": []}
    md = at.render_report(manifest, at.DEFAULT_RUBRIC, [], [], gold, cons)
    assert "M13 Phase 1 Measurement Report" in md
    assert "Macro-F1 = **1.000**" in md


def test_resume_refuses_mismatched_fingerprint(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    manifest = {
        "dataset": "demo",
        "smoke_ids": ["i1"],
        "full_ids": ["i1"],
        "images": {"i1": {"id": "i1", "file_path": "x.png", "width": 100, "height": 100, "aspect_bucket": "square"}},
    }
    prov = {"name": "local", "base_url": "http://localhost:1234/v1", "api_key": "", "model": "m1", "max_image_px": 1024}
    slug = "local_m1_smoke_attributes_1x1_px512_t-off_f-prompt_c1"
    (work / f"run-{slug}.json").write_text(json.dumps({"fingerprint": "deadbeef", "meta": {}, "batches": {}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="fingerprint mismatch"):
        import asyncio
        asyncio.run(
            at._execute_arm(
                work=work,
                manifest=manifest,
                rubric=at.DEFAULT_RUBRIC,
                stress=None,
                prov=prov,
                split="smoke",
                arm="1x1",
                task="attributes",
                thinking="off",
                response_format="prompt",
                concurrency=1,
                cell_px=512,
                sheet_px=1024,
                multi_n=4,
                max_tokens=2048,
                pause=0.0,
                include_uncertain=False,
            )
        )


# ── Regression tests from Phase 1 code review ──────────────────────────────────


def test_scrub_error_text_redacts_key_query_and_bearer():
    msg = "401 for https://api.example/v1?key=AIzaSecret12345 with Authorization: Bearer sk-live-9999 and my-secret-token"
    cleaned = at.scrub_error_text(msg, "my-secret-token")
    assert "AIzaSecret12345" not in cleaned
    assert "sk-live-9999" not in cleaned
    assert "my-secret-token" not in cleaned
    assert "[redacted]" in cleaned


def test_classify_vision_regime_boundary_and_unmeasured():
    r_zero = at.classify_vision_regime(0, 0, 1024)
    assert r_zero.regime == "unmeasured"
    assert r_zero.recommended == "1x1"

    r_single = at.classify_vision_regime(1000, 1000, 512)
    assert r_single.regime == "single_point"
    assert r_single.recommended == "1x1"


def test_extract_json_object_rejects_trailing_array_and_handles_preamble_braces():
    obj, err = at.extract_json_object('[{"subject_type": "character"}]\nDone!')
    assert obj is None
    assert err == "positional_array"

    raw = 'Note {not json}: here is the result: {"A1": {"verdict": "keep", "reason": "sharp"}} thanks'
    obj2, err2 = at.extract_json_object(raw)
    assert err2 is None
    assert obj2 == {"A1": {"verdict": "keep", "reason": "sharp"}}


def test_detect_thought_ignores_empty_think_block():
    assert at.detect_thought("<think>\n  \n</think>{\"a\": 1}", None) is False
    assert at.detect_thought("<think>hmm</think>{\"a\": 1}", None) is True
    assert at.detect_thought("{\"a\": 1}", "real reasoning") is True


def test_visual_audit_prompt_schema_and_parser():
    sys_p, user_p = at.build_prompt(at.DEFAULT_RUBRIC, ["A1", "B1"], task="visual_audit", arm="sheet_2x2")
    assert "Dataset goal:" in user_p and '"A1"' in user_p
    assert "JSON" in sys_p
    schema = at.build_json_schema(at.DEFAULT_RUBRIC, ["A1", "B1"], task="visual_audit")
    assert schema["json_schema"]["schema"]["properties"]["A1"]["properties"]["verdict"]["enum"] == list(at.AUDIT_VERDICTS)

    raw = json.dumps({"A1": {"verdict": "keep", "reason": "sharp"}, "B1": {"verdict": "drop", "reason": "blur"}})
    parsed = at.parse_structured_response(raw, at.DEFAULT_RUBRIC, ["A1", "B1"], task="visual_audit")
    assert parsed["valid"] is True
    assert parsed["cells"]["A1"]["verdict"] == "keep"
    assert parsed["cells"]["B1"]["verdict"] == "drop"


def test_compute_contagion_rate_partial_baseline_uses_n_base():
    run_data = {
        "batches": {
            "sh0": {
                "kind": "contagion", "axis": "subject_type",
                "majority_class": "character", "minority_class": "scenery", "minority_id": "s0",
                "cell_to_id": {"A1": "s0"},
                "parsed": {"cells": {"A1": {"subject_type": "character"}}},
            },
            "sh1": {
                "kind": "contagion", "axis": "subject_type",
                "majority_class": "character", "minority_class": "scenery", "minority_id": "s1",
                "cell_to_id": {"A1": "s1"},
                "parsed": {"cells": {"A1": {"subject_type": "character"}}},
            },
        }
    }
    # Baseline only covers s0 (and gets it wrong); s1 is absent from baseline.
    res = at.compute_contagion_rate(run_data, baseline_1x1={"s0": {"subject_type": "character"}})
    assert res["n"] == 2
    assert res["n_base"] == 1
    assert res["baseline_error_rate"] == pytest.approx(1.0)
    assert res["contagion_delta"] == pytest.approx(0.0)


def test_simulate_cascade_retains_uncertain_when_missing_from_fallback_and_scopes_ids():
    good = {"subject_type": "character", "camera_distance": "closeup", "camera_angle": "eye_level", "scene_tags": []}
    unc = {**good, "uncertain": True}
    # Extra ID i2 outside target_ids must not skew base_f1 vs cascade_f1.
    wrong = {**good, "subject_type": "prop"}
    truth = {"i1": good, "i2": good}
    sim = at.simulate_cascade({"i1": unc, "i2": wrong}, {}, truth, at.DEFAULT_RUBRIC, ["i1"])
    assert sim["n_escalated"] == 0
    assert sim["base_f1"] == pytest.approx(1.0)
    assert sim["cascade_f1"] == pytest.approx(1.0)


def test_run_telemetry_excludes_error_batches_from_token_denominators():
    rd = {
        "meta": {"wall_total_s": 10.0},
        "batches": {
            "b0": {"n_images": 4, "tokens_in": 400, "tokens_out": 80, "wall_s": 2.0, "parsed": {"valid": True, "cell_errors": {}}},
            "b1": {"n_images": 4, "tokens_in": None, "tokens_out": None, "wall_s": None, "parsed": {"valid": False, "cell_errors": {}}, "error": "429"},
        },
    }
    tel = at._run_telemetry(rd)
    assert tel["tok_in_per_img"] == pytest.approx(100.0)
    assert tel["tok_out_per_img"] == pytest.approx(20.0)


def test_render_report_prefers_thinking_off_c1_baseline_over_thinking_on_and_c2():
    good = {"subject_type": "character", "camera_distance": "closeup", "camera_angle": "eye_level", "scene_tags": []}
    bad = {**good, "subject_type": "prop"}
    gold = {"i1": {**good, "verified": True, "audit_verdict": "keep"}}

    def _mk(arm, thinking, conc, pred, inc_unc=False):
        return {
            "meta": {
                "provider": "P", "model": "M", "split": "smoke", "task": "attributes",
                "arm": arm, "thinking": thinking, "response_format": "prompt",
                "concurrency": conc, "include_uncertain": inc_unc, "wall_total_s": 1.0,
            },
            "batches": {
                "b0": {
                    "kind": "main", "n_images": 1, "tokens_in": 100, "tokens_out": 20, "wall_s": 1.0,
                    "thought_detected": thinking == "on", "cell_to_id": {"_single": "i1"},
                    "parsed": {"valid": True, "cells": {"_single": pred}, "cell_errors": {}},
                }
            },
        }

    # Put t=off c=1 (good -> F1=1.0) BEFORE t=on c=1 (bad -> F1<1.0) and t=off c=2 (bad).
    # sheet_2x2 (t=off, good) must compare against t=off c=1 (+0.000), not t=on or c=2!
    runs = [
        _mk("1x1", "off", 1, good, inc_unc=True),
        _mk("1x1", "off", 2, bad),
        _mk("1x1", "on", 1, bad),
        _mk("sheet_2x2", "off", 1, good, inc_unc=True),
    ]
    manifest = {"dataset": "demo", "n_dataset_total": 1, "smoke_ids": ["i1"], "full_ids": ["i1"], "planted_outlier_ids": []}
    md = at.render_report(manifest, at.DEFAULT_RUBRIC, runs, [], gold, None)
    assert "1.000 (+0.000)" in md


def test_render_label_html_escapes_script_and_axis_display_name():
    manifest = {
        "dataset": "ds</script><!--",
        "smoke_ids": ["i1"],
        "images": {"i1": {"id": "i1", "filename": "a.png", "width": 10, "height": 10}},
    }
    rubric = {
        "audit_goal": "goal",
        "axes": [{"key": "ax", "display_name": "<img src=x onerror=alert(1)>", "kind": "single", "values": [{"key": "v1", "desc": "d"}]}],
    }
    out = at.render_label_html(manifest, rubric, {"i1": "thumbs/i1.jpg"}, {})
    assert "</script><!--" not in out
    assert "\\u003c/script>" in out
    assert "h.innerHTML" not in out

