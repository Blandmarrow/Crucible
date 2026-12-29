# The caption check

**Status: living.**

Phase 5b of M12: a vision model is asked "does this image show: {caption}?", and the
probability of "yes" against "no" in its token logprobs becomes the verdict. This file covers
what 5b-1 to 5b-3 built: where a verdict is stored, how it goes stale, how it survives
snapshots and copies, the filter and sort, which providers may receive images, and the two
health findings. The probe and the job that asks are in
[caption-check-job.md](caption-check-job.md); the UI that runs and shows it, and 5b-5's live
check with a real model, are in [caption-check-panel.md](caption-check-panel.md). Why VQAScore and which model is recommended are in
[caption-agreement.md](caption-agreement.md); the user's rulings, numbered as the code cites them, are
[decision 21's phase 5 amendment](../decisions/21-dataset-analyst-phases.md). The chat action that
runs it, `check_captions` (5b-4), is in [action-kinds.md](action-kinds.md#check_captions).

## Storage

Five nullable columns on `Image`, all NULL until a check runs:

| Column | Holds |
|---|---|
| `caption_match_verdict` | `yes` or `no`, from the log-odds' sign |
| `caption_match_logodds` | log P(yes) − log P(no), the sort key |
| `caption_match_model` | the configuration asked: model, thinking off or on, image side |
| `caption_match_hash` | `caption_hash` of the caption **as sent** |
| `caption_match_at` | when it was answered |

**None is named `*_score`, on purpose.** `utils.score_columns` is suffix-derived, and it feeds
the quality job's `scores_stale` clear predicate: a column the quality job cannot refresh
would make the bit impossible to clear. It would also enrol them in the score guards of
`test_video_lineage_mirrors.py`.

`Image.caption_hash` is `utils.caption_hash(caption_text)`, a 16-hex sha256 of the raw text,
kept by the same `caption_text` set-listener as `caption_token_count` (hash first, since it
cannot fail). Migration `c7e5b2a9d4f1` backfills it in Python with no skip-on-failure, unlike
the token count's. A Core `update(Image)` writing `caption_text` would skip the listener; none
exists, and `backend/tests/test_caption_match.py` has an AST guard that fails CI on one (blind
only to a `**spread` built elsewhere).

## Stale is a comparison, never a flag

A verdict is stale when `caption_match_hash IS NOT caption_hash` (null-safe). Two things make
it so, and nothing has to remember to:

- **A caption edit** changes `caption_hash` through the listener. Editing the caption back
  makes the verdict current again, which is correct: it judged that text.
- **A pixel rewrite** NULLs `caption_match_hash` in `utils.record_in_place`, the single writer
  every in-place rewrite already goes through (PM-010's AST guard). The verdict stays on show.

The job stores the hash of the caption it sent, and drops an answer whose row was written
while the question was out (§ The job in [caption-check-job.md](caption-check-job.md)), so a mid-check edit never gets a verdict it was not
asked about.

## The filter and the sort

`caption_match` is one more `ImageFilterParams` field, a plain `str` checked by
`utils.caption_match_clause`, which raises the 400 for an unknown value so all three image
endpoints refuse it identically (the `label_match` pattern). The clause is the **one
expression** the health counts share, so a finding's count and its gallery agree.
Every value requires a caption (`caption_text != ""`, the `captioned` filter's own test):

| Value | Selects |
|---|---|
| `no` | a **current** "no": a stale "no" is not one (the user's ruling of 2026-12-07) |
| `unchecked` | no verdict |
| `stale` | a verdict whose hash no longer matches |
| `needs_check` | unchecked or stale |

`FilterSpec` carries it as a `Literal`, the analyst tools' `_FILTER_SCHEMA` as an enum, and
`filterLink.ts` as the `captionMatch` Kind. Sorting by `caption_match_logodds` is nulls-last
in both directions and unindexed (`test_image_sort_plan.py`'s `UNINDEXED`), a triage sort
like the frame-lineage ones; ascending puts the likeliest mismatches first.

## Snapshots and rebuild paths

`VersionImageState.caption_match` mirrors the five columns as one JSON dict
(`version_service.caption_match_mirror`): `{}` for unchecked, else `{verdict, logodds, model,
hash, at}`. It is nullable with no default, as `detections` is: NULL means "not recorded" (a
snapshot from before the column), and a restore leaves that image's verdict alone. The five
columns sit in `NOT_MIRRORED` naming this mirror; `caption_hash` sits beside
`caption_token_count`, since a restore re-derives it.

- **Restore** writes the mirror back after `caption_text`, through `caption_match_columns`.
  A NULL mirror leaves the verdict, which then reads as stale if the restore changed the
  caption; if it wrote other pixels, `_forget_unrecorded_verdict` NULLs `caption_match_hash`
  (and rotates `pixel_tag` when `state.attributes` is NULL, `docs/dev/attributes.md`) beside
  `clear_embeddings`, as `record_in_place` would.
- **The five columns are `_PIXEL_QUALIFIERS`**, so a restore whose file write failed puts
  the pre-restore verdict back with the pixels it describes (PM-032's class). The caption
  keeps the snapshot's text, so a verdict for the other caption reads as stale.
- **The diff** compares verdict, model and log-odds, only when both sides recorded them, and
  sends summary strings (`"no -2.31 · <model>"`, `"unchecked"`) that `DiffModal`'s generic row
  renders. The hash and the time are mirrored, not diffed: a re-check with the same answer,
  or a caption edit, changes them without changing the judgement.
- **Copies carry them**, since pixels and caption travel together: `duplicate_dataset`'s
  on-disk branch and `batch_copy_dataset` copy the columns, its snapshot branch unpacks the
  mirror. Derivatives (crop, upscale, LUT, detection crop, inpaint) do not.

`backend/tests/test_caption_match_snapshot.py` holds the structural guard over these sites
and the behavioural tests.

## Which providers may receive images

`openai_providers.send_images` is the per-provider switch of ruling 6 (and Decision 28): NULL follows the URL,
on for a local server and off for a remote one (`not _is_remote`), and it resets to NULL when
the provider's server changes, unless the same edit sets it. `provider_sends_images(row)` reads
it. Captioning (`/run`, `/pipeline`), the caption check, Look for, Attribute Tagger, Visual
Audit, and Analyst Chat (`images.md` § The gates) all refuse providers with it off. It stays
apart from `analyst_privacy`, whose defaults key on `billed`, not on remoteness: since batch
F1 that column's `images` category is the user's word on whether the chat may send images, and
the chat reads this switch as a gate on top of it ([images.md](images.md) § The gates).
Vision jobs also refuse models whose `vision_probe` only passed the `256 px` fallback while
`failed_px` still matches the provider's current probe size (`vision_probe_capped_px`).

## The findings

`caption_mismatch` (warn, "Captions that may not match their images", the `no` filter) and
`captions_unchecked` (info, `needs_check`), both fixed on the Captioning page. Both are
absent until the dataset has any verdict, stale or not, since there is no run table to ask:
`health.md` § the catalogue.

## Tests

`test_caption_match.py` (hash, listener, staleness, the four filter values, the 400, the sort,
the AST guard), `test_caption_match_snapshot.py` (snapshot, restore, the failed write, the diff,
the rebuild paths) and `test_health_findings.py` (the two findings). The job's and the probe's
tests are in [caption-check-job.md](caption-check-job.md), the panel's in
[caption-check-panel.md](caption-check-panel.md).
