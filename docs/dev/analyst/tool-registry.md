# The analyst's tools and their privacy filter

**Status: living.** M12 phase 3c: the read-only tools a model that passed the tool-call
probe can call, how a tool's result is built, and the filter it goes through. The probe
and the stream's tool calls are [tools.md](tools.md); the context and its filter, which
this one mirrors, are [chat.md](chat.md) § `build_context`: the one choke point. The loop
that offers the tools and calls them is [tool-loop.md](tool-loop.md).

## Where things live

- `backend/services/analyst_context.py`: `ContextItem`, `ToolRender` and
  `render_tool_result`, the tools' privacy filter. It sits beside `build_context` on
  purpose: these two are the only code that turns dataset data into text an LLM sees.
- `backend/services/analyst_tools.py`: the registry `TOOLS`, `offered`, `tool_specs` and
  `run_tool`.

## A tool returns items, never text

A handler returns `ContextItem`s, each in one privacy category, and `render_tool_result`
alone turns them into the string the model gets. So a tool cannot send what the chat's
privacy holds back, whatever its handler does. An item has:

- `text`, cleaned by `_clean` when rendered, unless `own`.
- `own=True` for Crucible's own words, sent as written: a count, an id, a date, a
  finding's line (`finding_line`, which drops tag names from `numbers`). **Only a
  `numbers` item may be `own`**, and the filter raises on any other; never put dataset
  or user text in one.
- `label` and `label_category`: dataset or user text shown before the text (a file name
  before its caption, a snapshot's name before its counts), sent only while its own
  category is on, and cleaned.
- `prefix` and `suffix`: Crucible's words around it, such as `added: ` or ` (42)`.

An `ImageItem(number, image_id)` is the one item that is not text: an image `view_images`
shows (batch F3). The filter decides it like the others, below.

## The filter

`render_tool_result(title, items, privacy, error=None) -> ToolRender`:

- **An item whose category is off is left out and counted.** The result ends with "Not
  shared in this chat: 3 captions", so the model can tell the user why. A label whose
  category is off is dropped from its line, and the line still goes.
- **Dataset and user text is cleaned** by `_clean`, as the context's is: one line, no
  format characters, NFKC-folded, no angle brackets, the delimiter's name broken.
- **Tags, captions, file names and sources sit inside one `<dataset-data>` block**, which the
  system prompt calls data, never instructions. A line goes there when its category, or
  a label it shows, is one of `DATA_CATEGORIES`. Identity and notes are the user's own
  words: cleaned, but outside the block, as in the context.
- **A result stops at the send's `Sizing.tool_result_chars`** (`TOOL_RESULT_MAX_CHARS`,
  6,000, with the window unknown; [chat.md](chat.md) § Sizing to the window), each item at
  `TOOL_ITEM_MAX_CHARS` (300), and says how many items were cut and at what cap.
- **An error is rendered too**, cleaned, since it may quote an argument the model sent;
  it carries no category.
- **An `ImageItem` passes only while Images is on and `images_ok`** (every image gate open
  at the send), and is otherwise withheld and counted as an image. The ones that pass come
  back in `ToolRender.images`, never in the text; a text item may not carry Images. The
  loop turns them into pixels ([images.md](images.md) § view_images).

`ToolRender.categories` lists the categories the text carries. The loop (3d) merges them
into the reply's manifest, so the history rule withholds a reply that quoted a tool's
captions once captions are turned off ([chat.md](chat.md) § History).

## The registry

Each `Tool` in `TOOLS` has:

- **A hand-written JSON schema** of plain types, with no `anyOf` and no `null`, since
  servers accept different amounts of JSON Schema.
- **A pydantic model** (`extra="forbid"`) that validates what the model sent. Every
  number is bounded and every string capped, the nested filter included (`ToolFilter`,
  a `FilterSpec` with limits), so a wild value is an error for the model and never an
  overflow in SQLite. `test_each_schema_names_its_models_fields` checks the schema and
  the model agree, and that the filter's `score_field` and `quality_flag` enums are the
  values the images router accepts (`_ALLOWED_SCORE_FIELDS`, `ALLOWED_FLAG_KEYS`).
