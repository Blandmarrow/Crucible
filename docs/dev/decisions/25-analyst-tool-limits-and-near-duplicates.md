# Decision 25: Configurable analyst tool-loop limits, ordered browsing, and near-duplicate search

**Status: living.**

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-22.
- **Status:** **Decided** (2026-12-22, by the user) on the scope and no-low-cap philosophy:
  expose max tool rounds, max calls per round, and max images viewed per reply as
  configurable settings without artificial low ceilings; fix the tool-loop wrap-up round
  and `search` filename bug; add ordered browsing and video filter links; add a read-only
  `find_near_duplicates` tool; and tune defaults from complex multi-step model trials.
  **Leaning** on the Local vs. Billed two-row settings layout, initial defaults prior to
  trial measurements, and `find_near_duplicates` default thresholds.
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
- **How it's verified:** Design and implementation stages are tracked in
  [analyst-loop-plan/README.md](../analyst-loop-plan/README.md) on branch
  `feat/analyst-tool-limits-and-near-dupes`; verification will cover backend pytest
  (including the 256-combination privacy sentinel matrix), migration drift, frontend build
  and Playwright E2E, and complex multi-step runs of `scripts/analyst_trials.py`.
