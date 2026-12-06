# Caption agreement run (2026-12-06)

The output of `caption_agreement.py report` for M12 phase 5a, numbers only: the captions and
file paths stayed in the work folder outside the repo. What the numbers mean, the user's review
of the flags and the verdict are in `docs/dev/analyst/caption-agreement.md`. VQAScore
(`vqa-qwen3.8-27b`) was asked only about the true and edited captions, so its swap columns are
empty. Among the pairs it said no to, the order comes from differences in the fifth decimal
place, so its "lowest 15" column says little; read its "lowest 5%" column and its count of
flags instead.

804 images; 100 edits made of 100 asked (action 17, clothing 16, colour 16, count 17, object 17, side 17).

| Method | Scored as | AUC random | AUC near | AUC edit | Paired win | Edits in lowest 15 | Edits in lowest 5% |
|---|---|---|---|---|---|---|---|
| clip | whole | 0.978 | 0.836 | 0.506 | 0.670 | 2 / 100 | 5 of 40 |
| clip | sent-min | 0.891 | 0.710 | 0.478 | 0.530 | 2 / 100 | 3 of 40 |
| clip | sent-rel | 0.900 | 0.742 | 0.521 | 0.510 | 1 / 100 | 5 of 40 |
| fgclip2-base | whole | 0.997 | 0.942 | 0.588 | 0.750 | 6 / 100 | 7 of 40 |
| fgclip2-base | sent-min | 0.948 | 0.820 | 0.524 | 0.580 | 3 / 100 | 7 of 40 |
| fgclip2-base | sent-rel | 0.953 | 0.844 | 0.511 | 0.540 | 1 / 100 | 4 of 40 |
| fgclip2-large | whole | 0.996 | 0.940 | 0.583 | 0.770 | 5 / 100 | 11 of 40 |
| fgclip2-large | sent-min | 0.962 | 0.846 | 0.510 | 0.555 | 3 / 100 | 5 of 40 |
| fgclip2-large | sent-rel | 0.962 | 0.860 | 0.481 | 0.525 | 1 / 100 | 4 of 40 |
| longclip | whole | 0.991 | 0.882 | 0.540 | 0.740 | 2 / 100 | 4 of 40 |
| longclip | sent-min | 0.891 | 0.743 | 0.523 | 0.550 | 3 / 100 | 11 of 40 |
| longclip | sent-rel | 0.930 | 0.801 | 0.515 | 0.560 | 1 / 100 | 5 of 40 |
| vqa-qwen3.8-27b | whole | — | — | 0.832 | 0.860 | 14 / 100 | 37 of 40 |

Chance: 1.9 edits in the lowest 15 and 5.0 in the lowest 5%. The bar: paired win ≥ 0.8, edits in the lowest 5% ≥ 3 × chance (15), and the user finds at least half of the lowest 15 true captions really wrong.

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
| vqa-qwen3.8-27b | whole | 0.71 (n=17) | 0.94 (n=16) | 1.00 (n=16) | 0.94 (n=17) | 0.88 (n=17) | 0.71 (n=17) |

- vqa-qwen3.8-27b: said no to 11 of 802 true captions.

| Method | Detail |
|---|---|
| clip | limit 77 tokens; load 6.0 s; 0.0499 s per image; 0.00117 s per text; peak VRAM 1.82 GB |
| fgclip2-base | limit 196 tokens; load 4.2 s; 0.0341 s per image; 0.00048 s per text; peak VRAM 1.86 GB |
| fgclip2-large | limit 196 tokens; load 4.9 s; 0.0753 s per image; 0.00328 s per text; peak VRAM 3.92 GB |
| longclip | limit 248 tokens; load 4.0 s; 0.0478 s per image; 0.00139 s per text; peak VRAM 2.33 GB |
| vqa-qwen3.8-27b | 904 questions, median 2.7 s, median 270 thinking tokens; no yes/no token 2; scores strictly between 0.05 and 0.95: 0 |
