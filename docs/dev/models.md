# ML models — loading, residency and the registry

What every model in `backend/ml/` shares, whatever it is for: how `model_manager` loads it
and which thread runs it, what keeps it resident and how its weights leave, and the
registry of model IDs with each loader's quirks. This file is the family's entry point: the
tables below route from a code path to whichever file in `docs/dev/models/` owns it. The
subsystems that use these models have their own files: captioning starts at
`docs/dev/captioning.md`, scoring, duplicates and style similarity at `docs/dev/quality.md`,
object detection and masks at `docs/dev/detection.md`, and the pipelines that rewrite pixels
(upscaling, LUT grading, LaMa inpainting) are `docs/dev/image-processing-models.md`. The
`HF_TOKEN` precedence rules are `docs/dev/settings.md`, and the 409 that `ModelInUseError`
becomes is `docs/dev/http-edge.md`.

## The family

| File | Covers |
|---|---|
| [lifecycle.md](models/lifecycle.md) | `model_manager` and loading, the ambient `HF_TOKEN`, the `open_rgb` rule, caption target resolution, startup config validation, TorchDynamo, `backend/ml/device.py`, the one GPU thread (`run_on_gpu`), the one CLIP builder (QuickGELU), timing a GPU path, and why torch is imported per function |
| [residency.md](models/residency.md) | `unload`, `evict_all` and the scoped unload endpoints, `_evict_lru` / `_evict_lru_async` and the `max_vram_mb` budget, counted leases and `ModelInUseError`, exclusive GPU holds, and `_release_to_cpu` for a dict-shaped entry |
| [registry.md](models/registry.md) | The model IDs: each entry's `kind` and `description`, the prefix → module table, JoyCaption and `_TAG_STYLES`, the Florence-2 compatibility patches, and why Aesthetic Predictor V2.5 has an entry of its own |

## Where things live

Each row names the file that **owns** that code. A `+` clause is a second genuine owner,
not a see-also, and says which part of the code it owns.

| Editing… | Read |
|---|---|
| `backend/ml/model_manager.py` (loading, the per-id lock, the VRAM measurement) | `docs/dev/models/lifecycle.md` § ML model management |
| `backend/ml/model_manager.py` (`unload`, `evict_all`, `_evict_lru`, `lease`, `leased_ids`, `_release_to_cpu`) | `docs/dev/models/residency.md` |
| `backend/ml/model_manager.py` (a registry entry's `kind`/`description`, a `_load_*_sync` loader's per-model quirks such as the Florence-2 patches), a new model ID or captioner/scorer module | `docs/dev/models/registry.md` |
| `backend/ml/device.py`, `run_on_gpu`, any GPU dispatch | `docs/dev/models/lifecycle.md` § ML device abstraction and § One GPU thread |
| `backend/ml/image_utils.py` (`open_rgb`, `open_rgb_bytes`) | `docs/dev/models/lifecycle.md` |
| `backend/ml/prefetch.py` | `docs/dev/quality/scoring-job.md` § The GPU checks prepare images ahead; + `docs/dev/models/lifecycle.md` § One GPU thread for the guard |
| `backend/ml/aesthetic_scorer.py::build_clip_vit_l14` | `docs/dev/models/lifecycle.md` § One CLIP builder; + `docs/dev/quality.md` for the scorer itself |
| `backend/scripts/bench_score_decode.py` | `docs/dev/models/lifecycle.md` § Timing a GPU path |
| `backend/routers/models.py` (`POST /models/unload-all`) | `docs/dev/models/residency.md` § Eviction and unloads |
| `backend/ml/joycaption_captioner.py` (generation settings), `backend/ml/florence_captioner.py` (`_GENERATE_KWARGS`), `backend/routers/captioning.py` (`_TAG_STYLES`) | `docs/dev/models/registry.md`; + `docs/dev/captioning.md` for the caption job they serve |
| `backend/ml/aesthetic_v2_5_scorer.py` (its entry and where its head is cached) | `docs/dev/models/registry.md` § Aesthetic Predictor V2.5 |
| `backend/tests/test_gpu_executor.py`, `test_gpu_executor_guard.py`, `test_clip_build_guard.py`, `test_ml_image_opens.py` | `docs/dev/models/lifecycle.md` |
| `backend/tests/test_quality_model_unload.py`, `test_sam2_release.py`, `test_model_leases.py`, `test_caption_unload_lease.py`, `test_detection_leases.py`, `test_upscaler_lease.py` | `docs/dev/models/residency.md` |
| `backend/tests/test_florence_transformers_compat.py` | `docs/dev/models/registry.md` |
