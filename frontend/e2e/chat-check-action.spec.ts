import { test, expect, type APIRequestContext } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// The analyst's `check_captions` card (M12 5b-4), against the fake LLM's `check-action`
// reply. The finding exists once the dataset holds a verdict, so one image is checked up
// front. Confirmed, the action snapshots, checks the other image (its caption holds
// [[fake:no]], so the verdict is "no"), and the snapshot's restore clears the verdict.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function waitForJob(request: APIRequestContext, jobId: string): Promise<string> {
  let status = ''
  await expect.poll(async () => {
    status = (await (await request.get(`/api/v1/jobs/${jobId}`)).json()).status
    return ['completed', 'failed', 'cancelled'].includes(status)
  }, { timeout: 30_000 }).toBe(true)
  return status
}

async function verdict(request: APIRequestContext, imageId: string): Promise<string | null> {
  const r = await request.get(`/api/v1/images/${imageId}`)
  expect(r.status(), await r.text()).toBe(200)
  return (await r.json()).caption_match_verdict as string | null
}

test('analyst chat: a confirmed check action writes verdicts, and restores', async ({ page, request }) => {
  const name = `e2e-chat-check-${Date.now()}`
  const before = (await (await request.get('/api/v1/settings/thresholds')).json()).versioning_mode as string
  expect((await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: 'auto' } })).status()).toBe(200)
  const prov = await request.post('/api/v1/providers/', { data: { name, base_url: `${LLM}/v1`, default_model: 'fake-chat' } })
  expect(prov.status(), await prov.text()).toBeLessThan(300)
  const providerId: string = (await prov.json()).id
  try {
    const probe = await request.post(`/api/v1/providers/${providerId}/probe-logprobs`, { data: { model: 'fake-chat' } })
    expect(probe.status(), await probe.text()).toBe(200)
    const vprobe = await request.post(`/api/v1/providers/${providerId}/probe-vision`, { data: { model: 'fake-chat' } })
    expect(vprobe.status(), await vprobe.text()).toBe(200)

    const ds = await createDatasetViaApi(request, name)
    for (const n of ['a1.png', 'a2.png']) await uploadViaApi(request, ds.id, n)
    const imgs: { id: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
    ).json()
    expect(imgs).toHaveLength(2)
    const [done, target] = imgs
    const captions = ['a red square', 'a blue square [[fake:no]]']
    for (let i = 0; i < 2; i++) {
      const put = await request.put(`/api/v1/captions/image/${imgs[i].id}`, { data: { caption_text: captions[i] } })
      expect(put.status(), await put.text()).toBeLessThan(300)
    }

    const first = await request.post('/api/v1/captioning/check', {
      data: { dataset_id: ds.id, provider_id: providerId, model: 'fake-chat', image_ids: [done.id] },
    })
    expect(first.status(), await first.text()).toBeLessThan(300)
    expect(await waitForJob(request, (await first.json()).job_id)).toBe('completed')
    expect(await verdict(request, done.id)).toBe('yes')
    expect(await verdict(request, target.id)).toBeNull()

    const chat = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(chat.status(), await chat.text()).toBe(201)
    const chatId: string = (await chat.json()).id

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:check-action]] What should I fix?')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    const card = reply.getByTestId('action-card')
    await expect(card).toHaveCount(1)
    await expect(card).toContainText('Check 1 caption against its image')

    await expect(card.getByRole('combobox')).toHaveValue(`${providerId}:fake-chat`)
    // It starts on the configuration that made the dataset's one current verdict (ruling 15).
    await expect(card.getByTestId('action-option-note')).toHaveText(
      'Writes verdicts as fake-chat · thinking off · 1024px. Made 1 current verdict.')
    await expect(card.getByTestId('action-option-warning')).toHaveCount(0)

    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
    await expect(card.getByTestId('action-snapshot')).toContainText('Snapshot taken')
    const line = card.getByTestId('action-check-job')
    await expect(line).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(line).toContainText('Check finished. 1 of 1 caption may not match.')
    expect(await verdict(request, target.id)).toBe('no')
    expect(await verdict(request, done.id)).toBe('yes')

    // The snapshot is the undo: restoring it clears the verdict the action wrote.
    const detail = await (await request.get(`/api/v1/chats/${chatId}`)).json()
    const action = detail.messages.flatMap((m: { actions?: { version_id: string | null }[] }) => m.actions ?? [])[0]
    expect(action.version_id).toBeTruthy()
    const restore = await request.post(`/api/v1/datasets/${ds.id}/versions/${action.version_id}/restore`, {
      data: { handle_extra_images: 'keep', pre_restore_snapshot: false },
    })
    expect(restore.status(), await restore.text()).toBe(200)
    expect(await waitForJob(request, (await restore.json()).job_id)).toBe('completed')
    expect(await verdict(request, target.id)).toBeNull()
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
    await request.patch('/api/v1/settings/thresholds', { data: { versioning_mode: before } })
  }
})
