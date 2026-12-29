import { test, expect, type Locator } from '@playwright/test'
import { createDatasetViaApi, expandFinding, uploadViaApi } from './helpers'

/** In narrow split panes (<560px) the thread list collapses behind the `Chats` toggle. */
async function pickChatInPane(chatPane: Locator, title: string) {
  await expect(chatPane.getByLabel('Chat title')).toBeVisible()
  const toggle = chatPane.getByTestId('chat-threads-toggle')
  if (await toggle.isVisible()) {
    await toggle.click()
  }
  await chatPane.getByRole('button', { name: new RegExp(`^${title}`) }).click()
}

// "Open the analyst beside" (M12 phase 2e): the chat opens in a pane next to the page,
// stays there while the other pane follows the sidebar, is focused rather than stacked
// when asked for again, and comes back with the layout after a reload, still on the
// chat that pane was showing. See docs/dev/analyst/chat-ui.md § Open beside.

test('the analyst opens beside the page and survives a reload', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'b1.png')
  for (const title of ['First chat', 'Second chat']) {
    const r = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { title } })
    expect(r.status(), await r.text()).toBe(201)
  }

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const chatPane = panes.nth(1)
  await expect(chatPane.getByLabel('Chat title')).toBeVisible()

  // This pane picks its own chat (opening the narrow-pane Chats toggle when collapsed).
  await pickChatInPane(chatPane, 'First chat')
  await expect(chatPane.getByLabel('Chat title')).toHaveValue('First chat')

  // The left pane follows the sidebar; the chat stays.
  await page.getByRole('link', { name: 'Stats' }).click()
  // Each pane header's first select is its page.
  await expect(panes.nth(0).getByRole('combobox').first()).toHaveValue('stats')
  await expect(chatPane.getByRole('combobox').first()).toHaveValue('chat')
  await expect(chatPane.getByLabel('Chat title')).toHaveValue('First chat')

  // Asked for again, the open chat is focused, not stacked.
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  await expect(panes).toHaveCount(2)
  await expect(chatPane).toHaveAttribute('data-active', 'true')

  // A reload brings the layout back, on the chat this pane was showing.
  await page.waitForTimeout(400) // the layout is saved a moment after the last change
  await page.reload()
  await expect(panes).toHaveCount(2)
  await expect(panes.nth(1).getByLabel('Chat title')).toHaveValue('First chat')
})

test('the Health page asks the analyst beside itself', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-health-${Date.now()}`)
  await uploadViaApi(request, ds.id, 'h1.png')

  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByRole('button', { name: 'Ask the analyst' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  await expect(panes.nth(0).getByRole('heading', { name: 'Health', exact: true })).toBeVisible()
  await expect(panes.nth(1).getByRole('combobox').first()).toHaveValue('chat')
})

test('split view steps aside for Settings, even restored from a reload', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-settings-${Date.now()}`)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  await expect(page.getByTestId('pane-leaf')).toHaveCount(2)
  await page.waitForTimeout(400)
  await page.goto('/settings')
  await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible()
  await expect(page.getByTestId('pane-leaf')).toHaveCount(0)
  // Back to a dataset page, the split view and its chat are there again.
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByTestId('pane-leaf')).toHaveCount(2)
})

test('the sidebar opens beside the routed pane, never over it', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-anchor-${Date.now()}`)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  // The right pane, now active, moves to Stats; the chat is asked for again.
  await panes.nth(1).getByRole('combobox').first().selectOption('stats')
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  await expect(panes.nth(0).getByRole('combobox').first()).toHaveValue('gallery')
  await expect(panes.nth(1).getByRole('combobox').first()).toHaveValue('chat')
})

test('asked for with split view off, the analyst brings the arranged panes back', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-kept-${Date.now()}`)
  for (const title of ['First chat', 'Second chat']) {
    const r = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { title } })
    expect(r.status(), await r.text()).toBe(201)
  }
  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  // Three panes: the gallery, the chat on a chosen chat, and Stats split off it.
  await pickChatInPane(panes.nth(1), 'First chat')
  await panes.nth(1).getByTitle('Split horizontal (side by side)').click()
  await expect(panes).toHaveCount(3)
  await panes.nth(2).getByRole('combobox').first().selectOption('stats')

  await page.getByTitle('Exit split view').click()
  await expect(panes).toHaveCount(0)
  // The arrangement comes back, with the chat pane focused on the chat it was showing:
  // it used to be replaced by a fresh two-pane split, and the saved layout with it.
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  await expect(panes).toHaveCount(3)
  await expect(panes.nth(0).getByRole('combobox').first()).toHaveValue('gallery')
  await expect(panes.nth(1).getByLabel('Chat title')).toHaveValue('First chat')
  await expect(panes.nth(1)).toHaveAttribute('data-active', 'true')
  await expect(panes.nth(2).getByRole('combobox').first()).toHaveValue('stats')
})

