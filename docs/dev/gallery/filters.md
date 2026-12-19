# Gallery filters and sorting

This file covers the gallery's filter bar and sort dropdown: the toolbar's two flex groups, the filter row with its Filters panel, pins and chips, each filter control and what it persists, and `SORT_OPTIONS` with the server's `_ALLOWED_SORT_FIELDS` allowlist and nulls-last ordering. How the filters persist and what **Reset filters** clears is `docs/dev/gallery/state.md`. Part of the Gallery family; the hub, `docs/dev/gallery.md`, routes from a code path to the file that owns it.

## Gallery filters

`GalleryPage` supports the following filter controls. What each one sends is one row of the
shared `GET /images/` param contract in `docs/dev/image-filters.md`; this section is the UI
side only.

**The toolbar is two flex groups, not one wrapping row**, so a growing filter side cannot
displace the actions: a filter group (`flex: 0 1 auto`, `minWidth: 0`, `position: relative`)
and an action group (`flex: 0 0 auto`: Select all, Renumber, **Add images**, led by a
**Subfolder** button that opens the create-subfolder input while the dataset has no
subfolders, and so no subfolder sidebar). The row centres both groups as one cluster, and
each centres its own wrapped lines. `minWidth: 0` lets the filters shrink instead of shoving
the actions off the row. The `auto` basis decides the *line break* — flex breaks lines on the
basis, not on the grown width — so the groups share row 1 only when both fit at full width;
a small fixed basis (420) once let the actions hold row 1 at every width and squeezed the
filters into a 400 px column four rows deep. The `position: relative` is the Filters panel's
positioning box (§ The filter row).

### The filter row

The M12 review pass (ruling 7) tidied the row: **search, sort and the caption filter always
stay on it**; the seven filters in `FILTER_KEYS` (`constants/galleryOptions.ts`: quality,
license, frames, objects, labels, scores, content) sit behind **Filters · N** (`FiltersPanel.tsx`), N
counting the active ones, each with a **Pin to row** toggle whose pins are per dataset, kept
in `gallery-state-<dataset id>` beside the filter values; and Upload, Import folder and Rescan fold into **Add images**
(`AddImagesMenu.tsx`).

- **One table describes the six.** `GalleryPage`'s `filterDefs` gives each key `available`
  (frames needs videos, labels a vocabulary), `active` and its chip labels; the count, the
  chips, both Clear alls and the panel's sections are all read off it, so they cannot disagree.
  It is **data only** — how a chip clears is `clearChip(key, index)`, called on click — because
  a table of closures that reach `dropScrollRestore` reads to the `react-hooks/refs` lint as
  touching refs during render.
- **"Active" is a committed, non-empty value**, not "differs from the Settings default": a
  default quality flag still hides images, so it gets a chip and counts. Objects reads the
  committed `detectionLabel`, so its chip follows typing by the debounce window.
