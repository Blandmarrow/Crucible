# The chat page (frontend)

Phase 2c of the analyst (M12): the browser side of the chat. It covers `ChatPage` and its
components, routing, open beside, how a reply is rendered and the tool calls it shows. The
stream that `chatStore` owns and the context meter are in [chat-stream.md](chat-stream.md);
the Settings → Analyst tab and the controls that save as you use them are in
[chat-settings.md](chat-settings.md). The routes it calls are [chat.md](chat.md) (chats,
privacy, `build_context`, the preview), [sending.md](sending.md) (sending, the events,
cancel) and [budgets.md](budgets.md) (budgets); the family hub is [../analyst.md](../analyst.md). How a user reads the page
is `docs/analyst-chat.md`, and what it sends `docs/analyst-context.md`.

## Files and query keys

| File | What |
|---|---|
| `frontend/src/pages/ChatPage.tsx` | The page: collapsible chat list (`@container (max-width: 560px)` behind the header **Chats** toggle `chat-threads-toggle`), a chat's header (title, provider, model, "What gets sent", delete), `ChatStatusStrip`, the empty state, `ContentGroupsModal` for `ActionList`'s `onEditContentGroups`, and `useChatRefIndex`'s `onOpenDoc` wired to `useDocViewerStore` |
| `frontend/src/components/chat/ChatStatusStrip.tsx` | Zero-noise status bar below `.chat-header` (returns `null` only when neither a local GPU state nor an active/paused plan is shown): on local providers, polls `PROVIDER_RUNTIME_KEY` for degraded handoff states (`SHRUNK`/`UNLOADING`/`UNLOADED`), `urgent_status`, stream `waitingReason`, or scoped `409` (`X-Crucible-Error-Code: gpu_busy`) `chatStore.gpuBusyNotice` (auto-clearing once `PROVIDER_RUNTIME_KEY` confirms no GPU hold remains); for **any** provider (local or remote), polls `planKey(chatId, trackedPlanId)` via `plansApi.get` for live `tokens_used` and displays a compact token budget meter for an active/paused plan |
| `frontend/src/components/chat/MessageList.tsx` | The stored messages with the live reply laid over them, a reply's ending and cost, the related-findings strip |
| `frontend/src/components/chat/ChatMarkdown.tsx` | A reply's text as markdown, with finding, image, filter, and user-doc (`DocRefChip`) reference chips |
| `frontend/src/components/common/DocViewerModal.tsx` | App-wide in-app documentation browser for Crucible's built-in `docs/*.md` guides (mounted in `AppShell` via `docViewerStore`, opened from TopBar, `PageGuide`, and `[[doc:...]]` chips; collapsible grouped sidebar via `docsCatalog.ts`, debounced full-text search via `docsApi.search`, `ModalShell` with `closeOnBackdrop`, safe `react-markdown`/`remark-gfm`, line-matched deterministic `h2`/`h3` IDs, auto-scroll + brief highlight, section `<select>`, Back history, in-modal `.md`/`#anchor` links) |
| `frontend/src/store/docViewerStore.ts` | Shared Zustand store (`target`, `openNonce`, `openDoc`, `closeDoc`) for the single app-wide `DocViewerModal` instance |
| `frontend/src/constants/docsCatalog.ts` | Workflow-grouped guide catalog (`DOC_NAV_GROUPS`, `groupUserDocs`) and page-to-guide resolver (`PAGE_DOC_TARGETS`, `resolveCurrentPageDoc`) |
| `frontend/src/api/docs.ts` | User-doc REST client (`docsApi.list`/`get`/`search`), `USER_DOCS_KEY`/`userDocKey`/`userDocsSearchKey`, and `useUserDocsIndex()` (`staleTime: Infinity`) |
| `frontend/src/components/chat/ProposalList.tsx` | A reply's suggested notes: [proposals.md](proposals.md) § The page |
| `frontend/src/components/chat/ActionList.tsx` | A reply's suggested actions: [action-card.md](action-card.md) § The card |
| `frontend/src/components/chat/PlanCard.tsx` | A reply's Plan-and-Run card (approval, Tier 1 opt-in, live progress, calibration/audit review, pause/resume, emitted sets, Undo): [plan-and-run.md](plan-and-run.md) |
| `frontend/src/components/chat/VisualAuditReviewModal.tsx` | Per-image visual audit verdict/reason review and click-to-override modal |
| `frontend/src/api/plans.ts` | Plan-and-Run & visual audit types, REST client, and `plansKey`/`planKey`/`visualAuditKey` |
| `frontend/src/components/chat/Composer.tsx` | The message box, Send or Stop, the context meter and the budget line |
| `frontend/src/components/chat/ContextMeter.tsx` | The context meter: [chat-stream.md](chat-stream.md) § The context meter |
| `frontend/src/components/chat/ContextDialog.tsx` | "What gets sent": the chat's privacy toggles and the preview |
| `frontend/src/store/chatStore.ts` | The streams, outside React, per-chat `gpuBusyNotice` (populated only on `POST` `409` send refusals with `X-Crucible-Error-Code: gpu_busy`, auto-cleared once `PROVIDER_RUNTIME_KEY` confirms no GPU hold remains, and cleared on next send or dismiss), and which chat each dataset last showed: [chat-stream.md](chat-stream.md) § The stream lives outside React |
| `frontend/src/api/chats.ts` | The types, the routes, the privacy labels and `openReplyStream` ([chat-stream.md](chat-stream.md)) |
| `frontend/src/components/settings/AnalystPanel.tsx` | Settings → Analyst: the budgets, the notes limits and their context bars, and each provider's privacy: [chat-settings.md](chat-settings.md) § Settings → Analyst |

