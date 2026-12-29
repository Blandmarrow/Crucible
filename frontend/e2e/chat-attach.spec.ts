import { test, expect, type APIRequestContext } from '@playwright/test'
import { clickBarAction, createDatasetViaApi, filtersButton, openFilters, uploadViaApi } from './helpers'

// F2: images attached to an analyst chat message, from the gallery's selection bar and
// the image detail page, against the fake LLM (backend/tests/fake_llm.py). The model
// passes the vision check first, so the images are really sent.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function setup(request: APIRequestContext, count: number) {
  const stamp = `${Date.now()}-${Math.floor(Math.random() * 1e4)}`
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-attach-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const probe = await request.post(`/api/v1/providers/${providerId}/probe-vision`, { data: {} })
  expect(probe.status(), await probe.text()).toBeLessThan(300)
  const ds = await createDatasetViaApi(request, `e2e-attach-${stamp}`)
  for (let i = 0; i < count; i++) await uploadViaApi(request, ds.id, `att${i}.png`)
  const imgs: { id: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
  ).json()
  expect(imgs).toHaveLength(count)
  const c = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
  expect(c.status(), await c.text()).toBe(201)
  const chatId: string = (await c.json()).id
  return { ds, imgs, providerId, chatId }
}

test('gallery: attach two images, see them in the preview, send them', async ({ page, request }) => {
  const { ds, providerId, chatId } = await setup(request, 2)
  try {
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('select-all-btn').click()
    await expect(page.getByText('2 selected')).toBeVisible()
    await clickBarAction(page, 'Ask the analyst')

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const chat = panes.nth(1)
    await expect(chat.getByTestId('chat-attachment')).toHaveCount(2)
    await expect(chat.getByTestId('chat-attachments')).toContainText('2 / 8')

    await chat.getByRole('button', { name: 'What gets sent' }).click()
    const dialog = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(dialog.getByTestId('context-image')).toHaveCount(2)
    await dialog.getByRole('button', { name: 'Close' }).click()

    await chat.getByLabel('Message').fill('What do these two have in common?')
    await chat.getByRole('button', { name: 'Send' }).click()
    await expect(chat.getByTestId('chat-user-attachments')).toBeVisible()
    await expect(chat.getByTestId('chat-attachment')).toHaveCount(0)
    await expect(chat.getByTestId('chat-user-attachments').locator('img')).toHaveCount(2)

    await expect.poll(async () => {
      const detail = await (await request.get(`/api/v1/chats/${chatId}`)).json()
      const user = detail.messages.find((m: { role: string }) => m.role === 'user')
      return user?.attachments?.length ?? 0
    }, { timeout: 30_000 }).toBe(2)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('detail page: the button attaches the image to the chat beside', async ({ page, request }) => {
  const { ds, imgs, providerId } = await setup(request, 1)
  try {
    await page.goto(`/datasets/${ds.id}/image/${imgs[0].id}`)
    const askBtn = page.getByTestId('ask-analyst-button')
    const guideBtn = page.getByRole('button', { name: 'About Image Detail' })
    await expect(askBtn).toBeVisible()
    await expect(guideBtn).toBeVisible()
    // Ask the analyst sits immediately to the left of the ? Guide button.
    const isDirectlyBeforeGuide = await askBtn.evaluate((el) => {
      const next = el.nextElementSibling
      return !!next?.querySelector('button[aria-label="About Image Detail"]')
    })
    expect(isDirectlyBeforeGuide).toBe(true)

    await askBtn.click()
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    await expect(panes.nth(1).getByTestId('chat-attachment')).toHaveCount(1)
    await expect(panes.nth(1).getByTestId('chat-attachments')).toContainText('1 / 8')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('gallery: attach the active gallery filter to chat, preview, send, and round-trip', async ({ page, request }) => {
  const { ds, providerId, chatId } = await setup(request, 2)
  try {
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByLabel('Captions').selectOption('false')
    await expect(page.getByTestId('ask-analyst-filter')).toBeVisible()
    await page.getByTestId('ask-analyst-filter').click()

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const chat = panes.nth(1)
    await expect(chat.getByTestId('chat-attached-filter')).toBeVisible()
    await expect(chat.getByTestId('chat-attached-filter')).toContainText('Uncaptioned')

    await chat.getByRole('button', { name: 'What gets sent' }).click()
    const dialog = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(dialog.getByTestId('context-preview')).toContainText('Attached filter: [[filter:1]]')
    await dialog.getByRole('button', { name: 'Close' }).click()

    await chat.getByLabel('Message').fill('Why are these uncaptioned?')
    await chat.getByRole('button', { name: 'Send' }).click()
    await expect(chat.getByTestId('chat-attached-filter')).toHaveCount(0)
    await expect(chat.getByTestId('chat-user-attached-filter')).toBeVisible()

    await expect.poll(async () => {
      const detail = await (await request.get(`/api/v1/chats/${chatId}`)).json()
      const user = detail.messages.find((m: { role: string }) => m.role === 'user')
      return user?.attached_filter ?? null
    }, { timeout: 30_000 }).toBe(1)

    await expect(chat.getByTestId('chat-user-attached-filter').getByTestId('filter-ref-1')).toBeVisible()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('gallery: attached filter privacy warning, clean ContextDialog, blank-search guard, and detach', async ({ page, request }) => {
  const { ds, providerId, chatId } = await setup(request, 2)
  try {
    // Turn off file_names so attaching a search filter triggers the privacy warning.
    const patch = await request.patch(`/api/v1/chats/${chatId}`, {
      data: {
        privacy: {
          numbers: true, identity: true, notes: true, tags: true,
          captions: true, file_names: false, sources: true, prompts: true, images: false,
        },
      },
    })
    expect(patch.status(), await patch.text()).toBe(200)

    await page.goto(`/datasets/${ds.id}/gallery`)
    const search = page.getByPlaceholder('Search filename or caption…')

    // Whitespace-only search must not offer Ask the analyst.
    await search.fill('   ')
    await expect(page.getByTestId('ask-analyst-filter')).toHaveCount(0)

    await search.fill('att0')
    await expect(page.getByTestId('ask-analyst-filter')).toBeVisible()
    await page.getByTestId('ask-analyst-filter').click()

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const chat = panes.nth(1)
    await expect(chat.getByTestId('chat-attached-filter')).toBeVisible()
    await expect(chat.getByTestId('chat-filter-privacy-warning')).toContainText('File names')

    await chat.getByRole('button', { name: 'What gets sent' }).click()
    const dialog = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(dialog.getByTestId('context-filter-privacy-warning')).toContainText('File names')
    // Unchecked File names box must not render a misleading "0 items, 0 chars" suffix.
    const fileNamesRow = dialog.locator('label', { hasText: 'File names' })
    await expect(fileNamesRow).not.toContainText('0 items, 0 chars')
    await dialog.getByRole('button', { name: 'Close' }).click()

    // Detaching the chip removes it from the composer.
    await chat.getByRole('button', { name: 'Remove attached filter' }).click()
    await expect(chat.getByTestId('chat-attached-filter')).toHaveCount(0)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('gallery: clicking sent filter-ref chip round-trips widened filters back into Gallery', async ({ page, request }) => {
  const { ds, providerId } = await setup(request, 2)
  try {
    await page.goto(`/datasets/${ds.id}/gallery`)
    const panel = await openFilters(page)
    await panel.getByRole('combobox', { name: 'Quality', exact: true }).selectOption('is_blurry')
    await panel.getByPlaceholder('Objects: cat, dog…').fill('fox')
    await expect(filtersButton(page)).toHaveText(/^Filters · 2$/)
    await page.keyboard.press('Escape')

    await expect(page.getByTestId('ask-analyst-filter')).toBeVisible()
    await page.getByTestId('ask-analyst-filter').click()

    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const gallery = panes.nth(0)
    const chat = panes.nth(1)

    await chat.getByLabel('Message').fill('Check these blurry foxes')
    await chat.getByRole('button', { name: 'Send' }).click()
    const refChip = chat.getByTestId('chat-user-attached-filter').getByTestId('filter-ref-1')
    await expect(refChip).toBeVisible({ timeout: 30_000 })

    // Clear filters in Gallery, then click the sent filter chip to verify round-trip restore.
    await gallery.getByRole('button', { name: 'Clear all filters' }).click()
    await expect(filtersButton(gallery)).toHaveText(/^Filters$/)

    await refChip.click()
    await expect(gallery.getByRole('button', { name: 'Remove filter: Flagged: blurry' })).toBeVisible()
    await expect(gallery.getByRole('button', { name: 'Remove filter: Objects: fox' })).toBeVisible()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
