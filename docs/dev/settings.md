# Settings page

This file covers `SettingsPage` and the `/settings` router: the `ThresholdSettings` singleton row, and every tab (Gallery, Captioning, UI Behavior, Quality Thresholds, Versioning, LLM Providers, ComfyUI, API Keys). The Analyst tab, the analyst chat's budgets and provider privacy, is in `docs/dev/analyst/chat-settings.md` § Settings → Analyst.


`frontend/src/pages/SettingsPage.tsx`, route `/settings`, accessed from the **Settings** item in the sidebar's pinned bottom Utility Dock. Exposes all eight scoring thresholds — the six quality-flag thresholds plus the Grounding DINO box-confidence and SAM 3 confidence thresholds — as editable number inputs.

## Backend

`backend/routers/settings.py`, prefix `/settings`. Two endpoint pairs — thresholds, and the secrets pair documented under § API Keys tab below:

| Endpoint | Behaviour |
|---|---|
| `GET /thresholds` | Returns current thresholds from the `threshold_settings` singleton row (id=1); if the row doesn't exist yet, returns in-memory defaults from `DEFAULTS` in `threshold_service.py` without writing anything |
| `PATCH /thresholds` | Creates the row on first save (upsert on id=1), updates only the fields present in the body, commits |

## Model

`backend/models/threshold_settings.py` — `ThresholdSettings` table with a single row (`id=1`). Holds the quality-threshold `Float` columns (with `server_default` matching the constants in `technical_scorer.py`), the `versioning_mode` string, the `auto_rescan_on_open` boolean (`server_default="0"`), the `auto_unload_after_scoring` boolean (`server_default="1"`), the analyst settings including `clip_text_on_cpu` (`Boolean`, `server_default="0"`, migration `c9d4e2a7f3b5`; see `docs/dev/analyst/chat-settings.md`), and the three secret `String` columns. It is the catch-all single-row table for app-wide server-side settings — add new global toggles here and to `ThresholdsOut`/`ThresholdsUpdate` in `routers/settings.py`. **A new *secret* is the exception**: it goes on this same row but into `SecretsOut`/`SecretsUpdate` and the `/secrets` pair instead, for the reasons under § API Keys tab. Defaults are canonically defined in `backend/services/threshold_service.py::DEFAULTS`.

## Frontend

`useQuery({ queryKey: ["settings", "thresholds"], staleTime: 60_000 })` — shared key with `StatsPage` so both components see the same cached value. Each Save-gated tab tracks its own dirty state and scoped Reset/Save handlers (Quality Thresholds resets/saves only the 8 threshold inputs + `auto_unload_after_scoring`; Versioning resets/saves only `versioning_mode`) so resetting or saving one tab never overwrites `auto_rescan_on_open` or another tab's unsaved values. Threshold inputs use field-appropriate `min` bounds (`1`, `0.1`, or `0.01`, matching backend `gt=0`).

**The running version** shows twice: in the line under the page title ("Crucible X.Y.Z · Release notes") and under the app's name at the top of the sidebar (`components/layout/Sidebar.tsx`, `data-testid="sidebar-version"`), which replaced a fixed "local" caption. Both read `useAppVersion()` (`frontend/src/hooks/useAppVersion.ts`): the version from `GET /health` under the one query key `["health", "version"]`, fetched once (`staleTime: Infinity`), since a new version needs a restart and a reload anyway. `releaseNotesUrl(version)` builds the GitHub link for both. The rule that the version lives only in `backend/version.py` is decision 19; `frontend/e2e/app-boot.spec.ts` checks both places against the health route.

The Settings page uses a **tab-based layout** with ten tabs and supports `?tab=<id>` deep links via `useSearchParams` (validated against `VALID_TABS`; switching tabs updates an existing `?tab=` param via `replace: true`). All localStorage-backed preferences take effect immediately (no Save button); the quality thresholds, versioning mode, and both ComfyUI fields require an explicit Save. The **ComfyUI tab** holds `comfyui_url` (with a *Test connection* button → `comfyApi.ping`) and `comfy_workflow_dir` (with a `DirPickerModal` Browse), both server-side `ThresholdSettings` columns — see `docs/dev/comfyui/queue.md`.

## Gallery tab

