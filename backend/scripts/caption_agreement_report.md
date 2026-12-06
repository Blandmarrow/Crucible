# Caption agreement run (2026-12-06)

The output of `caption_agreement.py report` for M12 phase 5a, numbers only: the captions and
file paths stayed in the work folder outside the repo. What the numbers mean, the user's review
of the flags and the verdict are in `docs/dev/analyst/caption-agreement.md`. VQAScore
(`vqa-qwen3.8-27b-think-768`) was asked only about the true and edited captions, so its swap
columns are empty. Its answers are yes or no to the fifth decimal place: its paired win is
0.86 with those decimals and 0.725 without (the line under the tables); the user ruled the
score be read as written, with the decimals. Among the pairs it said no to, the order also comes from those
decimals, so its "lowest 15" column says little; read its "lowest 5%" column and its count of
flags instead.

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
| vqa-qwen3.8-27b-think-768 | whole | 0.71 (n=17) | 0.94 (n=16) | 1.00 (n=16) | 0.94 (n=17) | 0.88 (n=17) | 0.71 (n=17) |

- vqa-qwen3.8-27b-think-768: said no to 11 of 802 true captions (the rest said yes, or ran out of tokens).
- vqa-qwen3.8-27b-think-768: paired win read as a yes/no flag, ties counted half: 0.725 over 100 pairs.

| Method | Detail |
|---|---|
| clip | limit 77 tokens; load 5.7 s; 0.0395 s per image; 0.00051 s per text; peak VRAM 1.82 GB |
| fgclip2-base | limit 196 tokens; load 4.2 s; 0.0371 s per image; 0.00082 s per text; peak VRAM 1.86 GB |
| fgclip2-large | limit 196 tokens; load 5.2 s; 0.0638 s per image; 0.00133 s per text; peak VRAM 3.92 GB |
| longclip | limit 248 tokens; load 4.1 s; 0.0398 s per image; 0.00295 s per text; peak VRAM 2.33 GB |
| vqa-qwen3.8-27b-think-768 | 904 questions, median 2.7 s, median 270 thinking tokens; no yes/no token 2; scores strictly between 0.05 and 0.95: 0 |
