# Decision 27: Plan-and-Run Auto Mode safety tiers and double opt-in

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-28.
- **Status:** **Decided** (2026-12-28, by the user; M13 Phase 4). Amends
  [decision 21](21-dataset-analyst.md) (Analyst Invariant #2: action execution behind
  confirmation).
- **Decision:**
  1. **Tools-only Plan Card with single upfront approval:** Plan-and-Run is available only on
     tool-capable models (`tools_ok`), drafted via a lean `propose_plan` tool and guided by
     on-demand `get_guide("plan")`. Crucible validates VRAM phase ordering, CLIP coverage,
     privacy categories, and dry-run token/budget estimates inside the tool loop and binds
     one draft per committed assistant message.
  2. **Three-tier execution boundary:**
     - **Tier 0 (Read-only scans and derived artifacts):** `ensure_scores`, additive
       `create_axes`, `tag_attributes`, `find_near_duplicates`, `solve_quota`,
       `visual_audit`, `backfill_quota`, and `make_set`. Auto-runs once the user approves
       the Plan Card. When `tag_attributes` targets `> 60` images, it runs 30-image
       calibration first and pauses at `awaiting_calibration` for review before full tagging.
     - **Tier 1 (Reversible dataset edits):** `apply_action` wrapping inline, undoable,
       zero-choice `analyst_actions` (`add_label`, `remove_label`, `move_to_folder`,
       `replace_text`, `add_trigger_word`, `remove_trigger_word`, `merge_tags`,
       `set_threshold`). **Opt-in and OFF by default**, requiring **both** the global
       **Settings → Analyst** toggle (`ThresholdSettings.analyst_plan_allow_tier1`, default
       `False`) **and** an unchecked per-plan confirmation checkbox on the Plan Card. Every
       executed Tier 1 step creates linked `ChatAction` and `ChatActionChange` rows (keeping
       per-step Undo in chat) and takes one pre-plan snapshot (when versioning and
       `analyst_snapshot_before_action` are enabled) before the first Tier 1 step executes.
     - **Tier 2 (Destructive, irreversible, or expensive generative edits):**
       `delete_duplicate_copies`, `move_to_rejects`, `upscale`, `recaption`,
       `caption_uncaptioned`, and `export`. Permanently excluded from plan auto-execution;
       completion wakeups may propose them as normal manual `ActionCard`s.
  3. **Unified `LlmUsage` isolation and dataset lock:** Plan jobs and plan wakeups write
     `LlmUsage(source="plan_job", plan_id=...)` so they enforce per-plan
     (`analyst_plan_budget_tokens`) and global daily (`analyst_daily_budget_tokens`) caps
     without exhausting interactive `analyst_chat_budget_tokens`. Active plans (`running` /
     `waking`) hold a plan-scoped `dataset_busy` lock that blocks external mutations and
     versioning routes until paused, completed, or cancelled.
- **Rationale:**
  - Curating 1,000–10,000+ images across scoring, tagging, quota solving, and visual audit
    is tedious to click step by step when every intermediate step only produces derived
    artifacts or read-only sets.
  - Double opt-in plus `ChatActionChange` Undo and a pre-plan snapshot keeps reversible
    final steps (such as labeling the final `quota_set`) safe and auditable without
    weakening Analyst Invariant #2 for destructive operations.
  - Pausing after 30-image calibration on `> 60`-image scopes catches rubric ambiguity and
    quota shortfalls before spending hours or tokens on a full sweep.
- **Rejected alternatives:**
  - **Auto-running Tier 1 edits by default once a Plan Card is approved:** too easy to miss
    an edit step buried inside a multi-step curation plan.
  - **Bypassing `ChatAction` / `ChatActionChange` for plan edits:** would create a parallel
    mutation path with no chat Undo and break the single-service rule of Analyst Invariant #2.
  - **Allowing Tier 2 destructive ops inside auto-run plans:** deleting files or overwriting
    originals without per-action preview/confirmation is too risky for an autonomous loop.
- **How it's verified:** `backend/tests/test_dataset_busy_plans.py`,
  `backend/tests/test_visual_audit.py`, `backend/tests/test_llm_usage_isolation.py`,
  `backend/tests/test_analyst_plans.py`, and `scripts/analyst_trials.py` (Playwright E2E
  coverage arrives with the Plan Card UI in Phase 4 PR 3).
