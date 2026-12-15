# "Look for X": the measurement report (2026-12-15)

The output of `look_for.py report --stratified` for M12 batch G's measurement, G1, numbers and
detail phrases only: the captions, file paths and the user's per-image judgements stayed in
the work folder outside the repo. What the numbers mean, the review behind them, the rules
the user judged by and the verdict are in `docs/dev/analyst/look-for-measurement.md`.

The user judged 311 pairs in three rounds: the 100 of Gemma's strata, then every lone answer
of Qwen 4 (169) and of Qwen3.8-Flash-Next (42) on a pair Gemma and the caption agreed on.
Each judged pair is its own truth in a run's approximate metrics below, so those two runs'
lone answers are measured, not assumed. The per-stratum rates use the first 100 only.

Numbers and detail phrases only. Marks: CLIP passes on a dataset if 75% of details with 5+ positives reach 90% recall in the top 20%; a yes/no run passes if pooled recall is at least 80% and the pooled false-yes rate at most 5%, over the captioned details.

## test2 (stratified)

Reference run: google/gemma-4-31b (no thinking), seed 0. 50 pairs were sampled for a human to judge, and 50 of them are judged; 145 judgements in all apply to this set. The stratum rates below come from the yes/no judgements of the sampled pairs only (unclear and unjudged are left out); a judgement of any other pair is used as that pair's truth.

### Strata

Each pair is put in a stratum by the reference answer (yes is log-odds of 0 or more) and the caption/label truth. AY and AN (they agree) are assumed right and not judged. A pair the reference cut off or left unsure is in no stratum. The reference's no answers on uncaptioned details are not sampled.

| stratum | population | sampled | judged yes/no | judged yes | rate (95% interval) |
|---|---:|---:|---:|---:|---|
| AY | 558 | - | - | - | assumed |
| AN | 8538 | - | - | - | assumed |
| YN | 400 | 25 | 24 | 15 | 62.5% (42.7% to 78.8%) |
| NY | 152 | 15 | 15 | 6 | 40.0% (19.8% to 64.3%) |
| UY | 124 | 10 | 9 | 4 | 44.4% (18.9% to 73.3%) |
| reference unsure / cut off | 0 | - | - | - | excluded |

| detail | AY | AN | YN | NY | UY | unsure |
|---|---:|---:|---:|---:|---:|---:|
| blood | 67 | 671 | 65 | 1 | 0 | 0 |
| a sword | 55 | 719 | 12 | 18 | 0 | 0 |
| a gun | 65 | 717 | 15 | 7 | 0 | 0 |
| glasses | 132 | 624 | 26 | 22 | 0 | 0 |
| a hat or helmet | 88 | 660 | 33 | 23 | 0 | 0 |
| a necklace | 41 | 725 | 30 | 8 | 0 | 0 |
| an earring | 14 | 768 | 16 | 6 | 0 | 0 |
| a cape or cloak | 22 | 680 | 96 | 6 | 0 | 0 |
| armor | 14 | 714 | 68 | 8 | 0 | 0 |
| a beard | 34 | 708 | 24 | 38 | 0 | 0 |
| a tail | 5 | 784 | 6 | 9 | 0 | 0 |
| fire | 21 | 768 | 9 | 6 | 0 | 0 |
| a watermark or logo | 0 | 0 | 0 | 0 | 5 | 0 |
| a signature | 0 | 0 | 0 | 0 | 4 | 0 |
| glowing magic effects | 0 | 0 | 0 | 0 | 115 | 0 |

### Reference run: google/gemma-4-31b (no thinking)

Captioned details pooled, expected counts: TP = AY + p_YN x YN, FN = p_NY x NY, FP = (1 - p_YN) x YN, TN = AN + (1 - p_NY) x NY. Agreed pairs are assumed right, so recall is an upper bound if some AN pairs hide positives; the reference's unsure pairs are excluded.

- p_YN: 62.5% (15 of 24 judged; 95% interval 42.7% to 78.8%)
- p_NY: 40.0% (6 of 15 judged; 95% interval 19.8% to 64.3%)

