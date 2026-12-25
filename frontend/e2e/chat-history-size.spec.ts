import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The history size (M12 follow-up batch A): Settings → Analyst sets the most history a
// local and a billed provider are sent, shown in tokens and stored in characters (× 4),
// and "What gets sent" says what sized it. A provider with a large typed context is held
// by its setting. See docs/dev/analyst/chat-history.md § Sizing to the window.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function chatOn(request: APIRequestContext, name: string, billed: boolean, contextTokens = 1_000_000) {
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat', billed, context_tokens: contextTokens },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  const ds = await createDatasetViaApi(request, name)
  await uploadViaApi(request, ds.id, 'h1.png')
  const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
  expect(created.status(), await created.text()).toBe(201)
  return { providerId, datasetId: ds.id as string }
}

/** Sets one section's limit in tokens and saves it. Two sections share the field's
 *  label and the button's name, so each is found inside its own heading's region. */
async function setLimit(page: Page, title: string, shown: string, tokens: string) {
  await page.goto('/settings')
  await page.getByRole('button', { name: 'Analyst', exact: true }).click()
  const section = page.getByRole('region', { name: title })
  const field = section.getByLabel('Tokens', { exact: true })
  await expect(field).toHaveValue(shown)
  await field.fill(tokens)
  await field.blur()
  await section.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('History size saved')).toBeVisible()
}

async function whatGetsSent(page: Page, datasetId: string) {
  await page.goto(`/datasets/${datasetId}/chat`)
  await page.getByRole('button', { name: 'What gets sent' }).click()
  return page.getByRole('dialog', { name: 'What gets sent' })
}

test('history size: set for billed providers in Settings, in tokens, named in What gets sent', async ({ page, request }) => {
  const { providerId, datasetId } = await chatOn(request, `e2e-history-billed-${Date.now()}`, true)
  try {
    await setLimit(page, 'History for billed providers', '6000', '7500')
    expect((await (await request.get('/api/v1/settings/thresholds')).json()).analyst_billed_history_chars).toBe(30000)
    const dialog = await whatGetsSent(page, datasetId)
    await expect(dialog).toContainText('up to about 7,500 tokens, the billed limit in Settings → Analyst')
  } finally {
    await request.patch('/api/v1/settings/thresholds', { data: { analyst_billed_history_chars: 24000 } })
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('history size: a window-sized history names the window, and the half kept for tools', async ({ page, request }) => {
  // A 20,000-token window leaves less than the local default (24,000 tokens), so the
  // window holds the history.
  const { providerId, datasetId } = await chatOn(request, `e2e-history-window-${Date.now()}`, false, 20_000)
  try {
    let dialog = await whatGetsSent(page, datasetId)
    await expect(dialog).toContainText(
      /up to about [\d,]+ tokens: the room left in the model's 20,000-token context after the rest of the message and the reply/)
    const probe = await request.post(`/api/v1/providers/${providerId}/probe-tools`, { data: {} })
    expect(probe.status(), await probe.text()).toBe(200)
    dialog = await whatGetsSent(page, datasetId)
    await expect(dialog).toContainText(
      /up to about [\d,]+ tokens: half the room left in the model's 20,000-token context, the other half kept for tool results/)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})

test('history size: set for local providers in Settings, in tokens, named in What gets sent', async ({ page, request }) => {
  const { providerId, datasetId } = await chatOn(request, `e2e-history-local-${Date.now()}`, false)
  try {
    await setLimit(page, 'History for local providers', '24000', '10000')
    expect((await (await request.get('/api/v1/settings/thresholds')).json()).analyst_local_history_chars).toBe(40000)
    const dialog = await whatGetsSent(page, datasetId)
    await expect(dialog).toContainText('up to about 10,000 tokens, the local limit in Settings → Analyst')
  } finally {
    await request.patch('/api/v1/settings/thresholds', { data: { analyst_local_history_chars: 96000 } })
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
