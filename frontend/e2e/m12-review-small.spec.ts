import { test, expect } from '@playwright/test'
import { createDatasetViaApi } from './helpers'

// The M12 branch review's small frontend fixes: the Analyst breadcrumb
// (docs/dev/panes-routing.md), a chat delete that fails and then one that works
// (docs/dev/analyst/chat-stream.md), a refused note edit keeping its text
// (docs/dev/analyst/ui.md), the check label's length limit, and the saved caption filter
// (docs/dev/gallery/state.md).

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('the chat page is called Analyst in the breadcrumb', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-crumb-${Date.now()}`)
  await page.goto(`/datasets/${ds.id}/chat`)
  await expect(page.locator('.crumbs .here')).toHaveText('Analyst')
})

test('a failed chat delete leaves the chat, and a deleted chat asks for nothing more', async ({ page, request }) => {
  const name = `e2e-chat-del-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'Start a chat' }).click()
    await expect(page.getByLabel('Chat title')).toBeVisible()

    await page.route(/\/api\/v1\/chats\/[^/]+$/, (route) =>
      route.request().method() === 'DELETE'
        ? route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'delete refused' }) })
        : route.continue())
    await page.getByRole('button', { name: 'Delete this chat' }).click()
    await page.getByRole('button', { name: 'Delete', exact: true }).click()
    await expect(page.getByText('delete refused')).toBeVisible()
    await expect(page.getByLabel('Chat title')).toBeVisible()

    // Now a delete that works. The view used to stay mounted until the list refetch
    // landed, and its detail and preview queries asked for the deleted chat: 404s.
    await page.unrouteAll({ behavior: 'wait' })
    const missing: string[] = []
    page.on('response', (res) => {
      if (res.status() === 404 && /\/api\/v1\/chats\//.test(res.url())) missing.push(`${res.request().method()} ${res.url()}`)
    })
    await page.getByRole('button', { name: 'Delete this chat' }).click()
    await page.getByRole('button', { name: 'Delete', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Start a chat' })).toBeVisible()
    // Not `networkidle`: the job stream never goes quiet. Long enough for a refetch.
    await page.waitForTimeout(1000)
    expect(missing).toEqual([])
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('a refused note edit keeps the editor and its text', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-note-edit-${Date.now()}`)
  const add = await request.post(`/api/v1/datasets/${ds.id}/notes`, { data: { section: 'preference', text: 'Original note' } })
  expect(add.status(), await add.text()).toBeLessThan(300)

  await page.route(/\/notes\/[^/]+$/, (route) =>
    route.request().method() === 'PATCH'
      ? route.fulfill({ status: 422, contentType: 'application/json', body: JSON.stringify({ detail: 'note refused' }) })
      : route.continue())
  await page.goto(`/datasets/${ds.id}/health`)
  await page.getByRole('button', { name: 'Original note' }).click()
  const editor = page.getByLabel('Edit note')
  await editor.fill('A longer replacement')
  await editor.press('Enter')
  await expect(page.getByText('note refused')).toBeVisible()
  await expect(editor).toHaveValue('A longer replacement')

  // Clicking away must not send the refused edit again, nor lose the text.
  let patches = 0
  page.on('request', (req) => { if (req.method() === 'PATCH' && /\/notes\//.test(req.url())) patches += 1 })
  await page.getByRole('heading').first().click()
  await page.waitForTimeout(500)
  expect(patches).toBe(0)
  await expect(editor).toHaveValue('A longer replacement')

  // Enter tries again, and once the server takes it the editor closes.
  await page.unrouteAll({ behavior: 'wait' })
  await editor.press('Enter')
  await expect(editor).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'A longer replacement' })).toBeVisible()
  expect(patches).toBe(1)
})

test('the check job label stops at the server\'s 200 characters', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-check-label-${Date.now()}`)
  await page.goto(`/datasets/${ds.id}/captioning`)
  await page.getByRole('tab', { name: 'Check captions' }).click()
  const label = page.getByLabel('Check job label')
  await label.fill('x'.repeat(300))
  await expect(label).toHaveValue('x'.repeat(200))
})

test('the gallery saves no caption filter when none is set', async ({ page, request }) => {
  const ds = await createDatasetViaApi(request, `e2e-saved-filter-${Date.now()}`)
  await page.goto(`/datasets/${ds.id}/gallery`)
  await expect(page.getByLabel('Captions')).toHaveValue('')
  await expect.poll(() => page.evaluate((id) => {
    const raw = localStorage.getItem(`gallery-state-${id}`)
    return raw ? JSON.parse(raw).captionedFilter : 'unsaved'
  }, ds.id)).toBeNull()
})