Expected counts: TP 808.0, FN 60.8, FP 150.0, TN 8629.2.
- recall 93.0% (interval 88.2% to 96.7%)
- false-yes 1.7% (interval 1.0% to 2.6%)

**google/gemma-4-31b (no thinking) on test2: PASS** — recall 93.0% (need 80%), false-yes 1.7% (at most 5%), on the point estimates.

### Run: qwen3.8-flash-next-unsloth-ud-iq4_xs (no thinking)

(a) On the judged pairs this run also answered: how many it got right (its yes/no against the judgement; unsure counts as no; cut-offs left out), next to the reference on the same pairs. This is the clean comparison.

| stratum | judged and answered | qwen3.8-flash-next-unsloth-ud-iq4_xs (no thinking) right | reference right |
|---|---:|---:|---:|
| YN | 24 | 18 | 15 |
| NY | 15 | 11 | 9 |
| UY | 9 | 4 | 4 |

(b) Approximation, expected metrics over the captioned pairs it answered. The truth of a pair is its judgement if judged, else its reference stratum (AY 1, AN 0, YN p_YN, NY p_NY); pairs in no stratum are excluded. It assumes the run's answers are independent of the truth within a reference stratum, except on judged pairs, and a sampled run's pairs over-represent caption hits.

Pairs used 1822, excluded 3. Expected: TP 405.0, FN 46.7, FP 64.0, TN 1306.2.
**qwen3.8-flash-next-unsloth-ud-iq4_xs (no thinking) on test2 (approximate): PASS** — recall 89.7% (86.8% to 92.6%) (need 80%), false-yes 4.7% (3.7% to 5.6%) (at most 5%). The ranges carry only the p_YN and p_NY intervals, not the approximation's own error.

### Run: qwen4-35b-a3b-ud-q8_k_xl (thinking)

(a) On the judged pairs this run also answered: how many it got right (its yes/no against the judgement; unsure counts as no; cut-offs left out), next to the reference on the same pairs. This is the clean comparison.

| stratum | judged and answered | qwen4-35b-a3b-ud-q8_k_xl (thinking) right | reference right |
|---|---:|---:|---:|
| YN | 24 | 16 | 15 |
| NY | 15 | 11 | 9 |
| UY | 9 | 7 | 4 |

(b) Approximation, expected metrics over the captioned pairs it answered. The truth of a pair is its judgement if judged, else its reference stratum (AY 1, AN 0, YN p_YN, NY p_NY); pairs in no stratum are excluded. It assumes the run's answers are independent of the truth within a reference stratum, except on judged pairs, and a sampled run's pairs over-represent caption hits.

Pairs used 1822, excluded 3. Expected: TP 405.0, FN 46.7, FP 96.0, TN 1274.3.
**qwen4-35b-a3b-ud-q8_k_xl (thinking) on test2 (approximate): FAIL** — recall 89.7% (87.2% to 92.1%) (need 80%), false-yes 7.0% (6.0% to 8.0%) (at most 5%). The ranges carry only the p_YN and p_NY intervals, not the approximation's own error.

### Uncaptioned details

Precision of the reference's yes answers (UY): 44.4% (4 of 9 judged; 95% interval 18.9% to 73.3%). UY population 124. Recall is not measured: the reference's no answers on these details were not sampled.

### CLIP text search

Recall of the true positives within the top share of the ranking. Prevalence is positives / ranked images. A detail whose ceiling (what a top 20% page could recall at most) is under 90% is left out of the verdict. Unjudged images of an uncaptioned detail stay in the ranking but count as neither positive nor negative.

