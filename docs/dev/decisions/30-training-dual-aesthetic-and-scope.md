# Decision 30: Dual aesthetic scoring and M14.1 Batch 3 scope

*Index: [decisions.md](../decisions.md#30-dual-aesthetic-scoring-and-m141-batch-3-scope).*

- **Date:** 2027-01-01 (design rulings locked during M14.1 planning on 2026-12-31; logged in the decision log on 2027-01-01)
- **Status:** **Leaning** (awaiting user sign-off to move to **Decided**; only the user moves a decision to Decided)
- **Decision:**
  1. **Dual aesthetic scoring (Option B — CPU LAION default + opt-in GPU Aesthetic V2.5):**
     Every CLIP memorization check automatically computes zero-VRAM CPU LAION aesthetic scores (`laion_aesthetic_mean`/`min`, `download_if_missing=False`) directly over cached CLIP embeddings, and offers an opt-in GPU Aesthetic V2.5 pass (`score_aesthetic_v2_5`, pre-checked automatically when the run's frozen `dataset_summary_json.numbers.aesthetic_model == "v2_5"`) under a `model_manager` lease on the single GPU thread (`v2_5_aesthetic_mean`/`min`). The `CLIP Trajectory` tab defaults to whichever scorer matches the dataset when both exist and draws the dashed dataset average baseline **only** when the plotted scorer strictly matches `dataset_summary_json.numbers.aesthetic_model` (otherwise omitting the baseline with a one-line disclaimer because LAION and V2.5 scales are not comparable).
  2. **T3-4 (CLIP image–text prompt adherence) and T4-1 (`.safetensors` L2 weight norms) skipped out of scope for M14.1:**
     Neither metric ships in M14.1.
- **Rationale:**
  - **Dual aesthetic scoring:** CLIP ViT-L/14 embeddings are already extracted for memorization matching, making CPU LAION scoring effectively free (0 MB VRAM, milliseconds on CPU), while datasets scored with Aesthetic V2.5 need V2.5 sample scores on the same scale to compare checkpoints honestly against the training dataset baseline. Strict scorer-matched baselines prevent misleading comparisons between LAION's compressed 4–7 distribution and V2.5's wider 1–10 scale.
  - **Skipping T3-4:** CLIP ViT-L/14 truncates prompts at 77 tokens (cutting off long Flux/SDXL captions) and produces a narrow, noisy cosine band across stylistic LoRAs that routinely contradicts human visual inspection.
  - **Skipping T4-1:** Parsing `.safetensors` tensors would require adding `safetensors` to `backend/requirements-ci.txt` (or torch-only gating), and raw L2 weight norms skew across architectures, rank/alpha choices, and target-module sets without reliably separating healthy learning from overfitting.
- **Rejected alternative(s):**
  - **LAION-only aesthetic trajectories:** leaves V2.5-scored datasets unable to compare checkpoint samples against their dataset aesthetic baseline.
  - **Always-on GPU V2.5 during every CLIP check:** adds an extra GPU model load and seconds of VRAM pressure even for users who never enabled V2.5 or are running on low-VRAM hardware.
  - **Plotting a dataset baseline across mismatched or mixed scorers:** creates false "above/below dataset quality" signals due to incompatible model scales.
- **How it's verified:** `backend/tests/test_training_trajectories.py`, `backend/tests/test_training_scoring_jobs.py`, `frontend/e2e/training-batch3.spec.ts`, `frontend/e2e/training-batch3-fixes.spec.ts`, and local RTX 5090 GPU smoke parity checks (CPU LAION 5.3125 vs GPU 5.3145; V2.5 4.4105 vs 4.4105).

