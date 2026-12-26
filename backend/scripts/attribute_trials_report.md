# M13 Phase 1 — Multi-Axis Attribute Tagging & Batching Measurement Report

**Date:** 2026-12-26
**Harness:** `backend/scripts/attribute_trials.py`
**Dataset:** `test2` (804 widescreen anime frames, 100% CLIP vector coverage; read-only).
**Splits:** `smoke` = 30 CLIP-stratified images (all 30 hand-labeled cold by the user across 4
attribute axes plus `keep`/`drop`); `full` = 250 images (`smoke ⊂ full`); `audit` = 50 images
(30 smoke + 20 lowest-blur/flagged candidates); `stress` = 12×4 and 6×9 deranged permutation
pairs plus 20×4 and 10×9 majority-contagion sheets built from calibrated 2-model `1×1`/`2×2`
consensus silver truth (`248` images; calibrated Macro-F1 = `0.752` on human gold).

**Models tested (5 models across 3 engines and all 3 vision-encoder regimes):**
- **Gemini 2.5 Flash** (`models/gemini-2.5-flash`, Hosted OpenAI-compatible API, `--pause 3.5–4.0`)
- **Qwen 4 35B-A3B Q8** (`qwen4-35b-a3b-ud-q8_k_xl`, Strata `0.2.28`, 32k, GPU vision `4096` tok, `-Comfy no`)
- **Qwen 3.8 Flash** (`qwen3.8-flash-next-unsloth-ud-iq4_xs`, Strata `0.2.28`, 64k, GPU vision `4096` tok)
- **Gemma 4 12B QAT** (`google/gemma-4-12b-qat` Q4_0, `llama-server 2.89.0` CUDA12, 32k, `--parallel 2`, default `280` image-token cap)
- **Qwen 3.8 27B** (`Qwen3.8-27B-UD-Q4_K_XL`, `llama-server 2.89.0` CUDA12, 32k, `--parallel 2`, default `2116` image-token cap)

## 1. Two-Point `vision_probe` Regime Classification

Measured pixel-token deltas above a text-only baseline using synthetic probe images at `256`,
`512`, `1024`, and `2048` px. Classifier rule: `tok_hi <= 450` → `low_ceiling` (`1x1`);
else `tok_hi / tok_512 <= 1.20` → `flat_cost` (`contact_sheet`); else `area_scaled` (`multi_part`).

| Provider / Engine | Model | 256 px | 512 px | 1024 px | 2048 px | Ratio (hi/512) | Classified regime | Recommended arm | Live winner |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| Gemini Hosted | `models/gemini-2.5-flash` | 1,089 | 1,089 | 1,089 | 1,089 | 1.00 | `flat_cost` | `contact_sheet` | **`sheet_2x2`** (HIT) |
| llama.cpp 2.89 | `google/gemma-4-12b-qat` | 83 | 123 | 258 | 258* | 2.10 | `low_ceiling` | `1x1` | **`1x1` (c=2)** (HIT) |
| llama.cpp 2.89 | `qwen/qwen3.8-27b` | 66 | 258 | 1,026 | 2,118 | 8.21 | `area_scaled` | `multi_part` | **`multi_part`** (HIT) |
| Strata 0.2.28 | `qwen3.8-flash-next-ud-iq4_xs` | 66 | 258 | 1,026 | 4,098 | 15.88 | `area_scaled` | `multi_part` | **`multi_part`** (HIT) |
| Strata 0.2.28 | `qwen4-35b-a3b-ud-q8_k_xl` | 66 | 258 | 1,026 | 4,098 | 15.88 | `area_scaled` | `multi_part` | **`multi_part` / `1x1`** (HIT) |

\* Gemma 4 12B QAT failed the shape/colour check at `2048` px while still reporting `258` pixel
tokens.

**Key finding:** Strata `0.2.28` with GPU vision (`--max-tokens 4096`) changed `Qwen 4 Q8` from
its older Strata `0.1.76` `291`-token cap to pure area-scaled (`66 → 258 → 1,026 → 4,098`). Live
two-point probing caught the engine change automatically and achieved **5/5** regime hits.

