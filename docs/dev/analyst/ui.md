# The Health page, notes editor and goal fields (frontend)

The browser side of M12 phase 1: `HealthPage`, the notes editor, the goal fields in the
dataset dialogs and the card badge. The report and the routes they call are
[health.md](health.md) and [notes.md](notes.md); the family hub is
[../analyst.md](../analyst.md). How a user reads the page is `docs/analyst.md`.

## Files and query keys

| File | What |
|---|---|
| `frontend/src/pages/HealthPage.tsx` | The page's 3-tab layout (`Findings` \| `Attributes` \| `Content Groups`, persisted in `sessionStorage` `health-tab-${datasetId}`): header, underline `.tabs`, tiles, goal card, findings grouped by severity, resolved, folded Dismissed list, `BatchTaggerModal` for stale-attribute re-tagging, and the notes rail |
| `frontend/src/components/health/SummaryTiles.tsx`, `GoalCard.tsx`, `NotesRail.tsx`, `DismissDialog.tsx`, `ReflagModal.tsx` | The severity tiles and their filter, the goal edited in place with the snapshot line, the notes column and its meter, the dismiss dialog, and the re-flag confirmation dialog with before/after counts and a user-toggleable snapshot checkbox |
| `frontend/src/components/health/FindingCard.tsx` | One finding as a card, shared with the chat's related-findings strip (`compact` there); `severity.ts` holds the labels, group headings, hints, badge classes and colours |
| `frontend/src/components/health/notesShare.ts` | `CHARS_PER_TOKEN` and `NOTES_WARN_SHARE`, shared by the notes rail and Settings → Analyst (`chat-settings.md` § Settings → Analyst) |
| `frontend/src/components/health/useFindingActions.ts`, `useHealthReport.ts` | The "Open in gallery" and fix navigation, and the report's query, both shared with the chat (`chat-ui.md`) |
| `frontend/src/components/health/NotesEditor.tsx` | One scope of notes, as sections of items: add, edit in place, reorder, remove with an Undo toast |
| `frontend/src/components/health/DocsPanel.tsx`, `AttachmentModal.tsx`, `AttachmentLibraryModal.tsx`, `useAttachmentUploadDrop.ts` | The **Docs** tab inside `NotesRail`: file upload (click or drag-and-drop, 25 MB client check via shared `useAttachmentUploadDrop`), paste text, inline confirm on private doc Remove (one-click Unlink for library docs), 680 px view/edit modal showing the dataset's disambiguated `effective_slug` and shared-library edit notice, and 680 px shared library link/unlink/delete/drag-and-drop modal (rendered outside the Docs panel drop zone, with optimistic `pendingLinks` checkbox state) |
| `frontend/src/components/common/FilteredImagesModal.tsx` | A finding's images ("Show images"), shared with the Stats page's bar click-through (`docs/dev/statistics-panels.md`) |
| `frontend/src/components/datasets/GoalFields.tsx`, `goalDraft.ts` | The goal and target resolution fields in `NewDatasetDialog` and `EditDatasetDialog`, and the draft's parsing |
| `frontend/src/components/datasets/HealthBadge.tsx` | The card and compact-row badge |
| `frontend/src/api/health.ts`, `frontend/src/api/notes.ts`, `frontend/src/api/noteAttachments.ts` | The clients, `FilterSpec` and `filterSpecParams`, the notes query keys, and the attachment/shared-library query keys (`datasetAttachmentsKey`, `LIBRARY_ATTACHMENTS_KEY`) |
| `frontend/src/components/health/ContentSection.tsx`, `frontend/src/api/contentGroups.ts` | Tab 3 (**Content Groups**), with its own query, dashed `CLIP est.` styling, search/sort, inline Auto/Custom switcher, and the shared Auto/Custom modal it opens: `docs/dev/analyst/content-groups-ui.md` § The shared modal, Health overview and Gallery filter |

Query keys:

- `["dataset-health", datasetId]`, the report. Every finding is a count over the dataset's
  rows, so any write that changes captions, tags, scores, flags, licences or the image set
  must refresh it. It reaches them four ways: it is in `DATASET_CONTENT_SCOPE` and
  `PROVENANCE_SCOPE` (`constants/queryKeys.ts`); `frontend/src/hooks/useTopBarJobEvents.ts`'s `IMAGE_MODIFYING_JOB_TYPES`
  handler invalidates it (`docs/dev/frontend/invalidation.md`); `TagConsolidatePage`'s
  `CACHE_KEYS` lists it; and **every hand-written invalidation of `["tag-stats", id]` is
  followed by one of `["dataset-health", id]`** (`BulkEditForm`, `ImageCard`,
  `SelectionToolbar`, `BulkDeleteForm`, `ImageDetailPage`, the versioning panels). Keep that
  pairing when adding a writer; a missing one leaves a Health pane beside the editing pane on
  old counts until "Check again". The Edit dialog invalidates it too, since the goal changes
  which findings apply.
