# Caption agreement, the second measurement (2026-12-07)

The output of `caption_agreement.py report` for M12 5b's second measurement, numbers only: the
captions, file paths and the user's per-caption judgements stayed in the work folders outside
the repo. What the numbers mean, why Warcraft is read as the false-alarm test, and the verdict
are in `docs/dev/analyst/caption-agreement.md` § The second measurement. The 5a run's report is
`backend/scripts/caption_agreement_report.md`.

Runs named `-negation` asked the reworded question; on `test2` they, and `-retry16384` on
`test2`, covered only the edited images and the captions a run had said no to, so their
"lowest 5%" and part 3 columns are empty or not comparable. The `test2` CLIP-type rows repeat
5a's (FG-CLIP 2 was re-run only to save the swap check's matrices). Warcraft's part 3 is not a
pass or fail: its captions were reviewed by hand, all but the 65 undead characters, so its
lowest captions have nothing wrong to find.

## test2

804 images; 100 edits made of 100 asked (action 17, clothing 16, colour 16, count 17, object 17, side 17).

| Method | Scored as | AUC random | AUC near | AUC edit | Paired win | Edits in lowest 15 | Edits in lowest 5% |
|---|---|---|---|---|---|---|---|
| clip | whole | 0.981 | 0.836 | 0.506 | 0.670 | 2 / 100 (chance 1.9) | 5 of 40 (chance 5.0) |
| clip | sent-min | 0.893 | 0.710 | 0.478 | 0.530 | 2 / 100 (chance 1.9) | 3 of 40 (chance 5.0) |
| clip | sent-rel | 0.907 | 0.742 | 0.521 | 0.510 | 1 / 100 (chance 1.9) | 5 of 40 (chance 5.0) |
| fgclip2-base | whole | 0.997 | 0.942 | 0.588 | 0.750 | 6 / 100 (chance 1.9) | 7 of 40 (chance 5.0) |
| fgclip2-base | sent-min | 0.952 | 0.820 | 0.524 | 0.580 | 3 / 100 (chance 1.9) | 7 of 40 (chance 5.0) |
| fgclip2-base | sent-rel | 0.957 | 0.844 | 0.511 | 0.540 | 1 / 100 (chance 1.9) | 4 of 40 (chance 5.0) |
| fgclip2-large | whole | 0.997 | 0.940 | 0.583 | 0.770 | 5 / 100 (chance 1.9) | 11 of 40 (chance 5.0) |
| fgclip2-large | sent-min | 0.965 | 0.846 | 0.510 | 0.555 | 3 / 100 (chance 1.9) | 5 of 40 (chance 5.0) |
| fgclip2-large | sent-rel | 0.965 | 0.860 | 0.481 | 0.525 | 1 / 100 (chance 1.9) | 4 of 40 (chance 5.0) |
| longclip | whole | 0.992 | 0.882 | 0.540 | 0.740 | 2 / 100 (chance 1.9) | 4 of 40 (chance 5.0) |
| longclip | sent-min | 0.896 | 0.743 | 0.523 | 0.550 | 3 / 100 (chance 1.9) | 11 of 40 (chance 5.0) |
| longclip | sent-rel | 0.935 | 0.801 | 0.515 | 0.560 | 1 / 100 (chance 1.9) | 5 of 40 (chance 5.0) |
| vqa-gemma-4-12b-qat-nothink-768-negation | whole | — | — | 0.803 | 0.900 | — | — |
| vqa-gemma-4-12b-qat-nothink-768 | whole | — | — | 0.814 | 0.940 | 13 / 100 (chance 1.9) | 26 of 40 (chance 5.0) |
| vqa-google_gemma-4-31b-nothink-768-negation | whole | — | — | 0.832 | 0.955 | — | — |
| vqa-google_gemma-4-31b-nothink-768 | whole | — | — | 0.858 | 0.930 | 14 / 100 (chance 1.9) | 34 of 40 (chance 5.0) |
| vqa-qwen3.8-27b-think-768-negation | whole | — | — | 0.841 | 0.917 | — | — |
| vqa-qwen3.8-27b-think-768-retry16384 | whole | — | — | 0.831 | 0.860 | 14 / 100 (chance 1.9) | 37 of 40 (chance 5.0) |
| vqa-qwen3.8-27b-think-768 | whole | — | — | 0.832 | 0.860 | 14 / 100 (chance 1.9) | 37 of 40 (chance 5.0) |

