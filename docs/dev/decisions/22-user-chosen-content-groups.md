# Decision 22: User-chosen content groups live in both Gallery and Health

**Status: living.**

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-19.
- **Status:** **Decided** (2026-12-19, by the user), after an offline CLIP measurement on
  `Warcraft` (`661` images) and `test2` (`564` single-show anime frames) and a visual
  thumbnail check. Implemented on `feat/custom-content-groups`; the subsystem record lives
  in [content-groups.md](../analyst/content-groups.md).
- **Decision:**
  - **Each custom group has a display name, optional CLIP match phrases, and optional
    example images** (`1` to `20` groups). A group with neither phrases nor examples falls
    back to its name as the phrase. Multiple phrases average into one unit text vector
    (`mean_phrase`), and example images average into one unit image vector.
  - **Phrases and example images blend `50/50` after global modality scaling.** Text-to-image
    cosines (`~0.17–0.32`) and image-to-image cosines (`~0.65–0.95`) live on different scales;
    scaling each modality by its global mean and standard deviation across the whole score
    matrix aligns them without erasing true class imbalance. Per-group z-scoring is **not**
    used by default because it breaks unbalanced datasets.
  - **One group per image, plus an `Other / Unmatched` bucket behind a scale-free
    strictness control (`Off`, `Loose`, `Balanced`, `Strict`).** Because raw CLIP scores
    shift sharply across domains (`~0.26` median on Warcraft races vs `~0.18` on `test2`
    anime frames), the cutoff uses global-z floor plus relative top-1/top-2 gap rather than
    a fixed raw cosine floor. Default is `Loose` for `2+` groups (`Balanced` for `1` group,
    where `Off` is disabled).
  - **Both the Gallery and the Health page host the feature, sharing one editor modal:**
    - **Gallery** gains a first-class, pinnable **Content group** filter inside
      **Filters · N**: switch between groups in one click, pick **All / Most typical 25% /
      Least typical 25%**, open the shared **Auto / Custom** editor modal without leaving
      the grid, and add the current gallery selection to a custom group as example images.
    - **Health** keeps the **Content** section as a lightweight balance overview (share bars,
      6-thumbnail strips, coverage, and **Show in gallery**), with its button opening that
      same shared modal rather than embedding a large form on Health.
  - **Saved per-dataset custom config survives switching back to Auto.** A dedicated
    `content_custom_configs` table holds the dataset's custom groups and strictness, with no
    foreign key to `images` (deleted examples are skipped cleanly) and **not mirrored on
    `VersionImageState`**, matching `content_groupings` (`docs/dev/analyst/content-groups.md`).
    Auto keeps its `30`-vector minimum; Custom works with at least `1` image carrying a CLIP
    vector.
  - **Batch H's ruling 16 stays in force:** custom groups are still CLIP's guess, shown only
    with thumbnails as a visual guide — no Health findings and hidden from the analyst chat.
- **Rationale:**
  - Separating display name from match phrases lifted accuracy by `+12` to `+19` points on
    every tested set (for example, Warcraft art style `83.0%` → `99.5%`, `test2` anime 4
    broad groups `62.8%` → `74.6%`), because names CLIP does not know (character or faction
    names) need visual descriptions.
  - Blending phrases with `5` example images beat either modality alone across all five test
    suites: Warcraft art style `99.7%`, Warcraft 6 races `76.9%`, Warcraft 10 races `73.2%`,
    `test2` 4 broad groups `79.6%`, and `test2` 6 finer groups `63.3%`.
  - On the partial split (4 Warcraft races kept, 6 left out), the cutoff lifted named-group
    precision from `37.2%` to `75–82%` while catching `86–91%` of left-out images in `Other`,
    and the scale-free formulation kept `InOther` consistent across Warcraft and `test2`.
  - Visual inspection of the review sheet confirmed the groups held up — and even flagged
    props that had been misfiled in another subfolder during manual sorting.
  - Once ruling 16 dropped Health findings, grouping became primarily a browsing and sorting
    workflow; putting the picker and editor trigger in the Gallery avoids bouncing back to
    Health to switch groups or pick examples, while keeping Health's balance bars useful.
- **Rejected:**
  - **Name-only matching** (the original sketch): failed on domain names CLIP does not know.
  - **Per-group score centering / z-scoring by default:** boosted balanced races (`70.6%` →
    `81.0%`) but collapsed accuracy on unbalanced datasets (`74.6%` → `53.2%` on `test2`'s
    `71%`-character split).
  - **A fixed raw cosine floor for `Other`:** a `0.25` floor that worked on Warcraft races
    dumped `98.6%` of Warcraft style and `100%` of `test2` anime frames into `Other`.
  - **Multi-group assignment per image:** clashes with share bars summing to `100%` and
    complicates `Other` and thinning workflows; labels already cover multi-tag membership.
  - **Health-only placement:** awkward for switching groups or picking example images while
    curating.
  - **Gallery-only placement:** loses the dataset-level balance bars on the Health page.
- **How it's verified:** Offline read-only measurement on `Warcraft` (`661` cached vectors)
  and `test2` (`564` stored vectors), averaged over `20` held-out seeds for example images,
  plus user inspection of the generated HTML thumbnail sheet (all kept in the git-ignored
  `.claude/local/custom-content-groups/` folder).
- **Amendments:**
  - **2026-12-20, by the user:** The final bullet's chat-exclusion clause is superseded by
    [decision 23](23-analyst-content-groups.md): both Auto and Custom groups are now readable
    by the analyst chat (framed as CLIP-estimated, with Custom names under `identity` and raw
    phrases omitted), while Health findings remain off.
  - **2026-12-22, by the user:** Linked (exclusive) custom grouping stays the default so
    competing groups separate lookalikes and global scaling preserves uneven sizes, while
    four usability additions land on top:
    1. **Master-detail editor** in `ContentGroupsModal.tsx`: pick one group from a compact
       left-hand list to edit on the right, toggle individual groups on/off (`enabled`) with
       checkboxes (paused groups stay saved and skip CLIP encoding), and use **Only selected**
       / **Enable all** shortcuts.
    2. **Delete/clear support**: removing the last custom group empties the draft list
       (saving an empty draft clears an active `custom` grouping while leaving `auto`
       untouched), and `DELETE /api/v1/content-groups/` (**Clear active groups**) clears the
       active grouping directly (optional `clear_saved=true`).
    3. **Optional Independent CLIP search mode** (`independent=True`): a **Linked / Independent**
       toggle scores, z-scores, and thresholds each group on its own using `CUTOFF_SINGLE`, so
       images can match multiple groups and editing/pausing one group never affects another
       (`off` strictness is disallowed in independent mode).
    4. **Raised cap**: `MAX_CUSTOM_GROUPS` increased from `20` to `100` so users can keep a
       larger library of saved or paused custom groups.
