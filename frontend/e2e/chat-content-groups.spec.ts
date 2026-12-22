import { test, expect, type APIRequestContext } from '@playwright/test'
import { execFileSync } from 'child_process'
import { clickBarAction, createDatasetViaApi, e2eDbPath, uploadViaApi } from './helpers'

// Decision 24 (Stage 5b): analyst visual search (`search_visual`), custom content-group
// confirmation card (`crucible-content-groups`), gallery sync, one-click Undo, stale
// Confirm/Undo refusals, Save-only fallback, and the CPU CLIP text setting.
// Works both torch-free (CI) and with torch/open_clip installed locally.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

/** `{image id: cluster}`: orthogonal unit vectors on axis 0/1/2 as 768 float16s. */
function plantOrthogonalVectors(db: string, rows: Record<string, number>) {
  const py = `import json, sqlite3, struct, sys
c = sqlite3.connect(sys.argv[1])
for iid, axis in json.loads(sys.argv[2]).items():
    v = [0.0] * 768
    v[axis] = 1.0
    blob = struct.pack('<768e', *v)
    c.execute('update images set clip_embedding = ? where id = ?', (blob, iid))
c.commit()`
  const python = process.platform === 'win32' ? 'python' : 'python3'
  execFileSync(python, ['-I', '-c', py, db, JSON.stringify(rows)])
}

async function createFakeProvider(request: APIRequestContext, name: string): Promise<string> {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const toolsProbe = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })
  expect(toolsProbe.status(), await toolsProbe.text()).toBeLessThan(300)
  expect((await toolsProbe.json()).ok).toBe(true)
  const visionProbe = await request.post(`/api/v1/providers/${providerId}/probe-vision`, { data: {} })
  expect(visionProbe.status(), await visionProbe.text()).toBeLessThan(300)
  expect((await visionProbe.json()).ok).toBe(true)
  return providerId
}

