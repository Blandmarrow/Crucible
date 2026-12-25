# Decision 25: Configurable analyst tool-loop limits, ordered browsing, and near-duplicate search

**Status: living.**

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-22.
- **Status:** **Decided** (2026-12-22, by the user) on the scope and no-low-cap philosophy:
  expose max tool rounds, max calls per round, and max images viewed per reply as
  configurable settings without artificial low ceilings; fix the tool-loop wrap-up round
  and `search` filename bug; add ordered browsing and video filter links; add a read-only
  `find_near_duplicates` tool; and tune defaults from complex multi-step model trials.
  **Decided** (2026-12-23, by the user) on the Local vs. Billed two-row settings layout and
  shipped defaults (local `12 / 10 / 16`, billed `4 / 5 / 8`), and on the
  `find_near_duplicates` `0.96` default threshold (calibrated on `Anime-2000s` and `test2`).
- **Decision:**
  1. **Configurable tool-loop limits with no artificial low ceiling:** expose **Max tool
     rounds**, **Max tool calls per round**, and **Max images viewed per reply** in
     Settings → Analyst (`ThresholdSettings`), bounded only by a minimum of `1` and a
     generous SQLite-safe ceiling (`10,000`) so users with capable local models can
     experiment freely. Let a single `view_images` call accept up to the reply's remaining
     image budget rather than hard-capping at 4, and cap the upfront context-window
     reservation for `view_images` so high image limits never starve chat history.
  2. **Wrap-up round reliability:** inject an explicit wrap-up instruction before the final
     `tool_choice="none"` call when a turn reaches its round or character limit, guard
     against raw `<tool_call>` XML leaking into chat history on servers that disable tool
     parsing under `tool_choice="none"`, and honor `max(FIRST_TOKEN_S, provider.timeout_s)`
     for the first-token wait.
  3. **Filename search and ordered browsing:** include `Image.filename` alongside
     `Image.original_filename` and `Image.caption_text` in `GET /images/`'s `search` filter;
     add `sort_by` / `sort_order` (including `filename` and chronological `video_order`) to
     analyst sampling and viewing plus a compact ordered listing path; and emit
     `[[filter:N]]` links per video in `breakdown(by="video_frames")`.
  4. **Read-only `find_near_duplicates` tool:** add a CPU-only read-only analyst tool over
     stored pHash, CLIP, DINO, and video-lineage columns (including a fast consecutive-frame
     mode) returning ranked candidate pairs with `[[image:N]]` references for visual
     verification via `view_images`.
  5. **Trial-driven defaults:** add complex multi-step conversations to
     `scripts/analyst_trials.py`, run them against real local and remote models, and set
     the shipped defaults from measured usage rather than guesses.
- **Rationale:**
  - Prod testing on a ~10k video-frame dataset showed four interlocking failure modes when
    asking a local model to find unflagged near-duplicates: silent wrap-up truncation with
    leaked `<tool_call>` XML poisoning later turns, scrambled paging with no ordered frame
    access, `search` ignoring `Image.filename` (where video frame names live), and no tool
    capable of ranking near-duplicates over stored hashes/vectors.
  - Local models cost zero per token, so low hardcoded loop caps (`4` rounds, `5` calls, `8`
    images) artificially block multi-step reasoning and experimentation. Matching the
    generous bounds of Token budgets and History limits lets users push capable models while
    keeping sensible defaults.
- **Rejected alternative(s):**
  - **Hardcoding slightly higher limits (e.g., 8 rounds / 10 calls / 16 images) without
    settings:** still blocks experimentation on stronger or larger-context models and
    hardcodes assumptions that age poorly as local models improve.
  - **Using `search_visual` for near-duplicate discovery:** `search_visual` uses
    dataset-wide z-scores tuned for broad concepts (~15% match rate on homogeneous anime
    frames), not pairwise near-duplicate similarity.
- **How it's verified:** All 19 steps (Steps 0–16, including 4b and 15b) have landed; the
  step-by-step build and PR record is archived in
  [roadmap-archive/decision-25-analyst-loop.md](../roadmap-archive/decision-25-analyst-loop.md)
  (retiring the transient `analyst-loop-plan` folder). Ongoing subsystem details live in the
  `docs/dev/analyst/` topic files, `docs/dev/image-filters.md`, and `docs/dev/quality/scoring.md`.
  Verification covers backend pytest (including the 256-combination privacy sentinel matrix),
  migration drift, frontend build, Playwright E2E, and multi-step runs of
  `scripts/analyst_trials.py` (`docs/dev/analyst/trial-runs.md` and `trial-runs-2026-12.md`).
