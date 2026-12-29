import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, solidPng, uploadViaApi } from './helpers'

// The analyst's tools (M12 phase 3) against the fake LLM (backend/tests/fake_llm.py,
// served by e2e/serve-llm.mjs). Settings → Analyst checks the provider's model for tool
// support (the fake calls the probe's tool itself); a chat then offers the tools,
// `[[fake:tool]]` calls the first one, and the reply shows what it looked up, opening to
// the exact text sent. "What gets sent" names the tools, and a privacy box narrows them.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

type Recorded = { path: string; json: { tools?: { function: { name: string } }[]; tool_choice?: string; messages?: unknown[] } | null }

async function fakeProvider(request: APIRequestContext, name: string): Promise<string> {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  return (await r.json()).id
}

test('analyst tools: a checked model looks things up, and the reply shows what it sent', async ({ page, request }) => {
  const name = `e2e-tools-${Date.now()}`
  const providerId = await fakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 't1.png')

    // Settings → LLM Providers shows tool support beside logprobs and vision, synced with Analyst.
    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    const providerTools = page.getByTestId(`provider-tools-${providerId}`)
    await expect(providerTools.getByTestId('tool-check-verdict')).toHaveText('not checked')

    // Settings → Analyst: check the provider's default model.
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()
    const tools = page.getByTestId(`analyst-tools-${providerId}`)
    await expect(tools.getByTestId('tool-check-verdict')).toHaveText('not checked')
    await tools.getByRole('button', { name: 'Check tool support' }).click()
    await expect(tools.getByTestId('tool-check-verdict')).toHaveText('supported')
    await expect(tools).toContainText('Passed: the model called the tool and used its answer.')
    const all: { id: string; tools_probe: Record<string, { ok: boolean }> }[] =
      await (await request.get('/api/v1/providers/')).json()
    expect(all.find((p) => p.id === providerId)?.tools_probe['fake-chat']?.ok).toBe(true)

    // Switching back to LLM Providers shows the same passed verdict without a reload, and
    // editing default_model updates Settings → Analyst immediately (no stale model badge).
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await expect(providerTools.getByTestId('tool-check-verdict')).toHaveText('supported')
    const providerRow = providerTools.locator('xpath=ancestor::div[./button[text()="Edit"]][1]')
    await providerRow.getByRole('button', { name: 'Edit' }).click()
    const editForm = page.locator('h4', { hasText: 'Edit Provider' }).locator('..')
    await editForm.locator('select').selectOption('fake-vision')
    await editForm.getByRole('button', { name: 'Update' }).click()
    await expect(editForm).toHaveCount(0)
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()
    await expect(tools).toContainText('fake-vision')
    await expect(tools.getByTestId('tool-check-verdict')).toHaveText('not checked')
    await expect(page.getByTestId(`analyst-tools-others-${providerId}`))
      .toHaveText('Other models checked: fake-chat (supported).')

    // Switch default_model back to fake-chat and confirm sync across both tabs.
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await providerRow.getByRole('button', { name: 'Edit' }).click()
    await editForm.locator('select').selectOption('fake-chat')
    await editForm.getByRole('button', { name: 'Update' }).click()
    await expect(editForm).toHaveCount(0)
    await expect(providerTools.getByTestId('tool-check-verdict')).toHaveText('supported')

    // A check on another model (as "What gets sent" runs for a chat on its own model) lists
    // under the default model's check on both tabs.
    await expect(page.getByTestId(`provider-tools-others-${providerId}`)).toHaveCount(0)
    const other = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: { model: 'fake-vision' } })
    expect(other.status(), await other.text()).toBeLessThan(300)
    await page.reload()
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await expect(page.getByTestId(`provider-tools-others-${providerId}`))
      .toHaveText('Other models checked: fake-vision (supported).')
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()
    await expect(page.getByTestId(`analyst-tools-others-${providerId}`))
      .toHaveText('Other models checked: fake-vision (supported).')

    // A chat on it is offered the tools; the fake calls the first, list_snapshots.
    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)
    const tag = `e2e-tools-${Date.now()}`
    const box = page.getByLabel('Message')
    await box.fill(`[[fake:tool]] What snapshots are there? ${tag}`)
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await expect(reply).toContainText('The tool returned: Result of list_snapshots')
    const call = reply.getByTestId('chat-tool-call')
    await expect(call).toHaveCount(1)
    await expect(call).toHaveAttribute('data-tool', 'list_snapshots')
    await expect(call).toHaveAttribute('data-status', 'ok')
    await expect(call.locator('summary')).toHaveText('Listed the snapshots')
    // Open, it shows exactly what the result sent the model.
    await call.locator('summary').click()
    await expect(call.locator('pre')).toContainText('Result of list_snapshots')
    await expect(call.locator('pre')).toContainText('No snapshots yet.')

    // It went out with the tools, then once more with the tool's answer.
    const recorded: Recorded[] = await (await request.get(`${LLM}/_fake/requests`)).json()
    const ours = recorded.filter((q) => JSON.stringify(q.json ?? {}).includes(tag))
    expect(ours.length).toBe(2)
    expect(ours[0].json?.tool_choice).toBe('auto')
    expect(ours[0].json?.tools?.map((t) => t.function.name)).toContain('list_snapshots')
    expect(JSON.stringify(ours[1].json?.messages)).toContain('"role":"tool"')

    // "What gets sent" names the tools; turning Numbers off takes the tools that read it,
    // while static doc lookup tools stay enabled since they carry zero dataset data.
    await page.getByRole('button', { name: 'What gets sent' }).click()
    const dialog = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(dialog.getByTestId('context-tools')).toContainText('list_snapshots')
    await dialog.getByRole('checkbox', { name: /^Numbers/ }).uncheck()
    await expect(dialog.getByTestId('context-tools')).not.toContainText('list_snapshots')
    await expect(dialog.getByTestId('context-tools')).toContainText('sample_captions')
    await expect(dialog.getByTestId('context-tools')).toContainText('search_docs')
    await expect(dialog.getByTestId('context-tools')).toContainText('read_doc')
    await dialog.getByRole('button', { name: 'Follow the provider\'s defaults again' }).click()
    await expect(dialog.getByTestId('context-tools')).toContainText('list_snapshots')
    await dialog.getByRole('button', { name: 'Close' }).click()

    // The stored reply carries its call, so a reload shows it too.
    await page.reload()
    await expect(page.getByTestId('chat-reply').last().getByTestId('chat-tool-call')).toHaveAttribute('data-tool', 'list_snapshots')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

