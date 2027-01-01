# Decision log

**Status: living.** Lightweight ADR-style records. This file is the **index**: one stub per
decision with its status and a one-line ruling, linking the **full record** in
[decisions/](decisions/).

**Status vocabulary:** **Decided** (committed; reopening needs a new superseding entry),
**Leaning** (preferred direction, safe to build on, with a real alternative still open),
**Exploring** (open), **Deferred** (parked), **Superseded by N**. Only the user (the human
maintainer) moves a decision to Decided. Record who decided and when:
"**Decided** (YYYY-MM-DD, by the user)".

**Link targets:** other docs link to the headings below. Heading text is stable by
contract; never reword one. To reopen a decision, add a new entry that supersedes it
rather than silently editing the old record.

**Record format** (one file per decision in decisions/, named NN-slug.md): title
`# Decision N: Title`; an italic back-link to this index; then bullets **Date**,
**Status**, **Decision**, **Rationale**, **Rejected alternative(s)**, optionally
**How it's verified**, **Amendments** (dated), and **Superseded because** when it is.

The log starts on 2026-10-29. Rulings made before it live where they were made — the
"why" in CLAUDE.md § Key invariants, the postmortems and the topic files — and are not
back-filled here; a decision that reopens one of them gets an entry then.

## 1. Documentation architecture

**Decided** (2026-10-29, by the user): the docs follow docs-architecture v3.1: an
always-loaded CLAUDE.md, on-demand topic files in `docs/dev/`, word budgets enforced by
`scripts/check_docs.py`, with Crucible's own budgets and the maintenance rules in the
`doc-maintenance` skill. Full record:
[decisions/01-documentation-architecture.md](decisions/01-documentation-architecture.md).

## 2. CLAUDE.md budget and hub routing

**Decided** (2026-10-29, by the user): `MAX_CLAUDE_WORDS` rises from 5,400 to 6,000, and
large subsystem families route through a hub doc with one Map row per family and their
detail files in a `SPLIT_INDEXES` folder, so the Map grows by family rather than by file;
gallery and image similarity/scoring are the first.
Amends decision 1. Full record:
[decisions/02-claude-md-budget-and-hub-routing.md](decisions/02-claude-md-budget-and-hub-routing.md).

## 3. App-stored prompts

**Decided** (2026-10-30, by the user): user-written LLM text and empty category names move from
browser storage to the database, with a one-time import that keeps the old keys for one release;
per-browser preferences stay in the browser. Full record:
[decisions/03-app-stored-prompts.md](decisions/03-app-stored-prompts.md).

## 5. M7 goes ahead without M4

**Decided** (2026-11-02, by the user): M7 no longer waits for M4 to merge, because the other
unmerged branches may never land; whichever of the two lands second resolves their six shared
files. Number 4 is held by the unmerged M4 branch. Full record:
[decisions/05-m7-goes-ahead-without-m4.md](decisions/05-m7-goes-ahead-without-m4.md).

## 6. Layer-7 default, and no new style model

**Decided** (2026-11-03, by the user): M7 ports the DINOv2 layer-7 style default next, and
none of Kaloscope, CSD or PE-Core is adopted for now, since none beat it across media. Full
record:
[decisions/06-layer-7-default-and-no-new-style-model.md](decisions/06-layer-7-default-and-no-new-style-model.md).

## 7. M6 is built whole on one branch