Chance is worked out per row from the pool that row scored. The bar, set before the run: paired win ≥ 0.8, edits in the lowest 5% ≥ 3 × chance, and the user finds at least half of the lowest 15 true captions really wrong.

Paired win by kind of edit (how often the true caption beats its own edit):

| Method | Scored as | action | clothing | colour | count | object | side |
|---|---|---|---|---|---|---|---|
| clip | whole | 0.56 (n=17) | 0.75 (n=16) | 0.72 (n=16) | 0.82 (n=17) | 0.79 (n=17) | 0.38 (n=17) |
| clip | sent-min | 0.53 (n=17) | 0.56 (n=16) | 0.50 (n=16) | 0.56 (n=17) | 0.65 (n=17) | 0.38 (n=17) |
| clip | sent-rel | 0.53 (n=17) | 0.53 (n=16) | 0.59 (n=16) | 0.53 (n=17) | 0.53 (n=17) | 0.35 (n=17) |
| fgclip2-base | whole | 0.76 (n=17) | 0.94 (n=16) | 0.88 (n=16) | 0.65 (n=17) | 0.65 (n=17) | 0.65 (n=17) |
| fgclip2-base | sent-min | 0.53 (n=17) | 0.69 (n=16) | 0.69 (n=16) | 0.53 (n=17) | 0.65 (n=17) | 0.41 (n=17) |
| fgclip2-base | sent-rel | 0.56 (n=17) | 0.56 (n=16) | 0.62 (n=16) | 0.50 (n=17) | 0.53 (n=17) | 0.47 (n=17) |
| fgclip2-large | whole | 0.71 (n=17) | 0.94 (n=16) | 0.94 (n=16) | 0.65 (n=17) | 0.82 (n=17) | 0.59 (n=17) |
| fgclip2-large | sent-min | 0.47 (n=17) | 0.59 (n=16) | 0.59 (n=16) | 0.50 (n=17) | 0.59 (n=17) | 0.59 (n=17) |
| fgclip2-large | sent-rel | 0.50 (n=17) | 0.53 (n=16) | 0.62 (n=16) | 0.47 (n=17) | 0.62 (n=17) | 0.41 (n=17) |
| longclip | whole | 0.71 (n=17) | 0.94 (n=16) | 1.00 (n=16) | 0.76 (n=17) | 0.82 (n=17) | 0.24 (n=17) |
| longclip | sent-min | 0.53 (n=17) | 0.69 (n=16) | 0.53 (n=16) | 0.53 (n=17) | 0.59 (n=17) | 0.44 (n=17) |
| longclip | sent-rel | 0.53 (n=17) | 0.59 (n=16) | 0.59 (n=16) | 0.53 (n=17) | 0.56 (n=17) | 0.56 (n=17) |
| vqa-gemma-4-12b-qat-nothink-768-negation | whole | 0.82 (n=17) | 1.00 (n=16) | 1.00 (n=16) | 1.00 (n=17) | 0.82 (n=17) | 0.76 (n=17) |
| vqa-gemma-4-12b-qat-nothink-768 | whole | 0.88 (n=17) | 1.00 (n=16) | 1.00 (n=16) | 1.00 (n=17) | 0.82 (n=17) | 0.94 (n=17) |
| vqa-google_gemma-4-31b-nothink-768-negation | whole | 0.88 (n=17) | 1.00 (n=16) | 1.00 (n=16) | 0.97 (n=17) | 0.97 (n=17) | 0.91 (n=17) |
| vqa-google_gemma-4-31b-nothink-768 | whole | 0.82 (n=17) | 0.97 (n=16) | 1.00 (n=16) | 0.94 (n=17) | 0.94 (n=17) | 0.91 (n=17) |
| vqa-qwen3.8-27b-think-768-negation | whole | 0.88 (n=16) | 0.93 (n=15) | 1.00 (n=15) | 0.88 (n=17) | 0.94 (n=16) | 0.88 (n=17) |
| vqa-qwen3.8-27b-think-768-retry16384 | whole | 0.71 (n=17) | 0.94 (n=16) | 1.00 (n=16) | 0.94 (n=17) | 0.88 (n=17) | 0.71 (n=17) |
| vqa-qwen3.8-27b-think-768 | whole | 0.71 (n=17) | 0.94 (n=16) | 1.00 (n=16) | 0.94 (n=17) | 0.88 (n=17) | 0.71 (n=17) |

