# Content groups

**Status: living.**

M12 batch H and [decision 22](../decisions/22-user-chosen-content-groups.md) in the app: a
dataset's images grouped by what they show from their stored CLIP vectors — either
automatically (spherical k-means) or into 1–100 user-chosen custom groups (match phrases
and/or example images, with a scale-free `Other / Unmatched` bucket) — shared by the
Gallery's pinnable Content group filter and the Health page's Content overview. What H1
measured, and why CLIP's groups are shown to a person rather than stated as facts, is
[content-measurement.md](content-measurement.md); the batch H rulings are
[../decisions/21-dataset-analyst-content-balance.md](../decisions/21-dataset-analyst-content-balance.md)
(16 to 20). The user's guide is `docs/content-groups.md`.

## What it is not

Health findings remain off (`content_dominant` and `content_thin` were withdrawn with batch H's
ruling 16) and `ToolFilter` still refuses raw UUID content-group IDs so a model cannot guess
or probe internal keys. By [decision 23](../decisions/23-analyst-content-groups.md) and
[decision 24](../decisions/24-analyst-custom-content-groups.md), both Auto and Custom
groupings are readable by the analyst chat through `breakdown(by="content")` (backed by
`content_groups_service.summary_for_analyst`, which skips the `2 * k` `_ends()` thumbnail
queries while returning active Custom definitions and saved/paused `content_custom_configs`
drafts), a compact `numbers`-only cue in `analyst_breakdown.summary_line`, `ToolFilter`
content-group filtering (by active group name under its privacy category, `"Other / Unmatched"`,
`"Group N"`, or a `content_group_filter` `[[filter:N]]` number from `breakdown(by="content")`,
plus optional `content_typical`), user-attached gallery filters, and the read-only
`search_visual` tool ([tool-sets.md](tool-sets.md)). Confirmed custom group creation,
editing, pausing, removing, and regrouping go through `update_content_groups`
([content-group-actions.md](content-group-actions.md)); Auto regroup and Clear active groups
stay in the Health/Gallery modal. Every chat output frames groups as CLIP-estimated
(approximate, not ground truth) with coverage and staleness counts, gates Custom names and
saved/paused phrases, exclude phrases, and example counts under `identity` (outside
`<dataset-data>`), gates Auto names under `tags`/`captions`, and keeps `Other / Unmatched`
and unnamed `Group N` under `numbers`.

## The algorithm

`backend/services/content_grouping.py`, pure numpy and torch-free, moved from the H1 harness
`backend/scripts/content_groups.py`, which now imports it from there, so the algorithm
measured and the one built cannot drift. Its rules are [content-measurement.md](content-measurement.md)
§ The algorithm, fixed before the run; the app adds `group_by_count`. The H2a review's
changes are about memory alone: `describe` takes each cosine from the n × k product rather
than two more arrays the size of the vectors, and `group_by_count` normalises in place.

**The inputs differ from H1's on some sets**, so H1's groupings reproduce only on a set like
`test2` (stored vectors, every image, every file present): the harness dropped images whose
file was missing and could take `--captioned-only` or computed vectors (`--vectors-npz`,
which Warcraft was judged on), while the app groups every stored vector of the dataset.

- **k is the count rule alone** (ruling 17): `clamp(round(sqrt(n / 20)), 2, 12)`, the rule H1
  judged. The silhouette stayed in the harness: it picked 2 on two of the three real sets.
  Exact duplicate vectors can leave fewer groups than k.
- **The order is the images' ids**, as the harness read them. The fit is seeded, so the same
  vectors always give the same groups. The service reads the rows through the Stats scans'
  pinned index (`dataset_service.STATS_SCAN_INDEX`) and sorts by id in Python: an `ORDER BY`
  would sort rows that carry the blobs.
- **Names come from `caption_text`** (ruling 7): up to three terms the group has far more often
  than the rest, by the app's own tag/prose split; ties go by the term. A group with no such
  term stores no name (NULL), and the UI shows it as "Group N"; the literal is never stored.

### Custom groups (`group_custom`, decision 22)

Pure numpy in `backend/services/content_grouping.py` (`MIN_CUSTOM_VECTORS = 1`, `1` to `100`
groups, at most `MAX_PHRASES_PER_GROUP` (20) phrases and `MAX_EXAMPLES_PER_GROUP` (50)
examples a group):