- **Amendments:**
  - **2026-12-22 (approved by the user): wider scope, new order, and required safeguards.** A
    review of three real chats, the code and 16 complex requests found that this decision
    gave the analyst more ways to look but no way to build a set of images and act on it. It
    now also covers:
    1. **Order:** reliable replies and loop limits; better filters; image sets, with
       near-duplicates built on them; wider actions; counts per group with ordered browsing;
       thresholds last. Each stage is its own PR.
    2. **Image sets:** a stored set of images behind an ordinary `[[filter:N]]`, made by one
       tool that combines filters (all, any, none) and can take the top N, with a limit per
       group. The analyst works in its own space and the gallery changes only when the user
       clicks. A live filter is used wherever one can say it, a set shows how it was made,
       and the gallery offers a way back to the filters a link replaced. A mock copy of the
       gallery's filter panel was considered and rejected: it would have to be kept in step
       with the real one and would share its limits.
    3. **Replaces item 4's output and default mode:** `find_near_duplicates` returns sets
       (extras, and all members) rather than up to 50 pairs, and compares CLIP image vectors
       across a whole video rather than neighbouring frames or pHash alone. On 9,154 real
       frames, pHash at 14 found 171 of the 507 pairs CLIP found at 0.96, and 104 of the 507
       were more than 5 frames apart.
    4. **Narrows item 3:** ordering goes on `view_images` and a compact listing, not on
       `sample_captions`, to keep the tool schemas small.
    5. **History carries a one-line digest of past tool calls**: tool names, numbers and
       counts, never arguments or results. This amends decision 21's ruling that history
       holds a reply's text only
       ([tool-loop.md](../analyst/tool-loop.md) § What is stored, and what history sends).
    6. **More actions:** moving to a folder, recaptioning with a given prompt, and filter,
       image and set scopes for actions that today take only a Health finding.
    7. **Re-flagging from stored scores** after a threshold change, only when the user
       confirms it, since flags decide what an export leaves out.
    8. **Safeguards are requirements.** The plan lists them per stage, and stages 1 to 3 run
       the model trials before and after.
  - **2026-12-22 (approved by the user): 17 steps instead of six stages.** The order above
    holds, but several stages were too big for one session. Each step is now about one
    session and one PR, branching from `main`. The "before" trial run is a step of its own,
    ahead of any code. `find_near_duplicates` comes before the tool that combines filters,
    since it needs only stored sets. Trials run again after steps 4, 5 and 8, which end what
    were stages 1 to 3.
  - **2026-12-22 (approved by the user): step 4b added, 18 steps in all.** The gallery's filter
    and ordering code moves from `backend/routers/images.py` into a service before step 5 changes
    it, with a test that stops services importing more router code. The job starters stay in
    their routers: the cleanup plan already rejected moving all job bodies as high churn.
    The user requires that everything the move affects, or could affect, is rigorously tested
    before and after it; the step lists the checks.
  - **2026-12-24 (requested by the user): step 15b added, 19 steps in all.** Custom content
    groups felt slow at 10,000 images. The timings and four fixes go last, before the step that
    closes the plan, rather than interrupting the steps in progress.
  - **2026-12-22 (approved by the user): item 2 uses `tool_choice="auto"` with a `tool`-message
    wrap-up notice and single refusal.** Step 1's `--probe-wrapup` runs on Strata (Qwen 4) and
    LM Studio (Gemma 4) showed that `tool_choice="none"` disables server tool-call parsing and
    leaks raw tags when a model still tries to call a tool, whereas keeping `tool_choice="auto"`
    captures stubborn calls cleanly and recovers after one refusal. Item 2's wrap-up call
    therefore keeps `tool_choice="auto"`, appends the wrap-up notice to the trailing `tool`
    message (or merges it into `view_images`'s trailing `user` message) so strict chat templates
    such as Mistral never see a `user` turn straight after a `tool` turn, and refuses further
    calls at most once when the wrap-up round wrote no answer text. Step 2's re-run of
    `--probe-wrapup` confirmed both local engines answer cleanly on call 1 with the notice inside
    the `tool` message.
  - **2026-12-25 (approved by the user, Step 16): `set_threshold` action and final loop-limit
    defaults.**
    1. `set_threshold` in `crucible-actions` covers the five score-derived quality flag
       thresholds in `reflag_service.FLAG_RULES` (`blur_threshold`, `noise_threshold`,
       `uniformity_threshold`, `watermark_threshold`, `nsfw_threshold`), previewing the exact
       before/after flag count via `preview_reflag(..., threshold_overrides=...)` and noting
       that thresholds are shared by every dataset. Confirm updates `ThresholdSettings` inline
       with one-click Undo (refusing if manually changed in Settings since) and offers a
       **Re-flag this dataset…** button on the finished card opening Step 15's `ReflagModal`,
       keeping image mutations and the user-toggleable snapshot option separate from Undo.
    2. Final shipped loop-limit defaults stand at `12 / 10 / 16` (local) and `4 / 5 / 8`
       (billed), backed by Steps 1–14 trials (local peaks: 10 rounds, 9 parallel calls/round,
       14 images/reply; billed safeguard preserved). All six settings stay, including
       `max_calls_per_round` (resolving Open Question 4).