- vqa-gemma-4-12b-qat-nothink-768-negation: said no to 30 of 111 true captions (the rest said yes, or ran out of tokens).
- vqa-gemma-4-12b-qat-nothink-768-negation: paired win read as a yes/no flag, ties counted half: 0.765 over 100 pairs.
- vqa-gemma-4-12b-qat-nothink-768: said no to 76 of 804 true captions (the rest said yes, or ran out of tokens).
- vqa-gemma-4-12b-qat-nothink-768: paired win read as a yes/no flag, ties counted half: 0.715 over 100 pairs.
- vqa-google_gemma-4-31b-nothink-768-negation: said no to 6 of 115 true captions (the rest said yes, or ran out of tokens).
- vqa-google_gemma-4-31b-nothink-768-negation: paired win read as a yes/no flag, ties counted half: 0.685 over 100 pairs.
- vqa-google_gemma-4-31b-nothink-768: said no to 7 of 804 true captions (the rest said yes, or ran out of tokens).
- vqa-google_gemma-4-31b-nothink-768: paired win read as a yes/no flag, ties counted half: 0.670 over 100 pairs.
- vqa-qwen3.8-27b-think-768-negation: said no to 8 of 111 true captions (the rest said yes, or ran out of tokens).
- vqa-qwen3.8-27b-think-768-negation: paired win read as a yes/no flag, ties counted half: 0.760 over 96 pairs.
- vqa-qwen3.8-27b-think-768-retry16384: said no to 12 of 804 true captions (the rest said yes, or ran out of tokens).
- vqa-qwen3.8-27b-think-768-retry16384: paired win read as a yes/no flag, ties counted half: 0.725 over 100 pairs.
- vqa-qwen3.8-27b-think-768: said no to 11 of 802 true captions (the rest said yes, or ran out of tokens).
- vqa-qwen3.8-27b-think-768: paired win read as a yes/no flag, ties counted half: 0.725 over 100 pairs.

