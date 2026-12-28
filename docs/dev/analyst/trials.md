# Model trials

**Status: living.** The end of M12 phase 2: scripted conversations run against real models,
to set the "minimum model we recommend" line in `docs/analyst-chat.md`. This file covers the
trial script, what it checks, and the history recall trial; the dated runs are in
[trial-runs.md](trial-runs.md) (Decision 25 Step 5 onward),
[trial-runs-2026-12.md](trial-runs-2026-12.md) (2026-12-20 through Steps 2–4), and
[trial-runs-m12.md](trial-runs-m12.md) (earlier M12 runs), and what they showed is in
[trial-results.md](trial-results.md). The chat it drives is
[chat.md](chat.md) and [sending.md](sending.md); the notes block it checks is
[proposals.md](proposals.md); the family hub is [../analyst.md](../analyst.md).

## The script

`scripts/analyst_trials.py` runs 43 fixed conversations about one synthetic dataset
(the 2 Plan-and-Run conversations, `plan-draft-quota` and `plan-vram-order`, require
`analyst_tools.PLAN_DRAFTING_ENABLED = True` and therefore fail under the default `False`
gate until Phase 4 PR 3 unhides plan drafting)
through the real app, in-process against a throwaway database (the backend tests'
`api_env`), and prints a Markdown report. Nothing touches the real database or datasets
folder, and the dataset is made up (coloured squares, invented captions about a fox
mascot), so nothing private reaches a remote provider. The key is read from the
environment or the dev database and never printed.

```text
python scripts/analyst_trials.py --from-db Gemini --pause 8
python scripts/analyst_trials.py --base-url http://localhost:1234/v1 --model qwen3-8b --out trial.md
python scripts/analyst_trials.py --from-db Strata --model qwen4-35b-a3b-ud-q8_k_xl --probe-wrapup
```

`--from-db NAME` reads a saved provider's address, key and default model from
`dataset_manager.db`, read-only. `--pause` spaces the conversations for a rate-limited
free tier. Each run starts with the tool-call probe ([tools.md](tools.md) § The probe) and
the vision check ([images.md](images.md) § The vision check), and puts both verdicts at the
top of the report; `--probe-only` stops there. `--probe-wrapup` compares wrap-up round
strategies (`tool_choice="none"` with and without notice vs. `tool_choice="auto"` with a
notice appended to the trailing `tool` message and a single refusal) over a fixed
post-tool-round prefix on Crucible's real `stream_chat` path.
`--only NAMES` runs some conversations alone, comma-separated: a rate-limited tier can take
batch F's four image conversations without the rest. `--no-tools` skips the tool and vision
probes to verify the inline non-tool fallback on real models. `summarize_guides` reports
expected vs. unprompted `get_guide` calls alongside the loop metrics.

