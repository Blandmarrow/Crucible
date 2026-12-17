# Content groups

**Status: living.**

M12 batch H in the app: a dataset's images grouped by what they show, by spherical k-means
over their stored CLIP vectors, for the Health page's Content section and the gallery's
Typical filter. What H1 measured, and why CLIP's groups are shown to a person rather than
stated as facts, is [content-measurement.md](content-measurement.md); the rulings are
decision 21's batch H amendment
([../decisions/21-dataset-analyst-content-balance.md](../decisions/21-dataset-analyst-content-balance.md)),
16 to 20 for this smaller H. H2a built the backend, H2b the Health section and the gallery
chip, and H2c checked both on real data (§ The live check). The user's guide is
`docs/content-groups.md`.

## What it is not

By ruling 16, nothing here states a group as a fact: **no finding** (`content_dominant` and
`content_thin` were withdrawn with ruling 10) and **nothing in the chat** (no `breakdown`
view, no context line, ruling 11). `ToolFilter` refuses both filter keys, so a model cannot
name a group even by guessing an id, and no "Ask the analyst about this group" button exists
(ruling 18). A group is only ever shown with its thumbnails, where a loose one shows itself.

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
  than the rest, by the app's own tag/prose split; ties go by the term. No name is "Group N".

## Storage

Three tables, `backend/models/content_groups.py`:

| Table | Holds |
|---|---|
| `content_groupings` | The dataset's one grouping (unique index on `dataset_id`, cascade): `k`, `image_total` and `vector_count` when grouped, `seconds`, `created_at` |
| `content_groups` | One per group (cascade with the grouping): `index` (0 = largest when grouped), the stored `size`, `name` (NULL for "Group N"), `category` (`Tags` or `Captions`), and `terms`, each with its share in the group and in the rest |
| `content_group_members` | One per grouped image (cascade with the group): `cosine` to the centre and `rank`, 0 nearest it |

- **One grouping per dataset; Regroup replaces it** (ruling 6). A filter on a replaced group
  matches nothing, and `GET /content-groups/groups/{id}` answers 404 so the gallery chip can
  say why.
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
- The old grouping is deleted (FK cascade) and the new one inserted, members in chunks of
  2,000, in one commit. A per-dataset `asyncio.Lock` serialises two regroups in this process;
  the unique index is the backstop.
- **No busy guard**: a regroup during a restore groups whatever rows it reads, which the
  next Regroup puts right; it changes no image, so it does not wait for `dataset_busy`.

## The routes

`backend/routers/content_groups.py`, under `/api/v1/content-groups`:

| Route | Does |
|---|---|
| `GET /?dataset_id=` | `summary`: the dataset's images and those with a vector, `min_vectors`, and once grouped the grouping, `changed` and the groups |
| `POST /` `{dataset_id}` | `regroup`, then `summary`; 409 under 30 vectors, 404 for no dataset |
| `GET /groups/{id}` | The group's dataset, index and name, or 404 once replaced |

`summary`'s groups come in `index` order, each with its stored `size`, its `live_size` (members
still in the dataset), `share` of all live members, and the 12 live members nearest the centre
(`most_typical`, nearest first) and farthest (`least_typical`, farthest first); a group of 12
or fewer gives the same images both ways round. **`changed`** counts images with a vector
the grouping does not hold (`added`), members gone from the dataset (`removed`), and members
whose vector is now NULL (`cleared`), which `utils.record_in_place` → `clear_embeddings` does
on every in-place pixel edit. Once the Quality page scores the edited image again its vector
is back and `cleared` forgets it, though it keeps the rank its old pixels earned: a known
gap, closed by a Regroup.