**Decided** (2026-11-03, by the user): every M6 stage is built on `feat/m6-comfy-automation`
and nothing merges until the whole build is done; numbers 7 to 10 were held on that branch until it merged (PR #110, 2026-11-07).
Full record:
[decisions/07-m6-built-whole-on-one-branch.md](decisions/07-m6-built-whole-on-one-branch.md).

## 8. Structured generation builds prompts from templates and files by folder

**Decided** (2026-11-03, by the user): one outline call returns axes, descriptors and variation
pieces, and code builds every prompt from a template; a per-leaf LLM rewrite is optional. Leaves
are filed by folder, not labels, and Top up comes before the unattended loop. Full record:
[decisions/08-templates-first-filed-by-folder.md](decisions/08-templates-first-filed-by-folder.md).

## 9. Automated runs step forward on job completion

**Decided** (2026-11-03, by the user): a `Run` row is advanced by `advance_run()` each time one
of its child jobs finishes, instead of a parent job on a second queue that polls; stages call
service functions, so M8 stages 2 and 3 land first (corrected 2026-11-04: they did, and §4
still builds the score, caption and export start functions itself). Full record:
[decisions/09-runs-step-forward-on-job-completion.md](decisions/09-runs-step-forward-on-job-completion.md).

## 10. Unload a local Strata server while ComfyUI generates

**Decided** (2026-11-06, by the user) that Crucible frees a local Strata LLM server's GPU
before ComfyUI generates, so captioning and prompt writing can run on a 16 GB card beside
ComfyUI; **Leaning** on the mechanism: an HTTP unload behind an opt-in setting, and no load
step, since Strata reloads on the next request. Full record:
[decisions/10-unload-strata-while-comfyui-generates.md](decisions/10-unload-strata-while-comfyui-generates.md).

## 11. Windows backend tests run after merge, not on pull requests

**Decided** (2026-11-08, by the user): `backend-tests-windows` runs on each push to `main` and
on demand, no longer on pull requests, and stays advisory. It took about 43 minutes to the
Linux job's 10, so it was the whole wait on every backend PR. Full record:
[decisions/11-windows-tests-after-merge.md](decisions/11-windows-tests-after-merge.md).

## 12. Folder segments are stripped of surrounding whitespace

**Decided** (2026-11-08, by the user): every segment of a gallery or ComfyUI folder path loses
the whitespace at its ends, keeping interior spaces, so `knight ` and `knight` are one folder.
Migration `b8d2f4a6c1e3` rewrites stored rows, snapshot rows included, after a backup. Full
record:
[decisions/12-strip-folder-segment-whitespace.md](decisions/12-strip-folder-segment-whitespace.md).

## 13. Scale and data-safety work comes first

**Decided** (2026-11-08, by the user) that milestone M9, the checked findings of an outside
scaling review, goes ahead of every other open milestone; **Leaning** on what it leaves out:
cursor paging before a measurement, a job checkpoint system, keychain-stored keys, broad
router splits, and new infrastructure. Amended 2026-11-09: M9 gained stages 9 to 11.
Amended 2026-11-10: stage 4 shrinks to fetching the raw Stats values on demand, and stage 11
goes first. Amended 2026-11-11: the cursor-paging rejection holds at 1M rows, **Decided** by
the user. Full record:
[decisions/13-scale-work-first.md](decisions/13-scale-work-first.md).

## 14. Job throughput is its own milestone

**Decided** (2026-11-09, by the user) that job throughput is milestone M10, after M9 and
before M7; **Leaning** on how it is built: CPU-only work first, the GPU scorers' decode
change only after a timing, and no batched forward passes. PM-035's one-GPU-thread rule is
not reopened. Full record:
[decisions/14-job-throughput-is-its-own-milestone.md](decisions/14-job-throughput-is-its-own-milestone.md).

## 15. The big columns stay in the row; the Stats scans pin their index

**Decided** (2026-11-11, by the user): M9 stage 7 builds no side table for the embeddings
or `generation_metadata`, since the win shows only at sizes nobody has; reopen it when a
dataset nears 50,000 photo-shaped or 20,000 ComfyUI-shaped images. The dataset-wide Stats
scans are pinned to `ix_images_dataset_id`, documented at the pin, at the index and in the
docs, with a plan guard test. Full record:
[decisions/15-big-columns-stay-in-the-row.md](decisions/15-big-columns-stay-in-the-row.md).

## 16. Remote caption requests run several at once

**Decided** (2026-11-12, by the user): a caption job keeps up to N requests in flight to an
OpenAI-compatible provider (a per-provider setting) or to Ollama (one app-wide setting),
default 1 and at most 16, in both caption loops. A crash can leave up to N calls out of the
paid-call cap's count. **Leaning** on counting every started request when a job fails or
is hard-cancelled. Full record:
[decisions/16-concurrent-caption-requests.md](decisions/16-concurrent-caption-requests.md).

## 17. CLIP is built with QuickGELU, and its old outputs are cleared or re-labelled

**Decided** (2026-11-13, by the user): CLIP ViT-L/14 is built with QuickGELU through one
builder. A migration clears every old-build CLIP vector and CLIP watermark result, snapshots
included, and re-labels old LAION scores `laion_gelu` so the existing re-score offer picks
them up. Measured on 1,033 images: vector cosine 0.944, and 8% of watermark flags flipped.
Full record: [decisions/17-clip-quickgelu-fix.md](decisions/17-clip-quickgelu-fix.md).

## 18. The synonym dictionary installs outside the job queue, from WordNet's own data

**Decided** (2026-11-14, by the user): turning on Synonym suggestions starts the dictionary
download at once as its own task, which Settings polls, rather than a queued job that could
wait behind a long run. Irregular word forms come from WordNet's own lists, which the JSON
release already carries as each entry's `form`, so one pinned download serves both. Full
record: [decisions/18-synonym-dictionary-install.md](decisions/18-synonym-dictionary-install.md).

## 19. Releases use three-number semantic versions, tagged vX.Y.Z

**Decided** (2026-11-15, by the user): PATCH for fixes only, MINOR for new features (a
migration that runs on its own included), MAJOR only when updating needs a manual step
beyond `manage update`. No fourth number. Tags are `vX.Y.Z` from v1.4.0 on, the old
`Version-*` tags stay, and the version lives in `backend/version.py`, shown in Settings.
Release when users gain something; the `release` skill is the procedure. Amended
2026-12-17 (by the user): a small addition that serves a fix, such as a better view of
data an existing screen shows, is still a patch; MINOR is for a new page, tool, job type or
setting. Full record:
[decisions/19-release-versioning.md](decisions/19-release-versioning.md).

## 20. Compare is a page opened from images, with download-only sheets

**Decided** (2026-11-15, by the user): issue #130's Compare view is a routed page with no
sidebar entry, opened from Compare buttons in the gallery and on the Quality page, and in
the neighbouring pane in split view. Linked panes match the same region by default. A
contact sheet is a download and is never written to disk. The view can keep, delete and
label images. One PR per phase. Full record:
[decisions/20-compare-view.md](decisions/20-compare-view.md).

## 21. The LLM chat is a dataset analyst built on Crucible's own findings

**Decided** (2026-11-18, by the user): issue #129's chat is an analyst for one dataset.
Crucible computes a health report of findings, an optional goal and per-dataset notes, and
the LLM explains them and suggests actions; performing actions comes last, behind
confirmation. Crucible enforces what the LLM sees, budgets are in tokens, the chat is tried
in the split-view panes first, and nothing reaches `main`, docs included, until the whole
feature is done on `feat/analyst`. Amended since, by the user:

- 2026-11-19 for phase 3: a tool call is a row of its own table, earlier tool results are
  not resent, and the image filter builder stays put until M4 lands.
- For phase 4 (2026-12-05 and 06): actions are a fenced block behind a card that snapshots
  first.
- For phase 5 (2026-12-06 to 08): the caption check, images sent only to providers with
  Send images on, Gemma 4 31B with thinking off recommended.
- 2026-12-08 for the chat's context meter: it warns and never blocks, with one typed
  context size per provider.
- 2026-12-09 for the review pass: the URL follows the first pane, the notes limits are
  settings, the Health page's layout, the Captioning page's Write and Check modes, the
  caption check's scope and entry points, the docked selection bar and the tidy filter row.
- 2026-12-10: the caption check sends no temperature, so the model's own setting applies.
- 2026-12-10 for follow-ups not yet built: the chat sees images, attached or asked for; a
  label action with its own Undo and no snapshot; a "look for X" vision action; a setting to
  skip the action snapshot, which duplicate deletion ignores; and more for the analyst to
  see (subfolders, labels, generated images and more) and do (caption edits, goal and
  dismissal proposals, upscaling).
- 2026-12-11 for batch E: four caption edits (replace text, add or remove a trigger word,
  merge tags), literal and whole-word, run at Confirm with no snapshot and undone by caption
  hash, with a new `all` scope and a "Whole words only" box on the Bulk Edit page; on
  2026-12-12, after the trials, `all` for the label actions too.
- 2026-12-12 for batch F: images in the chat, attached or asked for through `view_images`,
  sent only past four gates (the Images box, Send images, a per-model vision check, caps of
  8, 4 and 8) at the provider's image size, once each; an image that cannot be sent attaches
  as a number only.
- 2026-12-16 for batch H: content balance, a measurement first, then the images grouped
  by their stored CLIP vectors in a Content section on the Health page, with a gallery
  filter for a group's most and least typical images, two info findings and a `breakdown`
  view; no action removes images.
- 2026-12-16 for batch H, after H1's verdict: CLIP's groups failed the odd-one-out test on
  one show's frames, so a smaller H keeps the Content section and the Typical filter and
  withdraws the two findings and the `breakdown` view (ruling 16); k is the count rule, with
  no chat button and no size badges (rulings 17 to 20).
- 2026-12-17 for batch H: DINOv2 and SigLIP vectors measured by the same test, and CLIP
  stays; neither grouped one show's frames better (batch H's ruling 21).
