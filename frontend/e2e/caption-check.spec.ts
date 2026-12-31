import { test, expect } from '@playwright/test'
import { createDatasetViaApi, uploadViaApi } from './helpers'

// M12 5b-3: the Captioning page's "Check captions" panel end to end, against the fake
// LLM (backend/tests/fake_llm.py). A caption holding [[fake:no]] gets a "no" verdict
// with logprobs; the others get "yes". Then the image page's check line, and its
// "stale" wording once the caption changes.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

test('check captions: logprobs gate, a run, the no filter and the stale line', async ({ page, request }) => {
  const stamp = Date.now()
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-check-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id

  try {
    const ds = await createDatasetViaApi(request, `e2e-check-${stamp}`)
    for (const n of ['a.png', 'b.png', 'c.png']) await uploadViaApi(request, ds.id, n)
    const imgs: { id: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
    ).json()
    expect(imgs).toHaveLength(3)
    const captions = ['a red square', 'a blue square [[fake:no]]', 'a green square']
    for (let i = 0; i < 3; i++) {
      const put = await request.put(`/api/v1/captions/image/${imgs[i].id}`, { data: { caption_text: captions[i] } })
      expect(put.status(), await put.text()).toBeLessThan(300)
    }

    // Settings -> LLM Providers: Send images is on for a local provider.
    await page.goto('/settings')
    await page.getByRole('button', { name: 'LLM Providers', exact: true }).click()
    await expect(page.getByText('Sends images').first()).toBeVisible()
    await expect(page.getByTestId(`provider-logprobs-${providerId}`)).toBeVisible()
    await page.getByText(`e2e-check-${stamp}`).first().locator('xpath=ancestor::*[.//button[normalize-space()="Edit"]][1]')
      .getByRole('button', { name: 'Edit', exact: true }).click()
    await expect(page.getByTestId('provider-send-images')).toBeChecked()
    await page.getByRole('button', { name: 'Cancel', exact: true }).click()

    // Captioning page: unchecked model shows auto-check note and still supports manual checks.
    await page.goto(`/datasets/${ds.id}/captioning`)
    await page.getByRole('tab', { name: 'Check captions' }).click()
    const panel = page.getByTestId('check-captions')
    await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('not checked')
    await expect(panel.getByTestId('vision-check-verdict')).toHaveText('not checked')
    await panel.getByRole('button', { name: 'Check logprobs' }).click()
    await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs')
    await expect(panel.getByRole('button', { name: 'Check captions', exact: true })).toBeEnabled()
    await expect(panel.getByTestId('check-auto-probe-note')).toContainText('vision')
    await panel.getByRole('button', { name: 'Check vision' }).click()
    await expect(panel.getByTestId('vision-check-verdict')).toHaveText('sees images')
    await expect(panel.getByTestId('check-captions-count')).toHaveText('3 captions to check.')

    await panel.getByRole('button', { name: 'Check captions', exact: true }).click()
    await expect(panel.getByTestId('check-captions-result')).toContainText('2 yes · 1 no', { timeout: 30_000 })

    // The "no" filter opens the gallery on exactly one image.
    await panel.getByRole('button', { name: 'Show the "no" captions' }).click()
    await expect(page).toHaveURL(/\/gallery/)
    await expect(page.getByTestId('gallery-tile')).toHaveCount(1)

    const no: { id: string }[] = await (
      await request.get('/api/v1/images/', { params: { dataset_id: ds.id, caption_match: 'no' } })
    ).json()
    expect(no).toHaveLength(1)
    expect(no[0].id).toBe(imgs[1].id)

    const line = page.getByTestId('caption-check-line')
    await page.goto(`/datasets/${ds.id}/image/${no[0].id}`)
    await expect(line).toContainText('Caption check: no')
    await expect(line).not.toContainText('stale')

    // Saved in the editor, with no reload: the save refetches the image row, so the line
    // turns stale on its own.
    await page.getByPlaceholder('Natural language description', { exact: false }).fill('a blue square, edited')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Saved', { exact: true })).toBeVisible()
    await expect(line).toContainText('stale')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