## 2. Four-Arm Layout Matrix (`1x1`, `N×1` Multi-Part, `2×2`, `3×3`)

All rows below are `thinking=off`, `response_format=prompt`, `concurrency=1`, `cell_px=512`,
`sheet_px=1024` on the 30 human-labeled smoke images (plus `full` 250-image rows for Gemini and
Qwen 4 Q8).

### Per-axis accuracy / F1 against human gold (`n = 30`)

| Model | Arm | Valid JSON | `subject_type` Acc / F1 | `camera_distance` Acc / F1 | `camera_angle` Acc / F1 | `scene_tags` F1 | Tok in/img | Imgs/min |
|---|---|---:|---|---|---|---|---:|---:|
| Gemini 2.5 Flash | `1x1` | 100.0% | **86.7%** / 0.716 | 76.7% / 0.724 | 53.3% / 0.444 | 0.759 | 1,539 | 10.7 |
| Gemini 2.5 Flash | `multi_part` | 100.0% | 80.0% / 0.680 | 80.0% / 0.756 | 53.3% / 0.386 | 0.735 | 1,234 | 29.0 |
| Gemini 2.5 Flash | `sheet_2x2` | 100.0% | **86.7%** / 0.743 | **80.0%** / 0.757 | 53.3% / 0.366 | 0.724 | **435** (-72%) | **29.1** |
| Gemini 2.5 Flash | `sheet_3x3` | 100.0% | 90.0% / 0.844 | 70.0% / 0.673 | 56.7% / 0.403 | 0.788 | **223** (-86%) | **49.6** |
| Gemma 4 12B QAT | `1x1` | 100.0% | **83.3%** / **0.824** | 66.7% / 0.669 | 53.3% / 0.395 | 0.800 | 549 | **88.6** (`144.1` @ c2) |
| Gemma 4 12B QAT | `multi_part` | 100.0% | 80.0% / 0.760 | 73.3% / 0.747 | 43.3% / 0.262 | 0.808 | 231 | 100.6 |
| Gemma 4 12B QAT | `sheet_2x2` | 100.0% | 80.0% / 0.690 | 73.3% / 0.724 | 60.0% / 0.437 | 0.837 | 221 | 103.9 |
| Gemma 4 12B QAT | `sheet_3x3` | 100.0% | 73.3% / 0.708 | 76.7% / 0.785 | 56.7% / 0.393 | 0.779 | 113 | 107.3 |
| Qwen 3.8 27B | `1x1` | 100.0% | **83.3%** / 0.710 | 80.0% / 0.736 | 50.0% / 0.394 | 0.752 | 595 | 54.1 (`78.7` @ c2) |
| Qwen 3.8 27B | `multi_part` | 87.5% | **82.8%** / 0.687 | 75.9% / 0.738 | 44.8% / 0.321 | 0.737 | **288** | **57.2** |
| Qwen 3.8 27B | `sheet_2x2` | 100.0% | 76.7% / 0.666 | 83.3% / 0.825 | 53.3% / 0.411 | 0.780 | 315 | 56.6 |
| Qwen 3.8 27B | `sheet_3x3` | 100.0% | 76.7% / 0.655 | 70.0% / 0.649 | 60.0% / 0.519 | 0.753 | 166 | 59.6 |
| Qwen 3.8 Flash | `1x1` | 100.0% | **86.7%** / 0.846 | 70.0% / 0.691 | 63.3% / 0.495 | 0.714 | 595 | 75.8 |
| Qwen 3.8 Flash | `multi_part` | 100.0% | **86.7%** / **0.853** | 73.3% / 0.709 | 60.0% / 0.441 | 0.747 | **288** (-52%) | **148.8** (2.0×) |
| Qwen 3.8 Flash | `sheet_2x2` | 100.0% | 73.3% / 0.645 | 90.0% / 0.896 | 63.3% / 0.573 | 0.710 | 315 | 140.3 |
| Qwen 3.8 Flash | `sheet_3x3` | 100.0% | 73.3% / 0.648 | 90.0% / 0.854 | 56.7% / 0.384 | 0.758 | 166 | 187.7 |
| Qwen 4 Q8 | `1x1` | 100.0% | **90.0%** / **0.924** | 70.0% / 0.675 | 56.7% / 0.503 | 0.758 | 606 | 137.5 |
| Qwen 4 Q8 | `multi_part` | 100.0% | **83.3%** / 0.791 | 70.0% / 0.675 | 60.0% / 0.542 | 0.725 | **291** (-52%) | **225.0** (1.6×) |
| Qwen 4 Q8 | `sheet_2x2` | 100.0% | 73.3% / 0.703 | 73.3% / 0.719 | 56.7% / 0.429 | 0.727 | 318 | 211.5 |
| Qwen 4 Q8 | `sheet_3x3` | 100.0% | 73.3% / 0.645 | 73.3% / 0.709 | 46.7% / 0.354 | 0.674 | 167 | 280.4 |

