# Analyst Suggestions: Notes, Settings and Actions

Besides answering, the [analyst chat](analyst-chat.md) can propose changes: edits to the
dataset's notes, a new goal, target resolution, caption token limit or default licence, a finding to dismiss,
and actions on a health finding, such as scoring or captioning the images it names. Each proposal shows under the reply as a card, and nothing changes until you
accept or confirm it. How the chat itself works, what it is sent and which model to use is
in [Analyst Chat](analyst-chat.md). The notes and findings themselves are on the Health page,
in [Dataset Analyst: Health and Notes](analyst.md).

## Suggested notes

When you and the analyst agree on something worth keeping, it can suggest changes to the
notes: a decision to record, an open item to add, a preference to reword, or a note to
remove. Each suggestion shows under the reply as a card, with the old text struck out and the
new text below it.

**Nothing changes until you accept.** **Accept** applies one suggestion, **Reject** sets it
aside, and **Undo** reverses either: an added note is removed again, a changed one is put
back, a removed one returns. A note you have edited by hand since is not undone over your
edit: the card says so and offers no **Undo**. A suggestion about a note you have since removed or reworded shows as out of date,
since accepting it would change something you have not seen. A suggestion to remove a note
that dismisses a health finding says that removing it brings the finding back.

If the analyst agrees to something but suggests no notes, **Ask it to note this**, under the
latest reply, asks it to write them. Deleting a chat keeps the notes it added.

## Suggested settings and dismissals

When you agree on them, the analyst can also suggest:

- **a goal** for the dataset, or a new one;
- **a target resolution**, the short side the health report checks images against;
- **a caption token limit**, how many caption tokens your model reads, such as 512 for a
  Flux dataset. Long captions are then judged against it instead of CLIP's 77, in the health
  report, the caption editor and the Stats page;
- **a default licence**, from Crucible's licence list. The card says how many images use the
  default, counted when it was suggested. Changing the default changes their licence too, in
  the gallery, the Stats page and the next export's credits;