Query keys, from `api/chats.ts`:

- `chatsKey(datasetId)`, `["chats", id]`: the list, with `message_count`.
- `chatKey(chatId)`, `["chat", id]`: the chat and its messages.
- `chatPreviewKey(chatId)` plus the draft, `["chat-preview", id, draft]`: the preview, which
  also carries the budget figures. The draft is debounced (600 ms) before it joins the key,
  and `keepPreviousData` holds the last line while the next loads. A chat update invalidates
  its `["chat-preview", id]` prefix. A reply ending, and in Settings a budget or provider
  privacy change, invalidate `["chat-preview"]` for every chat, since today's budget is
  shared. A write in another pane (a note, the goal, a caption) invalidates nothing here, so
  **opening "What gets sent" invalidates the chat's preview first**: the dialog promises
  exactly what the next send would send.
- `actionPreviewKey(chatId, actionId)`, `["chat-action-preview", chatId, id]`: a pending action
  card's preview. TopBar invalidates the `["chat-action-preview"]` prefix whenever any job ends:
  [action-card.md](action-card.md) § The card. So do a Check logprobs verdict
  (`LogprobsCheck`), **Check all** (`ProviderCapabilities`), `probe_seq` Step-0 progress events
  (`useTopBarJobEvents.ts`), and a provider saved in Settings, since any of them can lift or
  add a check or look-for card's refusal without waiting for a job to end.
- `planKey(chatId, planId)`, `["plan", chatId, planId]` (and `plansKey(chatId)` / `visualAuditKey(datasetId, auditRunId)` from `api/plans.ts`):
  live enriched plan state (`tokens_used`, `tier1_setting_enabled`, `drift_warnings`,
  `wakeup_pending`, and server-authored step `details`) polled every 1.5 s by `PlanCard`
  while `running`/`waking`, `wakeup_pending`, or any step is still `running`, and
  invalidated by `TopBar` on terminal `visual_audit`, `attribute_tag`, `quality_score`, and
  `analyst_action` jobs. When `wakeup_pending` flips from `true` to `false`, `PlanCard`
  invalidates `chatKey`, `chatsKey`, and `chatPreviewKey`, and `ChatPage` also polls
  `chatKey(chatId)` every 2 s while any plan is `running`/`waking`/`wakeup_pending` (or a
  non-streamed `partial` assistant message is settling, skipping `resumeReply` while a plan
  wakeup is pending) so completed, paused, calibration, and error wakeup summaries appear
  without reloading. `MessageList` filters out `ChatAction` rows whose `id` is owned
  by a plan step (`step.chat_action_id`) so Tier 1 Undo lives inside `PlanCard` without
  duplicating an `ActionCard`.