| detail | positives | prevalence | text form | top 5% | top 10% | top 20% | top 50% |
|---|---:|---:|---|---:|---:|---:|---:|
| blood | 72 | 9% | bare | 39% | 64% | 88% | 97% |
| blood | 72 | 9% | photo | 33% | 65% | 89% | 96% |
| a sword | 70 | 9% | bare | 50% | 69% | 79% | 90% |
| a sword | 70 | 9% | photo | 47% | 66% | 80% | 89% |
| a gun | 76 | 9% | bare | 42% | 67% | 84% | 92% |
| a gun | 76 | 9% | photo | 41% | 68% | 88% | 92% |
| glasses | 155 | 19% | bare | 23% | 47% | 76% | 92% |
| glasses | 155 | 19% | photo | 24% | 45% | 75% | 94% |
| a hat or helmet | 108 | 13% | bare | 11% | 23% | 45% | 80% |
| a hat or helmet | 108 | 13% | photo | 11% | 19% | 44% | 77% |
| a necklace | 50 | 6% | bare | 22% | 38% | 62% | 88% |
| a necklace | 50 | 6% | photo | 16% | 20% | 46% | 74% |
| an earring | 21 | 3% | bare | 19% | 29% | 57% | 81% |
| an earring | 21 | 3% | photo | 19% | 24% | 38% | 81% |
| a cape or cloak | 30 | 4% | bare | 43% | 53% | 63% | 87% |
| a cape or cloak | 30 | 4% | photo | 40% | 47% | 70% | 87% |
| armor | 23 | 3% | bare | 17% | 30% | 43% | 78% |
| armor | 23 | 3% | photo | 13% | 26% | 48% | 78% |
| a beard | 81 | 10% | bare | 20% | 32% | 44% | 79% |
| a beard | 81 | 10% | photo | 22% | 27% | 48% | 80% |
| a tail | 11 | 1% | bare | 18% | 36% | 36% | 55% |
| a tail | 11 | 1% | photo | 27% | 36% | 55% | 64% |
| fire | 24 | 3% | bare | 62% | 67% | 71% | 83% |
| fire | 24 | 3% | photo | 62% | 71% | 71% | 88% |
| a watermark or logo | 1 | 0% | bare | 100% | 100% | 100% | 100% |
| a watermark or logo | 1 | 0% | photo | 100% | 100% | 100% | 100% |
| a signature | 1 | 0% | bare | 100% | 100% | 100% | 100% |
| a signature | 1 | 0% | photo | 100% | 100% | 100% | 100% |
| glowing magic effects | 2 | 0% | bare | 50% | 50% | 50% | 50% |
| glowing magic effects | 2 | 0% | photo | 50% | 50% | 50% | 50% |

(Caption-truth table; the CLIP verdict in stratified mode uses the corrected recall below.)

Corrected recall: the truth of an image is its judgement if judged, else its reference stratum (AY 1, AN 0, YN p_YN, NY p_NY), else the caption truth; recall at a share is the expected positives in the top of the ranking over all expected positives. A detail is eligible with 5+ expected positives and a ceiling (top 20% page) of at least 90%.

| detail | expected positives | text form | top 5% | top 10% | top 20% | top 50% |
|---|---:|---|---:|---:|---:|---:|
| blood | 110.2 | bare | 32% | 54% | 77% | 93% |
| blood | 110.2 | photo | 29% | 55% | 79% | 92% |
| a sword | 67.3 | bare | 49% | 71% | 81% | 90% |
| a sword | 67.3 | photo | 48% | 67% | 83% | 89% |
| a gun | 79.9 | bare | 41% | 66% | 86% | 95% |
| a gun | 79.9 | photo | 41% | 68% | 89% | 95% |
| glasses | 158.6 | bare | 24% | 48% | 76% | 92% |
| glasses | 158.6 | photo | 24% | 45% | 75% | 93% |
| a hat or helmet | 116.0 | bare | 11% | 25% | 49% | 84% |
| a hat or helmet | 116.0 | photo | 11% | 20% | 46% | 81% |
| a necklace | 62.7 | bare | 23% | 42% | 64% | 87% |
| a necklace | 62.7 | photo | 16% | 25% | 51% | 74% |
| an earring | 27.4 | bare | 19% | 31% | 51% | 76% |
| an earring | 27.4 | photo | 28% | 30% | 39% | 76% |
| a cape or cloak | 83.9 | bare | 24% | 36% | 51% | 79% |
| a cape or cloak | 83.9 | photo | 23% | 33% | 55% | 82% |
| armor | 58.2 | bare | 15% | 28% | 44% | 85% |
| armor | 58.2 | photo | 9% | 20% | 37% | 76% |
| a beard | 71.9 | bare | 25% | 39% | 55% | 81% |
| a beard | 71.9 | photo | 29% | 36% | 54% | 84% |
| a tail | 10.6 | bare | 25% | 44% | 50% | 69% |
| a tail | 10.6 | photo | 41% | 62% | 75% | 85% |
| fire | 26.6 | bare | 59% | 60% | 69% | 80% |
| fire | 26.6 | photo | 56% | 62% | 69% | 82% |