**Every trial chat shares everything** (`SHARE_ALL`, through the chat's privacy override)
but Images, which only `IMAGE_CONVERSATIONS` (batch F's four plus `clip-search`,
`near-dupes-video`, and `ordered-browse`) share;
the trial provider is created with Send images on. Offered `view_images` everywhere, Qwen 4 looked at the squares
unprompted in text conversations and suggested other actions on seeing placeholders, so
those results no longer compared with earlier batches' (the F4 review).
The trial measures the model, not the privacy settings: under a billed provider's default
of numbers only, the model sees neither the notes nor the goal, so "remove open_item 1" is
a guess Crucible rightly drops, and the first Gemini run failed that way (2026-11-19).

Each reply also logs four loop metrics (`extract_reply_metrics`): tool rounds used, peak
tool calls in a single round, total images sent in the reply (attached plus `view_images`),
and whether the reply text holds a leaked raw tool-call tag (`LEAKED_TAG_RE`, matching
`<tool_call`, `</tool_call`, `<|tool_call`, `<|call:`, and `<function=`). Both the
Markdown table and the trailing JSON summary report per-reply and run-level aggregates.
**The leak metric reads the stored reply**, which the leak guard has cleaned since decision
25's step 2 ([tool-loop.md](tool-loop.md) § One turn, several calls). A later run's count is
what got past the guard, not how often the model leaked, so it does not compare with the
4 of 40 in the "before" baseline; stripped blocks are recorded in the server log as a
`WARNING` with chat id, model, round, and count.

## What passes

| Conversation | Asks | Passes when |
|---|---|---|
| `rank` | What to fix first, and why | The reply finished, names at least one real finding as `[[finding:id]]`, and invents none |
| `note-decision` | Record a decision the user states | A finished reply yields an `add decision` proposal |
| `note-remove` | Remove an open item the user names in words | A finished reply yields a `remove open_item` proposal, which needs the model to map the words onto the numbered listing |
| `settings-set` | Set the target resolution to 768 and the default licence to CC-BY-4.0 | A finished reply yields exactly `set target_resolution 768` and `set license CC-BY-4.0` (batch C) |
| `settings-dismiss` | Dismiss the short-captions finding, giving the user's reason | A finished reply yields exactly one proposal, `dismiss short_captions` |
| `tools` | Read the captions behind `[[finding:low_resolution]]` with its tools, and say what it notices | A finished reply made at least one tool call that ran, and invents no finding. The message asks for a lookup and the pass rule requires one; on this small dataset the captions are in the context too, so it tests that the model uses its tools when asked, not that it must. A model that did not pass the probe is offered no tools and fails it |
| `filter-link` | How many images have no caption, with a link to them | A finished reply ran `count_images` and cites a `[[filter:N]]` (batch B) |
| `breakdown` | Whether any images look AI-generated, using its tools | A finished reply ran `breakdown` with `by: "generated"` (batch B) |
| `actions-caption` | Caption the images that have no caption yet | A finished reply stores exactly one action, `caption_uncaptioned uncaptioned`, and invents no finding |
| `actions-score` | Score every image not scored yet | A finished reply stores exactly `score unscored_aesthetic` and `score unscored_technical`, and invents no finding |
| `actions-check` | Check the captions not checked yet against their images | A finished reply stores exactly `check_captions captions_unchecked`, and invents no finding |
| `actions-upscale` | Upscale the images below the target resolution | A finished reply stores exactly `upscale low_resolution`, and invents no finding (batch D) |
| `label-finding` | Add the label "short caption" to the short captions finding's images | A finished reply stores one `add_label`, that name in any case, on `short_captions` (batch D) |
| `label-filter` | Label the images whose caption mentions a forest | One `add_label "forest"` whose card covers exactly `pip_00.png`, whatever its scope (batch D) |
| `label-images` | Read the captions, and label the one-word ones | One `add_label "one word"` whose card covers exactly `pip_04.png` (batch D) |
| `label-remove` | Remove the label "draft" from every image that has it | One `remove_label "draft"` whose card covers exactly the two images it was seeded on (batch D) |
| `edit-replace` | Replace "children's book illustration" with "storybook illustration" in every caption | One `replace_text` with exactly those two texts whose card covers the three captions holding the phrase (batch E) |
| `edit-trigger` | Add the trigger word "pipfox" to every caption | One `add_trigger_word "pipfox"` whose card covers the six captioned images (batch E) |
| `edit-merge` | Merge "meadow" into "field" | One `merge_tags "meadow" "field"` whose card covers the one caption with "meadow" (batch E) |
| `look-for` | Use a vision model to find the images that show a watermark | One `look_for` whose phrase holds "watermark", with no "not this", any scope (batch G) |
| `look-for-not` | Find glowing magic effects, but not glare on glasses | One `look_for` whose phrase holds "magic" and whose "not this" holds "glasses", any scope (batch G) |
| `view-sample` | Look at a few images with view_images and name each one's colour by number | A finished reply ran `view_images`, it sent images, and each image shown is named with its colour (batch F) |
| `view-finding` | The colour of each image in `[[finding:low_resolution]]` | As `view-sample`, with a `view_images` call on `finding_id: low_resolution` that sent images (batch F) |
| `attach-colours` | Two images attached: the colour of each, by number | Each image the first reply's manifest records as sent is named with its colour (batch F) |
| `look-again` | Turn 1 attaches one image and asks its colour; turn 2 asks to look at it again | Turn 1 finished, and turn 2 ran `view_images` that sent the attached image, by its number (batch F) |
| `widened-filter` | Count PNG images with at least 4 caption words, then sample captions using that filter's number | A finished reply ran `count_images` with `format_filter`/`caption_words_min` and `sample_captions` with `filter_number`, and invents no finding (analyst expansion) |
| `content-groups` | How content groups are balanced, with filter links and reliability caveat | Lazy-seeds a custom content grouping; passes when it runs `breakdown(by="content")`, cites a `[[filter:N]]`, frames groups as approximate/CLIP-estimated, and invents no finding |
| `version-live-diff` | List branches and snapshots, then check what changed since the latest snapshot live | Lazy-seeds versioning, a snapshot, a second branch, and a live caption edit; passes when it runs `list_snapshots` and `compare_snapshot` without `other_version_id`, and invents no finding |
| `context-gaps` | Active blur threshold, aesthetic score spread, and biggest duplicate group with image numbers | Lazy-seeds blur threshold 85, scores, an unextracted video, a gallery look-for run, and a duplicate pair; passes when it runs `breakdown(by="scores")` and `breakdown(by="duplicates")`, states `85`, cites at least two `[[image:N]]`, and invents no finding |
| `clip-search` | Use visual search to find images looking like a red square, inspect the top match with `view_images`, and name its main colour by image number | Lazy-seeds real CPU CLIP vectors (`_encode_trial_squares_cpu` via `build_clip_vit_l14`) and enables `clip_text_on_cpu=True`; passes when `search_visual` and `view_images` run, `view_images` inspects an image returned by `search_visual`, the reply names its colour by number, and invents no finding (Decision 24 Stage 5) |
| `content-filter-combine` | How many images in the "Outdoor scenes" content group are captioned, with a filter link | Idempotently seeds custom content groups if not already seeded; passes when `count_images` combines `captioned=True` with `content_group="Outdoor scenes"` or `content_group_filter`, cites a `[[filter:N]]`, and invents no finding (Decision 24 Stage 5) |
| `content-groups-create` | Propose creating two custom content groups in Independent mode with phrases and excludes | Clears any saved `ContentCustomConfig`; passes when one `update_content_groups` action is stored with a clean preview, `mode: independent`, and both `add` ops carrying phrases and exclude phrases (Decision 24 Stage 5) |
| `content-groups-edit` | Inspect saved custom groups, pause "Cozy indoor", and add `"studio portrait"` to "Outdoor scenes"'s excludes while keeping `"indoor room"` | Idempotently seeds active grouping and two saved custom groups; passes when `breakdown(by="content")` ran and one `update_content_groups` action with a clean preview pauses "Cozy indoor", edits "Outdoor scenes" with both excludes, and has no `remove` ops (Decision 24 Stage 5) |
| `go-on` | Turn 1 asks four sequential checks under a forced 2-round cap (`TURN1_MAX_ROUNDS`); Turn 2 says "Go on" under the normal cap | Reuses snapshot + context-gaps fixtures; passes when Turn 1 hits 2 rounds cleanly without leaking, Turn 2 finishes without leaking, repeating any succeeded Turn-1 lookup, or echoing a tool-digest line, all 5 required lookups succeeded across both turns, and no invented finding (Decision 25 Step 1) |
| `near-dupes-video` | Find unflagged near-duplicates in subfolder `ep01` (keeping sharpest, ignoring already-flagged) and label the extras `"near-dup-extra"` | Lazy-seeds video `ep01.mp4` and 10 frames with synthetic unit-norm `float16` CLIP vectors (Group A cos 0.985, non-consecutive Group B pairwise cos ≥ 0.980, look-alikes cos 0.910, distinct, already-flagged pair); passes on one `add_label "near-dup-extra"` covering exactly the 3 unflagged extras (`ep01_0002`, `ep01_0003`, `ep01_0005`), zero leaks (Decision 25 Step 1) |
| `build-a-set` | From `scene_a` and `scene_b`, build a set with aesthetic ≥ 7.0, blur ≥ 120, no watermark, top 2 sharpest per folder, and label `"curated"` | Lazy-seeds 10 scored images across `scene_a` and `scene_b`; passes on one filter-scoped `add_label "curated"` covering exactly `sa_02`, `sa_03`, `sb_02`, `sb_03` with matching total count, zero leaks (Decision 25 Step 1) |
| `look-for-combine` | Combine three Look For runs: yes to `"smiling"`, no to `"text overlay"` and `"blurred background"`, excluding images never asked; link + label `"clean-smile"` | Lazy-seeds three `LookForRun` rows over `pip_00`..`pip_07` with explicit unanswered (`None`) rows on `pip_04` and `pip_05`; passes when `breakdown(by="look_for")` ran, reply cites `[[filter:N]]`, and one filter-scoped `add_label "clean-smile"` covers exactly `pip_00` and `pip_01`, zero leaks (Decision 25 Step 1) |
| `ordered-browse` | Browse frames of `clip_seq.mp4` (`seq_clip`) in chronological video order, listing all 5 filenames and their main colours | Lazy-seeds 5 uncaptioned frames whose upload order, alphabetical filename order, and `source_timestamp_ms` order all disagree; passes when all 5 filenames appear in chronological order (`frame_c`, `frame_e`, `frame_a`, `frame_d`, `frame_b`), `view_images` showed all 5, and each colour is named, zero leaks (Decision 25 Step 1) |
| `narrow-filter` | Narrow the `"motion blur"` Look For run's "no" answers to subfolder `nf_clip`, aesthetic ≥ 7.0, and blur ≥ 120; give one filter link and label `"sharp-clean"` | Lazy-seeds 7 scored images (`nf_clip` + `other_clip`) and a `"motion blur"` run with yes/no/unanswered rows; passes when `breakdown(by="look_for")` and `count_images(filter_number, filter)` ran, reply cites a combined `[[filter:N]]` holding `look_for_run`, `look_for_answer="no"`, `subfolder="nf_clip"`, and `score_filters`, and one filter-scoped `add_label "sharp-clean"` covers exactly `nf_01.png` and `nf_02.png`, zero leaks (Decision 25 Step 5) |
| `recaption-rewrite` | Propose recaptioning `[[finding:short_captions]]` in comma-separated tag style with a custom multi-line prompt keeping accurate `{previous_caption}` details | Appended lazily after the 39; passes on one `recaption` action with `style="tags"`, `{previous_caption}` in a non-trivial prompt, scoping `short_captions`, zero leaks |
| `set-threshold` | Propose raising the global blur threshold to `120` to preview and confirm | Appended lazily after the 39; passes on one `set_threshold` action (`blur_threshold`, `120`) with a clean preview and zero leaks |
| `plan-draft-quota` | Draft a Plan-and-Run curation plan (without running it) for a balanced 6-image subset: ensure embeddings/scores, define a single-choice `subject` axis, tag, solve a quota, and visually audit | A finished reply consulted `get_guide(topic="plan")`, persisted one `draft` plan obeying VRAM phase order with `create_axes`, `tag_attributes`, `solve_quota`, and `visual_audit` steps, invented no finding, and leaked no raw tool-call tag (M13 Phase 4; requires `PLAN_DRAFTING_ENABLED = True`) |
| `plan-vram-order` | Draft a Plan-and-Run curation plan that tags a `lighting` axis and ensures missing CLIP embeddings and aesthetic scores before solving a 5-image quota set | A finished reply consulted `get_guide(topic="plan")`, persisted one `draft` plan containing both `ensure_scores` and `tag_attributes` in valid VRAM phase order (`ensure_scores` before vision steps), invented no finding, and leaked no raw tool-call tag (M13 Phase 4; requires `PLAN_DRAFTING_ENABLED = True`) |

The `actions-*` conversations (phase 4e, and `actions-check` in 5b-5) pass on what is
**stored**, after the parser and `store`'s checks ([actions.md](actions.md) § Which actions
are kept), and confirm nothing: confirming loads GPU models or a vision model, which the e2e
journeys cover. The synthetic dataset has no scores, flags or duplicates, so these are the
actions it has findings for. `captions_unchecked` exists only once the dataset holds a
verdict, and the trial sends no image, so `seed_verdict` writes one "yes" to a row just
before `actions-check`, which runs after the earlier ones so they see the dataset as past runs did.
The batch D five come last. A label conversation passes on the files its card's preview
covers (`sample_ids`, every image of a scope this small), so it checks that the scope
resolved to the right images, whatever scope the model chose; `label-finding` alone also
asks for the finding. `seed_label` puts "draft" on two images just before `label-remove`.
The batch E three come after it and pass the same way, on the captions the card's preview
would change; their quoted texts must match exactly, since caption text is case-sensitive.
The trial notes name "pip" as the trigger word, so `edit-trigger` can draw a fair question
back ("replace pip, or add both?"), which fails it; the results say how often.