Seven immediate-save preferences:
- Images per page (`25 | 50 | 100 | 200`). Stored under `GALLERY_PAGE_SIZE_KEY`. Read by `GalleryPage` (gallery list limit) and `ImageDetailPage` (end-of-page detection + prefetch limit for cross-page arrow-key navigation). Parse and default via `getGalleryPageSize()`.
- Selection checkbox size (px slider, 14–32, live `GalleryCheckbox` preview). Stored under `GALLERY_CHECKBOX_SIZE_KEY` but owned by `uiPrefsStore`, not read directly — see `docs/dev/frontend/storage-keys.md` § `constants/storage.ts` — the key registry.
- License badge on cards (`true | false`, off by default). Stored under `GALLERY_LICENSE_BADGE_KEY` but owned by `uiPrefsStore.galleryLicenseBadge` — `ImageCard` subscribes to the store, so a Settings pane and a gallery pane side by side stay in step. Its own group, deliberately **not** inside **Gallery defaults**: that group's copy promises first-open-only application and clearing via the gallery reset button, and neither is true of a global display toggle. When on, **every** card gets a badge — an image with no license anywhere shows the muted "No license" descriptor, which is the state the preference exists to surface. See `docs/dev/provenance-api.md`.
- Style match meter on cards (`true | false`, on by default). Stored under `GALLERY_STYLE_METER_KEY` and owned by `uiPrefsStore.galleryStyleMeter`; also gates `useStyleDistribution`'s `enabled` so turning it off stops the fetch as well as the bar.
- Attribute summary on cards (`true | false`, on by default). Stored under `GALLERY_CARD_ATTRIBUTES_KEY` and owned by `uiPrefsStore.galleryCardAttributes`; read by `ImageCard` to toggle its 1-line `.attr-tag-row` summary (hidden on 0-axis datasets).
- Subfolder rename on move (`on | off`). Stored under `SUBFOLDER_RENAME_KEY`. Read by `SelectionToolbar`'s `moveSubfolderMutation` at mutation time; passed as `rename_on_move` to `POST /images/batch/move-subfolder`.
- **Gallery defaults** section: default sort (`GALLERY_DEFAULT_SORT_KEY`, index into `SORT_OPTIONS`), default caption filter (`GALLERY_DEFAULT_CAPTION_KEY`, `"all" | "captioned" | "uncaptioned"`), default quality filter (`GALLERY_DEFAULT_QUALITY_KEY`, flag key or `""`). Applied the first time you open a dataset's gallery, before any filter choices have been remembered for it. Once visited, per-dataset `gallery-state-*` state (persisted to `localStorage`) takes precedence — use **Reset sort and filters** in the gallery's Filters panel (`handleResetFilters`, which rewrites it with these defaults) to fall back to them again. A third tier outranks both: a gallery **deep link** (`?subfolder=` / `?source_video_id=`, or the equivalent pane view) is applied once per change during render and overrides the restored subfolder and lineage filter, resetting the page to 1. It touches only those two: the sort, the caption/quality filters, the license and label filters, and the search / detection-label / score-chip filters are all left as restored, so the precedence above still holds for all three of these defaults. The exception is the `?filter=` link (`docs/dev/gallery/state.md` § The `?filter=` deep link), which replaces every filter, caption and quality included, and leaves only the sort. A remembered "All" caption filter is stored as `"all"`, so it outranks the default caption filter like any other remembered choice. See `docs/dev/gallery/state.md` and PM-012. Helpers `getGalleryDefaultSort()`, `getGalleryDefaultCaptionFilter()`, `getGalleryDefaultQualityFilter()` in `storage.ts` are used at `useState` init time.

Constants defined in `docs/dev/frontend/constants.md` and `docs/dev/frontend/storage-keys.md`.

## Captioning tab

