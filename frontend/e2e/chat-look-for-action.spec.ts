import { test, expect } from '@playwright/test'
import { createDatasetViaApi, solidPng } from './helpers'

// The analyst's look_for action (M12 batch G2c), against the fake LLM's `look-for-action`
// reply: `look_for "red" all`. Confirm starts the run the gallery's dialog starts; the card
// follows its job and offers its matches. The fake answers a bare colour by the image's
// centre pixel, so two red images answer yes and the blue one no. See
// docs/dev/analyst/look-for.md § The chat action.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('analyst chat: a look-for card runs, then opens its matches', async ({ page, request }) => {
  const name = `e2e-chat-look-${Date.now()}`
  const r = await request.post('/api/v1/providers/', {
    data: { name, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    // The card offers only a model that passed both logprobs and vision checks.
    const probe = await request.post(`/api/v1/providers/${providerId}/probe-logprobs`, { data: {} })
    expect(probe.status(), await probe.text()).toBe(200)
    expect((await probe.json()).ok).toBe(true)
    const vprobe = await request.post(`/api/v1/providers/${providerId}/probe-vision`, { data: {} })
    expect(vprobe.status(), await vprobe.text()).toBe(200)
    expect((await vprobe.json()).ok).toBe(true)

    const ds = await createDatasetViaApi(request, name)
    for (const [file, rgb] of [['r1.png', [220, 20, 20]], ['r2.png', [220, 20, 20]], ['b1.png', [20, 20, 220]]] as const) {
      const up = await request.post('/api/v1/images/upload', {
        params: { dataset_id: ds.id, subfolder: '' },
        multipart: { files: { name: file, mimeType: 'image/png', buffer: solidPng(rgb[0], rgb[1], rgb[2]) } },
      })
      expect(up.status(), await up.text()).toBe(201)
    }
    const created = await request.post(`/api/v1/datasets/${ds.id}/chats`, { data: { provider_id: providerId } })
    expect(created.status(), await created.text()).toBe(201)

    await page.goto(`/datasets/${ds.id}/chat`)
    const box = page.getByLabel('Message')
    await box.fill('[[fake:look-for-action]] Which images are red?')
    await box.press('Enter')
    const reply = page.getByTestId('chat-reply').last()
    await expect(reply).toHaveAttribute('data-status', 'complete')
    const card = reply.getByTestId('action-card')
    await expect(card).toContainText('Look for "red" in 3 images')
    await expect(card.getByTestId('action-note').first()).toContainText('Does this image show: "red"?')
    await expect(card.getByTestId('action-snapshot-plan')).toHaveText('No snapshot needed (does not modify images).')

    await card.getByRole('button', { name: 'Confirm' }).click()
    await expect(card).toHaveAttribute('data-status', 'done', { timeout: 30_000 })
    await expect(card.getByTestId('action-look-for-job')).toHaveAttribute('data-status', 'completed', { timeout: 30_000 })
    await expect(card.getByTestId('action-look-for-job')).toContainText('2 of 3 answered yes')
    await expect(card.getByTestId('action-look-for-run')).toContainText('2 yes · 1 no')
    // Not blamed on the snapshot setting, which is on.
    await expect(card.getByTestId('action-no-snapshot')).toHaveCount(0)

    await card.getByTestId('action-look-for-open').click()
    const gallery = page.getByTestId('link-filter')
    await expect(gallery).toContainText('Found "red"')
    await expect(page.getByTestId('gallery-tile')).toHaveCount(2)
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