- **Resolution (`resolve_custom_specs`)**: missing or vectorless `example_image_ids` are
  skipped cleanly; an optional `example_vecs` dict supplies same-dataset vectors outside the
  candidate `ids` pool (used by `search_visual` when scoped to a `filter_number`). A group
  with explicit `phrases` uses them; with no phrases and valid examples it is example-only
  (zero CLIP text encoding unless `exclude_phrases` are set); with neither it falls back to
  `[name]`.
- **Batched text encoding (`backend/ml/clip_text.py::encode_texts`)**: deduplicates unique
  positive and exclude phrases, serves hits from a bounded in-memory LRU cache
  (`PHRASE_CACHE_MAX = 2048`, ~6 MB max, keyed by `(device_key, phrase)` so GPU and CPU
  vectors stay separate), and encodes only uncached phrases in one call (chunks of 128).
  A rerun changing only strictness, examples, or enabled groups loads no model at all;
  partial misses still run on the GPU thread under one `aesthetic` model lease (unloading
  afterward if loaded here), or on CPU (`0 VRAM`, freed when done) when
  `ThresholdSettings.clip_text_on_cpu` is enabled (`on_cpu=True`) without touching CUDA or
  `model_manager`. Empty phrase lists never load CLIP.
- **Optional exclude phrases (`EXCLUDE_WEIGHT = 0.25`)**: when a text-bearing group has
  `exclude_phrases`, its unit text prototype shifts gently away from the mean negative
  vector (`normalize(v_pos - 0.25 * v_neg)`, measured offline as `vecsub_0.25` to improve
  single-group and multi-group splits without collapsing close pairs). An example-only
  group with `exclude_phrases` subtracts `0.25 * _global_z(neg_cos)` from its image-side
  z-score.
- **50/50 global-z blend**: each modality's score matrix (`T` for groups with text prototypes,
  `I` for groups with example prototypes) is z-scored globally across all its entries
  (`_global_z`, preserving class imbalance rather than per-group centering). Groups with both
  modalities blend `0.5 * T_z + 0.5 * I_z`, and the combined `(N, G)` matrix is
  re-standardised globally to `Z` (`mean=0, std=1`) so the cutoff sees one scale across
  text-only, example-only and blended runs.
- **Scale-free `Other / Unmatched` cutoff**: for `G >= 2`, an image enters its top-1 group
  iff `top1 >= floor` and `(top1 - top2) >= min_gap` (`CUTOFF_MULTI`: `loose` `0.0 / 0.15`,
  `balanced` `0.35 / 0.30`, `strict` `0.70 / 0.50`; `off` skips the cutoff). For `G == 1`,
  `off` is refused (default `balanced`) and `top1 >= floor` (`CUTOFF_SINGLE`: `loose` `0.0`,
  `balanced` `0.50`, `strict` `1.00`).
- **Ordering**: custom groups keep user order and preserve 0-match groups (`kind = "custom"`),
  ranked highest-score-first. Non-empty `Other / Unmatched` (`kind = "other"`) is pinned last
  and ranked **lowest best-match score first** (`rank = 0` is clearest Other).
- **Independent mode (`independent=True`, Decision 22 amendment)**: scores, z-scores, and
  thresholds each enabled group independently via `CUTOFF_SINGLE[strictness]` (`off` is
  refused; default `balanced`), so images can belong to multiple groups and adding, editing,
  or pausing one group never changes another group's members or scores. `Other / Unmatched`
  holds images matching no group, ranked by lowest best-match score first.

## Storage

Four tables, `backend/models/content_groups.py`:

| Table | Holds |
|---|---|
| `content_custom_configs` | The dataset's saved custom group definitions (`groups` JSON of `{name, phrases, exclude_phrases, example_image_ids, enabled}`, `strictness`, `independent`, `updated_at`; unique on `dataset_id`, cascade). Survives switching back to Auto; no FK to `images`; not mirrored on `VersionImageState`. An example id naming an image of **another** dataset is refused with a 400 on save (`_refuse_foreign_examples`): it could never match, yet would count toward the 50-example cap. An id naming no image is kept and reported `missing`, since a restore can bring the image back |
| `content_groupings` | The dataset's one active grouping (unique index on `dataset_id`, cascade): `mode` (`auto` / `custom`), `strictness`, `independent`, `k`, `image_total` and `vector_count` when grouped, `seconds`, `created_at` |
| `content_groups` | One per group (cascade with the grouping): `index` (largest first for Auto; user order with Other last for Custom), `kind` (`auto` / `custom` / `other`), stored `size`, `name` (NULL for an Auto "Group N"), `category` (`Tags`, `Captions`, or `Custom`), `terms`, `phrases`, `exclude_phrases`, `example_image_ids` |
| `content_group_members` | One per grouped image (cascade with the group): score (`cosine`) and `rank`, 0 most typical (or clearest Other) |

