import { test, expect } from '@playwright/test'
import { createDatasetViaApi, resetCaptioningWorkflowViaApi, uploadViaApi } from './helpers'

// The M12 review pass, step 4: the Captioning page's Write and Check modes. One "Which
// images" block in both, whose filter values are shared (the user's ruling of
// 2026-12-09); fold sections that show a summary when closed and stay as left; the run
// rail's count from POST /captioning/preview. The count's parity with a started job is
// pinned in backend/tests/test_caption_preview.py; here only the page is checked.

const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT ?? '8197'}`

async function datasetWithCaptions(
  request: import('@playwright/test').APIRequestContext,
  name: string,
  captions: (string | null)[],
) {
  const ds = await createDatasetViaApi(request, name)
  for (let i = 0; i < captions.length; i++) await uploadViaApi(request, ds.id, `img${i}.png`)
  const imgs: { id: string }[] = await (
    await request.get('/api/v1/images/', { params: { dataset_id: ds.id, limit: '10' } })
  ).json()
  expect(imgs).toHaveLength(captions.length)
  for (let i = 0; i < captions.length; i++) {
    const text = captions[i]
    if (text === null) continue
    const put = await request.put(`/api/v1/captions/image/${imgs[i].id}`, { data: { caption_text: text } })
    expect(put.status(), await put.text()).toBeLessThan(300)
  }
  return ds
}

test.afterEach(async ({ request }) => {
  await resetCaptioningWorkflowViaApi(request)
})

test('write and check modes: the run count, a fold that stays folded, the shared filters', async ({ page, request }) => {
  const ds = await datasetWithCaptions(request, `e2e-modes-${Date.now()}`, ['a red square', null, null])

  await page.goto(`/datasets/${ds.id}/captioning`)
  await expect(page.getByRole('tab', { name: 'Write captions' })).toHaveAttribute('aria-selected', 'true')

  // The rail counts what Run would queue: the two uncaptioned, then all three.
  const count = page.getByTestId('caption-run-count')
  await expect(count).toHaveText('2 images to caption')
  await page.getByRole('radio', { name: /Re-caption all/ }).check()
  await expect(count).toHaveText('3 images to caption')

  const blurry = page.getByRole('button', { name: 'Blurry', exact: true })
  await blurry.click()
  await expect(blurry).toHaveAttribute('aria-pressed', 'true')

  // Closed, the section's header says what it is set to.
  const scopeHeader = page.getByRole('button', { name: /^Which images/ })
  await scopeHeader.click()
  await expect(scopeHeader).toHaveAttribute('aria-expanded', 'false')
  await expect(scopeHeader).toContainText('Re-caption all · all subfolders · skips 1 flag')

  // The scope is saved on the server, the filters in this browser, both debounced.
  await expect.poll(async () => {
    const r = await request.get('/api/v1/app-data/captioning-workflow')
    const saved: { value: { scope?: string } | null } = await r.json()
    return saved.value?.scope
  }).toBe('all')
  await expect.poll(() => page.evaluate((k) => localStorage.getItem(k), `captioning-filters-${ds.id}`))
    .toContain('is_blurry')

  await page.reload()
  await expect(scopeHeader).toHaveAttribute('aria-expanded', 'false')
  await expect(scopeHeader).toContainText('skips 1 flag')

  // Check mode: the same filters, its own options.
  await page.getByRole('tab', { name: 'Check captions' }).click()
  const check = page.getByTestId('check-captions')
  await expect(check.getByRole('button', { name: 'Blurry', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(check.getByRole('radio', { name: /Unchecked or changed/ })).toBeChecked()

  // The mode is remembered.
  await page.reload()
  await expect(page.getByRole('tab', { name: 'Check captions' })).toHaveAttribute('aria-selected', 'true')
  await expect(check).toBeVisible()
})

test('check mode: "Answered no" counts and asks only the no, with the shared skip flags', async ({ page, request }) => {
  const stamp = Date.now()
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-modes-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await datasetWithCaptions(request, `e2e-modes-check-${stamp}`, ['a red square', 'a blue square [[fake:no]]'])

    await page.goto(`/datasets/${ds.id}/captioning`)
    await page.getByRole('tab', { name: 'Check captions' }).click()
    const panel = page.getByTestId('check-captions')
    await panel.getByRole('button', { name: 'Check logprobs' }).click()
    await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs')
    await panel.getByRole('button', { name: /fake-vision/ }).first().click()

    const count = panel.getByTestId('check-captions-count')
    await expect(count).toHaveText('2 captions to check.')
    await panel.getByRole('button', { name: 'Check captions', exact: true }).click()
    await expect(panel.getByTestId('check-captions-result')).toContainText('1 yes · 1 no', { timeout: 30_000 })

    await panel.getByRole('radio', { name: /Answered “no”/ }).check()
    await expect(count).toHaveText('1 caption to check.')
    await panel.getByRole('button', { name: 'Blurry', exact: true }).click()
    // Neither image is flagged blurry, so the count holds.
    await expect(count).toHaveText('1 caption to check.')

    let body: Record<string, unknown> | null = null
    await page.route('**/api/v1/captioning/check', async (route) => {
      body = route.request().postDataJSON()
      await route.fulfill({ json: { job_id: null, message: 'No captions need checking.' } })
    })
    await panel.getByRole('button', { name: 'Check captions', exact: true }).click()
    await expect.poll(() => body).not.toBeNull()
    expect(body!.answered_no).toBe(true)
    expect(body!.recheck_all).toBe(false)
    expect(body!.exclude_flags).toEqual(['is_blurry'])
    expect(body!.image_ids).toBeUndefined()

    await expect(panel.getByTestId('check-last-run')).toContainText('2 checked: 1 yes, 1 no')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