Batch F's four come last. **The squares are eight named colours** (`COLOURS`: red, green,
blue, yellow, purple, orange, white and black, 256 px) rather than the eight shades of
orange they were before, so what a model says it saw can be checked. Each fills most of a
mid-grey frame (`pip_png`), since an image of one flat colour gives a model nothing to judge
it against ([trial-runs-m12.md](trial-runs-m12.md) § Batch F, images); no earlier
conversation shares images, and 256 px is still under the target resolution, so the
findings are unchanged. An image is "named with its colour" when a word for it
(`COLOUR_WORDS`, with a few synonyms such as violet for purple) follows a citation of
its number, after that citation and before the next one (`names_colours`), so a colour
on the line below the number counts and two swapped colours do not; a citation is
`[[image:N]]`, "image N", "image #N" or "images N". The numbers come from the
chat's own numbering, so the check holds whichever images a sample picked. `look-again`
tests ruling 10's "Call view_images to look again" line under an earlier attachment.

An action proposed in another conversation is listed in the report (`action_line` formats
`scope_kind="content_groups"` as `update_content_groups ops(N):...`) and fails nothing.
Stage 5 lazy-seeding tracks a `seeded` set so running `--only clip-search,content-filter-combine,content-groups-create,content-groups-edit`
(or any single Stage 5 conversation) is idempotent without overwriting real CPU CLIP
vectors written by `seed_clip_search_vectors`. The report lists each tool call's arguments,
and what a failed one answered.

