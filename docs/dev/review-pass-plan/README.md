# M12 review pass

**Status: transient (2026-12-09).** The design plan for the changes the user asked for after
reviewing `feat/analyst` on 2026-12-09. Its place in the order is in
[../roadmap.md](../roadmap.md) (M12, before the final PR). The rulings below are the user's,
made that day against a clickable mockup kept outside the repo (the user has the link). At
wrap-up, fold them into an amendment of [decision 21](../decisions/21-dataset-analyst.md),
move each part's durable rationale into the topic file that owns its code, and delete this
folder.

## What the review found

1. In split view, opening a dataset in the first pane does not change the sidebar's active
   dataset. The cause: `usePaneNavigate`'s `go` only sets the pane's view inside a pane and
   never changes the URL, while the Sidebar reads the dataset from the URL
   (`useMatch("/datasets/:datasetId/*")`).
2. Dataset notes stop at a fixed 4,000 characters (`DATASET_NOTES_CAP_CHARS` in
   `backend/services/notes_service.py`; "About me" at 2,000, one note at 2,000 by the input's
   `maxLength` in `NotesEditor.tsx`), with no way to change it.
3. The Health page is one long column, with the notes below every finding.
4. Check captions can start only from the Captioning page, for the whole dataset, with two
   scopes; the gallery's selection and the image detail page cannot start one. Its panel is
   stacked under Live progress on an already crowded page.

## Rulings (the user, 2026-12-09)

1. **The sidebar fix lands first**, on its own, before the rest of the pass.
2. **The notes limits become settings** in Settings → Analyst, one per scope, defaulting to
   today's 4,000 and 2,000. The one-note limit follows the dataset limit. Beside them, a bar
   shows what share of each provider's context window full notes would take.
3. **The Health page** gets summary tiles that filter the findings by severity, the goal
   editable in place, findings grouped by severity with their numbers shown on expand, the
   notes in a right-hand column with "This dataset" and "About me" tabs, and the dismissed
   findings folded at the end.
4. **The Captioning page splits into Write and Check modes.** Both share one "Which images"
   block. The settings become foldable sections, each with a one-line summary when closed,
   and a run column on the right holds the count, Start, live progress and the last run.
   **Prompt presets are chips directly above the prompt**, never folded away. "More" holds
   target resolution, the tag threshold and object detection, the last two dimmed unless the
   picked model supports them. Pipeline steps get their own section.
5. **Check captions takes the same scope options as captioning**: Selected, subfolder,
   minimum aesthetic score and flags to skip, plus "Answered no". It can start from the
   gallery's selection bar (a dialog) and from the image detail page ("Check this caption").
6. **The gallery's selection bar docks below the grid** and never covers images. The user
   picks which actions show and in what order ("Customize bar…" at the foot of its More
   menu); a shown action that does not fit the pane's width moves into More under "Didn't
   fit". Delete and Clear stay fixed on the right. The choice is **saved on the server and is
   one for all datasets**.
7. **The gallery's filter row is tidied**: search, sort and captions stay on the row, the rest
   sit behind "Filters · N" (N counts the active ones), each with "Pin to row". Active
   filters that are not pinned show as removable chips. **Pins are saved per dataset**, like
   the filter values.

8. **Both Captioning modes share the "Which images" filter values** (step 4): one subfolder,
   score floor and set of skip flags per dataset, read by Write and Check alike; only the
   option (Uncaptioned only, Answered "no", …) is per mode.
9. **Check mode's Selected works as the gallery dialog does** (step 4): it skips captions
   with a current answer unless **Ask again** is ticked. An edited caption's answer is stale,
   so it is asked either way; asking again only repeats a question, and costs a paid call
   on a billed provider.

## Proposals standing as defaults

Drawn in the mockup and not ruled on; change them if the user does.

- The bar's default actions: Caption, Check captions, Score, Edit, Labels, Move to, Compare.
- Upload, Import folder and Rescan fold into one "Add images ▾" menu, with the subfolder
  choice inside it.
- Pins are stored beside the filter values in `gallery-state-<dataset id>`.
- The image detail page's check uses the provider and model last picked in Check mode
  (`CAPTION_CHECK_CHOICE_KEY`); with none picked, the button opens Check mode instead.
- The context bar counts about four characters per token and warns past a quarter of a
  window.
- The Health finding cards keep today's buttons: the fix, "Show images", "Dismiss…", with
  "Open in gallery" moved into the expanded part.

## Order

One PR each into `feat/analyst`, Opus-reviewed, with user docs and e2e where a journey
exists:

1. The sidebar fix (ruling 1).
2. Notes limits as settings: two `ThresholdSettings` columns beside
   `analyst_chat_budget_tokens` (a migration), read by `notes_service.cap_for`, and the
   Analyst tab's controls.
3. Check captions' scope and entry points. `CaptionCheckRequest`
   (`backend/schemas/caption_check.py`) gains `subfolder`, `exclude_flags` and
   `min_aesthetic_score`, applied through `image_scope.flag_exclusions` as captioning does.
   It already takes `image_ids`, where an empty list checks nothing.
4. The Captioning page's Write and Check modes (ruling 4), sharing one scope component.
5. The Health page's layout (ruling 3).
6. The gallery: the docked, customizable selection bar (`SelectionToolbar.tsx`, today
   `sticky bottom-6`), then the tidy filter row (`GalleryPage.tsx`). Two PRs if the diff is
   large; the bar's server-saved choice follows `docs/dev/app-stored-data.md`.