Seven immediate-save preferences (lazy-loads `["captioning-models"]` query only when tab is first opened). These are **first-run fallbacks**: they apply the first time you visit the Captioning page, or after clearing the remembered workflow configuration. Once the page has been used, the model, style, scope, and other settings are remembered automatically in `ThresholdSettings.captioning_workflow` (see `docs/dev/app-stored-data.md`) and take precedence over these defaults.
- Default model (`CAPTION_DEFAULT_MODEL_KEY`). Applied if no workflow blob exists yet and `selectedModel` is `""`. If the remembered workflow model is not installed (uninstalled model / removed provider), the model-validation `useEffect` clears it and falls back to this key. Also corrects the remembered style if it is incompatible with the applied model.
- Default style (`CAPTION_DEFAULT_STYLE_KEY`, e.g. `"detailed" | "short" | "tags" | "promptgen" | "booru"`).
- Default scope (`CAPTION_DEFAULT_SCOPE_KEY`, `"uncaptioned" | "all"`).
- Default delimiter mode (`CAPTION_DEFAULT_DELIMITER_KEY`, `"overwrite" | "append" | "prepend"`).
- Strip refusals toggle (`CAPTION_DEFAULT_STRIP_REFS_KEY`, default `true`).
- Rename on caption toggle (`CAPTION_DEFAULT_RENAME_KEY`, default `false`).
- Save backup toggle (`CAPTION_DEFAULT_SAVE_BACKUP_KEY`, default `false`).
- **Reset remembered Captioning configuration** ghost button at the bottom of this section: clears the global workflow blob on the server **and every per-dataset `captioning-filters-*` blob in this browser**, the latter found by scanning `localStorage` for the prefix rather than by enumerating dataset ids. The filter blobs are per-browser, so another browser keeps its own. `toast.success` only, no confirm dialog.

## Labels tab

The global label vocabulary — create, rename, recolour, rebind, reorder and delete —
plus the `labelHotkeysEnabled` toggle. Extracted into
`components/settings/LabelsPanel.tsx` rather than inlined, following the `SecretField`
precedent; the tab body is a thin `{activeTab === "labels" && <div className="panel"><LabelsPanel /></div>}`.
Nothing here is a `ThresholdSettings` field — the vocabulary is its own table behind
`/labels`, and every edit saves immediately rather than through the page-level Save
button. See `docs/dev/labels/ui.md` for the panel and `docs/dev/labels/backend.md` for the `/labels` endpoints it calls.

**Recolouring** is a per-row swatch button opening a `usePopover` panel (`docs/dev/menus-popovers.md`
§ Anchored popovers) — twenty swatches in the shared `SwatchGrid`, which the create form
above the list renders too so the two palettes cannot drift, plus a Custom
`input[type=color]`. Two rules govern that input, and neither is optional. It commits **on
blur, never on change**: the OS colour picker fires `onChange` continuously while it is
dragged, and every one of those would be its own `PATCH /labels/{id}` (the create form's
identical input *is* live on change, because nothing but local state sits behind it). And
it is a **draft resynced from `label.color` during render**, not a mount-time snapshot —
the row is keyed on `label.id`, so picking a palette swatch re-renders the button without
remounting it, and a stale draft plus the commit-on-blur rule above means a bare
focus-and-leave PATCHes the label back to the colour it had at mount. Resynced in render
rather than in an effect so the swatch never paints the old colour for a frame.

## UI Behavior tab

Immediate-save preferences:
- **Appearance** (`dark` / `light` / `system`, default dark). Stored under `THEME_KEY` through `utils/theme.ts::setThemePref`, which also applies it at once, so the page changes with no reload. See `docs/dev/styling.md` § Two themes.
- Delete-confirmation default button (`cancel` / `confirm`). Stored under `CONFIRM_DEFAULT_KEY`. Read by `ConfirmDialog` on every mount when `danger=true` and no `defaultFocus` prop is provided.
- **Show Booru Browser in sidebar** (`SIDEBAR_SHOW_BOORU_KEY`, default on), owned by `uiPrefsStore.showBooruInSidebar`. Toggles the sidebar's bottom Utility Dock between 4 slots (**Booru**, **Files**, **Logs**, **Settings**) and 3 slots (**Files**, **Logs**, **Settings**).
- Branch snapshot behavior (`ask` / `auto`). Stored under `BRANCH_SNAPSHOT_KEY`. When `"ask"`, `BranchSelector` shows an inline prompt before checkout or branch creation letting the user choose whether to create a snapshot. When `"auto"`, snapshots are always created without prompting.
- **Auto-rescan dataset on open** (`auto_rescan_on_open`, default off). Unlike the two above, this is a *server-side* setting persisted on the `ThresholdSettings` row (not localStorage), but the toggle still saves immediately via `mutation.mutate({ auto_rescan_on_open })` rather than the page-level Save button. When on, opening a dataset gallery fires `POST /datasets/{id}/rescan` once per dataset open (`GalleryPage`, gated by the `settingsApi.getThresholds` query). See `docs/dev/image-import.md` § Folder rescan / sync.
- **Synonym suggestions** (`SYNONYMS_ENABLED_KEY`, default off), owned by `uiPrefsStore` like the gallery toggles. The section is its own component, `components/settings/SynonymsSetting.tsx`. Turning it on calls `POST /dictionary/install` when the server has no dictionary, and the status line under it polls `GET /dictionary/status` while an install runs. The toggle is per browser, while the dictionary is per install. See `docs/dev/captioning/dictionary.md`.

