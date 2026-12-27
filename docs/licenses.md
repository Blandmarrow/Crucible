# Licenses and Credits

This page covers the licenses Crucible recognizes, what each means for commercial use and attribution, and how exports turn those licenses into credit files. For setting source, URL, license, and attribution on images (dataset defaults, import, rescan, videos, and bulk editing), see [Source & License Provenance](provenance.md). For general export settings, see [Export](export.md).

## The license vocabulary

| License | Commercial use | Attribution required |
|---|---|---|
| Unknown | Unknown — treated as no | No |
| Owned / self-created | Yes | No |
| Public domain | Yes | No |
| CC0 1.0 (no rights reserved) | Yes | No |
| CC BY 4.0 | Yes | Yes |
| CC BY-SA 4.0 | Yes (share-alike) | Yes |
| CC BY-NC 4.0 | **No** | Yes |
| CC BY-NC-SA 4.0 | **No** (share-alike) | Yes |
| CC BY-ND 4.0 | Yes (no derivatives) | Yes |
| Licensed for commercial use | Yes | No |
| Research / non-commercial only | **No** | Yes |
| Synthetic (AI-generated) | Yes | No |
| No license granted | **No** | No |

Any license outside this table is stored as free text and shown as entered. Choose **Other (free text)…** at the bottom of any license editor — **Image Detail** page, dataset **Edit** modal, folder-import dialog, or bulk **Set source/license** — and type up to 58 characters. Unrecognized license strings from a scraper sidecar's `license` field are stored the same way rather than dropped.

Once a custom free-text license exists in a dataset (including the dataset default), you do not need to retype it. Crucible automatically lists it under **Used in this dataset** across every dataset-scoped control:

- The gallery's license filter
- The **Image Detail** page license editor
- The bulk **Set source/license** modal
- The dataset **Edit** modal
- The folder-import dialog (updates when you change the target dataset)
- The Export page's **Specific licenses** checklist (appended below the standard entries)

Pick an existing entry instead of retyping it, since even a one-character difference creates a separate license entry. The list is per-dataset, and the create-dataset dialog shows the standard list only.

**"No license granted", "Unknown", and blank mean different things:**

- **Blank** — nothing recorded. The image inherits its dataset default, and **Exclude unlicensed images** drops it.
- **Unknown** — rights could not be established. Because it is a recorded value, **Exclude unlicensed images** keeps it, while **Commercial-use only** excludes it.
- **No license granted** — the source explicitly reserved all rights (`"all rights reserved"` in a scraper sidecar maps here). It is a recorded value that overrides the dataset default.

Commercial-use filtering is conservative: **Unknown counts as no**, so unverified images are excluded from commercial exports.

## Export

Every export writes two manifests at the top level of the output directory across all three formats (Kohya, AI Toolkit, Plain folder):

- **`CREDITS.md`** — human-readable credits grouped by license, then by source. Attribution-required licenses appear first.
- **`licenses.csv`** — one row per exported file (`file,source_name,source_url,license,attribution`). The `file` column is relative to the output directory.

Both manifests record each image's *resolved* license, so images inheriting from the dataset display the real license rather than a blank. Completed exports also write a `.crucible-export.json` export-metadata sidecar (internal IDs and counts only, no licensing prose); see [Export — Provenance manifests](export.md#provenance-manifests).

If an export stops early (canceled, or failed on an unreadable image or full disk), Crucible still writes **`CREDITS.partial.md`** and **`licenses.partial.csv`** for the files already written, marked as partial at the top. Using separate filenames ensures an incomplete manifest never collides with a later complete export's `CREDITS.md`.

**Manifest replacement and numbering:**

- Re-exporting into the same output folder replaces `CREDITS.md` and `licenses.csv` when every file listed in the existing `licenses.csv` belongs to the folder being overwritten.
- When an existing manifest covers *other* files in a shared parent directory (for example, Kohya's `10_concept/` next to an earlier `20_concept/`), Crucible preserves it and writes the new manifest beside it as `CREDITS.2.md` / `licenses.2.csv`.
- Identical manifest content is left untouched. The Export page reports the exact manifest filenames written when each run finishes.

Four license filters are available in the Export page's filter panel:

- **Commercial-use only** — keeps only images whose license permits commercial use.
- **Exclude unlicensed images** — drops images with no license at either the image or dataset level. Free-text licenses count as licensed and are kept.
- **Exclude no-derivatives** — drops CC BY-ND images because exports produce resized, cropped, or re-encoded copies. Only licenses *known* to be no-derivatives are dropped, so custom free-text entries (for example, `"CC BY-ND (custom)"`) remain; the export preview reports how many shipping images carry an unclassified custom license so you can check them before exporting.
- **Specific licenses** — a collapsible checklist covering the standard vocabulary, custom licenses in the dataset, and **No license recorded** (useful for exporting images that still need a license). Check the licenses you want to keep; checking none disables the filter.

If any images have no license, the export preview displays an advisory warning showing the total count and how many will ship after all other filters (such as caption or aesthetic score) are applied. If none survive those filters, the preview says so; otherwise it notes that they will appear as unlicensed in `CREDITS.md`. This warning never blocks an export.

See [Export](export.md) for the rest of the export options.