- **One grouping per dataset; Regroup replaces it** (ruling 6). A filter on a replaced group
  matches nothing; the Gallery's first-class Content group filter bounds-checks against
  `summary` (clearing stale ids with a toast), and `GET /content-groups/groups/{id}` answers
  404 for replaced ids.
- **It pins its images.** Images added since are not in it; `summary` counts what changed
  instead of regrouping (§ The routes).
- **No foreign key to the image, and not mirrored on `VersionImageState`**, as look-for's
  answers are (batch G's ruling 19): a grouping records what one run found, not something
  about the image. Every read joins `images` on the grouping's dataset, so a deleted or moved
  image drops out, and one a restore brings back counts again. Dataset duplication and
  cross-dataset copies carry nothing.

## Grouping in the request

`content_groups_service.regroup` runs in the `POST` itself, not on the job queue, whose one
worker would hold it behind a caption job (ruling 5):

- One streamed pass reads every image's id, vector and caption; a vector of the wrong length
  counts as none. **Images without a vector are left out and counted** (ruling 3): nothing
  here embeds an image, and the 409 under `MIN_VECTORS` (30) points at the Quality page's
  CLIP embeddings check, leaving any older grouping as it was.
- Decoding, k-means and names run on the default CPU pool (`run_in_executor(None, …)`), never
  `run_on_gpu`. The vectors are decoded into one preallocated float32 array. **One grouping
  is one k-means run** (H1's 6 s for 20,000 timed eleven runs and the silhouette): measured
  in the H2a review at 0.76 s and 123 MB above the input for 20,000 synthetic vectors, and
  2.4 s and 615 MB for 100,000. Memory grows with the vectors, about twice their float32
  size; the fit itself is capped at a seeded sample of 20,000 (`FIT_CAP`).
- The old grouping is deleted (FK cascade) and the new one inserted in one atomic
  transaction: all `ContentGroup` rows flush together, and `ContentGroupMember` 4-tuples
  are written via driver-level `exec_driver_sql` (`executemany`) in 50,000-row batches
  (`_INSERT_ROWS`) on the session's active connection, avoiding per-row Core dict
  compilation on 300k+ Independent-mode rows while keeping delete + insert atomic. A
  per-dataset `asyncio.Lock` (`dataset_lock(dataset_id)`) serialises
  concurrent modal writes, regroups, and confirmed chat actions in this process (mutators
  accept `_locked=True` when the caller already holds `dataset_lock`, as
  `analyst_content_groups` does to keep its fingerprint check and mutation atomic); the
  unique index is the backstop.
- **No busy guard**: a regroup during a restore groups whatever rows it reads, which the
  next Regroup puts right; it changes no image, so it does not wait for `dataset_busy`.

**A custom run (`regroup_custom`) follows the same shape** under the same `dataset_lock`,
with two differences. Its phrases are encoded via `clip_text.encode_texts(..., on_cpu=...)`
honoring `ThresholdSettings.clip_text_on_cpu` (§ Custom groups), while the assignment
(`group_custom`) runs on the default pool like k-means. And a run that brings its own config
(or a new strictness) **saves and commits that config first**, before reading vectors or
encoding: a 409 (no vectors) or 503 (CLIP missing or failing) then keeps the user's edits,
its message ends "Your group settings were saved.", and the old grouping stays as it was.
Both modals refetch the config on such an error, so they never show the pre-save copy.
Read-only `content_groups_service.search_visual` reuses `_compute_visual_search` /
`group_custom(..., independent=True, example_vecs=...)` with the same `on_cpu` setting
without mutating either table ([tool-sets.md](tool-sets.md) § Visual search (`search_visual`)).

## The routes

`backend/routers/content_groups.py`, under `/api/v1/content-groups`:

| Route | Does |
|---|---|
| `GET /?dataset_id=` | `summary`: coverage, `live_grouped` (unique live grouped images), `min_vectors` (30), `min_custom_vectors` (1), `has_custom_config`, `clip_text_available`, and once grouped the grouping (`mode`, `strictness`, `independent`), `changed`, and the groups |
| `POST /` `{dataset_id}` | Auto `regroup`, then `summary`; 409 under 30 vectors, 404 for no dataset; leaves `content_custom_configs` intact |
| `DELETE /?dataset_id=&clear_saved=` | `clear_grouping`: deletes the active `content_groupings` row (and `content_custom_configs` when `clear_saved=true`), returning the cleared `summary` |
| `GET /custom?dataset_id=` | `get_custom_config`: saved custom groups (including `enabled`), `strictness`, `independent`, and `example_states` (`ok` / `no_vector` / `missing`) |
| `PUT /custom` | `save_custom_config`: validate and upsert `content_custom_configs` without running grouping; saving an empty `groups: []` also clears an active `custom` grouping (leaving `auto` intact); 400 for an example from another dataset |
| `POST /custom` | `regroup_custom`: save and commit an inline config (including paused groups) first (400 for an example from another dataset or if all groups are paused), encode phrases only for enabled groups (503 if `open_clip`/torch missing; skipped for example-only), run `group_custom` (linked or independent), swap `content_groupings` atomically, return `summary` (409 under 1 vector) |
| `GET /candidates` | Paginated dataset images (`search`, `subfolder`, `vectors_only`, `offset`, `limit`) with `has_vector`, for the modal's example picker |
| `GET /groups/{id}` | The group's dataset, index, kind and name, or 404 once replaced. No frontend caller since the gallery chip it served was replaced by the first-class filter (decision 22); kept for its tests and as a stable lookup |

`summary`'s groups come in `index` order, each with its stored `size`, its `live_size` (members
still in the dataset), `share` of all live members, and the 12 live members nearest the centre
(`most_typical`, nearest first) and farthest (`least_typical`, farthest first); a group of 12
or fewer gives the same images both ways round. **`changed`** counts images with a vector
the grouping does not hold (`added`), members gone from the dataset (`removed`), and members
whose vector is now NULL (`cleared`), which `utils.record_in_place` → `clear_embeddings` does
on every in-place pixel edit. Once the Quality page scores the edited image again its vector
is back and `cleared` forgets it, though it keeps the rank its old pixels earned: a known
gap, closed by a Regroup.

**`_grouping_stats` counts members in one pass with zero joins to `images`**: when a
grouping exists, it reads every live image's `(id, has_vector)` once via the Stats scans'
pinned index (`STATS_SCAN_INDEX`), then scans `(group_id, image_id)` in 10-group chunks
(`_STATS_GROUP_CHUNK`) off `content_group_members`'s primary key as a `COVERING INDEX`
(`_grouping_members_sql`, guarded in `backend/tests/test_scale_pass2_plans.py`), computing
per-group live sizes and unique `added`/`removed`/`cleared` counts in Python for both
Linked and Independent modes. This avoids 600k+ PK probes into `images`'s overflow-bearing
rows at 100 Independent groups (measured at 274 ms and 12.2 MB peak vs 4,059 ms previously
on 15k images / 10.5k vectors; `backend/scripts/scaling_bottlenecks_report.md` § Addendum
2026-12-25). When no grouping exists, it falls back to a single pinned `COUNT`/`SUM` query.

## The gallery filter

`content_group` and `content_typical` on `ImageFilterParams`, built by
`content_groups_service.group_filter` as an uncorrelated `Image.id IN (SELECT ...)` when
given `dataset_id` (falling back to a correlated `EXISTS` otherwise), so `/images/`,
`/images/count` and `/images/ids` agree. The clause ties the grouping to the image's dataset,
as look-for's does. **`content_typical`** is `most` (rank below ceil(size / 4)) or `least`
(the last ceil(size / 4) ranks), cut from the size and ranks stored when grouped, so the
quarters stay put as images come and go: a deleted image leaves a gap rather than pulling in
the next one (ruling 9). A bad value, or `content_typical` without a group, is a 400 from the
shared builder. Both keys are on `FilterSpec`, so a group opens as a gallery link and can be
attached from Gallery to chat, while `ToolFilter` accepts active content groups by name or
`content_group_filter` number (plus `content_typical`) and refuses raw group UUIDs
([tool-catalog.md](tool-catalog.md) § `ToolFilter` and sampling).

**Rank sorting (`sort=content_group_rank`)**: when `content_group` is set,
`_apply_image_ordering` orders by `content_groups_service.rank_subquery(content_group)`
(`asc` = most typical / clearest Other first, `desc` = least typical / borderline first,
nulls last, with `images.rowid` tie-break) across `/images/`, `/images/ids`, and the detail
view's nav arrows. Kept outside `_ALLOWED_SORT_FIELDS` because it is not an `Image` column;
without `content_group` it degrades cleanly to `created_at`.

## The shared modal, Health overview and Gallery filter

- **Shared modal (`frontend/src/components/content/ContentGroupsModal.tsx` + `ExamplePickerPanel.tsx`)**:
  opened from Gallery (**Edit groups…** on the default-pinned filter row, or inside
  **Filters → Content group** when unpinned) and Health (**Edit groups…** / **Custom
  groups…**). Switches between **Auto** and **Custom** (`1–100` groups in a master-detail
  editor: left list with per-group include checkboxes, **Only selected** / **Enable all**,
  and right pane for the selected group's name, match phrases, optional exclude phrases,
  removable example thumbnails, paginated dataset example picker, and delete button including
  the last group), a **Linked / Independent** matching toggle, `Off` / `Loose` / `Balanced` /
  `Strict` cutoff/strictness, and **Clear active groups**.
- **Health overview (`frontend/src/components/health/ContentSection.tsx`)**: stays a
  lightweight balance overview (mode badge including `Custom (Independent)` when active,
  unique coverage via `live_grouped`, share bars, 6-thumbnail strips, one-click **Regroup**
  in the active mode, **Edit groups…**, and **Show in gallery**).
  Custom rows show their match phrases, exclude phrases, and example thumbnails when opened;
  `Other / Unmatched` sits last with Clearest Other / Borderline ends; 0-match custom groups
  stay visible and non-expandable.
- **Gallery filter (`FILTER_KEYS` key `content`, `FilterControls.tsx::ContentGroupControl`)**:
  pinned to the filter row by default (`DEFAULT_PINS = ["content"]`, hydrated once for
  existing blobs via `defaultPinsSeen` until unpinned) and always available in **Filters**
  (`contentGroupId`, `contentTypical`, and `contentSort` persisted in `gallery-state-*`,
  `CONTROL_KEYS` in `filterLink.ts`). While a group is selected, the main **Sort** dropdown
  dynamically adds **Most typical first** (`__content_most__`) and **Least typical first**
  (`__content_least__`; **Clearest first** / **Borderline first** for `Other`) without
  changing `SORT_OPTIONS` indexes. Picking a group defaults `contentSort` to `"most"`,
  switching to `"least"` on a Health `least` link or when narrowing to `Least typical 25%`
  from `"most"`, and returning to `"gallery"` whenever the user chooses a regular sort;
  clearing the group removes those two options and restores `sortIdx`. When unpinned and
  active, the filter row renders its `FilterChip` alongside an inline `Typical` select.
  Regrouping from Gallery's own modal remaps `contentGroupId` by group name; returning after
  a regroup elsewhere bounds-checks against `contentGroupKeys.summary(datasetId)`, clears
  the stale id and toasts.
- **Selection bar (`SelectionToolbar.tsx` + `AddToContentGroupModal.tsx`)**: `content-examples`
  (**Group examples**, in `DEFAULT_SHOWN` by default) adds the current single-dataset
  selection as example images to an existing custom group or a new one, with **Save** and
  **Save & Regroup**.
- **Cache keys (`contentGroupKeys`)**: `summary(id)` is `["content-groups", id]` and
  `customConfig(id)` is `["content-groups", id, "custom"]`, so both ride
  `DATASET_CONTENT_SCOPE` together. Every content-group writer (`ContentGroupsModal`,
  `AddToContentGroupModal`, `ContentSection`, and `ActionList`) calls the shared helper
  `invalidateContentGroupChatQueries` (`frontend/src/constants/queryKeys.ts`), which
  always invalidates `["chat-action-preview"]` and `["chat-preview"]` and also invalidates
  `["chat"]` when `groupingChanged` is true, so pending `update_content_groups` action
  cards, open chat previews, and replaced content-group `FilterRefChip`s refresh
  immediately after any edit or regroup.

## Tests

`backend/tests/test_content_groups.py` seeds rows straight through the session with planted
vectors: three tight clusters of 81, 59 and 41 for Auto (which the count rule's k of 3
recovers, and which 4 does not divide so the Typical quarters' ceiling runs), plus custom
group tests covering batched `encode_texts`, example-only runs without CLIP, mocked
phrase-only and name-fallback runs, 50/50 global-z blending and mixed modalities, optional
`exclude_phrases` (phrase-based, blended, example-only, validation limits, degenerate
identical/single-image vectors, and 503 with config preserved), `sort=content_group_rank`
paging and `/images/ids` alignment (plus the PM-036 tie-breaker guard in
`test_image_sort_plan.py`), 0-match custom groups, `Other / Unmatched` pinned last and
ranked lowest-score-first, 1-group strictness rules, custom config survival across Auto
regroups, `example_states` for deleted and vectorless examples, the 1-vector custom minimum
vs 30-vector Auto minimum, 503 when CLIP is absent for phrases, `/candidates` filtering, and
dataset cascade. Analyst `search_visual` ([tool-sets.md](tool-sets.md) § Tests) and `ToolFilter`'s raw-UUID
refusal ([tool-catalog.md](tool-catalog.md) § Tests) are tested in
`backend/tests/test_analyst_tools.py`, chat
action tests live in `backend/tests/test_chat_content_groups_action.py`
([content-group-actions.md](content-group-actions.md)) and chat e2e journeys in
`frontend/e2e/chat-content-groups.spec.ts`. The harness keeps its own tests
(`test_content_groups_script.py`), which patch the app module for `FIT_CAP` and the
k-means++ start.

The e2e journeys live in `frontend/e2e/content-groups.spec.ts` (torch-free, planting vectors
and captions into the throwaway DB via `e2eDbPath`):

- **Auto**: no vectors → plant 24 + 12 → group on Health → expand row → Show in gallery
  (populates the default-pinned Content group filter on the row, sorted **Most typical
  first** by default, reverses under **Least typical first**, switches to **Gallery sort**
  via the main Sort select, and narrows 25% quarters, 3 of 12) → Regroup on Health → return
  to Gallery via sidebar (bounds check clears the replaced group with a toast and restores
  all 36 tiles).
- **Custom**: open **Edit groups…** from the default-pinned filter row → select images in
  Gallery → click **Group examples** on the default selection bar to create `"Alpha"` → add
  `"Beta"` via `ExamplePickerPanel` → run with `Balanced` strictness so the orthogonal
  cluster lands in `Other / Unmatched` → switch groups, 25% quarters, and unpin Content
  group (showing the chip + inline Typical select while Sort stays in the main dropdown) →
  verify Health shows `Custom · Other: Balanced` with `Other` pinned last → switch to Auto
  regroup and confirm saved custom groups and `exclude_phrases` drafts survive intact.

## The live check (H2c)

On 2026-12-16, a throwaway instance (port 8303, its own database and data folder) on a
backup-API copy of the rig's production database, trimmed to two datasets: `test2`, the 804
captioned frames of Anime-2000s that H1 judged, with their thumbnails copied and every path
rewritten into the scratch tree, and the other 9,247 frames of Anime-2000s, with no files,
for timing. No row pointed at production's datasets folder, so the startup sweep had nothing
of production's to judge.

- **`test2` reproduced H1 exactly**: k 6, sizes 193, 178, 151, 106, 99 and 77, the same
  six names, and every group's members identical in the same centre-out order to H1's
  stored grouping, so the H2a review's memory changes moved nothing. Grouping took 0.11 s
  (0.17 s for the request).
- **9,247 vectors**: 12 groups, all "Group N" (those frames are uncaptioned), in 0.31 s of
  grouping and 0.72 s for the request; the summary loaded in 0.14 s.
- **The filter's quarters** counted ceil(size / 4) on real groups (49 of 193, 45 of 178), in
  under 20 ms a count.
- **In a browser**: the Health section showed `test2`'s six groups. "young, blue, spiky"
  showed one character's frames as most typical and a mixed set as least typical, which is
  the view's purpose. Its most typical 25% opened in the gallery under the chip with the
  Typical select on "Most typical 25%".