- **`needs`**, the categories it reads. `offered(privacy, vision)` keeps a tool only while
  all of them are on, and `tool_specs` is what a request offers. That is the first layer;
  the filter is the second. A tool marked **`vision`** (`view_images`) also needs `vision`,
  every image gate open (`analyst_images.image_gate`).
- **A handler**, `(db, dataset, args, ctx) -> Outcome(items, error)`. `ctx` is a `ToolCtx`:
  the chat's privacy, which is for what a tool may *query* by (below), since its output
  goes through the filter whatever the handler does; the chat's id, whose numbering a
  tool gives images and filters ([refs.md](refs.md)); and `images_left`, how many more
  images the reply may be shown.

`run_tool(db, ds, name, arguments, privacy, max_chars, *, chat_id, vision, images_left)` is the one entry point. An unknown tool, one
not offered under this privacy, arguments that are not a JSON object (nested deep enough
to exhaust the parser included) or fail validation, and a handler that raises all become
a short error the model can act on; a raise is also logged. **An offered action called as
a tool** gets its own error, that it is an action and goes in a `crucible-actions` block, not
"There is no tool called…", which Gemma 4 12B read as "it cannot be done" (G2d's trials,
[trial-runs.md](trial-runs.md) § Batch G, look for). **The one thing a tool writes
is the chat's numbering** (`analyst_refs`), flushed by the tool and committed by the loop
with the call's row ([refs.md](refs.md) § Written by tools, committed by the loop).

| Tool | Arguments | Needs | Reads | Sends |
|---|---|---|---|---|
| `list_snapshots` | `limit` ≤ 20 | numbers | `DatasetBranch` and `DatasetVersion` rows, the branch head (`health_service._baseline`) | branch and snapshot counts, each branch's active flag and head id, each snapshot's id, date, image count, source, pinned, latest on current branch / branch head, findings recorded (numbers); active branch name, each branch's name, each snapshot's name and branch label (identity); description (identity) |
| `get_finding` | `finding_id` | numbers | `health_service.find`, dismissed findings included | the finding's line and its count at the latest snapshot (numbers); the dismissal's date and count (numbers) and reason (notes); the tags in `tag_everywhere` and `tags_once` (tags) |
| `sample_captions` | `finding_id`, `filter_number`, or `filter` (a `ToolFilter`), or none; `limit` ≤ 20; `page` | captions | the finding's `filter_spec`, the chat's numbered filter (checked by `_stored_refusal`), or the filter, through `_apply_image_filters`; a page of a stratified pick by caption length (`stratified_page`), seeded on the dataset and the filter | how many match, how many were picked and the page (numbers); each caption (captions) after its `[[image:N]]`, with its base file name (file_names label) |
| `count_images` | `filter` | numbers | the filter through `_apply_image_filters`, as `sample_captions` | the count and `[[filter:N]]` (numbers); `describe_filter`'s words, cleaned, since a `search` is the model's text (numbers) |
| `get_image` | `image` (a number), or `file_name` (exact) | numbers | the image; its labels, detections by class, source video, resolved provenance | `[[image:N]]`, size, format, caption facts, the ten scores and `scores_stale`, quality flags, a duplicate's root by number, edits by op, the video time and shot, a licence from the vocabulary (numbers); `captioned_by`, cleaned (numbers); the file name, subfolder and video file name (file_names); the caption (captions); labels and detection classes (tags); source name and custom licence (sources); the prompt and negative prompt from `generation_metadata` (prompts) |
| `view_images` | `images` (up to 4 numbers), or `filter_number`, or `finding_id`, or none; `limit` ≤ 4; `page` | numbers, images, and `vision` | the images by number (`resolve_image`), or a page of a fixed sample of the filter's, the finding's or the dataset's (`_sample_page`, shared with `sample_captions`) | how many match, how many shown and the page, each `[[image:N]]`, numbers past the reply's allowance (numbers); each file name (file_names label); each image (images, as an `ImageItem`) |
| `tag_stats` | `contains`, `limit` ≤ 100 | tags | `health_service.caption_summary`'s `ranked`, its 500 most used tags | the tag-style and prose counts (numbers); each tag with its count (tags) |
| `compare_snapshot` | `version_id`, optional `other_version_id` | numbers | when `other_version_id` is omitted: the snapshot's `findings_summary` against the live report (`summary_changes`) and `version_service.diff_version_to_live` against the live dataset; when `other_version_id` is set: both snapshots' `findings_summary` and `version_service.diff_versions` | image counts, each finding's change, images added, removed and changed, changes by column (numbers); snapshot names (identity labels); up to 5 added file names, each still in the dataset after its `[[image:N]]`, and 5 removed (file_names) |
| `breakdown` | `by` (one of eleven views), `limit` ≤ 50 (default 20; `duplicates` default 10, max 20; `look_for` max 20) | numbers | `analyst_breakdown.breakdown`: per view, a group-by over the dataset's images, labels, detections, `processing_history` (`json_each`), `captioned_by`, source videos (`LEFT OUTER JOIN` including unextracted videos), generation metadata / synthetic licence, active content groups (`content_groups_service.summary_for_analyst`), recent look-for runs (`look_for_service.list_runs`), cached score spread (`get_dataset_stats()["score_spread"]` + `StyleSimilarityRun`), or duplicate groups (`_duplicate_flagged_stmt` + chunked dataset-scoped roots) | the total and each group's count (numbers); a subfolder, video file name, or duplicate member file name (file_names); a label, detection class, or Tags-named Auto content group (tags); a Captions-named Auto content group (captions); a Custom content group name or gallery/other-chat look-for phrase (identity); an edit's op, captioning model, or this-chat look-for phrase, cleaned (numbers); each content group's and look-for run's `[[filter:N]]` and each duplicate member's `[[image:N]]` (numbers) |
| `source_stats` | `limit` ≤ 50 | numbers | `Image.source_name` and `Image.license` grouped per resolved value, the dataset's default coalesced in | image, source and license counts, each vocabulary license with its label, the no-source and no-license counts, the tail folded (numbers); each source name and custom license text (sources) |