### Full 250-image sweep highlights

| Model | Arm | Valid JSON | Fallback cells | Silver F1 | Tok in/img | Imgs/min |
|---|---|---:|---:|---:|---:|---:|
| Gemini 2.5 Flash | `sheet_2x2` | 100.0% (63/63) | 0.0% | 1.000* | 411 | 38.5 |
| Gemini 2.5 Flash | `sheet_3x3` | 100.0% (28/28) | 0.0% | 0.796 | 188 | 74.3 |
| Qwen 4 Q8 (Strata) | `1x1` | 99.6% (249/250) | 0.4% | 1.000* | 605 | 143.2 |
| Qwen 4 Q8 (Strata) | `multi_part` | 96.8% (61/63) | 1.6% | 0.871 | 283 | 222.5 |
| Qwen 4 Q8 (Strata) | `sheet_2x2` | 98.4% (62/63) | 0.4% | 0.879 | 300 | 220.8 |
| Qwen 4 Q8 (Strata) | `sheet_3x3` | 92.9% (26/28) | 0.8% | 0.773 | 141 | 305.4 |

\* Silver truth is the per-axis intersection where `Qwen 4 Q8 1x1` and `Gemini 2.5 Flash sheet_2x2`
agreed (`subject_type`: `88.8%`, `camera_distance`: `78.3%`, `camera_angle`: `70.7%`,
`scene_tags` exact set: `49.0%`).

**Key layout findings:**
- **Area-scaled local models (`Qwen 3.8 Flash`, `Qwen 3.8 27B`, `Qwen 4 Q8`):** `multi_part`
  (`4×1` separate `512 px` parts) outperformed `sheet_2x2` by **+6.1 to +13.4 percentage points**
  on `subject_type` across all three models at the same or fewer input tokens (`~283–291` vs.
  `~300–318` tok/img) and `1.6×–2.0×` the throughput of `1×1` on Strata.
- **Flat-cost remote API (`Gemini 2.5 Flash`):** `sheet_2x2` matched `1×1` on `subject_type`
  (`86.7%` vs. `86.7%`) and beat it on `camera_distance` (`80.0%` vs. `76.7%`) while cutting
  input tokens **72%** and running **2.7×–3.6×** faster.
- **Low-ceiling local model (`Gemma 4 12B QAT`):** `1×1` (`83.3%` / `0.824` F1) beat all batched
  arms, and `1×1` at `concurrency=2` (`144.1 imgs/min`) ran **faster than every batched arm**
  (`100.6–107.3 imgs/min`) with zero batching loss.
- **`sheet_3x3` is unsafe as a local default:** `Qwen 4 Q8` dropped `Silver F1` to `0.773` and
  permutation consistency to `71.1%` (`scene_tags` `49%–51%` on both Strata models).

## 3. Thinking, `response_format`, and Concurrency

Tested on `smoke` `sheet_2x2` (`n = 30`, 8 batches) across all 5 models:

