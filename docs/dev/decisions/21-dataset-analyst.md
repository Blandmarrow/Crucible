# Decision 21: The LLM chat is a dataset analyst built on Crucible's own findings

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-11-18.
- **Status:** **Decided** (2026-11-18, by the user) for the rulings below, made in a design
  discussion on 2026-11-17 and 2026-11-18 while designing issue #129. The implementation
  details marked **Leaning** were proposed in the plan and are safe to build on, but the
  user has not ruled on them one by one. The plan was a
  transient folder, retired in 5b-5 once every phase had landed; the amendments below keep
  its rulings.
- **Decision:**
  - **An analyst first, actions later.** Crucible gives the LLM facts about one dataset; the
    LLM gives feedback and suggests actions. Performing actions comes last, behind a
    confirmation.
  - **A health report computed by Crucible, with no LLM**: a list of findings, each with its
    numbers, a link to the affected images and a pointer to the tool that fixes it. Findings
    can be dismissed with a reason; changes since the last snapshot are shown.
  - **An optional goal per dataset**, separate from its description, so the user does not
    restate the aim in every chat. Never required.
  - **Chats are saved per dataset**, and deleted with it.
  - **Dataset notes**, a simplified version of this repository's own docs (preferences,
    decisions, open items), plus app-wide notes about the user, which the LLM proposes edits
    to and the user approves.
  - **Crucible enforces what the LLM can see**, with toggles per category and a view of what
    gets sent.
  - **Budgets in tokens**, per chat and per day, with an estimate before sending to a billed
    provider; local providers are uncapped.
  - **The chat can stay visible**, tried first with the split-view panes, an overlay later if
    panes fall short.
  - **Nothing reaches `main` until the whole feature is done**, the design docs included:
    everything lives on `feat/analyst`, one reviewed PR per phase into it, and one final PR
    to `main`.
  - **Leaning:** the phase order (a fake LLM server, the health report, the chat without
    tools, read-only tools, actions, caption–image agreement); a dismissal stored as a note
    item; notes stored as separate items rather than one document; the `[[finding:id]]`
    references and the `crucible-notes` block as the output protocol; one `build_context`
    function as the only place context is assembled; every confirmed action taking a
    snapshot first.
- **Rationale:**
  - Crucible finds the problems and the LLM explains them. Deterministic findings can be
    tested, are useful with no LLM, and spare a weak local model the tool calling that the
    roadmap named as the main risk; a short list of findings also fits a small context.
  - A list of findings, not one score: a single number hides the reason, and what counts as
    healthy depends on the goal (a style LoRA wants consistency, a concept dataset variety).
  - Notes carry the continuity between chats, as `CLAUDE.md` does here, so a new chat loads
    the notes and the current findings instead of every old transcript.
  - Crucible builds the context, so it can decide exactly what leaves the machine. Captions
    and dataset names sent to a cloud provider are the user's data.
  - Tokens need no price list kept current by hand.
  - The user does not want any part of the feature on `main` before all of it is ready.
- **Rejected:**
  - A single 0–100 health score.
  - Reusing the dataset's `description` as the goal: it usually says where the images came
    from, not what they are for.
  - A mini-chat under the sidebar's menu: the sidebar is 240px wide and its nav already
    scrolls.
  - Budgets in dollars, with a price per provider.
  - Landing the design docs on `main` ahead of the code.
  - jina-clip-v2 for caption–image agreement: its CC BY-NC 4.0 licence forbids commercial
    use, and Crucible has other users.
- **Revisit when:** panes prove too awkward for an always-visible chat (the overlay), local
  models turn out unable to use the output protocol, or users ask for one chat across
  several datasets.
