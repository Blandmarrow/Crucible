# Decision 21: amendments for the follow-up batches

**Status: living.**

*Index: [decisions.md](../decisions.md). The record: [21-dataset-analyst.md](21-dataset-analyst.md). Phases 3 to 5: [21-dataset-analyst-phases.md](21-dataset-analyst-phases.md).*

These are decision 21's amendments for the follow-up batches of M12: the review of 2026-12-10 that set them (rulings 1 to 9), and the design of each batch about what the chat sees (A, B and C; later F and H), moved word for word out of [21-dataset-analyst.md](21-dataset-analyst.md) on 2026-12-11 when that record outgrew its word budget. The "ruling N" numbers are the ones the code, tests and docs cite, and they have not changed. The batches about what the chat does, actions (D, then E and G), are in [21-dataset-analyst-followup-actions.md](21-dataset-analyst-followup-actions.md).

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