| Model | `t=off` `prompt` (Valid / Gold F1 / Imgs/m) | `t=off` `json_schema` (Valid / Gold F1 / Imgs/m) | `t=on` `prompt` (Valid / Think / Gold F1 / Imgs/m) | `t=on` `json_schema` (Valid / Think / Gold F1 / Imgs/m) | Silent think suppression |
|---|---|---|---|---|---|
| Gemini 2.5 Flash | 100% / 0.647 / 29.1 | 100% / 0.636 / 23.7 | 100% / 0%* / 0.647 / 32.5 | 100% / 0%* / 0.675 / 41.6 | None (`out=67` vs `68`) |
| Gemma 4 12B QAT | 100% / **0.672** / 103.9 | 100% / 0.640 / 120.9 | 87.5% / 100% / 0.604 / 25.4 | 100% / 100% / 0.614 / 18.0 | **None** (`out=347` vs `356`) |
| Qwen 3.8 27B | 100% / **0.671** / 56.6 | 100% / 0.587 / 65.3 | 100% / 100% / 0.667 / 7.0 | 87.5% / 100% / 0.632 / 5.1 | **None** (`out=420` vs `634`) |
| Qwen 3.8 Flash | 100% / **0.706** / 140.3 | 100% / 0.628 / 132.5 | 87.5% / 100% / 0.626 / 40.0 | 87.5% / 100% / 0.661 / 34.3 | **None** (`out=195` vs `238`) |
| Qwen 4 Q8 | 100% / **0.645** / 211.5 | 100% / 0.642 / 267.5 | 62.5% / 100% / 0.673 / 39.5 | 100% / 100% / 0.659 / 68.6 | **None** (`out=393` vs `204`) |

\* Gemini's OpenAI-compatible endpoint does not emit inline thinking text; `out` tokens stayed flat
(`67` vs `68` tok/img), indicating minimal thinking on this straightforward classification task.

**Concurrency comparison (`smoke 1x1`, `thinking=off`, `prompt`):**
- `Gemma 4 12B QAT` (`llama-server --parallel 2`): `c=1` `88.6` → `c=2` **`144.1 imgs/min` (+63%)**.
- `Qwen 3.8 27B` (`llama-server --parallel 2`): `c=1` `54.1` → `c=2` **`78.7 imgs/min` (+45%)**.
- `Qwen 4 Q8` (`Strata --parallel 1`): `c=1` `137.5` → `c=2` `142.4` → `c=4` `150.9` (+10% only,
  while `c=1 + multi_part` hit **`225.0 imgs/min`**).

**Takeaways:**
- **`thinking=off` + `prompt`-only JSON is the best default** across all 5 models: 100% valid JSON
  on `sheet_2x2` (and `99.6%` on `250` `1×1` calls), **higher Gold F1 than `json_schema` on 4/4
  local models**, zero schema-prompt token overhead (~140 tok saved on Strata), and **5×–10×
  faster** than `thinking=on`. Keep `json_schema` as an automatic retry when `prompt` mode fails
  validation (e.g., the 1 `positional_array` observed on `Qwen 3.8 27B` `audit sheet_2x2`), and
  keep per-cell `1×1` fallback for any missing or OOV cell.

## 4. Stress Tests, Two-Tier Cascade, Rubric & `visual_audit`

### Permutation consistency & majority contagion

| Model | Arm | Overall perm | `subject_type` perm | `camera_distance` perm | `scene_tags` perm | Contagion flip-to-maj (`n`) |
|---|---|---:|---:|---:|---:|---:|
| Gemini 2.5 Flash | `sheet_2x2` | 84.0% | 87.2% | 95.7% | 68.1% | 10.0% (20) |
| Gemini 2.5 Flash | `sheet_3x3` | 83.3% | 94.4% | 87.0% | 61.1% | 10.0% (10) |
| Gemma 4 12B QAT | `multi_part` | 84.9% | 85.4% | 89.6% | 77.1% | 10.0% (20) |
| Gemma 4 12B QAT | `sheet_2x2` | 83.3% | 91.7% | 83.3% | 75.0% | 10.0% (20) |
| Qwen 3.8 27B | `multi_part` | 76.0% | 87.5% | 79.2% | 62.5% | 5.0% (20) |
| Qwen 3.8 27B | `sheet_2x2` | 77.1% | 85.4% | 89.6% | 60.4% | 0.0% (20) |
| Qwen 3.8 Flash | `multi_part` | **88.0%** | **95.8%** | **93.8%** | **81.2%** | 5.3% (19) |
| Qwen 3.8 Flash | `sheet_2x2` | 85.9% | 93.8% | 95.8% | 77.1% | 5.3% (19) |
| Qwen 3.8 Flash | `sheet_3x3` | 78.8% | 88.7% | 88.7% | **49.1%** | 0.0% (10) |
| Qwen 4 Q8 | `multi_part` | 82.8% | 91.7% | 87.5% | 70.8% | —* |
| Qwen 4 Q8 | `sheet_2x2` | 84.6% | 97.9% | 89.4% | 76.6% | —* |
| Qwen 4 Q8 | `sheet_3x3` | 71.1% | 84.4% | 86.7% | **51.1%** | —* |