// Numbered images and filters (M12 follow-up batch B, docs/dev/analyst/refs.md): the
// fake's `[[fake:refs]]` calls sample_captions and count_images, and its answer quotes
// their results, so the reply cites `[[image:1]]` and `[[filter:1]]`. Each becomes a chip
// built from the chat's own numbers, opening beside the chat.
test('analyst refs: numbered images and filters become chips that open beside the chat', async ({ page, request }) => {
  const name = `e2e-refs-${Date.now()}`
  const providerId = await fakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'r1.png')
    await uploadViaApi(request, ds.id, 'r2.png')
    const listed: { id: string; filename: string }[] =
      await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '5' } })).json()
    const image = listed.find((i) => i.filename === 'r1.png')!
    const captioned = listed.find((i) => i.filename === 'r2.png')!
    // r2 is captioned, so the filter (uncaptioned) selects r1 alone, and the sample,
    // shortest caption first, numbers r1 as image 1.
    const put = await request.put(`/api/v1/captions/image/${captioned.id}`, { data: { caption_text: 'a red square', caption_style: 'natural' } })
    expect(put.ok()).toBeTruthy()
    const probe = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })
    expect(probe.status(), await probe.text()).toBe(200)
    expect((await probe.json()).ok).toBe(true)

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:refs]] Which images have no caption?')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await expect(reply.getByTestId('chat-tool-call')).toHaveCount(2)
    // `.first()`: the fake quotes the whole result, which names each number more than once.
    const imageChip = reply.getByTestId('image-ref-1').first()
    await expect(imageChip).toContainText('image 1')
    await expect(imageChip.locator('img')).toHaveAttribute('src', `/api/v1/images/${image.id}/thumbnail`)
    // The filter's words are Crucible's, and its count is live.
    const filterChip = reply.getByTestId('filter-ref-1').first()
    await expect(filterChip).toContainText('1 images · uncaptioned · Open in gallery')

    // The gallery opens beside the chat, on exactly the filter's images: `captioned`
    // goes into the gallery's own caption control rather than the link chip.
    await filterChip.click()
    await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
    await expect(page.getByTestId('chat-messages')).toBeVisible()

    // The image chip opens the image's detail view beside the chat.
    await imageChip.click()
    await expect(page.locator(`img[src^="/api/v1/images/${image.id}/file"]`).first()).toBeVisible()
    await expect(page.getByTestId('chat-messages')).toBeVisible()

    // The numbers are the chat's: a reload draws the same chips.
    await page.reload()
    await expect(page.getByTestId('chat-reply').last().getByTestId('filter-ref-1').first()).toBeVisible()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

