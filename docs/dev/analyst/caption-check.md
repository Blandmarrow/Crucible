# The caption check

**Status: living.**

Phase 5b of M12: a vision model is asked "does this image show: {caption}?", and the
probability of "yes" against "no" in its token logprobs becomes the verdict. This file covers
what 5b-1 built: where a verdict is stored, how it goes stale, how it survives snapshots and
copies, the filter and sort, and which providers may receive images and pass the logprobs
probe. Why VQAScore and which model is recommended are in
[caption-agreement.md](caption-agreement.md); the plan and the user's rulings 6 to 11 are in
[§ 5b of the plan](../analyst-plan/README.md#5b--the-caption-check). The job, the findings,
the panel and the chat action (5b-2 to 5b-4) are not built yet.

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

The job will store the hash of the caption it sent, so a caption edited while the question
was in flight reads as stale when the answer lands.

## The filter and the sort

`caption_match` is one more `ImageFilterParams` field, a plain `str` checked by
`utils.caption_match_clause`, which raises the 400 for an unknown value so all three image
endpoints refuse it identically (the `label_match` pattern). The clause is the **one
expression** 5b-2's health counts will share, so a finding's count and its gallery agree.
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
  caption; if it wrote other pixels, `_forget_unrecorded_verdict` NULLs the hash beside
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

`openai_providers.send_images` is the per-provider switch of ruling 6: NULL follows the URL,
on for a local server and off for a remote one (`not _is_remote`), and it resets to NULL when
the provider's server changes, unless the same edit sets it. `provider_sends_images(row)` reads
it. The caption check will list only providers with it on. It stays apart from
`analyst_privacy`, whose `images` category remains reserved, and it does **not** govern
captioning, which sends images to whatever provider the user picks, as before.

## The logprobs probe

`POST /providers/{id}/probe-logprobs` (`backend/services/logprobs_probe.py`) asks one model one
question about a small image it draws itself and stores
`openai_providers.logprobs_probe[model] = {ok, checked_at, detail, thinking}`, copying the
tool-call probe's rules (`tools.md` § The probe): the double-click guard, the billed budget
check, one deadline, nothing stored when inconclusive, nothing stored if the server changed
meanwhile, and the column cleared with `tools_probe`. Two things differ:

- **It refuses (409) unless `provider_sends_images`**, since the probe itself sends an image.
- **Thinking.** It asks with thinking off first (`reasoning_effort: "none"` and
  `chat_template_kwargs.enable_thinking: false`, cap 8 tokens), without that body if the
  server rejects it, and with room to think (cap 4096) when the reply is cut off or shows
  thinking; `thinking` records which mode answered. The measurement found models that ignore
  every off switch (`caption-agreement.md`).

`backend/ml/yes_no_logprobs.py` holds the question and the read, ported from the harness's
`vqa_ask` for the probe and 5b-2's job to share: it drops tokens up to the last `</think>`,
takes the first yes/no token, and sums yes and no over its `top_logprobs`. When one side is
missing from the top 20, its probability is bounded by the smallest one listed for another
token, so the log-odds stays finite. Never by the listed side itself: a server that lists
only the sampled token would score every answer 0, so that is no reading, and the probe
fails. A call refused with a 4xx is not charged to a billed budget. The fake LLM (`backend/tests/fake_llm.py`) answers "yes" with logprobs
whenever a request asks for them.

## Tests

`test_caption_match.py` (hash, listener, staleness, the four filter values, the 400, the sort,
the AST guard), `test_caption_match_snapshot.py` (snapshot, restore, the failed write, the diff,
the rebuild paths) and `test_logprobs_probe.py` (the switch, the probe's modes and refusals,
`read_yes_no`).
