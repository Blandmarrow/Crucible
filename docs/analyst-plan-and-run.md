# Plan-and-Run Auto Mode

Plan-and-Run Auto Mode lets [Analyst Chat](analyst-chat.md) draft a validated multi-step curation plan—such as creating attribute axes, batch-tagging a large dataset, solving a balanced quota set, visually auditing the picks, and backfilling dropped outliers—and run it start-to-finish after you approve a single **Plan Card**.

For interactive chat setup and model tips, see [Analyst Chat](analyst-chat.md). For privacy toggles and budgets, see [What the Analyst Sees](analyst-context.md); for read-only lookup tools, see [Analyst Tools](analyst-tools.md); for single-step proposals, confirmation cards, and the standalone action catalogue, see [Analyst Suggestions](analyst-suggestions.md) and [Analyst Actions](analyst-actions.md).

## Prerequisites and setup

- **Tool support**: The chat's model must pass **Check tool support** before the analyst can draft plans (`propose_plan`). Crucible runs this check automatically on your first chat message (running it beforehand in Settings or **What gets sent** is optional).
- **Vision steps**: Plans that include `tag_attributes` or `visual_audit` send dataset images to the model and require all three image gates (matching interactive [image sharing](analyst-context.md#what-gets-sent)):
  1. The chat's **Images** toggle is enabled in **What gets sent**.
  2. The provider's **Allow sending images to this provider** switch is enabled in Settings → [LLM Providers](llm-providers.md#llm-providers).
  3. The model has passed **Check vision**—or is still unchecked, in which case Crucible runs **Check vision** automatically when the first vision step starts (failed or 256 px-capped models stay blocked; if an automatic check fails or cannot finish, the plan pauses cleanly so you can fix the provider or model and **Resume** or **Retry step**).
- **Billed provider defaults**: Billed providers share **Numbers** only by default, so turn on **Images** (for vision steps) and **Name and goal** (for attribute axes and quota solving) in **What gets sent** before asking for a plan that uses them.
- **One active plan per dataset**: Only one plan can run on a dataset at a time (including while a paused plan is still stopping its current batch).

## Reviewing a draft Plan Card

When you give the analyst a multi-step curation goal, Crucible validates the 1–12 step workflow (checking GPU/VRAM step order, CLIP embedding and axis prerequisites, chat privacy, and safety tiers), estimates token cost, and attaches a **Plan Card** beneath the reply. Nothing starts until you click **Approve & Run**; click **Reject** to set a draft aside.

- **Exact server-generated step details**: Each step row shows a **`Tier 0 · Auto`** or **`Tier 1 · Reversible`** badge and Crucible's own description of what will actually execute—the exact action name, arguments, scope (`output of Step N`, `filter #N`, `entire dataset`, or app-wide threshold), audit goal, quota constraints, and token/image estimates—rather than relying only on the model's step title. When a plan runs local scoring (`ensure_scores`) before vision LLM steps (`tag_attributes` or `visual_audit`) on a local provider with **Local GPU Handoff** enabled in Settings, a non-numbered phase divider marks the automatic GPU handoff between them (omitted on remote providers or when **Local GPU Handoff** is off).
- **Per-plan token cap**: Optional cap field on the draft card. On billed providers, leaving it blank uses your **Default per-plan budget** from Settings → [Analyst](llm-providers.md#analyst) (default 500,000 tokens); on free providers, leaving it blank runs without a cap unless you enter one. Direct links to Settings → **Analyst** appear on the card whenever Tier 1 edits are turned off in Settings or a billed plan pauses on the daily token budget. Every vision step (`tag_attributes`, `visual_audit`) and its cutoff retries also obey the provider's **Max tokens** hard ceiling.
- **Visual audit encoding**: Draft Plan Cards containing a `visual_audit` step include a **Visual audit: lossless PNG** checkbox (checked by default) so compression-artifact checks inspect real pixels; uncheck it to send smaller JPEG (`q=90`) payloads instead.

## Three safety tiers

- **Tier 0 (Read-only scans & derived sets)**: Scoring (`ensure_scores`), creating attribute axes (`create_axes`), batch attribute tagging (`tag_attributes`), near-duplicate search (`find_near_duplicates`), quota solving (`solve_quota`), visual audits (`visual_audit`), quota backfill (`backfill_quota`), and building fixed image sets (`make_set`) run automatically once you approve the Plan Card.
- **Tier 1 (Reversible edits — double opt-in, off by default)**: Adding or removing labels, moving images to folders, replacing caption text, adding or removing trigger words, merging tags, and setting quality thresholds require **both**:
  1. Enabling **Allow plans to auto-run reversible edits** in Settings → [Analyst](llm-providers.md#analyst).
  2. Ticking the unchecked confirmation checkbox on each Plan Card, which lists every Tier 1 step's exact action, arguments, and scope right beside the checkbox.

  Crucible takes **one pre-plan snapshot** (labeled **Analyst plan** on **Versions**) before the first image-modifying Tier 1 step when both Versioning and **Take a snapshot before each action** are on (threshold-only plans take no snapshot). Every completed Tier 1 step also keeps its own **Undo** button right on the Plan Card and reports any partial-undo summary (for example, captions skipped because you edited them manually afterward).
- **Tier 2 (Destructive or generative edits)**: Deleting duplicates, moving to rejects, upscaling, captioning, recaptioning, and exporting never auto-run inside a plan. After a plan finishes, the analyst can still propose them as normal manual [action cards](analyst-suggestions.md#suggested-actions).

## Calibration review on large datasets

When a `tag_attributes` step covers more than 60 images, the plan tags a 30-image calibration sample first, projects quota feasibility onto the full pool, and pauses as **Calibration ready**:

- Click **Review Calibration** to inspect thumbnails, click to correct mistakes, and review the per-axis disagreement matrix. If you adjust an axis rubric during review, promoting full tagging re-pins the updated rubric and starts a fresh full run.
- Click **Approve & Run Full** on the Plan Card (or **Promote to full run** inside the review window) to continue.
- If the plan's token cap was reached during calibration or its summary reply, the review window disables **Promote to full run** with a notice and the Plan Card offers the cap input alongside **Raise cap & Run Full** and **Run Full without cap**.

## Visual audit review and backfill

Completed `visual_audit` steps include a **Review Audit** button showing the frame mode badge with exact sent pixel size—`1×1 frames (1024 px)` (following the provider's **Max image size** directly, unless overridden) or `4×1 frames (4 × 512 px)` (clamped by **Max image size**, never low-res contact sheets, with `1×1` per-cell fallbacks sent at the `1×1` resolution and counted beside the badge)—an encoding badge (**PNG (lossless)** by default, or **JPEG (q=90)** if unchecked on the Plan Card), per-image thumbnails, `Keep` / `Drop` / `Flag / retag` badges, 1-line reasons, and filter pills. Images that failed the audit appear with a **Failed** badge, their error message, a **Failed** filter pill, and no override buttons.

- **Review pause before backfill**: Whenever a visual audit drops or flags at least one image and a pending `backfill_quota` step follows, the plan pauses automatically before running backfill. Click **Review Audit** to inspect and override verdicts (**Keep**, **Drop**, **Flag**, or **Reset**)—items stay in fixed order as you override them, and each override updates the Plan Card's live counts immediately.
- **Continuing to backfill**: Click **Continue to Backfill** on the Plan Card (or raise/clear the cap first if reached). Backfill replaces only the final dropped images (excluding their near-duplicate groups) and emits a new immutable child set so earlier `[[filter:N]]` chips never change retroactively. If zero images were dropped or flagged (or you overrode every drop back to keep before continuing), backfill is skipped cleanly and carries forward the parent set.
- **Read-only lock after backfill**: Once backfill has run (or been skipped), overrides on that audit run are locked and the review window shows a read-only banner explaining why.

## Pausing, errors, budgets, and automatic summaries

- **Dataset lock**: While a plan is running—and briefly while a pausing plan finishes its in-flight batch—Crucible locks the dataset against conflicting edits (`"Dataset is busy"`).
- **Pause vs. Cancel**: Clicking **Pause** while a step is running stops the active job cooperatively right after its current batch finishes, saves all progress so far, marks the plan **Paused**, and releases the dataset lock so you can click **Resume** later to pick up where it stopped. Clicking **Cancel** stops the running job and marks the plan **Cancelled** (keeping any already-saved tags/scores).
- **Errors**: If a step fails, the plan moves to **Paused on error** with **Retry step** and **Skip failed step** buttons (skipping a failed step excludes it from resume drift checks—for example, if you turned Tier 1 edits off in Settings after a Tier 1 step failed).
- **Per-plan token cap**: If a plan hits its own token cap—whether in **Budget cap reached**, **Paused**, **Paused on error**, or **Calibration ready**—enter a higher limit directly on the Plan Card and click **Raise cap & Resume** (or **Raise cap & Retry step**, **Raise cap & Skip failed step**, **Raise cap & Continue to Backfill**, or **Raise cap & Run Full**), or clear the cap with **Resume without cap** (and its matching variants) without re-running completed steps.
- **Daily billed token budget**: If a billed plan pauses on the daily billed cap while still under its own per-plan cap, the Plan Card directs you to Settings → [Analyst](llm-providers.md#analyst) to raise the daily limit and offers a plain **Resume** button that leaves the plan's own cap unchanged.
- **Automatic summary replies**: When a plan finishes, reaches calibration, pauses for audit review or privacy drift, hits a quota shortfall, or pauses on an error, the analyst automatically writes a summary reply in the chat (the Plan Card shows **Summarizing…** or **Writing summary…** until the reply lands). Summary replies count toward the plan's token total (and today's billed budget) and temporarily block sending new messages in that chat until they finish.

## Working with emitted sets

Whenever a completed or paused plan produces one or more fixed image sets (`solve_quota`, `backfill_quota`, `find_near_duplicates`, or `make_set`), the **Emitted image sets** panel on the Plan Card lists each set's clickable `[[filter:N]]` chip alongside three actions:

- **Open in Gallery**: Opens that exact set in the [Gallery](gallery.md#filtering-and-pinning) beside the chat.
- **Save as Label**: Creates or adds to a global [label](labels.md) covering every image in the set.
- **Export this Set**: Opens [Export](export.md#filtering-images) pre-locked to that exact set (including plain `make_set` sets as well as quota keeps or near-duplicate extras).

## Monitoring plans in Runs and the top bar

You do not need to stay on a chat thread to follow a running or paused plan:

- **Runs → Analyst Plans**: Open **Runs** in the sidebar's **Automate** group and switch to the **Analyst Plans** tab to monitor every plan created for the current dataset across all chats. Each row shows the plan's status badge, step progress (`done / total` and current step), chat name, provider/model, token usage, pause or error reason, and clickable chips for any emitted image sets (opening directly in the Gallery). Use **Pause** or **Cancel** from the row, or click **Resume / Review** (or **Open in Chat**) to jump straight back to that plan's chat thread.
- **Top bar plan pills**: While a plan is active or awaiting review anywhere in Crucible, the top bar shows a live status pill:
  - A single **Plan running · Step X/Y** or **Plan paused · {reason}** pill opens that plan's chat directly.
  - When multiple plans are paused in the same dataset, **N plans paused** opens that dataset's **Runs → Analyst Plans** tab.
  - When paused plans span multiple datasets, clicking **N plans paused** opens a picker listing each paused plan with its dataset name, title, and pause reason so none are hidden, letting you jump straight to any plan's chat.

## Live filters vs. fixed image sets

Clickable `[[filter:N]]` chips in chat replies and Plan Cards come in two kinds:

- **Live filters** (from `count_images` or a Health finding) apply normal Gallery filter controls and update automatically as you edit captions, scores, folders, or labels.
- **Fixed image sets** (from an analyst CLIP visual search, near-duplicate search, combined set builder, Plan-and-Run step, or [quota solver](attributes.md)—whether run in chat via `solve_quota` or on the **Health → Attributes** page) save the exact images that matched when the tool ran. Their chip starts with **fixed set:** and describes how the set was built in Crucible's own words.
  - The analyst can combine earlier `[[filter:N]]` links with AND (`all_of`), OR (`any_of`), and NOT (`none_of`), rank by 1–3 scores (averaged by percentile) or shuffle randomly, and keep the top count or percentage overall or per folder, video, label, or content group. When a simple AND fits in one Gallery filter, Crucible returns a live filter instead of a fixed set. Excluding a Look For run—directly or through a fixed set built from Look For runs—keeps only images that answered the opposite (**no** when excluding matches, **yes** when excluding non-matches) and leaves unanswered images out. Images missing a requested ranking score, or with no source video, label, or active content group when slicing per group, are left out and counted. Because an image can carry multiple labels or belong to multiple independent content groups, taking the top N from each group can leave a group with more than N images in the combined set.
  - Clicking a fixed-set chip opens all matching images in the Gallery beside the chat with an inline emerald set pill on the filter row (zero grid shift). Open the pill's **Set Scope Popover** to switch between **Keep** and **Runner-ups** (or **Extra copies**), click **Save as Label** or **Export this Set**, return via **Back to my filters**, or **Exit Set**. Normal Gallery filters (Captions, Search, Scores, Subfolders, Labels, Attributes, and so on) narrow the set further.
  - Narrowing a fixed set with extra filter conditions (in chat or a link) creates a **live filter over a fixed set**: the set's own members stay fixed, while the extra conditions update live as images change. Tool results and chip tooltips say which kind a link is.
  - The analyst can inspect more images from the set, narrow it with additional filters, or suggest confirmed actions (such as adding a label) across the entire set.
  - Deleting a chat removes fixed sets created in that chat. Standalone quota sets made on the **Health → Attributes** page are not tied to a chat and survive deleting a chat (they stay until the dataset is deleted). Any chat or Gallery chip pointing to a deleted set marks itself as **gone** and matches zero images instead of falling back to the whole dataset.
