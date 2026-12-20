import { test, expect, type APIRequestContext } from '@playwright/test'
import { clickBarAction, createDatasetViaApi, uploadViaApi } from './helpers'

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
    await page.getByTestId('ask-analyst-button').click()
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
