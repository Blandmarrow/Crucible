# The Analyst settings tab and the chat's saving controls (frontend)

**Status: living.**

Settings → Analyst (`AnalystPanel`): the token budgets, each provider's privacy, the notes
limits with their context bars, and the tool-call check per provider; plus the rules for
controls that save as the user works (the checkbox that shows its pending value, the debounced
model field, a provider change). The chat page, its files and query keys, routing, rendering
and tool calls are in [chat-ui.md](chat-ui.md); the stream and the context meter are in
[chat-stream.md](chat-stream.md). The routes behind the tab are [chat.md](chat.md) and
[tools.md](tools.md); how a user reads the tab is `docs/llm-providers.md` § Analyst.

## Controls that save as you use them

- **A checkbox shows its pending value from the click.** React puts a controlled checkbox
  back at the end of the click event, before a mutation's pending state reaches the page,
  so reading `isPending`/`variables` leaves it unticking and reticking. `ContextDialog` and
  `AnalystPanel` keep the choice in local state from the click, and clear it in that call's
  own `onSettled`. Their mutations' `onSuccess` returns the invalidations' promise, so the
  call settles, and the pending choice goes, only once the refetch has landed.
- **The model saves when typing pauses.** `ModelPicker` reports every keystroke in its text
  mode, so `ModelField` debounces 700 ms before the PATCH. It is keyed on the provider, so a
  model still waiting when the provider changes is dropped, not saved onto the new one. A
  server change replaces the field only while the user has not typed past it. A send within
  700 ms of a model change still uses the old model, and a title being edited when the chat
  is switched is not saved. Blank
  means the provider's default: `ModelPicker`'s `emptyLabel` offers it as a real choice,
  "Provider default (…)".
- **A provider change sends `model: ""` and never `privacy`.** The server clears the chat's
  privacy override itself, and refuses `privacy` beside a provider change (`chat.md`
  § Privacy: three layers).

## Settings → Analyst

`AnalystPanel` is its own component, like `LabelsPanel`, with its own reads of
`["settings", "thresholds"]` and `["providers"]`. The budgets save on their own button
through the thresholds route, sending only the two fields; `NumberField` clamps them to
1,000 and the column's ceiling, the schema's bounds. Each provider row toggles one category
by sending the whole set, all nine categories with `images` among them, as `analyst_privacy`. **Back to the defaults**
sends `analyst_privacy_reset`. The tab's copy states the two facts a user cannot see from the
boxes: the defaults follow the provider's `billed` box rather than its address, and a
reasoning model needs Max tokens room.

**Notes limits** (`NotesLimits`) save the two notes caps the same way, on **Save limits**,
clamped to `notes_service`'s `NOTES_CAP_MIN`/`NOTES_CAP_MAX`; a save invalidates every notes
query and chat preview, since the counters and the context both read the caps
(`notes.md` § The caps). Under them, `NotesShare` draws one bar per provider from the *draft*
values: both caps ÷ 4 (`CHARS_PER_TOKEN` in `components/health/notesShare.ts`, a twin of
`analyst_context.CHARS_PER_TOKEN`; change both together, and the Health page's notes rail
reads it too, `ui.md` § The notes rail) against `GET /providers/{id}/context-window` for the default model, under the
`["provider-context-window", id, model]` key the LLM Providers tab invalidates on save. Past a
quarter it warns. An unknown or unloaded window, or no default model, says so instead.

Six more sections save thresholds fields:

- **History for local providers** and **History for billed providers** are one component,
  `HistoryLimit`, rendered for `analyst_local_history_chars` and
  `analyst_billed_history_chars`, each on its own **Save** ([chat-history.md](chat-history.md)
  § Sizing to the window). Its field is in tokens: it shows the column ÷ 4, clamps to the
  schema's bounds ÷ 4, and saves tokens × 4. Each section is a region named by its heading,
  since the two share the field's label and the button's name.
- **Tool loop limits** (`ToolLoopLimits`, Decision 25 Step 4) renders two `role="group"`
  rows (**Local providers** and **Billed providers**) by three `NumberField` inputs
  (`1`–`10,000`: max tool steps, max calls per step, and max images per reply — local
  defaults `12`/`10`/`16`, billed defaults `4`/`5`/`8`), shows each row's tool-result
  character/token cap derived from the history limits (noting that four full-size results
  fill a turn whatever the step limit says), saves all six fields on **Save loop limits**,
  and invalidates `["chat-preview"]`.
- **Plan-and-Run Auto Mode** (`PlanAutoMode`, [decision 27](../decisions/27-analyst-plan-and-run.md))
  saves `analyst_plan_budget_tokens` (`NumberField`, default `500,000`, `10,000`–`2**31 - 1`,
  on **Save plan budget**) and `analyst_plan_allow_tier1` (OFF by default, optimistic pending
  checkbox matching `ProviderRow`), invalidating `["chat-preview"]` and `["plan"]`.
- **Snapshots before actions** (`ActionSnapshots`) saves `analyst_snapshot_before_action` as
  the box is ticked ([action-lifecycle.md](action-lifecycle.md) § The snapshot setting).
- **CLIP text queries on CPU** (`ClipTextOnCpu`) saves `clip_text_on_cpu` using
  `ProviderRow`'s optimistic `pending`-checkbox pattern (`0 VRAM, ~0.6 GB extra RAM peak while running, ~0.2 GB kept afterwards on open_clip 3+; ~3–4 GB peak / ~1.5–2 GB kept on open_clip 2.x`),
  applying to analyst visual search, custom content groups, and Look For
  ([decision 24](../decisions/24-analyst-custom-content-groups.md)).

Each row also has `ToolSupport`: `ToolCheck` for the provider's default model, and the
other models checked on it (`OtherModelsChecked`, shared with the tool, vision, and logprobs
rows on LLM Providers). `ToolCheck` (`frontend/src/components/providers/`, shared across
Settings → LLM Providers, Settings → Analyst, and "What gets sent") shows the verdict from
`tools_probe` ("supported", "not supported" or "not checked", with the detail and when) and
**Check tool support**, which posts to `POST /providers/{id}/probe-tools` with the model
(`tools.md` § The probe). A pass or a fail refetches the providers and every chat's preview,
since it changes which tools those chats are offered.

- **"Checking…" is read from the mutation cache**, by both the check's own key (e.g.
  `["probe-tools", provider, model]`) and `["probe-all", provider, model]` through
  `useIsMutating`, not from the component's own mutation. A check can take minutes; leaving
  the tab and coming back must still show it running, and must not let a second click start
  another (the server would answer 409) or collide with **Check all**.
- **A 502 or 409, no verdict, shows its reason and changes nothing**, until a newer verdict
  lands: the reason is kept with the verdict it was made against, and hidden once that
  changes.

## Tests

The Settings → Analyst provider check is in `frontend/e2e/chat-tools.spec.ts` ([chat-ui.md](chat-ui.md)
§ Tests). A test in `frontend/e2e/chat.spec.ts` drives
Settings → Analyst: a provider's privacy and its reset, a budget, and **Tool loop limits**
(local/billed defaults, character-cap readouts, save, and **What gets sent** readout).
`frontend/e2e/notes-limits.spec.ts` raises the dataset notes limit there, sees a typed
context's bar move past a quarter and warn, then adds a 2,500-character note on the Health
page against the new limit. `frontend/e2e/chat-content-groups.spec.ts` toggles **CLIP text
queries on CPU** and verifies persistence across reloads. `frontend/e2e/chat-plan.spec.ts`
exercises **Plan-and-Run Auto Mode** (default plan budget save and `analyst_plan_allow_tier1`
toggle persistence across reloads).
