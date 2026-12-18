# What the Analyst Sees

What reaches the model in the [Analyst Chat](analyst-chat.md): what each message sends up
front and the boxes that choose it, what the analyst can look up while it answers, and how
much of either fits, by the context bar, the history limit and the token budgets.
Starting a chat, picking a model and what to do when a reply goes wrong are in
[Analyst Chat](analyst-chat.md).

## What gets sent

**What gets sent**, at the top of a chat, shows exactly what the next message would send to
the provider: the instructions, the facts about the dataset and the earlier messages. It also
lets you choose what this chat may share:

| Category | What it shares |
|---|---|
| Numbers | Counts, distributions, the findings, the target resolution, the caption token limit and the default licence (a custom licence only as "a custom licence"), and how many subfolders, labels, detections, video frames and generated images there are, without their names |
| Name and goal | The dataset's name and what it is for |
| Notes | This dataset's notes and About me |
| Tags | The most common tags in tag-style captions, and the labels and detected objects of an image the analyst looks at |
| Captions | A sample of up to 20 captions. This also shows tags, since tags are written in captions |
| File names | The file names of the same sample, and the file name and subfolder of an image the analyst looks at. A full folder path is never sent |
| Sources | Where images came from: source names and custom license text, only when the analyst looks up image sources or one image. Source links and attributions are never sent |
| Prompts | The generation prompts stored with an image, only when the analyst looks at that image |
| Images | Pictures from this dataset, for the analyst to look at: the ones you attach, and the ones it asks to see. The box says whether you allow them. They go only when the provider's **Send images** is on and the chat's model has passed **Check vision**, and the line under the box says whether they could go now, or why not |

A provider marked **billed** gets only Numbers by default, and a free one gets everything.
Sources, Prompts and Images came later: a provider or chat whose boxes you had already
changed starts with Sources set the same as its File names box, and Prompts and Images as
its Captions box. Images is never switched on that way where it was off before: an older
chat choice does not turn it on over a provider set to send no images, and a billed
provider stays off.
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
- the dataset's snapshots, and what changed since one;
- the images themselves, up to 4 at a time and 8 per reply: ones it has numbers for, a
  sample of a finding's or a filter's images, or a sample of the whole dataset. This one
  needs the Numbers and Images boxes on, the provider's **Send images** and a model that
  passed **Check vision** as well as the tool check; the line under the Images box says so
  when it is offered, and shows a **Check vision** button when the model has not passed.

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
and what set the limit. They go a batch at a time, about a third of the limit, and not one
with each message, so a long chat sends between about two thirds of its limit and all of
it. [What a message costs to resend](#what-a-message-costs-to-resend) says why.

- **A free provider** gets as much as its context holds, up to about 24,000 tokens by
  default, since a long conversation slows a local model on every message. Change it under
  **History for local providers** in Settings → [Analyst](llm-providers.md#analyst).
- **A billed provider** gets up to about 6,000 tokens by default, since you pay for them on
  every message, whether or not its context size is known. Change it under **History for
  billed providers** in the same place.
- **A free provider whose context size is unknown** gets about 6,000 tokens, as before.

These are estimates: Crucible counts about four characters per token, and **What gets
sent** shows each limit the same way.

The newest messages go even when they are longer than the limit, so a few very long
messages can make one send bigger than it.

Crucible asks the server for the context size. llama.cpp, Strata and LM Studio (once the
model is loaded) report it. Most remote providers, and Ollama, report none, so the line says
the size is unknown: type it under **Context size** in Settings → [LLM Providers](llm-providers.md#llm-providers).

### What a message costs to resend

A model remembers nothing between two messages, so each one sends the instructions, the
facts about the dataset and the conversation so far all over again, and a billed provider
charges for all of it each time. Many providers soften that with a **cache**: when a message
starts with the same text as the one before, they reuse the work of reading that part, and
usually charge less for it. A local model answers sooner for the same reason.

The cache only helps while the start of the message stays the same, so Crucible keeps it
still:

- The instructions come first, then the dataset's name, goal and notes, then the counts and
  findings, which change whenever the dataset does.
- Older messages are left out a batch at a time, as above. Leaving one out with every
  message would shift the whole conversation each time, and nothing after the instructions
  would match.

Under a reply, the token line shows how much of the input came from the cache, as
`4,120 in (3,900 cached) · 180 out`, when the provider reports it. Strata does. Gemini's
OpenAI-compatible address does not, so its line shows no cached part, and that says nothing
about whether it cached. A changed dataset, a changed setting in **What gets sent**, or a
batch of older messages leaving all make the next message start fresh.

## Budgets

For a billed provider, two token budgets apply: one per chat and one per day, set in
Settings → [Analyst](llm-providers.md#analyst). The line under the message box shows the most the
next message could use, and how much of each budget is spent. A message that could pass
either budget is not sent, and the line turns red with both figures and where to raise them. A free provider has no
budget. Cached input counts in full, though a provider may charge less for it, so a budget
can run out a little before the money it stands for. Deleting a chat does not give its tokens back to the day. A reply still being written counts against
the day at the most it could use, so two chats sending at once cannot pass the daily budget between them; the
figure settles to what it really used when the reply ends.