- **Amendments:**
  - **2026-11-19, by the user: phase 3's tool calls.** Three rulings made while planning the
    read-only tools, all built in PRs #189 to #194:
    - **A tool call is a row of its own table, `chat_tool_calls`, hung off the reply**, not
      `role=tool` rows in `chat_messages` as the plan first said. The reply row is stored
      before the first call, so rows between it and the user's would move it mid-turn and
      break resume, the "since your last reply" delta and the message count. One reply row
      per turn stays true, and the transcript still replays exactly.
    - **A later turn does not resend earlier tool results.** History carries the reply's
      text only, and the model calls a tool again if it needs the data. That keeps the
      context small for local models; and so that tool data cannot reach the model through
      history after a privacy toggle goes off, each reply's manifest records the categories
      its tools sent, which the history rule reads.
    - **The image filter builder stays in `routers/images.py`.** `feat/m4-rating-port`
      edits its body, so moving it into a service now would clash with the held branch; the
      captions tool imports it late, and M8 stage 8 (split `images.py`) gives it a home.
    - Rejected: `role=tool` rows; replaying earlier tool exchanges within the history
      budget, withheld per category.
  - **2026-12-05, with additions to 2026-12-06, by the user: phase 4's actions.** Built in
    PRs #198 to #201 and 4e's wrap-up; the record is `docs/dev/analyst/actions.md` and
    `action-kinds.md`. The numbers are the ones the code, tests and docs cite as "ruling N".
    The design they sit in, from the plan merged as PR #197, makes a proposal a fenced
    `crucible-actions` block, not a tool call: a block works for every model, where a tool
    works only for one that passed the probe, and a proposal is a final output the model
    never reads back.

    Before 4a, 2026-12-05:

    1. **Four actions**: `score` (`unscored_aesthetic`, `unscored_technical`,
       `stale_scores`), `move_to_rejects` (the six flag findings), `delete_duplicate_copies`
       (`duplicates`) and `caption_uncaptioned` (`uncaptioned`).
    2. **A card may ask for a choice from a list the server gives**, never the model, and
       confirm checks the choice against that list.
    3. **An action's scope is a finding id only**, the finding's own `filter_spec`. This
       narrows the first design's "finding ids or `FilterSpec`s": a `FilterSpec` parameter
       waits until an action needs a scope no finding gives.
    4. **Re-scoring stale images runs every check their scores came from**, since an image
       loses its stale mark only when every score it holds is measured again in one job;
       with no scores held, the technical check alone. The card lists the checks.
    5. **The aesthetic model starts on the one most of the scope already used**; an
       unscored scope starts on nothing.

    Before 4c, 2026-12-06, on the two file actions:

    6. **The survivor of a duplicate group is a card choice**, *Keep best* (pre-selected) or
       *Keep first*, with the Quality page's rules for each.
    7. **A reject keeps its folder under `rejects/`**, the run gate's shape, so it can be put
       back by hand.
    8. **A moved image is flagged `gate_rejected`** with the finding as its reason, so an
       export and a folder's kept count leave it out.
    9. **The health report's flag findings stop counting images under `rejects/`**, so the
       analyst stops offering the same move.

    Before 4d, 2026-12-06, on `caption_uncaptioned`:

    10. **Captioning uses the Captioning page's saved setup**, with five parts that never
        apply: the scope, `overwrite`, `rename_on_caption`, `delimiter_mode` (always
        `overwrite`) and the extra pipeline steps. With nothing saved, the job's defaults.
        The saved style is used where the model offers it, else the model's default; the
        4d build kept it as it is for a model with no style list on the page (Ollama, a
        provider), since the style also decides the tag handling after the reply.
    11. **The captioning model list is the server's**: local captioners, WD14, what Ollama
        reports then, and each provider at its `default_model`; a provider with no default
        model is left off. The 4d build added a provider at the model the setup saved for
        it, since that value is the user's.
    12. **The card starts on the saved captioning model** when it is on the list.
    13. **A remote or billed provider gets a warning on the card, and nothing more.**

    While building 4b, 2026-12-06, on the card:

    14. **A pending card on an older reply stays live**, since confirm recounts first.
    15. **The finished card links the Versions page**, naming the snapshot, not one version.
    16. **The card follows the job an action hands on to** (score or caption) and says how
        it ended, failures within a completed job included.

    From 4e's trials, 2026-12-06:

    17. **An action named alone is read as its one finding** when it takes exactly one
        (Gemini 2.5 Flash wrote `caption_uncaptioned` bare); one that takes several is still
        dropped, since which was meant would be a guess.

    Rejected: a `FilterSpec` parameter for now; a per-provider opt-in or call cap for a
    remote or billed captioner; a free-text model name on the card.
  - **2026-12-06 to 2026-12-08, by the user: phase 5's caption check.** Measured in 5a and a
    second measurement (the record is `docs/dev/analyst/caption-agreement.md`), then built
    in PRs #206 to #209 and 5b-5's wrap-up (`docs/dev/analyst/caption-check.md`). This list
    has its own numbers, which the caption check's code, tests and docs cite as "ruling N";
    they are not phase 4's.

    Before 5a, 2026-12-06, on the measurement:

    1. **The tag check is parked.** No dataset in the dev library has tag captions, and
       tagging one with WD14 to test WD14 is circular. It reopens when a tag-captioned
       dataset not made by WD14 exists.
    2. **Gemini 2.5 Flash writes the edited captions**: about 100 caption texts go to Google,
       never an image.
    3. **VQAScore is measured only if a local server returns `logprobs` for a vision
       model.** It did, once a thinking model had room to finish thinking.

    After 5a's run, 2026-12-06:

    4. **VQAScore's "no" answers are also read as a flag.** Superseded by ruling 5.
    5. **VQAScore's score is read as written**, the probability of yes with its decimals,
       since the bar was set on the score before the run. It passes narrowly; 5b shows the
       "no" answers as its finding, stores the log-odds, and starts by measuring again.

    Before 5b, 2026-12-07:

    6. **Images go only to providers whose `send_images` switch is on**, on by default for a
       local server and off for a remote one. The chat still never sends an image, and
       captioning is not covered by the switch.
    7. **The second measurement's box runs llama.cpp**, since its Strata then returned empty
       `logprobs` (a later Strata returns them: 5b-5's live check read them from one).
    8. **The second dataset is Warcraft**, read-only, with Gemini edits from caption text
       only, as ruling 2.
    9. **5b includes the `check_captions` chat action, and FG-CLIP 2 only if it clears its
       own bar.** It failed on Warcraft, so it is not built.
    10. **A token cap is raised, not reported as "unsure"**: a cut-off answer is asked once
        more at four times the cap, and one still cut off stays unchecked.
    11. **5b recommends Gemma 4 31B with thinking off and the plain question**, which
        passed all three parts of the bar on `test2` and raised 7 false alarms in Warcraft's
        596 reviewed captions.

    While building 5b-1 and 5b-2, 2026-12-07, three rulings with no number: **a stale "no"
    is not a "no"** to the `no` filter; **billing works like captioning**, with no token
    budget and no `llm_usage` rows; and **a retry resumes**, keeping `recheck_all` and
    asking only what the stopped job had not answered since it began.

    For 5b-3 and 5b-4, 2026-12-08:

    12. **The logprobs check runs from the panel as well as Settings**, so a vision model
        that is not a provider's default can be checked.
    13. **The verdict shows on the image detail page**, one line under the caption; no
        gallery badge.
    14. **The estimate is a count before the start and a time left while running**, from
        the job's own rate.
    15. **The `check_captions` card starts on the configuration most of the dataset's
        current verdicts came from**, else on the measured one, else on nothing.
    16. **The finished card gives the "no" count**, from the check job's own tallies.

    5b-5's live check on 2026-12-08 ran an unmeasured local model (Qwen 4 35B-A3B on Strata)
    through every part of it and needed no fix.

    Rejected: CLIP-type models (Long-CLIP, FG-CLIP 2), which catch another image's caption
    but not one wrong detail; FG-CLIP 2's swap check, which failed on Warcraft; Gemma 4 12B
    and the negation wording, for their false alarms; sentence-by-sentence scoring, which
    made every CLIP-type model worse; a column named `*_score`, which would enter the quality
    job's stale-score rules; moving the image switch into `analyst_privacy`.
  - **2026-12-08, by the user: the chat's context meter.** Four rulings made while planning
    it, before the final PR; the record is `docs/dev/analyst/sending.md` § The context window
    and `chat-stream.md` § The context meter:
    1. **The meter warns and never blocks.** It goes red, and Send still works: the estimate
       is characters ÷ 4, and a typed size can be stale, so a refusal would stop sends that
       fit.
    2. **One typed context size per provider**, `context_tokens`, 0 meaning detect: one
       column and one field, for the providers whose server reports none.
    3. **Ollama gets the typed size only.** It was not running to check `/api/ps` against,
       and detection nobody verified is not written.
    4. **Live checks on Strata and LM Studio were approved**: one request bigger than the
       window, and one reply that fills a small one.

    Built with them: a refused overflow is its own ending, `context`, read from the server's
    message, code and type; a `length` ending well under Max tokens is `context_full`, not
    Max tokens; `/health` and LM Studio's `max_context_length` are never read. And the
    privacy dialog's Images box says the chat never sends images, where "reserved for a
    later version" promised what nothing plans.

    Rejected: blocking an over-window send like an over-budget one; a size per model;
    detecting Ollama unverified.
  - **2026-12-09, by the user: the review pass.** Rulings made against a clickable mockup
    after the user reviewed `feat/analyst`, built in PRs #214 to #220. This list has its own
    numbers, which the code, tests and docs cite as "review pass ruling N"; they are not
    phase 4's or phase 5's.
    1. **The URL follows the split view's first pane**, so the sidebar's dataset matches
       it; landed first, on its own (`docs/dev/panes-routing.md` § Split view pane manager).
    2. **The notes limits are settings** in Settings → Analyst, one per scope, defaulting to
       4,000 and 2,000; one note follows the dataset limit, and a bar shows each provider's
       context share (`docs/dev/analyst/notes.md` § The caps).
    3. **The Health page's layout**: severity tiles that filter, the goal edited in place,
       findings grouped by severity, the notes in a right-hand rail, dismissed findings
       folded last (`docs/dev/analyst/ui.md` § The layout).
    4. **The Captioning page has Write and Check modes**, with foldable sections, preset
       chips above the prompt and never behind a fold of their own, and a run rail
       (`docs/dev/captioning/jobs.md` § The page's two modes).
    5. **Check captions takes captioning's scope options** plus "Answered no", and starts
       from the gallery's selection bar and the image detail page
       (`docs/dev/analyst/caption-check-job.md` § The job; the entry points,
       `docs/dev/analyst/caption-check-panel.md` § The panel).
    6. **The selection bar docks below the grid**, customizable, saved on the server and one
       for all datasets (`docs/dev/frontend/core.md` § Frontend state).
    7. **The filter row is tidied** behind "Filters · N", with pins per dataset
       (`docs/dev/gallery/filters.md` § The filter row).
    8. **Both modes share the "Which images" values** per dataset; only the option is per
       mode.
    9. **Check mode's Selected skips current answers unless Ask again is ticked**, as the
       gallery dialog does (8 and 9: `docs/dev/analyst/caption-check-panel.md` § The panel).

    Built as the mockup proposed, with no ruling: the bar's default actions, the Add images
    menu, pins beside the filter values, the detail page's check on the last-picked model,
    the context bar's quarter-window warning, and the finding cards' buttons.
  - **2026-12-10, by the user: the caption check sends no temperature.** The check's yes/no
    call (`services/yes_no_call.py`, shared with the logprobs probe) sent a fixed
    `temperature=0`, carried over from the measurement, which users could not change. Local
    models such as Qwen want their own sampling settings, and their guidance warns that
    greedy decoding loops in long thinking. The score is read from the answer's logprobs,
    which temperature does not move, so the call now sends none and the server's setting
    for the model applies, as captioning and the chat already did. The record is
    `docs/dev/analyst/caption-check-job.md` § The job; the live check on Strata, which found
    identical thinking-off scores and no flipped verdict with thinking on, is
    `docs/dev/analyst/caption-check-panel.md` § Temperature, 2026-12-10.
  - **2026-12-10, by the user: images, labels, looking for a detail, and the action
    snapshot.** Rulings made in a review of what the chat sees and does, none built yet; the
    follow-up boxes are in `docs/dev/roadmap.md` under M12:
    1. **The chat sees images, both ways**: the user attaches images to a message (from the
       gallery's selection, the image detail page, or dropped on the chat), and a model asks
       to look through a `view_images` tool (a finding, a filter, or images it met in a tool
       result). The Images category stops being reserved and follows the defaults: off for a
       billed provider, on for a free one, and only where the provider's `send_images` is on.
       This replaces the 2026-12-08 wording that the chat never sends images. Left to design:
       a cap per turn, sending an image once rather than with every turn's history, and a
       per-model vision check like the tool-call probe.
    2. **A label action**: it may create a label (global, so the card says so), apply it, and
       remove a label from images.
       Its scope is a filter, or images the model met in a tool result, named by a number the
       server resolves as it does note numbers, so the model still writes no path or id. This
       is the case phase 4's ruling 3 waited for: a scope no finding gives. The card shows the
       count and thumbnails before Confirm.
    3. **The label action takes no snapshot.** Its card has its own Undo, which removes the
       label only from images the action added it to, puts it back only on images the action
       took it from, and deletes a label the action created only if nothing else uses it by
       then. A user who wants a snapshot takes one. The
       key invariant that every analyst action snapshots first is reworded when this lands.
    4. **A "look for X" action**: a vision model asked a yes/no question ("does this image
       show X?") about every image in the dataset or a filter, as a background job on the
       caption check's machinery (`services/yes_no_call.py`), confirmed like any action since
       it costs time or money. Its matches can become a label. It covers a visual detail the
       captions never mention, which no filter can find.
    5. **A setting, "Take a snapshot before each action"**, in Settings → Analyst, on by
       default. Off, an action runs without one, and the refusal while versioning is off
       lifts with it. **`delete_duplicate_copies` snapshots whatever the setting says**, as
       the one action that deletes files.
    6. **The analyst sees more**: per-subfolder counts and a subfolder filter; label counts
       and detection counts by class; a `get_image` tool with everything about one image; how
       many images were upscaled, cropped or resized (`processing_history`); captions by the
       model that wrote them (`captioned_by`); frames per source video; and generated against
       other images, from what is already stored (`generation_metadata`, the ComfyUI
       synthetic stamp, the `ai_artifacts` flag), worded as "at least N generated", since
       missing metadata is no proof an image is real. Prompts are dataset text and go behind
       a privacy category. Content balance, grouping images by their stored embeddings, is
       its own later step.
    7. **The analyst does more**: caption edits (find and replace, a trigger word added or
       removed, tag synonyms merged); proposals to set the goal, target resolution and
       default licence, and to dismiss a finding; and an upscale action for
       `low_resolution`. "Look for X" ranks images first by a CLIP text search over the
       stored `clip_embedding`, so the vision model checks only the best matches; CLIP
       narrows and never decides, since phase 5 found it weak on a single detail.
    8. **Caption edits get an Undo like the label action's.** The action records each
       image's caption before and the `caption_hash` of the caption it wrote. Undo puts the
       old caption back only where the hash still matches, and reports the rest as edited
       since, by the user or any job. The hash answers whether the caption is still the
       analyst's, which `captioned_by` cannot, since not every edit path sets it; the caption
       check reads staleness the same way.
    9. **These land on `feat/analyst` before the final PR.** M12 is not merged until they
       are done, rather than shipping as it is with them as a milestone of their own.

    Rejected: keeping only the newest N analyst snapshots automatically; a snapshot before
    the label action.
