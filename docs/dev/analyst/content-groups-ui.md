# Content groups — routes, gallery filter, and UI

**Status: living.**

The HTTP routes, gallery filter and rank sort, shared Auto/Custom modal, Health overview,
SelectionToolbar integration, query invalidation, test suite, and H2c live check for content
groups (M12 batch H and [decision 22](../decisions/22-user-chosen-content-groups.md),
[decision 23](../decisions/23-analyst-content-groups.md), and
[decision 24](../decisions/24-analyst-custom-content-groups.md)).

Its siblings: [content-groups.md](content-groups.md) covers what content groups never are,
the Auto and Custom algorithms, storage tables, and request lifecycle;
[content-group-actions.md](content-group-actions.md) covers confirmed chat actions
(`update_content_groups`); [tool-sets.md](tool-sets.md) covers `search_visual`;
[content-measurement.md](content-measurement.md) covers the offline H1 harness. The user's
guide is `docs/content-groups.md`.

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
- **Health overview (`frontend/src/components/health/ContentSection.tsx`)**: hosted on
  Health's dedicated Tab 3 (**Content Groups**) with dashed `.clip-est-dashed` framing and a
  **Fast Unsupervised Estimate** badge: search input, sort selector, inline **Auto | Custom**
  mode switcher, **Recompute**, **Edit groups…**, `.health-panel-scroll` bounded scroll,
  mode badge including `Custom (Independent)` when active, unique coverage via `live_grouped`,
  share bars, 6-thumbnail strips, and **Show in gallery**.
  Custom rows show their match phrases, exclude phrases, and example thumbnails when opened;
  `Other / Unmatched` sits last with Clearest Other / Borderline ends; 0-match custom groups
  stay visible and non-expandable.
- **Gallery filter (`FILTER_KEYS` key `content`, `FilterControls.tsx::ContentGroupControl`)**:
  pinned to the filter row by default (`DEFAULT_PINS = ["content"]`, hydrated once for
  existing blobs via `defaultPinsSeen` until unpinned) and always available in **Filters**
  (section badged `CLIP est.`, selects and unpinned `FilterChip` styled with
  `.clip-est-dashed` and `CLIP est.` prefix; `contentGroupId`, `contentTypical`, and
  `contentSort` persisted in `gallery-state-*`, `CONTROL_KEYS` in `filterLink.ts`). While a group is selected, the main **Sort** dropdown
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
dataset cascade.

Step 15b's performance and safety tests also live in `test_content_groups.py`: the in-memory
phrase LRU cache (full hits, partial misses, GPU/CPU device separation, LRU eviction,
defensive copy immutability) and off-loop device resolution
(`test_clip_text_resolves_device_off_event_loop`, plus
`test_gpu_executor.py::test_get_device_off_loop_runs_on_gpu_thread_and_uses_cache`), one-pass
`_grouping_stats` count parity against direct SQL across simultaneous mutations
(`test_grouping_stats_matches_sql_truth_across_mutations`), atomic rollback on mid-batch
`executemany` failures (`test_independent_regroup_failure_mid_insert_rolls_back_atomically`),
`_assert_no_meta_tensors` (`test_assert_no_meta_tensors_fails_loudly`),
`_SuppressNoWeightsFilter`
(`test_suppress_no_weights_filter_handles_both_wordings_and_thread_isolation`), and
bit-for-bit meta-device CLIP build parity
(`test_build_clip_vit_l14_meta_build_matches_standard_open_clip_bit_for_bit`, skipped unless
the OpenAI checkpoint is already cached locally). Analyst `search_visual`
([tool-sets.md](tool-sets.md) § Tests) and `ToolFilter`'s raw-UUID refusal
([tool-catalog.md](tool-catalog.md) § Tests) are tested in
`backend/tests/test_analyst_tools.py`, chat action tests live in
`backend/tests/test_chat_content_groups_action.py`
([content-group-actions.md](content-group-actions.md)) and chat e2e journeys in
`frontend/e2e/chat-content-groups.spec.ts`. The harness keeps its own tests
(`test_content_groups_script.py`), which patch the app module for `FIT_CAP` and the
k-means++ start.

The e2e journeys live in `frontend/e2e/content-groups.spec.ts` (torch-free, planting vectors
and captions into the throwaway DB via `e2eDbPath`):

- **Auto**: no vectors → plant 24 + 12 → group on Health → expand row → Show in gallery
  (populates the default-pinned Content group filter on the row, sorted **Most typical
  first** by default, reverses under **Least typical first**, switches to **Gallery sort**
  via the main Sort select, and narrows 25% quarters, 3 of 12) → Recompute on Health → return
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