test('analyst visual search, custom content groups confirm, gallery sync, undo, and stale refusals', async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const name = `e2e-chat-cg-${stamp}`
  const providerId = await createFakeProvider(request, name)
  try {
    const ds = await createDatasetViaApi(request, name)
    const filenames = [
      ...Array.from({ length: 12 }, (_, i) => `a${String(i).padStart(2, '0')}.png`),
      ...Array.from({ length: 12 }, (_, i) => `b${String(i).padStart(2, '0')}.png`),
      ...Array.from({ length: 8 }, (_, i) => `c${String(i).padStart(2, '0')}.png`),
    ]
    for (const f of filenames) await uploadViaApi(request, ds.id, f)

    const listed: { id: string; filename: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '100' } })
    ).json()
    expect(listed).toHaveLength(32)
    const vectors: Record<string, number> = {}
    for (const img of listed) {
      vectors[img.id] = img.filename.startsWith('a') ? 0 : img.filename.startsWith('b') ? 1 : 2
    }
    plantOrthogonalVectors(e2eDbPath(ds.folder_path), vectors)

    const createdChat = await request.post(`/api/v1/datasets/${ds.id}/chats`, {
      data: { provider_id: providerId },
    })
    expect(createdChat.status(), await createdChat.text()).toBe(201)

    const contentSummary: { clip_text_available: boolean } = await (
      await request.get('/api/v1/content-groups/', { params: { dataset_id: ds.id } })
    ).json()

    // Open Gallery, select a00.png then b00.png (so image:1 = a00.png, image:2 = b00.png),
    // and open the analyst chat beside it.
    await page.goto(`/datasets/${ds.id}/gallery`)
    const initialTiles = page.getByTestId('gallery-tile')
    await expect(initialTiles).toHaveCount(32)
    await page.getByTestId('select-a00.png').click()
    await page.getByTestId('select-b00.png').click()
    await clickBarAction(page, 'Ask the analyst')

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const gallery = panes.nth(0)
    const chat = panes.nth(1)

    const groupSelect = gallery.getByTestId('content-group-select')
    await expect(groupSelect).toBeDisabled()
    await expect(groupSelect.locator('option:checked')).toHaveText('Not grouped yet')

    // Turn 1: visual search via example image 1 (torch-free).
    await expect(chat.getByTestId('chat-attachment')).toHaveCount(2)
    const box = chat.getByLabel('Message')
    await box.fill('[[fake:search-visual]] Find images like image 1')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply1 = chat.getByTestId('chat-reply').last()
    await expect(reply1).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const toolCall = reply1.locator('[data-testid="chat-tool-call"][data-tool="search_visual"][data-status="ok"]')
    await expect(toolCall).toHaveCount(1)
    await expect(toolCall.locator('summary')).toHaveText('Searched visually with example images')
    await toolCall.locator('summary').click()
    await expect(toolCall.locator('pre')).toContainText('12 matches at strictness=balanced')
    await expect(toolCall.locator('pre')).toContainText('CLIP-estimated visual match')

    // Turn 2: custom content-groups proposal card (example-only, torch-free).
    await box.fill('[[fake:content-groups]] Create Alpha and Beta from these examples')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply2 = chat.getByTestId('chat-reply').nth(1)
    await expect(reply2).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    await expect(reply2).not.toContainText('crucible-content-groups')

    const card2 = reply2.getByTestId('action-card')
    await expect(card2).toHaveCount(1)
    await expect(card2).toContainText('Create 2 custom content groups')
    await expect(card2.getByTestId('action-thumbnails').locator('img')).toHaveCount(2)
    const applySelect = card2.getByLabel('Action')
    await expect(applySelect).toHaveValue('save_and_regroup')
    await expect(applySelect.locator('option[value="save_and_regroup"]')).toHaveText('Save & Regroup')
    await expect(applySelect.locator('option[value="save_only"]')).toHaveText('Save only')
    await expect(card2.getByTestId('action-snapshot-plan')).toContainText('No snapshot needed')

    // Confirm stale refusal: save draft group "Gamma" out-of-band before clicking Confirm.
    const gammaPut = await request.put('/api/v1/content-groups/custom', {
      data: {
        dataset_id: ds.id,
        groups: [{ name: 'Gamma', phrases: [], exclude_phrases: [], example_image_ids: [], enabled: true }],
        strictness: 'balanced',
        independent: false,
      },
    })
    expect(gammaPut.status(), await gammaPut.text()).toBe(200)

    await card2.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByText(/Your custom content groups changed since the card was shown/)).toBeVisible()
    await expect(card2).toHaveAttribute('data-status', 'pending')
    // Wait for the failed Confirm's settled preview refresh to land.
    await expect(card2).toContainText('Result: 3 custom groups (3 enabled)')

    // Clear "Gamma" cleanly (deleting the saved custom config row) and reload so the
    // card's preview refreshes to the clean initial state.
    const cleared = await request.delete('/api/v1/content-groups/', {
      params: { dataset_id: ds.id, clear_saved: 'true' },
    })
    expect(cleared.status(), await cleared.text()).toBe(200)
    await page.reload()

    await expect(panes).toHaveCount(2)
    const card2Fresh = chat.getByTestId('chat-reply').nth(1).getByTestId('action-card')
    await expect(card2Fresh).toContainText('Result: 2 custom groups (2 enabled)')

    // Confirm (Save & Regroup) succeeds and syncs the Gallery pane.
    await card2Fresh.getByRole('button', { name: 'Confirm' }).click()
    await expect(card2Fresh).toHaveAttribute('data-status', 'done')
    await expect(card2Fresh.getByTestId('action-summary')).toContainText(
      'Saved 2 custom content groups (2 enabled) and regrouped 32 images.',
    )

    await expect(groupSelect).toBeEnabled()
    await expect(groupSelect.locator('option', { hasText: 'Alpha (12)' })).toHaveCount(1)
    await expect(groupSelect.locator('option', { hasText: 'Beta (12)' })).toHaveCount(1)
    await expect(groupSelect.locator('option', { hasText: 'Other / Unmatched (8)' })).toHaveCount(1)

    await groupSelect.selectOption({ label: 'Alpha (12)' })
    const galleryTiles = gallery.getByTestId('gallery-tile')
    await expect(galleryTiles).toHaveCount(12)
    for (const tileText of await galleryTiles.allTextContents()) {
      expect(tileText).toMatch(/a\d\d\.png/)
    }

    // Undo happy path restores the ungrouped state and refreshes Gallery back to all 32 tiles.
    await card2Fresh.getByRole('button', { name: 'Undo' }).click()
    await expect(card2Fresh).toHaveAttribute('data-status', 'undone')
    await expect(card2Fresh.getByTestId('action-undone')).toContainText(
      'Removed the saved custom content groups added by this action and cleared the active grouping.',
    )
    await expect(groupSelect).toBeDisabled()
    await expect(groupSelect.locator('option:checked')).toHaveText('Not grouped yet')
    await expect(galleryTiles).toHaveCount(32)

    // Turn 3: Confirm again, manually edit via "Edit groups…", and verify Undo refusal.
    const boxFresh = chat.getByLabel('Message')
    await boxFresh.fill('[[fake:content-groups]] Recreate Alpha and Beta')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply3 = chat.getByTestId('chat-reply').nth(2)
    await expect(reply3).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card3 = reply3.getByTestId('action-card')
    await card3.getByRole('button', { name: 'Confirm' }).click()
    await expect(card3).toHaveAttribute('data-status', 'done')

    await card3.getByTestId('action-edit-content-groups').click()
    const modal = page.getByRole('dialog', { name: 'Content groups' })
    await expect(modal).toBeVisible()
    await expect(modal.getByTestId('content-mode-custom')).toHaveAttribute('aria-pressed', 'true')
    await expect(modal.getByTestId('custom-group-row')).toHaveCount(2)
    await expect(modal.getByLabel('Group 1 name')).toHaveValue('Alpha')
    await modal.getByLabel('Group 1 name').fill('Alpha edited')

    const draftSaved = page.waitForResponse(
      (r) => r.url().includes('/api/v1/content-groups/custom') && r.request().method() === 'PUT',
    )
    await modal.getByRole('button', { name: 'Save draft' }).click()
    expect((await draftSaved).status()).toBe(200)
    await expect(page.getByText('Custom group settings saved')).toBeVisible()
    await modal.getByRole('button', { name: 'Cancel' }).click()
    await expect(modal).toBeHidden()

    await card3.getByRole('button', { name: 'Undo' }).click()
    await expect(page.getByText(/Your custom content groups were edited manually after this action ran/)).toBeVisible()
    await expect(card3).toHaveAttribute('data-status', 'done')

    // Turn 4: phrase-only proposal verifies Save-only path both with and without CLIP text.
    await boxFresh.fill('[[fake:content-groups-phrases]] Add a Sunsets phrase group')
    await chat.getByRole('button', { name: 'Send' }).click()

    const reply4 = chat.getByTestId('chat-reply').nth(3)
    await expect(reply4).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card4 = reply4.getByTestId('action-card')
    await expect(card4).toContainText('Create custom content group "Sunsets"')
    const apply4 = card4.getByLabel('Action')
    if (contentSummary.clip_text_available) {
      await expect(apply4.locator('option[value="save_and_regroup"]')).toHaveCount(1)
      await apply4.selectOption('save_only')
    } else {
      await expect(apply4).toHaveValue('save_only')
      await expect(apply4.locator('option[value="save_and_regroup"]')).toHaveCount(0)
      await expect(card4).toContainText('Save & Regroup is unavailable:')
    }
    await card4.getByRole('button', { name: 'Confirm' }).click()
    await expect(card4).toHaveAttribute('data-status', 'done')
    await expect(card4.getByTestId('action-summary')).toContainText(
      'Saved 3 custom content groups (3 enabled) without regrouping.',
    )
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`).catch(() => {})
  }
})

test('CLIP text queries on CPU setting persists in Settings -> Analyst', async ({ page, request }) => {
  const before: { clip_text_on_cpu?: boolean } = await (
    await request.get('/api/v1/settings/thresholds')
  ).json()
  if (before.clip_text_on_cpu) {
    const reset = await request.patch('/api/v1/settings/thresholds', { data: { clip_text_on_cpu: false } })
    expect(reset.status(), await reset.text()).toBe(200)
  }

  try {
    await page.goto('/settings')
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()

    const toggle = page.getByLabel('Run CLIP text queries on CPU')
    await expect(toggle).not.toBeChecked()

    const patched = page.waitForResponse(
      (r) => r.url().includes('/api/v1/settings/thresholds') && r.request().method() === 'PATCH',
    )
    await toggle.check()
    expect((await patched).status()).toBe(200)
    await expect(toggle).toBeChecked()

    const saved: { clip_text_on_cpu: boolean } = await (
      await request.get('/api/v1/settings/thresholds')
    ).json()
    expect(saved.clip_text_on_cpu).toBe(true)

    await page.reload()
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()
    await expect(page.getByLabel('Run CLIP text queries on CPU')).toBeChecked()
  } finally {
    await request.patch('/api/v1/settings/thresholds', { data: { clip_text_on_cpu: false } }).catch(() => {})
  }
})