- **Each control renders in exactly one place.** `renderFilterControl(key, "row" | "panel")`
  draws the real control on the row when the key is pinned (and available) and in the panel
  otherwise, where a pinned key shows only "On the filter row.". Two copies would hold two
  drafts of one filter (and break Playwright's strict mode). Scores is the one split control:
  its chips are on the row either way, and the add-form goes wherever the key is.
- **The controls are props only** (`components/gallery/FilterControls.tsx`, no `useState`):
  they move between the row and a panel that unmounts on close, so local state would be lost on
  each move — and a debounced pair split across a remount is PM-012 again.
- **Chips and the two clears.** An engaged filter that is not on the row is a `FilterChip`
  whose × is named `Remove filter: <label>`, the link chip's pattern; score chips keep
  `title="Remove filter"`, which the e2e suite counts them by. **Clear all**
  (`clearAllFilters`) empties the six and `linkFilter` and leaves search, sort and captions;
  **Reset sort and filters** is `handleResetFilters`, still "Reset filters" in these docs
  (`docs/dev/gallery/state.md` § Reset filters). Both keep the pins.
- **Pins** are `pins: FilterKey[]` in the blob (`docs/dev/gallery/state.md` § What the blob
  holds), layout rather than a filter: no debounce, no `filterParams`, no query key, and the
  `?filter=` link leaves them alone. A pin for an unavailable filter is kept and draws nothing.
- **Adding a filter** is a new key at the end of `FILTER_KEYS` plus its `FILTER_TITLES`
  entry, `filterDefs` row, `clearChip` and `renderFilterControl` cases and a line in
  `clearAllFilters` and `handleResetFilters`, besides the persistence edits every gallery
  filter needs. **Never rename a key**: a pin stores it, and a renamed key silently unpins it.
- **Add images** keeps the file input in the toolbar, not in its panel: the panel unmounts on
  close, and a chooser has to report back to a mounted input. Its upload destination,
  `uploadSubfolder`, still follows the sidebar's subfolder, and the menu's own **Upload
  into** select, drawn when the dataset has subfolders, changes it.

### Each control

- **Search bar** — debounced 350 ms; passes `search` param to `GET /images/`; filters by filename OR caption text (case-insensitive); has a clear (×) button when set, which clears **both** halves of the debounced pair synchronously and calls `resetPage()`. State is the committed `search` (never the `searchInput` draft), persisted in `gallery-state-${datasetId}` alongside `licenseFilter` and cleared by **Reset filters**. A restored value seeds `searchInput` *and* `search` from one local — see `docs/dev/gallery/state.md` § The debounce rules for why seeding one half alone re-creates PM-012.
- **Caption filter** — All / Captioned / Uncaptioned.
- **Quality flag** — dropdown labelled *All quality*, then eight *Flagged: …* entries — blurry (`is_blurry`), noisy (`is_noisy`), near-uniform (`is_uniform`), watermark (`has_watermark`), duplicate (`is_duplicate`), NSFW (`is_nsfw`), AI artifacts (`has_ai_artifacts`), rejected by a run's gate (`gate_rejected`). All values map directly to the `quality_flag` param, which validates them against `utils.ALLOWED_FLAG_KEYS`.
- **Score filters** — multi-chip system: each active filter is a `{field, min?, max?}` chip with a × remove button. An "Add score filter" form lets the user pick any of the 9 score fields and enter optional min/max bounds. Multiple chips are combined as AND conditions via the JSON-encoded `score_filters` param. The older single `score_field`/`min_score`/`max_score` params are not used by GalleryPage (retained only for StatsPage FilteredImagesModal backward compat).

  Persisted in `gallery-state-${datasetId}` alongside `licenseFilter` and cleared by **Reset filters**. What is stored is the **chip array as the component holds it** — string `min`/`max`, where `""` means "no bound" and is not `0` — never `scoreFiltersParam`, whose `parseFloat` pass has already collapsed that distinction (and which is a JSON string already, so storing it would re-introduce the double-encoding `utils/galleryNav.ts` warns about). On read it goes through the module-local `sanitizeScoreFilters`: an array, each entry an object whose `field` is in `SCORE_FIELDS` and whose bounds are `""` or survive `parseFloat`, with bound-less entries dropped because `applyScoreFilter` structurally cannot create one. The failure it guards is **a lying chip, not an empty grid** — unlike an unknown `licenseFilter` id, an unrecognised score field is skipped by the backend's decode loop, whose `except … pass` then abandons the rest of the list, so the bad chip filters nothing *and* silently stops the chips after it from applying. Unlike the label bounds check below, this runs in the `useState` **initializer** rather than during render: `SCORE_FIELDS` is compiled in, so "valid at mount" is "valid forever", whereas the label vocabulary is fetched and can change mid-session. A render-phase version would also need an exact is-anything-invalid loop guard (the sanitizer returns a fresh array each call) and its `setPage(1)` + `dropScrollRestore()` companions would re-create the restore loss persisting these chips exists to remove.
- **Detection label** — text input with icon prefix, debounced 350 ms; passes `detection_label` to `GET /images/`; uses a correlated `EXISTS` subquery against the `detections` table matching `label ILIKE '%...%'`; has a clear (×) button when set, clearing both halves of the pair. Same shape and same seeding rule as the search bar above: the committed `detectionLabel` is persisted in `gallery-state-${datasetId}`, cleared by **Reset filters**, and restored into `detectionLabelInput` as well as `detectionLabel`.
- **Subfolder filter** — see `docs/dev/gallery/subfolders.md`; passes `subfolder` query param to `GET /images/`.
- **License filter** — single-select dropdown over the curated vocabulary, a "Missing license only" entry, and a "Used in this dataset" optgroup of the free-text `other:` licenses actually recorded there (`hooks/useCustomLicenses`). `""` means no filter; the `MISSING_LICENSE` sentinel (`"__missing__"`, in `constants/galleryOptions.ts`) sends `license_missing=true`; anything else is sent as a one-element `license_filter` JSON array. A restored `other:` filter that is no longer in use keeps its own option, or the `<select>` would render no option for the filter it is applying. See `docs/dev/provenance.md` for the effective-license semantics and `docs/dev/provenance-api.md` for why `""` behaves differently here than in the export filters.
- **Frames-from filter** — the panel's **Source video** section (key `frames`), a "Frames from *filename*" dropdown, available **only when the dataset has videos** (the same "look untouched for image-only datasets" rule `VideoStrip` follows), sending `source_video_id` to `GET /images/`. It answers a question the subfolder sidebar cannot: curation moves, renames and re-files frames, at which point the extraction subfolder stops being a handle, while `Image.source_video_id` does not move. State lives in `frameVideoId`, is persisted in `gallery-state-${datasetId}` alongside `licenseFilter`, is cleared by **Reset filters**, is cleared by an incoming `?subfolder=` deep link (which would otherwise intersect it and show an empty grid — see `docs/dev/video/ui.md` § Frame lineage and the gallery deep link), and self-clears once `["videos", datasetId]` resolves without a match (a deleted video would otherwise leave a permanently empty grid behind a blank `<select>` — the same guard `licenseFilter`'s vocabulary bounds-check provides). Deep-linked from the video detail page and the image detail lineage row; see `docs/dev/video/ui.md` § Frame lineage and the gallery deep link.
- **Label filter** — pinned to the row, a `LabelPicker` dropdown (`docs/dev/menus-popovers.md` § Anchored popovers); in the Filters panel, its body `LabelCheckList` drawn in place, without autofocus. Either way it lists the vocabulary (from `useLabels`, one app-wide cache entry), each row carrying the dataset-scoped count from `GET /labels/counts`, with an **Any/All** segmented toggle that only appears once two or more are ticked and an **Unlabelled** toggle in the panel footer. It replaced a chip per vocabulary entry, which cost the toolbar permanent width for every label anyone ever defined; the collapsed trigger summarises what is on (`name +N`, `·All` for the intersection, `Unlabelled`) and is outlined in `--accent` while engaged, since a filter behind a closed panel is otherwise invisible. The whole control is hidden when the vocabulary is empty, so the filter bar gains nothing until a label exists. Ticking a label clears **Unlabelled** and vice versa — the backend 400s on the unsatisfiable pair. The picker is a pure view: every semantic below lives in `GalleryPage`.
  - **Persistence.** State is `labelFilter: string[]` / `labelMatch` / `labelMissing`, persisted in `gallery-state-${datasetId}` alongside `licenseFilter` (which means **six** edits, see `docs/dev/labels/ui.md` § GalleryPage persistence: the six edits) and cleared by **Reset filters**. Ids, not names, because the blob outlives a rename.
  - **Bounds check.** The filter is bounds-checked against the vocabulary so an id whose label was deleted is dropped rather than silently showing an empty grid — the `licenseFilter` precedent. That check is derived **during render**, gated on `useLabels().isLoaded` (the `frameVideoId` guard above is the same shape), not latched behind a mount-once ref: a ref never reconciled an empty vocabulary, and never reconciled a label deleted later in the session. See `docs/dev/labels/ui.md` § Bounds-checking a persisted label filter.
