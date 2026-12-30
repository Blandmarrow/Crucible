# Training runs — M14 Phase 5a backend

This file covers the backend for M14 Phase 5a LoRA training run tracking: the three SQLite tables (`training_runs`, `training_checkpoints`, `training_samples`), the read-only trainer importers (`AIToolkitImporter` and `GenericFolderImporter`), native `loss_log.db` and CSV loss parsing, the M14-01 `.crucible-export.json` sidecar provenance probe, `.training_runs/` sample storage and path safety, idempotent Sync / Refresh, the M14-02 CLIP nearest-neighbor memorization check, and the ten `/api/v1` HTTP routes. For FK and no-FK image-reference conventions see `docs/dev/database.md`; for `.crucible-export.json` emission see `docs/dev/export.md`; for shared path, regex, and Windows retry helpers see `docs/dev/shared-utilities.md`; for GPU leases and `run_on_gpu` see `docs/dev/models/lifecycle.md`; for `_DATASET_LAYOUT_DIRS` see `docs/dev/file-browser/rename-delete.md`; for the broader M14 roadmap (Phases 5a–5c) see `docs/dev/analyst-next-plan/README.md`.

## Data model and migration

Migration `f9a3c1d7e2b4` (`backend/alembic/versions/f9a3c1d7e2b4_add_training_runs.py`) creates three tables declared in `backend/models/training.py` (re-exported from `backend/models/__init__.py`).

- **`training_runs`** — one imported or notes-only external run scoped to `datasets.id` (`ON DELETE CASCADE`). Optional links carry `ON DELETE SET NULL` so run history survives cleanup: `parent_run_id` (`training_runs.id`, `v1 -> v2` lineage; `service.py` rejects self-links and ancestor cycles), `version_id` (`dataset_versions.id`, paired with `version_dirty`), and `export_id` (`dataset_exports.id`). Stores `name`, `trainer` (`"aitoolkit"` | `"generic"`), `status` (`"running"` | `"completed"` | `"stopped"` | `"failed"` | `"notes_only"`), `base_model`, `base_model_arch`, `notes`, and `last_synced_at`.
  - **LLM-privacy split:** `source_dir`, `import_config_json`, and deferred `raw_config_text` (capped at 512 KB, omitted unless `include_raw_config=true`) are strictly for Sync / Refresh and UI display — never sent to an LLM. `parsed_hyperparams_json` (normalized config with zero host paths), `dataset_summary_json` (frozen stats), and `loss_curve_json` / `loss_summary_json` are safe for downstream Analyst tools.
  - **Memorization summary columns:** `memorization_checked_at`, `memorization_corpus_source` (`"export"` | `"version"` | `"live"`), `memorization_corpus_count`, `memorization_corpus_embedded`, `memorization_threshold`, and `memorization_flagged_count`. Indexed on all four FKs plus `ix_training_runs_dataset_created(dataset_id, created_at)`.
- **`training_checkpoints`** — one step-keyed checkpoint or sampled step (including step 0 baselines) belonging to `training_runs.id` (`CASCADE`), unique on `(run_id, step)` (`uq_training_checkpoint_run_step`). Holds `epoch`, `filename` (checkpoint basename only, never a host path), windowed `loss_mean`, `lr`, `metrics_json` (averaged auxiliary loss metrics), and user-editable `notes`.
- **`training_samples`** — one copied preview image under `{dataset}/.training_runs/{run_id}/samples/`, cascading from both `training_runs.id` and `training_checkpoints.id`. Stores `step`, `prompt_index`, `prompt_text`, `seed`, relative POSIX `rel_path`, `source_filename`, `source_mtime_ns`, EXIF-transposed `width`/`height`, deferred `clip_embedding` (`LargeBinary`, 768 float16s = 1,536 bytes, matching `Image.clip_embedding`), and memorization fields (`nn_image_id`, `nn_cosine`, `nn_flagged`). `nn_image_id` intentionally has **no FK** to `images.id` so deleting or restoring dataset images never breaks run history. Indexed on `(run_id, step, prompt_index)` and `(run_id, nn_flagged)`.