| Method | Detail |
|---|---|
| clip | limit 77 tokens; load 5.7 s; 0.0395 s per image; 0.00051 s per text; peak VRAM 1.82 GB |
| fgclip2-base | limit 196 tokens; load 9.1 s; 0.0462 s per image; 0.00079 s per text; peak VRAM 1.86 GB |
| fgclip2-large | limit 196 tokens; load 7.4 s; 0.0677 s per image; 0.00226 s per text; peak VRAM 3.92 GB |
| longclip | limit 248 tokens; load 4.1 s; 0.0398 s per image; 0.00295 s per text; peak VRAM 2.33 GB |
| vqa-gemma-4-12b-qat-nothink-768-negation | 211 questions, median 0.3 s; no yes/no token 0; scores strictly between 0.05 and 0.95: 110 |
| vqa-gemma-4-12b-qat-nothink-768 | 904 questions, median 0.3 s; no yes/no token 0; scores strictly between 0.05 and 0.95: 277 |
| vqa-google_gemma-4-31b-nothink-768-negation | 215 questions, median 0.3 s, median 0 thinking tokens; no yes/no token 0; scores strictly between 0.05 and 0.95: 8 |
| vqa-google_gemma-4-31b-nothink-768 | 904 questions, median 0.3 s, median 0 thinking tokens; no yes/no token 0; scores strictly between 0.05 and 0.95: 8 |
| vqa-qwen3.8-27b-think-768-negation | 211 questions, median 3.5 s, median 383 thinking tokens; no yes/no token 4; scores strictly between 0.05 and 0.95: 0 |
| vqa-qwen3.8-27b-think-768-retry16384 | 904 questions, median 2.7 s, median 270 thinking tokens; no yes/no token 0; scores strictly between 0.05 and 0.95: 0 |
| vqa-qwen3.8-27b-think-768 | 904 questions, median 2.7 s, median 270 thinking tokens; no yes/no token 2; scores strictly between 0.05 and 0.95: 0 |

Swap check (a caption that belongs to another image), fixed on this set's same-shot pairs:

| Method | Near-duplicate cosine | Swaps flagged | True captions flagged |
|---|---|---|---|
| fgclip2-base | 0.601 | 733 of 804 (91.2%) | 2 of 804 (0.2%) |
| fgclip2-large | 0.653 | 743 of 804 (92.4%) | 1 of 804 (0.1%) |

The bar, set before the run: at least 90% of swaps flagged and at most 2% of true captions, on both datasets.


Part 3, the user's review (lowest 15 true captions per run; passes at 8 wrong):

| Run | Wrong | Unclear | Fine | Not judged | Its "no" answers judged wrong |
|---|---|---|---|---|---|
| vqa-gemma-4-12b-qat-nothink-768 | 9 | 3 | 3 | 0 | 11 of 19 judged (76 in all) |
| vqa-google_gemma-4-31b-nothink-768 | 9 | 2 | 4 | 0 | 3 of 7 judged (7 in all) |
| vqa-qwen3.8-27b-think-768-retry16384 | 7 | 1 | 6 | 1 | 7 of 11 judged (12 in all) |
| vqa-qwen3.8-27b-think-768 | 7 | 1 | 7 | 0 | 7 of 11 judged (11 in all) |


## Warcraft

661 images; 100 edits made of 100 asked (action 16, clothing 16, colour 17, count 17, object 17, side 17).

| Method | Scored as | AUC random | AUC near | AUC edit | Paired win | Edits in lowest 15 | Edits in lowest 5% |
|---|---|---|---|---|---|---|---|
| fgclip2-base | whole | 0.979 | — | 0.579 | 0.740 | 3 / 100 (chance 2.3) | 8 of 33 (chance 5.0) |
| fgclip2-base | sent-min | 0.927 | — | 0.540 | 0.565 | 2 / 100 (chance 2.3) | 4 of 33 (chance 5.0) |
| fgclip2-base | sent-rel | 0.956 | — | 0.542 | 0.605 | 3 / 100 (chance 2.3) | 5 of 33 (chance 5.0) |
| fgclip2-large | whole | 0.977 | — | 0.553 | 0.600 | 5 / 100 (chance 2.3) | 9 of 33 (chance 5.0) |
| fgclip2-large | sent-min | 0.954 | — | 0.519 | 0.595 | 3 / 100 (chance 2.3) | 4 of 33 (chance 5.0) |
| fgclip2-large | sent-rel | 0.979 | — | 0.544 | 0.575 | 2 / 100 (chance 2.3) | 5 of 33 (chance 5.0) |
| vqa-gemma-4-12b-qat-nothink-768-negation | whole | — | — | 0.747 | 0.850 | 14 / 100 (chance 2.3) | 23 of 33 (chance 5.0) |
| vqa-gemma-4-12b-qat-nothink-768 | whole | — | — | 0.749 | 0.820 | 11 / 100 (chance 2.3) | 20 of 33 (chance 5.0) |
| vqa-google_gemma-4-31b-nothink-768-negation | whole | — | — | 0.794 | 0.885 | 13 / 100 (chance 2.3) | 26 of 33 (chance 5.0) |
| vqa-google_gemma-4-31b-nothink-768 | whole | — | — | 0.773 | 0.840 | 11 / 100 (chance 2.3) | 27 of 33 (chance 5.0) |
| vqa-qwen3.8-27b-think-768-retry16384 | whole | — | — | 0.788 | 0.810 | 12 / 100 (chance 2.3) | 27 of 33 (chance 5.0) |

