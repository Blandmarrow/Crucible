"""Tests for M14 Phase 5a training importers, loss parser, and export sidecar (M14-01)."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path, PureWindowsPath

import pytest
import yaml

from backend.models.chat import ChatImageSet
from backend.models.dataset_export import DatasetExport
from backend.models.versioning import DatasetBranch, DatasetVersion
from backend.services.training.importers import (
    AIToolkitImporter,
    GenericFolderImporter,
    get_importer,
)
from backend.services.training.loss_parser import (
    _sqlite_ro_uri,
    checkpoint_loss_stats,
    downsample_loss_curve,
    parse_aitoolkit_loss_db,
    parse_loss_csv,
    summarize_loss_series,
)
from backend.services.training.sidecar import (
    EXPORT_SIDECAR_FILENAME,
    MAX_SIDECAR_BYTES,
    probe_crucible_sidecar,
    resolve_sidecar_link,
)
from backend.services.training.types import (
    MAX_CONFIG_BYTES,
    LossPoint,
    TrainerImporter,
)
from backend.tests.conftest import api_env, run
from backend.utils import regex_error

_REAL_AITK_RUN_ENV = os.environ.get("CRUCIBLE_TEST_AITK_RUN_DIR", "").strip()
_REAL_AITK_RUN = Path(_REAL_AITK_RUN_ENV) if _REAL_AITK_RUN_ENV else None


def _write_aitk_loss_db(
    db_path: Path,
    rows: list[tuple[int, float, float | None, dict[str, float] | None]],
    *,
    wal_mode: bool = True,
) -> None:
    """Create a realistic AI-Toolkit `loss_log.db` (optionally in WAL mode)."""
    con = sqlite3.connect(str(db_path))
    try:
        if wal_mode:
            con.execute("PRAGMA journal_mode=WAL")
        con.execute(
            "CREATE TABLE steps (step INTEGER PRIMARY KEY, wall_time REAL NOT NULL)"
        )
        con.execute(
            "CREATE TABLE metric_keys ("
            "key TEXT PRIMARY KEY, first_seen_step INTEGER, last_seen_step INTEGER)"
        )
        con.execute(
            "CREATE TABLE metrics ("
            "step INTEGER NOT NULL, key TEXT NOT NULL, value_real REAL, value_text TEXT, "
            "PRIMARY KEY (step, key), FOREIGN KEY (step) REFERENCES steps(step) ON DELETE CASCADE)"
        )
        seen_keys: dict[str, tuple[int, int]] = {}
        for step, loss, lr, extras in rows:
            con.execute("INSERT INTO steps (step, wall_time) VALUES (?, ?)", (step, float(step)))
            metrics: dict[str, float] = {"loss/loss": loss}
            if lr is not None:
                metrics["learning_rate"] = lr
            if extras:
                metrics.update(extras)
            for key, val in metrics.items():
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


def _sample_aitk_config(
    *,
    name: str = "anime_run",
    model_path: str = "circlestone-labs/Anima-Base-v1.0-Diffusers",
    dataset_folder: str = r"C:\fake_trainer\datasets/anime_set",
    steps: int = 1000,
    use_legacy_prompts: bool = False,
    walk_seed: bool = False,
) -> dict:
    sample_block: dict = {
        "sampler": "flowmatch",
        "sample_every": 200,
        "width": 1024,
        "height": 1024,
        "seed": 42,
        "walk_seed": walk_seed,
        "guidance_scale": 4.0,
        "sample_steps": 28,
        "neg": "blurry",
    }
    if use_legacy_prompts:
        sample_block["prompts"] = ["a red fox", "a blue bird"]
    else:
        sample_block["samples"] = [
            {"prompt": "a red fox"},
            {"prompt": "a blue bird", "seed": 999},
            {"prompt": "a green frog"},
        ]

    return {
        "job": "extension",
        "config": {
            "name": name,
            "process": [
                {
                    "type": "diffusion_trainer",
                    "training_folder": r"C:\fake_trainer\output",
                    "sqlite_db_path": r"C:\fake_trainer\trainer_db.db",
                    "trigger_word": "anmstyle",
                    "network": {
                        "type": "lora",
                        "linear": 32,
                        "linear_alpha": 32,
                        "conv": 16,
                        "conv_alpha": 16,
                    },
                    "datasets": [
                        {
                            "folder_path": dataset_folder,
                            "mask_path": r"C:\fake_trainer\datasets\masks",
                            "resolution": [1024, 1536],
                            "num_repeats": 2,
                            "caption_dropout_rate": 0.05,
                        }
                    ],
                    "train": {
                        "lr": 2e-5,
                        "optimizer": "adamw",
                        "steps": steps,
                        "batch_size": 1,
                        "gradient_accumulation": 2,
                        "noise_scheduler": "flowmatch",
                        "loss_type": "mse",
                        "dtype": "bf16",
                        "ema_config": {"use_ema": True, "ema_decay": 0.99},
                        "do_differential_guidance": True,
                        "blank_prompt_preservation": True,
                    },
                    "model": {
                        "name_or_path": model_path,
                        "arch": "anima",
                        "quantize": False,
                    },
                    "sample": sample_block,
                }
            ],
        },
        "meta": {"name": name, "version": "1.0"},
    }


def test_get_importer_and_protocol():
    aitk = get_importer("aitoolkit")
    gen = get_importer("generic")
    assert isinstance(aitk, AIToolkitImporter)
    assert isinstance(gen, GenericFolderImporter)
    assert isinstance(aitk, TrainerImporter)
    assert isinstance(gen, TrainerImporter)
    with pytest.raises(ValueError, match="Unsupported trainer"):
        get_importer("kohya")


def test_aitoolkit_synthetic_run_full_parse(tmp_path: Path):
    run_dir = tmp_path / "anime_run"
    samples_dir = run_dir / "samples"
    samples_dir.mkdir(parents=True)

    cfg = _sample_aitk_config(steps=400, walk_seed=True)
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")

    # Hidden dot-dirs and non-matching files must be skipped.
    (samples_dir / ".thumbs").mkdir()
    (samples_dir / ".thumbs" / "1790000000000__000000200_0.jpg").write_bytes(b"thumb")
    (samples_dir / ".tmp").mkdir()
    (samples_dir / ".tmp" / "1790000000000__000000200_0.jpg").write_bytes(b"tmp")
    (samples_dir / "notes.txt").write_text("ignore", encoding="utf-8")
    (samples_dir / "subdir").mkdir()

    # Step 0 baseline + step 200 (with resumed duplicate for prompt 0) + step 400.
    (samples_dir / "1700000000000__000000000_0.jpg").write_bytes(b"s0p0")
    (samples_dir / "1700000001000__000000200_0.jpg").write_bytes(b"old-run")
    (samples_dir / "1700000009999__000000200_0.PNG").write_bytes(b"resumed-run")
    (samples_dir / "1700000002000__000000200_1.webp").write_bytes(b"s200p1")
    (samples_dir / "1700000003000__000000200_2.jpeg").write_bytes(b"s200p2")
    (samples_dir / "1700000004000__000000400_0.jpg").write_bytes(b"s400p0")

    # Checkpoint safetensors in run root (step 200 + step 400).
    (run_dir / "anime_run_000000200.safetensors").write_bytes(b"ckpt200")
    (run_dir / "anime_run_000000400.safetensors").write_bytes(b"ckpt400")

    # WAL-mode loss_log.db with normal + preservation extra losses.
    loss_rows = [
        (
            step,
            0.5 - step * 0.001,
            2e-5,
            {"loss/normal": 0.45 - step * 0.0009, "loss/preservation": 0.05 - step * 0.0001},
        )
        for step in range(1, 401)
    ]
    _write_aitk_loss_db(run_dir / "loss_log.db", loss_rows, wal_mode=True)

    parsed = AIToolkitImporter().parse_run(run_dir)
    assert parsed.trainer == "aitoolkit"
    assert parsed.name == "anime_run"
    assert parsed.status == "completed"
    assert parsed.base_model == "circlestone-labs/Anima-Base-v1.0-Diffusers"
    assert parsed.base_model_arch == "anima"
    assert parsed.dataset_folders == (r"C:\fake_trainer\datasets/anime_set",)
    assert parsed.warnings == ()

    # Zero host paths anywhere in parsed_hyperparams.
    hp_blob = json.dumps(parsed.parsed_hyperparams)
    assert "C:\\" not in hp_blob
    assert "fake_trainer" not in hp_blob
    assert "training_folder" not in hp_blob
    assert "sqlite_db_path" not in hp_blob
    assert "folder_path" not in hp_blob
    assert "mask_path" not in hp_blob
    assert parsed.parsed_hyperparams["trigger_word"] == "anmstyle"
    assert parsed.parsed_hyperparams["network"]["linear"] == 32
    assert parsed.parsed_hyperparams["train"]["blank_prompt_preservation"] is True
    assert parsed.parsed_hyperparams["sample"]["prompts"] == [
        "a red fox",
        "a blue bird",
        "a green frog",
    ]

    # Checkpoints: step 0, step 200, step 400.
    assert [c.step for c in parsed.checkpoints] == [0, 200, 400]
    ckpt0, ckpt200, ckpt400 = parsed.checkpoints
    assert ckpt0.filename is None
    assert ckpt0.loss_mean is None
    assert ckpt200.filename == "anime_run_000000200.safetensors"
    assert ckpt200.lr == pytest.approx(2e-5)
    assert ckpt200.metrics_json is not None
    assert set(ckpt200.metrics_json.keys()) == {"loss/normal", "loss/preservation"}

    # Resumed-run tiebreak picks highest unix_ms (1700000009999) for (200, 0).
    assert len(ckpt200.samples) == 3
    s0, s1, s2 = ckpt200.samples
    assert s0.source_filename == "1700000009999__000000200_0.PNG"
    assert s0.timestamp_ms == 1700000009999
    assert s0.prompt_text == "a red fox"
    assert s0.seed == 42  # walk_seed=True -> 42 + 0
    assert s1.prompt_text == "a blue bird"
    assert s1.seed == 999  # per-sample seed override
    assert s2.prompt_text == "a green frog"
    assert s2.seed == 44  # walk_seed=True -> 42 + 2

    # Loss summary & downsampled curve.
    assert parsed.loss_summary is not None
    assert parsed.loss_summary["source"] == "aitoolkit_db"
    assert parsed.loss_summary["total_steps"] == 400
    assert parsed.loss_summary["min_loss_step"] == 400
    assert parsed.loss_curve is not None
    assert len(parsed.loss_curve) <= 160
    assert parsed.loss_curve[0]["step"] == 1
    assert parsed.loss_curve[-1]["step"] == 400
    assert "loss_normal" in parsed.loss_curve[0]
    assert "loss_preservation" in parsed.loss_curve[0]
    assert ckpt400.filename == "anime_run_000000400.safetensors"


def test_aitoolkit_job_config_fallback_legacy_prompts_and_host_path_stripping(tmp_path: Path):
    run_dir = tmp_path / "local_model_run"
    samples_dir = run_dir / "samples"
    samples_dir.mkdir(parents=True)

    # No config.yaml; falls back to .job_config.json with legacy sample.prompts + local model path.
    cfg = _sample_aitk_config(
        name="[name]",  # placeholder should fall back to folder name
        model_path=r"C:/fake_models/checkpoints/my_sdxl_base.safetensors",
        steps=2000,
        use_legacy_prompts=True,
        walk_seed=False,
    )
    (run_dir / ".job_config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (samples_dir / "1700000000000__000000200_0.jpg").write_bytes(b"img0")
    (samples_dir / "1700000000001__000000200_1.jpg").write_bytes(b"img1")

    parsed = AIToolkitImporter().parse_run(run_dir)
    assert parsed.name == "local_model_run"
    assert parsed.status == "stopped"  # 200 < 2000
    assert parsed.base_model == "my_sdxl_base.safetensors"
    assert parsed.parsed_hyperparams["model"]["name"] == "my_sdxl_base.safetensors"
    assert "fake_models" not in json.dumps(parsed.parsed_hyperparams)

    assert len(parsed.checkpoints) == 1
    samples = parsed.checkpoints[0].samples
    assert [s.prompt_text for s in samples] == ["a red fox", "a blue bird"]
    assert [s.seed for s in samples] == [42, 42]


def test_aitoolkit_config_size_cap(tmp_path: Path):
    run_dir = tmp_path / "oversized"
    run_dir.mkdir()
    (run_dir / "config.yaml").write_bytes(b"a" * (MAX_CONFIG_BYTES + 1))

    with pytest.raises(ValueError, match="exceeds maximum size"):
        AIToolkitImporter().parse_run(run_dir)


def test_loss_parser_corrupt_db_and_downsampling(tmp_path: Path):
    # Corrupt SQLite file returns graceful warning, never crashes.
    bad_db = tmp_path / "loss_log.db"
    bad_db.write_bytes(b"not a sqlite file at all")
    series = parse_aitoolkit_loss_db(bad_db)
    assert series is not None
    assert series.points == ()
    assert series.warnings

    # Missing file returns None.
    assert parse_aitoolkit_loss_db(tmp_path / "missing.db") is None

    # Downsampling preserves exact first/last steps and uses uniform interior buckets
    # with population loss_std (raw global-min step is NOT pinned into the curve,
    # while summarize_loss_series keeps the exact min_loss_step).
    pts = [
        LossPoint(step=i, loss=(0.01 if i == 317 else 0.5 + (i % 10) * 0.01), lr=1e-4)
        for i in range(1, 1001)
    ]
    curve = downsample_loss_curve(pts, max_points=50)
    assert len(curve) == 50
    assert curve[0]["step"] == 1
    assert curve[-1]["step"] == 1000
    assert "loss_std" not in curve[0]
    assert "loss_std" not in curve[-1]
    assert all("loss_std" in p and p["loss_std"] > 0 for p in curve[1:-1])
    steps = [p["step"] for p in curve]
    assert steps == sorted(steps)
    assert not any(p["step"] == 317 and p["loss"] == pytest.approx(0.01) for p in curve)

    # Checkpoint stats window.
    from backend.services.training.types import LossSeries

    s = LossSeries(source="csv", points=tuple(pts), metric_keys=("loss", "lr"))
    mean_loss, lr, extras = checkpoint_loss_stats(s, step=200, window=10)
    assert mean_loss is not None
    assert lr == pytest.approx(1e-4)
    assert extras is None
    assert checkpoint_loss_stats(s, step=0) == (None, None, None)

    summary = summarize_loss_series(s)
    assert summary["min_loss_step"] == 317
    assert summary["total_steps"] == 1000


def test_parse_loss_csv_aliases_and_errors(tmp_path: Path):
    csv_text = (
        "\ufeffStep, Train_Loss, Learning_Rate, Epoch, Val_Loss, Loss/Normal\n"
        "10, 0.40, 1e-4, 0.5, 0.45, 0.38\n"
        "20, 0.25, 8e-5, 1.0, 0.30, 0.22\n"
        "bad, 0.10, 8e-5, 1.1, 0.20, 0.10\n"
        "30, 0.20, 5e-5, 1.5, 0.28, 0.19\n"
    )
    series = parse_loss_csv(csv_text)
    assert series.source == "csv"
    assert len(series.points) == 3
    assert series.points[1].step == 20
    assert series.points[1].loss == pytest.approx(0.25)
    assert series.points[1].lr == pytest.approx(8e-5)
    assert series.points[1].epoch == pytest.approx(1.0)
    assert series.points[1].extras == {"Loss/Normal": pytest.approx(0.22), "Val_Loss": pytest.approx(0.30)}
    assert series.warnings  # 1 skipped malformed row

    # Missing required columns raises clear ValueError.
    with pytest.raises(ValueError, match="missing required column"):
        parse_loss_csv("iter,score\n1,0.5\n")

    # Size cap enforced before reading file.
    big_csv = tmp_path / "big.csv"
    big_csv.write_text("step,loss\n1,0.5\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds maximum allowed size"):
        parse_loss_csv(big_csv, max_bytes=5)


def test_generic_folder_importer_default_custom_config_and_csv(tmp_path: Path):
    run_dir = tmp_path / "kohya_run"
    samples_dir = run_dir / "samples"
    samples_dir.mkdir(parents=True)
    (samples_dir / ".hidden").mkdir()
    (samples_dir / ".hidden" / "step_00100.png").write_bytes(b"skip")

    (samples_dir / "step_00100_a.png").write_bytes(b"a")
    (samples_dir / "step_00100_b.jpg").write_bytes(b"b")
    (samples_dir / "1700000__000000200_0.webp").write_bytes(b"c")
    (samples_dir / "epoch2_00500.png").write_bytes(b"d")
    (samples_dir / "unmatched.png").write_bytes(b"e")
    (samples_dir / "readme.txt").write_text("not an image", encoding="utf-8")

    cfg_path = run_dir / "train_cfg.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "name": "kohya_style",
                "pretrained_model_name_or_path": "/mnt/models/flux_dev.safetensors",
                "train_data_dir": "/mnt/datasets/my_set",
                "steps": 500,
                "lr": 1e-4,
            }
        ),
        encoding="utf-8",
    )
    csv_path = run_dir / "losses.csv"
    csv_path.write_text("step,loss,lr,epoch\n100,0.4,1e-4,1.0\n200,0.3,1e-4,2.0\n500,0.2,5e-5,5.0\n", encoding="utf-8")

    parsed = GenericFolderImporter().parse_run(
        run_dir,
        sample_subdir="samples",
        config_path=cfg_path,
        manual_hyperparams={"network_dim": 16, "output_dir": "/secret/path"},
        loss_csv_path=csv_path,
    )
    assert parsed.trainer == "generic"
    assert parsed.name == "kohya_style"
    assert parsed.status == "completed"
    assert parsed.base_model == "flux_dev.safetensors"
    assert parsed.dataset_folders == ("/mnt/datasets/my_set",)
    assert parsed.parsed_hyperparams["network_dim"] == 16
    assert "train_data_dir" not in parsed.parsed_hyperparams
    assert "output_dir" not in parsed.parsed_hyperparams
    assert [c.step for c in parsed.checkpoints] == [100, 200, 500]
    assert [s.prompt_index for s in parsed.checkpoints[0].samples] == [0, 1]
    assert parsed.checkpoints[0].loss_mean == pytest.approx(0.4)
    assert parsed.checkpoints[0].epoch == pytest.approx(1.0)
    assert any("did not match step_regex" in w for w in parsed.warnings)

    # Custom step_regex + JSON config.
    json_cfg = run_dir / "cfg.json"
    json_cfg.write_text(json.dumps({"arch": "sdxl", "steps": 1000}), encoding="utf-8")
    (samples_dir / "iter-0007_sample.png").write_bytes(b"iter7")
    parsed_custom = GenericFolderImporter().parse_run(
        run_dir,
        sample_subdir="samples",
        step_regex=r"iter-(\d+)_",
        config_path=json_cfg,
    )
    assert [c.step for c in parsed_custom.checkpoints] == [7]
    assert parsed_custom.base_model_arch == "sdxl"
    assert parsed_custom.status == "stopped"

    # Rejects traversal in sample_subdir.
    with pytest.raises(ValueError, match="relative path"):
        GenericFolderImporter().parse_run(run_dir, sample_subdir="../outside")

    # Malformed YAML config raises ValueError (maps to HTTP 400).
    bad_yaml = run_dir / "broken.yaml"
    bad_yaml.write_text("lr: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid YAML"):
        GenericFolderImporter().parse_run(run_dir, sample_subdir="samples", config_path=bad_yaml)

    # Generic string "model" host path is sanitized; dict "model" block is preserved.
    model_str_cfg = run_dir / "model_str.json"
    model_str_cfg.write_text(json.dumps({"model": r"C:\fake_models\flux.safetensors"}), encoding="utf-8")
    parsed_model_str = GenericFolderImporter().parse_run(
        run_dir, sample_subdir="samples", config_path=model_str_cfg
    )
    assert parsed_model_str.base_model == "flux.safetensors"
    assert parsed_model_str.parsed_hyperparams["model"] == "flux.safetensors"
    assert "C:\\" not in json.dumps(parsed_model_str.parsed_hyperparams)

    model_dict_cfg = run_dir / "model_dict.json"
    model_dict_cfg.write_text(
        json.dumps({"model": {"name_or_path": r"C:\fake_models\sdxl.safetensors", "arch": "sdxl"}}),
        encoding="utf-8",
    )
    parsed_model_dict = GenericFolderImporter().parse_run(
        run_dir, sample_subdir="samples", config_path=model_dict_cfg
    )
    assert parsed_model_dict.parsed_hyperparams["model"] == {
        "name_or_path": "sdxl.safetensors",
        "arch": "sdxl",
    }


def test_generic_folder_importer_regex_validation_and_catastrophic_timeout(tmp_path: Path):
    run_dir = tmp_path / "regex_run"
    run_dir.mkdir()
    (run_dir / ("a" * 32 + "!.png")).write_bytes(b"img")

    # Invalid regex raises regex_error via compile_user_regex.
    with pytest.raises(regex_error):
        GenericFolderImporter().parse_run(run_dir, step_regex="[unclosed")

    # Catastrophic backtracking pattern is cleanly bounded by regex_sub_deadline.
    with pytest.raises(TimeoutError):
        GenericFolderImporter().parse_run(
            run_dir,
            step_regex=r"(a|a)*$",
            regex_timeout_seconds=0.15,
        )


def test_sidecar_probe_concept_parent_mixed_slashes_and_validation(tmp_path: Path):
    export_root = tmp_path / "exports" / "my_export"
    concept_dir = export_root / "10_myconcept"
    concept_dir.mkdir(parents=True)

    valid_doc = {
        "schema_version": 1,
        "export_id": "exp-1",
        "dataset_id": "ds-1",
        "version_id": "ver-1",
        "version_dirty": False,
        "image_set_id": None,
        "image_set_part": None,
        "export_kind": "kohya",
        "image_count": 42,
    }

    # 1. Parent dir probe when concept dir has no sidecar.
    parent_sidecar = export_root / EXPORT_SIDECAR_FILENAME
    parent_sidecar.write_text(json.dumps(valid_doc), encoding="utf-8")
    mixed_path = f"{export_root}\\10_myconcept"
    doc, probed = probe_crucible_sidecar(mixed_path)
    assert doc is not None
    assert doc["export_id"] == "exp-1"
    assert probed == parent_sidecar

    # 2. Concept dir sidecar takes precedence over parent dir.
    concept_doc = {**valid_doc, "export_id": "exp-concept", "stale": True}
    concept_sidecar = concept_dir / EXPORT_SIDECAR_FILENAME
    concept_sidecar.write_text(json.dumps(concept_doc), encoding="utf-8")
    doc2, probed2 = probe_crucible_sidecar(mixed_path)
    assert doc2 is not None
    assert doc2["export_id"] == "exp-concept"
    assert doc2["stale"] is True
    assert probed2 == concept_sidecar

    # 3. Invalid schema_version (including bool True) and oversized files are ignored.
    bad_dir = tmp_path / "bad_sidecar"
    bad_dir.mkdir()
    (bad_dir / EXPORT_SIDECAR_FILENAME).write_text(
        json.dumps({"schema_version": True, "export_id": "x"}), encoding="utf-8"
    )
    assert probe_crucible_sidecar(str(bad_dir)) == (None, None)

    (bad_dir / EXPORT_SIDECAR_FILENAME).write_bytes(b" " * (MAX_SIDECAR_BYTES + 1))
    assert probe_crucible_sidecar(str(bad_dir)) == (None, None)


def test_resolve_sidecar_link_verifies_db_and_rejects_dangling_ids(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("LoRA Dataset")
            ds_id = ds["id"]

            async with env.Session() as db:
                branch = DatasetBranch(dataset_id=ds_id, name="main")
                db.add(branch)
                await db.flush()
                version = DatasetVersion(
                    dataset_id=ds_id,
                    branch_id=branch.id,
                    name="v1-clean",
                    image_count=12,
                )
                db.add(version)
                img_set = ChatImageSet(
                    dataset_id=ds_id,
                    kind="quota_set",
                    recipe={"name": "curated-set"},
                    member_count=12,
                )
                db.add(img_set)
                await db.flush()
                export = DatasetExport(
                    dataset_id=ds_id,
                    version_id=version.id,
                    version_dirty=False,
                    image_set_id=img_set.id,
                    image_set_part="keep",
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "out"),
                    image_count=12,
                    image_ids=[],
                    config_json={},
                )
                db.add(export)
                await db.commit()

                # Matched sidecar resolves all DB names and flags.
                raw = {
                    "schema_version": 1,
                    "export_id": export.id,
                    "dataset_id": ds_id,
                    "version_id": version.id,
                    "version_dirty": False,
                    "image_set_id": img_set.id,
                    "image_set_part": "keep",
                    "export_kind": "aitoolkit",
                    "image_count": 12,
                    "stale": True,
                }
                probed = tmp_path / "out" / EXPORT_SIDECAR_FILENAME
                link = await resolve_sidecar_link(db, raw, probed)
                assert link is not None
                assert link.matched_export is True
                assert link.matched_dataset is True
                assert link.export_id == export.id
                assert link.dataset_id == ds_id
                assert link.dataset_name == "LoRA Dataset"
                assert link.version_id == version.id
                assert link.version_name == "v1-clean"
                assert link.version_dirty is False
                assert link.image_set_id == img_set.id
                assert link.image_set_part == "keep"
                assert link.stale is True
                assert link.sidecar_path == str(probed)

                # Dangling export/version/image_set IDs are NEVER trusted.
                dangling_raw = {
                    "schema_version": 1,
                    "export_id": "deleted-export-id",
                    "dataset_id": ds_id,
                    "version_id": "deleted-version-id",
                    "image_set_id": "deleted-set-id",
                    "image_set_part": "keep",
                    "export_kind": "kohya",
                    "image_count": 12,
                }
                link_partial = await resolve_sidecar_link(db, dangling_raw, probed)
                assert link_partial is not None
                assert link_partial.matched_export is False
                assert link_partial.export_id is None
                assert link_partial.matched_dataset is True
                assert link_partial.dataset_id == ds_id
                assert link_partial.version_id is None
                assert link_partial.version_name is None
                assert link_partial.image_set_id is None
                assert link_partial.image_set_part is None

                # Completely unknown dataset ID yields unmatched link with None IDs.
                ghost = await resolve_sidecar_link(
                    db,
                    {"schema_version": 1, "export_id": "no-exp", "dataset_id": "no-ds"},
                    probed,
                )
                assert ghost is not None
                assert ghost.matched_export is False
                assert ghost.matched_dataset is False
                assert ghost.dataset_id is None
                assert ghost.export_id is None

                assert await resolve_sidecar_link(db, None, None) is None

    run(scenario())


@pytest.mark.skipif(
    _REAL_AITK_RUN is None or not _REAL_AITK_RUN.is_dir(),
    reason="Set CRUCIBLE_TEST_AITK_RUN_DIR to a local AI-Toolkit run folder to run this smoke test",
)
def test_aitoolkit_real_run_env_read_only_smoke():
    assert _REAL_AITK_RUN is not None
    parsed = AIToolkitImporter().parse_run(_REAL_AITK_RUN)
    assert parsed.trainer == "aitoolkit"
    assert bool(parsed.name)
    assert len(parsed.checkpoints) >= 1
    hp_blob = json.dumps(parsed.parsed_hyperparams)
    assert str(_REAL_AITK_RUN.parent) not in hp_blob


def test_aitoolkit_final_unnumbered_checkpoint_and_numeric_run_name(tmp_path: Path):
    """Finding 3: `{name}.safetensors` maps to the final step; `anime_2000.safetensors`
    must not create a bogus step 2000 checkpoint."""
    run_dir = tmp_path / "anime_2000"
    samples_dir = run_dir / "samples"
    samples_dir.mkdir(parents=True)
    cfg = _sample_aitk_config(name="anime_2000", steps=300)
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (samples_dir / "1700000200__000000200_0.jpg").write_bytes(b"s200")
    (samples_dir / "1700000300__000000300_0.jpg").write_bytes(b"s300")
    (run_dir / "anime_2000_000000200.safetensors").write_bytes(b"ckpt200")
    (run_dir / "anime_2000.safetensors").write_bytes(b"final")

    parsed = AIToolkitImporter().parse_run(run_dir)
    assert parsed.status == "completed"
    assert [(c.step, c.filename) for c in parsed.checkpoints] == [
        (200, "anime_2000_000000200.safetensors"),
        (300, "anime_2000.safetensors"),
    ]


def test_generic_sanitizes_all_host_paths_secrets_and_yaml_dates(tmp_path: Path):
    """Findings 5 & 10: strip absolute host paths on arbitrary keys, drop secrets,
    keep legitimate ML keys like `max_token_length`, and make YAML dates JSON-safe."""
    run_dir = tmp_path / "gen_sec"
    run_dir.mkdir()
    (run_dir / "a_step100.png").write_bytes(b"img")

    cfg_path = run_dir / "kohya.yaml"
    cfg_path.write_text(
        "\n".join([
            "created: 2026-12-01",
            "steps: 100",
            "max_token_length: 225",
            "clip_l: C:/Users/Alice/models/clip_l.safetensors",
            "t5xxl: /mnt/models/t5xxl.safetensors",
            "ae: ~/models/ae.safetensors",
            "sample_prompts: C:/Users/Alice/prompts.txt",
            "network_weights: C:/Users/Alice/prev.safetensors",
            "dataset_config: /home/alice/ds.toml",
            "huggingface_token: hf_SECRET_VALUE",
            "wandbApiKey: WANDB_SECRET",
            "clientSecret: CS_SECRET",
            "db_password: pw",
            "datasets:",
            "  - image_dir: C:/Users/Alice/Pictures",
            "    resolution: 1024",
        ]),
        encoding="utf-8",
    )

    parsed = GenericFolderImporter().parse_run(
        run_dir,
        config_path=cfg_path,
        manual_hyperparams={
            "custom_path": r"D:\private\secret_dir\weights.safetensors",
            "openai_api_key": "sk-secret",
        },
    )
    hp = parsed.parsed_hyperparams
    blob = json.dumps(hp)  # must not raise on YAML date
    assert hp["created"] == "2026-12-01"
    assert hp["max_token_length"] == 225
    assert hp["clip_l"] == "clip_l.safetensors"
    assert hp["t5xxl"] == "t5xxl.safetensors"
    assert hp["ae"] == "ae.safetensors"
    assert hp["sample_prompts"] == "prompts.txt"
    assert hp["network_weights"] == "prev.safetensors"
    assert hp["dataset_config"] == "ds.toml"
    assert hp["datasets"] == [{"image_dir": "Pictures", "resolution": 1024}]
    assert hp["custom_path"] == "weights.safetensors"
    for secret_key in ("huggingface_token", "wandbApiKey", "clientSecret", "db_password", "openai_api_key"):
        assert secret_key not in hp
    for forbidden in ("Alice", "Users", "/mnt/", "/home/", "D:\\", "hf_SECRET", "WANDB_SECRET", "CS_SECRET", "sk-secret"):
        assert forbidden not in blob


def test_kohya_default_step_pattern_and_epoch_exclusion(tmp_path: Path):
    """Finding 14: `2000s_anime_000200_00_20261201120000_42.png` maps to step 200,
    while `_e000001_` epoch files are not misread as step 2000 or step 1."""
    run_dir = tmp_path / "kohya_samples"
    run_dir.mkdir()
    for step_str in ("000200", "000400", "000600"):
        (run_dir / f"2000s_anime_{step_str}_00_20261201120000_42.png").write_bytes(b"img")
    (run_dir / "2000s_anime_e000001_00_20261201120000_42.png").write_bytes(b"epoch_only")
    (run_dir / "2000s_anime_e000002_00_20261201120000_123456.png").write_bytes(b"epoch_long_seed")

    parsed = GenericFolderImporter().parse_run(run_dir)
    assert [(c.step, len(c.samples)) for c in parsed.checkpoints] == [
        (200, 1),
        (400, 1),
        (600, 1),
    ]
    assert any("Skipped 2 image(s)" in w for w in parsed.warnings)


def test_sqlite_int64_bounds_for_seeds_and_steps(tmp_path: Path):
    """Finding 12: seeds and steps above SQLite's signed 64-bit limit become None/skipped."""
    run_dir = tmp_path / "int64_run"
    samples_dir = run_dir / "samples"
    samples_dir.mkdir(parents=True)
    cfg = _sample_aitk_config(name="int64_run", steps=200)
    cfg["config"]["process"][0]["sample"]["samples"][0]["seed"] = (1 << 63) + 5
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (samples_dir / "1700000000__000000100_0.jpg").write_bytes(b"img")

    parsed = AIToolkitImporter().parse_run(run_dir)
    assert parsed.checkpoints[0].samples[0].seed is None

    gen_dir = tmp_path / "gen_huge"
    gen_dir.mkdir()
    (gen_dir / "img_step99999999999999999999.png").write_bytes(b"img")
    (gen_dir / "img_step100.png").write_bytes(b"img")
    parsed_gen = GenericFolderImporter().parse_run(gen_dir)
    assert [c.step for c in parsed_gen.checkpoints] == [100]


def test_sqlite_ro_uri_rewrites_unc_authority(monkeypatch, tmp_path: Path):
    """Finding 9: UNC paths (`file://server/share/...`) rewrite to `file:////server/share/...?mode=ro`."""
    class _FakeUncPath:
        def resolve(self):
            return PureWindowsPath(r"\\fileserver\runs\loss_log.db")

    uri = _sqlite_ro_uri(_FakeUncPath())  # type: ignore[arg-type]
    assert uri == "file:////fileserver/runs/loss_log.db?mode=ro"

    local_uri = _sqlite_ro_uri(tmp_path / "loss_log.db")
    assert local_uri.startswith("file:///")
    assert not local_uri.startswith("file:////")
    assert local_uri.endswith("?mode=ro")
