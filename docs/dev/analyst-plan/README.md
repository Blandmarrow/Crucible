# M12 — Dataset analyst

**Status: transient.** The design plan for issue #129, "Chat with an LLM". Its place in the
order is in [../roadmap.md](../roadmap.md); the rulings behind it are
[decision 21](../decisions/21-dataset-analyst.md). When a phase lands, move its durable
rationale into the analyst docs family (§ Docs) and delete the phase from here. Delete the
folder when every phase is done or dropped.

## What it is

An LLM that acts as an **analyst** for one dataset. Crucible works out the facts itself —
a health report of findings, the dataset's goal, the user's notes — and hands them to the
LLM, which gives feedback, ranks what matters for the user's goal, and suggests actions.
Performing actions comes last, behind confirmation.

The split is deliberate. **Crucible finds the problems; the LLM explains them.** Findings
are deterministic and testable, and they are useful with no LLM at all. The LLM never has to
discover anything on its own, so a small local model with weak tool calling — the main risk
the roadmap named — can still do the job: reading a short list of findings and talking
about it needs no tool calls, and fits a small context window.

## Branch strategy

**Nothing reaches `main` until the whole feature is done**, these docs included (the user's
ruling, decision 21). Everything lives on `feat/analyst`:

- Each phase is its own branch off `feat/analyst` and goes back in as a reviewed PR, with an
  Opus review before each, as #130 did.
- Merge `main` into `feat/analyst` regularly rather than one rebase at the end, and run
  `python scripts/check_migrations.py` after each merge: Alembic heads can fork even when
  no file conflicts.
- Run the branch's migrations only on throwaway databases, never the dev DB (a migration
  the dev DB has applied strands it when `main` is checked out again).
- One final PR takes `feat/analyst` to `main`, and only then is anything released.
- Phase 0, the test harness, landed: the fake LLM server and `openai` in
  `requirements-ci.txt`, both in `docs/dev/backend-tests.md` § The fake LLM server. Every
  analyst call should go through `openai_compat_captioner.make_client`, which the
  `fake_llm` fixture patches.