Chance is worked out per row from the pool that row scored. The bar, set before the run: paired win ≥ 0.8, edits in the lowest 5% ≥ 3 × chance, and the user finds at least half of the lowest 15 true captions really wrong.

Paired win by kind of edit (how often the true caption beats its own edit):

| Method | Scored as | action | clothing | colour | count | object | side |
|---|---|---|---|---|---|---|---|
| fgclip2-base | whole | 0.75 (n=16) | 0.75 (n=16) | 0.88 (n=17) | 0.47 (n=17) | 0.82 (n=17) | 0.76 (n=17) |
| fgclip2-base | sent-min | 0.50 (n=16) | 0.62 (n=16) | 0.56 (n=17) | 0.53 (n=17) | 0.65 (n=17) | 0.53 (n=17) |
| fgclip2-base | sent-rel | 0.50 (n=16) | 0.62 (n=16) | 0.79 (n=17) | 0.59 (n=17) | 0.59 (n=17) | 0.53 (n=17) |
| fgclip2-large | whole | 0.56 (n=16) | 0.81 (n=16) | 0.71 (n=17) | 0.41 (n=17) | 0.59 (n=17) | 0.53 (n=17) |
| fgclip2-large | sent-min | 0.50 (n=16) | 0.56 (n=16) | 0.79 (n=17) | 0.59 (n=17) | 0.53 (n=17) | 0.59 (n=17) |
| fgclip2-large | sent-rel | 0.50 (n=16) | 0.56 (n=16) | 0.79 (n=17) | 0.53 (n=17) | 0.59 (n=17) | 0.47 (n=17) |
| vqa-gemma-4-12b-qat-nothink-768-negation | whole | 0.94 (n=16) | 0.81 (n=16) | 0.94 (n=17) | 0.76 (n=17) | 0.94 (n=17) | 0.71 (n=17) |
| vqa-gemma-4-12b-qat-nothink-768 | whole | 0.94 (n=16) | 0.81 (n=16) | 0.88 (n=17) | 0.65 (n=17) | 0.94 (n=17) | 0.71 (n=17) |
| vqa-google_gemma-4-31b-nothink-768-negation | whole | 0.94 (n=16) | 0.94 (n=16) | 0.88 (n=17) | 0.79 (n=17) | 0.97 (n=17) | 0.79 (n=17) |
| vqa-google_gemma-4-31b-nothink-768 | whole | 0.94 (n=16) | 0.81 (n=16) | 0.88 (n=17) | 0.71 (n=17) | 0.91 (n=17) | 0.79 (n=17) |
| vqa-qwen3.8-27b-think-768-retry16384 | whole | 0.88 (n=16) | 0.69 (n=16) | 0.94 (n=17) | 0.82 (n=17) | 0.82 (n=17) | 0.71 (n=17) |