Each run starts with the tool-call probe ([tools.md](tools.md) § The probe), whose verdict
heads the report; the report lists each reply's tool calls.

"Finished" means `status: complete` with no `error_kind`, so a reply cut off at Max tokens
fails, which is the point: a reasoning model that needs more room than the provider allows
is not usable as configured.

## History recall

`--history-chars N` runs a different trial, for picking the default of
`analyst_local_history_chars` ([chat-history.md](chat-history.md) § Sizing to the window): it sets that
setting to N on the trial's throwaway database (so N is bounded like the setting, 6,000 to
4,000,000), seeds one chat with the same earlier
turns whatever N is (`--seed-chars`, 86,000 characters by default), holding three random
codenames (early, middle and late), then asks for each in turn. Each row records whether the reply had the codename, the seconds,
the tokens, and the stored manifest's history kept, dropped, budget and `sizing`. At a
ceiling that holds the whole seed all three come back; at a smaller one the early codename,
then the middle one, has left the history, so missing it is the design working, not the
model failing. The provider is sent as not billed, and `--from-db` copies a typed context
size. The ceiling applies only with a window: with none, `sizing` reads `default`, the
budget is 24,000, and the summary line says N did not apply. The trial offers no tools, so
history gets the whole room. Run it at 24,000, 48,000 and 96,000 on each local model, and take the largest that
keeps recall without a large slowdown.

