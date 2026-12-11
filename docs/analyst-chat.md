# Analyst Chat

The **Analyst** page is a chat about one dataset with an AI model you choose. The model
reads the dataset's findings, your goal and your notes, explains what matters most for
what you are making, and suggests what to do. It never changes the dataset itself: a
[suggested action](analyst-suggestions.md#suggested-actions) runs only when you confirm it, after a snapshot unless you turned that off. The findings and notes it reads are on the Health page, described in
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
change it. To delete a chat, open it and click the bin icon at the right of its header;
the chat's messages go for good, while the notes it led to stay.

Type in the box at the bottom. **Enter** sends, and **Shift+Enter** starts a new line. The reply
appears as it is written. **Stop** ends it early and keeps what arrived. Leaving the page does
not stop a reply: it carries on, and the chat shows it when you come back, even after a
reload.

Under each reply, **Related findings** lists up to six of the dataset's findings as cards,
with the same buttons as on the Health page: Show images, Open in gallery and the page that
fixes it. Here those pages open beside the chat, in the pane next to it or in a new one, so
the conversation stays in view. Crucible picks these cards itself, starting with the ones the reply mentions, so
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
| Numbers | Counts, distributions, the findings, the target resolution and the default licence (a custom licence only as "a custom licence"), and how many subfolders, labels, detections, video frames and generated images there are, without their names |
| Name and goal | The dataset's name and what it is for |
| Notes | This dataset's notes and About me |
| Tags | The most common tags in tag-style captions, and the labels and detected objects of an image the analyst looks at |
| Captions | A sample of up to 20 captions. This also shows tags, since tags are written in captions |
| File names | The file names of the same sample, and the file name and subfolder of an image the analyst looks at. A full folder path is never sent |
| Sources | Where images came from: source names and custom license text, only when the analyst looks up image sources or one image. Source links and attributions are never sent |
| Prompts | The generation prompts stored with an image, only when the analyst looks at that image |
| Images | Never sent. The chat reads captions, not pixels. Only the [caption check](analyst.md#checking-captions-against-images) sends images, when the provider's **Send images** is on |

A provider marked **billed** gets only Numbers by default, and a free one gets everything.
Sources and Prompts came later: a provider or chat whose boxes you had already changed
starts with Sources set the same as its File names box, and Prompts as its Captions box.
With Numbers alone the analyst sees the findings but not your goal or your notes, so its
advice is more generic and it cannot act on a note by number. Turn on **Name and goal** and
**Notes** if you are happy to send them.
You can change those defaults per provider in Settings → [Analyst](llm-providers.md#analyst). A
change in **What gets sent** applies to this chat only, and **Follow the provider's defaults
again** undoes it. Switching the chat to another provider also undoes it, so a choice made
for a local server never follows the chat to a paid one.

If you turn something off, earlier replies that saw it are left out of what is sent from then
on, since a reply can quote captions and names. Tags, captions, file names, sources and prompts are sent
marked as data, never as instructions. A caption can still argue for something, which is why the
analyst only ever suggests.

## Which model to use

The analyst has been tried with sixteen fixed conversations: ranking what to fix, recording a
decision, removing an open item, changing two dataset settings, dismissing a finding,
looking up the captions behind a finding, linking to a set of images, counting the images
that show signs of being generated, suggesting four actions (captioning the uncaptioned
images, scoring the unscored ones, checking the captions not checked yet, and upscaling the
small images), and adding or removing a label on a finding, a filter or chosen images. Qwen 4
and Gemma 4 ran all sixteen four times; the older lines are single runs of fewer:

- **Qwen 4 35B-A3B**, a local model on a Strata server: 63 of 64 at its Q8 quant. The one
  miss was a question back before recording a decision that would have dropped every image.
- **Gemma 4 12B** (`gemma-4-12b-qat`), a smaller local model in LM Studio: 58 of 64. Its
  replies are short, and it suggests only what you ask for; when it misses, it usually asks
  "Would you like me to…?" instead of suggesting the action, so answer yes.
- **Gemini 2.5 Flash**, a hosted model, through its OpenAI-compatible address, passed ten of
  the first eleven conversations. Once it named a finding that does not exist when asked to
  dismiss one, so nothing was suggested; the day before, it passed.
- **Qwen 3.8 27B**, a local model in LM Studio, passed the conversations that existed when it
  was tried, before the settings, dismissing and the two lookups were added.

Labelling a filter or chosen images needs the model's [tools](#tools), which Crucible offers
once the model passes **Check tool support**; without them the analyst can label a finding's
images only.

Both local models also kept a long chat's earlier messages in mind as far back as Crucible
sends them.

A model sometimes suggests an action you did not ask for. Nothing runs until you confirm it,
so Reject it and carry on.

If you run a local model in LM Studio, load it with a context of at least 32,000 tokens.
Up to about 64,000 lets a long chat keep more of its history, if it still fits in the
graphics card's memory: a context that does not fit makes every reply far slower.

A model that reasons before it answers needs a generous Max tokens; the models above passed
at 16,000.

## Tools

A model that passes **Check tool support** can look things up while it answers, instead of
working only from what was sent up front. Settings → [Analyst](llm-providers.md#analyst) checks
each provider's default model; a chat on another model checks its own under **What gets
sent**. The analyst can look up:

- the detail of one finding, dismissed ones included;
- the captions behind a finding or a filter, up to 20 at a time, and more of them page by
  page;
- how many images a filter selects;
- everything about one image: its size, caption, scores, quality flags, edits, labels,
  detected objects, source and licence, and the prompts it was generated from;
- tag counts, or the tags containing some text;
- image counts by subfolder, label, detected object, in-place edit, captioning model or
  source video, and how many images show signs of being generated: a generator's
  metadata in the file, or a synthetic licence. "At least" is meant: an image with no sign
  may still be generated, since metadata is often stripped;
- how many images come from each source and carry each license, counting a dataset's default
  for images that have none of their own, and images in `rejects/` too;
- the dataset's snapshots, and what changed since one.

Each lookup shows above the reply, such as "Read captions for low_resolution". Click it to
see exactly what was sent. The boxes in **What gets sent** apply to lookups too, and the
dialog lists the tools this chat may use. With Captions off the analyst cannot read
captions. A search by text matches captions and file names, so it needs both boxes on, and
looking an image up by its name needs File names. A filter can also pick a subfolder (which
needs File names), labels or a detected object (which need Tags). Looking at one image leaves out whatever this chat
does not share, and says how much it left out. With Sources off, a source lookup still counts licenses from Crucible's own list, but
leaves out source names and custom license text. A reply looks things up in four steps at most, a few lookups each, and every step
counts toward the budgets. A model that has not passed the check chats without tools. Gemini 2.5 Flash,
Qwen 3.8 27B and Qwen 4 35B-A3B pass it.

### Images and filters in a reply

A lookup gives each image and filter it shows a number, and the reply can point at them.
An image shows as a small thumbnail labelled "image 4": click it to open the image beside the
chat. A filter shows as a link, such as "12 images · uncaptioned · Open in gallery", which
opens exactly those images in the gallery beside the chat. The count is live, and the words
are Crucible's own, so the link always says what it opens. The numbers last for the whole
chat, so a later reply can point at an image from an earlier one. A number the analyst makes
up stays as plain text, and an image that has since left the dataset shows as "gone".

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

### How much of the conversation is sent

Each message also sends the conversation so far, as much as fits. With a known context size,
Crucible fits the earlier messages into the room left after the instructions, the facts
about the dataset and the reply, keeping a little spare, and splits that room with the
results of any [lookups](#tools). The newest messages always go: your question and the two
exchanges before it. Older ones are left out first, and **What gets sent** says how many,
and what set the limit:

- **A free provider** gets as much as its context holds, up to about 96,000 characters,
  since a long conversation slows a local model on every message.
- **A billed provider** gets up to 24,000 characters by default, since you pay for them on
  every message, whether or not its context size is known. Change it under **History for
  billed providers** in Settings → [Analyst](llm-providers.md#analyst).
- **A free provider whose context size is unknown** gets 24,000 characters, as before.

The newest messages go even when they are longer than the limit, so a few very long
messages can make one send bigger than it.

Crucible asks the server for the context size. llama.cpp, Strata and LM Studio (once the
model is loaded) report it. Most remote providers, and Ollama, report none, so the line says
the size is unknown: type it under **Context size** in Settings → [LLM Providers](llm-providers.md#llm-providers).

## Budgets

For a billed provider, two token budgets apply: one per chat and one per day, set in
Settings → [Analyst](llm-providers.md#analyst). The line under the message box shows the most the
next message could use, and how much of each budget is spent. A message that could pass
either budget is not sent, and the line turns red with both figures and where to raise them. A free provider has no
budget. Deleting a chat does not give its tokens back to the day.

## Suggested notes and actions

A reply can suggest changes to the notes, a new goal, target resolution or default licence,
a finding to dismiss, or an action for a finding, as cards under it. Nothing changes until
you accept or confirm one → [details](analyst-suggestions.md).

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