- **Content group filter** (`content` key, Decision 22) — always available in **Filters** (and pinnable to the row) so users can open **Edit groups…** (`ContentGroupsModal`) even before grouping. Offers a group dropdown with live counts (`content-group-select`), a **Typical** selector (`All of the group` / `Most typical 25%` / `Least typical 25%`), and **Edit groups…**, which reads **Set up groups…** while the dataset has no grouping (`ContentGroupControl` in `FilterControls.tsx`, props-only). When unpinned and active, the filter row renders a `FilterChip` plus an inline `Typical` select beside it so one-click quarter narrowing works without pinning. State is `contentGroupId` / `contentTypical`, persisted in `gallery-state-${datasetId}`, cleared by **Clear all** and **Reset filters**, and bounds-checked during render against `contentGroupKeys.summary(datasetId)` (auto-clearing a replaced group with a toast; regrouping from Gallery's own modal remaps by group name instead). See `docs/dev/analyst/content-groups.md`.
- **Caption token / word filters** (`caption_tokens_min`/`caption_tokens_max`, `caption_words_min`/`caption_words_max`) — used by StatsPage's caption-length/token histograms (`FilteredImagesModal`) to drill into a bucket. Semantics are min-inclusive, max-exclusive; an empty caption counts as 0. The token filter is **pure SQL** over the persisted `func.coalesce(Image.caption_token_count, 0)` column (kept in sync by the `caption_text` listener — see `docs/dev/shared-utilities.md`), so normal `ORDER BY`/`OFFSET`/`LIMIT` paging applies. (It previously fetched a capped 5,000-row set and re-tokenized in a thread; that cap and the in-Python BPE pass are gone.)

## Sorting

The dropdown is driven by `SORT_OPTIONS` in `frontend/src/constants/galleryOptions.ts`, each entry a `{label, sort, order}` triple. **Append only, never insert**: `sortIdx` is persisted as an *index* into that array in `gallery-state-${datasetId}`, and `SettingsPage`'s default-sort picker maps by index too, so a mid-array insert silently changes the sort of every saved gallery and everyone's default.

Two of the entries are frame lineage — **"Video timeline"** (`source_timestamp_ms`) and **"Shot order"** (`source_shot_index`), both ascending only. A third, **"Caption match ↑"** (`caption_match_logodds`), puts the likeliest caption mismatch first after a caption check (`docs/dev/analyst/caption-check.md` § The filter and the sort); it too is ascending only. The lineage pair are the natural order for reviewing a triage extraction pass, which the subfolder view cannot give: curation moves and renames frames, and neither disturbs the lineage columns. Descending is not offered because nobody reviews a pass backwards, and each entry costs a persisted index forever.

Server side, `GET /images/`'s ordering block reaches `Image` by `getattr`, so it is gated on the `_ALLOWED_SORT_FIELDS` frozenset in `backend/routers/images.py`. An unknown name is **coerced to `created_at`, never rejected** — unknown names already fell back before, and a stale persisted `sortIdx` has to degrade to a working gallery rather than a 400. What the allowlist actually closes is a 500: `Image` carries attributes that are not columns, so `?sort=metadata`, `?sort=dataset` (the relationship) and `?sort=has_dino_layer_embeddings` (the property) each returned something SQLAlchemy cannot order by and raised server-side; the old `getattr` default only ever caught names that do not exist at all.

The set is `_ALLOWED_SCORE_FIELDS` **plus `nsfw_score`**, plus the ordinary metadata columns. The two differ deliberately: `_ALLOWED_SCORE_FIELDS` also drives the score *filters*, the Stats histograms and `score_filters`, all of which exclude NSFW on purpose — but sorting is a separate question, and inheriting the filter set silently removed an ordering that worked before the allowlist existed. So a new score column goes in the sort allowlist regardless of whether it is filterable, and `test_every_score_column_is_sortable` checks exactly that against `utils.score_columns(Image)`.

Both lineage columns are in `_NULLS_LAST_SORT_FIELDS` (with `caption_match_logodds`, whose NULL means "not checked"), which gives them `.nulls_last()` plus the `rowid` tiebreak below. Both halves are load-bearing: NULL means "not a video frame", which is most of a typical dataset, so a plain ASC would float every ordinary upload above every frame; and two frames cut from one held shot share a timestamp, so without the tiebreak their order is SQLite's scan order and the grid reshuffles between identical requests. `Index("ix_images_source_video_timeline", "source_video_id", "source_timestamp_ms")` (migration `c8a1d3f5b7e2`) covers the dominant filter-then-order shape (the frames-from filter plus a timeline sort), in both directions. It does **not** cover the unfiltered whole-dataset sort, which this paragraph once claimed: the index leads with `source_video_id`, so SQLite sorts the dataset there (`test_image_sort_plan.py` lists both lineage columns as unindexed). It makes `ix_images_source_video_id` a redundant prefix; that one stays because dropping it touches the delete-video NULLing UPDATE and `frames-summary`.

`sort_order` is **not** in that frozenset, despite wanting the same treatment: its own `if sort == "sort_order"` branch matches first and applies nulls-last plus the `rowid` tiebreak itself, so an entry there could never be reached. That branch also ignores `order` on purpose — "custom order, descending" is not something the drag-and-drop grid can mean.

**Every sort ends with `rowid`, in the sort's own direction** (`aesthetic_score DESC, rowid DESC`). The order has to be total: `GET /images/` pages with `OFFSET`, and with ties left to SQLite's scan order (NULL scores, equal `created_at`) one image could appear on two pages and another on none, and the detail view's arrows could jump. `GET /images/ids` and the detail view's page fetches share `_apply_image_ordering`, so the one rule covers them. `bulk_rename` takes the same `rowid` tail, because Renumber must number files in the order the custom-order grid shows. The generic branch keeps SQLite's default NULL placement (NULLs first ascending, last descending).

**Why `rowid` and not `created_at ASC, id ASC`**, which is what the tail was until M9 stage 9. `Image.id` is a string key, so `images` keeps SQLite's hidden integer `rowid`, and every index entry already ends with it. A score sort with a `rowid` tail in the same direction is exactly its index read forwards or backwards, with no sort step. `created_at` and `id` are in no index after a score, and with them the planner dropped the score's index and sorted the whole dataset for every page (`docs/dev/postmortems/PM-036-tie-breaker-cost-the-sort-index.md`). The direction matters as much as the column: `DESC, ASC` matches an index in neither direction.

- **What `rowid` promises.** It is unique at any moment, which is all paging needs between two requests. It is not permanent: a `VACUUM` or a migration's table rebuild may renumber it. Both copy the table in `rowid` order, so the order of ties survives. Ties fall in insertion order, reversed under a descending sort — so the unscored tail of "best first" runs newest-added first.
- **`_ROWID` is `literal_column("images.rowid")`**, since SQLAlchemy has no attribute for it. It names the table, so `_apply_image_ordering` works on a plain `Image` select and not on an alias.
- **`filename` takes the tail too.** `uq_dataset_filename` already makes it unique within a dataset; the plan is the same either way, and one rule has no special case.

**`GET /images/` picks the page's ids first, then loads those rows** (`_page_ids_query`, then one `IN` of at most 500 ids, put back in order in Python). Seven sorts read an index: the aesthetic, blur and style-similarity scores, `created_at`, `caption_token_count`, `sort_order` and `filename`. The other thirteen have no index, so SQLite sorts the dataset for them, and ids-first means the sorter holds an id per row and not the row. On an indexed sort the two-step read costs the same as one statement, which is why there is one code path.

`backend/tests/test_image_sort_plan.py` is the guard PM-036 lacked. It runs `EXPLAIN QUERY PLAN` on `_page_ids_query`'s statement for every sort in both directions: an indexed sort fails on a `TEMP B-TREE` step, an unindexed one fails *without* it, and a sort field in neither list fails until someone classifies it. It reads the `ORDER BY` itself too, since an ascending sort passes every paging test with no tie-breaker at all (an index walk happens to return ties in `rowid` order), and it rebuilds a fixture's table the way a batch migration does, which renumbers `rowid`, and checks the ties kept their order. `backend/tests/test_image_sort_paging.py` pages every allowed sort, both directions, over rows that all tie and checks the pages are disjoint, complete, equal `/ids`, and in `rowid` order within ties.

`backend/tests/test_image_sort_fields.py` holds the allowlist, the coercion, the 500 regression, both orderings, the nulls-last-in-both-directions rule, the tiebreak's stability, and a structural check that every `sort` value the UI offers is on the allowlist — a name the dropdown offers that the backend coerces away is a menu entry that does nothing.