- **dismissing a finding**, with the reason it is fine. It works like
  [dismissing it yourself](analyst.md#dismissing-a-finding): the reason becomes a note, and
  the finding comes back if its count more than doubles. To keep it dismissed for good,
  restore it on the Health page and dismiss it again with **Keep it dismissed even if it gets worse** ticked. A finding
  that came back can be dismissed again: the card shows the old reason it replaces.

These cards work like suggested notes. A setting shows the old value struck out and the new
one below it, and nothing changes until you accept. **Undo** puts the old value back, or removes
the dismissal and brings back any earlier one it replaced. A value you have changed by hand
since the reply was written is never overwritten, and the card shows as out of date. Once
you change an accepted value or dismissal by hand, its card says so and offers no **Undo**;
put the value back and the **Undo** returns.

The analyst is offered these only for what its chat is shown, and suggests nothing else. It needs **Name and goal** in
[What gets sent](analyst-context.md#what-gets-sent) to suggest a goal, and **Numbers** to
suggest the rest. A custom licence's text is never sent: the analyst is told
only that the dataset has one.

## Suggested actions

The analyst can also suggest an action, for a finding or for images it names. Each
suggestion shows under the reply as a card, such as "Score 40 images with no technical
score". Actions are offered only while **Numbers** is on under
[What gets sent](analyst-context.md#what-gets-sent): with it off the analyst is not shown
the findings, and suggests no action at all. These are the actions it can suggest:

- **Score** the images that have no technical or aesthetic score, or whose scores are out of
  date because the images were edited since.
- **Move to rejects** the images a quality flag found: blurry, noisy, flat, watermarked, NSFW
  or with AI artifacts. Each goes into a `rejects` folder that keeps its own folder inside
  (an image in `portraits` goes to `rejects/portraits`), and is flagged as a reject, so an
  export and the folder's kept count leave it out, as they do the rejects of an
  [automated run](comfyui.md). No file is moved or deleted. The health report stops counting
  images in a `rejects` folder, so the finding goes once they are filed.
- **Delete duplicates**, keeping one image in each duplicate group. The card asks which one:
  **Keep best** keeps the highest aesthetic score, and skips a group with nothing scored or
  scored by two different models; **Keep first** keeps the image the scan saw first. These
  are the two buttons described in [Duplicate Resolution](duplicates.md). The files are deleted, and the
  snapshot keeps them.
- **Caption** the images that have no caption. It uses the setup you last used on the
  [Captioning page](captioning.md): its style, prompt and clean-up options. It never
  overwrites a caption, never renames a file, and runs only the first step of a multi-step
  setup. If you have never used the Captioning page, the caption job's defaults apply. The
  Captioning defaults in Settings are not used here: they are kept in your browser.
- **Check captions** against their images: the ones never checked, and the ones whose
  caption or pixels changed since. It runs the [caption check](analyst.md#checking-captions-against-images)
  from the Captioning page, and is suggested only once the dataset has been checked at
  least once. Answers already up to date are kept.
- **Upscale** images below the dataset's target resolution, or ones the analyst names by
  filter or by number. The card asks which upscale model to use, from the folder the
  [Upscaling page](editing.md#upscaling) reads, and says how many images would still be short
  of the target with each. **Replace the images** is picked; **Add upscaled copies** keeps
  the originals, so the finding stays. Each result is shrunk so its short side is the
  dataset's target resolution (1024 px if the dataset sets none), never more. If snapshots
  before actions are turned off, a card that would replace images asks you each time:
  **Snapshot, then upscale** or **Upscale without a snapshot**. With versioning off, only the
  second is offered, and the card warns that the originals cannot be recovered.
- **Look for** something in the images: the analyst writes a short phrase, such as *a red
  cape*, and sometimes what not to count, and names a filter it counted, images it showed
  you, or every image. It is the gallery's [Look for](look-for.md), started from the chat: the
  card asks which vision model to use, from the ones that passed the logprobs check, and
  for more than 25 images whether to try 25 first. Nothing about the images changes, so it
  takes no snapshot. Once it runs, the card shows how many said yes, with **Open in
  gallery** and **Run the rest**. The analyst then sees the matches as a filter it can
  suggest a label for.
- **Add a label** to images, or **remove a label** from them. The analyst can name a
  finding's images, a filter it counted, images it showed you by the numbers on their
  chips, or every image in the dataset. Adding a label no label has yet creates it, and the card says so: labels are shared
  by all your datasets. Removing a label acts only on the images that have it. These are
  offered only while **Tags** is on under **What gets sent**, since a label name is a tag.
  They run as soon as you confirm, without a snapshot: once one has run, **Undo** on its
  card takes the label off the images it added it to, or puts it back on the ones it took
  it from, and deletes a label it created if nothing else uses it. A label you changed by
  hand since is left as you left it.
- **Replace text in captions**, or delete it. The analyst names the text to find and what
  to put instead, and which images: a finding's, a filter it counted, images it showed you,
  or **every image** in the dataset. It matches whole words only, and case matters, so
  replacing "cat" leaves "category" and "Cat" alone; a deletion also tidies the commas it
  leaves. The card counts only the captions that would change, and shows up to three of
  them before and after. This is offered only while **Captions** is on under **What gets
  sent**. It runs as soon as you confirm, without a snapshot: once it has run, **Undo** on
  its card puts back every caption nobody has edited since, and says how many it left as
  they are.
- **Add or remove a trigger word.** Adding puts the word first in each caption, and moves it
  to the front of a tag-style caption that has it further back, rather than adding it
  twice. Images with no caption are skipped, so the Health page still counts them as
  uncaptioned. Removing takes the word out wherever it stands. Both need **Captions** on.
- **Merge one tag into another**, such as "blond hair" into "blonde hair": each tag-style
  caption with the first tag gets the second instead, never twice. Captions written as
  sentences are left alone, and the card says how many mention the tag. This needs **Tags**
  on.

  Like replacing text, these run as soon as you confirm, and **Undo** on the card puts back
  every caption nobody has edited since.

**Nothing runs until you confirm.** The card shows:

- how many images it would act on now, with small pictures of them, and **Show images** to
  see them (for images the analyst named by number, **Show all**);
- for a caption edit, a few captions before and after, with the change marked;
- which checks it runs (each loads a model). A technical score also re-checks duplicates
  across the whole dataset;
- a choice, when one is needed. An aesthetic score asks which model to use. For
  out-of-date scores it starts on the model most of those images used before. Deleting
  duplicates asks which image each group keeps, and says how many each choice deletes.
  Captioning asks which model to use, and starts on the one saved on the Captioning page.
  It lists the local models, the WD14 taggers, the Ollama models if Ollama is running, and
  each provider at its default model. Under the model, the card says which style it will
  use, and warns you when a provider sends your images off this computer or charges for
  each image. Checking captions asks which model to use too. It lists only providers with
  **Send images** on, at the models that passed **Check logprobs**, and starts on the model
  most of the dataset's answers came from, so new answers compare with old ones; failing
  that, on the recommended one. Under the model, the card marks the recommended one and
  gives the same warnings;
- what it does, and anything to check first: where rejects go, groups that are frames of one
  video (a held shot can look alike without being a duplicate), or images edited since the
  duplicates were found;
- why it cannot run now, if it cannot: versioning is off, the dataset is busy, the images
  have changed, or a duplicate group has lost the image the scan kept (score the technical
  check again to find the groups afresh).

**An action takes a snapshot first**, so versioning must be on
([Settings → Versioning](settings.md#versioning)). You can turn this off with **Take a
snapshot before each action** in [Settings → Analyst](llm-providers.md#analyst): actions then
run without one, and work with versioning off. Deleting duplicates always takes one. The card
says before you confirm whether a snapshot will be taken, and if the setting changes after the
card was shown, Confirm is refused until you check it again.

**Confirm** takes the snapshot, if there is one, and then does the work:

- For a score, a caption or a caption check, it starts that job, and the card follows it. If a
  caption job or a check finishes with some images failed (a provider that is down fails them
  all), the card says how many. A finished check also says how many captions may not match,
  for example "3 of 40 captions may not match".
- If some duplicate files are in use and cannot be deleted, they are kept and the card says
  how many.
- If you stop the action's job from the top bar before it has changed anything, nothing is
  done: no file is deleted and no job is started, and the card says so. A snapshot it had
  already taken is kept.
- When it is done, the card names the snapshot and links to the Versions page, which opens
  beside the chat. To undo an action, restore that snapshot there
  ([Versioning](versioning.md)); the chat has no undo of its own. The snapshot shows on the
  Versions page as **Analyst action**. An action run without a snapshot says so on its card,
  and has nothing to restore.

If the images changed since the card was shown, Confirm is refused and the card shows the
new count; check them and confirm again. A suggestion whose finding has gone since (fixed,
dismissed, or no longer found) shows as out of date. **Reject** sets a suggestion aside, and
**Undo** brings a rejected one back. A suggestion on an older reply can still be confirmed,
since the count is checked again first.

A score, a caption or a caption check cannot be confirmed twice for the same finding at
once. While the first one's job is waiting or running, the second card says so and Confirm
stays off, so the same images are never captioned, and paid for, twice. Confirm it once
that job has finished, if anything is still left to do.