// Decision 25 Step 3 (memory and feedback): dropped action reasons and unissued ref
// numbers show under the reply and reach the next request; an invented [[filter:1]]
// stays plain text even after a later turn genuinely issues filter 1.
test('analyst memory & feedback: dropped actions, reply-scoped chips, and history digest', async ({ page, request }) => {
  const name = `e2e-step3-${Date.now()}`
  const providerId = await fakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 's1.png')
    const probe = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })
    expect(probe.status(), await probe.text()).toBe(200)
    expect((await probe.json()).ok).toBe(true)

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)
    const box = page.getByLabel('Message')

    // Turn 1: malformed actions block shows dropped reasons under the reply.
    await box.fill('[[fake:actions-malformed]] Fix these.')
    await box.press('Enter')
    const reply1 = page.getByTestId('chat-reply').nth(0)
    await expect(reply1).toHaveAttribute('data-status', 'complete')
    await expect(reply1.getByTestId('action-card')).toHaveCount(0)
    await expect(reply1.getByTestId('chat-dropped-actions')).toContainText('5 suggestions could not be used')
    await expect(reply1.getByTestId('chat-dropped-actions')).toContainText('unknown action')

    // Turn 2: invented [[filter:1]] and [[image:99]] stay unlinked and show warning.
    const tag2 = `e2e-step3-t2-${Date.now()}`
    await box.fill(`[[fake:invented-ref]] Show them ${tag2}`)
    await box.press('Enter')
    const reply2 = page.getByTestId('chat-reply').nth(1)
    await expect(reply2).toHaveAttribute('data-status', 'complete')
    await expect(reply2.getByTestId('filter-ref-1')).toHaveCount(0)
    await expect(reply2.getByTestId('chat-invalid-refs')).toContainText('filter 1, image 99')

    // Turn 3: [[fake:refs]] genuinely issues filter 1 and image 1.
    const tag3 = `e2e-step3-t3-${Date.now()}`
    await box.fill(`[[fake:refs]] Actually count them ${tag3}`)
    await box.press('Enter')
    const reply3 = page.getByTestId('chat-reply').nth(2)
    await expect(reply3).toHaveAttribute('data-status', 'complete')
    await expect(reply3.getByTestId('filter-ref-1').first()).toBeVisible()
    // Reply 2 STILL has no filter-ref-1 chip (reply-scoped ref ceiling).
    await expect(reply2.getByTestId('filter-ref-1')).toHaveCount(0)

    // Turn 4: follow-up turn carries Turn 3's tool-call digest in history.
    const tag4 = `e2e-step3-t4-${Date.now()}`
    await box.fill(`Go on ${tag4}`)
    await box.press('Enter')
    await expect(page.getByTestId('chat-reply').nth(3)).toHaveAttribute('data-status', 'complete')

    const recorded: Recorded[] = await (await request.get(`${LLM}/_fake/requests`)).json()
    const req2 = recorded.find((q) => JSON.stringify(q.json ?? {}).includes(tag2))
    const req3 = recorded.find((q) => JSON.stringify(q.json ?? {}).includes(tag3))
    const req4 = recorded.find((q) => JSON.stringify(q.json ?? {}).includes(tag4))
    expect(JSON.stringify(req2?.json?.messages)).toContain('5 action suggestions dropped')
    expect(JSON.stringify(req3?.json?.messages)).toContain('[[filter:1]]')
    expect(JSON.stringify(req3?.json?.messages)).toContain('unissued references')
    expect(JSON.stringify(req4?.json?.messages)).toContain('[Tools used:')
    expect(JSON.stringify(req4?.json?.messages)).toContain('count_images -> [[filter:1]]')

    // Reload keeps dropped notice, invalid-ref notice, and reply-scoped chip isolation.
    await page.reload()
    await expect(page.getByTestId('chat-reply').nth(0).getByTestId('chat-dropped-actions')).toBeVisible()
    await expect(page.getByTestId('chat-reply').nth(1).getByTestId('filter-ref-1')).toHaveCount(0)
    await expect(page.getByTestId('chat-reply').nth(1).getByTestId('chat-invalid-refs')).toBeVisible()
    await expect(page.getByTestId('chat-reply').nth(2).getByTestId('filter-ref-1').first()).toBeVisible()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