**The counts are driven from the members**, each probing `images` by its key, and the two
dataset-wide counts read through the Stats scans' pinned index: unpinned, all four planned
as a walk over `ix_images_dataset_updated_at` (decision 15's slow read). The H2a review
measured the whole `summary` at about 0.2 s of SQL on 20,000 images, warm.

## The gallery filter

`content_group` and `content_typical` on `ImageFilterParams`, built by
`content_groups_service.group_filter` as a correlated EXISTS, so `/images/`, `/images/count`
and `/images/ids` agree. The clause ties the grouping to the image's dataset, as look-for's
does. **`content_typical`** is `most` (rank below ceil(size / 4)) or `least` (the last
ceil(size / 4) ranks), cut from the size and ranks stored when grouped, so the quarters stay
put as images come and go: a deleted image leaves a gap rather than pulling in the next one
(ruling 9). A bad value, or `content_typical` without a group, is a 400 from the shared
builder. Both keys are on `FilterSpec`, so a group opens as a gallery link, and `ToolFilter`
refuses both (§ What it is not).

## The Health section

`frontend/src/components/health/ContentSection.tsx`, last in the Health page's findings
column, with its own query (`contentGroupKeys.summary`, `["content-groups", datasetId]`), not
the report's: no finding comes of it, and the report's cache key does not include it.

- **Three states**: too few vectors (under `min_vectors`, with a button to the Quality page),
  not grouped yet (**Group images**), and grouped. Grouped shows the coverage line (the live
  members, the images without a vector with a link to Quality, the age, what changed since
  and a nudge to Regroup), then one row per group: its name (muted when it is "Group N"), a
  bar of its share with the percent and count, six thumbnails from `most_typical` and
  **Show in gallery**. Opened, a row switches between 12 most and 12 least typical
  thumbnails (two `aria-pressed` buttons styled as `.seg`), says why the group has its name
  from `terms`, and opens either quarter in the gallery.
- **No line, badge or judgement on a group's size** (ruling 19), and **no "Ask the analyst"**
  (ruling 18). The intro tells the user to judge a group by its thumbnails, since groups can
  be loose (ruling 16).
- **The numbers**: "grouped" is the live members; "no CLIP vector" leaves out the members an
  edit cleared, which "changed since" already counts as edited; the groups keep the order
  they had when grouped ("largest first when grouped"). A group every image has left shows
  no Show in gallery and does not open.
- **Group and Regroup are one mutation**, the `POST`, whose answer is written into the
  summary's cache. It also **invalidates every group lookup** (`contentGroupKeys.groups()`)
  **and `["images", datasetId]`**: the app's 30-second `staleTime` would otherwise keep a
  replaced group, and the gallery's tiles for it, looking live; the e2e journey caught the
  first, the H2b review the second.
- **The summary rides `DATASET_CONTENT_SCOPE`** (`constants/queryKeys.ts`), beside the
  report, since every number in it is a read over the dataset's rows: a delete, an import or
  an image job's end refreshes it, a pane beside the gallery included. **Check again**
  refreshes it too. Only `["content-groups", id]` matches the scope; the chip's lookups sit
  under `["content-groups", "group", …]`.

## The gallery chip

**Show in gallery** and the two quarter buttons open a `?filter=` link,
`{content_group[, content_typical]}`, labelled `Content: <name>`; `filterLink.ts` validates
`content_group` as an id and `content_typical` as `most` or `least`. While the gallery's chip
holds a group, `frontend/src/components/gallery/ContentTypicalControl.tsx` sits beside it:

- **The Typical select** (All of the group, Most typical 25%, Least typical 25%) rewrites the
  chip's spec and resets the page, so the grid, the count, select-all and the saved
  `gallery-state-*` blob all follow it (`docs/dev/gallery/state.md` § The `?filter=` deep link).
- **A replaced group** answers 404 from `GET /content-groups/groups/{id}`, and the control
  says so (`role="status"`) in place of the select; the grid is empty, since the filter
  matches nothing and the Regroup refetched it.
- **The chip's label** is cut to `filterLink.ts`'s 200 characters, since three long tags can
  pass it and the whole link would be refused. And `sanitizeFilterLink` refuses a spec with
  `content_typical` but no `content_group` (and `look_for_answer` with no `look_for_run`),
  a 400 that would otherwise leave an empty grid under the chip.
- **No action picks images to remove** (ruling 9): thinning a crowded group is the gallery's
  ordinary selection and its tools.

## Tests

`backend/tests/test_content_groups.py` seeds rows straight through the session with planted
vectors: three tight clusters of 81, 59 and 41, which the count rule's k of 3 recovers, and
which 4 does not divide, so the quarters' ceiling runs. It covers the count rule,
determinism, names, the 409, a regroup that fails mid-insert and keeps the old grouping,
replace, changed-since, a small group's two ends, the filter's agreement across the three
routes and its quarters, a moved image, the dataset's cascade and `ToolFilter`'s refusal. The harness keeps
its own tests (`test_content_groups_script.py`), which patch the app module for `FIT_CAP` and
the k-means++ start.

The e2e journey is `frontend/e2e/content-groups.spec.ts`. e2e has no torch, so it plants
vectors and captions straight into the throwaway DB (`e2eDbPath`, shared with `stats.spec.ts`
in `helpers.ts`): two clusters of 24 and 12. It walks too few, grouping, a row's two ends and
its name, Show in gallery and the Typical quarters (3 of 12), then a Regroup that the chip
reports as replaced, over a grid that has emptied. It moves between pages by the sidebar's links, since the gallery saves
its state on unmount and a page load would skip that.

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

