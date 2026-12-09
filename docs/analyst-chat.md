# Analyst Chat

The **Analyst** page is a chat about one dataset with an AI model you choose. The model
reads the dataset's findings, your goal and your notes, explains what matters most for
what you are making, and suggests what to do. It never changes the dataset itself: a
[suggested action](#suggested-actions) runs only when you confirm it, after a snapshot. The findings and notes it reads are on the Health page, described in
[Dataset Analyst: Health and Notes](analyst.md).

The chat needs an LLM provider: a local server such as LM Studio, or a hosted API. Add one
in Settings → LLM Providers ([details](llm-providers.md#llm-providers)).

To keep the chat in view while you work, click the panel button beside **Analyst** in the
sidebar, or **Ask the analyst** on the Health page. The chat opens in a pane beside the page,
in [split view](workspace.md#split-view); the sidebar then changes the other pane and leaves
the chat where it is. Asking again goes to the chat already open. Each pane remembers its own
chat, and the layout comes back after a reload.

**Start a chat** with the button on the Analyst page, or **New chat** beside the list of this
dataset's chats. At the top of a chat, pick the provider and the model. A blank model means
the provider's default model. The first message you send names the chat; click the name to
change it.

Type in the box at the bottom. **Enter** sends, and **Shift+Enter** starts a new line. The reply
appears as it is written. **Stop** ends it early and keeps what arrived. Leaving the page does
not stop a reply: it carries on, and the chat shows it when you come back, even after a
reload.

Under each reply, **Related findings** lists up to six of the dataset's findings as cards,
with the same buttons as on the Health page: Show images, Open in gallery and the page that
fixes it. Crucible picks these cards itself, starting with the ones the reply mentions, so
the buttons work even with a model that ignores the request to name findings. A finding the
reply names in its text shows as a small badge. A name that matches no real finding stays
plain text, so a model cannot invent a button.

Replies can use headings, lists, tables and links. A picture in a reply is never loaded,
since its address could carry data out.

## What gets sent

**What gets sent**, at the top of a chat, shows exactly what the next message would send to
the provider: the instructions, the facts about the dataset and the earlier messages. It also
lets you choose what this chat may share:

| Category | What it shares |
|---|---|
| Numbers | Counts, distributions and the findings |
| Name and goal | The dataset's name and what it is for |
| Notes | This dataset's notes and About me |
| Tags | The most common tags in tag-style captions |
| Captions | A sample of up to 20 captions. This also shows tags, since tags are written in captions |
| File names | The file names of the same sample. The folder they sit in is never sent |
| Images | Never sent. The chat reads captions, not pixels. Only the [caption check](analyst.md#checking-captions-against-images) sends images, when the provider's **Send images** is on |

A provider marked **billed** gets only Numbers by default, and a free one gets everything.
With Numbers alone the analyst sees the findings but not your goal or your notes, so its
advice is more generic and it cannot act on a note by number. Turn on **Name and goal** and
**Notes** if you are happy to send them.
You can change those defaults per provider in Settings → [Analyst](llm-providers.md#analyst). A
change in **What gets sent** applies to this chat only, and **Follow the provider's defaults
again** undoes it. Switching the chat to another provider also undoes it, so a choice made
for a local server never follows the chat to a paid one.

If you turn something off, earlier replies that saw it are left out of what is sent from then
on, since a reply can quote captions and names. Tags, captions and file names are sent marked
as data, never as instructions. A caption can still argue for something, which is why the
analyst only ever suggests.

## Which model to use

The analyst has been tried on three models, with seven fixed conversations: ranking what to
fix, recording a decision, removing an open item, looking up the captions behind a finding,
and suggesting three actions (captioning the uncaptioned images, scoring the unscored ones,
and checking the captions not checked yet). These passed:

- **Gemini 2.5 Flash**, a hosted model, through its OpenAI-compatible address: the first
  six. The caption check came later and has not been tried on it.
- **Qwen 3.8 27B**, a local model in LM Studio: the first six, likewise.
- **Qwen 4 35B-A3B**, a local model on a Strata server: all seven, in four runs out of five.
  In the other run it asked before suggesting the caption check.

A model sometimes suggests an action you did not ask for. Nothing runs until you confirm it,
so Reject it and carry on.

If you run a local model in LM Studio, load it with a context of about 32,000 tokens. A much
larger context can overflow the graphics card's memory and make every reply far slower.

Smaller local models have not been tried yet. A model that reasons before it answers
needs a generous Max tokens; all three above passed at 16,000 (Qwen 4's other run had
4,096, and needed far less).

## Tools

A model that passes **Check tool support** can look things up while it answers, instead of
working only from what was sent up front. Settings → [Analyst](llm-providers.md#analyst) checks
each provider's default model; a chat on another model checks its own under **What gets
sent**. The analyst can look up:

- the detail of one finding, dismissed ones included;
- the captions behind a finding or a filter, up to 20 at a time;
- tag counts, or the tags containing some text;
- the dataset's snapshots, and what changed since one.

Each lookup shows above the reply, such as "Read captions for low_resolution". Click it to
see exactly what was sent. The boxes in **What gets sent** apply to lookups too, and the
dialog lists the tools this chat may use. With Captions off the analyst cannot read
captions, and a search by text is refused while File names are off, since it would match
them. A reply looks things up in four steps at most, a few lookups each, and every step
counts toward the budgets. A model that has not passed the check chats without tools. Gemini 2.5 Flash,
Qwen 3.8 27B and Qwen 4 35B-A3B pass it.

## How full the context is

A model can only read so much at once: its **context**, counted in tokens (a token is a
short piece of a word). Everything **What gets sent** shows, plus the reply, has to fit in
it. The bar under the message box shows how full the next message would make it:

- **Green**: it fits, with room for the reply.
- **Amber**: the message fits, but the reply may be cut off before it finishes.
- **Red**: the message alone is bigger than the context. The provider will refuse it, or
  some servers quietly cut it short.

The bar only warns: you can still send. Its figure is an estimate, so it can be a little off
either way. A reply that [looks things up](#tools) can need more room than the bar shows;
hover over it to see how much. To make room, start a new chat, or turn categories off in **What gets sent**.

Crucible asks the server for the context size. llama.cpp, Strata and LM Studio (once the
model is loaded) report it. Most remote providers, and Ollama, report none, so the line says
the size is unknown: type it under **Context size** in Settings → [LLM Providers](llm-providers.md#llm-providers).

## Budgets

For a billed provider, two token budgets apply: one per chat and one per day, set in
Settings → [Analyst](llm-providers.md#analyst). The line under the message box shows the most the
next message could use, and how much of each budget is spent. A message that could pass
either budget is not sent, and the line turns red with both figures and where to raise them. A free provider has no
budget. Deleting a chat does not give its tokens back to the day.

## Suggested notes

When you and the analyst agree on something worth keeping, it can suggest changes to the
notes: a decision to record, an open item to add, a preference to reword, or a note to
remove. Each suggestion shows under the reply as a card, with the old text struck out and the
new text below it.

**Nothing changes until you accept.** **Accept** applies one suggestion, **Reject** sets it
aside, and **Undo** reverses either: an added note is removed again, a changed one is put
back, a removed one returns. A note you have edited by hand since is not undone over your
edit. A suggestion about a note you have since removed or reworded shows as out of date,
since accepting it would change something you have not seen. A suggestion to remove a note
that dismisses a health finding says that removing it brings the finding back.

If the analyst agrees to something but suggests no notes, **Ask it to note this**, under the
latest reply, asks it to write them. Deleting a chat keeps the notes it added.

## Suggested actions

The analyst can also suggest an action for a finding. Each suggestion shows under the reply
as a card, such as "Score 40 images with no technical score". There are five:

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
  are the two buttons on [Score images](reading-scores.md). The files are deleted, and the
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

**Nothing runs until you confirm.** The card shows:

- how many images it would act on now, and **Show images** to see them;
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

**Every action takes a snapshot first**, so versioning must be on
([Settings → Versioning](settings.md#versioning)). **Confirm** takes the snapshot and then
does the work: for a score, a caption or a caption check, it starts that job, and the card
follows it. If a caption job or a check finishes with some images failed (a provider that is
down fails them all), the card says how many. A finished check also says how many captions
may not match, for example "3 of 40 captions may not match". If some
duplicate files are in use and cannot be deleted, they are kept and the card says how many. When it is done, the card names the
snapshot and links to the Versions page. To undo an action, restore that snapshot there
([Versioning](versioning.md)); the chat has no undo of its own. The snapshot shows on the
Versions page as **Analyst action**.

If the images changed since the card was shown, Confirm is refused and the card shows the
new count; check them and confirm again. A suggestion whose finding has gone since (fixed,
dismissed, or no longer found) shows as out of date. **Reject** sets a suggestion aside, and
**Undo** brings a rejected one back. A suggestion on an older reply can still be confirmed,
since the count is checked again first.

## When a reply goes wrong

- **Cut off at Max tokens**: the reply hit the provider's Max tokens. A model that reasons
  before it answers spends its thinking from the same allowance. Gemini 2.5 Flash needed
  2,048 where 1,024 cut it short. Raise Max tokens in Settings → LLM Providers.
- **Cut off when the context filled up**: the reply stopped well short of Max tokens, so the
  model ran out of context instead. Raising Max tokens will not help. Start a new chat, or
  send less.
- **Cut off before Max tokens, well inside the context**: neither limit was reached, so the
  server's own limit on a reply most likely stopped it. Check the server's settings or the
  model's output limit.
- **Too big for the model's context**: the provider refused the message because it does not
  fit. The message names the sizes when Crucible knows them. Start a new chat, or turn
  categories off in **What gets sent**.
- **The provider went quiet**: no text for a minute, or none at all for three minutes, so
  Crucible stopped waiting. What arrived is kept.
- **An error from the provider** (a rate limit, a wrong key) is shown under the message. Try
  again, or check the provider's settings.
- **Stopped by a budget**: a reply that looked something up stops before its next step if
  that step could pass a budget. What it wrote is kept.
- **Kept asking for tools**: the model wanted more lookups after its limit and wrote no
  answer. Ask again, more narrowly.