// Decision 25 Step 5 (better filters): combining a look-for "no" filter, a subfolder, and
// two scores produces one [[filter:N]] chip that opens cleanly in the gallery beside the
// chat; gallery search also matches renamed Image.filename.
test('analyst step 5: combined look-for no + folder + two scores opens in gallery, and search matches filename', async ({ page, request }) => {
  const name = `e2e-step5-${Date.now()}`
  const provRes = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat', send_images: true },
  })
  expect(provRes.status(), await provRes.text()).toBeLessThan(300)
  const providerId: string = (await provRes.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    for (const f of [
      { name: 'red_ep.png', subfolder: 'ep01', buffer: solidPng(220, 20, 20) },
      { name: 'blue_orig.png', subfolder: 'ep01', buffer: solidPng(20, 20, 220) },
      { name: 'blue_root.png', subfolder: '', buffer: solidPng(20, 20, 220) },
    ]) {
      const up = await request.post('/api/v1/images/upload', {
        params: { dataset_id: ds.id, subfolder: f.subfolder },
        multipart: { files: { name: f.name, mimeType: 'image/png', buffer: f.buffer } },
      })
      expect(up.status(), await up.text()).toBe(201)
    }

    // Rename blue_orig.png so filename != original_filename (tests Step 5 search).
    const listed: { id: string; filename: string }[] =
      await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '20' } })).json()
    const blueEp = listed.find((i) => i.filename === 'blue_orig.png')!
    const ren = await request.patch(`/api/v1/images/${blueEp.id}/rename`, {
      data: { new_stem: 'ep01_frame_0042' },
    })
    expect(ren.status(), await ren.text()).toBe(200)

    // Probe tools + logprobs + vision and run a Look For "red" over all 3 images (1 yes, 2 no).
    expect((await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })).status()).toBe(200)
    expect((await request.post(`/api/v1/providers/${providerId}/probe-logprobs`, { data: {} })).status()).toBe(200)
    expect((await request.post(`/api/v1/providers/${providerId}/probe-vision`, { data: {} })).status()).toBe(200)
    const start = await request.post('/api/v1/look-for/runs', {
      data: { dataset_id: ds.id, phrase: 'red', provider_id: providerId, model: 'fake-chat', trial_size: 0 },
    })
    expect(start.status(), await start.text()).toBe(200)
    const runId: string = (await start.json()).run_id
    await expect.poll(async () => {
      const r = await request.get(`/api/v1/look-for/runs/${runId}`)
      const body = await r.json()
      return !body.running && body.yes === 1 && body.no === 2
    }, { timeout: 30_000 }).toBe(true)

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:narrow-filter]] Narrow the non-red images in ep01 with two scores.')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await expect(reply.getByTestId('chat-tool-call')).toHaveCount(2)
    // Filter 1 = yeses, Filter 2 = noes, Filter 3 = combined (look-for no + ep01 + 2 scores).
    const combinedChip = reply.getByTestId('filter-ref-3').first()
    await expect(combinedChip).toContainText('aesthetic score ≥ 7')
    await expect(combinedChip).toContainText('blur score ≥ 120')
    await expect(combinedChip).toContainText('in "ep01" and below')
    await expect(combinedChip).toContainText('answered no by looking for "red"')

    // Clicking the combined chip opens the gallery beside the chat with every filter applied
    // and no error toast.
    await combinedChip.click()
    await expect(page.getByTestId('link-filter')).toContainText('answered no by looking for "red"')
    await expect(page.getByText('That link\'s filter could not be applied')).toHaveCount(0)
    // Both score chips are populated (open Filters panel if unpinned, or check remove buttons).
    const removeScoreBtns = page.locator('[title="Remove filter"]')
    if ((await removeScoreBtns.count()) === 0) {
      await page.getByRole('button', { name: /Filters/ }).click()
    }
    await expect(page.getByText(/Aesthetic ≥ 7/)).toBeVisible()
    await expect(page.getByText(/Blur ≥ 120/)).toBeVisible()

    // Clearing filters and searching by the renamed `filename` finds ep01_frame_0042.png.
    await page.getByRole('button', { name: 'Clear all filters' }).click()
    // Also clear subfolder if still active by clicking All Images in sidebar, or search inside ep01.
    const searchBox = page.getByPlaceholder('Search filename or caption…')
    await searchBox.fill('ep01_frame_0042')
    await expect(page.getByTestId('gallery-tile')).toHaveCount(1)
    await expect(page.getByTestId('gallery-tile').first()).toContainText('ep01_frame_0042')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