**CLIP on test2 (corrected): FAIL** — 0 of 12 details with 5+ expected positives (and a ceiling that allows it) reach 90% top-20% recall with their best text form (pass: 75% of them).

## warcraft (stratified)

Reference run: google/gemma-4-31b (no thinking), seed 0. 50 pairs were sampled for a human to judge, and 50 of them are judged; 166 judgements in all apply to this set. The stratum rates below come from the yes/no judgements of the sampled pairs only (unclear and unjudged are left out); a judgement of any other pair is used as that pair's truth.

### Strata

Each pair is put in a stratum by the reference answer (yes is log-odds of 0 or more) and the caption/label truth. AY and AN (they agree) are assumed right and not judged. A pair the reference cut off or left unsure is in no stratum. The reference's no answers on uncaptioned details are not sampled.

| stratum | population | sampled | judged yes/no | judged yes | rate (95% interval) |
|---|---:|---:|---:|---:|---|
| AY | 408 | - | - | - | assumed |
| AN | 7056 | - | - | - | assumed |
| YN | 334 | 25 | 25 | 14 | 56.0% (37.1% to 73.3%) |
| NY | 134 | 15 | 12 | 4 | 33.3% (13.8% to 60.9%) |
| UY | 149 | 10 | 10 | 10 | 100.0% (72.2% to 100.0%) |
| reference unsure / cut off | 0 | - | - | - | excluded |

| detail | AY | AN | YN | NY | UY | unsure |
|---|---:|---:|---:|---:|---:|---:|
| blood | 6 | 594 | 13 | 48 | 0 | 0 |
| a sword | 17 | 619 | 12 | 13 | 0 | 0 |
| a gun | 0 | 658 | 2 | 1 | 0 | 0 |
| glasses | 4 | 655 | 1 | 1 | 0 | 0 |
| a hat or helmet | 8 | 627 | 18 | 8 | 0 | 0 |
| a necklace | 38 | 569 | 39 | 15 | 0 | 0 |
| an earring | 41 | 557 | 54 | 9 | 0 | 0 |
| a cape or cloak | 19 | 605 | 34 | 3 | 0 | 0 |
| armor | 126 | 462 | 64 | 9 | 0 | 0 |
| a beard | 75 | 509 | 68 | 9 | 0 | 0 |
| a tail | 68 | 563 | 19 | 11 | 0 | 0 |
| fire | 6 | 638 | 10 | 7 | 0 | 0 |
| a watermark or logo | 0 | 0 | 0 | 0 | 5 | 0 |
| a signature | 0 | 0 | 0 | 0 | 3 | 0 |
| glowing magic effects | 0 | 0 | 0 | 0 | 141 | 0 |

### Reference run: google/gemma-4-31b (no thinking)

Captioned details pooled, expected counts: TP = AY + p_YN x YN, FN = p_NY x NY, FP = (1 - p_YN) x YN, TN = AN + (1 - p_NY) x NY. Agreed pairs are assumed right, so recall is an upper bound if some AN pairs hide positives; the reference's unsure pairs are excluded.

- p_YN: 56.0% (14 of 25 judged; 95% interval 37.1% to 73.3%)
- p_NY: 33.3% (4 of 12 judged; 95% interval 13.8% to 60.9%)

Expected counts: TP 595.0, FN 44.7, FP 147.0, TN 7145.3.
- recall 93.0% (interval 86.7% to 97.2%)
- false-yes 2.0% (interval 1.2% to 2.9%)

**google/gemma-4-31b (no thinking) on warcraft: PASS** — recall 93.0% (need 80%), false-yes 2.0% (at most 5%), on the point estimates.

### Run: qwen3.8-flash-next-unsloth-ud-iq4_xs (no thinking)

(a) On the judged pairs this run also answered: how many it got right (its yes/no against the judgement; unsure counts as no; cut-offs left out), next to the reference on the same pairs. This is the clean comparison.