\* `Qwen 4 Q8` ran permutation stress before `stress.json` contagion sheets were built.

### Two-tier `"uncertain"` cascade simulation
- Escalating `uncertain=True` (and parse-failed) cells to `t=off 1×1` consistently recovered
  accuracy on `sheet_3x3` (`+0.019` to `+0.042` Gold F1 on Gemini, Qwen 3.8 Flash, and Qwen 4
  Q8 at `6.7%–16.7%` escalation) and gave `+0.012` to `+0.029` Gold F1 on `Qwen 4 Q8`
  `multi_part`/`sheet_2x2` (`10.0%–13.3%` escalation) and `+0.021` on `Qwen 3.8 27B`
  `sheet_2x2` (`10.0%`).
- Calibration varies by model (`Gemma 4 12B` flagged `0%` on `multi_part`/`sheet_2x2` and `6.7%`
  on `sheet_3x3`; `Qwen 3.8 27B` flagged `0%` on `sheet_3x3` and `10%–13.3%` on 4-cell arms).
  Phase 3 should always run **parse/OOV per-cell `1×1` fallback**, and cap any opt-in
  `"uncertain"` escalation at `≤ 15%` of a batch.

### Rubric & `visual_audit` lessons for Phases 3 and 4
1. **Every `single` axis needs an `unclear`/`other` escape value:** `camera_angle` omitted one and
   scored `50%–63%` across all 5 models (including Gemini `1×1`), dragging down pooled Macro-F1.
2. **Calibration before bulk tagging is non-negotiable:** Human review immediately caught the
   diegetic-text vs. overlay ambiguity in `text_or_watermark` (in-scene letters/signs vs.
   subtitles/watermarks) and multi-subject framing edges — validating Phase 3's 30-image
   calibration step before scaling to 1,000–10,000+ images.
3. **`visual_audit` must use `1×1` or `multi_part` (never low-res contact sheets) and show
   1-line reasons:** On low-blur outlier candidates, `1×1` caught `2×` as many frames as
   `sheet_2x2` (`Qwen 3.8 Flash`: `10/21` vs. `4/21`; `Gemma 4 12B`: `8/21` vs. `4/21`). On the 30
   smoke images, 3–4 models agreed `DROP` on genuine weak training frames (nearly black transition
   frames, indistinct silhouettes, monitor UI screens), while single models produced false drops
   (a sharp painted letter misread as "large text"; one unrequested NSFW refusal on `Qwen 3.8
   Flash`). Phase 4's `visual_audit` prompt must explicitly forbid unrequested content/NSFW
   filtering and surface each flagged image's short reason for user review.

## 5. Locked Defaults for M13 Phases 3–5

| Decision | Locked default |
|---|---|
| Two-point `vision_probe` rule | `tok_hi <= 450` → `1x1`; `tok_hi / tok_512 <= 1.20` → `contact_sheet` (`2×2`); else `multi_part` (`4×1` @ `512 px`) |
| `sheet_3x3` | Never auto-selected as default; opt-in only for flat-cost remote APIs on simple rubrics |
| `thinking` & `response_format` | `thinking=off` + `prompt`-only keyed JSON by default; retry with `json_schema` only on parse failure; per-cell `1×1` fallback for missing/OOV cells |
| Local concurrency | `1x1` uses `provider.max_concurrent` (big win on multi-slot `llama-server`); `multi_part` (`4×1`) at `c=1` wins on single-slot `area_scaled` servers (Strata) |
| `visual_audit` layout | `1x1` or `multi_part` (`512 px`), never `contact_sheet`; forbid unrequested NSFW drops; always keep short 1-line reason |