- 2026-12-17, what a request costs to resend: record the cached input a server reports,
  cut the history in steps and order the context from steadiest to most changing
  (rulings 21 to 23, in the follow-ups record).

Full record:
[decisions/21-dataset-analyst.md](decisions/21-dataset-analyst.md). The amendments for phases 3 to 5 are in
[decisions/21-dataset-analyst-phases.md](decisions/21-dataset-analyst-phases.md); the follow-up
batches' about what the chat sees (A to C, then F) are in [decisions/21-dataset-analyst-followups.md](decisions/21-dataset-analyst-followups.md),
the action batches' (D, E, then G) in
[decisions/21-dataset-analyst-followup-actions.md](decisions/21-dataset-analyst-followup-actions.md), and batch H's in
[decisions/21-dataset-analyst-content-balance.md](decisions/21-dataset-analyst-content-balance.md).

## 22. User-chosen content groups live in both Gallery and Health

**Decided** (2026-12-19, by the user): custom content groups let the user choose each group's
display name, optional CLIP match phrases (averaged), and optional example images (blended
`50/50` via global modality scaling), assigning one group per image plus an `Other / Unmatched`
bucket behind a scale-free strictness control (`Off`, `Loose`, `Balanced`, `Strict`). The
Gallery gains a pinnable **Content group** filter and selection-to-examples flow, Health stays
a lightweight balance overview, both share one Auto/Custom editor modal backed by a saved
per-dataset config, and batch H's ruling 16 still keeps groups out of Health findings (its
chat-exclusion clause was later superseded by decision 23). Full record:
[decisions/22-user-chosen-content-groups.md](decisions/22-user-chosen-content-groups.md).

