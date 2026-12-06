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
   returns token probabilities (`logprobs`) for a vision model. It did, once a thinking
   model was given room to finish its thinking.
4. **VQAScore's result is also read as a flag** (after 5a's run): how many of its "no"
   answers are real mistakes, beside how many edits it catches. This ruling was made on a
   summary that said the bar's three parts passed as written; the Opus review found that
   part 1 passes only if fifth-decimal differences count. Superseded by ruling 5.
5. **VQAScore's score is read as written** (2026-12-06, replacing ruling 4): the probability
   of yes with its decimals, since the bar was set on the score before the run and a yes/no
   reading came after the results. VQAScore passes narrowly. 5b shows the "no" answers as
   its finding, stores the log-odds, and starts by measuring again on a second model or
   dataset.

### 5a — done

Measured on 2026-12-06; the record, with the harness, the pinned models, the bar, the
numbers and the user's review, is [`caption-agreement.md`](../analyst/caption-agreement.md).
Three things went differently from the plan as first written:

- **The edit kinds were assigned in rotation**, since Gemini's own pick was mostly colour.
- **VQAScore ran on whole captions only**, at the user's call to keep it short: the true and
  edited captions first, then the other 704 true captions. Sentence by sentence was dropped
  after it made every CLIP-type model worse.
- **The user's review covered VQAScore's 11 flags**, the only method past the bar's first two
  parts.

**The verdict.** No CLIP-type model clears the bar: they catch another image's caption, not
one wrong detail (paired win 0.67 to 0.77). VQAScore with `qwen3.8-27b` thinking puts 37
edits in the lowest 40, and six to eight of its 11 "no" answers on true captions were really
wrong. Its paired win is 0.86 with the fifth-decimal differences between "yes" answers, as
ruling 5 reads it, and 0.725 as yes or no. The four further captions the bar's "lowest 15"
takes in were clean, so part 3 is 8 of 15, exactly at the bar. **VQAScore passes, narrowly.**

### 5b — to be planned

VQAScore cleared the bar (ruling 5); 5b is planned in detail in its own docs PR, as phase 4
was. The shape so far:

- **First, measure again** on a second model or a second dataset, since part 3 passed by the
  smallest margin on one of each.

- An optional job asking a local vision model about each caption, storing the log-odds of
  yes per image (a yes/no verdict alone would lose the order the paired win rests on). Its
  finding lists the "no" answers only: the lowest "yes" answers were clean, and a health finding, "captions that may not match their images", linking the
  gallery.
- What the measurement found it must handle: thinking models, a token cap with an "unsure"
  result, negations in captions, and an hour or more per dataset
  ([`caption-agreement.md`](../analyst/caption-agreement.md) § What 5b would need to know).
- Possibly a second, fast check with FG-CLIP 2 for a caption that belongs to another image,
  with its own bar.
- **Images leave Crucible for the first time in the analyst.** The chat never sends one
  (`images` is a reserved privacy category, `docs/dev/analyst/chat.md`), but a VQAScore job
  sends every image to a model, as captioning does, so the chat's privacy rule does not cover
  it. Decide how the user controls that: which providers may receive images, whether a cloud
  provider is allowed or only a local one, and how the job's start screen says so. Raised by
  the user on 2026-12-07.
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