- Phase 1, the health report with no LLM, landed in three PRs: the backend (#179), the Health
  page, goal fields and card badge (#180), and the gallery `?filter=` deep link (#181). Its
  record is the analyst docs family, `docs/dev/analyst.md`, and the user doc `docs/analyst.md`.
- Phase 2, the chat without tools, landed in six PRs (#183 to #188): the tables, privacy and
  `build_context`; sending; the chat page; note proposals; "Open beside" with the saved pane
  layout; and the model trials. Its record is `docs/dev/analyst/chat.md`, `sending.md`,
  `chat-ui.md`, `proposals.md` and `trials.md`.
- Phase 3, read-only tools, landed in six PRs (#189 to #194): the prompt naming the fix
  pages; the stream's tool calls and the per-model probe; the tools and their privacy
  filter; the loop in the send path; the UI; and the trials and this wrap-up. Its record is
  `docs/dev/analyst/tools.md`, `tool-registry.md` and `tool-loop.md`, and the user doc
  `docs/analyst-chat.md`; its three rulings are decision 21's amendment of 2026-11-19.
- Phase 4, actions behind confirmation, landed in five PRs (#198 to #201 and this wrap-up):
  the backend with `score`; the confirm card; `move_to_rejects` and
  `delete_duplicate_copies`; `caption_uncaptioned`; and the trials. Its record is
  `docs/dev/analyst/actions.md` and `action-kinds.md`, and the user doc `docs/analyst-chat.md`; its rulings, and why
  an action is a block and not a tool, are decision 21's amendment of 2026-12-05, and the
  rule a later contributor must not break is a CLAUDE.md key invariant.

## Phase 5 — Caption–image agreement (measure first)

Whether a caption describes its image. Measured on one of the owner's real datasets before
anything is built in, the way M7 measured style models (decision 6):

- **Tag captions:** run the WD14 tagger Crucible already has and compare its tags with the
  caption's. Missing or contradicted tags are a direct, readable result.
- **Prose captions:** Long-CLIP (248 tokens, built from CLIP ViT-L/14) and FG-CLIP 2 (196
  tokens, on SigLIP 2).
- **Slow, high accuracy:** a VQAScore run — ask a local vision model "does this image show:
  {caption}?" and read the probability of "yes". Cloud APIs rarely return that probability.
- Ruled out: jina-clip-v2, which is CC BY-NC 4.0 (non-commercial), since Crucible has other
  users.

The useful output is outliers within a dataset ("these 15 captions match their images
worst"), not pass or fail. What measures well becomes an optional job and one more finding.

Planned on 2026-12-06: a docs PR, then 5a, the measurement, with no app code. What 5a's
numbers show decides whether a 5b is built at all, and the user rules on it then.

### The user's rulings (2026-12-06)

1. **The tag check is parked.** No dataset in the dev library has tag captions, and tagging
   one with WD14 to test WD14 is circular. It reopens when a tag-captioned dataset not made
   by WD14 exists.
2. **Gemini 2.5 Flash writes the edited captions** (the free tier, the dev DB's provider):
   about 100 of `test2`'s caption texts go to Google, never an image.
3. **VQAScore is probed before it is planned in.** It is measured only if the local server
   returns token probabilities (`logprobs`) for a vision model.

### What was checked first (2026-12-06)

- **Licences.** Long-CLIP is Apache-2.0: the GitHub repo
  (`github.com/beichenzbc/Long-CLIP`) has the LICENSE file, and the Hugging Face weights
  (`BeichenZhang/LongCLIP-L`) carry the tag with an empty card. FG-CLIP 2 is Apache-2.0
  the same way (`github.com/360CVGroup/FG-CLIP`, `qihoo360/fg-clip2-*`), but its card adds
  that "certain datasets and checkpoints" keep their own licences without naming them. No
  non-commercial clause on either. Read a second time before any 5b ships a download.
- **Loading.** Long-CLIP is one pickled `.pt` (1.71 GB) loaded by the repo's own `longclip`
  module, not open_clip, since it changes how the text positions are added. FG-CLIP 2 is
  safetensors (base 1.54 GB, large 3.59 GB, so400m 4.62 GB) loaded with
  `trust_remote_code=True`: two Python files, `configuration_fgclip2.py` and
  `modeling_fgclip2.py`. The venv has transformers 4.57.6.
- **The dataset.** Only `test2` qualifies: 804 images from two films, all captioned in prose
  (imported, about 130 words). In CLIP tokens the median caption is 158, the 90th percentile
  187 and the longest 250. So Long-CLIP (248) reads nearly every caption whole, FG-CLIP 2's
  long mode (196) about 90% of them, and plain CLIP (77) none. Every image has a stored DINO
  vector and none a CLIP one.

### 5a — the measurement

`caption_agreement.py` in `backend/scripts/`, an offline harness like `style_gate.py`: it opens the
dev DB read-only (`mode=ro`), writes nothing to it, and writes its results to
`caption_agreement_report.md` beside it.

**The test set**, built once and saved as JSON beside the report so every method scores the
same pairs:

| Kind | How | What it tests |
|---|---|---|
| True | each image with its own caption, all 804 | the baseline |
| Random swap | each image with a random other image's caption | the floor: every method should catch it |
| Near swap | each image with the caption of its nearest neighbour by stored DINO vector | a caption of a similar shot |
| One-detail edit | about 100 captions, Gemini changes one visible detail (a colour, left and right, a count, an object) and returns the changed sentence | the real failure: a caption mostly right |

Every edit is logged with the sentence before and after, and a sample is read by hand
before any number is trusted.

**The methods.** Plain CLIP ViT-L/14 through `build_clip_vit_l14`, as the baseline to beat;
Long-CLIP L; FG-CLIP 2 base and large in long mode; and VQAScore if the probe passes. Each
scores two ways: the whole caption (cut at the model's limit), and each sentence alone, keeping
the lowest. Sentences fit even plain CLIP's 77 tokens, and a low sentence is a readable result:
"this sentence does not match".

**The numbers**, per method and way of scoring:

- AUC (how often a true pair outscores a wrong one) for each negative kind.
- For the edits, the paired win rate: how often the true caption beats its own edit on the same
  image.
- **Planted recall**, the product's own question: hide the 100 edited captions among the 704
  true ones and count how many land in the lowest 15 and the lowest 5%.
- The lowest 15 true captions, as a gallery list the user reads and marks really wrong or not.
- Seconds per image on the dev GPU, and the memory used.

**The bar, set before the run** so the numbers cannot move it: a method is worth building
only if its paired win rate on edits is at least 0.8, its planted recall in the lowest 5% is
at least three times chance, and the user finds at least half of its lowest 15 true captions
really wrong. If none clears it, Phase 5 records the numbers and ends with no app code, as M7
did with four style models (decision 6).

**Downloaded code is read before it runs.** The Long-CLIP module is vendored at a pinned
commit into the scratch folder, never the repo, and its `.pt` loaded with
`torch.load(weights_only=True)`. FG-CLIP 2 is pinned to one revision, and its two Python
files are read before `trust_remote_code` is set. The Gemini key is read from the provider
row and never printed.

**The VQAScore probe** comes first: one request with `logprobs` and `top_logprobs` to each
vision model the local server lists, sent only when the GPU is idle (LM Studio carries on with
a request the client gave up). No probabilities, no VQAScore.

**Record:** a new `caption-agreement.md` in `docs/dev/analyst/`, with the numbers, the bar and the
verdict.

### 5b — only if a method clears the bar

Shaped now so 5a measures what 5b needs, and planned in detail only after the user rules on
5a's numbers:

- An optional scoring job, like the quality scorers, storing one agreement score per image
  and the lowest sentence.
- A health finding, "captions that match their images worst", linking the gallery.
- **A stored score is authored data for a snapshot**: mirrored and diffed on
  `VersionImageState` (CLAUDE.md § Key invariants), and stale once the caption or the pixels
  change.
- No CLAUDE.md invariant unless the job brings one, since CLAUDE.md has about 40 words left.

## Docs

Each phase PR carries its own docs, in one family from the start, since CLAUDE.md's Map has
room for only a few rows:

- A hub, `analyst.md` in `docs/dev/`, with one Map row, and detail files in a `docs/dev/analyst/`
  folder registered in `SPLIT_INDEXES`.
- A CLAUDE.md key invariant for the one rule a later contributor must not break: everything
  the LLM sees goes through `build_context` and its privacy filter.
- User docs: `analyst.md` in `docs/`, a README Docs-table row, and the Settings tab in
  `docs/settings.md`, growing with each phase.

## Open questions

- Whether the pane system is enough for "visible at all times", or an overlay is needed.
  Panes are the first answer ("Open beside", `docs/dev/analyst/chat-ui.md`); use will show
  whether an overlay is still wanted.
- Which local models are good enough. Partly answered: Gemini 2.5 Flash and Qwen 3.8 27B
  pass the trials (`docs/dev/analyst/trials.md`); smaller local models are untested.
- Whether the system prompt becomes user-editable through the app-stored prompts (M5).
- Chats spanning several datasets ("compare these two"). One dataset per chat until asked
  for.