- **The card and sidebar badges refresh after the report, not with it.** Building the report is
  what writes `health_summary`, so the report's one query function (`useHealthReport`, which
  the Health page and the chat both call) independently checks both `["datasets"]` and
  `["dataset", id]` after the report arrives and invalidates whichever cached summary differs
  from `r.summary` (updating both the Datasets card badge and the Sidebar Health badge).
  Invalidating alongside the report request raced: the dataset query came back first, still
  old, and stayed fresh for 30 s.
- `["dataset-notes", datasetId]` and `["app-notes"]`, the two note scopes (`datasetNotesKey`,
  `APP_NOTES_KEY` in `api/notes.ts`). A dataset-notes write also invalidates the report, since
  removing or restoring a dismissal note changes it.
- `["dataset-attachments", datasetId]` (`datasetAttachmentsKey`),
  `["note-attachments-library"]` (`LIBRARY_ATTACHMENTS_KEY`),
  `["dataset-attachment", datasetId, id]` (`datasetAttachmentDetailKey`), and
  `["note-attachment-library", id]` (`libraryAttachmentDetailKey` in
  `api/noteAttachments.ts`). Every create, upload, edit, delete, link, or unlink mutation
  invalidates `datasetAttachmentsKey(datasetId)`, `LIBRARY_ATTACHMENTS_KEY`, and
  `["chat-preview"]` (since `build_context` sends the attachment index under `notes`);
  editing a shared library doc in `AttachmentModal` and deleting a shared library doc in
  `AttachmentLibraryModal` both invalidate the `["dataset-attachments"]` prefix so every
  open dataset pane refreshes immediately (and library delete removes stale detail cache
  entries for that id).
- **The goal card's save** writes the returned row into `["dataset", id]` (so the card never
  shows the old goal while a refetch runs) and invalidates `["datasets"]`, the report (the goal
  and target change which findings apply) and every `["chat-preview"]` (a chat sends the goal).
  Closing the editor hands focus back to its Edit button.

## Routing

A routed, pickable dataset page at the six sites of `docs/dev/panes-routing.md` plus the pane picker: `lazyPages.ts`,
the `App.tsx` route `/datasets/:datasetId/health` (the generic `dsPageMatch` covers it),
`PageRenderer`'s `"health"` case, the `PageType` union, `PAGE_OPTIONS` and `NEEDS_DATASET`,
and the Sidebar's Health entry.

**`PageRenderer` does not key it; `HealthPage` keys its own body** (`HealthBody key={datasetId}`).
The page holds drafts, open dialogs, the severity filter and which cards are open, which must
reset on a dataset switch, plus the 3-tab underline `.tabs` bar (**Findings** | **Attributes**
| **Content Groups**; `AttributesTab` in `docs/dev/attributes.md`, `ContentSection` in
`docs/dev/analyst/content-groups-ui.md`), whose active tab persists per dataset in
`sessionStorage` under `health-tab-${datasetId}` (migrating legacy `"health"` → `"findings"`)
so clicking Back from a cross-tab gallery link returns to **Attributes**. A body-level key
gives the reset and re-reads the saved tab without the route remounting.

## The layout

The review pass's ruling 3 (`docs/dev/decisions/21-dataset-analyst.md`'s amendment of
2026-12-09), from the user's mockup.
Top to bottom: the header ("Checked …" from `computed_at` via `formatTimeAgo`, Check again,
Ask the analyst); `SummaryTiles`; `GoalCard`; then two flex columns, the findings (grow 999,
basis 560 px) and `NotesRail` (grow 1, basis 340 px, no max width), so the rail stays near its
basis beside the findings and fills the row when a narrow pane wraps it below them.

- **The tiles** are All findings, Errors, Warnings and Info as `aria-pressed` buttons, and
  Resolved, a plain box with the resolved ids as its tooltip. Their counts are of
  `report.findings` (open findings only), as the groups below are; "worse" is a finding whose
  `was` is set and below its count. Picking the active tile goes back to All. The filter is
  page state, never persisted.
