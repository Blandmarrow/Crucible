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
(16 to 20). The HTTP routes, gallery filter and rank sort, shared modal, Health overview,
tests, and H2c live check live in [content-groups-ui.md](content-groups-ui.md). The user's
guide is `docs/content-groups.md`.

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
  instead of regrouping ([content-groups-ui.md](content-groups-ui.md) § The routes).
- **No foreign key to the image, and not mirrored on `VersionImageState`**, as look-for's
  answers are (batch G's ruling 19): a grouping records what one run found, not something
  about the image. Reads tie membership to the grouping's dataset so a deleted or moved
  image drops out and one a restore brings back counts again: filter queries and thumbnail
  ends join `images`, while `_grouping_stats` matches live image ids in Python from two index
  scans ([content-groups-ui.md](content-groups-ui.md) § The routes) with the same outcome.
  Dataset duplication and cross-dataset copies carry nothing.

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