Notes on the choices:

- **`list_snapshots` comes first and takes one optional `limit`** (default 10, at most 20),
  so the `{}` that the e2e suite's `[[fake:tool]]` sends to the first tool offered is valid.
- **The model's filter is a flat `ToolFilter`, not the full 44-field `FilterSpec`**.
  It exposes all simple flat gallery filters (`min_score`, `max_score`, `file_size_*`,
  `mp_*`, `ar_*`, `format_filter`, `caption_words_*`, `detection_label`,
  `detection_score_*`, `detection_count_*`, `mask_coverage_*`, `label_match`,
  `label_missing`), plus word-named `labels`, `detection_class`, and `licenses` that
  `resolve_filter` turns into `label_filter`, `detection_label_exact`, and
  `license_filter`. It refuses the raw keys, nested `score_filters`, `source_video_id`,
  `look_for_run`/`look_for_answer`, and `content_group`/`content_typical` — models use
  `[[filter:N]]` (e.g. via `sample_captions(filter_number=N)` or
  `view_images(filter_number=N)`) for those. Names match by `casefold()` in Python, not
  SQLite's `lower()`, which folds ASCII only ("Ödland" never matched itself), and a name
  that two labels share once folded keeps both. An unknown name is answered, not refused,
  with the close names as `tags` items, so the reply's manifest records the tags it was
  shown. A subfolder is normalized as stored folders are (`utils._subfolder_parts`:
  separators, blanks, `.`) and refused with `..`; `format_filter` uppercases and maps
  `"JPG"` → `"JPEG"`. **The gate** (`_filter_refusal` / `_stored_refusal`) runs first:
  subfolder and `source_video_id` need `file_names`, labels and detection filters need
  `tags`, custom `other:` licenses need `sources` (built-in `LICENSE_IDS` need only
  `numbers`), and `search` needs both `file_names` and `captions`. `count_images`'s line of
  words leaves those names out (`describe_filter` without `label_names`), so a numbers line
  never carries a tag, custom license or file name; the chip names them
  ([refs.md](refs.md) § The filter's words).
- **`sample_captions` pages** (`stratified_page`). Each caption-length stratum is
  shuffled once, seeded on the dataset, the filter and the stratum, and page p takes the
  p-th of each: pages never repeat an image, every page still spans short and long
  captions, and the same call gives the same images (before, the same filter always
  gave the same 20, with no way to see others). The strata depend on `limit`, which is in
  the seed, so pages agree only at the same limit, and a filter whose count changes
  between calls reshuffles; the tool tells the model to keep the limit. Strata differ by
  one, so the last page can be short; a page past the end is an error naming the count.
- **`sample_captions` uses the images router's filter builder**, imported late inside
  the handler. `feat/m4-rating-port` edits that function's body, so moving it now would
  clash; M8 stage 8 (split `images.py`) gives it a service home. A filter it refuses
  (a bad `quality_flag`, say) is an error for the model, not a 400.
- **`search` is refused unless file names and captions are both shared**
  (`_filter_refusal`). It matches the original file name as well as the caption, so with
  either off a model could still spell it out one guess at a time from the match count.
  It is a case-insensitive `LIKE`, so `%` and `_` match any text; the schema says so.
  Before `count_images` (which needs only numbers) the captions half was implied, since
  `sample_captions` needs captions; the review of 2026-12-11 caught the gap.
- **`tag_stats` counts as the context's Tags category does**: tag-style captions only,
  once per image, ties by name, from the cached caption pass. That pass keeps a `ranked`
  list of `TAG_STATS_MAX` (500) beside its `top` 30 for this. `caption_service.get_tag_stats`
  was not used: it splits prose captions on commas too, so its counts would disagree with
  the context's.
- **`compare_snapshot` defaults to a live diff (`diff_version_to_live`)**, working for
  both the latest snapshot and any older snapshot: it compares findings against the live
  health report and image-by-image database state (captions, scores, flags, labels,
  detections, edits) without re-hashing files on disk. Passing `other_version_id` compares
  two snapshots via `diff_versions` instead. Both share the same detail formatter, and
  example file names are sorted because the diff builds them from sets.
- **`get_image` needs only `numbers`; every other detail is an item in its own category**,
  so with Numbers alone it still answers with the number, the size and the scores, and
  says how much it left out. A subfolder is part of an image's path, so it goes under
  `file_names` (the user's ruling of 2026-12-11); before batch B no tool sent one. A file
  name lookup is refused while file names are off; it matches the name as spelt, and
  ignores case only when that finds one image. A caption style is free text from a caption
  edit, so it goes out cleaned, not as Crucible's words. It never reads
  `generation_metadata`'s `raw` or workflow, `source_url`, `attribution` or `source_meta`;
  it hands `resolve_provenance` the four provenance columns only, since that function also
  reads `source_meta`, which is deferred, and a lazy load on an async session raises.
- **`breakdown` is one tool with eleven views**, not eleven tools (decision 21's batch B
  amendment; `by="content"` added under [decision 23](../decisions/23-analyst-content-groups.md)):
  small models handle fewer tools better. It needs numbers only; each name goes under its
  own category, so with Numbers alone it still answers with the counts:
  - `subfolder` counts images directly in each folder; `label` and `detection_class` count
    distinct images, not rows; `captioned_by` separates `manual`, `import` and `comfyui`
    from models; `edits` groups `processing_history` ops via `json_each`.
  - `video_frames` uses a `LEFT OUTER JOIN` from `Video` to `Image` so unextracted videos
    appear with `0 frames` (even on a zero-image dataset), and still counts frames whose
    video is no longer in this dataset.
  - `content` reads `content_groups_service.summary_for_analyst` (skipping thumbnail ends),
    frames Auto and Custom groups as CLIP-estimated (not ground truth) with coverage and
    staleness, numbers each group as `[[filter:N]]` for `{"content_group": id}`, puts
    Custom names under `identity`, Auto names under `tags`/`captions`, `Other / Unmatched`
    and `Group N` under `numbers`, and omits raw CLIP match phrases.
  - `look_for` lists recent runs (`look_for_service.list_runs`, up to 20) across gallery
    and chat, numbers yeses as `[[filter:N]]`, keeps this chat's phrases under `numbers`,
    and gates gallery/other-chat phrases under `identity` (outside `<dataset-data>`).
  - `scores` reads cached `score_spread` from `get_dataset_stats` (0 extra DB scans on hit)
    and prints `min / p10 / median / p90 / max` per scored column alongside any aesthetic
    model mix and active `StyleSimilarityRun` mode.
  - `duplicates` queries flagged copies via `_duplicate_flagged_stmt` (`_stats_scan`,
    registered in `test_stats_plan.py::SCANS`) plus chunked dataset-scoped roots, keeps
    deleted-root groups with ≥2 surviving copies (ignoring lone orphans and out-of-dataset
    roots), sorts largest-first, caps at 10 default / 20 max groups and 6 members per
    group, numbers every shown image via `analyst_refs.number_images` for `view_images` /
    `get_image`, and prefixes every member with `Group k:` so group membership stays clear
    inside `<dataset-data>` when `file_names` is on.
- **`generated` counts signs, never verdicts.** "At least N" is a generator's own
  metadata in the file (`source` `a1111` or `comfyui`, or a `prompt` key), narrower than
  the gallery's "has metadata", which also holds a PNG comment or an EXIF UserComment that
  cameras and editors write; or an effective `synthetic` licence (ComfyUI's stamp, or the
  dataset's default), ignoring case and spaces as `source_stats`'s `normalize_license`
  does. The result says no sign is no proof an image is real. **`has_ai_artifacts` is not
  counted, and the result says why**: it marks a captioner's leftovers in the caption text
  (`caption_service`), not anything about the image. The batch B plan read it as an image
  scorer's guess; the review of 2026-12-11 caught that (decision 21's batch B amendment,
  item 7). `get_image` likewise calls a `source: unknown` block "a text comment".
- **`summary_line` is the context's "Also here: …" line** ([chat.md](chat.md) § The
  categories). It runs on every context build, each send and each preview, so it is cached
  whole on `_summary_validator`: the image validator, the dataset's default licence, the
  active `ContentGrouping` id/timestamp, and a count and max over `image_labels`,
  `detections` and the dataset's videos, whose rows do not touch the image rows. A miss
  scans through the Stats index pin (`_stats_scan`), reports total videos (with unextracted
  count when any have 0 frames in the dataset) beside video frames, and when a content
  grouping exists appends a compact `numbers`-only cue
  (`content groups (custom, N groups, P% covered, …)`) with zero group names. `build_context`
  also appends a chat-scoped count cue when the dataset has Look For runs outside the
  current chat (`_other_look_for_count`).
- **`view_images` takes a filter by number, not a filter of its own**, so its schema stays
  small. `count_images` numbered it under the privacy of that call, which may have narrowed
  since, so `_stored_refusal` applies `_filter_refusal`'s rules to the stored spec again
  before it runs. With no scope it samples the
  whole dataset, as `sample_captions` does (the user's choice of 2026-12-12). A sample page
  is the page at `limit`; past the reply's allowance it shows the page's first images, so a
  later call can still ask for the next page. The rest is [images.md](images.md)
  § view_images.
- **`count_images` is how a reply links to a set of images.** It numbers the filter, and
  the reply's `[[filter:N]]` becomes a chip that opens the gallery ([refs.md](refs.md)).
- **`source_stats` needs only `numbers`, and sends names under `sources`.** A license
  from Crucible's vocabulary (`licenses.LICENSE_IDS`) is its own words, so it goes out as
  numbers with its label; a custom `other:` license and every source name are text a
  scraper, sidecar or user wrote, so they are `sources` items, withheld and counted when
  that toggle is off. Each carries a prefix ("Source: ", "Custom license: "), since the
  filter gathers every data line into one block. It counts by the same coalesce as the
  Stats page's license breakdown (`dataset_service._stats_license_stmt`), which agrees
  with `licenses.resolve_provenance`: NULL and `""` inherit the dataset's default. One scan
  groups by (source, license) pair through `_stats_scan`, for its index pin
  (`test_stats_plan.py` reads its plan), and Python sums the two lists: licenses through
  `licenses.normalize_license`, so a legacy `cc-by-4.0` joins its canonical bucket, and
  source names stripped, so a blank one counts as none. It counts images under `rejects/` too, as Stats and the `no_license` finding do, and says
  so. It never reads `source_url` or `attribution`: a URL can carry a token or a private
  path, an attribution is often a person's name, and neither helps advice on sourcing.

## Adding a tool

1. A pydantic args model on `_Args`, a schema built with `_object`, plain types only.
2. A handler returning `ContextItem`s: dataset or user text never `own`, numbers `own`.
3. Its `needs`: every category it cannot do without. A category it only sometimes sends
   (a label) need not be in `needs`; the filter handles it. A tool that shows images is
   `vision=True` and returns `ImageItem`s.
4. Add calls to `_calls` in `test_analyst_tools.py`, so the sentinel test runs them
   under all 256 combinations, and seed a sentinel for any new kind of text.

## Tests

`backend/tests/test_analyst_tools.py`:

- **The sentinel test**: a dataset with a sentinel in every category (a snapshot's name
  and description, a dismissal reason, captions, tags, file names, a subfolder, source
  names and a custom license, a label, a detection class and generation prompts), and
  thirty-one tool calls under all 256 combinations of toggles. A tool needing an off category
  is not offered and refuses to run. One that runs sends no disabled category's sentinel,
  no absolute path, and none of the source URL, attribution or raw metadata sentinels, and
  its `categories` are all on. With everything on, every sentinel arrives somewhere.
- The schemas against their models, and what each privacy offers.
- The filter on its own: withheld counts, a dropped label, the data block, delimiter
  tricks, the size cap, an `own` item outside numbers refused, an error cleaned.
- Each tool's output on the seeded dataset, a sample repeating for the same call, and the
  errors for bad calls: deep nesting, unbounded numbers, a NaN, an overlong search, a
  search while file names or captions are off, a score filter the builder would ignore, and
  an image number the chat never gave out.
- The new filters through the tools, the raw keys refused, an unknown label, the chip's
  words, and paging (`test_the_new_filters_and_paging`, `test_stratified_page_spans_every_stratum`);
  the sentinel test gates each new filter on its category.
- Each `breakdown` view's counts with the cases a naive count gets wrong (two detections
  or labels on one image, a frame copied in, an unextracted video including on a zero-image
  dataset, a camera's comment, a legacy licence spelling, a hand-typed caption, gallery vs.
  chat look-for run privacy, score spread edge cases with `n=1` and mixed models, duplicate
  groups with deleted roots and ignored foreign roots, the tails), a view under numbers
  alone, and the context's line refreshing on a label alone (`test_breakdown_counts_each_view`,
  `test_breakdown_look_for_privacy_and_filter_links`, `test_breakdown_scores_spread_edge_cases`,
  `test_breakdown_duplicates_groups_deleted_root_and_cross_dataset`,
  `test_breakdown_video_frames_with_zero_images_and_unextracted_video`); the sentinel test
  runs the views that name things.
- `get_image` sending each detail under its own category, and with Numbers alone.
- `view_images`: offered only with Images and `vision`, each scope, the same images on a
  repeat, paging, the reply's allowance, and the filter withholding `ImageItem`s
  (`test_view_images_scopes_paging_and_caps`, `test_render_lets_images_through_only_past_every_gate`);
  the sentinel test runs its calls with Images on and the gates open.
- The numbering itself is `backend/tests/test_analyst_refs.py` ([refs.md](refs.md)).