## Trainer importers and loss parsing

`backend/services/training/types.py` is a zero-upward-import leaf module defining the `TrainerImporter` protocol (`parse_run(source_dir, **options) -> ParsedRun`), frozen parse/sync dataclasses (`ParsedRun`, `ParsedCheckpoint`, `ParsedSample`, `LossPoint`, `LossSeries`, `SidecarLink`, `SyncDiff`), and shared limits (`MAX_CONFIG_BYTES = 512 KB`, `MAX_CSV_BYTES = 20 MB`, `LOSS_CURVE_MAX_POINTS = 160`, `CHECKPOINT_LOSS_WINDOW = 25`, `DEFAULT_MEMORIZATION_THRESHOLD = 0.92`). Every importer is strictly read-only against `source_dir` (zero disk or DB writes) and is invoked on the default thread pool via `service.py::_parse_in_executor`.

### `AIToolkitImporter`

Implemented in `backend/services/training/importers.py` (`trainer_id = "aitoolkit"`):

- **Config loading:** reads `config.yaml` with a 512 KB pre-read cap (`_read_capped_text`), falling back to `.job_config.json` when `config.yaml` is absent, malformed, or does not parse to a mapping. Resolves the run name from `config.name`, then `meta.name` (ignoring the `"[name]"` placeholder), then `source_dir.name`.
- **Host-path scrubbing:** `_sanitize_model_name_or_path` keeps HuggingFace `org/repo` IDs intact while reducing local paths or model weight filenames (`.safetensors`, `.ckpt`, `.pt`, `.pth`, `.bin`, `.gguf`, `.onnx`) to their basename. `parsed_hyperparams` whitelists model, network, train, dataset, trigger-word, and sample keys with zero host paths; raw `datasets[*].folder_path` strings stay in memory (`ParsedRun.dataset_folders`) solely for the M14-01 sidecar probe.
- **Prompts and samples:** extracts `(prompt_text, seed)` pairs from `sample.samples` (dicts with `prompt` + optional `seed`, or bare strings) with fallback to `sample.prompts`, applying `sample.seed` and `sample.walk_seed` when per-item seeds are omitted. Scans `samples/` (skipping dotfiles/dot-dirs) for `{unix_ms}__{step:09d}_{prompt_idx}.{ext}` (`jpg`/`jpeg`/`png`/`webp`), keeping the newest `(timestamp_ms, filename)` per `(step, prompt_index)`. Scans the run root for `*_{step}.safetensors` checkpoint basenames.
- **Native `loss_log.db`:** automatically read via `loss_parser.py::parse_aitoolkit_loss_db` unless an explicit CSV override (`loss_csv_text` or `loss_csv_path`) is supplied. Opens SQLite strictly read-only via URI (`file:...?mode=ro`, `uri=True`, `timeout=5.0`) so active WAL-mode training runs are never locked or modified; missing tables, locks, or corrupt files return an empty `LossSeries` with a warning instead of failing import. Recognizes primary loss (`loss/loss`, `loss`, `train_loss`, or first `loss/*`/`loss_*`), `learning_rate`/`lr`, `epoch`, and extra auxiliary metrics (`val_loss`, `loss/*`, `loss_*`).
- **Status inference:** sets `"completed"` when the maximum observed step (across checkpoints, samples, and loss points) reaches `train.steps`, otherwise `"stopped"`.

### `GenericFolderImporter` and CSV loss schema

`GenericFolderImporter` (`trainer_id = "generic"`) handles arbitrary trainer output folders:

- **Safe folder scan and user regex:** resolves an optional relative `sample_subdir` inside `source_dir` (rejecting null bytes, `..`, and escapes) and walks `IMAGE_EXTENSIONS` while skipping dot-dirs and hidden files. Step extraction runs either the client-supplied `step_regex` or three prioritized defaults (`(?i)step[_-]?(\d+)`, `__(\d+)_`, `(?<!\d)(\d{4,})(?!\d)`) **exclusively** through `backend/utils.py::compile_user_regex` and `regex_sub_deadline` — never stdlib `re`. Deadline expiry raises `TrainingTimeoutError` (HTTP 408).
- **Optional config and hyperparams:** reads an optional YAML or JSON `config_path` (512 KB cap), recursively drops `_HOST_PATH_KEYS`, sanitizes `_MODEL_PATH_KEYS`, and merges any `manual_hyperparams`.
- **CSV loss schema (`loss_parser.py::parse_loss_csv`):** accepts a file `Path` or raw CSV `str` up to `MAX_CSV_BYTES` (20 MB), strips UTF-8 BOM, and matches headers case-insensitively. Requires a step column (`step` or `global_step`) and a primary loss column (`loss/loss`, `loss`, or `train_loss`); optionally reads `lr`/`learning_rate`, `epoch`, `val_loss`, and extra `loss/*`/`loss_*` columns. Malformed or non-finite rows are skipped with a warning; duplicate steps keep the last row.
- **Downsampling and checkpoint windows:** `downsample_loss_curve` compacts curves to at most 160 bucket-averaged points (`LOSS_CURVE_MAX_POINTS`), always preserving exact first step, exact last step, and exact global minimum loss step in monotonic order, flattening `loss/foo` extra keys to `loss_foo`. `checkpoint_loss_stats` averages the last 25 logged steps `<= step` (`CHECKPOINT_LOSS_WINDOW`) for `loss_mean` and `metrics_json` and takes the latest non-null `lr`, returning `(None, None, None)` when no step exists at or before `step` (e.g., step 0).

## Export sidecar provenance probe (M14-01)

`backend/services/training/sidecar.py` links imported runs back to Crucible's export and snapshot records automatically when a trainer config points at a Crucible export folder:

- **Two-level probe (`probe_crucible_sidecar`):** normalizes mixed Windows/POSIX slashes and checks `<folder>/.crucible-export.json` first, then `<folder.parent>/.crucible-export.json`. Checking the parent directory covers Kohya/AI-Toolkit exports where the trainer config points at a concept subfolder (e.g. `10_subject/`) while the sidecar sits at the export root. Enforces `MAX_SIDECAR_BYTES = 64 KB` and `schema_version == 1`.
- **Live DB verification (`resolve_sidecar_link`):** verifies every ID against the live database — querying scalar columns of `DatasetExport` only (never hydrating `image_ids`), then `Dataset`, `DatasetVersion` (scoped to the matched dataset), and `ChatImageSet`. Any deleted or cross-dataset ID is cleared to `None` with `matched_export`/`matched_dataset` set `False`, so dangling receipts never poison a run.
- **Precedence on import (`service.py::_resolve_import_links`):** an explicit `export_id` wins (filling omitted `version_id` / `version_dirty` from that export row); otherwise, a sidecar matching the target `dataset_id` auto-populates `export_id`, `version_id`, and `version_dirty`.

## Sample storage, dataset summaries, and Sync / Refresh

### On-disk storage and path safety

`backend/services/training/storage.py` stores copied preview images under `{dataset}/.training_runs/{run_id}/samples/` as `step_{step:09d}_{prompt_index:03d}[_NNN].{ext}` (lowercase extension validated against `IMAGE_EXTENSIONS`, falling back to `.png`).