- vqa-gemma-4-12b-qat-nothink-768-negation: said no to 149 of 661 true captions (the rest said yes, or ran out of tokens).
- vqa-gemma-4-12b-qat-nothink-768-negation: paired win read as a yes/no flag, ties counted half: 0.655 over 100 pairs.
- vqa-gemma-4-12b-qat-nothink-768: said no to 39 of 661 true captions (the rest said yes, or ran out of tokens).
- vqa-gemma-4-12b-qat-nothink-768: paired win read as a yes/no flag, ties counted half: 0.615 over 100 pairs.
- vqa-google_gemma-4-31b-nothink-768-negation: said no to 20 of 661 true captions (the rest said yes, or ran out of tokens).
- vqa-google_gemma-4-31b-nothink-768-negation: paired win read as a yes/no flag, ties counted half: 0.680 over 100 pairs.
- vqa-google_gemma-4-31b-nothink-768: said no to 10 of 661 true captions (the rest said yes, or ran out of tokens).
- vqa-google_gemma-4-31b-nothink-768: paired win read as a yes/no flag, ties counted half: 0.640 over 100 pairs.
- vqa-qwen3.8-27b-think-768-retry16384: said no to 20 of 661 true captions (the rest said yes, or ran out of tokens).
- vqa-qwen3.8-27b-think-768-retry16384: paired win read as a yes/no flag, ties counted half: 0.695 over 100 pairs.

| Method | Detail |
|---|---|
| fgclip2-base | limit 196 tokens; load 11.1 s; 0.0229 s per image; 0.00108 s per text; peak VRAM 1.86 GB |
| fgclip2-large | limit 196 tokens; load 5.1 s; 0.0467 s per image; 0.00346 s per text; peak VRAM 3.92 GB |
| vqa-gemma-4-12b-qat-nothink-768-negation | 761 questions, median 0.3 s; no yes/no token 0; scores strictly between 0.05 and 0.95: 414 |
| vqa-gemma-4-12b-qat-nothink-768 | 761 questions, median 0.3 s; no yes/no token 0; scores strictly between 0.05 and 0.95: 141 |
| vqa-google_gemma-4-31b-nothink-768-negation | 761 questions, median 0.4 s, median 0 thinking tokens; no yes/no token 0; scores strictly between 0.05 and 0.95: 12 |
| vqa-google_gemma-4-31b-nothink-768 | 761 questions, median 0.4 s, median 0 thinking tokens; no yes/no token 0; scores strictly between 0.05 and 0.95: 8 |
| vqa-qwen3.8-27b-think-768-retry16384 | 761 questions, median 3.7 s, median 381 thinking tokens; no yes/no token 0; scores strictly between 0.05 and 0.95: 0 |

Swap check (a caption that belongs to another image), fixed on .claude/local/caption-agreement:

| Method | Near-duplicate cosine | Swaps flagged | True captions flagged |
|---|---|---|---|
| fgclip2-base | 0.601 | 568 of 661 (85.9%) | 25 of 661 (3.8%) |
| fgclip2-large | 0.653 | 566 of 661 (85.6%) | 26 of 661 (3.9%) |

The bar, set before the run: at least 90% of swaps flagged and at most 2% of true captions, on both datasets.


Part 3, the user's review (lowest 15 true captions per run; passes at 8 wrong):

| Run | Wrong | Unclear | Fine | Not judged | Its "no" answers judged wrong |
|---|---|---|---|---|---|
| vqa-gemma-4-12b-qat-nothink-768-negation | 0 | 2 | 10 | 3 | 0 of 25 judged (149 in all) |
| vqa-gemma-4-12b-qat-nothink-768 | 0 | 2 | 13 | 0 | 0 of 19 judged (39 in all) |
| vqa-google_gemma-4-31b-nothink-768-negation | 0 | 2 | 9 | 4 | 0 of 15 judged (20 in all) |
| vqa-google_gemma-4-31b-nothink-768 | 0 | 2 | 13 | 0 | 0 of 10 judged (10 in all) |
| vqa-qwen3.8-27b-think-768-retry16384 | 0 | 0 | 4 | 11 | 0 of 6 judged (20 in all) |

