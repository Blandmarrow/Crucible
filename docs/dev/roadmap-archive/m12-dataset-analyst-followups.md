# M12 — Dataset analyst: the follow-up batches

**Status: archive (landed 2026-12-16).** *The second half of the record for the M12 line in
the [roadmap](../roadmap.md#landed); the first is
[m12-dataset-analyst.md](m12-dataset-analyst.md).* The eight follow-up batches, A to H, that
the review of 2026-12-10 added to M12 before it could go to `main` (the user's ruling of
that day), built in PRs #228 to #268 into `feat/analyst` between 2026-12-10 and 2026-12-16.

The box as it stood in the roadmap's M12 section when that was archived, word for word.

## The box

- [x] Follow-ups from the review of 2026-12-10 of what the chat sees and does (rulings:
  decision 21's amendment "images, labels, looking for a detail, and the action snapshot"),
  in eight batches. None is designed yet. A and C depend on nothing; then two chains,
  B → D → E and B → F → G; H last. They land on `feat/analyst` before the final PR, by the
  user's ruling of 2026-12-10: M12 is not merged until they are done.
  - [x] A, context sizing: history and tool results sized to the context window, a billed
    cap in Settings → Analyst (record: `docs/dev/analyst/chat-history.md` § Sizing to the window;
    rulings in decision 21's batch A amendment): PR #229 into `feat/analyst`, 2026-12-10.
    The recall trial ran on 2026-12-11 on two local models and kept the ceiling at 96,000
    (record: `docs/dev/analyst/trials.md` § History recall).
  - [x] B, the read tools (ruling 6). First, image numbers the server resolves, as it does
    note numbers, which the label action, `get_image` and `view_images` all name images by.
    Then `get_image`; a tool that returns a filter's count as a gallery link chip, so the app
    finds and the model picks the filter; paging on `sample_captions`, whose same filter now
    always returns the same 20; subfolder, label and detection filters; and the small views:
    subfolder, label and detection counts, edit history, captions by model, frames per video,
    and generated images from the metadata already stored, with prompts behind a privacy
    category. Designed with the user on 2026-12-11 (rulings: decision 21's batch B
    amendment), in three PRs:
    - [x] B1, image and filter numbers per chat, `get_image`, `count_images`, the chips and
      the Prompts category (record: `docs/dev/analyst/refs.md`): PR #230 into
      `feat/analyst`, 2026-12-11.
    - [x] B2, subfolder, label and detection-class filters, their privacy gate and the
      gallery link, `sample_captions` paging (record: `docs/dev/analyst/tool-registry.md`,
      `docs/dev/gallery/state.md`): PR #231 into `feat/analyst`, 2026-12-11.
    - [x] B3, `breakdown`, the context line and the trials (record:
      `docs/dev/analyst/tool-registry.md`, `trials.md`): PR #232 into `feat/analyst`,
      2026-12-11. Live-checked in the app (`docs/dev/analyst/refs.md` § The live check),
      and the trials run on Qwen 4 and Gemma 4 12B on 2026-12-11.
  - [x] C, proposals (ruling 7): set the goal, target resolution and default licence, and
    dismiss a finding, on the note proposals' machinery rather than actions (record:
    `docs/dev/analyst/proposals.md` § Settings and dismissals; rulings in decision 21's
    batch C amendment): PR #228 into `feat/analyst`, 2026-12-10. Live-checked on Qwen 4,
    2026-12-11 (`docs/dev/analyst/proposals.md` § The live check).
  - [x] D, the action framework and labels, after B: the snapshot setting (ruling 5); a
    filter or image scope for an action; a per-action Undo; the label action, which creates,
    applies and removes, with no snapshot (rulings 2 and 3); and an upscale action for
    `low_resolution` (ruling 7). Designed with the user on 2026-12-11 (rulings: decision
    21's batch D amendment), in four PRs:
    - [x] D1, the snapshot setting in Settings → Analyst, pinned at Confirm, and the card
      saying whether a snapshot will be taken (record: `docs/dev/analyst/actions.md` § The
      snapshot setting): PR #238 into `feat/analyst`, 2026-12-11.
    - [x] D2, filter and image scopes, `add_label` and `remove_label` run at Confirm, the
      change-record table and their Undo, and thumbnails on every pending card (record:
      `docs/dev/analyst/actions.md` § Scopes, `action-kinds.md` § `add_label` and
      `remove_label`): PR #239 into `feat/analyst`, 2026-12-11.
    - [x] D3, the upscale action, shrinking to the target short side, with the two buttons
      when it replaces images and the setting is off (record: `docs/dev/analyst/action-image-jobs.md`
      § `upscale`): PR #240 into `feat/analyst`, 2026-12-11.
    - [x] D4, the trials with label and upscale conversations on local models, a live check
      in the app, four prompt lines and the doc audit (record: `docs/dev/analyst/trial-runs-m12.md`
      § Batch D, four runs each): PR #242 into `feat/analyst`, 2026-12-11.
  - [x] E, caption edits, after D (rulings 7 and 8): find and replace, a trigger word, tag
    synonyms, on D's scope, with an Undo that skips a caption edited since. Designed with the
    user on 2026-12-11 (rulings: decision 21's batch E amendment, in
    `docs/dev/decisions/21-dataset-analyst-followup-actions.md`), in four PRs:
    - [x] E0, the doc splits E appends to (`trials.md`, decision 21, `docs/analyst-chat.md`)
      and the batch E amendment (record: `docs/dev/roadmap-archive/splits-executed.md`): PR
      #243 into `feat/analyst`, 2026-12-11.
    - [x] E1, a second quoted argument and the `all` scope, `replace_text`, the shared
      caption-edit core, Undo by caption hash, the card's before and after examples, and
      "Whole words only" on the Bulk Edit page (record: `docs/dev/analyst/caption-edits.md`):
      PR #244 into `feat/analyst`, 2026-12-11.
    - [x] E2, `add_trigger_word`, `remove_trigger_word` and `merge_tags`, with an e2e journey
      (record: `docs/dev/analyst/caption-edits.md`): PR #245 into `feat/analyst`, 2026-12-12.
    - [x] E3, the trials on Qwen 4 and Gemma 4 12B, a live check, prompt lines and the doc
      audit, with `all` for the label actions too (record: `docs/dev/analyst/trial-runs-m12.md`
      § Batch E, four runs each; `docs/dev/analyst/caption-edits.md` § The live check): PR
      #246 into `feat/analyst`, 2026-12-12.
  - [x] F, images in the chat, after B (ruling 1): the Images category unlocked, a
    per-model vision check, `view_images`, attaching from the gallery and the detail page,
    and an image sent once rather than with every turn's history. Designed with the user on
    2026-12-12 (rulings: decision 21's batch F amendment, in
    `docs/dev/decisions/21-dataset-analyst-followups.md`), in five PRs:
    - [x] F0, the batch F amendment and the split of `splits-executed.md`, queued since
      batch E (record: `docs/dev/roadmap-archive/splits-executed.md`): PR #247 into
      `feat/analyst`, 2026-12-12.
    - [x] F1, the vision check and its button, the Images category behind its four gates,
      and the image payload (record: `docs/dev/analyst/images.md`): PR #248 into
      `feat/analyst`, 2026-12-12. Live-checked on Gemini 2.5 Flash; a local model not yet.
    - [x] F2, attachments: numbers per chat, the send-once rule, the chips, "Ask the
      analyst" in the gallery's selection bar and on the image detail page, and thumbnails
      in "What gets sent" (record: `docs/dev/analyst/images-chat.md` § Attachments): PR #249 into
      `feat/analyst`, 2026-12-12. Live-checked on Gemini 2.5 Flash.
    - [x] F3, `view_images`, its images in a user message after the tool results, and
      thumbnails in a tool call's details (record: `docs/dev/analyst/images-chat.md`
      § view_images): PR #250 into `feat/analyst`, 2026-12-12.
    - [x] F4, a drop onto the chat, the trials on Qwen 4, Gemma 4 12B and Gemini 2.5 Flash,
      a live check and the doc audit (record: `docs/dev/gallery/drag-gestures.md` § Dropping
      cards onto the analyst chat; `docs/dev/analyst/trial-runs-m12.md` § Batch F, images):
      PR #251 into `feat/analyst`, 2026-12-12.
    - [x] After F4, Gemma 4 12B's darker colours found to be flat one-colour images only, the
      docs corrected, and the trial squares framed in grey; asking the vision check for the
      background's colour was built and dropped, PR #252 closed (record:
      `docs/dev/analyst/trial-runs-m12.md` § Batch F, images): PR #253 into `feat/analyst`,
      2026-12-12.
  - [x] G, "look for X", after D and F (rulings 4 and 7): a CLIP text search ranks the
    candidates, the vision yes/no job decides, and its matches become a label. Its design
    includes a measurement on real images of how well each model finds the detail asked
    for, as phase 5a measured before the caption check was built (the user's call of
    2026-12-12): the vision check is a gate, and an easy one. Measurement designed with
    the user on 2026-12-12 to 2026-12-14 (rulings: decision 21's batch G amendment, in
    `docs/dev/decisions/21-dataset-analyst-followup-actions.md`):
    - [x] G0, the batch G amendment and these boxes: PR #255 into `feat/analyst`,
      2026-12-14.
    - [x] G1, the measurement, with no app code (record:
      `docs/dev/analyst/look-for-measurement.md`), in two PRs, paused between them at the
      user's call of 2026-12-14:
      - [x] G1a, `backend/scripts/look_for.py` and its tests, the detail list, the CLIP
        ranking, Gemma 4 31B on every image of both sets, and Qwen 4's sample on `test2`:
        PR #256 into `feat/analyst`, 2026-12-14.
      - [x] G1b, Qwen 4's sample on Warcraft, three rounds of review (311 judgements),
        Qwen3.8-Flash-Next added, the report and the user's verdict (ruling 12): PR #257
        into `feat/analyst`, 2026-12-15.
    - [x] G2, the app, planned with the user on 2026-12-15 (rulings 13 to 19 of the batch G
      amendment; record: `docs/dev/analyst/look-for.md`), in four PRs:
      - [x] G2a, the backend: the run tables, the CLIP order, the `look_for` job on the
        caption check's per-image call, the routes, the gallery filter and the label route:
        PR #258 into `feat/analyst`, 2026-12-15.
      - [x] G2b, the gallery's "Look for…" dialog, its past runs and the filter chip, with
        the user docs and an e2e journey: PR #259 into `feat/analyst`, 2026-12-15.
      - [x] G2c, the chat action `look_for`, its card and what the model sees of a run: PR
        #261 into `feat/analyst`, 2026-12-15.
      - [x] G2d, the chat trials, a live check on Gemma 4 31B, the "not this" check on G1's
        glasses-glare images, and the doc audit: PR #262 into `feat/analyst`, 2026-12-15.
  - [x] H, content balance from the stored embeddings (ruling 6): the largest, and last. Designed
    with the user on 2026-12-16 (rulings: decision 21's batch H amendment, in
    `docs/dev/decisions/21-dataset-analyst-content-balance.md`): a measurement first, then a
    Content section on the Health page; recorded in PR #263 into `feat/analyst`, 2026-12-16.
    Its PRs, planned with the user on 2026-12-16 (H0 folded into H1a, at the user's call):
    - [x] H1, the measurement, with no app code (record:
      `docs/dev/analyst/content-measurement.md`), in two PRs:
      - [x] H1a, the roadmap boxes, `backend/scripts/content_groups.py` and its tests, the
        groupings of `test2` and Warcraft, the timing and the judging sheet: PR #264 into
        `feat/analyst`, 2026-12-16.
      - [x] H1b, the user's judging (the first sheet could not fail, so an odd-one-out
        test was added before it was judged), the report and the verdict: CLIP failed on
        `test2` (60% against 70%) and passed on Warcraft, and the user chose a smaller H
        (ruling 16): PR #265 into `feat/analyst`, 2026-12-16.
    - [x] H2, the app, smaller by ruling 16: the Health page's Content section and the
      gallery's Typical filter, with no findings and no chat view (record:
      `docs/dev/analyst/content-groups.md`). Planned with the user on 2026-12-16 (rulings
      17 to 20), in three PRs:
      - [x] H2a, the backend: `content_grouping.py` moved out of the harness, the three
        tables, `/content-groups` and the `content_group`/`content_typical` filter keys:
        PR #266 into `feat/analyst`, 2026-12-16.
      - [x] H2b, the Health page's Content section, the gallery chip and its Typical select,
        the user docs (`docs/content-groups.md`) and an e2e journey on seeded vectors: PR
        #267 into `feat/analyst`, 2026-12-16.
      - [x] H2c, a live check on a throwaway instance (`test2` reproduced H1 exactly; 9,247
        vectors in 0.72 s) and batch H's doc audit; M12's whole re-audit is the final PR's:
        PR #268 into `feat/analyst`, 2026-12-16.