// Built-in user documentation tools (`search_docs`, `read_doc`), `[[doc:slug#anchor]]`
// chips, and the in-app DocViewerModal with internal cross-link navigation.
test('analyst docs: search_docs and read_doc cite clickable chips that open DocViewerModal', async ({ page, request }) => {
  const name = `e2e-docs-${Date.now()}`
  const providerId = await fakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'd1.png')
    const probe = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })
    expect(probe.status(), await probe.text()).toBe(200)
    expect((await probe.json()).ok).toBe(true)

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await page.getByLabel('Provider').selectOption({ label: name })
    await expect(page.getByLabel('Provider')).toHaveValue(providerId)

    const box = page.getByLabel('Message')
    await box.fill('[[fake:docs]] How does delimiter mode work?')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')

    const calls = reply.getByTestId('chat-tool-call')
    await expect(calls).toHaveCount(2)
    await expect(calls.nth(0)).toHaveAttribute('data-tool', 'search_docs')
    await expect(calls.nth(0)).toHaveAttribute('data-status', 'ok')
    await expect(calls.nth(0).locator('summary')).toHaveText('Searched the docs for “delimiter mode”')
    await expect(calls.nth(1)).toHaveAttribute('data-tool', 'read_doc')
    await expect(calls.nth(1)).toHaveAttribute('data-status', 'ok')
    await expect(calls.nth(1).locator('summary')).toHaveText('Read the captioning docs (delimiter-mode)')

    // Valid doc references (including `.md` + mixed case) become clickable chips;
    // backticked refs stay literal inside <code>; unknown doc ref gets doc-specific warning.
    const docChips = reply.getByTestId('doc-ref-captioning--delimiter-mode')
    await expect(docChips).toHaveCount(2)
    await expect(docChips.first()).toHaveText('AI Captioning · Delimiter mode')
    await expect(reply.locator('code', { hasText: '[[doc:captioning]]' })).toBeVisible()
    await expect(reply).not.toContainText('#crucible-doc-')
    await expect(reply.getByTestId('doc-ref-no-such-page')).toHaveCount(0)
    await expect(reply).toContainText('[[doc:no-such-page]]')
    await expect(reply.getByTestId('chat-invalid-refs')).toContainText('Unknown guide links (left unlinked): no-such-page.')
    await expect(reply.getByTestId('chat-invalid-refs')).not.toContainText('Referenced numbers')

    // Relative `.md` links copied into a reply open DocViewerModal in place instead of a dead tab.
    await reply.getByRole('link', { name: 'LLM Providers' }).click()
    const docModal = page.getByTestId('doc-viewer-modal')
    await expect(docModal).toBeVisible()
    await expect(docModal.getByTestId('doc-viewer-title')).toHaveText(/LLM Providers/i)
    await docModal.getByRole('button', { name: 'Close', exact: true }).click()
    await expect(docModal).toHaveCount(0)

    // Clicking the chip opens DocViewerModal on AI Captioning, targeting Delimiter mode.
    await docChips.first().click()
    await expect(docModal).toBeVisible()
    await expect(docModal.getByTestId('doc-viewer-title')).toHaveText('AI Captioning')
    await expect(docModal.locator('h2#delimiter-mode')).toHaveText('Delimiter mode')
    await expect(docModal.getByTestId('doc-viewer-section-select')).toHaveValue('delimiter-mode')

    // Text selection survives highlight fade without DOM remount.
    const selStats = await page.evaluate(async () => {
      const p = document.querySelector('[data-testid="doc-viewer-body"] p')
      if (!p) return { before: 0, after: 0, connected: false }
      const r = document.createRange()
      r.selectNodeContents(p)
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(r)
      const before = sel?.toString().length ?? 0
      await new Promise((resolve) => setTimeout(resolve, 1900))
      return { before, after: window.getSelection()?.toString().length ?? 0, connected: p.isConnected }
    })
    expect(selStats.before).toBeGreaterThan(0)
    expect(selStats.after).toBe(selStats.before)
    expect(selStats.connected).toBe(true)

    // Pressing Enter on an internal `.md` link navigates in place and keeps focus inside the modal.
    const internalLink = docModal.getByRole('link', { name: 'Caption models' })
    await internalLink.focus()
    await page.keyboard.press('Enter')
    await expect(docModal.getByTestId('doc-viewer-title')).toHaveText(/Caption models/i)
    await expect(docModal.getByTestId('doc-viewer-back')).toBeVisible()
    await expect.poll(() =>
      page.evaluate(() => Boolean(document.activeElement?.closest('[role="dialog"]'))),
    ).toBe(true)

    // Back returns to AI Captioning and Close dismisses the modal.
    await docModal.getByTestId('doc-viewer-back').click()
    await expect(docModal.getByTestId('doc-viewer-title')).toHaveText('AI Captioning')
    await docModal.getByRole('button', { name: 'Close', exact: true }).click()
    await expect(docModal).toHaveCount(0)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