- **The groups** are one `<section aria-label>` per severity, worst first (`SEVERITIES`).
  Under All, an empty severity is left out; picked on its own, it shows its heading and
  "nothing here".
- **The info severity reads "Info"**, not "Note" (the user's ruling of 2026-12-09), so it
  cannot be confused with the notes rail beside it. That is a frontend label only: the API
  value stays `info`.
- **Dismissed** is a folded `aria-expanded` button, not `<details>`, under
  `data-testid="dismissed"`.
- **No per-finding "Ask the analyst"**: the mockup drew one in the expanded part, and the
  user left it out (2026-12-09); the chat has no way to start with a message filled in.
- **Content Groups lives in Tab 3**, off the Findings column, so Tab 1 stays focused on
  findings and notes while `ContentSection` gets search, sort, inline `Auto | Custom`
  switching, and bounded scroll (`docs/dev/analyst/content-groups-ui.md` § The shared modal,
  Health overview and Gallery filter).

## The finding row

The row is `FindingCard`, shared with the chat. On the Health page it folds: `onToggle` turns
on the folding mode, where the title is an `aria-expanded` button, there is no severity badge
(the group heading says it), the fix button leads as the primary action, and the evidence
(`numbers`), the resurfaced line and "Open in gallery" show only when expanded. **A resurfaced finding or one with out-of-date quality flags starts expanded** (`openByDefault`
in `HealthPage`): its warning line explains why right on the card (and for outdated flags, the
banner above the findings explains it too). When `report.outdated_flags` is non-empty, `HealthPage` also shows an `outdated-flags-banner`
above the findings (so a threshold change from 0 flagged images to N still surfaces) with
**Re-flag from stored scores…**, and each affected `FindingCard` carries an `Out of date`
badge and a per-check **Re-flag…** button opening `ReflagModal`. For the `stale_attributes`
finding, `HealthPage` passes `onRetagStale`, adding a **Re-tag stale…** action that opens
`BatchTaggerModal` pre-scoped to `scopeSpec={{ attr_stale: true }}` (alongside **Review in
Gallery**). `SettingsPage` invalidates `["dataset-health"]` when
thresholds are saved so an open Health pane updates immediately. The
page keeps only the cards the user toggled; every other card follows that default. The chat's
`compact` card does not fold and keeps both links on its row. Specs open a card with the e2e
helper `expandFinding` before clicking "Open in gallery".

A finding's buttons come from its data, never from the page: "Show images" and "Open in
gallery" only when `filter_spec` is set (the first sends it through `filterSpecParams`, which
drops unset keys, to `FilteredImagesModal`; the second encodes it with the finding's title as a
`?filter=` deep link, `docs/dev/gallery/state.md` § The `?filter=` deep link), the fix button
only when `fix` is set (a `PageType` reached through `usePaneNavigate`, or `"datasets"` for the
Datasets page), and "Dismiss…" always. `numbers` renders generically: known keys get a
readable label (`HUMAN_KEYS`), arrays of `{tag, count}` read as `tag (count)`, and a `hint`
string shows as guidance rather than a value. A new finding therefore needs no frontend change
unless a key wants a better label.

The dismiss dialog is a `ModalShell`; a failed dismiss keeps it open with a toast. In the
notes editor, a new note's text is cleared only once the server accepts it (a 422 past the
cap keeps it), and an edit's editor closes only then too, so a refused edit keeps what was
typed. `onEdit` returns `update.mutateAsync`'s promise for that: one mutation serves every
row, and a `mutate` callback runs only for its latest call, so a row saved just before
another would never close. An editor left open must not send twice, so a blur is ignored
while the row's save is in flight, and again on text the server has just refused; Enter
retries it. An edit re-seeds its draft from the item each time it opens, so a
stale draft from another pane is never saved back over a newer edit. Restore in
the Dismissed list removes the dismissal note, which is what un-dismissing is.

## The notes rail