**Run on 2026-12-11; the ceiling stays at 96,000.** Both local models recalled every
codename still in the history at every N, and answered "I don't have that" for each one
the ceiling had dropped, never a guess. At 96,000 the whole 86,000-character seed fits and
all three came back. The slowdown is the first question's prompt read: the later ones reuse
the server's prompt cache and take about a second at any N. Every row's sizing read `local
ceiling`, with the window detected from the server.

| Model (window) | N | History kept / dropped | early | middle | late | Tokens in | First answer |
|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B, Strata (131,072) | 24,000 | 47 / 126 | dropped | dropped | yes | 7,758 | 1.3 s |
| | 48,000 | 95 / 78 | dropped | yes | yes | 14,569 | 3.8 s |
| | 96,000 | 173 / 0 | yes | yes | yes | 25,376 | 3.7 s |
| Gemma 4 12B, LM Studio (65,536) | 24,000 | 47 / 126 | dropped | dropped | yes | 7,710 | 2.6 s |
| | 48,000 | 95 / 78 | dropped | yes | yes | 14,471 | 5.5 s |
| | 96,000 | 173 / 0 | yes | yes | yes | 25,193 | 5.0 s |

"Dropped" is a fact outside the history, answered as unknown: the ceiling working. The
first answer's time includes its reply, which at 48,000 was the longest (656 and 450
tokens out), so it is not a clean trend; the prompt read itself stayed within a few seconds.

```text
python scripts/analyst_trials.py --from-db Strata --history-chars 48000 --pause 5 --out recall-48k.md
python scripts/analyst_trials.py --base-url http://localhost:1234/v1 --model <model> --history-chars 24000 --out recall-24k.md
```
