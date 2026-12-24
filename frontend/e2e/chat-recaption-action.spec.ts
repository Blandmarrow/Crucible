import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, resetCaptioningWorkflowViaApi, uploadViaApi } from './helpers'

// Decision 25 Step 12: confirmed `recaption` card with a multi-line prompt and
// `{previous_caption}`, model picker, 5-image trial with in-card caption review,
// "Run the rest" continuation, and snapshot restore against `fake_llm`.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`
const FAKE_REPLY = 'A plain test image, described by the fake LLM server.'

async function waitForJob(request: APIRequestContext, jobId: string): Promise<string> {
  let status = ''
  await expect.poll(async () => {
    status = (await (await request.get(`/api/v1/jobs/${jobId}`)).json()).status
    return ['completed', 'failed', 'cancelled'].includes(status)
  }, { timeout: 30_000 }).toBe(true)
  return status
}

test.afterEach(async ({ request }) => {
  await resetCaptioningWorkflowViaApi(request)
})

test('analyst chat: recaption runs a 5-image trial, continues the rest, and restores', async ({ page, request }) => {
  const name = `e2e-chat-recaption-${Date.now()}`
  const before = (await (await request.get('/api/v1/settings/thresholds')).json()).versioning_mode as string
  expect((await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'auto' } })).status()).toBe(200)
  const prov = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(prov.status(), await prov.text()).toBeLessThan(300)
  const providerId: string = (await prov.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    for (let i = 1; i <= 7; i++) {
      await uploadViaApi(request, ds.id, `frame_${i}.png`)
    }
    const listed = await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })
    expect(listed.status(), await listed.text()).toBe(200)
    const imgs: { id: string; filename: string }[] = await listed.json()
    expect(imgs.length).toBe(7)
    const originals = new Map<string, string>()
    for (const img of imgs) {
      const cap = `initial caption ${img.filename}`
      originals.set(img.id, cap)
      const pr = await request.put(`/api/v1/captions/image/${img.id}`, { data: { caption_text: cap } })
      expect(pr.status(), await pr.text()).toBe(200)
    }

    const saved = await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { selectedModel: `openai_compat:${providerId}`, providerModelInput: '' } },
    })
    expect(saved.status(), await saved.text()).toBe(200)

    const chat = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(chat.status(), await chat.text()).toBe(201)
    const chatId: string = (await chat.json()).id

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:recaption-action]] Rewrite all captions with a better prompt.')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    // Raw `crucible-recaption` block is stripped from the message body.
    await expect(reply).not.toContainText('crucible-recaption')

    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('Recaption 7 images')
    await expect(card.getByTestId('action-recaption-prompt')).toContainText(
      'Describe the main subject and lighting',
      { timeout: 15_000 },
    )
    await expect(card.getByTestId('action-recaption-prompt')).toContainText('{previous_caption}')

    const selects = card.getByRole('combobox')
    await expect(selects).toHaveCount(2)
    await expect(selects.nth(0)).toHaveValue(`openai_compat:${providerId}:fake-chat`)
    await expect(selects.nth(1)).toHaveValue('trial')

    // Confirm 5-image trial.
    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
    await expect(card.getByTestId('action-caption-job')).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('action-caption-job')).toHaveText('Trial captioning finished.')

    // Follow-up displays the 5 trial samples with their new captions and offers Run the rest (2).
    const followup = card.getByTestId('recaption-trial-followup')
    await expect(followup).toBeVisible({ timeout: 30_000 })
    await expect(followup.getByTestId('recaption-trial-sample')).toHaveCount(5)
    await expect(followup.getByTestId('recaption-trial-sample').first()).toContainText(FAKE_REPLY)
    const restBtn = followup.getByTestId('action-recaption-continue')
    await expect(restBtn).toHaveText('Run the rest (2)')

    // Run the remaining 2 images.
    await restBtn.click()
    await expect(card.getByTestId('action-recaption-rest-job')).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('action-recaption-rest-job')).toHaveText('Remaining captions finished.')

    // Verify all 7 images now carry the new caption.
    const afterAll = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
    for (const img of afterAll as { id: string; caption_text: string }[]) {
      expect(img.caption_text).toBe(FAKE_REPLY)
    }

    // Restore the trial snapshot -> all 7 captions revert to their original text.
    const detail = await (await request.get(`/api/v1/chats/${chatId}`)).json()
    const action = detail.messages.flatMap((m: { actions?: { result?: { trial_version_id?: string | null } }[] }) => m.actions ?? [])[0]
    const trialVersionId = action?.result?.trial_version_id
    expect(trialVersionId).toBeTruthy()
    const restore = await request.post(`/api/v1/datasets/${ds.id}/versions/${trialVersionId}/restore`, {
      data: { handle_extra_images: 'keep', pre_restore_snapshot: false },
    })
    expect(restore.status(), await restore.text()).toBe(200)
    expect(await waitForJob(request, (await restore.json()).job_id)).toBe('completed')

    const restored = await (await request.get('/api/v1/images/', { params: { dataset_id: ds.id } })).json()
    for (const img of restored as { id: string; caption_text: string }[]) {
      expect(img.caption_text).toBe(originals.get(img.id))
    }
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: before } })
  }
})

test('analyst chat: recaption trial without snapshot + rest with snapshot clarifies undo scope', async ({ page, request }) => {
  const name = `e2e-chat-recaption-snap-${Date.now()}`
  const thresholds = await (await request.get('/api/v1/settings/thresholds')).json()
  const prevVersioning = thresholds.versioning_mode as string
  const prevSnap = thresholds.analyst_snapshot_before_action as boolean
  expect((await request.patch('/api/v1/settings/thresholds', {
    data: { versioning_mode: 'auto', analyst_snapshot_before_action: false },
  })).status()).toBe(200)
  const prov = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' },
  })
  expect(prov.status(), await prov.text()).toBeLessThan(300)
  const providerId: string = (await prov.json()).id
  try {
    const ds = await createDatasetViaApi(request, name)
    for (let i = 1; i <= 7; i++) {
      await uploadViaApi(request, ds.id, `snap_${i}.png`)
    }
    const saved = await request.put('/api/v1/app-data/captioning-workflow', {
      data: { value: { selectedModel: `openai_compat:${providerId}`, providerModelInput: '' } },
    })
    expect(saved.status(), await saved.text()).toBe(200)

    const chat = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(chat.status(), await chat.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:recaption-action]] Rewrite all captions.')
    await box.press('Enter')

    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete', { timeout: 30_000 })
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)

    // Trial without a snapshot.
    await card.getByRole('button', { name: /without a snapshot/i }).click()
    await expect(card.getByTestId('action-caption-job')).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('action-no-snapshot')).toHaveText('No snapshot was taken before the trial.')

    // Run the rest WITH a snapshot -> card must warn that it only undoes the remaining images.
    const followup = card.getByTestId('recaption-trial-followup')
    await expect(followup).toBeVisible({ timeout: 30_000 })
    await followup.getByTestId('action-recaption-continue-snapshot').click()
    await expect(card.getByTestId('action-recaption-rest-job')).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('action-no-snapshot')).toHaveText('No snapshot was taken before the trial.')
    await expect(card.getByTestId('action-snapshot')).toContainText('Snapshot before the rest')
    await expect(card.getByTestId('action-snapshot')).toContainText('Restore it to undo only the remaining images (not the trial).')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    await request.patch('/api/v1/settings/thresholds', {
      data: { versioning_mode: prevVersioning, analyst_snapshot_before_action: prevSnap },
    })
  }
})