## 23. Content groups (Auto and Custom) are readable by the analyst chat

**Decided** (2026-12-20, by the user): both Auto and Custom content groups are exposed to the
analyst chat via `breakdown(by="content")`, a compact `numbers`-only base-context cue, and
user-attached gallery filters, always framed as CLIP-estimated (not ground truth) with coverage
and staleness counts, while Health findings stay off. Custom group names go under `identity`,
Auto names under `tags` or `captions`, `Other / Unmatched` and `Group N` under `numbers`, and
raw CLIP match phrases stay omitted (amended 2026-12-22 by decision 24: `ToolFilter` now
accepts active content groups by name or filter number while refusing raw IDs, and
`breakdown(by="content")` exposes saved custom definitions and phrases under `identity`).
Supersedes the chat-exclusion clauses of decision 21's
batch H rulings 16 and 18 and decision 22. Full record:
[decisions/23-analyst-content-groups.md](decisions/23-analyst-content-groups.md).

## 24. Analyst visual search and custom content-group actions

**Decided** (2026-12-22, by the user): give the analyst both a read-only `search_visual`
CLIP search tool and a confirmed Custom-only `update_content_groups` patch action
(`crucible-content-groups` block, inline, no snapshot, with Undo restoring both saved config
and prior active grouping with a safe fallback), expose saved custom-group definitions under
`identity` privacy and allow `ToolFilter` content-group filters with rank-ordered sampling,
add an opt-in CPU CLIP text-encoding setting (`ThresholdSettings.clip_text_on_cpu`, 0 VRAM),
and verify with the previously tested model trials. Amends decision 23; Health findings stay
off. Full record:
[decisions/24-analyst-custom-content-groups.md](decisions/24-analyst-custom-content-groups.md).

## 25. Configurable analyst tool-loop limits, ordered browsing, and near-duplicate search

**Decided** (2026-12-22, by the user) on scope and philosophy: expose max tool rounds, max
calls per round, and max images viewed per reply in Settings → Analyst with no artificial
low ceiling; fix the tool-loop wrap-up notice, raw `<tool_call>` leak guard, and `search`
missing `Image.filename`; add ordered browsing (`sort_by` / compact listing) and video
filter links in `breakdown(by="video_frames")`; add a read-only `find_near_duplicates` tool
over stored pHash/CLIP/DINO/video-order data; and tune defaults via complex multi-step
runs of `scripts/analyst_trials.py`. **Decided** (2026-12-23, by the user) on the Local vs.
Billed two-row layout and starting defaults (local 12 / 10 / 16, billed 4 / 5 / 8), and on
`find_near_duplicates`'s `0.96` default threshold.
**Amended 2026-12-22**: stored image sets that filters and
actions can use, near-duplicates returned as sets, wider actions, a digest of past tool calls
in history, confirmed re-flagging, a new build order and required safeguards. Full record:
[decisions/25-analyst-tool-limits-and-near-duplicates.md](decisions/25-analyst-tool-limits-and-near-duplicates.md).

## 26. Provider-aware GPU handoff and two-tier chat priority

