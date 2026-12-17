import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, resetCaptioningWorkflowViaApi, uploadViaApi } from './helpers'

// The analyst's `caption_uncaptioned` card (M12 phase 4d), against the fake LLM's
// `caption-action` reply. The caption job runs for real: its model is the same fake
// provider, which answers a vision call as it answers the chat, so no torch is needed.
// Confirmed, the action takes a snapshot, captions with the Captioning page's saved
// setup, and the snapshot's restore takes the caption away again. See
// docs/dev/analyst/action-kinds.md § `caption_uncaptioned`.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`
// The fake's reply to anything without a marker (`FAKE_REPLY` in backend/tests/fake_llm.py).
const FAKE_REPLY = 'A plain test image, described by the fake LLM server.'

async function waitForJob(request: APIRequestContext, jobId: string): Promise<string> {
  let status = ''
  await expect.poll(async () => {
    status = (await (await request.get(`/api/v1/jobs/${jobId}`)).json()).status
    return ['completed', 'failed', 'cancelled'].includes(status)
  }, { timeout: 30_000 }).toBe(true)
  return status
}

async function caption(request: APIRequestContext, imageId: string): Promise<string> {
  const r = await request.get(`/api/v1/images/${imageId}`)
  expect(r.status(), await r.text()).toBe(200)
  return (await r.json()).caption_text as string
}

test.afterEach(async ({ request }) => {
  // The saved setup is app-wide, shared by every spec on this backend.
  await resetCaptioningWorkflowViaApi(request)
})

test('analyst chat: a confirmed caption action captions with the saved setup, and restores', async ({ page, request }) => {
  const name = `e2e-chat-caption-${Date.now()}`
  const before = (await (await request.get('/api/v1/settings/thresholds')).json()).versioning_mode as string
  expect((await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'auto' } })).status()).toBe(200)
  const prov = await request.post('/api/v1/providers/', { data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' } })
  expect(prov.status(), await prov.text()).toBeLessThan(300)
  const providerId: string = (await prov.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'a1.png')
    const listed = await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
    expect(listed.status(), await listed.text()).toBe(200)
    const imageId: string = (await listed.json())[0].id
    const saved = await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { selectedModel: `openai_compat:${providerId}`, providerModelInput: '', customPrompt: 'Describe it.' } },
    })
    expect(saved.status(), await saved.text()).toBe(200)
    const chat = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(chat.status(), await chat.text()).toBe(201)
    const chatId: string = (await chat.json()).id

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:caption-action]] What should I fix?')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('Caption 1 image with no caption')

    // The card starts on the saved model: the provider, at its default model.
    await expect(card.getByRole('combobox')).toHaveValue(`openai_compat:${providerId}:fake-chat`)
    await expect(card.getByTestId('action-option-note')).toHaveText('Style: detailed.')
    // A local provider that does not bill: no warning.
    await expect(card.getByTestId('action-option-warning')).toHaveCount(0)
    await expect(card.getByTestId('action-note').first()).toContainText('your prompt “Describe it.”')

    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
    await expect(card.getByTestId('action-snapshot')).toContainText('Snapshot taken')
    await expect(card.getByTestId('action-caption-job')).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('action-caption-job')).toHaveText('Captioning finished.')
    expect(await caption(request, imageId)).toBe(FAKE_REPLY)

    // The snapshot is the undo: restoring it takes the caption away again.
    const detail = await (await request.get(`/api/v1/chats/${chatId}`)).json()
    const action = detail.messages.flatMap((m: { actions?: { version_id: string | null }[] }) => m.actions ?? [])[0]
    expect(action.version_id).toBeTruthy()
    const restore = await request.post(`/api/v1/datasets/${ds.id}/versions/${action.version_id}/restore`, {
      data: { handle_extra_images: 'keep', pre_restore_snapshot: false },
    })
    expect(restore.status(), await restore.text()).toBe(200)
    expect(await waitForJob(request, (await restore.json()).job_id)).toBe('completed')
    expect(await caption(request, imageId)).toBe('')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: before } })
  }
})

test('analyst chat: a caption job whose every image fails is not reported as finished', async ({ page, request }) => {
  const name = `e2e-chat-caption-fail-${Date.now()}`
  const before = (await (await request.get('/api/v1/settings/thresholds')).json()).versioning_mode as string
  expect((await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'auto' } })).status()).toBe(200)
  const prov = await request.post('/api/v1/providers/', { data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' } })
  expect(prov.status(), await prov.text()).toBeLessThan(300)
  const providerId: string = (await prov.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    await uploadViaApi(request, ds.id, 'a1.png')
    // The fake answers a caption call carrying this marker with a 500, so every image
    // fails while the caption job itself still ends `completed`.
    const saved = await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { selectedModel: `openai_compat:${providerId}`, customPrompt: '[[fake:500]] Describe it.' } },
    })
    expect(saved.status(), await saved.text()).toBe(200)
    const chat = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(chat.status(), await chat.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:caption-action]] What should I fix?')
    await box.press('Enter')
    const card = page.getByTestId('chat-reply').last().getByTestId('action-card')
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
    const line = card.getByTestId('action-caption-job')
    await expect(line).toContainText('Captioning finished, but 1 of 1 failed.', { timeout: 30_000 })
    await expect(line).not.toHaveText('Captioning finished.')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: before } })
  }
})