- `USER_DOCS_KEY`, `["user-docs"]`, `userDocKey(slug)`, `["user-doc", slug]`, and `userDocsSearchKey(q)`, `["user-docs-search", q]` (from
  `api/docs.ts`): `useUserDocsIndex()` loads the allowlisted `docs/*.md` summary list with
  `staleTime: Infinity` for O(1) `DocRefChip` validation and sidebar grouping; `DocViewerModal`
  fetches individual docs via `userDocKey(slug)` and full-text search results via
  `userDocsSearchKey(q)` (both `staleTime: 5 * 60_000`).

The findings come from the Health page's own query (`useHealthReport`, [ui.md](ui.md)), so a
chat beside a Health pane shares one report.

## Routing

`chat` is a routed, pickable dataset page at the same sites as Health ([ui.md](ui.md)
§ Routing): `lazyPages.ts`, the `App.tsx` route `/datasets/:datasetId/chat`, `PageRenderer`,
the `PageType` union, `PAGE_OPTIONS` and `NEEDS_DATASET` (label "Analyst"), and the
Sidebar's Analyst entry.

**`PageRenderer` does not key it, and `ChatPage` keys its body on the dataset**, as Health
does: drafts and open dialogs reset on a switch. Neither key can stop a reply, because the
reply is not in the component ([chat-stream.md](chat-stream.md) § The stream lives outside React). Each chat's view is keyed on the chat id, so its
draft does not follow to another chat.

## Open beside

The chat is meant to stay visible while the user works elsewhere, and panes are how
(the design plan's first attempt; decision 21 keeps an overlay as its revisit trigger). `useOpenChatBeside()` takes no argument and returns a function of `datasetId`, which calls `paneStore.openBeside`
(`docs/dev/panes-routing.md` § The layout survives a reload): the neighbouring pane, or a
new pane split off the current one, turning split view on if it is off, and never in the
first pane, which the sidebar drives. **A pane already showing that dataset's chat is
focused instead**, so asking twice never stacks two chats, and on the routed chat page with
split view off the button does nothing, since the chat is already the page.
The active pane is set in a microtask, as `useOpenBeside` does, because the calling pane
makes itself active on the same click.

**The chat's own buttons open beside it too, never over it** (the user's ruling of
2026-12-09): "Open in gallery" and the fix button on a finding card
(`useFindingActions(datasetId, { beside: true })`), and a finished action's "Versions"
(`ActionList`'s `SnapshotLine`). They call `useOpenBeside` with `split: true`: the
neighbouring pane when there is one, the first pane included, since the page beside the
chat is the one the user means; otherwise a new pane split off the chat, with split view
turned on from the routed chat page. With plain `go` the chat's own pane moved, and
reopening Analyst there showed the newest chat rather than the one being read. The Health
page shares the hook without `beside`, and moves its own pane as any page link does.

Four callers: the button beside the sidebar's Analyst item ("Open the analyst beside this
page"), from outside any pane, where the active pane is the one beside which it opens;
"Ask the analyst" on the Health page; and the two that attach images, "Ask the analyst" in
the gallery's selection bar and on the image detail page ([images-chat.md](images-chat.md)
§ Attachments). `RouteSyncer` only drives the first pane, so the
sidebar's links move the page on the left and leave the chat alone. The layout, and with it
each pane's chat, is saved and restored on reload, the first pane's included
(`docs/dev/panes-routing.md` § The layout survives a reload).

