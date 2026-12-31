"""Edge-case and regression tests for training importers, loss parser, sidecar, and sanitizer."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from backend.services.training.importers import (
    AIToolkitImporter,
    GenericFolderImporter,
)
from backend.services.training.loss_parser import (
    checkpoint_loss_stats,
    downsample_loss_curve,
    parse_aitoolkit_loss_db,
    parse_loss_csv,
)
from backend.services.training.sanitize import (
    MAX_SANITIZE_DEPTH,
    sanitize_hyperparams,
    to_json_safe,
)
from backend.services.training.sidecar import (
    EXPORT_SIDECAR_FILENAME,
    _read_valid_sidecar,
    is_sidecar_newer_than_run,
    probe_crucible_sidecar,
)


def _minimal_aitk_config(*, name: str = "ext_run", steps: int | None = 4000) -> dict:
    train_block: dict = {"lr": 1e-4, "optimizer": "adamw8bit", "batch_size": 1}
    if steps is not None:
        train_block["steps"] = steps
    return {
        "job": "extension",
        "config": {
            "name": name,
            "process": [
                {
                    "model": {"name_or_path": "org/base-model", "arch": "flux"},
                    "train": train_block,
                    "sample": {"samples": [{"prompt": "a cat"}]},
                }
            ],
        },
    }


def _write_loss_db_raw(db_path: Path, rows: list[tuple[int, str, float | None]]) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE steps (step INTEGER PRIMARY KEY, wall_time REAL NOT NULL)")
        con.execute(
            "CREATE TABLE metric_keys ("
            "key TEXT PRIMARY KEY, first_seen_step INTEGER, last_seen_step INTEGER)"
        )
        con.execute(
            "CREATE TABLE metrics ("
            "step INTEGER NOT NULL, key TEXT NOT NULL, value_real REAL, value_text TEXT, "
            "PRIMARY KEY (step, key))"
        )
        seen_steps: set[int] = set()
        seen_keys: dict[str, tuple[int, int]] = {}
        for step, key, val in rows:
            if step not in seen_steps:
                con.execute("INSERT INTO steps (step, wall_time) VALUES (?, ?)", (step, float(step)))
                seen_steps.add(step)
            con.execute(
                "INSERT INTO metrics (step, key, value_real, value_text) VALUES (?, ?, ?, NULL)",
                (step, key, val),
            )
            lo, hi = seen_keys.get(key, (step, step))
            seen_keys[key] = (min(lo, step), max(hi, step))
        for key, (lo, hi) in seen_keys.items():
            con.execute(
                "INSERT INTO metric_keys (key, first_seen_step, last_seen_step) VALUES (?, ?, ?)",
                (key, lo, hi),
            )
        con.commit()
    finally:
        con.close()


# ── Config and CSV validation hardening ──────────────────────────────────────


def test_generic_config_validation_extensions_errors_and_non_mapping(tmp_path: Path):
    """Generic config loader accepts only .yaml/.yml/.json, omits parser excerpts,
    and discards raw_config_text when the parsed root is not a mapping."""
    run_dir = tmp_path / "gen_cfg_val"
    run_dir.mkdir()
    (run_dir / "step_100.png").write_bytes(b"img")

    # Unsupported extension is refused.
    txt_cfg = run_dir / "notes.txt"
    txt_cfg.write_text("alpha: 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported config file extension"):
        GenericFolderImporter().parse_run(run_dir, config_path=txt_cfg)

    # Malformed YAML omits file content from error message.
    bad_yaml = run_dir / "bad.yaml"
    bad_yaml.write_text("marker_token_yaml: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError) as yaml_exc:
        GenericFolderImporter().parse_run(run_dir, config_path=bad_yaml)
    assert str(yaml_exc.value) == "Invalid YAML in bad.yaml"
    assert "marker_token_yaml" not in str(yaml_exc.value)

    # Malformed JSON omits file content from error message.
    bad_json = run_dir / "bad.json"
    bad_json.write_text('{"marker_token_json": }', encoding="utf-8")
    with pytest.raises(ValueError) as json_exc:
        GenericFolderImporter().parse_run(run_dir, config_path=bad_json)
    assert str(json_exc.value) == "Invalid JSON in bad.json"
    assert "marker_token_json" not in str(json_exc.value)

    # Non-mapping YAML scalar or JSON list discards raw_config_text.
    scalar_yaml = run_dir / "scalar.yml"
    scalar_yaml.write_text("plain_scalar_line\n", encoding="utf-8")
    parsed_scalar = GenericFolderImporter().parse_run(run_dir, config_path=scalar_yaml)
    assert parsed_scalar.parsed_hyperparams == {}
    assert parsed_scalar.raw_config_text is None
    assert any("did not parse to a mapping" in w for w in parsed_scalar.warnings)

    list_json = run_dir / "list.json"
    list_json.write_text("[1, 2, 3]", encoding="utf-8")
    parsed_list = GenericFolderImporter().parse_run(run_dir, config_path=list_json)
    assert parsed_list.parsed_hyperparams == {}
    assert parsed_list.raw_config_text is None


def test_aitoolkit_config_validation_omits_parser_details_and_requires_known_keys(tmp_path: Path):
    """AI-Toolkit config loader omits parser exception text and only keeps raw_config_text
    when a recognized top-level AI-Toolkit key is present."""
    # Malformed YAML + JSON omit line excerpts from warnings.
    bad_dir = tmp_path / "aitk_bad_cfg"
    bad_dir.mkdir()
    (bad_dir / "config.yaml").write_text("marker_yaml_err: [unclosed\n", encoding="utf-8")
    (bad_dir / ".job_config.json").write_text('{"marker_json_err": }', encoding="utf-8")
    parsed_bad = AIToolkitImporter().parse_run(bad_dir)
    assert parsed_bad.raw_config_text is None
    assert parsed_bad.config_loaded is False
    joined = "\n".join(parsed_bad.warnings)
    assert "marker_yaml_err" not in joined
    assert "marker_json_err" not in joined

    # Mapping without recognized AI-Toolkit keys does not retain raw_config_text.
    unrecognized_dir = tmp_path / "aitk_other_yaml"
    unrecognized_dir.mkdir()
    (unrecognized_dir / "config.yaml").write_text("foo: bar\nbaz: 123\n", encoding="utf-8")
    parsed_unrec = AIToolkitImporter().parse_run(unrecognized_dir)
    assert parsed_unrec.raw_config_text is None
    assert parsed_unrec.config_loaded is False

    # Mapping with recognized key (`meta`) retains raw_config_text.
    recognized_dir = tmp_path / "aitk_meta_only"
    recognized_dir.mkdir()
    (recognized_dir / "config.yaml").write_text("meta:\n  name: my_run\n", encoding="utf-8")
    parsed_rec = AIToolkitImporter().parse_run(recognized_dir)
    assert parsed_rec.raw_config_text is not None
    assert parsed_rec.name == "my_run"


def test_loss_csv_missing_columns_omits_header_cells():
    """Missing-column CSV error reports only required column names, not input header values."""
    with pytest.raises(ValueError) as exc_info:
        parse_loss_csv("col_alpha,col_beta\n1,2\n")
    msg = str(exc_info.value)
    assert "missing required column" in msg
    assert "Found:" not in msg
    assert "col_alpha" not in msg
    assert "col_beta" not in msg


# ── Finding 10: OneTrainer pattern + date/timestamp guards ───────────────────


def test_generic_onetrainer_and_date_timestamp_step_patterns(tmp_path: Path):
    run_dir = tmp_path / "onetrainer_run"
    run_dir.mkdir()

    # OneTrainer naming: must extract 250, 500, 750 (never year 2026).
    (run_dir / "2026-12-30_14-05-00-training-sample-250-1-0.jpg").write_bytes(b"a")
    (run_dir / "2026-12-30_14-05-00-training-sample-500-3-20.jpg").write_bytes(b"b")
    (run_dir / "2026-12-30_14-05-00-training-sample-750-5-2.png").write_bytes(b"c")

    # ISO dates and compact timestamps with no step number must be unmatched.
    (run_dir / "2026-12-30_preview.png").write_bytes(b"d")
    (run_dir / "2026_12_30_preview.png").write_bytes(b"e")
    (run_dir / "img_20261230.png").write_bytes(b"f")
    (run_dir / "img_20261230140500.png").write_bytes(b"g")
    (run_dir / "img_20261230_140500.png").write_bytes(b"h")

    # Zero-padded 6/8-digit step numbers and date + step still parse cleanly.
    (run_dir / "000600.png").write_bytes(b"i")
    (run_dir / "00001000.png").write_bytes(b"j")
    (run_dir / "2026-12-30_00900.png").write_bytes(b"k")

    parsed = GenericFolderImporter().parse_run(run_dir)
    assert [c.step for c in parsed.checkpoints] == [250, 500, 600, 750, 900, 1000]
    assert 2026 not in [c.step for c in parsed.checkpoints]
    assert set(parsed.unmatched_sample_filenames) == {
        "2026-12-30_preview.png",
        "2026_12_30_preview.png",
        "img_20261230.png",
        "img_20261230140500.png",
        "img_20261230_140500.png",
    }


# ── Finding 11 (Decision D): Kohya N_name concept subdir probing ─────────────


def test_sidecar_probe_kohya_concept_subdirs_and_ambiguity(tmp_path: Path):
    base = tmp_path / "kohya_exports"
    train_data = base / "train_data"
    c1 = train_data / "10_anime"
    c2 = train_data / "20_other"
    c1.mkdir(parents=True)
    c2.mkdir(parents=True)

    doc1 = {"schema_version": 1, "export_id": "exp-1", "dataset_id": "ds-1"}
    doc2 = {"schema_version": 1, "export_id": "exp-2", "dataset_id": "ds-2"}
    parent_doc = {"schema_version": 1, "export_id": "exp-parent", "dataset_id": "ds-p"}

    # Single valid concept sidecar (with empty sibling concept dir) resolves cleanly.
    (c1 / EXPORT_SIDECAR_FILENAME).write_text(json.dumps(doc1), encoding="utf-8")
    (base / EXPORT_SIDECAR_FILENAME).write_text(json.dumps(parent_doc), encoding="utf-8")
    found, probed = probe_crucible_sidecar(str(train_data))
    assert found is not None and found["export_id"] == "exp-1"
    assert probed == c1 / EXPORT_SIDECAR_FILENAME

    # Two valid concept sidecars are ambiguous -> returns (None, None), does NOT fall back to parent.
    (c2 / EXPORT_SIDECAR_FILENAME).write_text(json.dumps(doc2), encoding="utf-8")
    assert probe_crucible_sidecar(str(train_data)) == (None, None)

    # Direct sidecar in train_data itself takes precedence over child concept dirs.
    direct_doc = {"schema_version": 1, "export_id": "exp-direct", "dataset_id": "ds-d"}
    (train_data / EXPORT_SIDECAR_FILENAME).write_text(json.dumps(direct_doc), encoding="utf-8")
    found_direct, probed_direct = probe_crucible_sidecar(str(train_data))
    assert found_direct is not None and found_direct["export_id"] == "exp-direct"
    assert probed_direct == train_data / EXPORT_SIDECAR_FILENAME


# ── Finding 12: AI-Toolkit extended run & unnumbered final safetensors ───────


def test_aitoolkit_extended_run_does_not_fabricate_final_checkpoint_or_complete_early(tmp_path: Path):
    run_dir = tmp_path / "ext_run"
    samples_dir = run_dir / "samples"
    samples_dir.mkdir(parents=True)

    (run_dir / "config.yaml").write_text(yaml.safe_dump(_minimal_aitk_config(steps=4000)), encoding="utf-8")
    (run_dir / "ext_run_000002000.safetensors").write_bytes(b"ckpt2000")
    # Leftover unnumbered final file from earlier 2000-step finish.
    (run_dir / "ext_run.safetensors").write_bytes(b"old-final")
    (samples_dir / "1700000100__000002000_0.jpg").write_bytes(b"s2000")
    (samples_dir / "1700000200__000002500_0.jpg").write_bytes(b"s2500")

    parsed_mid = AIToolkitImporter().parse_run(run_dir)
    assert parsed_mid.status == "stopped"
    assert [(c.step, c.filename) for c in parsed_mid.checkpoints] == [
        (2000, "ext_run_000002000.safetensors"),
        (2500, None),
    ]

    # Once step 4000 is observed, status becomes completed and final file maps to 4000.
    (samples_dir / "1700000300__000004000_0.jpg").write_bytes(b"s4000")
    parsed_done = AIToolkitImporter().parse_run(run_dir)
    assert parsed_done.status == "completed"
    assert [(c.step, c.filename) for c in parsed_done.checkpoints] == [
        (2000, "ext_run_000002000.safetensors"),
        (2500, None),
        (4000, "ext_run.safetensors"),
    ]

    # Without target_steps, maps final file to max observed step when non-empty.
    no_target_dir = tmp_path / "no_target"
    (no_target_dir / "samples").mkdir(parents=True)
    (no_target_dir / "config.yaml").write_text(
        yaml.safe_dump(_minimal_aitk_config(name="no_target", steps=None)), encoding="utf-8"
    )
    (no_target_dir / "no_target.safetensors").write_bytes(b"final")
    (no_target_dir / "samples" / "1700000100__000000500_0.jpg").write_bytes(b"s500")
    parsed_nt = AIToolkitImporter().parse_run(no_target_dir)
    assert [(c.step, c.filename) for c in parsed_nt.checkpoints] == [(500, "no_target.safetensors")]

    # Final file alone with target_steps=4000 and zero observed steps stays stopped with 0 checkpoints.
    only_final_dir = tmp_path / "only_final"
    only_final_dir.mkdir()
    (only_final_dir / "config.yaml").write_text(
        yaml.safe_dump(_minimal_aitk_config(name="only_final", steps=4000)), encoding="utf-8"
    )
    (only_final_dir / "only_final.safetensors").write_bytes(b"final")
    parsed_of = AIToolkitImporter().parse_run(only_final_dir)
    assert parsed_of.status == "stopped"
    assert parsed_of.checkpoints == ()


# ── Findings 16 & 17: val/loss normalization + NaN/0.0 warnings ──────────────


def test_loss_parser_normalizes_val_slash_loss_in_db_and_csv(tmp_path: Path):
    db_path = tmp_path / "loss_log.db"
    _write_loss_db_raw(
        db_path,
        [
            (10, "loss/loss", 0.4),
            (10, "val/loss", 0.45),
            (20, "loss/loss", 0.3),
            (20, "val/loss", 0.35),
        ],
    )
    series_db = parse_aitoolkit_loss_db(db_path)
    assert series_db is not None
    assert series_db.metric_keys == ("loss/loss", "val_loss")
    assert series_db.points[0].extras == {"val_loss": pytest.approx(0.45)}
    curve = downsample_loss_curve(series_db.points)
    assert curve[0]["val_loss"] == pytest.approx(0.45)
    _, _, ckpt_metrics = checkpoint_loss_stats(series_db, step=20)
    assert ckpt_metrics == {"val_loss": pytest.approx(0.40)}

    # Deduplication when both val/loss and val_loss appear in CSV.
    csv_text = "step,loss,val/loss,val_loss\n10,0.4,0.48,0.46\n20,0.3,0.35,\n"
    series_csv = parse_loss_csv(csv_text)
    assert series_csv.metric_keys.count("val_loss") == 1
    assert series_csv.points[0].extras == {"val_loss": pytest.approx(0.46)}
    assert series_csv.points[1].extras == {"val_loss": pytest.approx(0.35)}


def test_loss_parser_warns_on_nonfinite_and_exact_zero_loss(tmp_path: Path):
    csv_text = (
        "step,loss\n"
        "10,0.5\n"
        "20,NaN\n"
        "30,inf\n"
        "40,0.0\n"
        "50,not_a_number\n"
    )
    series_csv = parse_loss_csv(csv_text)
    assert [p.step for p in series_csv.points] == [10, 40]
    assert any("Loss became NaN/non-finite at step 20 (2 step(s) skipped)" in w for w in series_csv.warnings)
    assert any("Loss reached exact 0.0 at step 40 (1 step(s))" in w for w in series_csv.warnings)
    assert any("Skipped 1 malformed or non-numeric CSV row(s)" in w for w in series_csv.warnings)

    db_path = tmp_path / "nan_zero.db"
    _write_loss_db_raw(
        db_path,
        [
            (100, "loss/loss", 0.3),
            (150, "loss/loss", None),
            (200, "loss/loss", 0.0),
        ],
    )
    series_db = parse_aitoolkit_loss_db(db_path)
    assert series_db is not None
    assert [p.step for p in series_db.points] == [100, 200]
    assert any("Loss became NaN/non-finite at step 150 (1 step(s) skipped)" in w for w in series_db.warnings)
    assert any("Loss reached exact 0.0 at step 200 (1 step(s))" in w for w in series_db.warnings)


# ── Findings 18, 19, 20, 23, 27, 32 ──────────────────────────────────────────


def test_generic_importer_falls_back_to_max_train_steps(tmp_path: Path):
    run_dir = tmp_path / "kohya_steps"
    run_dir.mkdir()
    (run_dir / "sample_step500.png").write_bytes(b"img")
    cfg = run_dir / "kohya.yaml"
    cfg.write_text("max_train_steps: 3000\n", encoding="utf-8")

    parsed_stopped = GenericFolderImporter().parse_run(run_dir, config_path=cfg)
    assert parsed_stopped.status_inferred is True
    assert parsed_stopped.status == "stopped"

    (run_dir / "sample_step3000.png").write_bytes(b"img2")
    parsed_done = GenericFolderImporter().parse_run(run_dir, config_path=cfg)
    assert parsed_done.status == "completed"


def test_csv_error_unicode_error_recursion_and_sanitize_guards(tmp_path: Path):
    # csv.Error (field exceeding csv.field_size_limit via unclosed quote) -> ValueError.
    oversized_quoted = 'step,loss\n1,"' + ("0" * (csv.field_size_limit() + 16))
    with pytest.raises(ValueError, match="Invalid CSV formatting"):
        parse_loss_csv(oversized_quoted)

    # Non-UTF-8 CSV file -> ValueError.
    bad_utf8 = tmp_path / "bad_utf8.csv"
    bad_utf8.write_bytes(b"step,loss\n10,\xff\xfe\n")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        parse_loss_csv(bad_utf8)

    # Explicit depth limit and cycle detection in sanitize.py.
    deep: dict = {}
    cur = deep
    for _ in range(MAX_SANITIZE_DEPTH + 2):
        nxt: dict = {}
        cur["a"] = nxt
        cur = nxt
    with pytest.raises(ValueError, match="maximum nesting depth"):
        sanitize_hyperparams(deep)
    with pytest.raises(ValueError, match="maximum nesting depth"):
        to_json_safe(deep)

    cyclic: dict = {}
    cyclic["self"] = cyclic
    with pytest.raises(ValueError, match="circular reference"):
        sanitize_hyperparams(cyclic)
    with pytest.raises(ValueError, match="circular reference"):
        to_json_safe(cyclic)

    # Shared non-cyclic DAG references are still permitted.
    shared = {"lr": 1e-4}
    assert sanitize_hyperparams({"a": shared, "b": shared}) == {"a": {"lr": 1e-4}, "b": {"lr": 1e-4}}

    # Deeply nested JSON config raises ValueError (maps to 400), never RecursionError.
    deep_json_dir = tmp_path / "deep_json"
    deep_json_dir.mkdir()
    deep_json = deep_json_dir / "deep.json"
    deep_json.write_text('{"a":' * 1200 + "1" + "}" * 1200, encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid JSON|maximum nesting depth"):
        GenericFolderImporter().parse_run(deep_json_dir, config_path=deep_json)

    # Deeply nested sidecar JSON is ignored gracefully (no RecursionError).
    deep_sidecar = tmp_path / EXPORT_SIDECAR_FILENAME
    deep_sidecar.write_text("[" * 1200 + "1" + "]" * 1200, encoding="utf-8")
    assert _read_valid_sidecar(deep_sidecar) is None


def test_sidecar_created_at_comparison_and_relative_unmatched_filenames(tmp_path: Path):
    base_dt = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    base_ns = int(base_dt.timestamp()) * 1_000_000_000

    assert is_sidecar_newer_than_run(None, base_ns) is False
    assert is_sidecar_newer_than_run(base_dt, None) is False
    assert is_sidecar_newer_than_run(base_dt + timedelta(milliseconds=30), base_ns) is False
    assert is_sidecar_newer_than_run(base_dt + timedelta(milliseconds=100), base_ns) is True

    # Generic nested relative POSIX source_filename + unmatched cap at 10.
    gen_dir = tmp_path / "nested_gen"
    (gen_dir / "p1").mkdir(parents=True)
    (gen_dir / "p2").mkdir(parents=True)
    (gen_dir / "p1" / "step_100.png").write_bytes(b"a")
    (gen_dir / "p2" / "step_100.png").write_bytes(b"b")
    for idx in range(12):
        (gen_dir / "p1" / f"unmatched_{idx:02d}.png").write_bytes(b"u")

    parsed = GenericFolderImporter().parse_run(gen_dir)
    assert parsed.earliest_file_mtime_ns is not None
    assert [s.source_filename for s in parsed.checkpoints[0].samples] == [
        "p1/step_100.png",
        "p2/step_100.png",
    ]
    assert len(parsed.unmatched_sample_filenames) == 10
    assert parsed.unmatched_sample_filenames[0] == "p1/unmatched_00.png"


def test_aitoolkit_train_keys_capture_scheduler_and_component_lrs(tmp_path: Path):
    run_dir = tmp_path / "aitk_train_keys"
    run_dir.mkdir()
    cfg = _minimal_aitk_config(name="aitk_train_keys", steps=1000)
    cfg["config"]["process"][0]["train"].update(
        {
            "lr_scheduler": "cosine",
            "lr_scheduler_params": {"num_warmup_steps": 100},
            "gradient_accumulation_steps": 4,
            "unet_lr": 5e-5,
            "text_encoder_lr": 1e-5,
        }
    )
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")

    parsed = AIToolkitImporter().parse_run(run_dir)
    train_hp = parsed.parsed_hyperparams["train"]
    assert train_hp["lr_scheduler"] == "cosine"
    assert train_hp["lr_scheduler_params"] == {"num_warmup_steps": 100}
    assert train_hp["gradient_accumulation_steps"] == 4
    assert train_hp["unet_lr"] == pytest.approx(5e-5)
    assert train_hp["text_encoder_lr"] == pytest.approx(1e-5)
    assert parsed.earliest_file_mtime_ns is not None


# ── Batch 0 Finding 2 & 3: Blank-primary rows, extra-only DB steps, uppercase CSV keys ──


def test_loss_csv_blank_primary_rows_merge_regardless_of_order_and_warn_unmatched():
    """Finding 2(a)-(b): blank-primary CSV rows carrying extras merge onto the same
    step's primary row in either order; unmatched blank-primary rows are omitted
    with 'N row(s) had no primary loss' instead of 'malformed'."""
    csv_text = (
        "step,loss,val_loss,grad_norm\n"
        # (a1) validation row BEFORE primary row for step 100
        "100,,0.42,\n"
        "100,0.50,,1.25\n"
        # (a2) primary row BEFORE validation row for step 200
        "200,0.35,,0.90\n"
        "200,,0.38,\n"
        # (b) two blank-primary rows with NO matching primary step
        "300,,0.31,\n"
        "400,,0.29,\n"
    )
    series = parse_loss_csv(csv_text)
    assert [p.step for p in series.points] == [100, 200]
    assert series.points[0].loss == pytest.approx(0.50)
    assert series.points[0].extras == {
        "val_loss": pytest.approx(0.42),
        "grad_norm": pytest.approx(1.25),
    }
    assert series.points[1].loss == pytest.approx(0.35)
    assert series.points[1].extras == {
        "val_loss": pytest.approx(0.38),
        "grad_norm": pytest.approx(0.90),
    }
    assert any("2 row(s) had no primary loss" in w for w in series.warnings)
    assert not any("malformed" in w.lower() for w in series.warnings)


def test_aitoolkit_loss_db_warns_for_extra_only_steps(tmp_path: Path):
    """Finding 2(c): parse_aitoolkit_loss_db emits 'N step(s) had no primary loss'
    when steps contain only auxiliary metrics and no primary loss."""
    db_path = tmp_path / "extra_only.db"
    _write_loss_db_raw(
        db_path,
        [
            (10, "loss/loss", 0.40),
            (10, "val_loss", 0.45),
            (20, "val_loss", 0.39),
            (30, "grad_norm", 1.15),
            (40, "loss/loss", 0.30),
        ],
    )
    series = parse_aitoolkit_loss_db(db_path)
    assert series is not None
    assert [p.step for p in series.points] == [10, 40]
    assert any("2 step(s) had no primary loss" in w for w in series.warnings)


def test_loss_csv_uppercase_extra_metric_keys():
    """Finding 2(d) / Finding 3: uppercase CSV extra metric headers (Val_Loss,
    Loss_Normal, Grad_Norm) are parsed and emitted onto points and curve dicts."""
    csv_text = (
        "Step,Loss,Val_Loss,Loss_Normal,Grad_Norm\n"
        "10,0.40,0.44,0.36,1.20\n"
        "20,0.30,0.33,0.27,0.85\n"
    )
    series = parse_loss_csv(csv_text)
    assert [p.step for p in series.points] == [10, 20]
    assert series.points[0].extras == {
        "Val_Loss": pytest.approx(0.44),
        "Loss_Normal": pytest.approx(0.36),
        "Grad_Norm": pytest.approx(1.20),
    }
    curve = downsample_loss_curve(series.points)
    assert curve[0]["Val_Loss"] == pytest.approx(0.44)
    assert curve[0]["Loss_Normal"] == pytest.approx(0.36)
    assert curve[0]["Grad_Norm"] == pytest.approx(1.20)

