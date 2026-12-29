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

  // One state, not two copies of one blob: a flag set here shows in Write mode at once.
  await check.getByRole('button', { name: 'Noisy', exact: true }).click()
  await page.getByRole('tab', { name: 'Write captions' }).click()
  await expect(scopeHeader).toContainText('skips 2 flags') // still folded from above
  await scopeHeader.click()
  await expect(page.getByRole('button', { name: 'Noisy', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('tab', { name: 'Check captions' }).click()

  // The mode is remembered.
  await page.reload()
  await expect(page.getByRole('tab', { name: 'Check captions' })).toHaveAttribute('aria-selected', 'true')
  await expect(check).toBeVisible()
})

test('check mode: each option\'s request, and "Answered no" counting only the no', async ({ page, request }) => {
  const stamp = Date.now()
  const r = await request.post('/api/v1/providers/', {
    data: { name: `e2e-modes-${stamp}`, base_url: `${LLM}/v1`, default_model: 'fake-vision' },
  })
  expect(r.status(), await r.text()).toBeLessThan(300)
  const providerId: string = (await r.json()).id
  try {
    const ds = await datasetWithCaptions(request, `e2e-modes-check-${stamp}`, ['a red square', 'a blue square [[fake:no]]'])

    // The selection lives in memory, so it is made in the gallery and carried over by
    // in-app navigation.
    await page.goto(`/datasets/${ds.id}/gallery`)
    await page.getByTestId('select-all-btn').click()
    await expect(page.getByText('2 selected')).toBeVisible()
    await page.getByRole('link', { name: 'Captioning', exact: true }).click()
    await page.getByRole('tab', { name: 'Check captions' }).click()
    const panel = page.getByTestId('check-captions')
    await panel.getByRole('button', { name: 'Check logprobs' }).click()
    await expect(panel.getByTestId('logprobs-check-verdict')).toHaveText('returns logprobs')
    await panel.getByRole('button', { name: 'Check vision' }).click()
    await expect(panel.getByTestId('vision-check-verdict')).toHaveText('sees images')
    await panel.getByRole('button', { name: /fake-vision/ }).first().click()

    const count = panel.getByTestId('check-captions-count')
    await expect(count).toHaveText('2 captions to check.')
    await panel.getByRole('button', { name: 'Check captions', exact: true }).click()
    await expect(panel.getByTestId('check-captions-result')).toContainText('1 yes · 1 no', { timeout: 30_000 })

    await panel.getByRole('radio', { name: /Answered “no”/ }).check()
    await expect(count).toHaveText('1 caption to check.')
    await panel.getByRole('button', { name: 'Blurry', exact: true }).click()

    // From here each start is captured and answered "nothing to do", so no job runs.
    const bodies: Record<string, unknown>[] = []
    await page.route('**/api/v1/captioning/check', async (route) => {
      bodies.push(route.request().postDataJSON())
      await route.fulfill({ json: { job_id: null, message: 'No captions need checking.' } })
    })
    const start = async () => {
      const n = bodies.length
      await panel.getByRole('button', { name: 'Check captions', exact: true }).click()
      await expect.poll(() => bodies.length).toBe(n + 1)
      return bodies[n]
    }

    const no = await start()
    expect(no.answered_no).toBe(true)
    expect(no.recheck_all).toBe(false)
    expect(no.exclude_flags).toEqual(['is_blurry'])
    expect(no.image_ids).toBeUndefined()

    // Selected works as the gallery dialog does: both selected captions are answered, so
    // nothing is asked until Ask again is ticked.
    await panel.getByRole('radio', { name: /^Selected/ }).check()
    await expect(count).toHaveText('Every selected caption has a current answer.')
    await expect(panel.getByText('Off: those 2 are skipped, 0 are asked.')).toBeVisible()
    await expect(panel.getByRole('button', { name: 'Check captions', exact: true })).toBeDisabled()
    await panel.getByTestId('check-mode-again').check()
    await expect(count).toHaveText('2 captions to check.')
    const sel = await start()
    expect(sel.image_ids).toHaveLength(2)
    expect(sel.recheck_all).toBe(true)
    expect(sel.answered_no).toBe(false)
    expect(sel.subfolder).toBeNull()

    await panel.getByRole('radio', { name: /Re-check all/ }).check()
    const all = await start()
    expect(all.recheck_all).toBe(true)
    expect(all.answered_no).toBe(false)
    expect(all.image_ids).toBeUndefined()

    await expect(panel.getByTestId('check-last-run')).toContainText('2 checked: 1 yes, 1 no')
  } finally {
    await request.delete(`/api/v1/providers/${providerId}`)
  }
})
