# Analyst — the dataset health report, notes, goal and chat

M12, the dataset analyst ([decision 21](decisions/21-dataset-analyst.md)): Crucible works out
the facts about one dataset itself, and an LLM (phase 2 onward) explains them and suggests
what to do. This file is the family's entry point; the tables below route from a code path to
the file in `docs/dev/analyst/` that owns it. The rulings behind each phase are decision 21's amendments; the design plan was retired once
every phase had landed. The `GET /images/` filters a finding links
through are `docs/dev/image-filters.md`; the Stats cache and index pin the report reuses are
`docs/dev/statistics.md`; the snapshot row it records on is `docs/dev/versioning/storage.md`. How a user reads the pages is `docs/analyst.md` (health and notes), `docs/caption-check.md` (caption check), `docs/attributes.md` (dataset attributes and quota solver), and `docs/analyst-chat.md` (the chat, with what it sends in `docs/analyst-context.md`, read-only lookup tools in `docs/analyst-tools.md`, suggested notes/settings/action cards in `docs/analyst-suggestions.md`, standalone batch actions in `docs/analyst-actions.md`, and multi-step plans plus fixed image sets in `docs/analyst-plan-and-run.md`).

## The family

| File | Covers |
|---|---|
| [health.md](analyst/health.md) | `health_service.py`: the findings catalogue and its constants, `FilterSpec`, the cache and its key, the card-badge write-back, dismissals and resurfacing, the snapshot delta |
| [notes.md](analyst/notes.md) | Dataset and app-wide notes: the three tables, soft delete and history, the size caps, a dismissal as a note, the `/notes` and `/app-notes` routes, the goal fields on `Dataset` |
| [ui.md](analyst/ui.md) | The frontend: `HealthPage`, the notes editor, the dialogs' goal fields, the card badge, their query keys and routing |
| [chat.md](analyst/chat.md) | The chat (phase 2): the `chats`, `chat_messages` and `llm_usage` tables, the token budget settings, privacy defaults and overrides, `build_context` and its categories, and the preview route |
| [chat-history.md](analyst/chat-history.md) | Chat history assembly (withholding, transitive `history_categories`, `[Tools used: ...]` digest, `[Crucible note: ...]` feedback, `## Actions in this chat`, "Since your last reply") and `size_budgets` window sizing |
| [sending.md](analyst/sending.md) | Sending a message: the order of a send, the streamed call and its two time limits, usage before the reply, the SSE events and resume, finding references and the strip, cancel, delete and the sweeps |
| [context-window.md](analyst/context-window.md) | The context window (`context_window.py`): detection order and cache, typed `context_tokens`, `/health` and trained-max exclusions, live server checks, and the `context` / `context_full` endings |
| [budgets.md](analyst/budgets.md) | Token budgets (`budget_status`, in-flight daily holds, usage rows outliving deleted providers) and the 2-tier provider/server concurrency limit shared across chat, probes, captioning, checks, Look For, attribute tagging, and ComfyUI prompts (`llm_limiter.py`) |
| [proposals.md](analyst/proposals.md) | Note proposals: the `crucible-notes` block and its parser, numbers resolved through the reply's manifest, `chat_proposals`, accept, reject and undo, the notes' chat columns, the suggestion cards and "Ask it to note this" |
| [actions.md](analyst/actions.md) | Actions (phase 4): the `crucible-actions` block and its parser, which actions are kept, `dropped_actions` (dropped and partially adjusted lines), scopes (a finding, a numbered filter or images), `chat_actions`, the registry contract |
| [action-lifecycle.md](analyst/action-lifecycle.md) | Action lifecycle: preview, confirm order and refusals, inline execution and Undo (`chat_action_changes`), reject, and the snapshot setting |
| [action-job.md](analyst/action-job.md) | The `analyst_action` job: its steps behind the snapshot, the Stop button, two actions on one finding (`_in_flight`), `settle_after_job` and the startup sweep |
| [action-card.md](analyst/action-card.md) | The confirm card (`ActionList`): pending, running and finished, the jobs it follows (`HandedOnJobLine`), and what refreshes it |
| [action-kinds.md](analyst/action-kinds.md) | Caption, recaption, check, and label action rules: `caption_uncaptioned`'s saved setup and model list (`caption_setup.py`), `recaption`'s multi-line prompt block and 5-image trial continuation, `check_captions`' model list and verdict defaults, `add_label` and `remove_label` and their Undo, pointers to `look_for` and `update_content_groups`, and their tests |
| [action-image-jobs.md](analyst/action-image-jobs.md) | Image- and file-level action rules: `score`'s checks and aesthetic model, `move_to_rejects`' folder and `gate_reasons`, `move_to_folder`'s folder guards, reject-flag clearing, and Undo, `delete_duplicate_copies`' Keep best and Keep first, `upscale`'s model reach and target shrink, and their tests |
| [content-group-actions.md](analyst/content-group-actions.md) | Confirmed custom content-group action (`update_content_groups`, decision 24 Stage 4): the `crucible-content-groups` fenced block and linear-time parser, `simulate_patch`, `config_fingerprint`, Save & Regroup / Save only choices, inline `committed_claim` + `dataset_lock` execution, save-first `partial`, and Undo |
| [caption-edits.md](analyst/caption-edits.md) | The caption-edit actions (batch E): `replace_text`, `add_trigger_word`, `remove_trigger_word` and `merge_tags`, the second argument and `all`, literal whole-word edits and their tidying, counting only what changes, the card's examples, Undo by caption hash, and the Bulk Edit page's "Whole words only" |
| [trials.md](analyst/trials.md) | The model trials: `scripts/analyst_trials.py`, its conversations and what passes, the history recall trial |
| [trial-runs.md](analyst/trial-runs.md) | The trials' active dated runs (Decision 25 Step 5 onward, from 2026-12-23): Step 5 narrow-filter sweep, Step 7 near-duplicate calibration, Step 8 `make_set` sweep, Step 14 `ordered-browse`, and real image token count measurements (`scripts/measure_image_tokens.py`) |
| [trial-runs-2026-12.md](analyst/trial-runs-2026-12.md) | Historical December 2026 trial runs (2026-12-20 to 2026-12-23, pre-Step 5): analyst expansion, the 29-conversation sweep, Stage 5 visual search / custom content groups, wrap-up probe, 38-conversation baseline, and Steps 2–4 sweep |
| [trial-runs-m12.md](analyst/trial-runs-m12.md) | Historical M12 dated trial runs (2026-11 through 2026-12-15): the phases 2–5 / batches B–C results table, batch D's and E's four-run counts, batch F's images, and batch G's look-for runs |
| [trial-results.md](analyst/trial-results.md) | What the trials showed: the observations behind the prompt's lines |
| [tools.md](analyst/tools.md) | Tool calls (phase 3): the stream's `tools` and `ToolCallBuffer`, the per-model tool-call probe, `tools_probe` and `tools_ok`, when a verdict is stored and when it is cleared |
| [tool-registry.md](analyst/tool-registry.md) | The tools (phase 3c): `ContextItem`, `ImageItem` and `render_tool_result`, the tools' privacy filter; the registry, `offered`, `tool_specs` and `run_tool`, `vision` tools; summary table; adding a tool; 256-combination sentinel matrix |
| [tool-catalog.md](analyst/tool-catalog.md) | Per-tool catalog and `analyst_breakdown.py`: `ToolFilter` (including content groups, dataset attributes, and privacy gates), stratified, rank-ordered, and ordered browsing (`list_images`, `view_images` sorting), `breakdown`'s twelve views, `summary_line`, and per-tool notes |
| [tool-sets.md](analyst/tool-sets.md) | The four fixed-set read-only tools: `make_set` (boolean filter algebra, look-for `"not"`, percentile ranking, `per` capping), `search_visual` (read-only CLIP search), `find_near_duplicates` (CPU CLIP near-duplicate grouping), and `solve_quota` (multi-axis attribute quota sets) |
| [plan-and-run.md](analyst/plan-and-run.md) | Plan-and-Run Auto Mode (M13 Phase 4, Decision 27): `get_guide("plan")`, `propose_plan` validation and commit-bound draft staging, `analyst_plan_service.py` executor, `> 60`-image calibration gate, Tier 1 double opt-in + Undo + snapshot, drift checks, KV-cache async wakeups, and `/plans` + `/visual-audits` REST routes |
| [refs.md](analyst/refs.md) | Image and filter numbers (batch B): `chat_refs`, numbered per chat rather than per reply, resolving and its dataset check, no image FK, `describe_filter`, reply-scoped `refs_ceiling` and `invalid_refs`, the `refs` the page reads |
| [tool-loop.md](analyst/tool-loop.md) | The tool loop (phase 3d, Decision 25 Step 2): who gets tools, rounds and their caps, wrap-up notice with single refusal fallback, stream leak guard (`tool_leak_guard.py`), pre-round window image cap, usage per round, the budget between rounds, `chat_tool_calls`, the `[Tools used: ...]` digest, the manifest merge that history reads, the `tool_call` and `tool_result` events |
| [request-cost.md](analyst/request-cost.md) | What a request costs to resend: the cached input a server reports (`cached_tokens`, `tokens_cached`), history cut in steps (`HISTORY_STEP_SHARE`), the order of the context's sections, what was not done, the live check on Strata and Gemini |
| [chat-ui.md](analyst/chat-ui.md) | The chat page: files and query keys, routing, open beside, rendering a reply (markdown, no images, finding chips, the strip), tool calls |
| [chat-stream.md](analyst/chat-stream.md) | The chat stream outside React (`chatStore`, `openReplyStream`, settling, dropped connections, resume, Stop, deleting mid-reply, which chat a page shows) and the context meter |
| [chat-settings.md](analyst/chat-settings.md) | Settings → Analyst (budgets, provider privacy, notes limits and their context bars, `ToolSupport`) and the controls that save as you use them |
| [caption-agreement.md](analyst/caption-agreement.md) | Caption–image agreement (phase 5a and 5b's second measurement): the offline harness `caption_agreement.py`, its test sets and pinned models, the CLIP-type and VQAScore results, the user's reviews, Warcraft as the false-alarm test, the FG-CLIP 2 swap check, what 5b needs |
| [look-for-measurement.md](analyst/look-for-measurement.md) | "Look for X" measured before it is built (batch G's G1): the offline harness `look_for.py`, the detail list, the CLIP ranking, the yes/no runs, the stratified review and its later rounds, the rules the user judged by, the results and the verdict (Gemma 4 31B passes; CLIP orders, never cuts) |
| [look-for.md](analyst/look-for.md) | "Look for X" in the app (batch G's G2): the run tables and why they are not mirrored, the CLIP order and `clip_text.py`, the `look_for` job and `yes_no_image.py`'s shared asker, the question with "not this", the routes, the gallery filter, the label route, the gallery dialog |
| [content-measurement.md](analyst/content-measurement.md) | Content balance measured before it is built (batch H's H1): the offline harness `content_groups.py`, spherical k-means and the silhouette's k, names from the captions, the judging sheet that hides the name, the pass mark, the runs and the timing, the first sheet that could not fail, the odd-one-out test that decides instead, and the verdict (CLIP fails on one show's frames; a smaller H) |
| [content-groups.md](analyst/content-groups.md) | Content groups engine and storage (batch H's H2, decisions 22, 23 and 24): what they never are (no Health finding, raw UUIDs refused on `ToolFilter`), analyst reads (`breakdown(by="content")` including saved/paused configs, `ToolFilter` content groups, `search_visual`) and confirmed edits (`content-group-actions.md`), Auto k-means and Custom `group_custom` (50/50 blend, excludes, Independent mode, phrase LRU cache, `on_cpu`), the four tables, `dataset_lock`, and `executemany` writes |
| [content-groups-ui.md](analyst/content-groups-ui.md) | Content groups routes, gallery filter, and UI: `/api/v1/content-groups` routes, one-pass `_grouping_stats`, gallery filter and `content_group_rank` sort, shared Auto/Custom modal, Health overview, SelectionToolbar Group examples, query invalidation, tests, and H2c live check |
| [caption-check.md](analyst/caption-check.md) | The caption check (phase 5b): the `caption_match_*` columns and `caption_hash`, staleness as a comparison, the `caption_match` filter and sort, the snapshot mirror and rebuild paths, `send_images`, its two findings |
| [caption-check-job.md](analyst/caption-check-job.md) | The caption check's logprobs probe and `yes_no_logprobs.py`, and the `caption_check` job: eligibility, scope, modes, the image sent, asking, the conditional write, billing, outcome, retry |
| [images.md](analyst/images.md) | Images in the chat — shared layer (batch F1): the gates and `image_gate`, the Images category following Captions in an older set, the vision check (`vision_probe.py`, `probe_round.py`, per-model `image_tokens` measurement at `max_image_px`), and the JPEG payload (`encode_for_chat`, `image_tokens_for`) |
| [images-chat.md](analyst/images-chat.md) | Images in chat turns (batches F2–F4): user attachments (pending and sent once, image parts and `materialize`, Ask the analyst, drag-and-drop), `view_images` (its gates, per-model image token budgeting, Round 2+ real `tokens_in` safety net, and the user message after tool results) |
| [caption-check-panel.md](analyst/caption-check-panel.md) | The caption check's UI: Check mode, `CheckModelPicker` and `useCheckChoice`, the two other entry points, the verdict line and sort; the live check |

## Where things live

| Editing… | Read |
|---|---|
| `backend/services/health_service.py`, `backend/routers/health.py`, `backend/schemas/health.py` (`Finding`, `FilterSpec`, `HealthReport`) | `docs/dev/analyst/health.md` |
| `backend/services/version_service.py` (`create_snapshot`'s `findings_summary`) | `docs/dev/analyst/health.md` § The delta against the last snapshot; + `docs/dev/versioning.md` for the rest |
| `backend/models/notes.py`, `backend/services/notes_service.py`, `backend/routers/notes.py` | `docs/dev/analyst/notes.md` |
| `backend/models/dataset.py` (`goal`, `target_resolution`, `health_summary`), `backend/routers/datasets.py` (`_apply_goal_fields`) | `docs/dev/analyst/notes.md` § The goal fields; + `docs/dev/dataset-operations.md` for the rest of the routes |
| `frontend/src/pages/HealthPage.tsx`, `frontend/src/components/health/`, `frontend/src/api/health.ts`, `frontend/src/api/notes.ts` | `docs/dev/analyst/ui.md` |
| `frontend/src/components/datasets/GoalFields.tsx`, `HealthBadge.tsx` | `docs/dev/analyst/ui.md`; + `docs/dev/dataset-operations.md` for the dialogs, `docs/dev/datasets-page.md` for the card |
| `backend/models/chat.py`, `backend/schemas/chat.py`, `backend/routers/chats.py`, `backend/services/analyst_context/` (`builder.py` `build_context`, `tool_rendering.py` `format_tool_digest`, `activity_sections.py` `_past_actions_section`, `contracts.py` `size_budgets`), `openai_providers.analyst_privacy` | `docs/dev/analyst/chat.md` for tables, privacy, categories, and routes; + `docs/dev/analyst/chat-history.md` for history, memory/feedback, and window sizing; + `docs/dev/llm-providers.md` for the rest of the provider |
| `backend/services/chat_runner/` (`send.py`, `execution.py`, `persistence.py`, `lifecycle.py`, `state.py`), `backend/services/tool_leak_guard.py`, `backend/ml/chat_stream.py` | `docs/dev/analyst/sending.md`; + `docs/dev/analyst/budgets.md` for budgets and in-flight holds; + `docs/dev/analyst/tool-loop.md` for the tool loop and stream leak guard |
| `backend/services/llm_limiter.py`, `budget_status` / `_hold` / `live_provider_id` in `backend/services/chat_runner/` (`budgets.py`, `state.py`) | `docs/dev/analyst/budgets.md`; + `docs/dev/captioning/jobs.md` for the caption side of the limiter |
| `backend/services/context_window.py`, `OpenAIProvider.context_tokens`, `is_context_overflow` in `backend/ml/chat_stream.py` | `docs/dev/analyst/context-window.md`; + `docs/dev/llm-providers.md` for the column |
| `backend/models/chat.py` (`ChatToolCall`), `TOOLS_PROMPT` and `tools_offered` in `build_context` | `docs/dev/analyst/tool-loop.md` |
| `cached_tokens` in `backend/ml/chat_stream.py`, `tokens_cached` on `LlmUsage` and `ChatMessage`, `HISTORY_STEP_SHARE` and `_step_start` in `backend/services/analyst_context/` (`contracts.py`, `history.py`), the order of `build_context`'s sections | `docs/dev/analyst/request-cost.md` |
| `backend/services/note_proposals.py`, `backend/models/chat.py` (`ChatProposal`), `frontend/src/components/chat/ProposalList.tsx` | `docs/dev/analyst/proposals.md` |
| `backend/services/analyst_actions/` (`registry.py`, `parser.py`, `lifecycle.py`, `jobs.py`, `recaption_continuation.py`, `plan_execution.py`, and action handler modules), `backend/models/chat.py` (`ChatAction`, `ChatActionChange`), `actions_offered` in `build_context` | `docs/dev/analyst/actions.md`; + `docs/dev/analyst/action-lifecycle.md` for preview/confirm/reject/undo, inline execution and the snapshot setting, `docs/dev/analyst/action-job.md` for the job, `docs/dev/analyst/action-kinds.md` and `docs/dev/analyst/action-image-jobs.md` for each action's own rules |
| `backend/models/analyst_plan.py`, `backend/services/analyst_plan_service.py`, `backend/services/visual_audit_service.py`, `backend/routers/analyst_plans.py`, `backend/schemas/analyst_plan.py` | `docs/dev/analyst/plan-and-run.md` (drafting, step execution, calibration gate, Tier 1 Undo, wakeups, REST routes); + `docs/dev/decisions/27-analyst-plan-and-run.md` (safety tiers); + `docs/dev/backend-infrastructure.md` for job settlement, startup reconcile, and retry; + `docs/dev/versioning/guards.md` for plan-scoped `dataset_busy` holds |
| Action routes in `backend/routers/chats.py` (`preview`, `confirm`, `continue-preview`, `continue`, `reject`, `undo`), `ThresholdSettings.analyst_snapshot_before_action` | `docs/dev/analyst/action-lifecycle.md` |
| `backend/services/analyst_recaption.py` | `docs/dev/analyst/action-kinds.md` § `recaption` |
| `backend/services/analyst_content_groups.py` | `docs/dev/analyst/content-group-actions.md` |
| `frontend/src/components/chat/ActionList.tsx` | `docs/dev/analyst/action-card.md` |
| `backend/services/caption_setup.py` | `docs/dev/analyst/action-kinds.md` § `caption_uncaptioned` |
| `scripts/analyst_trials.py` | `docs/dev/analyst/trials.md` |
| `backend/scripts/caption_agreement.py`, `backend/scripts/caption_agreement_report.md`, `backend/scripts/caption_agreement_report_5b.md` | `docs/dev/analyst/caption-agreement.md` |
| `backend/scripts/look_for.py` | `docs/dev/analyst/look-for-measurement.md` |
| `backend/models/look_for.py`, `backend/services/look_for_service.py`, `backend/routers/look_for.py`, `backend/schemas/look_for.py`, `backend/ml/clip_text.py`, `backend/services/yes_no_image.py`, `frontend/src/components/gallery/LookForDialog.tsx`, `frontend/src/api/lookFor.ts` | `docs/dev/analyst/look-for.md` |
| `backend/services/content_grouping.py`, `backend/models/content_groups.py`, `backend/services/content_groups_service.py` | `docs/dev/analyst/content-groups.md`; + `docs/dev/analyst/content-groups-ui.md` for `_grouping_stats` and gallery filter/rank sort; + `docs/dev/analyst/content-measurement.md` for the harness that measured it |
| `backend/routers/content_groups.py`, `backend/schemas/content_groups.py`, `frontend/src/components/health/ContentSection.tsx`, `frontend/src/components/content/ContentGroupsModal.tsx`, `frontend/src/components/content/ExamplePickerPanel.tsx`, `frontend/src/components/gallery/AddToContentGroupModal.tsx`, `frontend/src/api/contentGroups.ts` | `docs/dev/analyst/content-groups-ui.md` |
| `backend/services/analyst_tools/` (`schemas.py` registry, `dispatch.py` `run_tool`), `backend/services/analyst_guides.py` (`GUIDES`, `get_guide`), `render_tool_result` and `ContextItem` in `backend/services/analyst_context/` (`tool_rendering.py`, `contracts.py`) | `docs/dev/analyst/tool-registry.md` |
| `backend/services/analyst_tools/` (`filter_models.py`, `filter_resolve.py`, `sampling.py`, `image_browse.py`, `stats.py`, `planning.py`), `backend/services/analyst_breakdown.py` | `docs/dev/analyst/tool-catalog.md` |
| `backend/services/analyst_tools/` (`training.py`, `training_format.py`, `training_hyperparams.py`) | `docs/dev/training.md` |
| `backend/services/user_docs_service.py`, `backend/routers/docs.py` (`GET /api/v1/docs`, `GET /api/v1/docs/search`, `GET /api/v1/docs/{slug:path}`) | `docs/dev/analyst/tool-catalog.md` § Other tools; + `docs/dev/analyst/tool-registry.md` for `ContextItem(category=None)` and `TOOLS` registration |
| `backend/services/analyst_tools/` (`visual_search.py`, `near_duplicates.py`, `sets.py`, `planning.py` `_solve_quota`), `backend/services/near_duplicate_service.py`, `backend/services/make_set_service.py`, `backend/services/quota_solver.py` | `docs/dev/analyst/tool-sets.md`; + `docs/dev/attributes.md` for solver internals |
| `backend/services/analyst_refs.py`, `backend/services/image_set_service.py`, `backend/models/chat.py` (`ChatRef`, `ChatImageSet`, `ChatImageSetMember`), `GET /datasets/{dataset_id}/image-sets/{set_id}`, `ChatMessage.refs_ceiling`/`invalid_refs`, `ChatDetail.refs`, `frontend/src/components/chat/chatRefIndex.ts` and `chatRefs.tsx` | `docs/dev/analyst/refs.md`; + `docs/dev/analyst/chat-ui.md` § Rendering a reply for the chips |
| `Image.caption_match_*` and `caption_hash`, `utils.caption_match_clause`, `VersionImageState.caption_match`, `openai_providers.send_images` | `docs/dev/analyst/caption-check.md` |
| `openai_providers.logprobs_probe`, `backend/services/logprobs_probe.py`, `backend/ml/yes_no_logprobs.py`, `backend/services/caption_check.py`, `backend/services/yes_no_call.py`, `backend/schemas/caption_check.py` | `docs/dev/analyst/caption-check-job.md` |
| `frontend/src/components/captioning/CheckCaptionsMode.tsx`, `CheckCaptionsDialog.tsx`, `CheckModelPicker.tsx`, `frontend/src/components/caption/CaptionCheckButton.tsx`, `CaptionCheckLine.tsx`, `frontend/src/components/providers/LogprobsCheck.tsx`, `frontend/src/hooks/useCheckChoice.ts`, `GET /captioning/check/options` | `docs/dev/analyst/caption-check-panel.md` |
| `backend/services/analyst_images.py`, `backend/services/vision_probe.py`, `backend/services/probe_round.py`, `openai_providers.vision_probe`, `frontend/src/components/providers/VisionCheck.tsx` and `ProbeCheck.tsx` | `docs/dev/analyst/images.md` (gates, vision check, `image_tokens_for`, payload); + `docs/dev/analyst/images-chat.md` for attachments and `view_images` |
| `backend/services/tool_probe.py`, `POST /providers/{id}/probe-tools`, `openai_providers.tools_probe`, the tool calls in `backend/ml/chat_stream.py` | `docs/dev/analyst/tools.md` |
| `frontend/src/components/chat/ToolCalls.tsx`, `frontend/src/components/providers/ToolCheck.tsx`, `ToolSupport` in `AnalystPanel.tsx` | `docs/dev/analyst/chat-ui.md` § Tool calls and `docs/dev/analyst/chat-settings.md` § Settings → Analyst |
| `frontend/src/pages/ChatPage.tsx`, `frontend/src/components/chat/` (except `ContextMeter.tsx`), `frontend/src/components/common/DocViewerModal.tsx`, `frontend/src/store/docViewerStore.ts`, `frontend/src/constants/docsCatalog.ts`, `frontend/src/api/chats.ts`, `frontend/src/api/docs.ts` | `docs/dev/analyst/chat-ui.md` |
| `frontend/src/store/chatStore.ts`, `openReplyStream` in `frontend/src/api/chats.ts`, `frontend/src/components/chat/ContextMeter.tsx` | `docs/dev/analyst/chat-stream.md` |
| `frontend/src/components/settings/AnalystPanel.tsx` | `docs/dev/analyst/chat-settings.md` |
| `frontend/src/components/health/FindingCard.tsx`, `useFindingActions.ts`, `useHealthReport.ts` (shared by Health and the chat) | `docs/dev/analyst/ui.md`; + `docs/dev/analyst/chat-ui.md` for the chat's use |
| `frontend/src/components/common/FilteredImagesModal.tsx` | `docs/dev/statistics-panels.md`; + `docs/dev/analyst/ui.md` for the Health page's use |

## The rule a later phase must not break

Crucible finds the problems; the LLM explains them. A finding is computed here, tested here,
and useful with no LLM at all: a later phase may rank, explain or act on findings, but never
invent one. Phase 2 adds the second rule, the first of the invariants below: everything an
LLM sees about a dataset is built by `analyst_context.build_context`, and its privacy filter
is applied there and nowhere else (`analyst/chat.md` § `build_context`: the one choke point).

## Invariants

These two were CLAUDE.md key invariants until 2026-12-15, when they moved here word for word
to keep CLAUDE.md within its budget; CLAUDE.md keeps a one-line pointer to this section.

- **Everything an LLM sees about a dataset is built by `analyst_context.build_context`, or `render_tool_result` for a tool's result**, and the privacy toggles are applied there and nowhere else, so the "what gets sent" preview cannot drift from what is sent. A new category goes through them; a tool returns `ContextItem`s, never a string. Every string Crucible did not write goes through `_clean`, and history obeys the toggles too. See `docs/dev/analyst/chat.md` and `docs/dev/analyst/tool-registry.md`. The rule is the chat's: the caption check and look for send one image with its caption or phrase through `yes_no_call`, behind the provider's Send images switch (`docs/dev/analyst/caption-check.md`).
- **An analyst action runs only from a confirmed `chat_actions` row or an approved plan's opt-in Tier 1 step, and snapshots first unless the setting says not, it has an Undo, or it changes no image.** The model names an action and a finding or a numbered scope, never a path, filter or id list; confirm claims the row (the idempotency key) and pins the snapshot plan. A new action goes in `backend/services/analyst_actions/registry.py` (`ACTIONS`) and calls the service the UI's own route uses. See `docs/dev/analyst/actions.md` and `docs/dev/analyst/action-lifecycle.md`. [Decision 27](decisions/27-analyst-plan-and-run.md) amends this for approved Plan-and-Run sessions: Tier 0 read-only/derived steps auto-run after Plan Card approval, and opt-in Tier 1 edits require both the global setting and per-plan opt-in while still creating linked `chat_actions` / `chat_action_changes` rows and taking a pre-plan snapshot.

## Open questions

Carried from the design plan when it was retired, none blocking:

- **Panes or an overlay** for a chat visible at all times. Panes are the answer so far
  ("Open beside", `analyst/chat-ui.md`); decision 21 names the overlay as a revisit trigger.
- **Which local models are good enough.** Gemini 2.5 Flash, Qwen 3.8 27B, Qwen 3.8 Flash,
  Qwen 4 35B-A3B and Gemma 4 12B pass the full 29-conversation trials (`analyst/trial-runs-2026-12.md`;
  Decision 25 Step 5+ sweeps in `analyst/trial-runs.md`);
  Gemma 4 12B is the smallest tried, and local models smaller than it are untested.
- **Whether the system prompt becomes user-editable** through the app-stored prompts (M5).
- **Chats across several datasets** ("compare these two"): one dataset per chat until asked
  for, also a revisit trigger of decision 21's.
