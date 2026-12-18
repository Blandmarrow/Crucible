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

## What the analyst sees

**What gets sent**, at the top of a chat, shows exactly what the next message sends and
lets you choose what this chat may share. What each box covers, what the analyst can look up,
the image and filter links in a reply, how much of the conversation fits and the token
budgets are in [What the Analyst Sees](analyst-context.md).

## Which model to use

The analyst has been tried with nineteen fixed conversations: ranking what to fix, recording a
decision, removing an open item, changing two dataset settings, dismissing a finding,
looking up the captions behind a finding, linking to a set of images, counting the images
that show signs of being generated, suggesting four actions (captioning the uncaptioned
images, scoring the unscored ones, checking the captions not checked yet, and upscaling the
small images), adding or removing a label on a finding, a filter or chosen images, and three
caption edits (replacing a phrase, adding a trigger word, merging two tags). Qwen 4 and
Gemma 4 ran all nineteen four times; the older lines are single runs of fewer:

- **Qwen 4 35B-A3B**, a local model on a Strata server: 73 of 76 at its Q8 quant. Its
  misses were a question back before acting, and a plan written out where a suggestion was
  asked for.
- **Gemma 4 12B** (`gemma-4-12b-qat`), a smaller local model in LM Studio: 74 of 76. Its
  replies are short, and it suggests only what you ask for; when it misses, it usually asks
  "Would you like me to…?" instead of suggesting the action, so answer yes.
- **Gemini 2.5 Flash**, a hosted model, through its OpenAI-compatible address, passed ten of
  the first eleven conversations. Once it named a finding that does not exist when asked to
  dismiss one, so nothing was suggested; the day before, it passed.
- **Qwen 3.8 27B**, a local model in LM Studio, passed the conversations that existed when it
  was tried, before the settings, dismissing and the two lookups were added.

Four more conversations show the analyst images (attached, or looked at with its tools).
Qwen 4 and Gemini 2.5 Flash named what they saw correctly. **Gemma 4 12B in LM Studio
misnames an image that is all one flat colour** (solid white as black, yellow as olive). In
any image with contrast, a real picture included, it named colours correctly, though it
sometimes called white "light grey".

Labelling a filter or chosen images needs the model's [tools](analyst-context.md#tools), which Crucible offers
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

## Showing the analyst images

Select up to 8 images in the gallery and click **Ask the analyst** on the selection bar,
or click **Ask the analyst** on an image's page. With the chat open beside the gallery,
you can also drag cards onto the chat: a selected card brings the whole selection. A
chat about another dataset refuses them. The chat opens beside, with the images
waiting above the message box; remove one with its ×. Type your question and send: the
images go with that message, and the analyst refers to them as "image 3" and so on, which
you can click. They are sent once. Later messages tell the analyst they were attached
earlier, without sending them again.

Images are sent only when the chat's **Images** box is on, the provider's **Send images**
is on, and the model has passed **Check vision** ([details](analyst-context.md)). When
they cannot be sent, the message box says why, and the analyst still gets the images'
numbers, so it can look up their details or label them.

When all of that is on and the model has also passed the tool check, **the analyst can
look at images itself**: the ones it has numbers for, a sample of a finding's or a
filter's images, or a sample of the whole dataset. It sees up to 4 at a time and 8 per
reply, and only for that reply. The tool call above the reply shows which images it saw;
click one to open it.

## Suggested notes and actions

A reply can suggest changes to the notes, a new goal, target resolution, caption token limit or default licence,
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
