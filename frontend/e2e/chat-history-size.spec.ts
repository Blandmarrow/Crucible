import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The history size (M12 follow-up batch A): Settings → Analyst sets the most history a
// billed provider is sent, and "What gets sent" says what sized it. A billed provider with
// a large typed context is held by that setting. See docs/dev/analyst/chat.md § Sizing
// to the window.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('history size: set for billed providers in Settings, named in What gets sent', async ({ page, request }) => {
  const name = `e2e-history-size-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat', billed: true, context_tokens: 1_000_000 },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'h1.png')
    const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(created.status(), await created.text()).toBe(201)

    await page.goto('/settings')
    await page.getByRole('button', { name: 'Analyst', exact: true }).click()
    const field = page.getByLabel('Characters', { exact: true })
    await expect(field).toHaveValue('24000')
    await field.fill('30000')
    await field.blur()
    await expect(page.getByText('about 7,500 tokens')).toBeVisible()
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('History size saved')).toBeVisible()
    expect((await (await request.get('/api/v1/settings/thresholds')).json()).analyst_billed_history_chars).toBe(30000)

    await page.goto(`/datasets/${ds.id}/chat`)
    await page.getByRole('button', { name: 'What gets sent' }).click()
    const dialog = page.getByRole('dialog', { name: 'What gets sent' })
    await expect(dialog).toContainText('up to 30,000 characters, the billed limit in Settings → Analyst')
  } finally {
    await request.patch('/api/v1/settings/thresholds', { data: { analyst_billed_history_chars: 24000 } })
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