Attached images (batch F2): the composer's chips, a sent message's image chips (plain
thumbnails only on the optimistic row, before the chat's numbers are known) and the
dialog's image parts are in [images-chat.md](images-chat.md) § Attachments.

## Rendering a reply

`ChatMarkdown` renders with `react-markdown` 10.1.0 and `remark-gfm` 4.0.1, both pinned to
an exact version (the user's ruling of 2026-11-18). Four rules:

- **Raw HTML is never rendered.** react-markdown escapes it unless a raw plugin is added, and
  none is. Do not add `rehype-raw`.
- **Fenced suggestion blocks are hidden.** `frontend/src/api/chats.ts::stripBlocks` strips
  `crucible-notes`, `crucible-actions`, `crucible-content-groups`, and `crucible-recaption`
  blocks (including partial opening fences mid-stream) so the reply displays parsed proposal
  and action cards instead of raw block syntax.
- **An image is never loaded.** The `img` component renders "[image not loaded]" with the
  address as a tooltip. A reply can quote captions, which are untrusted, and an image address
  is a way to carry data out of the page the moment it renders. Links still render, opening
  in a new tab, since a link needs a click.
- **A finding reference is a chip only for a known id.** `[[finding:id]]` (the pattern of
  `chat_runner.FINDING_REF_RE`) naming a finding in the current report, active or dismissed,
  becomes a link to `#crucible-finding-id`, which the `a` component renders as a badge built
  from the report's data. An unknown id stays as typed. A model that writes that link
  itself only gets the same chip, since the chip's text is Crucible's.
- **An image or filter number is a chip only if the chat gave it out by the time that reply finished** (batch B,
  Decision 25 Step 3, [refs.md](refs.md)). `[[image:N]]` and `[[filter:N]]` are looked up in the chat's `refs`,
  provided by `ChatPage` through `ChatRefsProvider` (`chatRefIndex.ts`), and bounded by the
  reply's `refs_ceiling` (`ChatMarkdown`'s `refsCeiling` prop; unbounded while streaming or on
  pre-Step-3 rows), becoming `#crucible-image-N` and `#crucible-filter-N` links that the `a`
  component renders as `ImageRefChip` and `FilterRefChip` (`chatRefs.tsx`). An unknown or
  post-reply number stays plain text.
  - Under a finished reply, `MessageList` renders compact warning notices when
    `invalid_refs` (`data-testid="chat-invalid-refs"`) or `dropped_actions`
    (`data-testid="chat-dropped-actions"`, separating dropped lines `"could not be used"` from
    `partial: true` image-number adjustments `"was adjusted"` / `"were adjusted"`) is
    non-empty, suppressing the generic all-suggestions-unreadable fallback when
    `dropped_actions` already explains why.
  - The image chip's thumbnail is Crucible's own `<img>` from `thumbnailUrl`, not a markdown
    image, so the rule above still holds. It opens the detail view beside the chat
    (`useOpenBeside` with `split`); an image that has left the dataset reads "gone" and
    opens nothing.
  - The filter chip reads `describe_filter`'s words and a live count under
    `imagesCountKey`, so it refreshes when images change. It opens the gallery through the
    `?filter=` link, beside the chat, with its label cut to the link's 200 characters. A
    filter with no keys is the whole dataset, which a link cannot carry
    (`sanitizeFilterLink` refuses an empty one), so it opens the gallery as it is. A
    `captioned`, `search` or `quality_flag` key lands in the gallery's own control rather
    than the link chip (`docs/dev/gallery/state.md` § The `?filter=` deep link).
  - `chatStore` invalidates the chat on each `tool_result` as well as at the end, so a
    number is known before the text that cites it streams in.
- **A user-doc reference is a chip only for an allowlisted `docs/*.md` page or section.**
  `[[doc:slug]]` and `[[doc:slug#anchor]]` (`DOC_REF` in `ChatMarkdown.tsx`, matching
  `chat_runner.DOC_REF_RE` case-insensitively and tolerating an optional `.md` suffix) are
  expanded only outside fenced code blocks and inline backtick code spans (the same
  `replaceOutsideCode` guard applies to finding, image, and filter tokens so backticked
  examples stay literal), checked against `useUserDocsIndex()`, and turned into
  `#crucible-doc-<slug>[/<anchor>]` links rendered as `DocRefChip`
  (`data-testid="doc-ref-<slug>[--<anchor>]"` with a `BookOpen` icon and Crucible's own
  `<title>` or `<title> · <heading>` text).
  - Relative `.md` links copied into a reply (such as
    `[Settings](llm-providers.md#llm-providers)`) are resolved through the shared
    `parseDocHref` helper (`frontend/src/api/docs.ts`) so allowlisted docs open in
    `DocViewerModal` in place and unknown relative `.md` links render as plain text instead
    of dead new-tab URLs. Unknown `[[doc:...]]` slugs or anchors stay plain text (and
    `MessageList` surfaces them under `Unknown guide links (left unlinked)` separately from
    unissued image/filter numbers).
  - Clicking a chip calls `ChatRefIndex.onOpenDoc` (`chatRefIndex.ts`), opening the shared
    app-wide `DocViewerModal` (mounted lazily in `AppShell` via `useDocViewerStore`). `DocViewerModal` renders inside `ModalShell`
    (`closeOnBackdrop`) with safe `react-markdown` + `remark-gfm` (no `rehype-raw`, images
    replaced with `[image not loaded]`), keeps its `doc` visible across failed background
    refetches (rendering `doc` before `error`), maps `##`/`###` line numbers to
    `doc.sections` anchors (with GitHub-slug fallback) so IDs stay deterministic under
    duplicate headings, keeps its `components` map stable across anchor highlights (toggling
    `.doc-heading-highlight` via CSS class in `useEffect` so text selection survives
    highlight fade, and moving focus to the target heading or scroll container when in-guide
    link navigation unmounts the active link), provides a section-jump `<select>` and Back
    history stack, intercepts relative `.md` and `#anchor` links in place, and opens
    external `http(s)` links in a new tab (`noreferrer noopener`).

The **Related findings** strip under a reply is `related_findings` (`sending.md` § Finding
references and the strip) mapped through the current report, as compact `FindingCard`s.
An id the report no longer has is left out rather than shown as a dead card. The latest
reply's strip starts open, older ones closed.

A reply's ending reads `status` and `error_kind` (`sending.md` § The call and its time
limits): `cancelled` shows "Stopped", an `error` shows the stored `error_detail`, and a
`complete` reply with any `error_kind` shows a warning: `length`, cut off at Max tokens,
`context_full`, cut off by a full context, or `budget`, stopped before a tool round that
could pass a budget, which until phase 3e looked like a reply that had simply finished.
`ERROR_TEXT` holds a fallback for each kind, `context` among them, shown only when the row
has no `error_detail`. The model and the token counts sit under it.