- **Relative paths and dual containment:** the DB stores only POSIX relative `rel_path` values (`validate_rel_path` rejects null bytes, backslashes, absolute or drive-qualified paths, `.`/`..`, and any path outside `.training_runs/`). `resolve_sample_path` enforces containment via `utils.safe_dataset_path` against **both** `settings.datasets_dir` and `{dataset}/.training_runs` (403 on escape or symlink). Write and delete helpers gate every directory and file through `utils.contained_path` and pre-check disk space with `utils.require_free_space`. Dimensions are read via `PILImage.open` + `ImageOps.exif_transpose` with explicit `try/finally` handle closure.
- **File Browser guard:** `.training_runs` is listed in `backend/routers/filesystem.py::_DATASET_LAYOUT_DIRS` alongside `images`, `videos`, `thumbnails`, and `.versions` so dataset-layout guards protect it from accidental File Browser moves or renames.
- **Files-first delete and Windows lock safety (PM-021):** `delete_run` calls `storage.delete_run_files` *before* deleting the `TrainingRun` row. `delete_run_files` walks bottom-up with `followlinks=False`, checks every file/subdirectory through `contained_path`, and removes files through `await utils.unlink_retrying(...)`. Similarly, `copy_single_sample` stages replacements into `.tmp_<hex><ext>` and swaps via `await utils.replace_retrying(...)` (unlinking superseded extensions via `unlink_retrying`). Any Windows sharing violation raises `FileInUseError` (HTTP 409) before DB state mutates. If `import_run` fails during DB persistence after copying files, it rolls back and calls `delete_run_files`.

### Frozen dataset summaries

At import time, `storage.build_dataset_summary` freezes a compact snapshot of the training corpus into `TrainingRun.dataset_summary_json` partitioned into `numbers` (source, image/captioned counts and ratio, resolution percentiles and aspect buckets, score means/coverage, `target_resolution`, `caption_token_limit`, `version_dirty`, `export_kind`), `tags` (attribute axis/value counts), and `identity` (dataset ID/name/goal, version and export IDs/timestamps — zero host paths). Scope precedence mirrors M14-02: linked `export` → linked `version` (`VersionImageState.is_present`) → `live` dataset `Image` rows.

### Sync / Refresh idempotency

`service.py::sync_run` refreshes an existing run from `run.source_dir` using its saved `import_config_json` (plus optional `selected_steps`, `loss_csv_path`, or `loss_csv_text` overrides):

- Refreshes `loss_curve_json`, `loss_summary_json`, `parsed_hyperparams_json`, `raw_config_text`, `base_model`, and `base_model_arch`, promoting `"running"` or `"stopped"` to `"completed"` when the re-parse completes.
- Upserts checkpoints by `(run_id, step)`, updating only `loss_mean`, `lr`, `metrics_json`, `filename`, and `epoch` while **preserving user-written `checkpoint.notes`**.
- Matches samples by `(step, prompt_index)`. If `(source_filename, source_mtime_ns)` is unchanged, the row is skipped untouched — **preserving cached `clip_embedding` and `nn_*` memorization scores**. New or modified samples are copied via `copy_single_sample`; replaced rows reset `clip_embedding`, `nn_image_id`, `nn_cosine`, and `nn_flagged`, recompute `run.memorization_flagged_count`, and set `SyncDiff.new_samples_need_clip_check = True`.

## CLIP memorization check (M14-02)

`backend/services/training/memorization.py` flags potential training-data memorization by comparing each `TrainingSample.clip_embedding` against training-corpus `Image.clip_embedding` vectors (both 768-d float16 CLIP ViT-L/14 = 1,536 bytes, `content_grouping.VECTOR_BYTES`).