test('on the routed chat page the button opens nothing, and the chat carries into split view', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-routed-${Date.now()}`)
  for (const title of ['First chat', 'Second chat']) {
    const r = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { title } })
    expect(r.status(), await r.text()).toBe(201)
  }
  await page.goto(`/datasets/${ds.id}/chat`)
  await page.getByRole('button', { name: /^First chat/ }).click()
  await expect(page.getByLabel('Chat title')).toHaveValue('First chat')

  // Already reading this chat: no second one beside it.
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  await expect(page.getByTestId('pane-leaf')).toHaveCount(0)
  await expect(page.getByLabel('Chat title')).toHaveValue('First chat')

  // Turning split view on keeps the chat being read, in the first pane, and a reload
  // keeps it too, though the route carries no chat id.
  await page.getByTitle('Enter split view').click()
  const first = page.getByTestId('pane-leaf').first()
  await expect(first.getByLabel('Chat title')).toHaveValue('First chat')
  await page.waitForTimeout(400)
  await page.reload()
  await expect(page.getByTestId('pane-leaf').first().getByLabel('Chat title')).toHaveValue('First chat')
})

// The first pane is the routed one. A dataset opened inside it (a card on its Datasets
// page, its header's dataset picker) moves the URL, so the sidebar, which reads the
// dataset from the URL, follows it, and a reload keeps it there.
test('the sidebar follows a dataset opened in the first pane', async ({ page, request }) => {
  const one = await createDatasetViaApi(request, `e2e-beside-one-${Date.now()}`)
  const two = await createDatasetViaApi(request, `e2e-beside-two-${Date.now()}`)
  // Only the sidebar links to a dataset's Stats page.
  const sidebarOn = (id: string) => page.locator(`a[href="/datasets/${id}/stats"]`)

  await page.goto(`/datasets/${one.id}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)

  // The first pane goes to Datasets from its own header, then opens the other dataset.
  await panes.nth(0).getByRole('combobox').first().selectOption('datasets')
  await expect(page).toHaveURL(/\/datasets$/)
  await expect(sidebarOn(one.id)).toHaveCount(0)
  await panes.nth(0).getByTestId(`dataset-card-${two.id}`).getByRole('heading').click()
  await expect(page).toHaveURL(new RegExp(`/datasets/${two.id}/gallery$`))
  await expect(sidebarOn(two.id)).toBeVisible()
  // The chat beside stays on its own dataset.
  await expect(panes.nth(1).getByRole('combobox').nth(1)).toHaveValue(one.id)

  // The first pane's dataset picker moves the URL too.
  await panes.nth(0).getByRole('combobox').nth(1).selectOption(one.id)
  await expect(page).toHaveURL(new RegExp(`/datasets/${one.id}/gallery$`))
  await expect(sidebarOn(one.id)).toBeVisible()
  await panes.nth(0).getByRole('combobox').nth(1).selectOption(two.id)
  await expect(sidebarOn(two.id)).toBeVisible()

  // A reload rebuilds the first pane from the URL, which now names the dataset the pane
  // showed (before the fix it still named the first one, and the pane went back there).
  await page.waitForTimeout(400) // the layout is saved a moment after the last change
  await page.reload()
  await expect(panes).toHaveCount(2)
  await expect(panes.nth(0).getByRole('combobox').nth(1)).toHaveValue(two.id)
  await expect(sidebarOn(two.id)).toBeVisible()
})

// Closing the first pane makes the chat pane the routed one. The URL moves to it, and
// that move is not synced back: a sync would seed the chat last opened in routed mode
// over the one this pane picked.
test('closing the first pane leaves the chat beside on its own chat', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-close-${Date.now()}`)
  for (const title of ['First chat', 'Second chat']) {
    const r = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { title } })
    expect(r.status(), await r.text()).toBe(201)
  }
  // Routed mode remembers "First chat" as this dataset's open chat.
  await page.goto(`/datasets/${ds.id}/chat`)
  await page.getByRole('button', { name: /^First chat/ }).click()
  await expect(page.getByLabel('Chat title')).toHaveValue('First chat')

  await page.goto(`/datasets/${ds.id}/gallery`)
  await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  await pickChatInPane(panes.nth(1), 'Second chat')
  await expect(panes.nth(1).getByLabel('Chat title')).toHaveValue('Second chat')

  await panes.nth(0).getByTitle('Close pane').click()
  await expect(panes).toHaveCount(1)
  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/chat$`))
  await expect(panes.nth(0).getByLabel('Chat title')).toHaveValue('Second chat')
})