| stratum | judged and answered | qwen3.8-flash-next-unsloth-ud-iq4_xs (no thinking) right | reference right |
|---|---:|---:|---:|
| YN | 25 | 14 | 14 |
| NY | 12 | 11 | 8 |
| UY | 10 | 10 | 10 |

(b) Approximation, expected metrics over the captioned pairs it answered. The truth of a pair is its judgement if judged, else its reference stratum (AY 1, AN 0, YN p_YN, NY p_NY); pairs in no stratum are excluded. It assumes the run's answers are independent of the truth within a reference stratum, except on judged pairs, and a sampled run's pairs over-represent caption hits.

Pairs used 1817, excluded 8. Expected: TP 320.0, FN 34.9, FP 91.0, TN 1371.1.
**qwen3.8-flash-next-unsloth-ud-iq4_xs (no thinking) on warcraft (approximate): FAIL** — recall 90.2% (85.7% to 94.0%) (need 80%), false-yes 6.2% (5.1% to 7.2%) (at most 5%). The ranges carry only the p_YN and p_NY intervals, not the approximation's own error.

### Run: qwen4-35b-a3b-ud-q8_k_xl (thinking)

(a) On the judged pairs this run also answered: how many it got right (its yes/no against the judgement; unsure counts as no; cut-offs left out), next to the reference on the same pairs. This is the clean comparison.

| stratum | judged and answered | qwen4-35b-a3b-ud-q8_k_xl (thinking) right | reference right |
|---|---:|---:|---:|
| YN | 25 | 16 | 14 |
| NY | 12 | 11 | 8 |
| UY | 10 | 10 | 10 |

(b) Approximation, expected metrics over the captioned pairs it answered. The truth of a pair is its judgement if judged, else its reference stratum (AY 1, AN 0, YN p_YN, NY p_NY); pairs in no stratum are excluded. It assumes the run's answers are independent of the truth within a reference stratum, except on judged pairs, and a sampled run's pairs over-represent caption hits.

Pairs used 1817, excluded 8. Expected: TP 318.1, FN 36.8, FP 131.9, TN 1330.2.
**qwen4-35b-a3b-ud-q8_k_xl (thinking) on warcraft (approximate): FAIL** — recall 89.6% (84.9% to 93.7%) (need 80%), false-yes 9.0% (8.1% to 9.9%) (at most 5%). The ranges carry only the p_YN and p_NY intervals, not the approximation's own error.

### Uncaptioned details

Precision of the reference's yes answers (UY): 100.0% (10 of 10 judged; 95% interval 72.2% to 100.0%). UY population 149. Recall is not measured: the reference's no answers on these details were not sampled.

### CLIP text search

Recall of the true positives within the top share of the ranking. Prevalence is positives / ranked images. A detail whose ceiling (what a top 20% page could recall at most) is under 90% is left out of the verdict. Unjudged images of an uncaptioned detail stay in the ranking but count as neither positive nor negative.