- **Corpus resolution (`resolve_memorization_corpus`):** follows strict `export -> version -> live` precedence: (1) linked `DatasetExport.image_ids` (fetched via `utils.chunked`), (2) linked `DatasetVersion` present `VersionImageState.image_id` rows, or (3) all live `Image` rows in the dataset. Only finite 1,536-byte blobs enter matching; storing both `memorization_corpus_count` and `memorization_corpus_embedded` exposes how many corpus images still lack CLIP embeddings.
- **Lazy GPU lease & torch-free import:** the module imports zero ML/torch code at module load so CI stays torch-free and `test_gpu_executor_guard.py` / `test_router_import_guard.py` pass. `_embed_missing_samples` lazily imports `extract_clip_embeddings_batch` (`backend/ml/aesthetic_scorer.py`) and `model_manager`, loads `"aesthetic"`, immediately enters `with model_manager.lease(entry):` with no intervening `await`, persists newly embedded sample blobs, and respects `auto_unload_after_scoring` in `finally` (ignoring `ModelInUseError`).
- **Chunked cosine matching (`compute_memorization_sync`):** runs on the default CPU executor (`loop.run_in_executor(None, ...)`) in `BLOCK_SIZE = 1024` float32 tiles, L2-normalizing both matrices, clamping dot products to `[-1.0, 1.0]`, rounding to 6 decimals (`_COSINE_DECIMALS`) so float32 binary noise cannot flip exact `0.92` boundary ties, and flagging strict `cos > threshold` (default `0.92`).
- **Background job wiring:** `enqueue_memorization_check` creates a `BackgroundJob` (`job_type="training_memorization"`) and enqueues `run_memorization_check_job` on `job_queue` (one of the outside-router job bodies indexed in `CLAUDE.md`). The job emits SSE progress through `broadcaster.emit`, polls `job_queue.raise_if_cancelled` between phases, updates sample `nn_*` columns and run summary fields, and stores detailed counts (including `corpus_missing_embeddings` and `max_cosine`) in `job.result_data`.

## HTTP routes and tests

`backend/routers/training.py` is a thin router mounted under `/api/v1` in `backend/main.py`, backed by Pydantic v2 schemas in `backend/schemas/training.py` (every timestamp uses `UtcDatetime`). Client-supplied filesystem paths (`source_dir`, `config_path`, `loss_csv_path`) are validated via `utils.sanitize_abs_path` at the HTTP boundary. Domain exceptions map to HTTP 404 (`TrainingNotFoundError`), 400 (`TrainingValidationError`), 408 (`TimeoutError`), 507 (`InsufficientDiskSpaceError`), and 409 (`FileInUseError`, handled app-wide in `main.py`).

| Method & Path | Purpose |
|---|---|
| `POST /api/v1/datasets/{dataset_id}/training-runs/preview` | Read-only folder parse + M14-01 sidecar probe (zero disk/DB writes) |
| `POST /api/v1/datasets/{dataset_id}/training-runs` | Import run, copy selected samples, freeze dataset summary (`201`) |
| `GET /api/v1/datasets/{dataset_id}/training-runs` | List run summaries newest-first (never loads deferred `raw_config_text`) |
| `GET /api/v1/training-runs/samples/{sample_id}/file` | Serve copied sample via `FileResponse` (`Cache-Control: no-cache`) |
| `GET /api/v1/training-runs/{run_id}` | Full run detail with ordered checkpoints & samples (`?include_raw_config=true` undefers config) |
| `PATCH /api/v1/training-runs/{run_id}` | Partial update of name, status, notes, parent/version/export links, or base model |
| `PATCH /api/v1/training-runs/{run_id}/checkpoints/{checkpoint_id}` | Update one checkpoint's `notes` |
| `POST /api/v1/training-runs/{run_id}/sync` | Idempotent Sync / Refresh from `source_dir`; returns `{run, diff}` |
| `POST /api/v1/training-runs/{run_id}/memorization-check` | Enqueue `training_memorization` background job; returns `{job_id}` |
| `DELETE /api/v1/training-runs/{run_id}` | Files-first sample removal + cascading DB delete (`204`) |

**Route ordering invariant:** `GET /training-runs/samples/{sample_id}/file` is registered **before** `GET /training-runs/{run_id}` so the static `samples` segment is never captured as a `run_id`.

**Test coverage:** unit and HTTP integration suites live in `backend/tests/test_training_importers.py`, `backend/tests/test_training_storage.py`, `backend/tests/test_training_memorization.py`, and `backend/tests/test_training_http.py` (all torch-free for CI).
