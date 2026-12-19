# Tag Consolidation

Remove duplicate tags and merge similar wording across a dataset's captions.

Available from: **Consolidate Tags** in the dataset sidebar (click **`? Guide`** in the header for a quick overview). When a dataset has subfolders, a **Scope** dropdown at the top of the page lets you limit cleanup or synonym analysis to one subfolder instead of the whole dataset.

Consolidation operates on comma-separated segments in each caption — individual tags in booru-style captions, or whole phrases and sentences in natural-language prose.

## Quick cleanup

Drops redundant tags within each caption and removes exact duplicates — instant, deterministic, and needs no ML model.

- Removes any tag or phrase wholly contained inside a longer one in the same caption (such as `tail` when `long tail` is present, or `shirt` when `white shirt` is present) and collapses exact duplicates.
- Uses whole-word matching, so `car` is never dropped because of `scar` or `carpet`.
- Displays a live preview count of how many captions will change before you click **Run cleanup**.
- Also available on a gallery selection (**More → Merge tags**) and on a single image (**Image Detail** → **Merge redundant tags**).

## Find synonyms

Groups similar tags or phrases (such as `car`, `automobile`, and `auto`) so you can merge them into one consistent term across your dataset.

1. **Analyze** — Set the **Similarity threshold** slider (`0.50`–`1.00`; higher values produce stricter, tighter clusters, and `0.85` is a good starting point) and click **Analyze**. Crucible embeds the dataset's unique segments using a small sentence-transformer model (`all-MiniLM-L6-v2`, ~90 MB, downloaded automatically on first use), which handles both short tags and full phrases.
2. **Review and adjust** — Each cluster proposes the most descriptive term as its canonical form, and all clusters start accepted so a clean run takes one click. Use the filter box and **Sort** menu (*Impact*, *Cluster size*, *Needs review*, or *A–Z*) to inspect results, pick or edit the winning term, exclude individual variants, or skip whole clusters. The list is virtualized so hundreds of clusters stay responsive.
3. **Apply** — Click **Apply** to rewrite matching captions across the dataset (or selected subfolder). Replacement matches whole segments only (so `car` never alters `carpet`) and automatically collapses any duplicate segments created by a merge.
