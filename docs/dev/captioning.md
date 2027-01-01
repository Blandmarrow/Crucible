# Captioning — caption jobs, the caption editor and the dictionary

Captioning writes an image's caption two ways: as a job over many images, from
`CaptioningPage` through `/captioning/run` and `/captioning/pipeline`, and one image at a
time in `ImageDetailPage`'s caption panel, where the AI section runs a single-image job and
the helpers edit only the unsaved draft. This file is the
family's entry point: the tables below route from a code path to whichever file in
`docs/dev/captioning/` owns it. The `openai_compat:` provider rows and their client are
`docs/dev/llm-providers.md`; where a model's `kind` is declared, and the WD14 tagger's own cache,
are `docs/dev/models/registry.md`; caption sidecars and the tokenizer are indexed in
`docs/dev/shared-utilities.md`; caption bulk edit is `docs/dev/bulk-ops.md`; the rest of the
detail page is `docs/dev/image-detail.md`.

## The family

| File | Covers |
|---|---|
| [jobs.md](captioning/jobs.md) | A caption job's text pipeline: post-processing and merge fields on `CaptionJobRequest` and `PipelineStep` (delimiter modes, refusal stripping, rename-on-caption), `caption_hygiene.py` and `has_negations`, `{previous_caption}` and built-in **Verify & Prune** presets, sidecar writes off the event loop |
| [execution.md](captioning/execution.md) | Caption execution & `CaptioningPage`: requests in flight (`InOrderCalls`, Max concurrent requests), job queuing, which job `CaptioningPage`'s progress panel shows, the page's Write and Check modes with `POST /captioning/preview` and `caption_match="no"` |
| [failures.md](captioning/failures.md) | How a job reports a failure: `failure_summary` and `result_data`, `_failure_headline`, what a failed or cancelled job counts in `done_items`, the empty-caption guard, HTTP 429, the Ollama timeout |
| [model-picker.md](captioning/model-picker.md) | Which models a picker offers and a request accepts: the registry's `kind`/`description`, `GET /captioning/models`, `_caption_backend`'s 422 (the silent no-op), `captionBackend` and `takesPrompt`, why `modelType` is the wrong gate |
| [editor.md](captioning/editor.md) | `ImageDetailPage`'s caption panel: the token counter, the image-keyed draft, Generate with AI and Fix mode, the Other captions panel (`similar-captions`), Check tags (`/booru/check`) and the synonym card — `canTakeTags`, `replaceTag`, `replaceSpan` |
| [dictionary.md](captioning/dictionary.md) | The offline WordNet synonym dictionary (#52): the install and why it skips the job queue, the `/dictionary` router, the archive guards, the schema, the morphy lookup |

## Where things live

Each row names the file that **owns** that code. A `+` clause is a second genuine owner,
not a see-also, and says which part of the code it owns.

### Backend

| Editing… | Read |
|---|---|
| `backend/routers/captioning.py` | `docs/dev/captioning/jobs.md` (post-processing, scope, `{previous_caption}`); + `docs/dev/captioning/execution.md` for `InOrderCalls` and `/preview`; + `docs/dev/captioning/failures.md` for the two loop tails and `_failure_headline`; + `docs/dev/captioning/model-picker.md` for `GET /captioning/models` and `_caption_backend` |
| `backend/services/caption_hygiene.py` | `docs/dev/captioning/jobs.md` (text-hygiene helpers, `_resolve_prompt`, `has_negations`, `sync_negation_flag`) |
| `backend/services/caption_service.py` | `docs/dev/captioning/jobs.md` |
| `backend/utils.py` (`InOrderCalls`) | `docs/dev/captioning/execution.md` § Requests in flight |
| `backend/ml/openai_compat_captioner.py` | `docs/dev/llm-providers.md`; + `docs/dev/captioning/failures.md` for timeouts, HTTP 429 and empty replies |
| `backend/ml/ollama_captioner.py` | `docs/dev/captioning/failures.md` § Ollama timeout |
| `backend/ml/wd14_tagger.py` | `docs/dev/captioning/model-picker.md` for `_VARIANTS`' descriptions; + `docs/dev/models/registry.md` for its cache |
| `backend/routers/images.py` (`similar-captions`), `backend/services/similar_captions_service.py` | `docs/dev/captioning/editor.md` § Other captions panel |
| `backend/services/booru_service.py` (`check_tags`) | `docs/dev/captioning/editor.md` § Check tags; + `docs/dev/workspace.md` for the router and the Danbooru client |
| `backend/routers/dictionary.py`, `backend/services/dictionary_service.py` | `docs/dev/captioning/dictionary.md` |

### Frontend

| Editing… | Read |
|---|---|
| `frontend/src/pages/CaptioningPage.tsx`, `frontend/src/components/captioning/`, `frontend/src/utils/captioningIntent.ts` | `docs/dev/captioning/execution.md` for the progress panel and § The page's two modes; + `docs/dev/captioning/jobs.md` for post-processing and scope rules; + `docs/dev/captioning/model-picker.md` for its picker (`StepModelPicker`); + `docs/dev/analyst/caption-check-panel.md` for Check mode |
| `frontend/src/constants/captionModels.ts` | `docs/dev/captioning/model-picker.md`; + `docs/dev/captioning/jobs.md` for `withPreviousCaption`, `VERIFY_PRUNE_PROMPT`, `BUILT_IN_PROMPT_PRESETS`, and `effectiveStepTemperature`; + `docs/dev/captioning/editor.md` for `buildFixPrompt` |
| `frontend/src/constants/captionStyles.ts` (the caption style table) | `docs/dev/frontend/constants.md` § `constants/captionStyles.ts` |
| `frontend/src/pages/ImageDetailPage.tsx` (its caption panel) | `docs/dev/captioning/editor.md`; + `docs/dev/captioning/model-picker.md` for the AI section's picker |
| `frontend/src/components/caption/OtherCaptionsPanel.tsx`, `CheckTagsPanel.tsx`, `SynonymCard.tsx` | `docs/dev/captioning/editor.md`, the section named after the component |
| `frontend/src/utils/captionTags.ts`, `frontend/src/utils/captionWords.ts` | `docs/dev/captioning/editor.md`; + `docs/dev/captioning/dictionary.md` for the word limits `selectedWord` shares with the lookup |
| `frontend/src/utils/tokenCount.ts` | `docs/dev/captioning/editor.md` § ImageDetailPage caption panel |