## Quality Thresholds tab

Eight editable number inputs from the `FIELDS` array: blur, noise, uniformity, duplicate, watermark, NSFW, DINO box confidence (`gdino_threshold`), and SAM 3 confidence (`sam3_threshold`). Requires Save; the five score-derived flag thresholds apply to the next scoring run or when the user confirms a re-flag on Health (saving invalidates `["dataset-health"]`), `duplicate_threshold` to the next Technical scan, `gdino_threshold` to the next SAM2 detection run, `sam3_threshold` to the next SAM3 run.

Below the numeric fields, one checkbox — Save-gated like the numbers above it, **not** the immediate-save `auto_rescan_on_open` pattern it otherwise resembles. That distinction was load-bearing until 2026-12-16: an inline `mutation.mutate` invalidates `["settings","thresholds"]`, and the refetch re-ran a `setForm(thresholds)` effect that discarded every unsaved threshold edit sitting beside it. The Gallery tab's toggle got away with it only because that tab has no Save-button form, and Settings → Analyst did not: its sections save into the same query, so a budget saved there emptied an unsaved threshold on another tab. The effect now fills the form once and afterwards lets a field follow the server only while the user has not edited it (`followServer`, against the row the form was last filled from), and a save puts what it sent back as the server stored it. The checkbox stays Save-gated all the same, as one form with one button. `handleSaveQuality` and `isQualityChanged` already carry the field, so Save-gating it took no more than dropping the mutate call:

- **Unload scoring models when a run finishes** (`auto_unload_after_scoring`, default **on**). The `quality_score` job frees the models it loaded in its `finally`, so a cancelled or failed run frees them too; `training_memorization` (`docs/dev/training/storage.md`) honors the same setting to unload `"aesthetic"` and (when enabled) `"aesthetic_v2_5"` in their `finally` blocks. Off is for someone with headroom who re-scores repeatedly and does not want to pay the reload; the Score images page then offers an *Unload models* button instead. See `docs/dev/quality/scoring-job.md` § The model lifecycle.

## Versioning tab

Version control mode radio (`off | manual | auto`) plus branch snapshot behavior radio. Requires Save for the version control mode; branch snapshot behavior is immediate (localStorage).

## LLM Providers tab

Manage OpenAI-compatible provider configurations (see `docs/dev/llm-providers.md`). Add / edit / delete providers. Name and Base URL are required; changes are saved immediately per-mutation (no page-level Save). Provider mutations also invalidate `["captioning-models"]` so the model picker on CaptioningPage reflects changes immediately.

