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
  - **2026-11-19, 2026-12-05 to 06 and 2026-12-06 to 08, by the user: phases 3 to 5** (tool calls, actions, the caption check) are in [21-dataset-analyst-phases.md](21-dataset-analyst-phases.md).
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
  - **2026-12-10, by the user: batch C, proposals for settings and dismissals.** The
    design the user approved for ruling 7's proposals, built in follow-up batch C (record:
    `docs/dev/analyst/proposals.md` § Settings and dismissals):
    1. **One block, two verbs.** `set` (the goal, target resolution or default licence) and
       `dismiss` (a finding, with a reason) go in the existing `crucible-notes` block, since
       a small model learns one format more easily than two, and a dismissal is already a
       note.
    2. **Strict values.** A resolution in the dataset form's range; a goal no longer than
       its cap, dropped rather than cut; a licence from the vocabulary only, never free
       text; a dismissal needs a reason. No proposal clears a field.
    3. **A model proposes only what its context showed it.** The goal needs the identity
       category; the rest need numbers, and a dismissal names a finding the reply's context
       listed that is still active. The default licence joins the numbers section for this;
       a custom licence is stated only as "a custom licence", never its text.
    4. **Accept checks the value the reply saw, and undo checks the value accept wrote**, as
       note proposals do: a value changed by hand since is never overwritten. Undoing a
       dismissal restores the one it replaced, which only a resurfaced finding has.
    5. **A proposed dismissal is never permanent**; the user makes it permanent by hand.
    6. **The licence card shows its reach**: the images using the default, counted when the
       reply was stored, as an action counts its images.
  - **2026-12-10, by the user: batch A, the history sized to the context window.** The
    design the user approved, built in follow-up batch A (record:
    `docs/dev/analyst/chat.md` § Sizing to the window):
    1. **Plan for 85% of the window**, since the estimate is characters ÷ 4 and runs low
       on tag-style text.
    2. **History and the tool turn split the room evenly** once the system prompt, context
       and Max tokens are taken, and one tool result is a quarter of the turn: the fixed
       sizes' own proportions, so there are no new ratios to tune.
    3. **The newest five messages always go** (the new question and the two exchanges
       before it), whatever the window. Sizing never refuses a send. A round of tool calls
       shares what the turn has left, so it cannot carry the turn far past its cap.
    4. **A billed provider is capped by one setting** in Settings → Analyst (24,000
       characters by default), one for all billed providers, since billing is per token
       and one figure is easier to reason about. A free provider is capped by a ceiling
       the trials pick (96,000 until they do), not a setting.
    5. **An unknown window keeps the fixed sizes for a free provider**, 24,000 for history
       and the tool turn. A billed one takes the setting, since most remote APIs report no
       window and the setting would otherwise do nothing for them.
    6. **The preview and the send detect the window before building and size alike**; the
       manifest records what a send used, so a window that changed between the two leaves
       the record true.
  - **2026-12-11, by the user: batch B, the read tools.** The design the user approved for
    ruling 6, built in follow-up batch B in three PRs (records:
    `docs/dev/analyst/refs.md`, `docs/dev/analyst/tool-registry.md`):
    1. **Images and filters get numbers per chat, not per reply.** A tool numbers what it
       shows, `[[image:N]]` and `[[filter:N]]`, and the reply cites them as it cites
       findings. History carries a reply's text but never its tool results, so a number
       must keep its meaning for the whole chat; D's label action and F's `view_images`
       name images by the same numbers. Only a number the chat gave out resolves, and no
       foreign key ties it to the image, so a restore that brings an image back under its
       old id revives its number.
    2. **`get_image` reads one image in full** under Numbers alone, each detail in its own
       category. **`count_images`** numbers a filter and the reply shows it as a chip that
       opens the gallery, in Crucible's words, never the model's.
    3. **`sample_captions` pages** through a fixed shuffle inside each caption-length band,
       so pages never repeat and each still spans short and long captions.
    4. **Subfolder, label and detection-class filters**, gated like `search`: a subfolder
       needs File names, a label or class needs Tags, since a match count can find text
       one guess at a time.
    5. **One `breakdown(by=…)` tool** for the small views (subfolders, labels, detection
       classes, edits, captioning models, frames per video, generated images) rather than
       seven, since small models handle fewer tools better.
    6. **Categories:** subfolder names go under File names, as part of a path; label and
       detection class names under Tags; generation prompts get a new **Prompts** category,
       which follows Captions in a set saved before it. Rejected: a category each for
       subfolders and labels, which would double the sentinel test for little gain.
    7. **"At least N generated"** counts generation metadata and the ComfyUI synthetic
       stamp only. The `has_ai_artifacts` flag is a scorer's guess, reported on its own
       line, and the result says that no sign is not proof an image is real. This narrows
       ruling 6's wording of 2026-12-10, which listed all three signals together.
       **Corrected the same day, in B3's review:** `has_ai_artifacts` marks a captioner's
       leftovers in the caption text, not anything about the image, so it is not reported
       at all, and the result says why. The metadata counted is a generator's own (an
       A1111 block, a ComfyUI workflow, or a prompt), not any file comment. Both ruling 6
       and this item had read the flag as an image signal.
    8. **Tools only, plus one line in the context** naming how many subfolders, labels,
       detections, video frames and generated images there are, so a model knows when a
       breakdown is worth calling. No new context sections.
  - **2026-12-11, by the user: batch D, the action framework and labels.** The design the
    user approved for rulings 2, 3, 5 and 7 of 2026-12-10, to be built in follow-up batch D
    in four PRs (the boxes are in `docs/dev/roadmap.md` under M12):
    1. **The snapshot setting is pinned at Confirm**, in the job's config, so a setting
       flipped while the job waits changes nothing, and the card says before Confirm
       whether a snapshot will be taken. `delete_duplicate_copies` snapshots whatever it
       says, as ruling 5 has it.
    2. **A line names a finding, a filter number or image numbers** (`filter:3`,
       `images:4,7,12`, at most 100 numbers), only numbers the chat gave out. Each action
       declares the scopes it takes: in D only the label and upscale actions take the new
       two, then E's caption edits. A filter or image scope pins exactly which images it
       covers, as the file actions do.
    3. **Two label actions**, `add_label "name"` and `remove_label "name"`, offered only
       while the chat's Tags category is on. Adding an unknown name creates the label,
       and the card says it is shared by all datasets. They **run at Confirm, with no job**:
       labelling takes milliseconds, and the queue's one worker would keep it behind any
       long caption or score job. The busy-dataset guard still holds.
    4. **A table records what an action changed**, for the label Undo of ruling 3 and E's
       caption Undo of ruling 8. An action that takes a snapshot keeps the snapshot as its
       undo.
    5. **Every pending card shows thumbnails** of its images, with "Show all".
    6. **The upscale action** takes `low_resolution`, the model as a card choice, Replace
       pre-selected with Copy offered (copies leave the finding standing), and shrinks the
       result so its short side lands at the dataset's target, not at the model's full
       scale.
    7. **An in-place upscale asks** when the setting is off: two buttons, "Snapshot, then
       upscale" and "Upscale without a snapshot", neither a default. With versioning off,
       only the second, with a warning that the originals cannot be recovered. With the
       setting on, it snapshots as any action does.
    8. **The `muse-glimmer-30b` yes/no bug is fixed without a reproduction**: the model is
       deleted, so the fix is built from the recorded reply and checked by unit tests only.

    Built with them (D1 to D4, PRs #238 to #240 and D4's): the upscale works only on images
    below the target, whatever the scope, and never ends smaller than it began, from the
    Opus review of PR #240. D4's trials ran the label and upscale conversations four times
    each on Qwen 4 and Gemma 4 12B, and a live check in the app confirmed, undid and
    upscaled for real; four prompt lines came from them: filter and image scopes only when
    tools are offered, "an action is not a tool", `count_images` named for a label's
    images, and earlier replies' numbers still holding. A fifth, telling the model not to ask first, was tried with the user's go and
    dropped, since it cost Qwen 4 seven passes (`docs/dev/analyst/trials.md` § Batch D,
    four runs each).

    Rejected: a forced snapshot before an in-place upscale, which the user turned down
    because it would fill the Versions page; filter and image scopes for the five earlier
    actions in D, since `move_to_rejects` and the duplicate delete depend on their finding;
    a per-image undo record for actions that snapshot, which would copy what versioning
    already does.