| detail | positives | prevalence | text form | top 5% | top 10% | top 20% | top 50% |
|---|---:|---:|---|---:|---:|---:|---:|
| blood | 51 | 8% | bare | 16% | 24% | 41% | 75% |
| blood | 51 | 8% | photo | 20% | 29% | 47% | 76% |
| a sword | 29 | 4% | bare | 48% | 59% | 72% | 83% |
| a sword | 29 | 4% | photo | 52% | 62% | 72% | 93% |
| a gun | 1 | 0% | bare | 0% | 0% | 0% | 100% |
| a gun | 1 | 0% | photo | 0% | 0% | 0% | 100% |
| glasses | 5 | 1% | bare | 60% | 80% | 80% | 100% |
| glasses | 5 | 1% | photo | 80% | 80% | 80% | 100% |
| a hat or helmet | 17 | 3% | bare | 6% | 6% | 24% | 41% |
| a hat or helmet | 17 | 3% | photo | 6% | 24% | 35% | 59% |
| a necklace | 50 | 8% | bare | 16% | 20% | 38% | 70% |
| a necklace | 50 | 8% | photo | 14% | 24% | 38% | 68% |
| an earring | 52 | 8% | bare | 21% | 40% | 56% | 83% |
| an earring | 52 | 8% | photo | 29% | 37% | 58% | 87% |
| a cape or cloak | 22 | 3% | bare | 18% | 23% | 50% | 82% |
| a cape or cloak | 22 | 3% | photo | 18% | 36% | 59% | 86% |
| armor | 137 | 21% | bare | 20% | 28% | 47% | 82% |
| armor | 137 | 21% | photo | 12% | 18% | 33% | 60% |
| a beard | 90 | 14% | bare | 24% | 38% | 62% | 96% |
| a beard | 90 | 14% | photo | 26% | 46% | 69% | 93% |
| a tail | 80 | 12% | bare | 21% | 35% | 50% | 81% |
| a tail | 80 | 12% | photo | 21% | 35% | 54% | 78% |
| fire | 12 | 2% | bare | 50% | 50% | 83% | 92% |
| fire | 12 | 2% | photo | 42% | 58% | 75% | 92% |
| a watermark or logo | 0 | 0% | bare | - | - | - | - |
| a watermark or logo | 0 | 0% | photo | - | - | - | - |
| a signature | 0 | 0% | bare | - | - | - | - |
| a signature | 0 | 0% | photo | - | - | - | - |
| glowing magic effects | 10 | 2% | bare | 20% | 30% | 40% | 60% |
| glowing magic effects | 10 | 2% | photo | 20% | 40% | 40% | 70% |

(Caption-truth table; the CLIP verdict in stratified mode uses the corrected recall below.)

Corrected recall: the truth of an image is its judgement if judged, else its reference stratum (AY 1, AN 0, YN p_YN, NY p_NY), else the caption truth; recall at a share is the expected positives in the top of the ranking over all expected positives. A detail is eligible with 5+ expected positives and a ceiling (top 20% page) of at least 90%.

| detail | expected positives | text form | top 5% | top 10% | top 20% | top 50% |
|---|---:|---|---:|---:|---:|---:|
| blood | 27.8 | bare | 22% | 34% | 58% | 84% |
| blood | 27.8 | photo | 21% | 31% | 59% | 86% |
| a sword | 27.2 | bare | 50% | 61% | 77% | 92% |
| a sword | 27.2 | photo | 52% | 67% | 77% | 95% |
| a gun | 1.5 | bare | 39% | 39% | 39% | 100% |
| a gun | 1.5 | photo | 39% | 39% | 77% | 100% |
| glasses | 4.9 | bare | 73% | 80% | 80% | 100% |
| glasses | 4.9 | photo | 80% | 80% | 80% | 100% |
| a hat or helmet | 20.1 | bare | 11% | 13% | 34% | 57% |
| a hat or helmet | 20.1 | photo | 13% | 34% | 47% | 74% |
| a necklace | 61.5 | bare | 13% | 18% | 33% | 65% |
| a necklace | 61.5 | photo | 12% | 21% | 35% | 66% |
| an earring | 76.6 | bare | 19% | 35% | 49% | 76% |
| an earring | 76.6 | photo | 24% | 31% | 51% | 81% |
| a cape or cloak | 38.5 | bare | 22% | 27% | 48% | 81% |
| a cape or cloak | 38.5 | photo | 22% | 36% | 55% | 82% |
| armor (excluded: ceiling 80%) | 165.8 | bare | 17% | 26% | 44% | 81% |
| armor (excluded: ceiling 80%) | 165.8 | photo | 11% | 17% | 30% | 59% |
| a beard | 119.3 | bare | 21% | 33% | 54% | 93% |
| a beard | 119.3 | photo | 23% | 39% | 60% | 89% |
| a tail | 83.6 | bare | 22% | 36% | 52% | 80% |
| a tail | 83.6 | photo | 21% | 36% | 55% | 77% |
| fire | 13.0 | bare | 49% | 53% | 78% | 89% |
| fire | 13.0 | photo | 46% | 61% | 79% | 97% |

**CLIP on warcraft (corrected): FAIL** — 0 of 9 details with 5+ expected positives (and a ceiling that allows it) reach 90% top-20% recall with their best text form (pass: 75% of them).