## Tool calls

`ToolCalls` sits above a reply's text (M12 phase 3, `tool-loop.md`). Each stored call is a
`<details>` keyed on its row `id`, never its `call_id`, which a server that sends no ids
repeats across rounds. Its summary says in words what was looked up ("Read captions for low_resolution",
"Read captions for a filter", "Looked at image 4", "Counted images by content group" for
`breakdown(by="content")`, "Counted images by dataset attributes" for
`breakdown(by="attributes")`, "Searched visually for …" / "Searched visually with example
images" for `search_visual`, "Searched for near-duplicates (CLIP ≥ N)" for
`find_near_duplicates`, "Built an image set (…)" / "Combined filters into an image set"
for `make_set`, "Solved a balanced quota set (target N)" / "Solved a balanced quota set"
for `solve_quota`, "Drafting a curation plan" for `propose_plan`, "Read the dataset attributes & quotas guide" / "Read the plan-and-run guide" / "Read the
training run analysis guide" for `get_guide(topic="attributes" | "plan" | "training")`,
"Listed training runs" for `list_training_runs`, "Inspected a training run" / "Compared two
training runs" for `compare_training_runs`, "Looked at training run samples" / "Compared
training samples across two runs" / "Looked at memorization-flagged training samples..." for
`view_training_samples`, "Searched the docs for “…”" / "Searched the docs" for `search_docs`, and "Read the `<doc>` docs (`<section>`)" /
"Read the `<doc>` docs" for `read_doc`, from the tool's name and arguments; an unknown tool shows its name). A
failed call says so.

Opened, each call shows the exact `result_text` sent to the model and the
categories it carried, so the transparency of "What gets sent" reaches the tools. The
model's arguments are shown as text, quoted and cut to 60 characters, never trusted.
A `view_images` call (batch F3) also shows the images whose pixels went, from its
`images`, as the image chips a reply's `[[image:N]]` becomes (`ImageRefChip`, through the
chat's numbers; a plain "image N" badge until those numbers refetch after the call): the
model's view, one click from each image ([images-chat.md](images-chat.md) § view_images).
For `view_training_samples`, `images` carries only dataset nearest-neighbor culprit numbers,
so the `"Sent to the model:"` summary reads `"plus training sample images"` (or `"plus
training sample images and N dataset image(s)"` when culprits went too) rather than stating
`images.length` as the total image count.

While a reply runs, the stream holds the calls stored so far (`toolCalls`, from `start`
and each `tool_result`) and the calls whose results have not arrived (`running`, from each
`tool_call`), shown as "Read the finding blurry…". A `tool_result` takes the first running
call with its `call_id` off the list. A resume gets the stored calls in `start`, so a
reload mid-reply keeps them. Once the reply has ended the stored message's `tool_calls`
take over.

"What gets sent" says which tools the chat may call (the manifest's `tools_offered`), or
why it has none (the chat's model has not passed the tool check — privacy checkboxes alone
cannot disable all tools because `search_docs` and `read_doc` carry no dataset data).
When `search_docs` or `read_doc` is offered, `ContextDialog` notes beside the list that doc
lookup tools read only Crucible's built-in manual and carry no dataset data (since they stay
enabled even when every dataset privacy toggle is off).
With none offered it also shows `ToolCheck` for the chat's own model (its `model`, else the
provider's default), since Settings → Analyst checks only each provider's default model
([chat-settings.md](chat-settings.md) § Settings → Analyst).

## Tests

`frontend/e2e/chat-tools.spec.ts`, against the fake LLM: Settings → Analyst checks the
provider (the fake calls the probe's tool itself); a chat sends `[[fake:tool]]`, and the
reply shows the `list_snapshots` call, opening to its exact result; the two requests went
out with the tools and then the tool's answer; "What gets sent" lists the tools, and turning
Numbers off drops the ones that read it while keeping `search_docs` and `read_doc`; a reload
keeps the stored call. A separate `[[fake:docs]]` test covers `search_docs` and `read_doc`
tool summaries, valid `DocRefChip` vs. plain-text unknown ref (`[[doc:no-such-page]]`),
opening `DocViewerModal` at `#delimiter-mode` with its section `<select>`, in-modal relative
link navigation (`Caption models`), Back history, and Close. `chat.spec.ts`
checks an unchecked model from "What gets sent" and sees the tools appear. Not covered: a
call still running, a failed call's styling, the `budget` notice, and "Checking…" across
leaving the tab.

`frontend/e2e/chat-beside.spec.ts` opens the chat beside the gallery, picks a chat in that
pane, follows the sidebar to Stats on the left, asks again without stacking, and reloads
back onto the same chat; opens it from the Health page; reaches Settings with a restored
split view; opens beside the routed pane when another is active; and, on the routed chat
page, opens nothing and carries the chat being read into split view and across a reload. Two more open a finding's gallery from the chat: from the routed chat, which splits a
pane off and reuses it when asked again, and from the chat beside a page, which opens in
that page's pane with the URL following. `frontend/e2e/chat-actions.spec.ts` does the same
for a finished action's "Versions".

`frontend/e2e/chat-plan.spec.ts` exercises M13 Phase 4 Plan-and-Run Auto Mode end to end
against `fake_llm.py` (`[[fake:plan]]`, `[[fake:plan-audit]]`, `[[fake:plan-tier1]]`,
`[[fake:plan-make-set]]`, `[[fake:plan-caption-edit]]`, `[[fake:plan-cal-cap]]`,
`[[fake:plan-slow-pause]]`): Tier 0 curation + pre-backfill audit-review pause, stable-order
override syncing Plan Card counts, backfill, post-backfill read-only lock, and Save as
Label verification; `paused_budget` cap extension + resume; calibration + cap exhaustion +
modal promote guard; `make_set` export; slow paused wakeup summaries arriving automatically;
and Settings → Analyst Tier 1 draft step details, double opt-in, pre-plan snapshot, live
caption refresh, and Undo `undo_summary`.

`frontend/e2e/ui-placement-pass-b.spec.ts` covers M13 Pass B across Gallery (`SetScopePill`,
removable attribute chips, stale chip, `.attr-tag` cards, `PageGuide` legend), Image Detail
(`AttributesPanel` staleness callout, `Mark verified`, and 1-click single-choice override),
Health 3-tab scaling, and Analyst (`ChatStatusStrip` on local vs. remote providers including
the live plan token meter and scoped `409` `gpu_busy` notice + auto-clear, narrow split-pane
**Chats** toggle, and `PlanCard` phase divider gated on local provider + `llm_gpu_handoff`
on vs. off/remote plus `/settings?tab=analyst` links).

`frontend/e2e/m12-review-small.spec.ts` holds the review's small journeys: the breadcrumb
naming the page Analyst, a failed chat delete leaving the chat in place (the resumed reply is
not covered) and a working one asking for nothing that answers 404, a refused note edit
keeping its editor and text with no second PATCH on blur and Enter saving it once the server
agrees, the check label stopping at 200 characters, and the gallery saving `null` for an
unset caption filter.