`NotesRail` sits beside the findings in a sticky, bounded-height card (`.health-notes-rail` inside `.health-findings-wrap`, collapsing to a non-sticky 540 px max-height card under 919 px container width) so long note lists scroll internally instead of stretching the whole page. `HealthBody` owns its own bounded scroller (`height: 100%; minHeight: 0`, as `CaptioningPage` does so `<main>` does not steal scroll outside pane mode) and writes `--health-view-h` via a `ResizeObserver` so the rail fits both single-pane and split-pane heights, falling back to outer-rail scrolling on very short viewports. It shows one tab at a time, behind `"This dataset"`, `"About me"`, and `"Docs"` tabs (the WAI tablist pattern: Left/Right/Home/End keys cycle all three tabs; `"Docs"` displays a count badge when the dataset has attachments), with `NotesEditor` keyed on the tab so a half-typed note never carries across. The "used / limit characters" line and its bar (`NotesMeter`) stay pinned above the scrolling list (`.health-notes-meter-wrap`) on the two note tabs (`tab !== "docs"`); the rail reads the same notes query, so it costs no request. Its text is unchanged because `notes-limits.spec.ts` asserts it. On `tab === "docs"`, `NotesRail` renders `DocsPanel` (opening `AttachmentModal` for paste/view/edit and `AttachmentLibraryModal` — with optimistic `pendingLinks` checkbox state so toggling links never flickers before refetch — for managing and linking shared library docs), since attached docs do not count against the notes character limit.

Inside `NotesEditor`, a pinned filter bar (`.health-notes-controls`) holds a keyword search input (`notes-search`, shown when the scope has notes) and, on the dataset tab, section quick-filter pills (`All`, `Prefs`, `Decisions`, `Open` with counts). Below it, `.health-notes-body` scrolls the collapsible section accordions (`Preferences`, `Decisions`, `Open items` / `About me`, each starting expanded). When `Preferences` includes dismissal notes (`finding_id != null`), an inline toggle hides or restores them. Long notes (> 150 chars or > 3 lines) clamp to 3 lines with a `Show more` / `Show less` toggle, and row controls (`Move up`, `Move down`, `Remove`) reveal on hover or keyboard focus (`:focus-within`) so note text gets full width. Reordering is disabled while a search or dismissal filter hides sibling rows, preventing stale index writes.

**The context share is against this dataset's latest chat's model** (the user's ruling of
2026-12-09): the most recently updated chat with a `provider_id`, its `model` or else the
provider's `default_model`, sized by `GET /providers/{id}/context-window` under the key
Settings uses. The share is the shown scope's characters ÷ `CHARS_PER_TOKEN`, so it is that
scope alone, while a chat sends both. No chat, no provider, or a window the server does not
know: no share, just the counter. The rail names Settings → Analyst in text.

## The goal fields

`GoalFields` (in the dialogs) and `GoalCard` (on the Health page) keep target resolution and caption token limit as typed text, so blank can mean "use default" (`NumberField` holds a number and cannot). `parseTarget` returns `null` for blank, a number in 64–16,384, or `undefined` for anything else; `parseTokenLimit` does the same for 16–4,096. An invalid value disables Create or Save and shows an inline alert. In read mode, `GoalCard` always displays both active limits — showing `target 1024 px (default)` (`DEFAULT_TARGET_RESOLUTION`) and `caption limit 77 tokens (default)` (`DEFAULT_CAPTION_TOKEN_LIMIT`) when unset — so neither setting is hidden behind **Edit**. The Edit dialog sends `target_resolution: null` / `caption_token_limit: null` for blank, the explicit null the backend reads as "clear" (`notes.md` § The goal fields), and all three fields join its `renameChanged` check.

## The badge

`HealthBadge` reads `Dataset.health_summary` and shows the worst level present, errors before
warnings; it is hidden when the summary is null (no report built yet) and when there are only
info findings, which are not worth a pill on every card. Its tooltip says when the counts last
changed (the write is skipped when they are equal), since they can lag (`health.md`
§ The card badge). The card and the compact row both
render it; change them together, as with the video badge.

## Tests

`frontend/e2e/health.spec.ts` opens the report, dismisses a finding with a reason, finds it
under Dismissed and as a preference note, opens another finding's images and restores the
dismissal; another filters by a tile and back, edits the goal in place (a bad target refuses,
a saved goal clears `no_goal` and survives a reload) and switches the notes tabs; a third
checks the card badge; another verifies `GoalCard`'s default/custom target resolution and
caption token limit display alongside `NotesRail`'s bounded scroller, section pills,
collapsing, dismissal toggle, keyword search, reorder guard, and long-note clamping. Five
more cover the gallery's `?filter=` link that "Open in gallery" writes
(`docs/dev/gallery/state.md`): the chip, a malformed link, the detail view's round trip, a
link the caption select holds, and subfolder and label links. The goal fields are in
`datasets.spec.ts`. `frontend/e2e/note-attachments.spec.ts` covers the **Docs** tab in
`NotesRail` (pasting and uploading dataset-private docs, creating/linking/editing a shared
library doc via `AttachmentLibraryModal` and `AttachmentModal`, and verifying the
`Reference attachments` block in **What gets sent** toggles with **Notes**).