**Decided** (2026-12-27, by the user): expand [decision 10](#10-unload-a-local-strata-server-while-comfyui-generates)'s
opt-in local GPU handoff (`llm_gpu_handoff`, moved to Settings → LLM Providers and defaulting
`clip_text_on_cpu` on) into one service (`backend/services/llm_server.py`) covering Strata
(elastic `/v1/vram` shrink with `reserve_mib: null` reset for PyTorch loads, `/v1/unload?wait=1`
for ComfyUI and exclusive/insufficient loads, respecting `auto_load`), LM Studio, and Ollama,
guarded by GPU claims and exclusive-GPU `409`/`gpu_busy` chat blocks; and upgrade
`backend/services/llm_limiter.py` to two-tier priority (`INTERACTIVE` ahead of `BACKGROUND`),
local `server_root` keying, and a 2 s KV-cache grace window between tool rounds. Full record:
[decisions/26-provider-aware-gpu-handoff-and-chat-priority.md](decisions/26-provider-aware-gpu-handoff-and-chat-priority.md).

## 27. Plan-and-Run Auto Mode safety tiers and double opt-in

**Decided** (2026-12-28, by the user): Plan-and-Run Auto Mode (M13 Phase 4) is tools-only
behind one Plan Card approval, auto-runs Tier 0 read-only/derived steps (pausing after
30-image calibration on `> 60`-image scopes), gates Tier 1 reversible inline edits behind a
double opt-in (Settings → Analyst `analyst_plan_allow_tier1` OFF by default plus an unchecked
Plan Card checkbox) backed by linked `ChatAction`/`ChatActionChange` Undo and a pre-plan
snapshot, permanently keeps Tier 2 destructive/generative actions manual, bills plan work
under `LlmUsage(source="plan_job", plan_id=...)`, and holds a plan-scoped `dataset_busy` lock
while active. Amends [decision 21](#21-the-llm-chat-is-a-dataset-analyst-built-on-crucibles-own-findings).
Full record:
[decisions/27-analyst-plan-and-run.md](decisions/27-analyst-plan-and-run.md).

## 28. Provider caps, Send images in captioning, and prose-only underscore normalization

**Decided** (2026-12-29, by the user): `Check captions`, `Look for…`, and `1×1` modes of
Attribute Tagger and Visual Audit follow `provider.max_image_px` directly (multi-image modes
keep disclosed, overridable defaults clamped by `max_image_px`; Ollama exposes its cap and
timeout in Settings; `encode_data_url()` uses `LANCZOS`; `ResolutionPicker` warns on clamp),
`provider.max_tokens` is a hard ceiling everywhere (removing `max(max_tokens, 8192)` in
ComfyUI prompt generation and clamping retries), `provider_sends_images()` is enforced in
Captioning alongside `contained_path`, and `strip_underscores` applies to prose styles only.
Amends [decision 21](#21-the-llm-chat-is-a-dataset-analyst-built-on-crucibles-own-findings).
Full record:
[decisions/28-provider-caps-and-captioning-defaults.md](decisions/28-provider-caps-and-captioning-defaults.md).

## 29. Code architecture guardrails

**Decided** (2026-12-30, by the user): adopt code-architecture v1.1 in Retrofit mode with
Modules A (Split Queue, `docs/dev/pending-code-splits.md`, seeded for pre-M14 splits) and B
(3 `IMPORT_RULES`, leaving router isolation solely to `backend/tests/test_router_import_guard.py`),
enforced by `scripts/check_code_health.py` in `.github/workflows/check-code-health.yml` with
`--fail-on-shrink` (flat `25` SLOC) and PR `--check-baseline-diff`; freeze 83 legacy files in
`scripts/code-health-baseline.json` with a `+25` SLOC hotfix buffer for both healthy and legacy
files; make all 9 backend structural guard tests subpackage-safe; exempt `frontend/src/index.css`
(`cap: 1400`); defer Modules C and D; and raise `MAX_CLAUDE_WORDS` from 6,700 to 6,850. Amends
[decision 1](#1-documentation-architecture) and
[decision 2](#2-claudemd-budget-and-hub-routing). Full record:
[decisions/29-code-architecture.md](decisions/29-code-architecture.md).

## 30. Dual aesthetic scoring and M14.1 Batch 3 scope

**Leaning** (2027-01-01, pending user sign-off): training CLIP checks run zero-VRAM CPU LAION
aesthetic scoring automatically (`download_if_missing=False`) plus opt-in GPU Aesthetic V2.5
(`score_aesthetic_v2_5`, pre-checked for V2.5-scored datasets) with strict scorer-matched
dataset baselines on `CLIP Trajectory`, and skip T3-4 (CLIP image–text adherence) and T4-1
(`.safetensors` L2 weight norms) out of M14.1 scope. Full record:
[decisions/30-training-dual-aesthetic-and-scope.md](decisions/30-training-dual-aesthetic-and-scope.md).
