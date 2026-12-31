# Workspace

The application shell: sidebar navigation, in-app help guides, dialogs, background jobs and the top bar, hardware meters, split view, logs, and booru tag lookup. Starting, restarting, and shutting down the server — and managing database backups — are covered in [Server](server.md); the local filesystem explorer in [File Browser](file-browser.md).

Available from: page headers, the top bar, the sidebar, and the pinned bottom Utility Dock (**Booru**, **Files**, **Logs**, **Settings**); dialogs and Split View work on every page.

## Sidebar navigation

The sidebar adapts between **Global** pages (`/datasets`, `/booru`, `/file-browser`, `/logs`, `/settings`, `/compare`) and **Dataset** pages while keeping the top **Datasets** link (with count) and the pinned bottom **Utility Dock** in the exact same screen positions:

- **Global view** — Shows **Datasets** followed by **Recent datasets** (up to 6 most recently opened or updated datasets) for one-click jumps to a dataset's Gallery.
- **Dataset view** — Shows a compact **Dataset + Version switcher card** (switch datasets while staying on the same sub-page, or expand the version row to pick a branch or restore a recent snapshot) followed by four grouped sections:
  - **Curate**: Gallery (image count), Score images, Stats, Health (open error + warning count), and Analyst (with an open-beside button and an active dot while streaming or running a plan).
  - **Refine**: Captioning, Bulk Edit, Consolidate Tags.
  - **Automate** *(collapsible; shows an active or paused dot when collapsed with live work)*: ComfyUI, Runs (badge when runs or Analyst plans are active/paused).
  - **Ship & Iterate**: Versions, Export, Training (run count).
- **Pinned Utility Dock** — Sits directly above the hardware meters on every screen with four slots (**Booru**, **Files**, **Logs** with a red error dot when JS errors are logged, and **Settings**). Turn off **Show Booru Browser in sidebar** in **Settings → UI Behavior** to collapse it to three slots.

## In-app help and guides