Below the providers, an **Ollama** panel holds `ollama_max_concurrent` (1–16, default 1), `ollama_image_max_px` (min 128, nullable DB override falling back to `config.py`'s `OLLAMA_IMAGE_MAX_PX` = 1024), and `ollama_timeout_s` (10–3600 s, nullable DB override falling back to `CAPTION_TIMEOUT_S` = 300; migration `e5a2c7b4d8f1`), saved together via their own Save button outside the page-level Save (`threshold_service.resolve_ollama_*`). Provider URL checks recognize IPv6 `::1`/`[::1]` alongside `localhost`/`127.0.0.1` as local.

Below Ollama, a **Local GPU Handoff** panel holds `llm_gpu_handoff` (default off, immediate save; moved from Settings → ComfyUI in M13 Phase 2, with a pointer button left on the ComfyUI tab) and a live status badge in its header (`data-testid="gpu-handoff-runtime-status"`, backed by `PROVIDER_RUNTIME_KEY` / `GET /providers/runtime-status`). Turning it on also defaults `clip_text_on_cpu` to on in the same `PATCH /thresholds` call (both remain independent); turning it off calls `llm_server.restore_and_clear_server_states()` so any shrunk Strata server receives `reserve_mib: null` before cached states are cleared (`docs/dev/comfyui/gpu-handoff.md`).

## API Keys tab

Three secrets — `hf_token`, `gelbooru_api_key`, `gelbooru_user_id` — that were previously readable only from `.env`/OS env, resolved once at import into the `backend.config.settings` singleton. They are now `String(500)` columns on the same `ThresholdSettings` row (migration `a2f4c6e8b0d1`, whose docstring records the three decisions below in full), editable from the page with no restart.

**Precedence: the DB wins when non-empty, otherwise the `.env`/OS-env chain.** Deliberately not 12-factor. The reasoning is a failure mode rather than a principle: a token typed into a field and silently overridden by an env var invisible from the UI is the worst outcome available, while the reverse is visible — each row states its own source. **Empty means inherit, not "no secret"**: `""` is the single not-set sentinel in both stores, so a cleared field and an absent row resolve identically. Values are **stored unencrypted**, like the LLM provider keys, and the tab says so in one line.

**`backend/services/secrets_service.py`** is the resolver, kept out of the 25-line `threshold_service.py` because it mutates process state:

| Function | Role |
|---|---|
| `resolve_secret(row, field)` | The effective value. `row=None` is legal and resolves purely to `settings` |
| `secret_source(row, field)` | `"db"` \| `"env"` \| `"unset"` |
| `sync_env(row)` | The **only** writer of `os.environ["HF_TOKEN"]` |
| `sync_env_from_db(session)` | `sync_env` of `get_thresholds(session)` |

One `field` string indexes both stores, so the column names **must** equal the `config.py` field names (`ollama_image_max_px` shares the DB-over-`.env` pattern; dead `.env` keys `thumbnail_size` and `watermark_threshold` were removed from `config.py` in Pre-M14 Pass 3B). All three are in `threshold_service.DEFAULTS` as `""`, because `get_thresholds` builds a *transient* `ThresholdSettings(**DEFAULTS)` when no row exists and an unset attribute on a transient object reads `None`.

**Why a runtime env projection exists.** All **ten** HuggingFace-hub loaders pass no `token=` and rely on the ambient `HF_TOKEN`: `aesthetic_scorer`, `wd14_tagger`, `sam2_predictor`'s *two* (GroundingDINO and SAM2), and model_manager's Florence-2, PaliGemma-2, LLaVA, DINOv2, NSFW and tag-embedder loaders. The tag embedder's MiniLM repo is public and needs no token, but it reads the same variable, so the projection covers it; SAM3 is *not* in the list — it loads a local safetensors checkpoint, never the hub (see `docs/dev/detection/inference.md`). Every one of the ten is sync and runs in an executor thread, so none can await an `AsyncSession` — the env var is the only carrier that reaches any loader. `huggingface_hub` re-reads `os.environ` on every call and caches nothing, so a mid-process assignment needs no restart. Nothing may ever assign to `settings.*`: it is the restore target when an override is cleared, and its immutability is a chosen invariant, not a type (`config.py` has no `frozen=True`, and the suite monkeypatches it).

`sync_env` is called from exactly three places: **import time** in `main.py` with `row=None`, positioned between the config and router imports so `.env` behaviour holds in contexts that never run the lifespan (notably `conftest.api_env`); the **lifespan**, right after `await init_db()`, awaited and wrapped so a failure never fails startup — without it a saved token is silently forgotten on every restart; and **`PATCH /secrets`** after the commit, unconditionally even when only a gelbooru field changed. Clearing pops the variable rather than assigning `""`, since popping is what re-exposes `HUGGING_FACE_HUB_TOKEN` and `~/.cache/huggingface/token`. The pop branch cannot remove a token the OS set — if it had one, pydantic read it into `settings.hf_token` and the assignment branch fires instead.

**Endpoints** (schemas inline in the router, per that file's convention):

| Endpoint | Behaviour |
|---|---|
| `GET /secrets` | `SecretsOut` — one nested `{masked, source}` per secret, built from `get_thresholds` |
| `PATCH /secrets` | Same get-or-create as `update_thresholds`, `exclude_none` setattr loop, commit, then `sync_env(row)` |

`SecretsUpdate` strips whitespace on every field (pasted tokens carry trailing newlines), so whitespace-only means clear. **The nested read shape is the mask-echo defence**: a flat `hf_token: str | None` cannot tell a mask from a token that happens to be asterisks, so `PATCH(GET().json())` would silently save `****abcd`. Nested, that call is a **422** — a runtime property, asserted in `backend/tests/test_settings_secrets.py`, which is where a future flattening must fail. The masked value is the **effective** one, so the UI can show `****abcd` beside "inherited from `.env`"; that newly exposes four characters of an `.env`-only token, accepted deliberately on this unauthenticated LAN surface where `GET /filesystem/list` already reads `.env` outright. The mask formula is `schemas.mask_secret`, shared with `OpenAIProviderOut.api_key_masked`.

**A rejected value is not echoed either.** The masking above governs what a *successful* response carries; a 422 is the other half, and it used to leak. FastAPI's default validation handler returns pydantic's error entries verbatim, `input` included — so a token over the 500-character column came back in the error body. `main.py`'s app-level `RequestValidationError` handler strips `input`/`ctx` from every entry, leaving `loc` and `msg`; `test_settings_secrets.py::test_rejected_value_is_not_echoed_in_the_422` pins it. The handler is app-level rather than a validator here, because `OpenAIProviderCreate.api_key` had the identical exposure — see `docs/dev/http-edge.md` § App-level exception handlers.

Folding these into `/thresholds` was rejected beyond the caching argument: `GET /thresholds` returns the ORM row under `from_attributes`, so a derived `hf_token_masked` field would look for a nonexistent row attribute and fail validation, and that PATCH's blind setattr loop is the wrong tool for a value with a process-level side effect. `ThresholdsOut` needs no change — `from_attributes` ignores the three new ORM attributes.

**Frontend** — `settingsApi.getSecrets`/`updateSecrets` under query key `["settings", "secrets"]`, never `["settings","thresholds"]` (cached by `StatsPage`, `QualityPage`, `GalleryPage`, `DatasetsPage`, `VersionsPage` and `WorkflowScanModal`), gated `enabled: activeTab === "secrets"` on the `["captioning-models"]` lazy-tab precedent, so secrets never go over the wire for anyone who does not open the tab. `onSuccess` invalidates rather than writing the response into the cache — a client-side mask-echo guard. `SecretsUpdate` is deliberately **not** `Partial<Secrets>`, so `updateSecrets(secrets)` is a compile error caught by `npm run build`. `frontend/src/components/settings/SecretField.tsx` renders one row: local `draft` state, `type="password"`, a status line naming the source, and separate **Save** / **Clear** buttons. They are never one control — blank means "keep the current value" everywhere else in this app, so Save is disabled on an empty draft and Clear sends an explicit `""`. No confirm dialog (it drops an override, it destroys nothing), but the toast is derived from the *response*, the only thing that knows whether clearing revealed an inherited value or nothing at all.

Three details of that row are load-bearing rather than cosmetic. The input is associated with its label by `useId()` + `htmlFor` (the `ProvenanceFields` pattern — see `docs/dev/shared-utilities.md`) and the root carries `role="group"` + `aria-label={label}`, so `frontend/e2e/settings.spec.ts` can scope to one row by accessible name; all three rows carry a "Save" button with the same name, and the alternative is walking parent nodes. `autoComplete` is `"new-password"`, not `"off"` — Chrome ignores `off` on a password input and offers to save the key to the browser's password manager. And **busy is per row**: one `useMutation` drives all three, so a bare `isPending` greys out the two rows the user did not touch. `SettingsPage` derives the in-flight field from `secretsMutation.variables` with the same `Object.keys(body)[0]` idiom `onSuccess` uses — every call sends exactly one key, and no new state is needed.

Gelbooru's two credentials have no env projection — `routers/booru.py` resolves them per request via `resolve_secret`; see `docs/dev/workspace.md` § Booru tag lookup page.