// A finding's "Open in gallery" in the first pane carries a one-shot filter link. The
// URL moving to the gallery must not strip it before the gallery applies it.
test('a filter link opened in the first pane survives its own URL change', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-beside-link-${Date.now()}`)
  const short = await uploadViaApi(request, ds.id, 'short.png')
  const long = await uploadViaApi(request, ds.id, 'long.png')
  const listed = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
  const idOf = (name: string) => listed.find((i: { filename: string }) => i.filename === name).id
  await request.put(`/api/v1/captions/image/${idOf(short)}`, { data: { caption_text: 'fox' } })
  await request.put(`/api/v1/captions/image/${idOf(long)}`, {
    data: { caption_text: 'a red fox standing in deep snow beside a frozen river at dusk' },
  })

  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByRole('button', { name: 'Ask the analyst' }).click()
  const panes = page.getByTestId('pane-leaf')
  await expect(panes).toHaveCount(2)
  const shortRow = panes.nth(0).getByTestId('finding-short_captions')
  await expandFinding(shortRow)
  await shortRow.getByRole('button', { name: 'Open in gallery: Very short captions' }).click()

  await expect(page).toHaveURL(new RegExp(`/datasets/${ds.id}/gallery$`))
  await expect(panes.nth(0).getByTestId('link-filter')).toContainText('Very short captions')
  await expect(panes.nth(0).locator('img[src*="/thumbnail"]')).toHaveCount(1)
})

// The chat's own buttons open beside it, never over it (the user's ruling of
// 2026-12-09). Before, "Open in gallery" on a finding under a reply moved the chat's
// own pane: the chat was gone, and reopening Analyst showed the newest chat instead.
const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function chatWithProvider(request: import('@playwright/test').APIRequestContext, name: string) {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const ds = await createDatasetViaApi(request, name)
  await uploadViaApi(request, ds.id, 'o1.png')
  const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId, title: 'Kept chat' } })
  expect(created.status(), await created.text()).toBe(201)
  return { providerId, datasetId: ds.id as string }
}

test('a finding opened from the routed chat splits a pane off, and the chat stays', async ({ page, request }) => {
  const { providerId, datasetId } = await chatWithProvider(request, `e2e-beside-open-${Date.now()}`)
  try {
    await page.goto(`/datasets/${datasetId}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('What should I fix first?')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await reply.getByRole('button', { name: /^Open in gallery: / }).first().click()

    // Split view turns on: the chat in the first pane, the gallery in a new one.
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    await expect(panes.nth(0).getByLabel('Chat title')).toHaveValue('Kept chat')
    await expect(panes.nth(0).getByTestId('chat-reply')).toHaveCount(1)
    await expect(panes.nth(1).getByTestId('link-filter')).toBeVisible()
    await expect(panes.nth(1)).toHaveAttribute('data-active', 'true')

    // Asked again, the pane beside is used again: no third pane.
    await panes.nth(1).getByRole('combobox').first().selectOption('stats')
    await panes.nth(0).getByRole('button', { name: /^Open in gallery: / }).first().click()
    await expect(panes).toHaveCount(2)
    await expect(panes.nth(1).getByTestId('link-filter')).toBeVisible()
    await expect(panes.nth(0).getByLabel('Chat title')).toHaveValue('Kept chat')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('a finding opened from the chat beside a page opens in that page\'s pane', async ({ page, request }) => {
  const { providerId, datasetId } = await chatWithProvider(request, `e2e-beside-open-pane-${Date.now()}`)
  try {
    await page.goto(`/datasets/${datasetId}/stats`)
    await page.getByRole('button', { name: 'Open the analyst beside this page' }).click()
    const panes = page.getByTestId('pane-leaf')
    await expect(panes).toHaveCount(2)
    const chat = panes.nth(1)
    const box = chat.getByLabel('Message')
    await box.fill('What should I fix first?')
    await box.press('Enter')
    const reply = chat.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    await reply.getByRole('button', { name: /^Open in gallery: / }).first().click()

    // The page beside the chat, the routed first pane, becomes the gallery, and the
    // URL follows it. The chat keeps its pane and its conversation.
    await expect(panes).toHaveCount(2)
    await expect(panes.nth(0).getByTestId('link-filter')).toBeVisible()
    await expect(page).toHaveURL(new RegExp(`/datasets/${datasetId}/gallery$`))
    await expect(chat.getByRole('combobox').first()).toHaveValue('chat')
    await expect(chat.getByTestId('chat-reply')).toHaveCount(1)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