- **Documentation browser** — Click the **book** icon on the right side of the top bar (beside Keyboard shortcuts) to open the in-app documentation browser. It opens to the guide for the page you are currently viewing, with a collapsible grouped sidebar of all guides, full-text search across every topic and section, a section jump dropdown, and Back history.
- **`? Guide` popover** — Every main feature page has a **`? Guide`** button in its header. Click it for a plain-language overview of what the page does, key workflow tips, suggested next steps, and a **Read full documentation** button that opens that page's full guide in the documentation browser. Press `Esc` or click outside to close it.
- **Inline `?` help tips** — Technical settings and controls across the app (such as quality thresholds, token budgets, scoring modes, and run limits) include a small **`?`** button beside the label. Click it for a short explanation without leaving the page.
- **Reopening Getting started** — On the **Datasets** page, click **`? Guide`** and choose **Show getting started checklist** to bring back the 4-step workflow checklist anytime after dismissing it ([Datasets](datasets.md#creating-and-managing-datasets)).

## Dialogs

All dialogs and confirmation prompts across the app support keyboard navigation and screen-reader dialog announcements:

- **`Esc` to close** — Closes the active dialog. When one dialog is stacked over another (such as a folder picker over Import, or a lightbox over Filtered Images), `Esc` closes only the top one.
- **Focus trapping** — `Tab` and `Shift+Tab` cycle inside the dialog and return focus to the trigger button when it closes.
- **Backdrop click** — Clicking the dimmed backdrop closes non-destructive dialogs (such as Import, Generation info, Stats drawers, ComfyUI pop-ups, and New Category). Destructive confirmations never close on backdrop click — use `Esc` or **Cancel**.
- **In-progress runs** — Processing dialogs (upscale, LUT, crop, watermark removal, thumbnails — both from the selection bar and from Image Detail) stay open on `Esc` while running so they can report their result when done. **Re-extract at full resolution** can be closed mid-run without stopping the job ([Frame extraction](video-extraction.md) · [Re-extracting frames](video-reextract.md)).

## Background jobs & the top bar

Every long-running operation — captioning, scoring, import, export, detection, versioning, generation — runs as a background job. You can keep working while it runs and queue additional jobs behind it.

The center of the top bar shows live job status:

- **Running job** — A progress pill with the job label, a progress bar, and a `done / total` count. Jobs without progress reporting show an indeterminate bar; jobs with a percentage but no completed items yet (such as frame extraction detecting shots) show the bar with no count instead of a misleading `0 / 0`. Click **×** to cancel the running job.
- **Queued jobs** — An `N queued` badge with a chip per waiting job, each with its own **×** to remove it. Beyond three jobs, the rest collapse into **+N more** (hover over it to see their names).
- **Cancel all** — Cancels every queued job and the currently running job.
- **Uploading files** — Drag-and-drop uploads display a separate pill with a file count that turns amber if any file fails, staying visible if you navigate away mid-upload.
- **Paused runs, Analyst Plan & GPU status pills** — Appear only when needed: an amber **Run paused** / **N runs paused** pill for paused [automated ComfyUI runs](runs.md#paused-runs-and-locked-actions) (links to **Runs** for one dataset, or opens a dataset picker when paused runs span datasets); an amber **Plan paused · {reason}** pill (opens that plan's chat) or **N plans paused** pill (opens **Runs → Analyst Plans** for one dataset, or a dataset picker across datasets) when an [Analyst plan](analyst-plan-and-run.md) awaits calibration, audit review, budget, or error handling; a subtle **Plan running · Step X/Y** pill while executing; and a provider-agnostic **GPU busy · {job}** or **Waiting for LLM slot** pill only during active local GPU handoff contention or slot waits (completely hidden when idle or using remote APIs).
- **Ready** — Shown when no jobs, active plans, or GPU waits are active.
- **Documentation** — Click the book icon on the right to open the in-app documentation browser for the current page or search all guides.
- **Keyboard shortcuts** — Click the keyboard icon on the right (or press `?` anywhere outside a text field) to open the [Keyboard Shortcuts](keyboard-shortcuts.md) reference.

Jobs run one at a time in submission order, so queuing several runs back to back is the standard workflow.

## Hardware meters

The bottom of the sidebar displays live **CPU**, **RAM**, and **GPU** meters, refreshed every few seconds. The GPU row shows VRAM usage and is labeled with your card's name — handy for checking headroom before loading a large captioning model or verifying VRAM was released after unloading. Rows show "No CPU data", "No RAM data", or "No GPU data" when a reading is unavailable (for example, with no supported GPU).

## Split View

Split the workspace into two or more independent panes:

- Toggle Split View with the **Columns** icon in the top-right toolbar.
- Split any pane horizontally or vertically using the split buttons in its header; split panes can be split again.
- Press `` ` `` or `§` (the key above `Tab`; add `Shift` to go backward) to cycle focus between split panes, or `Tab` directly into another pane to make it active ([Keyboard Shortcuts](keyboard-shortcuts.md)).
- Each pane has its own dataset selector and page selector (for example, **Gallery** beside **Stats**).
- Drag the resize handle between panes to adjust proportions, or close all extra panes to return to single view.
- Layout and pane contents persist across reloads. The first pane stays synced with the address bar and sidebar links (changing either updates the other).
- **Settings** and **Logs** open full-width over Split View; your panes return when you navigate back to a dataset page.

## Logs

Open the global **Logs** page from the sidebar to view two tabs:

### History tab

- Lists up to 200 recent background jobs, newest first.
- Each row shows a status badge (`pending` / `running` / `done` / `failed` / `cancelled`), label, dataset ID chip, relative timestamp (hover over it for the exact time), duration, and item count. Finished jobs show `done/total` (`3000/3000`), stopped captioning jobs show how far they got (`1200/3000`), and other stopped jobs show their total input count (`3000 items`).
- Failed jobs display their error message in red below the row.
- Completed jobs that dropped some items show an amber summary below the row with the count and cause (for example, naming an LLM provider and its timeout so you can adjust it in [Settings → LLM Providers](llm-providers.md)). This is read from the stored job record and persists across reloads.
- **Retry button** — Shown on failed or canceled jobs for supported job types:
  - **Scoring jobs** — Queues `Retry: …` to score only unscored or stale images, like [Score what's missing](scoring.md#stopping-and-finishing-a-run) (queues nothing if none remain). Already-scored images keep their scores, so start a fresh run from **Score images** if you intended to overwrite existing scores with another model.
  - **Check captions, Look for & Attribute tagging** — Picks up where the stopped run left off, retrying only unreached or failed images (retrying a stopped attribute calibration job never auto-promotes it to a full run).
  - **Unavailable cases** — No Retry button appears if the dataset was deleted, or for jobs started by an automated ComfyUI run (resume the run on **Runs** instead).
- Filter jobs by label, type, or dataset ID with the search box, or click **Refresh** to reload.
- Finished jobs are kept for **30 days**, and at least the 500 most recent runs are always retained regardless of age; older entries are pruned at server startup. Queued and running jobs are never removed.

### Errors tab

- Captures JavaScript runtime errors (`window.onerror`), unhandled promise rejections (`unhandledrejection`), and React render errors (ErrorBoundary).
- Each entry shows timestamp, type badge (`error` / `rejection` / `render`), message, source file/line, and a collapsible stack trace.
- Click **Copy Errors** to copy all entries as plain text, or **Clear** to remove them and clear the red dot on **Logs** in the sidebar Utility Dock.
- **Persistent overlay** — A bottom panel opens automatically whenever a new JavaScript error occurs so you can inspect it without switching pages. Close it with **×**; the red dot on **Logs** in the sidebar Utility Dock remains until you clear the errors.

## Booru Tag Lookup

Open **Booru** in the sidebar dock (page heading **Booru tags**) to search image boards for canonical tag names and post counts:

- Searches **Safebooru** (SFW) or **Gelbooru** (requires an API key and user ID in **Settings → API Keys** or `.env`). Safebooru shares Danbooru's tag list and queries `danbooru.donmai.us` because Safebooru blocks automated requests.
- Reports connection or HTTP errors (such as `HTTP 403`) directly instead of showing an empty list.
- Displays tag name, category (character, artist, copyright, general, or meta), and post count.
- Configurable result limit (20, 50, or 100), cached for 5 minutes.
- Click **Copy** on any row to copy that tag to your clipboard.
